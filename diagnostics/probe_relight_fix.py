"""probe_relight_fix.py · 验证已部署的会话面板抢救链能否让好友A真正发出。

10-06 00:10 生产 run 用的是部署前的旧代码(日志零 [核对]/零心跳, click→send 同秒、
find 落到 input[type=text] 搜索框假发送), 因此新加的 contenteditable 可见等待 +
synthetic_click_row 抢救从未被演练。本脚本复用板上真实的 process_friend(dry_run=False):
内容框等待→抢救→身份核对→表情/文字发送→确认, 全程走已部署代码。

副作用边界: 只对该会话发一条「续火花」(好友A当日尚无 10-06 消息, 即生产该发的日常火花,
非重复); process_friend 不写 state 的 sent 列表(由调用方负责), 仅刷新 storage 登录态。
红线: 遇滑块/验证码不触碰——is_logged_in 判未登录时 process_friend 自行返回 logged_out。
"""

import os
import sys
import time

os.environ.setdefault("SPARK_LOG_FILE", "/opt/douyin-spark/runtime/probe_fix.log")

from playwright.sync_api import sync_playwright

from logutil import log
from src.config import load_config
from src.scheduler import process_friend
from src.session import close_session, open_session

NAME = sys.argv[1] if len(sys.argv) > 1 else "好友A"
ACC_FILTER = sys.argv[2] if len(sys.argv) > 2 else "13800000002"


def main():
    cfg = load_config()
    acc = next(a for a in cfg["accounts"] if ACC_FILTER in str(a.get("name", "")))
    with sync_playwright() as p:
        b, ctx, page = open_session(p, cfg, acc)
        try:
            status, sent = "error", False
            try:
                status, sent = process_friend(page, acc, NAME, dry_run=False)
            except Exception as exc:
                log(f"[probe_fix] process_friend 抛异常: {type(exc).__name__}: {exc}")
            shot = f"/opt/douyin-spark/runtime/vision_shots/probe_fix-{int(time.time())}.png"
            try:
                page.screenshot(path=shot)
                log(f"[probe_fix] 截图: {shot}")
            except Exception as exc:
                log(f"[probe_fix] 截图失败: {type(exc).__name__}: {exc}")
            log(f"[probe_fix] 结论 status={status} sent={sent}")
            print(f"PROBE_RESULT status={status} sent={sent}")
        finally:
            close_session(b, ctx)


if __name__ == "__main__":
    main()
