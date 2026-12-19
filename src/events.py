"""结构化运行事件(JSONL):只追加写,与 spark.log 完全隔离。

为什么单独一个文件(2026-11-01,会话50):
    spark.log 是 health_check.py 的**输入**,它靠中文行(「==== 账号 X 完成」/
    「收尾」)判断当日是否收尾。往里塞 JSONL 会污染那个解析器,等于拿日志格式
    去赌一个老解析器。事件流因此单独落 runtime/events.jsonl,
    由 tools/strat_stats.py 消费。

三条设计约束(外部评审两轮之后定下来的):
    1. 写事件**绝不允许**影响发送主流程:任何异常都被吞掉,连目录不可写也算。
    2. task_id 由任务自己在启动时生成(task/心跳/事件三方共享同一个值),
       观察者(watchdog)只读不猜——否则旧任务的心跳会被误认成新任务还活着。
    3. attempt 之间用 parent_attempt_id 串成链路,才可能算出「这一层是否
       独有贡献」(前序都失败、只有它救回来),否则只能数「某层成功过几次」,
       那会把「本来就会成功」的层算成功臣。
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from uuid import uuid4

from logutil import _offline_entry

from .config import RUNTIME_DIR

EVENTS_FILE = RUNTIME_DIR / (
    "events.test.jsonl" if _offline_entry() else "events.jsonl"
)  # 单测/探针不写生产事件面, 沿用 logutil 的 spark.test.log 同一判据

_TASK_ID = ""
_seq = 0

# 2026-12-19: 事件流原来只有 append, 一年能长到 ~11MB(≈30KB/夜), 板子磁盘小,
# 读事件的人也得解析整年。超过阈值就把当前文件改名成 .1(只留一份历史):
# 改名而不是截断, 上一段还查得到。轮转失败一律静默 —— 事件写不进去都不能
# 影响发送(见文件头约束 1)。
EVENTS_MAX_BYTES = 2 * 1024 * 1024


def _rotate_if_needed() -> None:
    """EVENTS_FILE 超过 EVENTS_MAX_BYTES 就轮转成 .1; 失败静默。"""
    try:
        if EVENTS_FILE.stat().st_size <= EVENTS_MAX_BYTES:
            return
        backup = EVENTS_FILE.with_name(f"{EVENTS_FILE.name}.1")
        try:
            backup.unlink()
        except FileNotFoundError:
            pass
        os.replace(EVENTS_FILE, backup)
    except Exception:
        pass


def start_task() -> str:
    """生成本轮 task_id。必须由任务自己调用,watchdog 只读不生成。"""
    global _TASK_ID, _seq
    _TASK_ID = f"{datetime.now():%Y%m%dT%H%M%S}-{os.getpid()}"  # noqa: DTZ005 — 机器本地时
    _seq = 0
    return _TASK_ID


def current_task_id() -> str:
    return _TASK_ID


def attempt_id() -> str:
    """一次「尝试」的标识,同一轮内单调递增。"""
    global _seq
    _seq += 1
    return f"{_TASK_ID or 'adhoc'}:{_seq}"


def emit(
    layer: str,
    action: str,
    result: str,
    *,
    friend: str = "",
    account: str = "",
    verified: bool | None = None,
    attempt: str | None = None,
    parent: str | None = None,
    error_class: str | None = None,
    **extra: object,
) -> None:
    """追加一行事件。字段名刻意与外部评审给的最小集对齐。

    layer:  执行层(discover/identity/sticker/input/send_button/enter/vision/heal/watchdog)
    action: 做了什么(click/send/verify/classify/...)
    result: ok / failed / unknown / skipped
    verified: 是否**验证过**成功(False 与 None 不同: None=没验证)
    """
    rec: dict[str, object] = {
        "event_id": uuid4().hex[:12],
        "task_id": _TASK_ID,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),  # noqa: DTZ005 — 机器本地时
        "layer": layer,
        "action": action,
        "result": result,
        "friend": friend,
        "account": account,
        "verified": verified,
        "attempt_id": attempt or attempt_id(),
        "parent_attempt_id": parent,
        "error_class": error_class,
    }
    if extra:
        rec.update(extra)
    try:
        EVENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _rotate_if_needed()
        with EVENTS_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
    except Exception:  # 事件写失败绝不阻断发送
        pass
