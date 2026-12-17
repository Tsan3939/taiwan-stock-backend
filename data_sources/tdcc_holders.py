"""集保結算所股權分散表。

資料每週一次。官方查詢頁會列出可查的週日期，這裡依證券代號逐週抓
「占集保庫存數比例」，再由呼叫端把前值延續到每個交易日。
"""

from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

logger = logging.getLogger(__name__)

_PAGE = "https://www.tdcc.com.tw/portal/zh/smWeb/qryStock"
_HEADERS = {"User-Agent": "Mozilla/5.0"}

# 分級代號起點。門檻那一檔含較小股數，所以「以上」從下一檔加到最大檔。
# 10 張以上從 10,001 股，600 張以上從 600,001 股。
_LEVEL_FROM = {10: 4, 50: 9, 100: 10, 200: 11, 400: 12, 600: 13, 1000: 15}

_week_cache: dict[tuple[str, str], dict[int, float]] = {}
_week_locks: dict[tuple[str, str], threading.Lock] = {}
_dates_cache: list[str] | None = None
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="tdcc")


def _session() -> requests.Session:
    session = requests.Session()
    session.headers.update(_HEADERS)
    return session


def available_weeks() -> list[str]:
    """頁面上的資料日期，新到舊，格式 YYYYMMDD。"""
    global _dates_cache
    with _lock:
        if _dates_cache is not None:
            return list(_dates_cache)
    page = _session().get(_PAGE, timeout=25)
    page.raise_for_status()
    dates = re.findall(r'<option value="(\d{8})"', page.text)
    with _lock:
        _dates_cache = dates
    return list(dates)


def _week_lock(key: tuple[str, str]) -> threading.Lock:
    with _lock:
        lock = _week_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _week_locks[key] = lock
        return lock


def _download_week(code: str, week: str) -> dict[int, float]:
    session = _session()
    page = session.get(_PAGE, timeout=25)
    page.raise_for_status()
    token = re.search(r'name="SYNCHRONIZER_TOKEN" value="([^"]+)"', page.text)
    uri = re.search(r'name="SYNCHRONIZER_URI" value="([^"]+)"', page.text)
    fir = re.search(r'name="firDate" value="(\d{8})"', page.text)
    if token is None or uri is None or fir is None:
        raise RuntimeError("集保查詢頁缺少表單欄位")

    response = session.post(
        _PAGE,
        data={
            "SYNCHRONIZER_TOKEN": token.group(1),
            "SYNCHRONIZER_URI": uri.group(1),
            "method": "submit",
            "firDate": fir.group(1),
            "scaDate": week,
            "sqlMethod": "StockNo",
            "stockNo": code,
        },
        timeout=25,
    )
    response.raise_for_status()
    rows = re.findall(
        r"<td[^>]*>\s*(\d+)\s*</td>\s*<td[^>]*>\s*[^<]*</td>\s*<td[^>]*>\s*[^<]*</td>\s*<td[^>]*>\s*[^<]*</td>\s*<td[^>]*>\s*([^<]+)</td>",
        response.text,
    )
    levels: dict[int, float] = {}
    for level_text, percent_text in rows:
        level = int(level_text)
        if level > 15:
            continue
        levels[level] = float(percent_text.strip().replace(",", ""))
    if not levels:
        raise RuntimeError(f"集保無此分級資料 {code} {week}")
    return levels


def _fetch_week(code: str, week: str) -> dict[int, float]:
    key = (code, week)
    with _lock:
        cached = _week_cache.get(key)
    if cached is not None:
        return cached

    # 五張大戶圖會同時要同一週，只允許一個請求打到集保。
    with _week_lock(key):
        with _lock:
            cached = _week_cache.get(key)
        if cached is not None:
            return cached
        levels = _download_week(code, week)
        with _lock:
            _week_cache[key] = levels
        return levels


def _ratio(levels: dict[int, float], min_lots: int) -> float | None:
    start = _LEVEL_FROM.get(min_lots)
    if start is None or not levels:
        return None
    return round(sum(levels.get(level, 0.0) for level in range(start, 16)), 2)


def ratios_by_week(code: str, min_lots: int, start_date: str, end_date: str) -> list[tuple[str, float]]:
    """回傳 (YYYY-MM-DD, 比例) ，只含查詢區間需要的週（含區間開始前一週）。"""
    start_compact = start_date.replace("-", "")
    end_compact = end_date.replace("-", "")
    weeks = sorted(
        (week for week in available_weeks() if week <= end_compact),
        reverse=True,
    )
    prior = [week for week in weeks if week < start_compact]
    selected = [week for week in weeks if week >= start_compact]
    if prior:
        selected.append(prior[0])
    selected = sorted(set(selected))
    if not selected:
        return []

    futures = {_pool.submit(_fetch_week, code, week): week for week in selected}
    found: list[tuple[str, float]] = []
    for future in as_completed(futures):
        week = futures[future]
        try:
            levels = future.result()
        except Exception:
            logger.exception("集保週資料失敗 %s %s", code, week)
            continue
        ratio = _ratio(levels, min_lots)
        if ratio is None:
            continue
        iso = f"{week[:4]}-{week[4:6]}-{week[6:8]}"
        found.append((iso, ratio))
    found.sort()
    return found


def forward_fill(
    trading_dates: list[str],
    weekly: list[tuple[str, float]],
) -> list[dict]:
    """把週比例套到交易日。

    基準日 D 的值，用在「上一個基準日之後、到 D 當天為止」的交易日
    （含 D，不含上一個基準日）。因此新值從上一個基準日的下一個交易日開始，
    同一段交易日顏色相同。D 之後、下一個基準日出現前，仍沿用 D。
    增或持平為紅（up=true），減少為綠；第一段沒有前值，視為紅。
    """
    if not weekly or not trading_dates:
        return []
    weekly = sorted(weekly)
    rows: list[dict] = []
    found = False
    for day in trading_dates:
        index = _week_index(day, weekly)
        if index is None:
            rows.append({"date": day, "value": None, "up": None})
            continue
        value = weekly[index][1]
        if index == 0:
            increased = True
        else:
            increased = value >= weekly[index - 1][1]
        found = True
        rows.append({"date": day, "value": value, "up": increased})
    if not found:
        return []
    return rows


def _week_index(day: str, weekly: list[tuple[str, float]]) -> int | None:
    """回傳 day 該用哪一筆基準日。基準日當天仍用該筆，次一交易日起改用下一筆。"""
    if day <= weekly[0][0]:
        return 0
    for index in range(1, len(weekly)):
        if weekly[index - 1][0] < day <= weekly[index][0]:
            return index
    if day > weekly[-1][0]:
        return len(weekly) - 1
    return None
