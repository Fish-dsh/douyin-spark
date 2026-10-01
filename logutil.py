"""统一日志出口: 所有模块(login/spark/未来模块)共用这一个实现.

把日志的双写逻辑(终端 + 追加写 spark.log)收敛到单一函数, 避免多个模块
各自实现一份导致格式/文件路径漂移。用法:

    from logutil import log
    log("hello", prefix="login")   # 输出 [YYYY-MM-DD HH:MM:SS login] hello

进程内总是追加同一切口, 保证 spark.log 时序完整、单一来源。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

LOG_FILE = Path(__file__).resolve().parent / "runtime" / "spark.log"

_log_fh = None
_write_count = 0

_LOG_MAX_BYTES = 5 * 1024 * 1024


def _rotate_if_needed():
    global _log_fh
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > _LOG_MAX_BYTES:
            if _log_fh and not _log_fh.closed:
                _log_fh.close()
            old2 = LOG_FILE.with_suffix(".log.2")
            old1 = LOG_FILE.with_suffix(".log.1")
            if old1.exists():
                old1.rename(old2)
            LOG_FILE.rename(old1)
            _log_fh = None
    except OSError:
        pass


def _get_fh():
    global _log_fh
    if _log_fh is None or _log_fh.closed:
        try:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            _log_fh = open(LOG_FILE, "a", encoding="utf-8")
        except OSError:
            _log_fh = None
    return _log_fh


def log(msg: str, prefix: str = "") -> None:
    global _write_count
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tag = f" {prefix}" if prefix else ""
    line = f"[{ts}{tag}] {msg}"
    print(line, flush=True)
    _write_count += 1
    if _write_count % 50 == 0:
        _rotate_if_needed()
    fh = _get_fh()
    if fh is not None:
        try:
            fh.write(line + "\n")
            fh.flush()
        except OSError:
            pass


def close_log() -> None:
    global _log_fh
    if _log_fh and not _log_fh.closed:
        _log_fh.close()
    _log_fh = None


import atexit

atexit.register(close_log)
