"""probe_relight3.py · 只读取证 v3: 点击一次后长观察 4 分钟, 区分「慢加载」vs「点击未触发打开」。

v1: 点击命中行, 面板进入永久转圈(18s 观察窗)。v2: 撞板子抖动, 列表 150s 没渲染出来。
v3 只做一件事: 等列表渲染好 → 点一次 → 每 10s 记录一次页面状态(ed/spinner/右半区文本量),
共 240s。若最终挂载 = 慢加载, 发送前等待窗口要拉长; 若始终 spinner = 点击没触发打开或会话打不开。
"""

import json
import sys
import time

from playwright.sync_api import sync_playwright

from logutil import log
from src.config import CHAT_URL, load_config
from src.finder import wait_chat_list, wait_chat_ui
from src.sender import click_friend
from src.session import close_session, open_session

NAME = sys.argv[1] if len(sys.argv) > 1 else "好友A"
ACC_FILTER = sys.argv[2] if len(sys.argv) > 2 else "13800000002"

JS_STATE = """() => {
    const ed = document.querySelector('[contenteditable="true"]');
    let rightLen = 0, spin = 0, scanned = 0;
    for (const el of document.querySelectorAll('body *')) {
        if (++scanned > 3500) break;
        let r; try { r = el.getBoundingClientRect(); } catch (e) { continue; }
        if (r.width <= 0 || r.height <= 0 || r.x < 320) continue;
        const cls = (el.className||'').toString().toLowerCase();
        if (cls.includes('load') || cls.includes('spin')) spin++;
        if (el.children.length === 0) rightLen += (el.innerText||'').trim().length;
    }
    return {ed: !!ed, spin, rightLen};
}"""


def main():
    cfg = load_config()
    acc = next(a for a in cfg["accounts"] if ACC_FILTER in str(a.get("name", "")))
    with sync_playwright() as p:
        b, ctx, page = open_session(p, cfg, acc)
        try:
            page.goto(CHAT_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(500)
            wait_chat_ui(page)
            if not wait_chat_list(page):
                log("[probe3] 列表未渲染, 本次取证作废(板子抖动, 重跑)")
                return
            log(f"[probe3] 点击前状态: {page.evaluate(JS_STATE)}")
            click_friend(page, NAME)
            t0 = time.time()
            mounted = False
            while time.time() - t0 < 240:
                st = page.evaluate(JS_STATE)
                log(f"[probe3] +{time.time() - t0:5.0f}s {json.dumps(st)}")
                if st["ed"]:
                    mounted = True
                    break
                time.sleep(10)
            log(
                f"[probe3] 结论: 点击后{'挂载了(慢加载)' if mounted else '4分钟内始终无输入框'}"
            )
            with open("/tmp/probe_relight3.png", "wb") as f:
                f.write(page.screenshot(full_page=False))
        finally:
            close_session(b, ctx)
    log("[probe3] 完成(未发送/未写 state)")


if __name__ == "__main__":
    main()
