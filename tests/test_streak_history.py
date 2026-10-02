"""streak_history.py 单测: P5 发现覆盖对照、冷却、近3天已续好友提取。"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from src import streak_history


class TestCoverage(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self._olds = (
            streak_history.HISTORY_FILE,
            streak_history._COVERAGE_COOLDOWN_SEC,
        )
        streak_history.HISTORY_FILE = self.root / "runtime" / "streak_history.json"

    def tearDown(self):
        streak_history.HISTORY_FILE, streak_history._COVERAGE_COOLDOWN_SEC = self._olds
        self.tmpdir.cleanup()

    def _write_history(self, records: dict):
        # load_history(account) 按 per-account 文件读取(streak_history_main.json),
        # 必须写入 _history_file("main") 而非 HISTORY_FILE 本身。
        hf = streak_history._history_file("main")
        hf.parent.mkdir(parents=True, exist_ok=True)
        hf.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    def test_recent_renewed_only_discovered_and_sent(self):
        from datetime import datetime, timedelta

        d1 = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        d2 = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
        self._write_history(
            {
                d1: {
                    "discovered": ["甲", "乙"],
                    "sent": ["甲"],
                    "failed": ["乙"],
                },
                d2: {
                    "discovered": ["丙"],
                    "sent": ["丙"],
                    "failed": [],
                },
            }
        )
        names = streak_history.recent_renewed_friends("main", days=3)
        # 按日期升序(d2 丙 在 d1 甲 之前), 只 discovered∩sent, 已漏发的乙不算
        self.assertEqual(names, ["丙", "甲"], "只 discovered∩sent, 已漏发的乙不算")

    def test_recent_renewed_excludes_today(self):
        from datetime import datetime

        today = datetime.now().strftime("%Y-%m-%d")
        self._write_history(
            {today: {"discovered": ["甲"], "sent": ["甲"], "failed": []}}
        )
        self.assertEqual(streak_history.recent_renewed_friends("main", days=3), [])

    def test_check_recent_coverage_missing(self):
        from datetime import datetime, timedelta

        d1 = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        self._write_history(
            {
                d1: {
                    "discovered": ["甲", "乙"],
                    "sent": ["甲", "乙"],
                    "failed": [],
                }
            }
        )
        missing = streak_history.check_recent_coverage("main", ["甲"])
        self.assertEqual(missing, ["乙"])

    def test_check_recent_coverage_sent_today_not_missing(self):
        from datetime import datetime, timedelta

        d1 = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        self._write_history({d1: {"discovered": ["甲"], "sent": ["甲"], "failed": []}})
        # 今日已发送的也不算缺失(today_seen 传入含已发送名单)
        self.assertEqual(streak_history.check_recent_coverage("main", ["甲"]), [])

    def test_no_history_no_missing(self):
        self.assertEqual(streak_history.check_recent_coverage("main", ["甲"]), [])

    def test_coverage_cooldown_lifecycle(self):
        self.assertFalse(streak_history.coverage_heal_on_cooldown("main"))
        streak_history.record_coverage_heal("main")
        self.assertTrue(streak_history.coverage_heal_on_cooldown("main"))
        # 过期冷却
        f = streak_history._coverage_cooldown_file("main")
        f.write_text(str(time.time() - 86401), encoding="utf-8")
        self.assertFalse(streak_history.coverage_heal_on_cooldown("main"))

    def test_cooldown_is_per_account(self):
        streak_history.record_coverage_heal("main")
        self.assertFalse(streak_history.coverage_heal_on_cooldown("qyf"))


if __name__ == "__main__":
    unittest.main()
