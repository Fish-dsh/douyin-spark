"""douyin-spark 核心模块包。"""

from .config import in_window, load_config, load_env, load_state, write_state
from .debug import SCREENSHOT_DIR, dump_page, save_screenshot
from .discovery import SparkDiscoveryError, discover_pending_friends
from .finder import CHAT_UI_SELECTORS, find, wait_chat_list, wait_chat_ui
from .scheduler import run
from .sender import (
    INPUT_SELECTORS,
    SEND_BUTTON_SELECTORS,
    SEND_STICKER,
    click_friend,
    confirm_send,
    send_message,
    send_sticker,
    xpath_text_literal,
)
from .session import (
    LAUNCH_ARGS,
    block_resources,
    close_session,
    free_page_memory,
    memory_report,
    open_session,
    save_session_state,
)

__all__ = [
    "CHAT_UI_SELECTORS",
    "INPUT_SELECTORS",
    "LAUNCH_ARGS",
    "SCREENSHOT_DIR",
    "SEND_BUTTON_SELECTORS",
    "SEND_STICKER",
    "SparkDiscoveryError",
    "block_resources",
    "click_friend",
    "close_session",
    "confirm_send",
    "discover_pending_friends",
    "dump_page",
    "find",
    "free_page_memory",
    "in_window",
    "load_config",
    "load_env",
    "load_state",
    "memory_report",
    "open_session",
    "run",
    "save_screenshot",
    "save_session_state",
    "send_message",
    "send_sticker",
    "wait_chat_list",
    "wait_chat_ui",
    "write_state",
    "xpath_text_literal",
]