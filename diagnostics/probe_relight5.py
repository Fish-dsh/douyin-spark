"""probe_relight5.py · 只读决定性实验: 全新会话, 真实鼠标点「行中心」, 测挂载延迟。

v4 的 V2 是 V1(点文本, 等 25s)之后发出的 —— 无法区分「行容器才对」vs「任何点击都慢~30s 后挂载」。
本探针一次会话只做一件事: 等列表渲染 → page.mouse.click(行中心) → 每 2s 轮询挂载并记录秒数。
"""

import sys
import time

from playwright.sync_api import sync_playwright

from logutil import log
from src.config import CHAT_URL, load_config
from src.finder import wait_chat_list, wait_chat_ui
from src.session import close_session, open_session

NAME = sys.argv[1] if len(sys.argv) > 1 else "好友A"
ACC_FILTER = sys.argv[2] if len(sys.argv) > 2 else "13800000002"

JS_ROW = """(name) => {
    for (const el of document.querySelectorAll('span,div')) {
        if ((el.innerText||'').trim() === name) {
            let row = el;
            for (let i = 0; i < 8; i++) {
                const r = row.getBoundingClientRect();
                if (r.height >= 40 && r.width >= 200) break;
                row = row.parentElement || row;
            }
            const rr = row.getBoundingClientRect();
            return {x: (rr.x+rr.width/2)|0, y: (rr.y+rr.height/2)|0};
        }
    }
    return null;
}"""
JS_MOUNT = """() => !!document.querySelector('[contenteditable="true"]')"""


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
                log("[probe5] 列表未渲染, 作废重跑")
                return
            geo = page.evaluate(JS_ROW, NAME)
            log(f"[probe5] 行中心: {geo}")
            t0 = time.time()
            page.mouse.click(geo["x"], geo["y"])
            log("[probe5] 已发出真实鼠标点击(行中心)")
            mounted_at = None
            while time.time() - t0 < 90:
                if page.evaluate(JS_MOUNT):
                    mounted_at = time.time() - t0
                    break
                time.sleep(2)
            log(
                f"[probe5] 结论: {'挂载 +' + format(mounted_at, '.0f') + 's' if mounted_at else '90s 未挂载'}"
            )
            with open("/tmp/probe_relight5.png", "wb") as f:
                f.write(page.screenshot(full_page=False))
        finally:
            close_session(b, ctx)
    log("[probe5] 完成(未发送/未写 state)")


if __name__ == "__main__":
    main()
