"""scheduler.py 单测：两阶段调度、抖动、窗口校验、退出码语义。"""

from __future__ import annotations

import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import ANY, MagicMock, call, patch

from src.config import in_window
from src.discovery import RenderHangDetected
from src.scheduler import (
    _HEALABLE_ERRORS,
    _heal_after_send_failure,
    _send_phase,
    process_friend,
    run,
)


class TestInWindow(unittest.TestCase):
    """复用 config.py 的测试，这里只测关键边界"""

    def test_cross_midnight_window(self):
        # 23:30 - 00:30 跨午夜
        now = datetime(2026, 8, 14, 0, 15)
        self.assertTrue(in_window(now, "23:30", "00:30"))

        now = datetime(2026, 8, 13, 22, 00)
        self.assertFalse(in_window(now, "23:30", "00:30"))

        now = datetime(2026, 8, 14, 1, 00)
        self.assertFalse(in_window(now, "23:30", "00:30"))

    def test_same_day_window(self):
        now = datetime(2026, 8, 13, 12, 00)
        self.assertTrue(in_window(now, "10:00", "14:00"))

        now = datetime(2026, 8, 13, 9, 00)
        self.assertFalse(in_window(now, "10:00", "14:00"))

        now = datetime(2026, 8, 13, 15, 00)
        self.assertFalse(in_window(now, "10:00", "14:00"))


class TestProcessFriend(unittest.TestCase):
    def setUp(self):
        self.page = MagicMock()
        self.cfg = {"block_resources": True}

    @patch("src.scheduler.wait_chat_ui")
    @patch("src.scheduler.wait_chat_list")
    @patch("src.scheduler.click_friend")
    @patch("src.scheduler.send_sticker")
    @patch("src.scheduler.confirm_send")
    def test_process_friend_success_sticker(
        self, mock_confirm, mock_sticker, mock_click, mock_wait_list, mock_wait_ui
    ):
        mock_wait_ui.return_value = True
        mock_click.return_value = MagicMock()
        mock_sticker.return_value = (True, "表情已发送")
        mock_confirm.return_value = (True, "确认成功")

        with patch("src.login.is_logged_in", return_value=True):
            status, sent = process_friend(self.page, self.cfg, "好友J", False)

        self.assertEqual(status, "ok")
        self.assertTrue(sent)

    @patch("src.scheduler.wait_chat_ui")
    @patch("src.scheduler.wait_chat_list")
    @patch("src.scheduler.click_friend")
    @patch("src.scheduler.send_sticker")
    @patch("src.scheduler.send_message")
    @patch("src.scheduler.confirm_send")
    def test_process_friend_fallback_to_text(
        self,
        mock_confirm,
        mock_msg,
        mock_sticker,
        mock_click,
        mock_wait_list,
        mock_wait_ui,
    ):
        mock_wait_ui.return_value = True
        mock_click.return_value = MagicMock()
        mock_sticker.return_value = (False, "表情失败")
        mock_msg.return_value = (True, "策略A 生效")
        mock_confirm.return_value = (True, "确认成功")

        with patch("src.login.is_logged_in", return_value=True):
            status, sent = process_friend(self.page, self.cfg, "好友J", False)

        self.assertEqual(status, "ok")
        self.assertTrue(sent)
        mock_msg.assert_called_once()

    @patch("src.scheduler.wait_chat_ui")
    @patch("src.scheduler.wait_chat_list")
    @patch("src.scheduler.click_friend")
    def test_process_friend_click_fails(self, mock_click, mock_wait_list, mock_wait_ui):
        mock_wait_ui.return_value = True
        mock_click.return_value = None

        with patch("src.login.is_logged_in", return_value=True):
            status, sent = process_friend(self.page, self.cfg, "好友J", False)

        self.assertEqual(status, "fail")
        self.assertFalse(sent)

    @patch("src.scheduler.wait_chat_ui")
    @patch("src.scheduler.wait_chat_list")
    def test_process_friend_logged_out(self, mock_wait_list, mock_wait_ui):
        mock_wait_ui.return_value = True

        with patch("src.login.is_logged_in", return_value=False):
            status, sent = process_friend(self.page, self.cfg, "好友J", False)

        self.assertEqual(status, "logged_out")
        self.assertFalse(sent)

    def test_process_friend_dry_run(self):
        with (
            patch("src.scheduler.wait_chat_ui", return_value=True),
            patch("src.scheduler.wait_chat_list"),
            patch("src.scheduler.click_friend", return_value=MagicMock()),
            patch("src.login.is_logged_in", return_value=True),
        ):
            status, sent = process_friend(self.page, self.cfg, "好友J", True)

        self.assertEqual(status, "ok")
        self.assertFalse(sent)

    @patch("src.scheduler.wait_chat_ui", return_value=True)
    @patch("src.scheduler.wait_chat_list", return_value=False)
    def test_process_friend_raises_on_render_hang(self, mock_wait_list, mock_wait_ui):
        """列表超时且 body 全空 → 抛 RenderHangDetected, 绝不在残缺页面上继续点击。"""
        with (
            patch("src.login.is_logged_in", return_value=True),
            patch("src.scheduler.page_render_state", return_value="blank"),
            patch("src.scheduler.click_friend") as mock_click,
            self.assertRaises(RenderHangDetected),
        ):
            process_friend(self.page, self.cfg, "好友J", False)

        mock_click.assert_not_called()


class TestHealableErrors(unittest.TestCase):
    def test_healable_errors_tuple(self):
        self.assertIn(TimeoutError, _HEALABLE_ERRORS)
        self.assertIn(OSError, _HEALABLE_ERRORS)
        self.assertIn(ConnectionError, _HEALABLE_ERRORS)
        self.assertIn(BrokenPipeError, _HEALABLE_ERRORS)


class TestRunArgumentParsing(unittest.TestCase):
    def setUp(self):
        # 防真实自愈: 用例会走到 process_account 末尾 streak_gap 检查,
        # 未打桩时会读真实 runtime 触发真实自愈(2026-09-30 实测打出脏提交)
        patcher_gap = patch(
            "src.scheduler.streak_history.trigger_if_gap_detected", return_value=False
        )
        patcher_gap.start()
        self.addCleanup(patcher_gap.stop)

    @patch("src.scheduler.sync_playwright")
    def test_force_flag(self, mock_playwright):
        p = MagicMock()
        mock_playwright.return_value.__enter__.return_value = p

        cfg = {
            "send_window": {"start": "23:30", "end": "00:30"},
            "accounts": [{"name": "main", "account": "a", "password": "b"}],
        }

        with (
            patch("sys.argv", ["spark.py", "--force"]),
            patch("src.scheduler.load_config", return_value=cfg),
            patch(
                "src.scheduler.load_state",
                return_value={"date": "2026-08-13", "sent": []},
            ),
            patch("src.scheduler.write_state"),
            patch("src.scheduler.open_session") as mock_open,
            patch("src.scheduler.wait_chat_list", return_value=True),
            patch("src.scheduler.discover_pending_friends", return_value=[]),
            patch("src.scheduler.close_session"),
            patch("src.scheduler.memory_report"),
        ):
            mock_open.return_value = (MagicMock(), MagicMock(), MagicMock())

            try:
                run()
            except SystemExit as e:
                self.assertEqual(e.code, 0)


class TestRunBrowserReuse(unittest.TestCase):
    """browser_reuse=True 时共享单个浏览器, 仅关 context, 结束后关 browser。"""

    def setUp(self):
        self.p = MagicMock()
        self.patcher_playwright = patch("src.scheduler.sync_playwright")
        self.mock_playwright = self.patcher_playwright.start()
        self.mock_playwright.return_value.__enter__.return_value = self.p
        self.cfg = {
            "send_window": {"start": "23:30", "end": "00:30"},
            "browser_reuse": True,
            "accounts": [{"name": "main", "account": "a", "password": "b"}],
        }
        self.addCleanup(self.patcher_playwright.stop)
        patcher_wait_list = patch("src.scheduler.wait_chat_list", return_value=True)
        patcher_wait_list.start()
        self.addCleanup(patcher_wait_list.stop)
        # 防真实自愈: 用例会走到 process_account 末尾 streak_gap 检查,
        # 未打桩时会读真实 runtime 触发真实自愈(2026-09-30 实测打出脏提交)
        patcher_gap = patch(
            "src.scheduler.streak_history.trigger_if_gap_detected", return_value=False
        )
        patcher_gap.start()
        self.addCleanup(patcher_gap.stop)

    @patch("src.scheduler.memory_report")
    @patch("src.scheduler.save_session_state")
    @patch("src.scheduler.process_friend", return_value=("ok", True))
    def test_reuses_shared_browser(self, mock_process, mock_save, mock_mem):
        with patch("src.scheduler.close_session") as mock_close:
            shared_browser_obj = MagicMock()

            def fake_open(p, cfg, account, browser=None):
                if browser is None:
                    return shared_browser_obj, MagicMock(), MagicMock()
                return browser, MagicMock(), MagicMock()

            with (
                patch("sys.argv", ["spark.py", "--force"]),
                patch("src.scheduler.load_config", return_value=self.cfg),
                patch("src.scheduler.available_mb", return_value=2048),
                patch(
                    "src.scheduler.load_state",
                    return_value={"date": "2026-08-13", "sent": []},
                ),
                patch("src.scheduler.write_state"),
                patch("src.scheduler.open_session", side_effect=fake_open) as mock_open,
                patch(
                    "src.scheduler.discover_pending_friends", return_value=["A", "B"]
                ),
            ):
                run()

            # 发现阶段1次 + 每好友1次 = 3 次
            self.assertEqual(mock_open.call_count, 3)
            # 好友A: browser=None(首次启动, 之后成为共享) ; 好友B: 复用共享 browser
            self.assertIsNone(mock_open.call_args_list[1].kwargs.get("browser"))
            self.assertEqual(
                mock_open.call_args_list[2].kwargs.get("browser"), shared_browser_obj
            )

            # 共4次 close: 发现阶段1次 + 每好友1次(仅关context) + 最后关共享browser
            self.assertEqual(mock_close.call_count, 4)
            # 每好友(调用1,2)仅关 context(None, fctx), 不关共享 browser
            for call in mock_close.call_args_list[1:3]:
                self.assertIsNone(call.args[0])
                self.assertIsNotNone(call.args[1])
            # 最后(调用3)关闭共享 browser
            final_call = mock_close.call_args_list[-1]
            self.assertEqual(final_call.args[0], shared_browser_obj)
            self.assertIsNone(final_call.args[1])

    @patch("src.scheduler.memory_report")
    @patch("src.scheduler.save_session_state")
    @patch("src.scheduler.process_friend", return_value=("ok", True))
    def test_recycles_shared_browser_when_memory_low(
        self, mock_process, mock_save, mock_mem
    ):
        """剩余内存低于阈值: 回收共享实例, 下个好友冷启动; 内存够则一直复用。"""
        created = []

        def fake_open(p, cfg, account, browser=None):
            if browser is None:
                nb = MagicMock()
                created.append(nb)
                return nb, MagicMock(), MagicMock()
            return browser, MagicMock(), MagicMock()

        with (
            patch("src.scheduler.close_session") as mock_close,
            patch("sys.argv", ["spark.py", "--force"]),
            patch("src.scheduler.load_config", return_value=self.cfg),
            patch("src.scheduler.available_mb", return_value=120),
            patch(
                "src.scheduler.load_state",
                return_value={"date": "2026-08-13", "sent": []},
            ),
            patch("src.scheduler.write_state"),
            patch("src.scheduler.open_session", side_effect=fake_open) as mock_open,
            patch("src.scheduler.discover_pending_friends", return_value=["A", "B"]),
        ):
            run()

        # 发现1 + 好友A冷启动1 + 回收后好友B冷启动1 = 3 次全新启动
        self.assertEqual(len(created), 3)
        # 好友B 不复用已回收的实例(否则就是"内存不够仍硬撑")
        self.assertIsNone(mock_open.call_args_list[2].kwargs.get("browser"))
        # 好友A 用的实例确实被关掉(browser, None), 不是仅关 context
        self.assertIn(call(created[1], None), mock_close.call_args_list)

    @patch("src.scheduler.memory_report")
    @patch("src.scheduler.save_session_state")
    def test_render_hang_retries_without_ai_heal(self, mock_save, mock_mem):
        """发送阶段渲染挂死: 重开会话重试一次, 且不触发 AI 自愈(与发现阶段同口径)。"""
        created = []

        def fake_open(p, cfg, account, browser=None):
            if browser is None:
                nb = MagicMock()
                created.append(nb)
                return nb, MagicMock(), MagicMock()
            return browser, MagicMock(), MagicMock()

        with (
            patch("src.scheduler.close_session"),
            patch("src.scheduler.self_heal") as mock_heal,
            patch("src.scheduler.free_page_memory"),
            patch(
                "src.scheduler.process_friend",
                side_effect=[RenderHangDetected("body 全空"), ("ok", True)],
            ),
            patch("sys.argv", ["spark.py", "--force"]),
            patch("src.scheduler.load_config", return_value=self.cfg),
            patch("src.scheduler.available_mb", return_value=2048),
            patch(
                "src.scheduler.load_state",
                return_value={"date": "2026-08-13", "sent": []},
            ),
            patch("src.scheduler.write_state"),
            patch("src.scheduler.open_session", side_effect=fake_open) as mock_open,
            patch("src.scheduler.discover_pending_friends", return_value=["A"]),
        ):
            run()

        mock_heal.assert_not_called()
        # 发现1 + 好友A首启1 + 挂死重试重建1 = 3 次全新启动
        self.assertEqual(len(created), 3)
        # 重试必须重开会话, 不能复用挂死的共享实例
        self.assertIsNone(mock_open.call_args_list[2].kwargs.get("browser"))

    @patch("src.scheduler.memory_report")
    @patch("src.scheduler.save_session_state")
    def test_critical_fail_discards_shared_browser(self, mock_save, mock_mem):
        """W1: 关键故障且 AI 自愈失败后, 故障共享浏览器必须被丢弃, 下个好友全新重建。"""
        created = []

        def fake_open(p, cfg, account, browser=None):
            if browser is None:
                nb = MagicMock()
                created.append(nb)
                return nb, MagicMock(), MagicMock()
            return browser, MagicMock(), MagicMock()

        def process_raise(page, account, name, dry_run):
            raise OSError("Target closed")

        with (
            patch("src.scheduler.close_session"),
            patch("src.scheduler.self_heal", return_value=False),
            patch("src.scheduler.dump_page", return_value=""),
            patch("src.scheduler.free_page_memory"),
            patch("src.scheduler.process_friend", side_effect=process_raise),
            patch("sys.argv", ["spark.py", "--force"]),
            patch("src.scheduler.load_config", return_value=self.cfg),
            patch(
                "src.scheduler.load_state",
                return_value={"date": "2026-08-13", "sent": []},
            ),
            patch("src.scheduler.write_state"),
            patch("src.scheduler.open_session", side_effect=fake_open) as mock_open,
            patch("src.scheduler.discover_pending_friends", return_value=["A", "B"]),
        ):
            run()

        # 7 次启动: 发现1 + A首启/重建/自愈重建(3) + B首启/重建(2) + 补扫A/B(2)
        # 核心 W1 不变式: A/B 关键失败后均走全新浏览器, 不复用故障浏览器
        self.assertEqual(len(created), 7)
        # A 与 B 首启均全新(browser=None → 新建); 好友B(发送循环最后一次)不复用故障浏览器
        self.assertIsNone(mock_open.call_args_list[4].kwargs.get("browser"))


class TestRunVerifySend(unittest.TestCase):
    """--verify-send 门禁: 对全部待续好友逐一真实发送并写入 state(防重发)。"""

    def setUp(self):
        self.p = MagicMock()
        self.patcher_playwright = patch("src.scheduler.sync_playwright")
        self.mock_playwright = self.patcher_playwright.start()
        self.mock_playwright.return_value.__enter__.return_value = self.p
        self.cfg = {
            "send_window": {"start": "23:30", "end": "00:30"},
            "accounts": [{"name": "main", "account": "a", "password": "b"}],
        }
        self.addCleanup(self.patcher_playwright.stop)
        patcher_wait_list = patch("src.scheduler.wait_chat_list", return_value=True)
        patcher_wait_list.start()
        self.addCleanup(patcher_wait_list.stop)
        # 防真实自愈: 用例会走到 process_account 末尾 streak_gap 检查,
        # 未打桩时会读真实 runtime 触发真实自愈(2026-09-30 实测打出脏提交)
        patcher_gap = patch(
            "src.scheduler.streak_history.trigger_if_gap_detected", return_value=False
        )
        patcher_gap.start()
        self.addCleanup(patcher_gap.stop)

    @patch("src.scheduler.in_window", return_value=True)
    @patch("src.scheduler.memory_report")
    @patch("src.scheduler.save_session_state")
    @patch("src.scheduler.process_friend", return_value=("ok", True))
    def test_verify_send_sends_all_pending(
        self, mock_process, mock_save, mock_mem, mock_win
    ):
        written = {}

        def fake_write(name, state):
            written.clear()
            written.update(state)

        with (
            patch("src.scheduler.close_session"),
            patch("sys.argv", ["spark.py", "--verify-send", "--no-jitter"]),
            patch("src.scheduler.load_config", return_value=self.cfg),
            patch(
                "src.scheduler.load_state",
                return_value={"date": "2026-08-13", "sent": []},
            ),
            patch("src.scheduler.write_state", side_effect=fake_write),
            patch(
                "src.scheduler.open_session",
                return_value=(MagicMock(), MagicMock(), MagicMock()),
            ),
            patch("src.scheduler.discover_pending_friends", return_value=["A", "B"]),
            self.assertRaises(SystemExit) as cm,
        ):
            run()
        self.assertEqual(cm.exception.code, 0)
        # 全部待续好友逐一真实发送并全部写入 state(含置顶强制续好友)
        self.assertEqual(mock_process.call_count, 2)
        mock_process.assert_has_calls(
            [call(ANY, ANY, "A", dry_run=False), call(ANY, ANY, "B", dry_run=False)]
        )
        self.assertEqual(written.get("sent"), ["A", "B"])

    @patch("src.scheduler.in_window", return_value=True)
    @patch("src.scheduler.memory_report")
    @patch("src.scheduler.save_session_state")
    @patch("src.scheduler.process_friend", return_value=("fail", False))
    def test_verify_send_fail_exits_1(
        self, mock_process, mock_save, mock_mem, mock_win
    ):
        with (
            patch("src.scheduler.close_session"),
            patch("sys.argv", ["spark.py", "--verify-send", "--no-jitter"]),
            patch("src.scheduler.load_config", return_value=self.cfg),
            patch(
                "src.scheduler.load_state",
                return_value={"date": "2026-08-13", "sent": []},
            ),
            patch("src.scheduler.write_state"),
            patch(
                "src.scheduler.open_session",
                return_value=(MagicMock(), MagicMock(), MagicMock()),
            ),
            patch("src.scheduler.discover_pending_friends", return_value=["A"]),
            self.assertRaises(SystemExit) as cm,
        ):
            run()
        self.assertEqual(cm.exception.code, 1)

    @patch("src.scheduler.in_window", return_value=True)
    @patch("src.scheduler.memory_report")
    @patch("src.scheduler.save_session_state")
    @patch("src.scheduler.process_friend", side_effect=[("ok", True), ("fail", False)])
    def test_verify_send_second_fail_exits_1(
        self, mock_process, mock_save, mock_mem, mock_win
    ):
        """任一待续好友发送失败, 门禁整体失败; 已成功的写入 state 防重发。"""
        written = {}

        def fake_write(name, state):
            written.clear()
            written.update(state)

        with (
            patch("src.scheduler.close_session"),
            patch("sys.argv", ["spark.py", "--verify-send", "--no-jitter"]),
            patch("src.scheduler.load_config", return_value=self.cfg),
            patch(
                "src.scheduler.load_state",
                return_value={"date": "2026-08-13", "sent": []},
            ),
            patch("src.scheduler.write_state", side_effect=fake_write),
            patch(
                "src.scheduler.open_session",
                return_value=(MagicMock(), MagicMock(), MagicMock()),
            ),
            patch("src.scheduler.discover_pending_friends", return_value=["A", "B"]),
            self.assertRaises(SystemExit) as cm,
        ):
            run()
        self.assertEqual(cm.exception.code, 1)
        self.assertEqual(written.get("sent"), ["A"])

    @patch("src.scheduler.in_window", return_value=True)
    @patch("src.scheduler.memory_report")
    @patch("src.scheduler.save_session_state")
    def test_heal_gate_sent_skips_resend(self, mock_save, mock_mem, mock_win):
        """自愈后重试: process_friend 首次抛异常, self_heal 修复后重试成功。"""
        calls = []

        def process_raise(page, account, name, dry_run):
            calls.append(name)
            if len(calls) == 1:
                raise OSError("Target closed")
            return ("ok", True)

        today = datetime.now().strftime("%Y-%m-%d")

        with (
            patch("src.scheduler.close_session"),
            patch("src.scheduler.self_heal", return_value=True),
            patch("src.scheduler.dump_page", return_value=""),
            patch("src.scheduler.free_page_memory"),
            patch("src.scheduler.process_friend", side_effect=process_raise),
            patch("sys.argv", ["spark.py", "--force"]),
            patch("src.scheduler.load_config", return_value=self.cfg),
            patch(
                "src.scheduler.load_state",
                return_value={"date": today, "sent": []},
            ),
            patch("src.scheduler.write_state"),
            patch(
                "src.scheduler.open_session",
                return_value=(MagicMock(), MagicMock(), MagicMock()),
            ),
            patch("src.scheduler.discover_pending_friends", return_value=["A"]),
        ):
            run()

        # 首次失败 + self_heal 修复后重试成功 = 2 次调用
        self.assertEqual(calls, ["A", "A"])

    @patch("src.scheduler.in_window", return_value=True)
    @patch("src.scheduler.memory_report")
    @patch("src.scheduler.save_session_state")
    @patch("src.scheduler.process_friend", return_value=("ok", True))
    def test_loop_top_skips_already_sent_in_state(
        self, mock_process, mock_save, mock_mem, mock_win
    ):
        """顺序漂移: 门禁已发送好友A(state 含 A)但 pending 仍含 A → 循环顶部跳过, 只处理 B。"""
        calls = []

        def process(page, account, name, dry_run):
            calls.append(name)
            return "ok", True

        today = datetime.now().strftime("%Y-%m-%d")

        with (
            patch("src.scheduler.close_session"),
            patch("src.scheduler.self_heal", return_value=False),
            patch("src.scheduler.free_page_memory"),
            patch("src.scheduler.process_friend", side_effect=process),
            patch("sys.argv", ["spark.py", "--force"]),
            patch("src.scheduler.load_config", return_value=self.cfg),
            patch(
                "src.scheduler.load_state",
                return_value={"date": today, "sent": ["A"]},
            ),
            patch("src.scheduler.write_state"),
            patch(
                "src.scheduler.open_session",
                return_value=(MagicMock(), MagicMock(), MagicMock()),
            ),
            patch("src.scheduler.discover_pending_friends", return_value=["A", "B"]),
        ):
            run()

        self.assertEqual(calls, ["B"], "A 已在 state 中应跳过, 不重复发送")


class TestRunDefaultBrowser(unittest.TestCase):
    """reuse=False 路径: 每好友独立浏览器, 每次都全新启动。"""

    def setUp(self):
        self.p = MagicMock()
        self.patcher_playwright = patch("src.scheduler.sync_playwright")
        self.mock_playwright = self.patcher_playwright.start()
        self.mock_playwright.return_value.__enter__.return_value = self.p
        self.cfg = {
            "send_window": {"start": "23:30", "end": "00:30"},
            "browser_reuse": False,
            "accounts": [{"name": "main", "account": "a", "password": "b"}],
        }
        self.addCleanup(self.patcher_playwright.stop)
        patcher_wait_list = patch("src.scheduler.wait_chat_list", return_value=True)
        patcher_wait_list.start()
        self.addCleanup(patcher_wait_list.stop)
        # 防真实自愈: 用例会走到 process_account 末尾 streak_gap 检查,
        # 未打桩时会读真实 runtime 触发真实自愈(2026-09-30 实测打出脏提交)
        patcher_gap = patch(
            "src.scheduler.streak_history.trigger_if_gap_detected", return_value=False
        )
        patcher_gap.start()
        self.addCleanup(patcher_gap.stop)

    @patch("src.scheduler.memory_report")
    @patch("src.scheduler.save_session_state")
    @patch("src.scheduler.process_friend", return_value=("ok", True))
    def test_default_mode_launches_fresh_browser_per_friend(
        self, mock_process, mock_save, mock_mem
    ):
        with patch("src.scheduler.close_session"):

            def fake_open(p, cfg, account, browser=None):
                self.assertIsNone(browser, "默认模式不得复用浏览器")
                return MagicMock(), MagicMock(), MagicMock()

            with (
                patch("sys.argv", ["spark.py", "--force"]),
                patch("src.scheduler.load_config", return_value=self.cfg),
                patch(
                    "src.scheduler.load_state",
                    return_value={"date": "2026-08-13", "sent": []},
                ),
                patch("src.scheduler.write_state"),
                patch("src.scheduler.open_session", side_effect=fake_open) as mock_open,
                patch(
                    "src.scheduler.discover_pending_friends", return_value=["A", "B"]
                ),
            ):
                run()

            # 发现阶段 + 每好友各一次 = 3 次
            self.assertEqual(mock_open.call_count, 3)
            for call in mock_open.call_args_list:
                self.assertIsNone(call.kwargs.get("browser"))


class TestHasLoginState(unittest.TestCase):
    """调度判据: 有有效登录态(storage 有未过期 douyin cookie)即视为可处理账号。"""

    @staticmethod
    def _storage(expires_after_sec: float, domain: str = ".douyin.com"):
        import json
        import tempfile
        import time

        d = tempfile.mkdtemp()
        p = Path(d) / "storage.json"
        p.write_text(
            json.dumps(
                {
                    "cookies": [
                        {
                            "name": "sessionid",
                            "domain": domain,
                            "expires": time.time() + expires_after_sec,
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        return str(p)

    def _check(self, storage_path: str):
        with patch(
            "src.scheduler.get_account_storage_file", return_value=Path(storage_path)
        ):
            from src.scheduler import has_login_state

            return has_login_state({"name": "main"})

    def test_valid_cookie_returns_true(self):
        self.assertTrue(
            self._check(self._storage(3600)), "未过期 douyin cookie 应判定有登录态"
        )

    def test_expired_cookie_returns_false(self):
        self.assertFalse(
            self._check(self._storage(-3600)), "过期 cookie 应判定无登录态"
        )

    def test_missing_file_returns_false(self):
        self.assertFalse(
            self._check("/nonexistent/storage.json"), "无文件应判定无登录态"
        )

    def test_non_douyin_domain_returns_false(self):
        self.assertFalse(
            self._check(self._storage(3600, domain=".example.com")),
            "非 douyin 域 cookie 不应判定为登录态",
        )


class TestHealAfterSendFailure(unittest.TestCase):
    """发送静默失败(不抛异常)时的自愈兜底 —— except 分支覆盖不到的盲区。"""

    def test_triggers_heal_when_not_yet_healed(self):
        with patch("src.scheduler.self_heal", return_value=True) as heal:
            self.assertTrue(_heal_after_send_failure("好友A", False))
            heal.assert_called_once()
            self.assertEqual(heal.call_args[0][0], "process_friend")

    def test_skips_heal_when_already_healed(self):
        with patch("src.scheduler.self_heal") as heal:
            self.assertTrue(_heal_after_send_failure("好友A", True))
            heal.assert_not_called()

    def test_returns_false_when_heal_fails(self):
        with patch("src.scheduler.self_heal", return_value=False):
            self.assertFalse(_heal_after_send_failure("好友A", False))


class TestHealAfterSendFailurePassesScreenshot(unittest.TestCase):
    """自愈必须在关页前拿到截图 —— 否则页面改版场景失去视觉诊断线索。"""

    def test_screenshot_passed_when_page_alive(self):
        page = MagicMock()
        with (
            patch("src.scheduler.dump_page", return_value="/tmp/shot.png") as dump,
            patch("src.scheduler.self_heal", return_value=True) as heal,
        ):
            self.assertTrue(_heal_after_send_failure("好友A", False, page))
            dump.assert_called_once_with(page)
            self.assertEqual(
                heal.call_args.kwargs.get("screenshot_path"), "/tmp/shot.png"
            )

    def test_no_screenshot_when_page_missing(self):
        with patch("src.scheduler.self_heal", return_value=True) as heal:
            self.assertTrue(_heal_after_send_failure("好友A", False, None))
            self.assertEqual(heal.call_args.kwargs.get("screenshot_path"), "")


class TestSilentFailureHealRetry(unittest.TestCase):
    """静默失败自愈的重试上限。

    回归 2026-09-27 a2ffdfb: 发送持续返回 fail 时, `_heal_after_send_failure` 在
    ai_healed=True 下恒返回 True, 缺 `not ai_healed` 门会让 while True 无限重开会话。
    """

    def test_heal_success_retries_send_only_once(self):
        state = {"date": "2026-10-01", "sent": []}
        process = MagicMock(side_effect=[("fail", False), ("fail", False)])
        with (
            patch("src.scheduler.open_session") as mock_open,
            patch("src.scheduler.process_friend", process),
            patch("src.scheduler.self_heal", return_value=True) as mock_heal,
            patch("src.scheduler.dump_page", return_value=""),
            patch("src.scheduler.save_session_state"),
            patch("src.scheduler.close_session"),
            patch("src.scheduler.free_page_memory"),
            patch("src.scheduler.memory_report"),
            patch("src.scheduler.available_mb", return_value=2048),
            patch("src.scheduler.write_state"),
        ):
            mock_open.return_value = (MagicMock(), MagicMock(), MagicMock())
            ok, fail, failed = _send_phase(
                None, {"browser_reuse": False}, {"name": "main"}, state, ["A"], False
            )

        self.assertEqual(
            process.call_count, 2, "自愈一次后仍失败必须收手, 不能无限重开会话"
        )
        self.assertEqual(mock_heal.call_count, 1, "同一好友同轮不重复烧 API")
        self.assertEqual(mock_open.call_count, 2)
        self.assertEqual((ok, fail, failed), (0, 1, ["A"]))


class TestDiscoverWithHangRetry(unittest.TestCase):
    """P3 三态判别: 渲染挂死(body 空)重开重试, 不触发 AI 自愈(2026-09-30 事故)。"""

    def _call(self):
        from src.scheduler import _discover_with_hang_retry

        return _discover_with_hang_retry(
            None, {}, {"name": "main"}, {"date": "d", "sent": []}, "d", False, False
        )

    def test_success_first_try(self):
        with (
            patch("src.scheduler.open_session", return_value=(1, 2, 3)) as mos,
            patch("src.scheduler.wait_chat_list", return_value=True),
            patch("src.scheduler.discover_pending_friends", return_value=["甲"]),
            patch("src.scheduler.save_session_state") as msave,
            patch("src.scheduler.close_session") as mclose,
            patch("src.scheduler.memory_report"),
        ):
            pending, rc = self._call()
        self.assertEqual((pending, rc), (["甲"], 0))
        mos.assert_called_once()
        msave.assert_called_once()
        mclose.assert_called_once()

    def test_render_hang_then_success(self):
        with (
            patch("src.scheduler.open_session", return_value=(1, 2, 3)) as mos,
            patch("src.scheduler.wait_chat_list", side_effect=[False, True]),
            patch("src.scheduler.page_render_state", side_effect=["blank", "content"]),
            patch("src.scheduler.discover_pending_friends", return_value=["甲"]),
            patch("src.scheduler.save_session_state"),
            patch("src.scheduler.close_session"),
            patch("src.scheduler.memory_report"),
        ):
            pending, rc = self._call()
        self.assertEqual((pending, rc), (["甲"], 0))
        self.assertEqual(mos.call_count, 2, "挂死一次后应重开会话")

    def test_render_hang_exhausted_returns_1(self):
        with (
            patch("src.scheduler.open_session", return_value=(1, 2, 3)) as mos,
            patch("src.scheduler.wait_chat_list", return_value=False),
            patch("src.scheduler.page_render_state", return_value="blank"),
            patch("src.scheduler.discover_pending_friends") as mdis,
            patch("src.scheduler.close_session"),
            patch("src.scheduler.memory_report"),
        ):
            pending, rc = self._call()
        self.assertEqual((pending, rc), ([], 1))
        self.assertEqual(mos.call_count, 3, "首次+2次重开")
        mdis.assert_not_called()
        self.assertEqual(mdis.call_count, 0)

    def test_general_exception_returns_1(self):
        with (
            patch("src.scheduler.open_session", side_effect=RuntimeError("boom")),
            patch("src.scheduler.close_session") as mclose,
            patch("src.scheduler.memory_report"),
        ):
            pending, rc = self._call()
        self.assertEqual((pending, rc), ([], 1))
        mclose.assert_called_once()


class TestCoverageCheckHook(unittest.TestCase):
    """P5 发现覆盖对照: 缺失→自愈成功→rc=3 冷启动重跑; 冷却中仅告警。"""

    def test_no_missing_no_heal(self):
        with (
            patch(
                "src.scheduler.streak_history.check_recent_coverage", return_value=[]
            ),
            patch("src.scheduler.self_heal") as mheal,
        ):
            rc = self._invoke(["甲"])
        self.assertEqual(rc, 0)
        mheal.assert_not_called()

    def test_missing_heal_success_returns_3(self):
        with (
            patch(
                "src.scheduler.streak_history.check_recent_coverage",
                return_value=["乙"],
            ),
            patch(
                "src.scheduler.streak_history.coverage_heal_on_cooldown",
                return_value=False,
            ),
            patch("src.scheduler.streak_history.record_coverage_heal") as mrec,
            patch("src.scheduler.self_heal", return_value=True) as mheal,
        ):
            rc = self._invoke(["甲"])
        self.assertEqual(rc, 3)
        mrec.assert_called_once_with("main")
        mheal.assert_called_once()

    def test_missing_on_cooldown_warns_only(self):
        with (
            patch(
                "src.scheduler.streak_history.check_recent_coverage",
                return_value=["乙"],
            ),
            patch(
                "src.scheduler.streak_history.coverage_heal_on_cooldown",
                return_value=True,
            ),
            patch("src.scheduler.streak_history.record_coverage_heal") as mrec,
            patch("src.scheduler.self_heal") as mheal,
        ):
            rc = self._invoke(["甲"])
        self.assertEqual(rc, 0)
        mrec.assert_not_called()
        mheal.assert_not_called()

    def test_heal_fail_continues(self):
        with (
            patch(
                "src.scheduler.streak_history.check_recent_coverage",
                return_value=["乙"],
            ),
            patch(
                "src.scheduler.streak_history.coverage_heal_on_cooldown",
                return_value=False,
            ),
            patch("src.scheduler.streak_history.record_coverage_heal"),
            patch("src.scheduler.self_heal", return_value=False),
        ):
            rc = self._invoke(["甲"])
        self.assertEqual(rc, 0)

    def test_heal_raises_continues(self):
        """自愈抛异常不得中断发送: 门禁捕获后按本次发现结果继续(rc=0)。"""
        with (
            patch(
                "src.scheduler.streak_history.check_recent_coverage",
                return_value=["乙"],
            ),
            patch(
                "src.scheduler.streak_history.coverage_heal_on_cooldown",
                return_value=False,
            ),
            patch("src.scheduler.streak_history.record_coverage_heal"),
            patch("src.scheduler.self_heal", side_effect=RuntimeError("boom")),
        ):
            rc = self._invoke(["甲"])
        self.assertEqual(rc, 0)

    def _invoke(self, pending):
        """直接调用 _coverage_gate(P5 已抽成纯函数, 返回 0 或 3)。"""
        from src.scheduler import _coverage_gate

        return _coverage_gate("main", pending, {"date": "d", "sent": []})


if __name__ == "__main__":
    unittest.main()
