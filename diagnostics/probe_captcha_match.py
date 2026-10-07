"""probe_captcha_match.py · 只读实测: 在真实登录态 chat 页上, 逐个 CAPTCHA_SELECTORS
选择器到底匹不匹配、匹到的元素是否可见(不点击/不填充/不滚动, 不调用 login/sender)。

2026-10-07 假设验证: login.py 的 CAPTCHA_SELECTORS 含 `iframe[src*='captcha']` 与
`[class*='captcha']`; chat 页常驻 `rmc-nocaptcha` iframe, 而 "nocaptcha" 含子串
"captcha", 于是 `_captcha_visible()` 可能恒 True, 令 `password_login()` 在 cookie 过期
这一唯一无人值守恢复路径上结构性失效。本脚本产出**实测证据**: 每个选择器的匹配元素
(tag / src|class / rect / computed visibility|display), 以及页面上所有 iframe 的 src。

严格只读: 仅 `page.goto` + `page.evaluate` 查询。绝不交互验证码/滑块, 绝不发送消息,
绝不点击好友, 绝不 import/call login.password_login / auto_login / sender.*。

用法: `python diagnostics/probe_captcha_match.py` (父目录名 diagnostics 使日志走
runtime/spark.test.log, 不污染生产 spark.log)。
"""

import json
import sys

from playwright.sync_api import sync_playwright

from logutil import log
from src.config import CHAT_URL, load_config
from src.login import CAPTCHA_SELECTORS
from src.session import close_session, open_session

ACC_NAME = sys.argv[1] if len(sys.argv) > 1 else "main"

# 每个选择器 → 匹配元素: tag / src|class(前120) / rect / computed visibility|display
JS_MATCH = """(sel) => {
    let els;
    try { els = [...document.querySelectorAll(sel)]; }
    catch (e) { return {error: String(e), count: 0, matched: []}; }
    const out = [];
    for (const el of els) {
        const r = el.getBoundingClientRect();
        const cs = getComputedStyle(el);
        out.push({
            tag: el.tagName,
            src: (el.getAttribute('src') || '').slice(0, 120),
            cls: (el.getAttribute('class') || el.className || '').toString().slice(0, 120),
            x: Math.round(r.x), y: Math.round(r.y),
            w: Math.round(r.width), h: Math.round(r.height),
            visibility: cs.visibility, display: cs.display,
        });
    }
    return {count: els.length, matched: out};
}"""

# 所有 iframe 的 src(前140) + class + 尺寸
JS_IFRAMES = """() => [...document.querySelectorAll('iframe')].map((f) => {
    const r = f.getBoundingClientRect();
    return {
        src: (f.getAttribute('src') || '').slice(0, 140),
        cls: (f.getAttribute('class') || '').toString().slice(0, 120),
        w: Math.round(r.width), h: Math.round(r.height),
    };
})"""


def resolve_account(cfg: dict) -> dict:
    """取目标账号; WSL 的 config.json 无 accounts 时按 config.example.json 的
    main 映射(storage.json/state.json)兜底。

    只读取证: 剥离 account/password 凭据, 使 session._ensure_login 无法触发
    auto_login/password_login —— 未登录时只会打印指引并抛 LoginRequiredError
    停止(2026-10-07 前是 sys.exit(2), 会带走整个进程), 绝不登录。
    """
    src = next((a for a in cfg.get("accounts", []) if a.get("name") == ACC_NAME), None)
    if src is None:
        if ACC_NAME == "main":
            src = {
                "name": "main",
                "storage_file": "storage.json",
                "state_file": "state.json",
            }
        else:
            src = {"name": ACC_NAME}
    return {
        "name": src.get("name", ACC_NAME),
        "storage_file": src.get("storage_file"),
        "state_file": src.get("state_file"),
    }


def main():
    cfg = load_config()
    cfg["auto_login"] = False  # 双保险: 绝不自动登录(见 _ensure_login 的 auto_login 门)
    acc = resolve_account(cfg)
    log(f"[probe] 目标账号={ACC_NAME} storage_file={acc.get('storage_file')}")
    with sync_playwright() as p:
        b, ctx, page = open_session(p, cfg, acc)
        try:
            # 复刻调度器 goto(scheduler.py:269), 只读导航, 不做任何交互
            page.goto(CHAT_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(3000)
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            page.wait_for_timeout(2000)
            log(f"[probe] 页面: url={page.url!r} title={page.title()!r}")

            log("[probe] === 逐个 CAPTCHA_SELECTORS 匹配实测(只读) ===")
            for sel in CAPTCHA_SELECTORS:
                res = page.evaluate(JS_MATCH, sel)
                log(
                    f"[probe] selector {sel!r} -> count={res.get('count')}"
                    + (f" error={res['error']}" if res.get("error") else "")
                )
                for m in res.get("matched", []):
                    log("[probe]   match " + json.dumps(m, ensure_ascii=False))

            iframes = page.evaluate(JS_IFRAMES)
            log(f"[probe] === 页面 iframe 共 {len(iframes)} 个 ===")
            for f in iframes:
                log("[probe]   iframe " + json.dumps(f, ensure_ascii=False))
        finally:
            close_session(b, ctx)
    log("[probe] 完成(全程只读: 未点击/未填充/未滚动验证码, 未调用 login/sender)")


if __name__ == "__main__":
    main()
