"""sender.py 单测：表情/文字发送、确认、好友定位点击。"""

from __future__ import annotations

import itertools
import unittest
from unittest.mock import MagicMock, patch

from src.sender import (
    click_friend,
    confirm_send,
    press_enter,
    send_message,
    send_sticker,
    synthetic_click_row,
    try_send_button_or_enter,
    verify_chat_opened,
    xpath_text_literal,
)


class TestXpathTextLiteral(unittest.TestCase):
    def test_single_quote_in_text(self):
        result = xpath_text_literal("it's")
        self.assertEqual(result, '"it\'s"')

    def test_double_quote_in_text(self):
        result = xpath_text_literal('he said "hi"')
        self.assertEqual(result, "'he said \"hi\"'")

    def test_no_quotes(self):
        result = xpath_text_literal("hello")
        self.assertEqual(result, "'hello'")


class TestPressEnter(unittest.TestCase):
    def test_press_enter_success(self):
        page = MagicMock()
        press_enter(page)
        page.keyboard.press.assert_called_once_with("Enter")

    def test_press_enter_exception(self):
        page = MagicMock()
        page.keyboard.press.side_effect = Exception("keyboard error")
        press_enter(page)  # Should not raise
        page.keyboard.press.assert_called_once_with("Enter")


class TestTrySendButtonOrEnter(unittest.TestCase):
    def test_send_button_found(self):
        page = MagicMock()
        btn_mock = MagicMock()
        btn_mock.wait_for.return_value = None
        btn_mock.click.return_value = None
        page.locator.return_value.first = btn_mock

        result = try_send_button_or_enter(page)
        self.assertTrue(result)
        btn_mock.wait_for.assert_called()
        btn_mock.click.assert_called()

    def test_no_send_button_fallback_enter(self):
        page = MagicMock()
        btn_mock = MagicMock()
        btn_mock.wait_for.side_effect = Exception("not found")
        page.locator.return_value.first = btn_mock

        result = try_send_button_or_enter(page)
        self.assertTrue(result)
        page.keyboard.press.assert_called_with("Enter")


class TestSendMessage(unittest.TestCase):
    def setUp(self):
        self.page = MagicMock()
        self.box_mock = MagicMock()
        self.box_mock.click.return_value = None

    @patch("src.sender.find")
    def test_strategy_a_success(self, mock_find):
        mock_find.return_value = self.box_mock
        self.page.keyboard.type.return_value = None

        with patch("src.sender.try_send_button_or_enter") as mock_try:
            mock_try.return_value = True
            sent, method = send_message(self.page, "test text")

        self.assertTrue(sent)
        self.assertIn("策略A", method)
        self.page.evaluate.assert_called()

    @patch("src.sender.find")
    def test_strategy_a_fail_strategy_b_success(self, mock_find):
        mock_find.return_value = self.box_mock
        self.page.evaluate.return_value = {"ok": False, "reason": "inject failed"}

        sent, method = send_message(self.page, "test text")

        self.assertTrue(sent)
        self.assertIn("策略B", method)
        self.page.keyboard.type.assert_called_with("test text", delay=30)

    @patch("src.sender.find")
    def test_both_strategies_fail(self, mock_find):
        mock_find.return_value = self.box_mock
        self.box_mock.click.side_effect = Exception("click failed")
        self.page.evaluate.side_effect = Exception("eval failed")

        sent, method = send_message(self.page, "test text")

        self.assertFalse(sent)
        self.assertEqual(method, "策略A/B均失败")

    @patch("src.sender.find")
    def test_no_input_box(self, mock_find):
        mock_find.return_value = None

        sent, method = send_message(self.page, "test text")

        self.assertFalse(sent)
        self.assertEqual(method, "未定位到输入框")


class TestConfirmSend(unittest.TestCase):
    def setUp(self):
        self.page = MagicMock()

    def test_confirm_success_empty_and_match(self):
        self.page.evaluate.side_effect = [True, "续火花 7天"]
        ok, detail = confirm_send(self.page, "续火花")
        self.assertTrue(ok)
        self.assertIn("确认成功", detail)

    def test_confirm_success_empty_only(self):
        self.page.evaluate.side_effect = [True, ""]
        ok, detail = confirm_send(self.page, "续火花")
        self.assertTrue(ok)
        self.assertIn("输入框已清空", detail)

    def test_confirm_success_match_only(self):
        self.page.evaluate.side_effect = [False, "续火花 7天"]
        ok, detail = confirm_send(self.page, "续火花")
        self.assertTrue(ok)
        self.assertIn("最新消息包含文案", detail)

    def test_confirm_fail(self):
        self.page.evaluate.side_effect = itertools.cycle([False, "其他内容"])
        ok, detail = confirm_send(self.page, "续火花")
        self.assertFalse(ok)
        self.assertIn("未能确认发送", detail)

    def test_confirm_exception(self):
        self.page.evaluate.side_effect = Exception("eval error")
        ok, detail = confirm_send(self.page, "续火花")
        self.assertFalse(ok)
        self.assertIn("确认发送时出错", detail)


class TestClickFriend(unittest.TestCase):
    def setUp(self):
        self.page = MagicMock()

    def test_strategy_get_by_text_exact(self):
        loc_mock = MagicMock()
        loc_mock.wait_for.return_value = None
        loc_mock.scroll_into_view_if_needed.return_value = None
        loc_mock.click.return_value = None
        self.page.get_by_text.return_value.first = loc_mock

        result = click_friend(self.page, "好友J")

        self.assertIsNotNone(result)
        self.page.get_by_text.assert_called_with("好友J", exact=True)

    def test_strategy_xpath_fallback(self):
        loc1 = MagicMock()
        loc1.wait_for.side_effect = Exception("not found")
        self.page.get_by_text.return_value.first = loc1

        loc2 = MagicMock()
        loc2.wait_for.return_value = None
        loc2.scroll_into_view_if_needed.return_value = None
        loc2.click.return_value = None
        self.page.locator.return_value.first = loc2

        result = click_friend(self.page, "好友J")

        self.assertIsNotNone(result)
        self.page.locator.assert_called()

    def test_all_strategies_fail(self):
        for _ in range(3):
            loc = MagicMock()
            loc.wait_for.side_effect = Exception("not found")
            self.page.get_by_text.return_value.first = loc
            self.page.locator.return_value.first = loc

        with patch("src.sender.dump_page") as mock_dump:
            mock_dump.return_value = ""
            result = click_friend(self.page, "好友J")

        self.assertIsNone(result)


class TestSendSticker(unittest.TestCase):
    def setUp(self):
        self.page = MagicMock()

    def test_emoji_button_not_found(self):
        self.page.evaluate.return_value = None

        sent, method = send_sticker(self.page, "续火花")

        self.assertFalse(sent)
        self.assertEqual(method, "未找到表情按钮")

    def test_panel_not_opened(self):
        # First call: find emoji button, next 6: panel visible check
        self.page.evaluate.side_effect = [
            {"x": 100, "y": 200},  # emoji button
            False,
            False,
            False,
            False,
            False,
            False,  # panel visible check x6
        ]

        sent, method = send_sticker(self.page, "续火花")

        self.assertFalse(sent)
        self.assertEqual(method, "表情面板未打开")

    def test_panel_content_not_loaded(self):
        self.page.evaluate.side_effect = [
            {"x": 100, "y": 200},  # emoji button
            True,
            True,
            True,
            True,
            True,
            True,  # panel visible x6
        ]
        self.page.wait_for_selector.side_effect = Exception("timeout")

        sent, method = send_sticker(self.page, "续火花")

        self.assertFalse(sent)
        self.assertEqual(method, "表情面板内容未加载")

    def test_sticker_not_found_in_panel(self):
        # Actual call sequence:
        # 1. evaluate(JS_FIND_EMOJI_BTN) -> {"x": 100, "y": 200}
        # 2. evaluate(JS_PANEL_VISIBLE) -> True (breaks loop after 1)
        # 3. wait_for_selector (not evaluate)
        # 4. evaluate(JS_FIND_STICKER, name) -> {"error": "sticker_not_found"}
        # Then loop 6 times: evaluate(_JS_LAST_MSG) + evaluate(JS_PANEL_CLOSED)
        self.page.evaluate.side_effect = (
            [
                {"x": 100, "y": 200},  # emoji button
                True,  # panel visible (breaks after 1)
                {"error": "sticker_not_found"},  # find sticker
            ]
            + [""] * 6
            + [False] * 6
        )  # last_msg x6, panel_closed x6

        sent, method = send_sticker(self.page, "续火花")

        self.assertFalse(sent)
        self.assertIn("未找到", method)

    def test_exception_handling(self):
        self.page.evaluate.side_effect = Exception("JS error")

        sent, method = send_sticker(self.page, "续火花")

        self.assertFalse(sent)
        self.assertIn("表情发送异常", method)


class TestSyntheticClickRow(unittest.TestCase):
    def test_returns_hit_from_evaluate(self):
        page = MagicMock()
        page.evaluate.return_value = {"x": 185, "y": 562}
        self.assertEqual(
            synthetic_click_row(page, "某某"), {"x": 185, "y": 562}
        )
        args = page.evaluate.call_args[0]
        self.assertIn("pointerdown", args[0])
        self.assertEqual(args[1], "某某")

    def test_missing_name_returns_none(self):
        page = MagicMock()
        page.evaluate.return_value = None
        self.assertIsNone(synthetic_click_row(page, "某某"))

    def test_evaluate_exception_returns_none(self):
        page = MagicMock()
        page.evaluate.side_effect = Exception("boom")
        self.assertIsNone(synthetic_click_row(page, "某某"))


class TestVerifyChatOpened(unittest.TestCase):
    """发送前身份核对三态: 确认/冲突拦截/读不懂放行。"""

    def setUp(self):
        self.page = MagicMock()

    def test_name_in_panel_passes(self):
        self.page.evaluate.return_value = {
            "box": True,
            "hits": 2,
            "panel_len": 500,
            "top_texts": ["好友J"],
        }
        ok, detail = verify_chat_opened(self.page, "好友J")
        self.assertTrue(ok)
        self.assertIn("确认", detail)

    def test_panel_rendered_without_name_blocks(self):
        self.page.evaluate.return_value = {
            "box": True,
            "hits": 0,
            "panel_len": 500,
            "top_texts": ["另一个好友", "对方正在输入"],
        }
        ok, detail = verify_chat_opened(self.page, "好友J")
        self.assertFalse(ok)
        self.assertIn("冲突", detail)
        self.assertIn("另一个好友", detail)

    def test_unreadable_panel_passes(self):
        self.page.evaluate.return_value = {
            "box": False,
            "hits": 0,
            "panel_len": 0,
            "top_texts": [],
        }
        ok, detail = verify_chat_opened(self.page, "好友J")
        self.assertTrue(ok)
        self.assertIn("放行", detail)

    def test_js_exception_passes(self):
        self.page.evaluate.side_effect = Exception("boom")
        ok, detail = verify_chat_opened(self.page, "好友J")
        self.assertTrue(ok)
        self.assertIn("放行", detail)


if __name__ == "__main__":
    unittest.main()
