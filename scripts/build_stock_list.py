"""從 TWSE ISIN 網頁抓取完整台股清單，輸出 backend/data/stock_list.json。

上市與上櫃分兩段處理：串流讀取、逐列解析、先寫暫存檔再釋放，
避免把兩份完整 HTML 與解析結果同時留在記憶體。
"""

from __future__ import annotations

import codecs
import gc
import json
import logging
import os
import re
import sys
from collections.abc import Iterable, Iterator
from html import unescape
from pathlib import Path

import requests

BACKEND_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BACKEND_DIR / "data"
OUTPUT_PATH = DATA_DIR / "stock_list.json"

TWSE_URL = "https://isin.twse.com.tw/isin/C_public.jsp?strMode=2"
TPEX_URL = "https://isin.twse.com.tw/isin/C_public.jsp?strMode=4"

# 目前實際約上市 1057、上櫃 900。低於下限或合計超出範圍視為抓取/解析失敗。
MIN_TWSE_COUNT = 500
MIN_TPEX_COUNT = 400
MIN_TOTAL_COUNT = 1000
MAX_TOTAL_COUNT = 4000

_CHUNK = 64 * 1024
_TD_RE = re.compile(r"<td\b[^>]*>(.*?)</td>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_ROW_END = "</tr>"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def log_memory(stage: str) -> float:
    """記錄最大常駐記憶體。Render（Linux）使用 resource.ru_maxrss，單位 KB。"""
    try:
        import resource

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        megabytes = rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024
        logger.info(
            "stock_list memory stage=%s ru_maxrss=%s ~%.1fMB",
            stage,
            rss,
            megabytes,
        )
        return megabytes
    except ImportError:
        peak = _windows_peak_bytes()
        megabytes = peak / (1024 * 1024)
        logger.info(
            "stock_list memory stage=%s windows_peak_working_set=%s ~%.1fMB",
            stage,
            peak,
            megabytes,
        )
        return megabytes


def _windows_peak_bytes() -> int:
    import ctypes
    from ctypes import wintypes

    class ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    counters = ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    kernel32 = ctypes.WinDLL("kernel32")
    psapi = ctypes.WinDLL("psapi")
    get_info = psapi.GetProcessMemoryInfo
    get_info.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(ProcessMemoryCounters),
        wintypes.DWORD,
    ]
    get_info.restype = wintypes.BOOL
    ok = get_info(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
    if not ok:
        return 0
    return int(counters.PeakWorkingSetSize)


def _default_chunks(url: str) -> Iterator[bytes]:
    headers = {"User-Agent": "Mozilla/5.0"}
    with requests.get(url, headers=headers, timeout=60, stream=True) as response:
        response.raise_for_status()
        for chunk in response.iter_content(chunk_size=_CHUNK):
            if chunk:
                yield chunk


def _cell_text(raw: str) -> str:
    return unescape(_TAG_RE.sub("", raw)).strip()


def _split_complete_rows(buffer: str) -> tuple[str, list[str]]:
    rows: list[str] = []
    while True:
        end = buffer.lower().find(_ROW_END)
        if end < 0:
            break
        rows.append(buffer[:end])
        buffer = buffer[end + len(_ROW_END) :]
    if len(buffer) > 1_000_000:
        buffer = buffer[-200_000:]
    return buffer, rows


def _stocks_in_row(row_html: str, section: str, market: str, suffix: str) -> tuple[str, dict[str, str] | None]:
    cells = [_cell_text(piece) for piece in _TD_RE.findall(row_html)]
    if not cells:
        return section, None
    if len(cells) == 1:
        return cells[0], None
    if section != "股票":
        return section, None
    first = cells[0]
    if "\u3000" not in first:
        return section, None
    code, name = (part.strip() for part in first.split("\u3000", 1))
    if not code.isdigit() or not name:
        return section, None
    return section, {
        "symbol": f"{code}{suffix}",
        "code": code,
        "name": name,
        "market": market,
    }


def _write_market_jsonl(
    chunks: Iterable[bytes],
    jsonl_path: Path,
    market: str,
    suffix: str,
) -> int:
    decoder = codecs.getincrementaldecoder("big5")("replace")
    buffer = ""
    section = ""
    count = 0
    with jsonl_path.open("w", encoding="utf-8") as handle:
        def consume(text: str) -> None:
            nonlocal buffer, section, count
            buffer += text
            buffer, rows = _split_complete_rows(buffer)
            for row in rows:
                section, stock = _stocks_in_row(row, section, market, suffix)
                if stock is None:
                    continue
                handle.write(json.dumps(stock, ensure_ascii=False, separators=(",", ":")))
                handle.write("\n")
                count += 1

        for chunk in chunks:
            consume(decoder.decode(chunk))
        consume(decoder.decode(b"", final=True))
    return count


def _sort_jsonl(path: Path) -> None:
    rows: list[dict[str, str]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    rows.sort(key=lambda item: item["code"])
    tmp = path.with_suffix(path.suffix + ".sorted")
    with tmp.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
            handle.write("\n")
    del rows
    gc.collect()
    os.replace(tmp, path)


def _iter_jsonl(path: Path) -> Iterator[dict[str, str]]:
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                yield json.loads(line)


def _merge_sorted(first: Path, second: Path, output_path: Path) -> int:
    """兩段都已依代碼排序，串流合併寫出，不把兩份清單同時放進一個 list。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = output_path.with_suffix(output_path.suffix + ".tmp")
    left = _iter_jsonl(first)
    right = _iter_jsonl(second)
    pending_left = next(left, None)
    pending_right = next(right, None)
    count = 0
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            if pending_left is None and pending_right is None:
                handle.write("[]")
                os.replace(tmp, output_path)
                return 0
            handle.write("[\n")
            first_item = True
            while pending_left is not None or pending_right is not None:
                take_left = pending_right is None or (
                    pending_left is not None and pending_left["code"] <= pending_right["code"]
                )
                if take_left:
                    stock = pending_left
                    pending_left = next(left, None)
                else:
                    stock = pending_right
                    pending_right = next(right, None)
                if stock is None:
                    break
                if not first_item:
                    handle.write(",\n")
                first_item = False
                dumped = json.dumps(stock, ensure_ascii=False, indent=2)
                handle.write("\n".join(f"  {line}" for line in dumped.splitlines()))
                count += 1
            handle.write("\n]")
        os.replace(tmp, output_path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return count


def _require_plausible_counts(twse_count: int, tpex_count: int) -> None:
    total = twse_count + tpex_count
    if (
        twse_count < MIN_TWSE_COUNT
        or tpex_count < MIN_TPEX_COUNT
        or total < MIN_TOTAL_COUNT
        or total > MAX_TOTAL_COUNT
    ):
        raise RuntimeError(
            f"股票清單筆數異常：上市 {twse_count}、上櫃 {tpex_count}、合計 {total}；"
            f"需要上市>={MIN_TWSE_COUNT}、上櫃>={MIN_TPEX_COUNT}、"
            f"合計 {MIN_TOTAL_COUNT}..{MAX_TOTAL_COUNT}"
        )


def build_stock_list(
    fetcher=None,
    output_path: Path | None = None,
    work_dir: Path | None = None,
    validate_counts: bool = True,
) -> int:
    """串流重建並原子寫入 stock_list.json，回傳筆數。失敗時不取代舊檔。"""
    fetch = fetcher or _default_chunks
    destination = output_path or OUTPUT_PATH
    work = work_dir or destination.parent
    work.mkdir(parents=True, exist_ok=True)
    twse_path = work / "stock_list.twse.jsonl"
    tpex_path = work / "stock_list.tpex.jsonl"
    log_memory("start")
    try:
        twse_count = _write_market_jsonl(fetch(TWSE_URL), twse_path, "TWSE", ".TW")
        logger.info("上市股票 %d 檔", twse_count)
        log_memory("twse_done")
        gc.collect()

        log_memory("tpex_start")
        tpex_count = _write_market_jsonl(fetch(TPEX_URL), tpex_path, "TPEx", ".TWO")
        logger.info("上櫃股票 %d 檔", tpex_count)
        log_memory("tpex_done")
        gc.collect()

        if validate_counts:
            _require_plausible_counts(twse_count, tpex_count)

        _sort_jsonl(twse_path)
        gc.collect()
        _sort_jsonl(tpex_path)
        gc.collect()
        count = _merge_sorted(twse_path, tpex_path, destination)
        log_memory("write_done")
        logger.info("已寫入 %s（共 %d 檔）", destination, count)
        return count
    finally:
        twse_path.unlink(missing_ok=True)
        tpex_path.unlink(missing_ok=True)
        gc.collect()


def save_stock_list(stocks: list[dict[str, str]], output_path: Path | None = None) -> Path:
    """保留給既有呼叫。寫入使用暫存檔後取代，失敗不覆蓋舊檔。"""
    destination = output_path or OUTPUT_PATH
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_suffix(destination.suffix + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(stocks, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, destination)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    logger.info("已寫入 %s（共 %d 檔）", destination, len(stocks))
    return destination


def main() -> int:
    try:
        count = build_stock_list()
        stocks = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
        codes = {item["code"] for item in stocks}
        for check in ("4306", "2243"):
            status = "OK" if check in codes else "MISSING"
            print(f"  [{status}] {check}")
        print(f"清單筆數: {count}")
        return 0
    except Exception:
        logger.exception("建立股票清單失敗")
        return 1


if __name__ == "__main__":
    sys.exit(main())
