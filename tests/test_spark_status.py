"""spark_status.py tests: three-strategy merge, status classification, scroll dedup."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from src.spark_status import (
    SparkDiscoveryError,
    _classify_icon,
    _run_discover,
    discover_friends_with_spark,
)

HTML_FIXTURE_NORMAL = """
<div class="conversationConversationItemwrapper-abc123">
  <div class="conversationConversationItemtitleWrapper-xyz">
    <span class="conversationConversationItemtitle-def">test_friend</span>
  </div>
  <div class="commonStreakstreakContainer-ghi">
    <img class="commonStreakicon-jkl"
         src="https://p9.douyinpic.com/streak/flame_gray_32.png" />
    <span class="commonStreaknormalText-mno">5</span>
  </div>
</div>
"""


def _item(name, has_streak=True, icon="flame_gray.png", num=5, method="class", pinned=False):
    d = {"name": name, "hasStreak": has_streak, "iconSrc": icon, "streakNum": num, "method": method}
    if method == "class":
        d["isPinned"] = pinned
    return d


def _mock_eval(page, class_r=None, text_r=None, icon_r=None):
    """Route page.evaluate calls by detecting method marker in JS string."""
    from src.spark_status import (
        _JS_DISCOVER_BY_CLASS,
        _JS_DISCOVER_BY_ICON,
        _JS_DISCOVER_BY_TEXT,
    )

    def side(js):
        if js.strip() == _JS_DISCOVER_BY_CLASS.strip():
            return class_r or []
        if js.strip() == _JS_DISCOVER_BY_TEXT.strip():
            return text_r or []
        if js.strip() == _JS_DISCOVER_BY_ICON.strip():
            return icon_r or []
        if "commonStreakstreakContainer" in js and "length" in js:
            return 1
        return None
    page.evaluate.side_effect = side


class TestClassifyIcon(unittest.TestCase):
    def test_empty_is_unknown(self):
        self.assertEqual(_classify_icon(""), "unknown")

    def test_gray_is_need(self):
        self.assertEqual(_classify_icon("flame_gray_32.png"), "need")

    def test_grey_is_need(self):
        self.assertEqual(_classify_icon("icon_grey.png"), "need")

    def test_colored_is_active(self):
        self.assertEqual(_classify_icon("flame_orange_32.png"), "active")

    def test_case_insensitive(self):
        self.assertEqual(_classify_icon("Flame_GRAY.png"), "need")
        self.assertEqual(_classify_icon("FLAME_ORANGE.png"), "active")


class TestRunDiscover(unittest.TestCase):
    def setUp(self):
        self.page = MagicMock()

    def test_class_finds_streak_friend(self):
        _mock_eval(self.page, class_r=[_item("A")])
        items = _run_discover(self.page)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "A")

    def test_filters_no_streak_no_pinned(self):
        _mock_eval(self.page, class_r=[_item("A", has_streak=False, icon="", num=0, pinned=False)])
        self.assertEqual(_run_discover(self.page), [])

    def test_pinned_without_streak_kept(self):
        _mock_eval(self.page, class_r=[_item("P", has_streak=False, icon="", num=0, pinned=True)])
        items = _run_discover(self.page)
        self.assertEqual(len(items), 1)

    def test_all_empty_raises_error(self):
        _mock_eval(self.page, class_r=[], text_r=[], icon_r=[])
        with self.assertRaises(SparkDiscoveryError):
            _run_discover(self.page)

    def test_class_exception_falls_to_text(self):
        from src.spark_status import (
            _JS_DISCOVER_BY_CLASS,
            _JS_DISCOVER_BY_ICON,
            _JS_DISCOVER_BY_TEXT,
        )

        n = [0]
        def side(js):
            if "commonStreakstreakContainer" in js and "length" in js:
                return 1
            if js.strip() == _JS_DISCOVER_BY_CLASS.strip():
                n[0] += 1
                raise RuntimeError("class DOM changed")
            if js.strip() == _JS_DISCOVER_BY_TEXT.strip():
                return [_item("T", method="text")]
            if js.strip() == _JS_DISCOVER_BY_ICON.strip():
                return []
            return None
        self.page.evaluate.side_effect = side
        items = _run_discover(self.page)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["method"], "text")

    def test_dedup_class_wins(self):
        _mock_eval(self.page, class_r=[_item("X", method="class")], text_r=[_item("X", method="text")])
        items = _run_discover(self.page)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["method"], "class")

    def test_text_fills_class_gap(self):
        _mock_eval(self.page, class_r=[_item("A")], text_r=[_item("B", method="text")])
        names = {i["name"] for i in _run_discover(self.page)}
        self.assertEqual(names, {"A", "B"})

    def test_icon_fills_remaining_gap(self):
        _mock_eval(self.page, class_r=[], text_r=[], icon_r=[_item("C", method="icon")])
        items = _run_discover(self.page)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["method"], "icon")


class TestDiscoverFriendsWithSpark(unittest.TestCase):
    def setUp(self):
        self.page = MagicMock()

    @patch("src.spark_status._wait_for_streaks", return_value=True)
    @patch("src.spark_status._run_discover")
    def test_status_classification(self, mock_run, _w):
        mock_run.return_value = [
            _item("need1", icon="flame_gray.png", num=5),
            _item("active1", icon="flame_orange.png", num=12),
            _item("pinned1", has_streak=False, icon="", num=0, pinned=True),
        ]
        self.page.evaluate.return_value = False
        result = discover_friends_with_spark(self.page)
        by_name = {r["name"]: r for r in result}
        self.assertEqual(by_name["need1"]["status"], "need")
        self.assertEqual(by_name["need1"]["streak_days"], 5)
        self.assertEqual(by_name["active1"]["status"], "active")
        self.assertEqual(by_name["pinned1"]["status"], "pinned")

    @patch("src.spark_status._wait_for_streaks", return_value=True)
    @patch("src.spark_status._run_discover")
    def test_scroll_dedup(self, mock_run, _w):
        first = [_item("A", num=3)]
        second = [_item("A", num=3), _item("B", icon="flame_grey.png", num=7)]
        mock_run.side_effect = [first, second]
        scrolls = [True, False]
        self.page.evaluate.side_effect = lambda js: scrolls.pop(0) if "scroll" in js.lower() else None
        result = discover_friends_with_spark(self.page)
        names = {r["name"] for r in result}
        self.assertEqual(names, {"A", "B"})

    @patch("src.spark_status._wait_for_streaks", return_value=True)
    @patch("src.spark_status._run_discover")
    def test_no_scroll_when_not_scrollable(self, mock_run, _w):
        mock_run.return_value = [_item("A")]
        self.page.evaluate.return_value = False
        result = discover_friends_with_spark(self.page)
        self.assertEqual(len(result), 1)
        self.assertEqual(mock_run.call_count, 1)

    @patch("src.spark_status._wait_for_streaks", return_value=True)
    @patch("src.spark_status._run_discover")
    def test_discovery_error_propagates(self, mock_run, _w):
        mock_run.side_effect = SparkDiscoveryError("all failed")
        with self.assertRaises(SparkDiscoveryError):
            discover_friends_with_spark(self.page)

    @patch("src.spark_status._wait_for_streaks", return_value=True)
    @patch("src.spark_status._run_discover")
    def test_generic_exception_returns_empty(self, mock_run, _w):
        mock_run.side_effect = RuntimeError("unexpected")
        result = discover_friends_with_spark(self.page)
        self.assertEqual(result, [])


class TestJsSelectorConsistency(unittest.TestCase):
    def test_text_and_icon_share_keywords(self):
        from src.spark_status import _JS_DISCOVER_BY_ICON, _JS_DISCOVER_BY_TEXT
        kws = ["flame", "fire", "streak", "spark", "hot", "light", "normal", "blue"]
        for kw in kws:
            self.assertIn("'" + kw + "'", _JS_DISCOVER_BY_TEXT)
            self.assertIn("'" + kw + "'", _JS_DISCOVER_BY_ICON)

    def test_class_checks_isstickontop(self):
        from src.spark_status import _JS_DISCOVER_BY_CLASS
        self.assertIn("isStickOnTop", _JS_DISCOVER_BY_CLASS)

    def test_icon_uses_closest(self):
        from src.spark_status import _JS_DISCOVER_BY_ICON
        self.assertIn("closest", _JS_DISCOVER_BY_ICON)
        self.assertIn("conversationConversationItemwrapper", _JS_DISCOVER_BY_ICON)


if __name__ == "__main__":
    unittest.main()
