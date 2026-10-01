"""health_check.py 单测: 检查逻辑与告警行为(纯函数, 不依赖真实 runtime)。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from src import health_check


class TestHealthCheck(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.old = (
            health_check.STATE_FILE,
            health_check.LOG_FILE,
            health_check.CONFIG_FILE,
            health_check.FAIL_MARKER,
        )
        health_check.STATE_FILE = self.root / "state.json"
        health_check.LOG_FILE = self.root / "spark.log"
        health_check.CONFIG_FILE = self.root / "config.json"
        health_check.FAIL_MARKER = self.root / ".health_failed"

    def tearDown(self):
        (
            health_check.STATE_FILE,
            health_check.LOG_FILE,
            health_check.CONFIG_FILE,
            health_check.FAIL_MARKER,
        ) = self.old
        self.tmpdir.cleanup()

    def _today(self):
        return health_check.today()

    def _write_state(self, day=None):
        health_check.STATE_FILE.write_text(
            json.dumps({"date": day or self._today(), "sent": []}), encoding="utf-8"
        )

    def _write_log(self, complete=True):
        lines = [f"[{self._today()} 00:00:01] [wait] 聊天列表已就绪"]
        if complete:
            # 生产真实格式(scheduler.py): 多账号串行收尾带账号名
            lines.append(
                f"[{self._today()} 00:00:10] ==== 账号 main 完成: 发送 1 个 / 失败 0 个 ===="
            )
        else:
            lines.append(f"[{self._today()} 00:00:10] [heal] 自愈后重试失败, 返回码 3")
        health_check.LOG_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # ---- 单项检查 ----

    def test_state_missing(self):
        ok, _ = health_check.check_state_date()
        self.assertFalse(ok)

    def test_state_stale_date(self):
        self._write_state(day="2000-01-01")
        ok, _ = health_check.check_state_date()
        self.assertFalse(ok)

    def test_state_today_ok(self):
        self._write_state()
        ok, _ = health_check.check_state_date()
        self.assertTrue(ok)

    def test_multi_account_state_all_ok(self):
        """多账号: 逐账号 state 文件校验, 全部 date==今天 才健康。"""
        health_check.CONFIG_FILE.write_text(
            json.dumps(
                {
                    "accounts": [
                        {"name": "a", "state_file": "state_a.json"},
                        {"name": "b"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        for fn in ("state_a.json", "state_b.json"):
            (self.root / fn).write_text(
                json.dumps({"date": self._today(), "sent": []}), encoding="utf-8"
            )
        ok, msg = health_check.check_state_date()
        self.assertTrue(ok, msg)

    def test_multi_account_state_stale_detected(self):
        """多账号: 非 main 账号 state 停在昨天必须 FAIL(静默漏检回归防护)。"""
        health_check.CONFIG_FILE.write_text(
            json.dumps({"accounts": [{"name": "a"}, {"name": "b"}]}),
            encoding="utf-8",
        )
        (self.root / "state_a.json").write_text(
            json.dumps({"date": self._today(), "sent": []}), encoding="utf-8"
        )
        (self.root / "state_b.json").write_text(
            json.dumps({"date": "2000-01-01", "sent": []}), encoding="utf-8"
        )
        ok, msg = health_check.check_state_date()
        self.assertFalse(ok)
        self.assertIn("[b]", msg)

    def test_log_missing(self):
        ok, _ = health_check.check_log_has_today()
        self.assertFalse(ok)

    def test_log_no_today(self):
        health_check.LOG_FILE.write_text("[2000-01-01 00:00:01] x\n", encoding="utf-8")
        ok, _ = health_check.check_log_has_today()
        self.assertFalse(ok)

    def test_log_today_complete(self):
        self._write_log(complete=True)
        ok, _ = health_check.check_log_has_today()
        self.assertTrue(ok)

    def test_log_today_no_pending(self):
        # 生产真实格式: 日期插在中间「今日(2026-08-15)没有需要续火花的好友」
        health_check.LOG_FILE.write_text(
            f"[{self._today()} 00:00:01] 今日({self._today()})没有需要续火花的好友, 程序结束\n",
            encoding="utf-8",
        )
        ok, _ = health_check.check_log_has_today()
        self.assertTrue(ok)

    def test_no_pending_mark_matches_production_line(self):
        """防漂移: 无待续标记必须是生产日志行的子串(scheduler.py 输出格式)。"""
        prod_line = f"[{self._today()} 00:00:01] 今日({self._today()})没有需要续火花的好友, 程序结束"
        self.assertIn(health_check._NO_PENDING_MARK, prod_line)

    def test_complete_mark_matches_production_line(self):
        """防漂移: 收尾标记/统计正则必须匹配生产日志行(多账号带账号名)。"""
        prod_line = f"[{self._today()} 00:00:10] ==== 账号 13800138000 完成: 发送 10 个 / 失败 2 个 ===="
        self.assertIn(health_check._COMPLETE_MARK, prod_line)
        self.assertIsNotNone(health_check._COMPLETE_RE.search(prod_line))
        self.assertEqual(
            health_check._ACCOUNT_RE.search(prod_line).group(1), "13800138000"
        )

    def test_log_multi_account_earlier_failure_detected(self):
        """多账号: 前一个账号漏发不能被后一个账号的正常收尾掩盖。"""
        self._write_state()
        day = self._today()
        lines = [
            f"[{day} 00:01:00] 【好友JA】处理失败(不中断其他好友)",
            f"[{day} 00:02:00] ==== 账号 main 完成: 发送 2 个 / 失败 1 个 ====",
            f"[{day} 00:03:00] ==== 账号 13800138000 完成: 发送 10 个 / 失败 0 个 ====",
        ]
        health_check.LOG_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        ok, msg = health_check.check_log_has_today()
        self.assertFalse(ok)
        self.assertIn("好友JA", msg)

    def test_log_cold_restart_uses_last_stats_per_account(self):
        """同一账号冷启动重跑: 取最后一次统计, 自愈重试成功后不误报。"""
        self._write_state()
        day = self._today()
        lines = [
            f"[{day} 00:01:00] ==== 账号 main 完成: 发送 0 个 / 失败 3 个 ====",
            f"[{day} 00:05:00] ==== 账号 main 完成: 发送 3 个 / 失败 0 个 ====",
        ]
        health_check.LOG_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        ok, msg = health_check.check_log_has_today()
        self.assertTrue(ok, msg)

    def test_log_today_without_finish(self):
        self._write_log(complete=False)
        ok, _ = health_check.check_log_has_today()
        self.assertFalse(ok)

    # ---- main() 退出码与告警 ----

    def test_main_exit_zero_when_healthy(self):
        self._write_state()
        self._write_log()
        with patch("sys.argv", ["health_check.py", "--quiet"]):
            self.assertEqual(health_check.main(), 0)

    def test_main_exit_one_when_failed(self):
        with (
            patch("sys.argv", ["health_check.py", "--quiet"]),
            patch("src.health_check.notify"),
        ):
            self.assertEqual(health_check.main(), 1)

    def test_main_writes_fail_marker(self):
        self._write_state(day="2000-01-01")
        self._write_log()
        with (
            patch("sys.argv", ["health_check.py", "--quiet"]),
            patch("src.health_check.notify"),
        ):
            self.assertEqual(health_check.main(), 1)
        self.assertTrue(health_check.FAIL_MARKER.is_file())

    def test_recovery_clears_marker(self):
        self._write_state(day="2000-01-01")
        self._write_log()
        with (
            patch("sys.argv", ["health_check.py", "--quiet"]),
            patch("src.health_check.notify"),
        ):
            self.assertEqual(health_check.main(), 1)
        self.assertTrue(health_check.FAIL_MARKER.is_file())
        # 恢复健康 → 清除标记
        self._write_state()
        with patch("sys.argv", ["health_check.py", "--quiet"]):
            self.assertEqual(health_check.main(), 0)
        self.assertFalse(health_check.FAIL_MARKER.is_file())

    def test_notify_only_on_change_skips_repeat(self):
        self._write_state(day="2000-01-01")
        self._write_log()
        with (
            patch(
                "sys.argv", ["health_check.py", "--quiet", "--notify-only-on-change"]
            ),
            patch("src.health_check.notify") as mock_notify,
        ):
            self.assertEqual(health_check.main(), 1)
            self.assertEqual(mock_notify.call_count, 1)
            self.assertEqual(health_check.main(), 1)
            self.assertEqual(mock_notify.call_count, 1, "连续失败不应重复提醒")

    def test_notify_cmd_read_from_config(self):
        health_check.CONFIG_FILE.write_text(
            json.dumps({"notify_cmd": "echo hi > /dev/null"}), encoding="utf-8"
        )
        self.assertEqual(health_check.load_notify_cmd(), "echo hi > /dev/null")

    def test_notify_cmd_missing_returns_none(self):
        self.assertIsNone(health_check.load_notify_cmd())


class TestHeadedConfigCheck(unittest.TestCase):
    """P1: 有头模式配置断言(2026-09-30 事故: 板子 config.json 丢两键)。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.old_config = health_check.CONFIG_FILE
        health_check.CONFIG_FILE = self.root / "config.json"

    def tearDown(self):
        health_check.CONFIG_FILE = self.old_config
        self.tmpdir.cleanup()

    def _cfg(self, cfg):
        health_check.CONFIG_FILE.write_text(json.dumps(cfg), encoding="utf-8")
        return health_check.check_headed_config()

    def test_missing_config_skips(self):
        ok, _ = health_check.check_headed_config()
        self.assertTrue(ok)

    def test_correct_headed_config_ok(self):
        ok, _ = self._cfg({"headless": False, "display": ":99"})
        self.assertTrue(ok)

    def test_missing_keys_fails(self):
        ok, msg = self._cfg({"send_window": {}})
        self.assertFalse(ok)
        self.assertIn("headless", msg)

    def test_headless_true_fails(self):
        ok, _ = self._cfg({"headless": True, "display": ":99"})
        self.assertFalse(ok)


class TestXvfbCheck(unittest.TestCase):
    def test_skips_without_systemctl(self):
        with patch("src.health_check.shutil.which", return_value=None):
            ok, msg = health_check.check_xvfb_display()
        self.assertTrue(ok)
        self.assertIn("跳过", msg)

    def test_active_ok(self):
        with (
            patch("src.health_check.shutil.which", return_value="/usr/bin/systemctl"),
            patch(
                "src.health_check.subprocess.run",
                return_value=MagicMock(returncode=0, stdout="active\n", stderr=""),
            ),
        ):
            ok, _ = health_check.check_xvfb_display()
        self.assertTrue(ok)

    def test_inactive_fails(self):
        with (
            patch("src.health_check.shutil.which", return_value="/usr/bin/systemctl"),
            patch(
                "src.health_check.subprocess.run",
                return_value=MagicMock(returncode=3, stdout="inactive\n", stderr=""),
            ),
        ):
            ok, msg = health_check.check_xvfb_display()
        self.assertFalse(ok)
        self.assertIn("xvfb", msg)


class TestWorklogDriftCheck(unittest.TestCase):
    """记档对账项: 默认关(板子开了会被自愈基线刷成天天误报)。"""

    def test_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            ok, msg = health_check.check_worklog_drift()
        self.assertTrue(ok)
        self.assertIn("未启用", msg)

    def test_enabled_but_tool_missing_skips(self):
        with tempfile.TemporaryDirectory() as tmpd:
            with (
                patch.dict(os.environ, {"HEALTH_WORKLOG_DRIFT": "1"}),
                patch("src.health_check.BASE_DIR", Path(tmpd)),
            ):
                ok, msg = health_check.check_worklog_drift()
            self.assertTrue(ok)
            self.assertIn("跳过", msg)

    def test_enabled_reports_debt_as_fail(self):
        proc = MagicMock(
            returncode=1, stdout="", stderr="  - 2026-10-02 abc123 refactor: 换引擎"
        )
        with (
            patch.dict(os.environ, {"HEALTH_WORKLOG_DRIFT": "1"}),
            patch("src.health_check.subprocess.run", return_value=proc),
        ):
            ok, msg = health_check.check_worklog_drift()
        self.assertFalse(ok)
        self.assertIn("abc123", msg)


if __name__ == "__main__":
    unittest.main()
