"""證交所三大法人買賣超日報（T86）。

外陸資買賣超不含外資自營商，投信為投信買賣超。單位由股換算成張。
上櫃股票不在這份日報，呼叫端會得到空清單。
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

logger = logging.getLogger(__name__)

_T86_URL = "https://www.twse.com.tw/rwd/zh/fund/T86"
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.twse.com.tw/",
}
_FOREIGN = "外陸資買賣超股數(不含外資自營商)"
_TRUST = "投信買賣超股數"

_cache: dict[str, dict[str, tuple[int | None, int | None]]] = {}
_day_locks: dict[str, threading.Lock] = {}
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="t86")


def _parse_shares(value: object) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text or text in ("--", "X", "-"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _lots(shares: float | None) -> int | None:
    if shares is None:
        return None
    return int(round(shares / 1000.0))


def _compact(iso_date: str) -> str:
    return iso_date.replace("-", "")


def _day_lock(key: str) -> threading.Lock:
    with _lock:
        lock = _day_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _day_locks[key] = lock
        return lock


def _download_t86_day(key: str, iso_date: str) -> dict[str, tuple[int | None, int | None]] | None:
    """成功或確認休市回傳 dict。連線失敗回傳 None，不寫入快取。"""
    try:
        response = requests.get(
            _T86_URL,
            params={"response": "json", "date": key, "selectType": "ALL"},
            headers=_HEADERS,
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        logger.exception("T86 取得失敗 %s", iso_date)
        return None

    if payload.get("stat") != "OK":
        return {}

    fields = payload.get("fields") or []
    try:
        foreign_index = fields.index(_FOREIGN)
        trust_index = fields.index(_TRUST)
    except ValueError:
        logger.warning("T86 欄位變更 %s", fields)
        return None

    parsed: dict[str, tuple[int | None, int | None]] = {}
    for row in payload.get("data") or []:
        if not row:
            continue
        code = str(row[0]).strip()
        foreign = _lots(_parse_shares(row[foreign_index] if foreign_index < len(row) else None))
        trust = _lots(_parse_shares(row[trust_index] if trust_index < len(row) else None))
        parsed[code] = (foreign, trust)
    return parsed


def fetch_t86_day(iso_date: str) -> dict[str, tuple[int | None, int | None]]:
    """回傳 {股票代號: (外資張, 投信張)}。休市或失敗為空 dict。"""
    key = _compact(iso_date)
    with _lock:
        cached = _cache.get(key)
    if cached is not None:
        return cached

    # 外資與投信兩條路由會同時要同一天，只允許一個請求打到證交所。
    with _day_lock(key):
        with _lock:
            cached = _cache.get(key)
        if cached is not None:
            return cached
        parsed = _download_t86_day(key, iso_date)
        if parsed is None:
            return {}
        with _lock:
            _cache[key] = parsed
        return parsed


def build_net_series(
    code: str,
    trading_dates: list[str],
    side: str,
) -> list[dict]:
    """side 為 foreign 或 trust。日期必須已經是 K 線交易日。"""
    index = 0 if side == "foreign" else 1
    unique_dates = list(dict.fromkeys(trading_dates))
    futures = {_pool.submit(fetch_t86_day, day): day for day in unique_dates}
    by_date: dict[str, dict[str, tuple[int | None, int | None]]] = {}
    for future in as_completed(futures):
        day = futures[future]
        try:
            by_date[day] = future.result()
        except Exception:
            logger.exception("T86 單日失敗 %s", day)
            by_date[day] = {}

    rows: list[dict] = []
    found = False
    for day in trading_dates:
        pair = by_date.get(day, {}).get(code)
        value = None if pair is None else pair[index]
        if value is not None:
            found = True
        rows.append({"date": day, "value": value})
    if not found:
        return []
    return rows
