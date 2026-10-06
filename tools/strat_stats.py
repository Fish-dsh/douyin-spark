#!/usr/bin/env python3
"""strat_stats.py · 策略健康度统计(离线日志分析, ChatGPT 外部评审 round-2 ③)。

回答一个问题: 「哪一层在养活整个系统」。发送链路是多层的(表情→文字A→文字B;
定位是策略1..N 逐个试), 但删哪层、留哪层过去靠印象。本工具只解析生产日志
runtime/spark.log 里**已经存在**的行, 不要求热路径埋任何计数器:

    [定位] 策略『X』命中并点击了...          → 定位层命中
    [定位] 第N轮 策略『X』未命中: ...        → 定位层未命中
    [发送] 生效策略: 表情已发送...            → 发送层: 表情 赢
    [发送] 生效策略: 表情失败...              → 发送层: 表情 输
    [发送] 生效策略: 策略A 生效... / 策略B... → 发送层: 文字A/文字B 赢

按天分桶统计每层「出场/命中/最终赢」, 出场多而从不养活下游的层 = 删除候选;
首层赢下 95% 的仗 = 后面几层是纯保险, 改动它们要格外谨慎。

用法:
    .venv/bin/python tools/strat_stats.py                    # 默认 runtime/spark.log
    .venv/bin/python tools/strat_stats.py --days 7 a.log     # 只看最近 7 天
只读工具, 不写任何状态; 测试日志会混在同一文件里(好友名带「测试」), 用 --grep 排除或留意量级。
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

_TS = re.compile(r"^\[(\d{4}-\d{2}-\d{2}) ")
_LOC_HIT = re.compile(r"\[定位\] 策略『(.+?)』命中")
_LOC_MISS = re.compile(r"\[定位\] .*策略『(.+?)』未命中")
_EFF = re.compile(r"\[发送\] 生效策略: (.+)")
_CV = re.compile(r"\[cv_fallback\] used=(\d+) found=(\d+) clicked=(\d+) verified=(\d+)")


def _classify_send(detail: str) -> str | None:
    if detail.startswith("表情已发送"):
        return "表情"
    if detail.startswith("表情失败"):
        return "表情!"
    if detail.startswith("策略A 生效"):
        return "文字A"
    if detail.startswith("策略B 生效"):
        return "文字B"
    if detail.startswith(("策略A/B均失败", "未定位到输入框")):
        return "文字全败"
    return None


def parse(files: list[Path]) -> dict[str, dict[str, int]]:
    """→ {("2026-10-05", "定位/get_by_text(exact)"): n, ...} 计数表。"""
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for f in files:
        try:
            fh = f.open(encoding="utf-8", errors="replace")
        except OSError as exc:
            print(f"[strat_stats] 跳过 {f}: {exc}", file=sys.stderr)
            continue
        day = "?"
        with fh:
            for line in fh:
                m = _TS.match(line)
                if m:
                    day = m.group(1)
                m = _CV.search(line)
                if m:
                    used, found, clicked, verified = (int(g) for g in m.groups())
                    counts[(day, "cv/used")] += used
                    counts[(day, "cv/found")] += found
                    counts[(day, "cv/clicked")] += clicked
                    if verified:
                        counts[(day, "发送/视觉兜底✓")] += 1
                        counts[(day, "发送/总会话数")] += 1
                    elif used:
                        counts[(day, "发送/视觉兜底✗")] += 1
                    continue
                m = _LOC_HIT.search(line)
                if m:
                    counts[(day, f"定位/{m.group(1)}✓")] += 1
                    counts[(day, "定位/总会话数")] += 1
                    continue
                m = _LOC_MISS.search(line)
                if m:
                    counts[(day, f"定位/{m.group(1)}!")] += 1
                    continue
                m = _EFF.search(line)
                if m:
                    cls = _classify_send(m.group(1).strip())
                    if cls == "表情":
                        counts[(day, "发送/表情✓")] += 1
                        counts[(day, "发送/总会话数")] += 1
                    elif cls == "表情!":
                        counts[(day, "发送/表情✗")] += 1
                    elif cls in ("文字A", "文字B"):
                        counts[(day, f"发送/{cls}✓")] += 1
                        counts[(day, "发送/总会话数")] += 1
                    elif cls == "文字全败":
                        counts[(day, "发送/文字兜底也失败✗")] += 1
    return counts


def _render(
    counts: dict, day: str, stage: str, layers: list[str], win_s: str, lose_s: str
) -> list[str]:
    total = counts.get((day, f"{stage}/总会话数"), 0)
    lines = [f"  {stage}层 (赢下会话数 {total})"]
    for name in layers:
        win = counts.get((day, f"{stage}/{name}{win_s}"), 0)
        lose = counts.get((day, f"{stage}/{name}{lose_s}"), 0)
        appear = win + lose
        if appear == 0:
            continue
        lines.append(
            f"    {name:<28} 出场{appear:>5}  赢{win:>4}  输{lose:>4}"
            f"  {win / appear * 100:5.1f}%赢"
        )
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("logs", nargs="*", type=Path, default=None)
    ap.add_argument("--days", type=int, default=0, help="只看最近 N 天(按日志内日期)")
    args = ap.parse_args()
    files = args.logs or [REPO / "runtime" / "spark.log"]
    counts = parse(files)
    if not counts:
        print("[strat_stats] 日志里没有可解析的策略行(文件对不对? 格式漂移了?)")
        return 1

    days = sorted({d for d, _ in counts if d != "?"})
    if args.days:
        cutoff = (datetime.now() - timedelta(days=args.days)).strftime("%Y-%m-%d")
        days = [d for d in days if d >= cutoff]
    loc_layers = sorted(
        {k.split("/", 1)[1].rstrip("!✓") for (_, k) in counts if k.startswith("定位/")},
    )
    snd_layers = [
        "表情",
        "文字A",
        "文字B",
        "文字兜底也失败",
        "视觉兜底",
    ]
    print(f"策略健康度 · {len(days)} 天 · {' '.join(str(f) for f in files)}")
    for d in days:
        print(f"\n== {d} ==")
        for line in _render(counts, d, "定位", loc_layers, "✓", "!"):
            print(line)
        for line in _render(counts, d, "发送", snd_layers, "✓", "✗"):
            print(line)
        used = counts.get((d, "cv/used"), 0)
        if used:
            found = counts.get((d, "cv/found"), 0)
            clicked = counts.get((d, "cv/clicked"), 0)
            verified = counts.get((d, "发送/视觉兜底✓"), 0)
            print(
                f"  视觉兜底漏斗: used={used} found={found} clicked={clicked} "
                f"verified={verified} (found高而verified低 → 禁用本层)"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
