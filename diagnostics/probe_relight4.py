"""probe_relight4.py · 只读取证 v4: 四种点击变体逐一尝试, 找出能打开『好友A』会话的动作。

v3 结论: get_by_text(exact) 的 .click() 后 211s 右栏零变化(无 ed/无 spinner/rightLen 恒 0)
——不是慢, 是会话根本没被打开。且点击前右栏就空着(未选中任何会话)。
v4 变体(每个点击后轮询 25s, 挂载即停):
  V1 page.mouse.click(昵称文本框中心)      —— 真实坐标鼠标
  V2 行容器 dispatchEvent(pointer/mouse 序列) —— JS 合成事件
  V3 点该行头像(img)                        —— 换子元素
  V4 dblclick 行中心                        —— 双击
只读: 不发送、不写 state。
"""

import json
import sys
import time

from playwright.sync_api import sync_playwright

from logutil import log
from src.config import CHAT_URL, load_config
from src.finder import wait_chat_list, wait_chat_ui
from src.session import close_session, open_session

NAME = sys.argv[1] if len(sys.argv) > 1 else "好友A"
ACC_FILTER = sys.argv[2] if len(sys.argv) > 2 else "13800000002"

JS_MOUNT = """() => !!document.querySelector('[contenteditable="true"]')"""

# 返回昵称文本元素与其"行"祖先的几何信息
JS_ROW = """(name) => {
    for (const el of document.querySelectorAll('span,div')) {
        const t = (el.innerText||'').trim();
        if (t === name) {
            let row = el;
            for (let i = 0; i < 8; i++) {
                const r = row.getBoundingClientRect();
                if (r.height >= 40 && r.width >= 200) break;
                row = row.parentElement || row;
            }
            const rr = row.getBoundingClientRect();
            const tr = el.getBoundingClientRect();
            const img = row.querySelector('img');
            const ir = img ? img.getBoundingClientRect() : null;
            return {row: {x: (rr.x+rr.width/2)|0, y: (rr.y+rr.height/2)|0, h: rr.height|0},
                    text: {x: (tr.x+tr.width/2)|0, y: (tr.y+tr.height/2)|0},
                    avatar: ir ? {x: (ir.x+ir.width/2)|0, y: (ir.y+ir.height/2)|0} : null,
                    rowCls: (row.className||'').toString().slice(0,80)};
        }
    }
    return null;
}"""

JS_DISPATCH = """(pt) => {
    const el = document.elementFromPoint(pt.x, pt.y);
    if (!el) return 'no element at point';
    const chain = [];
    let p = el; for (let i=0;i<4 && p;i++) { chain.push(p.tagName+'.'+((p.className||'').toString().slice(0,30))); p=p.parentElement; }
    for (const type of ['pointerover','pointerdown','mousedown','pointerup','mouseup','click']) {
        const Ev = type.startsWith('pointer') ? PointerEvent : MouseEvent;
        el.dispatchEvent(new Ev(type, {bubbles: true, cancelable: true, clientX: pt.x, clientY: pt.y}));
    }
    return chain.join(' < ');
}"""


def wait_mount(page, tag, seconds=25):
    t0 = time.time()
    while time.time() - t0 < seconds:
        if page.evaluate(JS_MOUNT):
            log(f"[probe4] {tag}: 挂载成功 (+{time.time() - t0:.0f}s)")
            return True
        time.sleep(3)
    log(f"[probe4] {tag}: {seconds}s 未挂载")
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
            if not wait_chat_list(page):
                log("[probe4] 列表未渲染, 取证作废(重跑)")
                return
            geo = page.evaluate(JS_ROW, NAME)
            log(f"[probe4] 行几何: {json.dumps(geo, ensure_ascii=False)}")
            if not geo:
                log("[probe4] 找不到昵称文本元素")
                return
            log("[probe4] V1: mouse.click(昵称文本中心)")
            page.mouse.click(geo["text"]["x"], geo["text"]["y"])
            ok = wait_mount(page, "V1")
            if not ok:
                log("[probe4] V2: dispatchEvent 序列点到行中心元素")
                chain = page.evaluate(JS_DISPATCH, geo["row"])
                log(f"[probe4] V2 命中元素链: {chain}")
                ok = wait_mount(page, "V2")
            if not ok and geo.get("avatar"):
                log("[probe4] V3: mouse.click(头像中心)")
                page.mouse.click(geo["avatar"]["x"], geo["avatar"]["y"])
                ok = wait_mount(page, "V3")
            if not ok:
                log("[probe4] V4: dblclick(行中心)")
                page.mouse.dblclick(geo["row"]["x"], geo["row"]["y"])
                ok = wait_mount(page, "V4")
            log(
                f"[probe4] 结论: {'找到可打开会话的点击变体' if ok else '四种变体全部打不开该会话'}"
            )
            with open("/tmp/probe_relight4.png", "wb") as f:
                f.write(page.screenshot(full_page=False))
        finally:
            close_session(b, ctx)
    log("[probe4] 完成(未发送/未写 state)")


if __name__ == "__main__":
    main()
