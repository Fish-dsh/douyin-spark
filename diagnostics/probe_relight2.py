"""probe_relight2.py · 只读取证 v2: 重燃会话面板停在 loading —— 是点击没触发还是会话打不开。

v1 结论: 点击列表文本后右栏永远转圈(800x600 无 contenteditable、无任何面板文本)。
v2 逐个试验并记录哪种动作能让面板挂载:
  A 等 60s(慢加载假设)
  B 再点一次(首击丢失假设)
  C 向上找整行容器, 用鼠标事件序列点行中心(点错元素假设)
  D C 之后继续等到挂载
只读: 不发送、不写 state、日志走 SPARK_LOG_FILE 重定向。用完即删。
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

JS_MOUNTED = """() => {
    const ed = document.querySelector('[contenteditable="true"]');
    const r = document.body.getBoundingClientRect();
    let spinner = false;
    for (const el of document.querySelectorAll('svg,img,div')) {
        const cls = (el.className||'').toString().toLowerCase();
        const ar = el.getBoundingClientRect();
        if (ar.x > 320 && ar.width > 100 && (cls.includes('load') || cls.includes('spin')))
            spinner = true;
    }
    return {ed: !!ed, spinner: spinner, body_len: document.body.innerText.length};
}"""

# 找包含 NAME 文本的最内层元素, 向上走到"会话行"(高度 40-160 且宽度>200 的祖先)
JS_CLICK_ROW = """(name) => {
    let target = null;
    for (const el of document.querySelectorAll('span,div,a')) {
        const t = (el.innerText||'').trim();
        if (t.startsWith(name) && el.children.length <= 3) { target = el; break; }
    }
    if (!target) return null;
    let row = target;
    for (let i = 0; i < 8; i++) {
        const r = row.getBoundingClientRect();
        if (r.height >= 40 && r.height <= 180 && r.width >= 200) break;
        if (!row.parentElement) return null;
        row = row.parentElement;
    }
    const r = row.getBoundingClientRect();
    const cx = (r.x + r.width / 2) | 0, cy = (r.y + r.height / 2) | 0;
    for (const type of ['pointerdown','mousedown','pointerup','mouseup','click']) {
        const Ev = type.startsWith('pointer') ? PointerEvent : MouseEvent;
        row.dispatchEvent(new Ev(type, {bubbles: true, clientX: cx, clientY: cy}));
    }
    return {x: cx, y: cy, h: r.height|0, w: r.width|0};
}"""


def poll(page, seconds, tag):
    t0 = time.time()
    while time.time() - t0 < seconds:
        st = page.evaluate(JS_MOUNTED)
        if st["ed"]:
            log(f"[probe2] {tag}: {time.time() - t0:.0f}s 后面板挂载了 {st}")
            return True
        time.sleep(3)
    log(f"[probe2] {tag}: 等 {seconds}s 仍未挂载 {page.evaluate(JS_MOUNTED)}")
    return False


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
            log(f"[probe2] A: get_by_text 点击『{NAME}』+ 等 60s")
            click_friend(page, NAME)
            if poll(page, 60, "A(首击后)"):
                ok = True
            else:
                log("[probe2] B: 再点一次(同策略)")
                click_friend(page, NAME)
                ok = poll(page, 30, "B(二击后)")
                if not ok:
                    log("[probe2] C: JS 找整行 + 鼠标事件序列点行中心")
                    info = page.evaluate(JS_CLICK_ROW, NAME)
                    log(f"[probe2] C 点击信息: {info}")
                    ok = poll(page, 45, "C(点行后)")
            log(f"[probe2] 最终挂载={'是' if ok else '否'}")
            shot = page.screenshot(full_page=False)
            with open("/tmp/probe_relight2.png", "wb") as f:
                f.write(shot)
            tops = page.evaluate(
                """() => { const out=[]; let n=0;
                for (const el of document.querySelectorAll('span,div,h3')) {
                    if (n>=6) break; const r=el.getBoundingClientRect();
                    if (r.y<120 && r.width>50 && el.children.length===0) {
                        const t=(el.innerText||'').trim(); if(t){out.push(t.slice(0,40));n++;} } }
                return out; }"""
            )
            log("[probe2] 顶部文本=" + json.dumps(tops, ensure_ascii=False))
        finally:
            close_session(b, ctx)
    log("[probe2] 完成(未发送/未写 state)")


if __name__ == "__main__":
    main()
