"""login.py 单测：密码登录选择器、自动重登 storage_path 传递。"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from login import PASSWORD_INPUT_SELECTORS, auto_login


class TestPasswordInputSelectors(unittest.TestCase):
    """PASSWORD_INPUT_SELECTORS 应包含多种候选选择器以适配抖音登录页变动。"""

    def test_not_empty(self):
        self.assertGreater(len(PASSWORD_INPUT_SELECTORS), 1)

    def test_contains_type_password(self):
        self.assertIn("input[type='password']", PASSWORD_INPUT_SELECTORS)

    def test_contains_placeholder_selectors(self):
        self.assertTrue(any('placeholder' in sel for sel in PASSWORD_INPUT_SELECTORS))

    def test_contains_name_and_class_selectors(self):
        self.assertIn("input[name='password']", PASSWORD_INPUT_SELECTORS)
        self.assertIn("input[class*='password']", PASSWORD_INPUT_SELECTORS)


class TestAutoLoginStoragePath(unittest.TestCase):
    """auto_login 应接受 storage_path 并传递给 save_state。"""

    @patch("login._write_login_state")
    @patch("login._read_login_state", return_value={})
    @patch("login.password_login", return_value=True)
    @patch("login.save_state")
    def test_auto_login_passes_storage_path(self, mock_save, mock_pwd,
                                            mock_read, mock_write):
        browser = MagicMock()
        page = MagicMock()
        storage_path = "runtime/storage_13800000002.json"

        result = auto_login(browser, page, "test_acc", "test_pwd", storage_path)

        self.assertTrue(result)
        mock_save.assert_called_once()
        call_args = mock_save.call_args
        self.assertEqual(len(call_args[0]), 2)
        self.assertEqual(call_args[0][1], storage_path)

    @patch("login._write_login_state")
    @patch("login._read_login_state", return_value={})
    @patch("login.password_login", return_value=True)
    @patch("login.save_state")
    def test_auto_login_default_storage_path(self, mock_save, mock_pwd,
                                             mock_read, mock_write):
        """storage_path 为 None 时应传给 save_state(None)。"""
        browser = MagicMock()
        page = MagicMock()

        result = auto_login(browser, page, "test_acc", "test_pwd")

        self.assertTrue(result)
        mock_save.assert_called_once()
        call_args = mock_save.call_args
        self.assertEqual(len(call_args[0]), 2)
        self.assertIsNone(call_args[0][1])


if __name__ == "__main__":
    unittest.main()
