"""配置加载、状态持久化、发送窗口判定、环境变量读取。

时间口径: 全项目按「机器本地时」判定(窗口/state 日期/健康检查/日志)。
板子时区为 Asia/Shanghai(CST), cron 00:00 本地时命中窗口 23:30-00:30。
历史版本曾误用 UTC(重构时引入), 2026-08-15 核对板子后按用户决定改回本地时。
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

from logutil import log

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = BASE_DIR / "config.json"
STATE_FILE = BASE_DIR / "runtime" / "state.json"
ENV_FILE = BASE_DIR / ".env"
CHAT_URL = "https://www.douyin.com/chat"

SEND_STICKER = "续火花"


def load_config() -> dict:
    if not CONFIG_FILE.is_file():
        log("错误: 未找到 config.json")
        log("请先 cp config.example.json config.json 并填写好友与窗口")
        sys.exit(1)
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        log(f"错误: config.json 解析失败: {exc}")
        sys.exit(1)
    if not isinstance(cfg.get("send_window"), dict):
        log("警告: config.json 缺少 send_window 或格式不正确，使用默认 23:30-00:30")
        cfg["send_window"] = {"start": "23:30", "end": "00:30"}
    if "block_resources" not in cfg:
        cfg["block_resources"] = True
    if "browser_reuse" not in cfg:
        cfg["browser_reuse"] = False
    return cfg


def load_state() -> dict:
    if STATE_FILE.is_file():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "sent" in data:
                return data
        except Exception:
            pass
    return {"date": "", "sent": []}


def write_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(STATE_FILE))


def in_window(now: datetime, start: str, end: str) -> bool:
    try:
        s = datetime.strptime(start, "%H:%M").time()
        e = datetime.strptime(end, "%H:%M").time()
    except Exception:
        log(f"[warn] send_window 时间格式不正确: {start}-{end}，按整天处理")
        return True
    t = now.time()
    if s <= e:
        return s <= t <= e
    return t >= s or t <= e


def load_env() -> tuple:
    """从同目录 .env 读取 DOUYIN_ACCOUNT / DOUYIN_PASSWORD。"""
    if not ENV_FILE.is_file():
        return None, None
    account = password = None
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip().upper()
            val = val.strip().strip('"').strip("'")
            if key == "DOUYIN_ACCOUNT" and not account:
                account = val
            elif key == "DOUYIN_PASSWORD" and not password:
                password = val
    except Exception as exc:
        log(f"[登录] 读取 .env 失败: {exc}")
    return (account or None), (password or None)