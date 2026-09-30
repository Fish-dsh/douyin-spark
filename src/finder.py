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


def page_render_state(page: Page) -> str:
    """检测页面渲染状态: 返回 'blank'(渲染挂死) 或 'content'(有实质内容)。

    2026-09-30 事故: headless 下渲染挂死, body 全空, 发现策略全部未命中,
    被误判为「选择器失效」触发 AI 自愈(根因错判, 白烧 35 分钟 API)。
    body 全空 = 瞬时渲染问题, 重开会话即可; 有内容但列表超时才疑似选择器失效。
    阈值 50 字符: 正常聊天页有导航/标题/会话文本, 远超此值; 挂死页 body 为空。
    """
    js = "() => document.body ? (document.body.innerText || '').trim().length : 0"
    try:
        n = int(page.evaluate(js) or 0)
    except Exception:
        return "blank"
    return "content" if n >= 50 else "blank"


def wait_chat_list(page: Page, tries: int = 30, interval_ms: int = 5000) -> bool:
    """轮询等待左侧会话列表「真正渲染出内容」。

    旧判定 querySelectorAll('[class*=conversation]').length>0 会命中空骨架容器,
    板子 Xvfb 软渲染下列表 ~75s 才填充, 44s 即误判就绪导致发现阶段空跑
    (2026-09-24 实测)。新判定要求至少一个 conversation 元素 innerText 非空。
    默认 30×5s=150s 上限: 覆盖板子软渲染最慢 ~75s 的实测, 并留一倍余量
    (2026-09-30 事故: 旧默认 36s 不够, 导致 0 火花)。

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
    log(
        f"[ERROR] 等待会话列表内容超时({tries * interval_ms // 1000}s): "
        "会话列表始终未渲染出内容。可能原因: ①页面渲染挂死(body 空, 应重开会话) "
        "②选择器失效(页面有内容但结构变了) ③确无任何会话。"
        "请结合 page_render_state 判别, 勿直接触发 AI 自愈"
    )
    return False
