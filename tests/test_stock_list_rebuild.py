"""股票清單重建：格式、失敗不覆蓋、連續失敗會退避。"""

from __future__ import annotations

import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR / "scripts"))
sys.path.insert(0, str(BACKEND_DIR))

import build_stock_list as build  # noqa: E402
import services.stock_list_scheduler as sched  # noqa: E402


def _page(section_rows: list[tuple[str, str]], extra_section: str = "特別股") -> bytes:
    parts = [
        "<TABLE class='h4'>",
        "<tr><td>有價證券代號及名稱 </td><td>ISIN</td></tr>",
        "<tr><td colspan=7 ><B> 股票 <B> </td></tr>",
    ]
    for code, name in section_rows:
        parts.append(f"<tr><td>{code}\u3000{name}</td><td>TW000</td></tr>")
    parts.append(f"<tr><td colspan=7>{extra_section}</td></tr>")
    parts.append("<tr><td>9999A\u3000不應收入</td><td>x</td></tr>")
    parts.append("</TABLE>")
    return "".join(parts).encode("big5")


class RebuildFormatTests(unittest.TestCase):
    def test_format_and_count_match_previous_rules(self) -> None:
        twse = _page([("1101", "台泥"), ("2330", "台積電")])
        tpex = _page([("4306", "上櫃甲"), ("1240", "上櫃乙")])
        pages = {build.TWSE_URL: twse, build.TPEX_URL: tpex}

        def fetch(url: str):
            data = pages[url]
            for index in range(0, len(data), 40):
                yield data[index : index + 40]

        output = Path(self._tmp()) / "stock_list.json"
        count = build.build_stock_list(
            fetcher=fetch,
            output_path=output,
            work_dir=output.parent,
            validate_counts=False,
        )
        text = output.read_text(encoding="utf-8")
        data = json.loads(text)
        self.assertEqual(count, 4)
        self.assertEqual(text, json.dumps(data, ensure_ascii=False, indent=2))
        self.assertEqual([item["code"] for item in data], ["1101", "1240", "2330", "4306"])
        self.assertEqual(data[0]["symbol"], "1101.TW")
        self.assertEqual(data[0]["market"], "TWSE")
        self.assertEqual(data[1]["symbol"], "1240.TWO")
        self.assertEqual(data[1]["market"], "TPEx")
        self.assertTrue(all(set(item) == {"symbol", "code", "name", "market"} for item in data))

    def test_failed_rebuild_keeps_old_file(self) -> None:
        output = Path(self._tmp()) / "stock_list.json"
        output.write_text('[{"symbol":"1101.TW","code":"1101","name":"台泥","market":"TWSE"}]', encoding="utf-8")
        twse = _page([("2330", "台積電")])

        def fetch(url: str):
            if url == build.TPEX_URL:
                raise RuntimeError("上櫃中斷")
            data = twse
            yield data

        with self.assertRaises(RuntimeError):
            build.build_stock_list(fetcher=fetch, output_path=output, work_dir=output.parent)
        self.assertIn("台泥", output.read_text(encoding="utf-8"))
        self.assertNotIn("台積電", output.read_text(encoding="utf-8"))

    def test_too_few_rows_keeps_old_file(self) -> None:
        output = Path(self._tmp()) / "stock_list.json"
        original = '[{"symbol":"1101.TW","code":"1101","name":"台泥","market":"TWSE"}]'
        output.write_text(original, encoding="utf-8")
        pages = {
            build.TWSE_URL: _page([("2330", "台積電")]),
            build.TPEX_URL: _page([]),
        }

        def fetch(url: str):
            yield pages[url]

        with self.assertRaises(RuntimeError) as caught:
            build.build_stock_list(fetcher=fetch, output_path=output, work_dir=output.parent)
        self.assertIn("筆數異常", str(caught.exception))
        self.assertEqual(output.read_text(encoding="utf-8"), original)

    def _tmp(self) -> str:
        import tempfile

        directory = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(directory, ignore_errors=True))
        return directory


class BackoffTests(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile

        self.directory = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.directory, ignore_errors=True))
        self._old = {
            "state": sched.STATE_PATH,
            "stock": sched.STOCK_LIST_PATH,
            "lock": sched._file_lock_path,
        }
        sched.STATE_PATH = self.directory / "state.json"
        sched.STOCK_LIST_PATH = self.directory / "stock_list.json"
        sched._file_lock_path = self.directory / "rebuild.lock"
        sched.STOCK_LIST_PATH.write_text("[]", encoding="utf-8")

    def tearDown(self) -> None:
        sched.STATE_PATH = self._old["state"]
        sched.STOCK_LIST_PATH = self._old["stock"]
        sched._file_lock_path = self._old["lock"]

    def test_repeated_failures_do_not_retry_immediately(self) -> None:
        calls = {"n": 0}

        def boom():
            calls["n"] += 1
            raise RuntimeError("killed")

        original = sched._import_build_module
        sched._import_build_module = lambda: boom
        start = sched._now()
        try:
            with self.assertRaises(RuntimeError):
                sched.rebuild_stock_list()
            self.assertEqual(calls["n"], 1)
            self.assertEqual(sched.rebuild_stock_list(), -1)
            self.assertEqual(calls["n"], 1)
            state = json.loads(sched.STATE_PATH.read_text(encoding="utf-8"))
            self.assertEqual(state["failure_count"], 1)
            self.assertFalse(state["in_progress"])
            self.assertFalse(sched.rebuild_allowed(start + timedelta(minutes=9)))
            self.assertTrue(sched.rebuild_allowed(start + timedelta(minutes=11)))
            sched.note_attempt_started(start + timedelta(minutes=11))
            self.assertFalse(sched.rebuild_allowed(start + timedelta(minutes=20)))
            self.assertTrue(sched.rebuild_allowed(start + timedelta(minutes=11 + 31)))
        finally:
            sched._import_build_module = original

    def test_startup_uses_stale_file_and_skips_when_backing_off(self) -> None:
        sched.STOCK_LIST_PATH.write_text('[{"code":"1101"}]', encoding="utf-8")
        old = sched._now() - timedelta(days=3)
        stamp = old.timestamp()
        __import__("os").utime(sched.STOCK_LIST_PATH, (stamp, stamp))
        sched.note_attempt_started(sched._now())
        sched.note_attempt_failed(sched._now())
        started: list[object] = []

        class _FakeThread:
            def __init__(self, target, name, daemon):
                started.append(target)

            def start(self) -> None:
                return None

        original = sched.threading.Thread
        sched.threading.Thread = _FakeThread
        try:
            self.assertTrue(sched.stock_list_is_stale())
            sched.ensure_stock_list_fresh()
            self.assertEqual(started, [])
        finally:
            sched.threading.Thread = original


if __name__ == "__main__":
    unittest.main()
