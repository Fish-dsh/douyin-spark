"""probe_relight6.py · 只读: 全新会话, 真实鼠标点「昵称文本中心」, 90s 轮询挂载延迟。

v5(行中心, 真实鼠标)90s 未挂载; v4(V1 文本中心真实鼠标 25s 未挂载 → V2 合成事件后立刻挂载)。
分歧点: 挂载到底是 V1 的延迟生效(>25s)还是 V2 的功劳? 本探针复刻 V1 动作、把窗口拉到 90s。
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

JS_TEXT = """(name) => {
    for (const el of document.querySelectorAll('span,div')) {
        if ((el.innerText||'').trim() === name) {
            const r = el.getBoundingClientRect();
            return {x: (r.x+r.width/2)|0, y: (r.y+r.height/2)|0};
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
                log("[probe6] 列表未渲染, 作废重跑")
                return
            geo = page.evaluate(JS_TEXT, NAME)
            log(f"[probe6] 昵称文本中心: {geo}")
            t0 = time.time()
            page.mouse.click(geo["x"], geo["y"])
            log("[probe6] 真实鼠标点击(文本中心)已发出, 轮询 90s")
            mounted_at = None
            while time.time() - t0 < 90:
                if page.evaluate(JS_MOUNT):
                    mounted_at = time.time() - t0
                    break
                time.sleep(2)
            log(
                f"[probe6] 结论: {'挂载 +' + format(mounted_at, '.0f') + 's' if mounted_at else '90s 未挂载'}"
            )
        finally:
            close_session(b, ctx)
    log("[probe6] 完成(未发送/未写 state)")


if __name__ == "__main__":
    main()
