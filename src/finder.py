"""元素查找通用工具：选择器候选、聊天区域等待、会话列表等待。"""

from __future__ import annotations

from rustwright.sync_api import Page

from logutil import log

from .debug import dump_page

CHAT_UI_SELECTORS = [
    "[data-e2e='chat']",
    "[data-e2e*='chat']",
    "[class*='chat']",
    "div[class*='list']",
    "[class*='message']",
    "a[href*='/chat']",
]


def find(page: Page, selectors, wait_ms: int = 1500):
    """依次 wait_for_selector 每个候选; 命中打印日志并返回 locator, 全败返回 None。

    wait_ms 缩短后失败时等待更短, 避免在不存在的选择器上空等满 5s。
    """
    if isinstance(selectors, str):
        selectors = [selectors]
    for sel in selectors:
        try:
            handle = page.wait_for_selector(sel, state="attached", timeout=wait_ms)
            if handle is not None:
                log(f"命中选择器: {sel}")
                return page.locator(sel).first
        except Exception:
            continue
    log(f"[debug] 以下候选选择器均未命中: {selectors}")
    dump_page(page)
    return None


def wait_chat_ui(page: Page) -> bool:
    hit = find(page, CHAT_UI_SELECTORS)
    if hit is not None:
        log("主聊天区域已就绪")
        return True
    try:
        page.wait_for_url(lambda u: "/chat" in u, timeout=2500)
        log("URL 已稳定在 /chat")
        return True
    except Exception:
        log("[debug] 等待聊天区域/URL 稳定超时")
        return False


def wait_chat_list(page: Page, tries: int = 24, interval_ms: int = 5000) -> bool:
    """轮询等待左侧会话列表「真正渲染出内容」。

    旧判定 querySelectorAll('[class*=conversation]').length>0 会命中空骨架容器,
    板子 Xvfb 软渲染下列表 ~75s 才填充, 44s 即误判就绪导致发现阶段空跑
    (2026-09-24 实测)。新判定要求至少一个 conversation 元素 innerText 非空。

    列表中无会话(新账号)时也会超时返回 False, 不抛错。
    """
    js = (
        "() => Array.from(document.querySelectorAll('[class*=conversation]'))"
        ".filter(el => (el.innerText || '').trim().length > 0).length"
    )
    for i in range(tries):
        try:
            count = page.evaluate(js)
        except Exception:
            count = 0
        if count and count > 0:
            log(f"[wait] 会话列表已渲染出 {count} 个会话项 (第 {i + 1} 轮)")
            return True
        page.wait_for_timeout(interval_ms)
    log("[wait] 等待会话列表内容超时(可能确无会话, 或页面渲染异常)")
    return False
