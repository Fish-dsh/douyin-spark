"""抖音网页版（www.douyin.com）扫码登录模块.

对外接口:
    is_logged_in(page)
    save_state(context)
    restore_state(browser)
    scan_qr_and_login(headless=False)
    run_qr_login(headless=False)
    main()

登录态持久化到 storage.json, 供后续无人值守脚本复用。
"""

from __future__ import annotations

import glob
import json
import os
import sys
import time
from pathlib import Path

from rustwright.sync_api import Browser, BrowserContext, Page, sync_playwright

from src.config import CHAT_URL, load_env


# rustwright 在 aarch64（OrangePi 板子）无法自动下载 chromium, 需探测已装浏览器。
# 探测到后设 RUSTWRIGHT_CHROMIUM, 覆盖所有 launch 入口（板子 cron 跑 spark.py 也走这里）。
def _resolve_chromium() -> str | None:
    """返回可用的 chromium 可执行文件路径, 无则 None(交 rustwright 默认处理)。"""
    if (env := os.environ.get("RUSTWRIGHT_CHROMIUM")) and os.path.isfile(
        env
    ) and os.access(env, os.X_OK):
        return env
    for user in (str(Path.home()), "/home/orangepi"):
        for pat in ("chromium*/chrome-linux*/chrome", "chromium*/chrome-linux/chrome"):
            for hit in glob.glob(f"{user}/.cache/ms-playwright/{pat}"):
                if os.path.isfile(hit) and os.access(hit, os.X_OK):
                    os.environ["RUSTWRIGHT_CHROMIUM"] = hit
                    return hit
    return None


_resolve_chromium()

STORAGE = "storage.json"
LOGIN_TIMEOUT = 180
POLL_INTERVAL = 3.0

BASE_URL = "https://www.douyin.com/"
STORAGE_PATH = Path(__file__).resolve().parent / "runtime" / STORAGE

# 登录弹层 / 二维码候选选择器, 任一可见即认为处于未登录(待扫码)状态。
LOGIN_PANEL_SELECTORS = (
    "#login-panel",
    "#login-modal",
    "#login",
    ".login-panel",
    "[data-e2e='login-modal']",
    "[data-e2e='login-qrcode']",
)

QR_CODE_SELECTORS = (
    "img[src*='qrcode']",
    "img[src*='qrCode']",
    "img[class*='qrcode']",
    "img[class*='qr']",
    "[class*='qrcode'] img",
)

# 已登录用户信息证据
USER_INFO_SELECTORS = (
    "[data-e2e='user-info']",
    "[data-e2e='user-avatar']",
    "img[src*='douyinpic.com']",
    "img[class*='avatar']",
)

# 登录弹窗独有文本特征(选择器随版本变动时的兜底):
# 抖音网页版登录弹窗固定包含这些文案, 已登录页面不会同时出现。
LOGIN_TEXT_MARKS = (
    "扫码登录",
    "验证码登录",
    "登录即代表同意用户协议",
)

# 仅登录后可达的路径前缀, 且需满足"无登录弹层"条件。
LOGGED_URL_PREFIXES = ("/chat", "/messages", "/user", "/favorite", "/history")

# douyin 会话 cookie 名称, 存在即视为有登录态。
SESSION_COOKIES = ("sessionid", "sessionid_ss", "uid_tt")


def _log(msg: str) -> None:
    # 统一日志出口: 复用 logutil, 保留旧前缀风格
    from logutil import log

    log(msg, prefix="login")


def _element_visible(page: Page, selector: str) -> bool:
    try:
        el = page.query_selector(selector)
        return bool(el and el.is_visible())
    except Exception:
        return False


def _body_text(page: Page, limit: int = 400) -> str:
    try:
        text = page.evaluate("() => document.body.innerText") or ""
        return " ".join(str(text).split())[:limit] if text else ""
    except Exception:
        return ""


def _panel_text(page: Page, limit: int = 200) -> str:
    area = page.query_selector("#login-panel") or page.query_selector("#login")
    if not area:
        return ""
    try:
        return " ".join(area.inner_text().split())[:limit]
    except Exception:
        return ""


def _session_cookies(page: Page) -> list[str]:
    try:
        cookies = page.context.cookies("https://www.douyin.com")
        return [c["name"] for c in cookies if c["name"] in SESSION_COOKIES]
    except Exception:
        return []


def _any(page: Page, selectors: tuple[str, ...]) -> bool:
    return any(_element_visible(page, s) for s in selectors)


def is_logged_in(page: Page) -> bool:
    """判断当前 douyin.com 页面是否已登录.

    检测策略:
    1. 页面出现登录弹层/二维码        -> 未登录
    2. URL 处于 /chat 或 /user 等已登录路径且无登录弹层 -> 已登录
    3. 出现用户头像等信息元素, 或 douyin 会话 cookie 存在 -> 已登录
    每轮输出 URL、选择器命中情况与文本片段, 便于调试。
    """
    url = page.url
    path = url.removeprefix("https://www.douyin.com").split("?", 1)[0].rstrip("/")
    path_logged = any(path.startswith(p) for p in LOGGED_URL_PREFIXES)

    panel_hit = _any(page, LOGIN_PANEL_SELECTORS)
    qr_hit = _any(page, QR_CODE_SELECTORS)
    user_hit = _any(page, USER_INFO_SELECTORS)
    cookies = _session_cookies(page)

    snippet = _body_text(page, 600)
    text_hit = any(m in snippet for m in LOGIN_TEXT_MARKS)

    _log(
        f"[detect] url={url} | login_panel={panel_hit} | qrcode={qr_hit} "
        f"| user_info={user_hit} | login_text={text_hit} | path={path or '<root>'} | "
        f"logged_path={path_logged} | session_cookies={cookies}"
    )

    if snippet:
        _log(f"[detect] text='{snippet[:200]}'")

    if panel_hit or qr_hit or text_hit:
        _log("[detect] 判定=未登录: 存在登录弹层/二维码/登录文案")
        return False

    if user_hit or cookies:
        _log(f"[detect] 判定=已登录: 用户信息可见或会话 cookie={cookies}")
        return True

    if path_logged and (cookies or user_hit):
        _log(f"[detect] 判定=已登录: 处于已登录路径且无登录弹层, 且有会话依据 cookie={cookies}")
        return True

    _log("[detect] 判定=未登录: 无用户信息且非已登录路径(或处于已登录路径但无任何会话依据)")
    return False


def _show_login_panel(page: Page, timeout: float = 20.0) -> None:
    """若登录弹层未出现, 尝试点击页面上的『登录』入口使其弹出二维码。

    /chat 未登录时登录面板并非立即渲染, 实测需 6-12s; 此处轮询等待 + 多轮点击。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _any(page, LOGIN_PANEL_SELECTORS):
            _log("[action] 登录弹层已可见, 无需点击登录入口")
            return

        _log("[action] 未发现登录弹层, 尝试点击『登录』入口")
        clicked = False
        try:
            clicked = bool(
                page.evaluate(
                    """() => {
                        const els = [...document.querySelectorAll('*')].filter(
                            e => e.children.length === 0
                              && e.innerText && e.innerText.trim() === '登录'
                              && e.offsetParent !== null
                        );
                        if (els.length === 0) return false;
                        els[0].click();
                        return true;
                    }"""
                )
            )
        except Exception:
            clicked = False

        if not clicked:
            for sel in ("a:has-text('登录')", "button:has-text('登录')"):
                try:
                    page.locator(sel).first.click(timeout=2000)
                    clicked = True
                    break
                except Exception:
                    continue

        _log(
            "[action] 已点击『登录』入口, 期待二维码出现"
            if clicked
            else "[action] 未找到可点击的『登录』入口"
        )
        # 每轮尝试后等 2s 检测弹层是否浮现, 未出现则重试
        page.wait_for_timeout(2000)
    try:
        page.wait_for_selector("#login-panel", state="visible", timeout=8000)
        _log("[action] 登录弹层已出现")
    except Exception:
        _log("[action] 等待登录弹层超时, 继续轮询检测")


def save_state(context: BrowserContext, storage_path: str | Path | None = None) -> None:
    """把 context 的登录态(cookies/localStorage)写入指定 storage 文件。

    storage_path 为 None 时写入默认 STORAGE_PATH(兼容旧单账号调用)。
    """
    dest = Path(storage_path) if storage_path else STORAGE_PATH
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(dest))
        _log(f"[state] 登录态已保存到 {dest.name}")
    except Exception as exc:
        _log(f"[state] 保存登录态失败: {exc}")
        sys.exit(1)


def restore_state(browser: Browser, storage_path: str | Path | None = None) -> BrowserContext:
    """从指定 storage 文件恢复 context, 文件不存在时返回干净 context 并打日志。

    storage_path 为 None 时用默认 STORAGE_PATH(兼容旧单账号调用)。
    """
    src = Path(storage_path) if storage_path else STORAGE_PATH
    if not src.is_file():
        _log(f"[state] 未找到 {src.name}, 使用干净 context")
        return browser.new_context(
            locale="zh-CN", viewport={"width": 800, "height": 600}
        )
    try:
        context = browser.new_context(
            storage_state=str(src),
            locale="zh-CN",
            viewport={"width": 800, "height": 600},
        )
        _log(f"[state] 已从 {src.name} 恢复登录态")
        return context
    except Exception as exc:
        _log(f"[state] 恢复登录态失败({exc}), 退回干净 context")
        return browser.new_context(
            locale="zh-CN", viewport={"width": 800, "height": 600}
        )


def _open_home(page: Page) -> None:
    try:
        page.goto(BASE_URL, wait_until="domcontentloaded", timeout=30000)
        _log("[page] 已打开 https://www.douyin.com/")
    except Exception as exc:
        _log(f"[page] 打开首页失败: {exc}")
        sys.exit(1)


def _open_chat(page: Page) -> None:
    """打开聊天页: 未登录时会自动弹出登录框(扫码/密码), 是登录与续火的主入口。"""
    try:
        # 先打开首页，触发登录态检查/弹层
        page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2000)
        # 再跳转聊天页
        page.goto(CHAT_URL, wait_until="domcontentloaded", timeout=60000)
        _log("[page] 已打开 https://www.douyin.com/chat")
    except Exception as exc:
        _log(f"[page] 打开聊天页失败: {exc}")
        sys.exit(1)


def scan_qr_and_login(headless: bool = False, storage_path: str | Path | None = None) -> None:
    """交互式扫码登录主流程.

    1. 启动 chromium(headless 按参数)
    2. 打开 https://www.douyin.com/
    3. 若已有 storage.json 先恢复复用(storage_path 指定时用该文件)
    4. 等待用户扫码, 轮询 is_logged_in(page) 为 True 即成功
    5. save_state 保存并打印『登录成功, 登录态已保存』
    6. 超时未登录则提示并退出码 1
    """
    if headless:
        _log("[warn] 二维码在无头模式下不可见, 扫码前请勿使用 --headless")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless, args=["--lang=zh-CN"])
        context = restore_state(browser, storage_path)
        page = context.new_page()

        try:
            _open_chat(page)
            page.wait_for_timeout(2000)

            if is_logged_in(page):
                _log("[流程] 复用已有登录态, 无需扫码")
            else:
                _log("[流程] 未登录, 请用手机抖音扫页面上的二维码")
                _show_login_panel(page)

                start = time.monotonic()
                while time.monotonic() - start < LOGIN_TIMEOUT:
                    if is_logged_in(page):
                        break
                    if not _any(page, LOGIN_PANEL_SELECTORS):
                        _show_login_panel(page)
                    page.wait_for_timeout(int(POLL_INTERVAL * 1000))
                else:
                    _log(f"[流程] {LOGIN_TIMEOUT} 秒内未完成登录, 已退出")
                    sys.exit(1)

            save_state(context, storage_path)
        except KeyboardInterrupt:
            _log("[流程] 用户中断, 退出")
            sys.exit(130)
        except Exception as exc:
            _log(f"[流程] 登录过程出错: {exc}")
            sys.exit(1)
        finally:
            try:
                context.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass


def run_qr_login(headless: bool = False, storage_path: str | Path | None = None) -> None:
    """程序入口别名, 等价于 scan_qr_and_login。"""
    scan_qr_and_login(headless=headless, storage_path=storage_path)


# ---------------------------------------------------------------------------
# 密码登录与自动重登 (供 spark.py 无人值守调用)
# ---------------------------------------------------------------------------

LOGIN_STATE_FILE = Path(__file__).resolve().parent / "runtime" / "login_state.json"

# 密码登录入口 tab 候选文本
PASSWORD_TAB_TEXTS = ("密码登录", "账号密码登录", "使用密码登录")
# 账号输入框候选
ACCOUNT_INPUT_SELECTORS = (
    "input[placeholder*='手机号']",
    "input[placeholder*='账号']",
    "input[type='text']",
    "input[type='tel']",
)
PASSWORD_INPUT_SELECTORS = (
    "input[type='password']",
    "[type='password']",
    "input[placeholder*='密码']",
    "input[name='password']",
    "input[id*='password']",
    "input[class*='password']",
)
LOGIN_SUBMIT_SELECTORS = (
    "button:has-text('登录')",
    "button:has-text('立即登录')",
)
# 滑块/行为验证码出现的证据
CAPTCHA_SELECTORS = (
    "iframe[src*='captcha']",
    "iframe[src*='verify']",
    "[class*='captcha']",
    "[class*='verify-code']",
    "[class*='slider']",
    "img[src*='captcha']",
)

# 自动重登失败后的最小重试间隔(秒), 避免频繁重试触发风控
AUTO_LOGIN_MIN_INTERVAL = 3600


def _click_text(page: Page, text: str) -> bool:
    """按精确文本点击页面上第一个可点击元素。"""
    try:
        page.locator(f"text={text}").first.click(timeout=3000)
        return True
    except Exception:
        return False


def _captcha_visible(page: Page) -> bool:
    return _any(page, CAPTCHA_SELECTORS)


def _fill_input(page: Page, selectors: tuple[str, ...], value: str) -> bool:
    """依次尝试候选选择器填充输入框, 成功返回 True。"""
    for sel in selectors:
        try:
            el = page.query_selector(sel)
            if el and el.is_visible():
                el.fill(value)
                _log(f"[pwd] 已填充输入框({sel})")
                return True
        except Exception:
            continue
    return False


def password_login(page: Page, account: str, password: str) -> bool:
    """执行网页版密码登录流程.

    流程: 打开登录面板 -> 切换到『密码登录』tab -> 填账号密码 -> 点登录。
    成功(is_logged_in)返回 True; 出现滑块验证或超时返回 False。
    """
    _show_login_panel(page)

    tab_ok = False
    for text in PASSWORD_TAB_TEXTS:
        if _click_text(page, text):
            _log(f"[pwd] 已切换到『{text}』")
            tab_ok = True
            break
    if not tab_ok:
        _log("[pwd] 未找到『密码登录』入口, 尝试直接填写(部分版本默认即为账号密码)")

    page.wait_for_timeout(800)

    if not _fill_input(page, ACCOUNT_INPUT_SELECTORS, account):
        _log("[pwd] 未找到账号输入框, 登录失败")
        return False
    if not _fill_input(page, PASSWORD_INPUT_SELECTORS, password):
        _log("[pwd] 未找到密码输入框, 登录失败")
        return False

    submitted = False
    for sel in LOGIN_SUBMIT_SELECTORS:
        try:
            btn = page.locator(sel).first
            if btn.is_visible():
                btn.click(timeout=3000)
                _log(f"[pwd] 已点击登录按钮({sel})")
                submitted = True
                break
        except Exception:
            continue
    if not submitted:
        # 抖音登录按钮是 DIV 而非 button: 精确文本『登录』的可点击元素
        submitted = bool(
            page.evaluate(
                """() => {
                    const els = [...document.querySelectorAll('div,button,span,a')].filter(
                        e => e.children.length === 0
                          && e.innerText && e.innerText.trim() === '登录'
                          && e.offsetParent !== null
                    );
                    if (!els.length) return false;
                    els[els.length - 1].click();
                    return true;
                }"""
            )
        )
        if submitted:
            _log("[pwd] 已通过精确文本『登录』点击登录按钮")
        else:
            _log("[pwd] 未找到登录按钮, 尝试回车提交")
            page.keyboard.press("Enter")
            submitted = True

    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if _captcha_visible(page):
            _log("[pwd] 检测到滑块/行为验证, 自动登录失败, 请换扫码通道")
            return False
        if is_logged_in(page):
            _dismiss_save_login_prompt(page)
            _log("[pwd] 密码登录成功")
            return True
        page.wait_for_timeout(1500)

    _log("[pwd] 登录超时, 自动登录失败")
    return False


def _dismiss_save_login_prompt(page: Page) -> None:
    """登录成功后抖音会弹『是否保存登录信息』确认框, 自动点『保存』。"""
    try:
        text = page.evaluate("() => document.body.innerText") or ""
        if "是否保存登录信息" not in text:
            return
        ok = page.evaluate(
            """() => {
                const els = [...document.querySelectorAll('div,button,span,a')].filter(
                    e => e.children.length === 0
                      && e.innerText && e.innerText.trim() === '保存'
                      && e.offsetParent !== null
                );
                if (!els.length) return false;
                els[els.length - 1].click();
                return true;
            }"""
        )
        _log(
            "[pwd] 已处理『是否保存登录信息』弹窗(点保存)"
            if ok
            else "[pwd] 未找到『保存』按钮, 忽略保存弹窗"
        )
    except Exception as exc:
        _log(f"[pwd] 处理保存登录弹窗异常: {exc}")


def _read_login_state() -> dict:
    try:
        if LOGIN_STATE_FILE.is_file():
            data = json.loads(LOGIN_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _write_login_state(state: dict) -> None:
    try:
        LOGIN_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = LOGIN_STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        tmp.rename(LOGIN_STATE_FILE)
    except Exception as exc:
        _log(f"[state] 写 login_state.json 失败: {exc}")


def auto_login(
    browser: Browser, page: Page, account: str | None, password: str | None,
    storage_path: str | Path | None = None,
) -> bool:
    """无人值守自动重登: 用账号密码重新登录并保存登录态.

    含风控退避: 距上次失败不足 AUTO_LOGIN_MIN_INTERVAL 秒时直接拒绝,
    避免频繁重试触发滑块/账号锁定。
    storage_path 为 None 时保存到默认 STORAGE_PATH。
    """
    if not account or not password:
        account, password = load_env()
    if not account or not password:
        _log(
            "[auto] 未提供账号密码(.env 中 DOUYIN_ACCOUNT/DOUYIN_PASSWORD), 无法自动重登"
        )
        return False

    st = _read_login_state()
    last_fail = st.get("last_fail")
    if last_fail:
        try:
            waited = time.time() - float(last_fail)
            if waited < AUTO_LOGIN_MIN_INTERVAL:
                _log(
                    f"[auto] 距上次登录失败不足 {AUTO_LOGIN_MIN_INTERVAL / 60:.0f} 分钟, "
                    f"跳过自动重登(避免风控)"
                )
                return False
        except Exception:
            pass

    _log("[auto] 开始自动重登: 账号=***")
    ok = password_login(page, account, password)
    if ok:
        try:
            save_state(page.context, storage_path)
        except Exception as exc:
            _log(f"[auto] 保存登录态异常: {exc}")
        _write_login_state({})
        return True

    st["last_fail"] = str(time.time())
    st["fail_count"] = st.get("fail_count", 0) + 1
    _write_login_state(st)
    _log(f"[auto] 自动重登失败(累计 {st['fail_count']} 次), 明日将再次尝试")
    return False


def dump_qr(page: Page, path: str = "") -> str:
    """把当前登录面板中的二维码截图保存为 PNG, 返回文件绝对路径。

    无头环境下也适用: 图片可用 scp/邮件等方式取走后用手机抖音『扫一扫-相册』扫码。
    """
    _show_login_panel(page)
    out = Path(path) if path else Path(__file__).resolve().parent / "runtime" / "login_qr.png"
    if not out.is_absolute():
        out = Path(__file__).resolve().parent / out

    qr_el = None
    for sel in QR_CODE_SELECTORS:
        try:
            el = page.query_selector(sel)
            if el and el.is_visible():
                qr_el = el
                break
        except Exception:
            continue
    try:
        if qr_el:
            qr_el.screenshot(path=str(out))
        else:
            page.screenshot(path=str(out))
        _log(f"[qr] 二维码已保存到 {out} (有效期约2-5分钟, 过期请重跑)")
        return str(out)
    except Exception as exc:
        _log(f"[qr] 二维码截图失败: {exc}")
        return ""


def main() -> None:
    """CLI 入口.

    python login.py [-s storage.json]            扫码登录(默认, 有头)
    python login.py --headless -s storage.json   扫码登录(无头)
    python login.py --qr [路径] [--storage file] 截图二维码保存为 PNG(供无头板子取图扫码)
    python login.py --password [--storage file]  用 .env 中的账号密码登录(自动重登入口)
    """
    args = sys.argv[1:]
    storage_path = None
    if "--storage" in args:
        idx = args.index("--storage")
        if idx + 1 < len(args):
            storage_path = args[idx + 1]
            args = [a for i, a in enumerate(args) if i not in (idx, idx + 1)]

    if "--qr" in args:
        idx = args.index("--qr")
        qr_path = args[idx + 1] if idx + 1 < len(args) else ""
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--lang=zh-CN"])
            context = browser.new_context(locale="zh-CN")
            page = context.new_page()
            try:
                _open_chat(page)
                page.wait_for_timeout(2000)
                path = dump_qr(page, qr_path)
                if not path:
                    sys.exit(1)
            finally:
                context.close()
                browser.close()
        return

    headless = "--headless" in args

    if "--password" in args:
        account, password = load_env()
        account = account or ""
        if not account or not password:
            _log(
                "[pwd] 缺少账号密码: 请在 .env 中配置 DOUYIN_ACCOUNT / DOUYIN_PASSWORD"
            )
            sys.exit(1)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=headless, args=["--lang=zh-CN"])
            context = restore_state(browser, storage_path)
            page = context.new_page()
            try:
                _open_chat(page)
                page.wait_for_timeout(2000)
                if is_logged_in(page):
                    _log("[pwd] 已有有效登录态, 无需登录")
                elif password_login(page, account, password):
                    save_state(context, storage_path)
                else:
                    _log("[pwd] 密码登录失败(可能弹滑块), 请改用扫码: python login.py")
                    sys.exit(1)
            finally:
                context.close()
                browser.close()
        return

    run_qr_login(headless=headless, storage_path=storage_path)


if __name__ == "__main__":
    main()
