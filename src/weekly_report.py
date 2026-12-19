#!/usr/bin/env python3
"""续火花周报(按需跑, 不装 cron, 不推送): 读 runtime/spark.log 及其轮转, 看这一周谁断了。

只读: 只解析日志, 绝不写 spark.log —— 否则当晚就冒出今天的日志行, 污染
health_check 的"当日收尾"判定。达送靠 stdout 与 runtime/weekly_report.txt,
想看的任何时候跑一次:
    python -m src.weekly_report            # 7 晚
    python -m src.weekly_report --days 14  # 14 晚

同模块还给 src/status.py 供 log_files / _read_lines / collect / Day。
"""

from __future__ import annotations

import argparse
import gzip
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import RUNTIME_DIR

LOG_FILE = RUNTIME_DIR / "spark.log"
REPORT_FILE = RUNTIME_DIR / "weekly_report.txt"
# 火花熄灭后约 7 天内可补签恢复 —— 只是给使用者排序用的参考值, 不是平台承诺。
GRACE_DAYS = 7
# 逐好友回看"最后一次成功"要长过报告窗口, 否则断得久的人查不到来历。
SUCCESS_LOOKBACK_DAYS = 30
JUDGE_AFTER_HOUR = 2  # 凌晨 2 点前不判"今天这轮漏跑"(硬截止 01:35)

_LINE_DATE_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2})[ T]")
_COMPLETE_RE = re.compile(
    r"====\s*账号\s+(\S+)\s+完成:\s*发送\s*(\d+)\s*个\s*/\s*失败\s*(\d+)\s*个"
)
_NO_PENDING_RE = re.compile(r"没有需要续火花的好友, 账号\s+(\S+)\s+结束")
_SKIP_RE = re.compile(r"【账号\s+(.+?)\s+未配置 account/password")
_SUCCESS_RE = re.compile(r"【(.+?)】发送成功")
_FAIL_RE = re.compile(r"【(.+?)】(?:处理失败|发送未确认成功|发送状态未确认)")


@dataclass
class Day:
    """一个夜晚(00:00 那轮)的结局。"""

    accounts: dict[str, tuple[int, int]] = field(default_factory=dict)
    no_pending: set[str] = field(default_factory=set)
    skipped: set[str] = field(default_factory=set)
    successes: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    line_count: int = 0

    @property
    def finished(self) -> set[str]:
        return set(self.accounts) | self.no_pending | self.skipped

    @property
    def sent(self) -> int:
        return sum(v[0] for v in self.accounts.values())

    @property
    def failed(self) -> int:
        return sum(v[1] for v in self.accounts.values())


def _as_int(text: str) -> int:
    try:
        return int(text)
    except ValueError:
        return 0


def _parse_line(day: Day, line: str) -> None:
    """把一行日志归到这一夜的结局里(认不出的行直接忽略)。"""
    matched = _COMPLETE_RE.search(line)
    if matched:
        day.accounts[matched.group(1)] = (
            _as_int(matched.group(2)),
            _as_int(matched.group(3)),
        )
        return
    matched = _NO_PENDING_RE.search(line)
    if matched:
        day.no_pending.add(matched.group(1))
        return
    matched = _SKIP_RE.search(line)
    if matched:
        day.skipped.add(matched.group(1))
        return
    matched = _SUCCESS_RE.search(line)
    if matched:
        day.successes.append(matched.group(1))
        return
    matched = _FAIL_RE.search(line)
    if matched:
        day.failures.append(matched.group(1))


def log_files() -> list[Path]:
    """SPARK 日志本体 + 轮转文件(spark.log.1 / spark.log.7.gz ...), 顺序无关。

    只认 logrotate 真正产出的名字(spark.log.N / spark.log.N.gz)。runtime/ 里还躺着
    一次性的历史归档 spark.log.pre-sync-20260927, 把它算进来会让"日志覆盖起点"
    一路退到两个月前(实测踩过)。
    """
    files: list[Path] = []
    if LOG_FILE.is_file():
        files.append(LOG_FILE)
    parent = LOG_FILE.parent
    if parent.is_dir():
        rotated = re.compile(r"^" + re.escape(LOG_FILE.name) + r"\.\d+(?:\.gz)?$")
        files.extend(
            sorted(p for p in parent.glob(LOG_FILE.name + ".*") if rotated.match(p.name))
        )
    return files


def _read_lines(path: Path) -> list[str]:
    try:
        if path.suffix == ".gz":
            with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fh:
                return fh.read().splitlines()
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def collect(start: date, end: date, files: list[Path] | None = None) -> dict[date, Day]:
    """归集 [start, end] 内每个自然日的结局; 没有任何行的日子不出现在结果里。"""
    days: dict[date, Day] = {}
    for path in files if files is not None else log_files():
        for line in _read_lines(path):
            matched = _LINE_DATE_RE.match(line)
            if not matched:
                continue
            try:
                day = date.fromisoformat(matched.group(1))
            except ValueError:
                continue
            if not (start <= day <= end):
                continue
            bucket = days.setdefault(day, Day())
            bucket.line_count += 1
            _parse_line(bucket, line)
    return days


def _coverage_start(files: list[Path] | None = None) -> date | None:
    """日志最早能追溯到哪一天(取各文件首行日期最小值)。

    区分「那晚没跑」和「那晚的日志已被轮转掉」: 若不扣掉这段无记录区间,
    报告会诬告板子断电 —— 一次假告警就足以让人不再相信这份报告。
    """
    earliest: date | None = None
    for path in files if files is not None else log_files():
        lines = _read_lines(path)
        matched = _LINE_DATE_RE.match(lines[0]) if lines else None
        if not matched:
            continue
        try:
            day = date.fromisoformat(matched.group(1))
        except ValueError:
            continue
        if earliest is None or day < earliest:
            earliest = day
    return earliest


def _broken_friends(days: dict[date, Day]) -> list[tuple[str, date]]:
    """仍断着的好友 → (名字, 最近一次失败日): 最后一次成功早于最后一次失败。"""
    last_ok: dict[str, date] = {}
    last_fail: dict[str, date] = {}
    for day in sorted(days):
        for name in days[day].successes:
            last_ok[name] = day
        for name in days[day].failures:
            last_fail[name] = day
    return [
        (name, fail_day)
        for name, fail_day in sorted(last_fail.items())
        if not (name in last_ok and last_ok[name] >= fail_day)
    ]


def build_report(today: date, start: date, end: date, days: dict[date, Day]) -> str:
    """把 [start, end] 的结果压成几行纯文本(手机/终端都读得下)。"""
    nights = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    present = [d for d in nights if d in days]
    sent = sum(days[d].sent for d in present)
    failed = sum(days[d].failed for d in present)
    missing = [d for d in nights if d not in days and d < today]
    head = (
        f"{start.month}-{start.day:02d} ~ {end.month}-{end.day:02d} 这 {len(nights)} 晚："
        f"共续上 {sent} 次，失败 {failed} 次"
    )
    lines = [f"【续火花周报】{today.month}月{today.day}日", head]
    if missing:
        lines.append(
            "⚠️ 这几晚完全没有日志(板子没跑/断电/断网)："
            + "、".join(f"{d.month}-{d.day:02d}" for d in missing)
        )
    broken = _broken_friends(days)
    if not broken:
        lines.append("需要你动手的：没有")
    else:
        for name, fail_day in broken:
            ago = (today - fail_day).days
            if ago <= GRACE_DAYS:
                lines.append(
                    f"👉 {name}：从 {fail_day.month}-{fail_day.day:02d} 起没发成功，"
                    f"已 {ago} 天，补救窗口约还剩 {GRACE_DAYS - ago} 天"
                )
            else:
                lines.append(
                    f"👉 {name}：已 {ago} 天，超过约 {GRACE_DAYS} 天的补救窗口，"
                    "可能要重新开始攒了"
                )
    return "\n".join(lines)


def run(days_back: int = 7, *, now: datetime | None = None) -> int:
    now = now or datetime.now()  # noqa: DTZ005 — 全项目时间口径=机器本地时
    today = now.date()
    # 00:00 那轮的日志日期是"今天"; 凌晨 2 点前这轮可能还在跑, 不算漏跑。
    end = today if now.hour >= JUDGE_AFTER_HOUR else today - timedelta(days=1)
    start = end - timedelta(days=days_back - 1)
    files = log_files()
    cov = _coverage_start(files)
    days = collect(today - timedelta(days=SUCCESS_LOOKBACK_DAYS), end, files)
    eff_start = start if cov is None else max(start, cov)
    report = build_report(today, eff_start, end, days)
    print(report)
    try:
        REPORT_FILE.parent.mkdir(parents=True, exist_ok=True)
        REPORT_FILE.write_text(report + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"[weekly] 周报落盘失败(忽略): {exc}", file=sys.stderr)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="抖音续火花周报(按需查看, 不推送)")
    parser.add_argument("--days", type=int, default=7, help="回看几晚(默认 7)")
    args = parser.parse_args()
    if args.days < 1:
        parser.error("--days 至少为 1")
    return run(days_back=args.days)


if __name__ == "__main__":
    sys.exit(main())
