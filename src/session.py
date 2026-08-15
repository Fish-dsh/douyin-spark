"""浏览器会话生命周期管理：启动、关闭、资源拦截、内存上报。"""

from __future__ import annotations

import sys

from playwright.sync_api import Browser, BrowserContext, Page

from login import auto_login, is_logged_in, save_state
from logutil import log

from .config import CHAT_URL, load_env

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--disable-gpu",
    "--disable-software-rasterizer",
    "--mute-audio",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-sync",
    "--disable-default-apps",
    "--disable-features=TranslateUI,MediaRouter,InterestFeedContentSuggestions",
    "--no-first-run",
    "--js-flags=--max-old-space-size=256 --max-semi-space-size=32",
    "--renderer-process-limit=1",
]

_BLOCKED_TYPES = {"media"}

_BLOCKED_DOMAINS = {
    "mon.snssdk.com", "monitor", "analytics", "beacon", "log.snssdk.com",
    "frontier.tiktokv.com", "ad.toutiao.com", "sso.toutiao.com",
}


def block_resources(page: Page) -> None:
    def _route(route):
        req = route.request
        rtype = req.resource_type
        url = req.url.lower()
        if rtype in _BLOCKED_TYPES:
            route.abort()
            return
        if any(d in url for d in _BLOCKED_DOMAINS):
            route.abort()
            return
        route.continue_()
    page.route("**/*", _route)


def memory_report(tag: str) -> None:
    """记录当前内存使用（帮助定位内存问题）。"""
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            info = {}
            for line in f:
                k, _, v = line.partition(":")
                info[k.strip()] = int(v.strip().split()[0])
        mem = info.get("MemTotal", 0) / 1024
        free = info.get("MemAvailable", 0) / 1024
        log(f"[mem:{tag}] {free:.0f}/{mem:.0f} MB available")
    except Exception as exc:
        log(f"[mem:{tag}] 读取内存信息失败: {exc}")


def free_page_memory(page: Page) -> None:
    """尝试触发浏览器 GC 并释放页面积累的内存。"""
    try:
        page.evaluate("() => { try { window.gc && window.gc(); } catch(e) {} }")
    except Exception as exc:
        log(f"[mem] GC 触发失败: {exc}")
    try:
        page.evaluate("() => { try { localStorage.clear(); } catch(e) {} }")
    except Exception as exc:
        log(f"[mem] localStorage 清理失败: {exc}")


def open_session(
    p, cfg: dict, browser: Browser | None = None
) -> tuple[Browser, BrowserContext, Page]:
    """启动会话并导航到聊天页, 返回 (browser, context, page)。

    传入 browser 时复用该实例(多好友共享浏览器, 省冷启动), 否则新建。
    """
    from login import restore_state
    if browser is None:
        browser = p.chromium.launch(headless=True, args=LAUNCH_ARGS)
        memory_report("launch")
    context = restore_state(browser)
    page = context.new_page()
    if cfg.get("block_resources", True):
        block_resources(page)
    page.goto(CHAT_URL, wait_until="commit", timeout=60000)
    page.wait_for_timeout(1500)
    if not is_logged_in(page):
        _ensure_login(browser, page, cfg)
    from .finder import wait_chat_list
    wait_chat_list(page)
    memory_report("session-ready")
    return browser, context, page


def close_session(browser: Browser | None, context: BrowserContext | None) -> None:
    """关闭会话, 释放浏览器内存。browser 为 None 时仅关闭 context(复用模式)。"""
    try:
        if context is not None:
            context.close()
    except Exception as exc:
        log(f"[session] context 关闭失败: {exc}")
    try:
        if browser is not None:
            browser.close()
    except Exception as exc:
        log(f"[session] browser 关闭失败: {exc}")


def _ensure_login(browser: Browser, page: Page, cfg: dict) -> None:
    """未登录时按配置尝试自动登录; 无法登录则打印指引并 sys.exit(2)。"""
    account, password = load_env()
    if cfg.get("auto_login") and auto_login is not None and account and password:
        log("[登录] 检测到 .env 中 DOUYIN_ACCOUNT/DOUYIN_PASSWORD, 调用 auto_login")
        try:
            ok = bool(auto_login(browser, page, account, password))
        except Exception as exc:
            log(f"[登录] auto_login 执行异常: {exc}")
            ok = False
        if ok:
            log("[登录] 账号密码自动登录成功")
            return
        log("[登录] auto_login 未能完成登录, 转人工扫码")
    elif not cfg.get("auto_login"):
        log("[登录] config.auto_login 为 false, 跳过自动登录")
    elif auto_login is None:
        log("[登录] login.py 暂未提供 auto_login 接口, 跳过自动登录")
    elif not account or not password:
        log("[登录] .env 缺少 DOUYIN_ACCOUNT/DOUYIN_PASSWORD, 跳过密码重登")
    from .debug import dump_page
    dump_page(page)
    log(
        "【未登录】请运行 .venv/bin/python login.py --qr 查看二维码图片扫码，或检查 .env 是否配置 DOUYIN_ACCOUNT/DOUYIN_PASSWORD"
    )
    sys.exit(2)


def save_session_state(context: BrowserContext, cfg: dict, tag: str = "") -> None:
    """保存登录态到 storage.json。"""
    try:
        save_state(context)
        log(f"登录态已保存{tag} (storage.json)")
    except Exception as exc:
        log(f"[state] 保存登录态失败: {exc}")