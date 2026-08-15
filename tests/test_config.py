"""config.py 单测：配置加载、状态持久化、发送窗口判定、环境变量读取。"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from src.config import (
    BASE_DIR,
    CHAT_URL,
    CONFIG_FILE,
    ENV_FILE,
    SEND_STICKER,
    STATE_FILE,
    in_window,
    load_config,
    load_env,
    load_state,
    write_state,
)


class TestLoadConfig(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.config_path = Path(self.tmpdir.name) / "config.json"

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_missing_config_exits(self):
        with patch("src.config.CONFIG_FILE", Path("/nonexistent/config.json")):
            with self.assertRaises(SystemExit) as cm:
                load_config()
            self.assertEqual(cm.exception.code, 1)

    def test_valid_config(self):
        config_data = {
            "send_window": {"start": "23:30", "end": "00:30"},
            "auto_login": True,
            "block_resources": True,
        }
        self.config_path.write_text(json.dumps(config_data), encoding="utf-8")

        with patch("src.config.CONFIG_FILE", self.config_path):
            cfg = load_config()

        self.assertEqual(cfg["send_window"]["start"], "23:30")
        self.assertTrue(cfg["auto_login"])
        self.assertTrue(cfg["block_resources"])

    def test_missing_send_window_defaults(self):
        config_data = {"auto_login": False}
        self.config_path.write_text(json.dumps(config_data), encoding="utf-8")

        with patch("src.config.CONFIG_FILE", self.config_path):
            cfg = load_config()

        self.assertEqual(cfg["send_window"]["start"], "23:30")
        self.assertEqual(cfg["send_window"]["end"], "00:30")

    def test_missing_block_resources_defaults_true(self):
        config_data = {"send_window": {"start": "22:00", "end": "23:00"}}
        self.config_path.write_text(json.dumps(config_data), encoding="utf-8")

        with patch("src.config.CONFIG_FILE", self.config_path):
            cfg = load_config()

        self.assertTrue(cfg["block_resources"])

    def test_invalid_json_exits(self):
        self.config_path.write_text("not valid json", encoding="utf-8")

        with patch("src.config.CONFIG_FILE", self.config_path):
            with self.assertRaises(SystemExit) as cm:
                load_config()
        self.assertEqual(cm.exception.code, 1)


class TestLoadState(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmpdir.name) / "state.json"

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_valid_state(self):
        state_data = {"date": "2026-08-13", "sent": ["好友1", "好友2"]}
        self.state_path.write_text(json.dumps(state_data), encoding="utf-8")

        with patch("src.config.STATE_FILE", self.state_path):
            state = load_state()

        self.assertEqual(state["date"], "2026-08-13")
        self.assertEqual(state["sent"], ["好友1", "好友2"])

    def test_missing_state_returns_default(self):
        with patch("src.config.STATE_FILE", self.state_path):
            state = load_state()

        self.assertEqual(state, {"date": "", "sent": []})

    def test_corrupted_state_returns_default(self):
        self.state_path.write_text("invalid json", encoding="utf-8")

        with patch("src.config.STATE_FILE", self.state_path):
            state = load_state()

        self.assertEqual(state, {"date": "", "sent": []})

    def test_state_without_sent_key_returns_default(self):
        state_data = {"date": "2026-08-13"}
        self.state_path.write_text(json.dumps(state_data), encoding="utf-8")

        with patch("src.config.STATE_FILE", self.state_path):
            state = load_state()

        self.assertEqual(state, {"date": "", "sent": []})


class TestWriteState(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmpdir.name) / "state.json"

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_write_state_atomic(self):
        state = {"date": "2026-08-13", "sent": ["好友1"]}

        with patch("src.config.STATE_FILE", self.state_path):
            write_state(state)

        self.assertTrue(self.state_path.is_file())
        loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(loaded, state)


class TestInWindow(unittest.TestCase):
    def test_same_day_window(self):
        now = datetime(2026, 8, 13, 23, 45)
        self.assertTrue(in_window(now, "23:30", "00:30"))

    def test_before_window(self):
        now = datetime(2026, 8, 13, 22, 00)
        self.assertFalse(in_window(now, "23:30", "00:30"))

    def test_after_window_same_day(self):
        now = datetime(2026, 8, 13, 12, 00)
        self.assertFalse(in_window(now, "23:30", "00:30"))

    def test_cross_midnight_window(self):
        # Window 23:30 - 00:30 crosses midnight
        now = datetime(2026, 8, 14, 0, 15)  # Next day 00:15
        self.assertTrue(in_window(now, "23:30", "00:30"))

    def test_cross_midnight_before_start(self):
        now = datetime(2026, 8, 13, 22, 00)
        self.assertFalse(in_window(now, "23:30", "00:30"))

    def test_cross_midnight_after_end(self):
        now = datetime(2026, 8, 14, 1, 00)
        self.assertFalse(in_window(now, "23:30", "00:30"))

    def test_same_start_end_full_day(self):
        now = datetime(2026, 8, 13, 12, 00)
        self.assertTrue(in_window(now, "12:00", "12:00"))

    def test_invalid_time_format_returns_true(self):
        now = datetime(2026, 8, 13, 12, 00)
        self.assertTrue(in_window(now, "invalid", "format"))


class TestLoadEnv(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.tmpdir.name) / ".env"

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_load_account_password(self):
        self.env_path.write_text(
            'DOUYIN_ACCOUNT=13800138000\nDOUYIN_PASSWORD=secret123\n',
            encoding="utf-8"
        )

        with patch("src.config.ENV_FILE", self.env_path):
            account, password = load_env()

        self.assertEqual(account, "13800138000")
        self.assertEqual(password, "secret123")

    def test_missing_env_file(self):
        with patch("src.config.ENV_FILE", self.env_path):
            account, password = load_env()

        self.assertIsNone(account)
        self.assertIsNone(password)

    def test_strips_quotes(self):
        self.env_path.write_text(
            'DOUYIN_ACCOUNT="13800138000"\nDOUYIN_PASSWORD=\'secret123\'\n',
            encoding="utf-8"
        )

        with patch("src.config.ENV_FILE", self.env_path):
            account, password = load_env()

        self.assertEqual(account, "13800138000")
        self.assertEqual(password, "secret123")

    def test_ignores_comments_and_empty(self):
        self.env_path.write_text(
            '# This is a comment\n\nDOUYIN_ACCOUNT=13800138000\n\n# Another comment\nDOUYIN_PASSWORD=secret\n',
            encoding="utf-8"
        )

        with patch("src.config.ENV_FILE", self.env_path):
            account, password = load_env()

        self.assertEqual(account, "13800138000")
        self.assertEqual(password, "secret")

    def test_first_match_wins(self):
        self.env_path.write_text(
            'DOUYIN_ACCOUNT=first\nDOUYIN_ACCOUNT=second\n',
            encoding="utf-8"
        )

        with patch("src.config.ENV_FILE", self.env_path):
            account, _ = load_env()

        self.assertEqual(account, "first")


class TestConstants(unittest.TestCase):
    def test_base_dir(self):
        self.assertTrue(BASE_DIR.is_dir())

    def test_config_file_path(self):
        self.assertEqual(CONFIG_FILE, BASE_DIR / "config.json")

    def test_state_file_path(self):
        self.assertEqual(STATE_FILE, BASE_DIR / "runtime" / "state.json")

    def test_env_file_path(self):
        self.assertEqual(ENV_FILE, BASE_DIR / ".env")

    def test_chat_url(self):
        self.assertEqual(CHAT_URL, "https://www.douyin.com/chat")

    def test_send_sticker(self):
        self.assertEqual(SEND_STICKER, "续火花")


if __name__ == "__main__":
    unittest.main()