"""火花续期历史记录模块。

用于追踪每日火花续期发现/处理情况，并与历史比对检测漏发。

核心功能:
  - save_daily_record: 每次运行后保存今日发现/发送/失败列表
  - load_daily_record: 加载历史某日的记录
  - check_streak_history: 比对今日发现与昨日发送，返回漏发好友列表
  - trigger_if_gap_detected: 若发现异常自动触发 AI 自愈
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .logutil import log

HISTORY_FILE = Path("runtime/streak_history.json")


def _history_file(account: str | None = None) -> Path:
    """获取指定账号的历史记录文件路径。"""
    if account is None:
        return HISTORY_FILE
    return HISTORY_FILE.parent / f"streak_history_{account}.json"


def load_history(account: str | None = None) -> dict[str, Any]:
    """加载历史记录(按日期倒序排列)。"""
    hf = _history_file(account)
    if not hf.is_file():
        return {}
    try:
        data = json.loads(hf.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception as exc:
        log(f"[streak-history] 读取历史记录失败: {exc}")
    return {}


def save_daily_record(
    account: str | None,
    discovered: list[str],
    sent: list[str],
    failed: list[str],
) -> None:
    """保存今日的火花续期记录。

    Args:
        account:  账号名(None 表示默认账号)
        discovered: 发现的待续好友列表
        sent:       成功发送的好友列表
        failed:     发送失败的好友列表
    """
    today = datetime.now().strftime("%Y-%m-%d")
    history = load_history(account)

    # 若今日已有记录则追加(避免重复写入)
    if today in history:
        existing = history[today]
        existing["discovered"] = discovered
        existing["sent"] = sent
        existing["failed"] = failed
        existing["updated_at"] = datetime.now().isoformat()
    else:
        history[today] = {
            "date": today,
            "discovered": discovered,
            "sent": sent,
            "failed": failed,
            "created_at": datetime.now().isoformat(),
        }

    # 只保留最近 30 天
    cutoff = (datetime.now() - __import__("datetime").timedelta(days=30)).strftime(
        "%Y-%m-%d"
    )
    history = {k: v for k, v in history.items() if k >= cutoff}

    hf = _history_file(account)
    hf.parent.mkdir(parents=True, exist_ok=True)
    try:
        hf.write_text(
            json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        log(
            f"[streak-history] 今日记录已保存: 发现{len(discovered)}个 "
            f"发送{len(sent)}个 失败{len(failed)}个"
        )
    except Exception as exc:
        log(f"[streak-history] 保存历史记录失败: {exc}")


def get_latest_record(account: str | None = None) -> dict[str, Any] | None:
    """获取最新的火花续期记录。"""
    history = load_history(account)
    if not history:
        return None
    # 取最新的日期(键按字符串排序即可, 因为格式是 YYYY-MM-DD)
    latest_date = max(history.keys())
    return history.get(latest_date)


def get_previous_record(account: str | None = None) -> dict[str, Any] | None:
    """获取昨天的火花续期记录(用于比对)。"""
    history = load_history(account)
    if len(history) < 2:
        return None
    dates = sorted(history.keys(), reverse=True)
    # 跳过今天, 取昨天
    for d in dates[1:]:
        yesterday = (
            __import__("datetime").datetime.now()
            - __import__("datetime").timedelta(days=1)
        ).strftime("%Y-%m-%d")
        if d == yesterday or d < dates[0]:
            return history.get(d)
    return None


def check_streak_history(account: str | None = None) -> tuple[list[str], str]:
    """比对今日发现与昨日发送记录, 检测漏发。

    Returns:
        (missing_friends, detail):
        - missing_friends: 应该续但昨日未发送的好友列表
        - detail: 详细信息字符串
    """
    today_record = get_latest_record(account)
    prev_record = get_previous_record(account)

    if not today_record:
        return [], "无今日记录, 无法比对"
    if not prev_record:
        return [], "无昨日记录, 跳过比对"

    today_sent = set(today_record.get("sent", []))
    today_discovered = set(today_record.get("discovered", []))
    prev_sent = set(prev_record.get("sent", []))

    # 今日发现中, 昨日未被成功发送的好友 (可能是新增发现或昨日漏发)
    missing_from_yesterday = today_discovered - prev_sent

    missing = list(missing_from_yesterday)
    detail_parts = [
        f"今日发现{len(today_discovered)}个, 已发送{len(today_sent)}个",
        f"昨日发送{len(prev_sent)}个",
    ]
    if missing:
        detail_parts.append(f"漏发:{', '.join(missing)}")
    else:
        detail_parts.append("无漏发")

    return missing, ", ".join(detail_parts)


def trigger_if_gap_detected(
    account: str | None = None,
    self_heal_fn=None,
) -> bool:
    """检测历史记录差异并自动触发 AI 自愈。

    Args:
        account:       账号名(None 表示默认账号)
        self_heal_fn:  self_heal 函数(默认从 self_heal 模块导入)

    Returns:
        True 如果触发了自愈, False 否则
    """
    missing, detail = check_streak_history(account)

    if not missing:
        log(f"[streak-history] {detail}, 无需自愈")
        return False

    log(f"[streak-history] 检测到异常! {detail}")

    if self_heal_fn is None:
        try:
            from .self_heal import self_heal as _self_heal
        except ImportError:
            from .self_heal import self_heal as _self_heal
        self_heal_fn = _self_heal

    if self_heal_fn:
        log(
            f"[streak-history] 触发 AI 自愈: 今日发现{len(missing)}个待续好友"
            f"但昨日未发送 ({', '.join(missing)})"
        )
        try:
            self_heal_fn(
                "streak_gap",
                f"今日发现{len(missing)}个待续好友未发送: {', '.join(missing)}",
                account=account,
            )
            return True
        except Exception as exc:
            log(f"[streak-history] 触发自愈失败: {exc}")
    else:
        log("[streak-history] self_heal 不可用, 仅记录告警")

    return False
