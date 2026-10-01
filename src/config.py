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
RUNTIME_DIR = BASE_DIR / "runtime"
STATE_FILE = RUNTIME_DIR / "state.json"
ENV_FILE = BASE_DIR / ".env"
CHAT_URL = "https://www.douyin.com/chat"

SEND_STICKER = "续火花"

# 复用浏览器(多好友共享同一 chromium 实例, 省冷启动)与其回收阈值。
# 复用实例内存会随好友数单调上涨, 故按剩余内存回收: MemAvailable 低于
# browser_recycle_mem_mb 时关掉实例, 下个好友冷启动重建。
DEFAULT_BROWSER_REUSE = True
DEFAULT_BROWSER_RECYCLE_MB = 300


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
        cfg["browser_reuse"] = DEFAULT_BROWSER_REUSE
    if "browser_recycle_mem_mb" not in cfg:
        cfg["browser_recycle_mem_mb"] = DEFAULT_BROWSER_RECYCLE_MB
    if "accounts" not in cfg:
        log("警告: config.json 缺少 accounts 字段，使用空列表")
        cfg["accounts"] = []
    # 为每个账号补全默认文件名
    for i, acc in enumerate(cfg["accounts"]):
        if "storage_file" not in acc:
            acc["storage_file"] = f"storage_{acc.get('name', f'account{i}')}.json"
        if "state_file" not in acc:
            acc["state_file"] = f"state_{acc.get('name', f'account{i}')}.json"
    return cfg


def get_account_state_file(account: dict) -> Path:
    """获取指定账号的 state 文件路径(优先用配置的 state_file)。"""
    name = account.get("name", "default")
    return RUNTIME_DIR / account.get("state_file", f"state_{name}.json")


def get_account_storage_file(account: dict) -> Path:
    """获取指定账号的 storage 文件路径(优先用配置的 storage_file)。"""
    name = account.get("name", "default")
    return RUNTIME_DIR / account.get("storage_file", f"storage_{name}.json")


def load_state(account: dict | str | None = None) -> dict:
    if account is None:
        state_file = STATE_FILE
    elif isinstance(account, str):
        state_file = RUNTIME_DIR / f"state_{account}.json"
    else:
        state_file = get_account_state_file(account)
    if state_file.is_file():
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "sent" in data:
                return data
        except Exception as exc:
            from logutil import log

            log(f"[warn] state 文件 {state_file} 损坏, 重置: {exc}")
    return {"date": "", "sent": []}


def write_state(state_or_name: dict | str, state: dict | None = None) -> None:
    """双形态: write_state(state) 旧单账号(写默认 STATE_FILE);
    write_state(account, state) 多账号。"""
    if isinstance(state_or_name, dict) and state is None:
        state_file, sdata = STATE_FILE, state_or_name
    else:
        state_file, sdata = get_account_state_file(state_or_name), state
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(sdata, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(state_file))


def in_window(now: datetime, start: str, end: str) -> bool:
    try:
        s = datetime.strptime(start, "%H:%M").time()
        e = datetime.strptime(end, "%H:%M").time()
    except ValueError:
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
