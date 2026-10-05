"""probe_relight.py · 只读取证: 重燃会话点击后会话面板长什么样(不发送/不写 state)。

2026-10-06 挂起事项取证工具: 好友A/你的明天 两晚表情+文字双失败, 假设=重燃会话
面板没有普通输入框(真·特殊版式)。本脚本复刻发送前的动作(goto→等待→点击→等
contenteditable 15s), 然后 dump: 输入框是否存在/尺寸、verify_chat_opened 结果、
面板根祖先链、页面顶部文本、截图。用完即删, 不进仓库。
"""

import json
import sys
import time

from playwright.sync_api import sync_playwright

from logutil import log
from src.config import CHAT_URL, load_config
from src.finder import wait_chat_list, wait_chat_ui
from src.sender import click_friend, verify_chat_opened
from src.session import close_session, open_session

NAME = sys.argv[1] if len(sys.argv) > 1 else "好友A"
ACC_FILTER = sys.argv[2] if len(sys.argv) > 2 else "13800000002"

JS_LAYOUT = """() => {
    const out = {ed: null, chains: [], header: [], vw: innerWidth, vh: innerHeight};
    const ed = document.querySelector('[contenteditable="true"]');
    if (ed) {
        const r = ed.getBoundingClientRect();
        out.ed = {x: r.x|0, y: r.y|0, w: r.width|0, h: r.height|0,
                  placeholder: ed.innerText.trim().slice(0,20)};
        let p = ed, i = 0;
        while (p && i++ < 10) {
            const rr = p.getBoundingClientRect();
            out.chains.push({d: i, tag: p.tagName, cls: (p.className||'').toString().slice(0,60),
                             w: rr.width|0, h: rr.height|0, y: rr.y|0});
            p = p.parentElement;
        }
    }
    let n = 0;
    for (const el of document.querySelectorAll('div,span,h1,h2,h3')) {
        if (n >= 8) break;
        const r = el.getBoundingClientRect();
        if (r.y < 120 && r.y > 20 && r.width > 50 && el.children.length === 0) {
            const t = (el.innerText||'').trim();
            if (t) { out.header.push(t.slice(0,40)); n++; }
        }
    }
    return out;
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
            wait_chat_list(page)
            log(f"[probe] 点击『{NAME}』")
            clicked = click_friend(page, NAME)
            log(f"[probe] click_friend -> {clicked!r}")
            try:
                page.wait_for_selector(
                    '[contenteditable="true"]', state="visible", timeout=15000
                )
                log("[probe] contenteditable 已出现(15s 内)")
            except Exception:
                log("[probe] !! contenteditable 15s 未出现 —— 特殊版式假设的直接证据")
            time.sleep(2)
            log("[probe] verify_chat_opened -> " + repr(verify_chat_opened(page, NAME)))
            layout = page.evaluate(JS_LAYOUT)
            log("[probe] layout=" + json.dumps(layout, ensure_ascii=False))
            shot = page.screenshot(full_page=False)
            with open("/tmp/probe_relight.png", "wb") as f:
                f.write(shot)
            log("[probe] 截图 -> /tmp/probe_relight.png")
        finally:
            close_session(b, ctx)
    log("[probe] 完成(未发送任何消息, 未写 state)")


if __name__ == "__main__":
    main()
