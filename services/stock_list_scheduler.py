"""股票清單排程與啟動時自動更新。

啟動時先載入既有清單（即使過期）並立刻提供服務。重建放在背景執行緒，
失敗或被中斷後依上次嘗試時間退避，避免 Render OOM 重啟時每幾分鐘重試一次。
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parent.parent
STOCK_LIST_PATH = BACKEND_DIR / "data" / "stock_list.json"
STATE_PATH = BACKEND_DIR / "data" / "stock_list_rebuild_state.json"
SCRIPTS_DIR = BACKEND_DIR / "scripts"

TAIPEI_TZ = timezone(timedelta(hours=8))

# 第 1 次失敗等 10 分鐘，之後 30 分、1 小時、2 小時，其後 6 小時。
_BACKOFF_SECONDS = (10 * 60, 30 * 60, 60 * 60, 2 * 60 * 60, 6 * 60 * 60)
_LOCK_STALE = timedelta(minutes=20)

_thread_lock = threading.Lock()
_file_lock_path = BACKEND_DIR / "data" / "stock_list_rebuild.lock"


def backoff_seconds(failure_count: int) -> int:
    if failure_count <= 0:
        return 0
    index = min(failure_count, len(_BACKOFF_SECONDS)) - 1
    return _BACKOFF_SECONDS[index]


def _now() -> datetime:
    return datetime.now(TAIPEI_TZ)


def _read_state() -> dict:
    if not STATE_PATH.exists():
        return {}
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("無法讀取重建狀態，視為沒有失敗紀錄")
        return {}


def _write_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def note_attempt_started(now: datetime | None = None) -> dict:
    """在重活開始前就寫下嘗試。行程若被 OOM 殺掉，下次啟動仍看得到這次失敗。"""
    moment = now or _now()
    state = _read_state()
    state["failure_count"] = int(state.get("failure_count") or 0) + 1
    state["last_attempt_at"] = moment.isoformat()
    state["in_progress"] = True
    _write_state(state)
    return state


def note_attempt_succeeded(now: datetime | None = None) -> None:
    moment = now or _now()
    _write_state(
        {
            "failure_count": 0,
            "last_attempt_at": moment.isoformat(),
            "in_progress": False,
        }
    )


def note_attempt_failed(now: datetime | None = None) -> None:
    moment = now or _now()
    state = _read_state()
    state["last_attempt_at"] = state.get("last_attempt_at") or moment.isoformat()
    state["in_progress"] = False
    state["failure_count"] = int(state.get("failure_count") or 1)
    _write_state(state)


def rebuild_allowed(now: datetime | None = None) -> bool:
    state = _read_state()
    failure_count = int(state.get("failure_count") or 0)
    if failure_count <= 0 and not state.get("in_progress"):
        return True
    raw = state.get("last_attempt_at")
    if not raw:
        return True
    try:
        last = datetime.fromisoformat(raw)
    except ValueError:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=TAIPEI_TZ)
    wait = backoff_seconds(max(failure_count, 1))
    moment = now or _now()
    if moment - last < timedelta(seconds=wait):
        logger.info(
            "上次股票清單重建失敗或中斷（第 %d 次），%.0f 分鐘內不重試",
            failure_count,
            wait / 60,
        )
        return False
    return True


def _import_build_module():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    from build_stock_list import build_stock_list

    return build_stock_list


def _acquire_file_lock() -> bool:
    _file_lock_path.parent.mkdir(parents=True, exist_ok=True)
    if _file_lock_path.exists():
        age = _now() - datetime.fromtimestamp(_file_lock_path.stat().st_mtime, tz=TAIPEI_TZ)
        if age < _LOCK_STALE:
            logger.info("已有重建在進行，略過")
            return False
        _file_lock_path.unlink(missing_ok=True)
    try:
        fd = os.open(str(_file_lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        logger.info("已有重建在進行，略過")
        return False
    try:
        os.write(fd, str(os.getpid()).encode())
    finally:
        os.close(fd)
    return True


def _release_file_lock() -> None:
    _file_lock_path.unlink(missing_ok=True)


def rebuild_stock_list() -> int:
    """重建清單。已有重建在跑，或仍在退避期間，則直接返回不做事。"""
    if not _thread_lock.acquire(blocking=False):
        logger.info("本行程已有重建在進行，略過")
        return -1
    if not _acquire_file_lock():
        _thread_lock.release()
        return -1
    try:
        if not rebuild_allowed():
            return -1
        note_attempt_started()
        try:
            build_stock_list = _import_build_module()
            logger.info("開始重建股票清單...")
            build_stock_list()
        except Exception:
            note_attempt_failed()
            raise
        note_attempt_succeeded()
        from data_sources.stock_list import reload_stock_list

        count = reload_stock_list()
        logger.info("股票清單重建完成，共 %d 檔", count)
        return count
    finally:
        _release_file_lock()
        _thread_lock.release()


def stock_list_is_stale(max_age_hours: float = 24) -> bool:
    if not STOCK_LIST_PATH.exists():
        logger.info("stock_list.json 不存在，需要重建")
        return True
    mtime = datetime.fromtimestamp(STOCK_LIST_PATH.stat().st_mtime, tz=TAIPEI_TZ)
    age = _now() - mtime
    stale = age > timedelta(hours=max_age_hours)
    if stale:
        logger.info(
            "stock_list.json 已超過 %.0f 小時（最後更新: %s），需要重建",
            max_age_hours,
            mtime.strftime("%Y-%m-%d %H:%M"),
        )
    return stale


def _load_existing() -> None:
    from data_sources.stock_list import reload_stock_list

    try:
        count = reload_stock_list()
        logger.info("已載入既有股票清單 %d 檔（過期也先提供服務）", count)
    except Exception:
        logger.exception("載入既有股票清單失敗，服務仍繼續啟動")


def ensure_stock_list_fresh() -> None:
    """先用既有清單提供服務。需要更新時在背景重建，不阻塞啟動。"""
    _load_existing()
    if not stock_list_is_stale():
        return
    if not rebuild_allowed():
        return

    thread = threading.Thread(
        target=_background_rebuild,
        name="stock-list-rebuild",
        daemon=True,
    )
    thread.start()


def _background_rebuild() -> None:
    try:
        rebuild_stock_list()
    except Exception:
        logger.exception("背景重建股票清單失敗，繼續使用舊清單")


def start_scheduler(app) -> None:
    """註冊每日台股開盤前 08:00（台北時間）自動重建排程。"""
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger
    except ImportError:
        logger.warning("APScheduler 未安裝，跳過排程註冊")
        return

    scheduler = BackgroundScheduler(timezone="Asia/Taipei")

    def _job():
        with app.app_context():
            try:
                rebuild_stock_list()
            except Exception:
                logger.exception("排程重建股票清單失敗，繼續使用舊清單")

    scheduler.add_job(
        _job,
        trigger=CronTrigger(hour=8, minute=0, timezone="Asia/Taipei"),
        id="rebuild_stock_list",
        replace_existing=True,
    )
    scheduler.start()
    logger.info("已註冊排程：每日 08:00（台北時間）重建股票清單")

    @app.teardown_appcontext
    def _shutdown_scheduler(exception):
        pass

    import atexit

    atexit.register(lambda: scheduler.shutdown(wait=False))
