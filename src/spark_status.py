"""火花状态检测模块.

纯 DOM/JS 检测，不依赖识图能力。

策略 (按优先级):
  1. CSS 类名选择器 (conversationConversationItem + commonStreak*)
  2. 文本特征兜底 (火焰图标 src 关键词 + 数字徽标 + 名字定位)
  3. 通用火焰图标扫描 (任何 img/svg src 含 flame/fire/streak 等)

对外接口:
    discover_friends_with_spark(page) -> list[dict]
"""

from __future__ import annotations

from .logutil import log

# 常量定义
CSS_SELECTORS = {
    "conversation_item": '[class*="conversationConversationItemwrapper"]',
    "title_wrapper": '[class*="conversationConversationItemtitleWrapper"]',
    "title": '[class*="conversationConversationItemtitle"]',
    "streak_container": '[class*="commonStreakstreakContainer"]',
    "icon": '[class*="commonStreakicon"]',
    "number": '[class*="commonStreaknormalText"]',
}

TIMEOUTS = {
    "streak_wait": 20000,  # 等待火花图标渲染超时(ms)
    "scroll_delay": 600,  # 滚动延迟(ms)
    "scroll_max": 10,  # 最大滚动次数
    "smart_scroll_initial": 300,  # 智能滚动初始延迟
    "smart_scroll_later": 800,  # 智能滚动后续延迟
}

ICON_KEYWORDS = ["flame", "fire", "streak", "spark", "hot", "light", "normal", "blue"]


class SparkDiscoveryError(Exception):
    """火花发现的三条检测策略( CSS class / 文字特征 / 图标扫描 )全部未命中。

    用于向 spark.py 传递「疑似抖音页面改版导致选择器失效」的信号,
    从而触发 AI 自愈( self_heal )去更新选择器。
    """


_JS_DISCOVER_BY_CLASS = """
() => {
    const out = [];
    const seen = new Set();
    const items = document.querySelectorAll('[class*="conversationConversationItemwrapper"]');
    for (const el of items) {
        const cls = (el.className || '').toString();
        if (!cls.includes('conversationConversationItem')) continue;

        const titleWrapper = el.querySelector('[class*="conversationConversationItemtitleWrapper"]');
        let name = '';
        if (titleWrapper) {
            const children = titleWrapper.children;
            for (let i = 0; i < children.length; i++) {
                const childCls = (children[i].className || '').toString();
                if (childCls.includes('conversationConversationItemtitle')
                    && !childCls.includes('Wrapper')) {
                    name = children[i].innerText.trim().split('\\n')[0].trim();
                    break;
                }
            }
        }
        if (!name) {
            const titleEl = el.querySelector('[class*="conversationConversationItemtitle"]');
            if (titleEl) name = titleEl.innerText.trim().split('\\n')[0].trim();
        }

        const streakEl = el.querySelector('[class*="commonStreakstreakContainer"]');
        const iconEl = el.querySelector('[class*="commonStreakicon"]');
        const numEl = el.querySelector('[class*="commonStreaknormalText"]');
        const isPinned = cls.includes('isStickOnTop');

        if (!name || seen.has(name)) continue;
        seen.add(name);

        const hasStreak = !!streakEl;
        const iconSrc = iconEl ? (iconEl.src || '').split('/').pop() : '';
        const streakNum = numEl ? parseInt(numEl.innerText.trim(), 10) || 0 : 0;

        out.push({name, hasStreak, iconSrc, streakNum, method: 'class', isPinned});
    }
    return out;
}
"""

_JS_DISCOVER_BY_TEXT = """
() => {
    const out = [];
    const seen = new Set();
    const convItems = document.querySelectorAll(
        '[class*="conversationConversationItemwrapper"]'
    );
    for (const el of convItems) {
        const titleWrapper = el.querySelector('[class*="conversationConversationItemtitleWrapper"]');
        let name = '';
        if (titleWrapper) {
            const children = titleWrapper.children;
            for (let i = 0; i < children.length; i++) {
                const childCls = (children[i].className || '').toString();
                if (childCls.includes('conversationConversationItemtitle')
                    && !childCls.includes('Wrapper')) {
                    name = children[i].innerText.trim().split('\\n')[0].trim();
                    break;
                }
            }
        }
        if (!name) {
            const titleEl = el.querySelector('[class*="conversationConversationItemtitle"]');
            if (titleEl) name = titleEl.innerText.trim().split('\\n')[0].trim();
        }
        if (!name || seen.has(name)) continue;
        seen.add(name);

        const iconEl = el.querySelector('[class*="commonStreakicon"]');
        let iconSrc = '';
        let hasStreak = false;
        if (iconEl) {
            const src = (iconEl.src || '').toLowerCase();
            if (src.includes('flame') || src.includes('fire') || src.includes('streak') || src.includes('spark') || src.includes('hot') || src.includes('light') || src.includes('normal') || src.includes('blue')) {
                iconSrc = src.split('/').pop();
                hasStreak = true;
            }
        }

        let streakNum = 0;
        if (hasStreak) {
            const numEl = el.querySelector('[class*="commonStreaknormalText"]');
            if (numEl) streakNum = parseInt(numEl.innerText.trim(), 10) || 0;
        }

        if (hasStreak) {
            out.push({name, hasStreak: true, iconSrc, streakNum, method: 'text'});
        }
    }
    return out;
}
"""

_JS_DISCOVER_BY_ICON = """
() => {
    const out = [];
    const seen = new Set();
    const allImgs = document.querySelectorAll('[class*="commonStreakicon"]');
    for (const img of allImgs) {
        const src = (img.src || img.getAttribute('src') || '').toLowerCase();
        if (!(src.includes('flame') || src.includes('fire') || src.includes('streak') || src.includes('spark') || src.includes('hot') || src.includes('light') || src.includes('normal') || src.includes('blue'))) continue;

        let row = img.closest('[class*="conversationConversationItemwrapper"]');
        if (!row) continue;

        const titleWrapper = row.querySelector('[class*="conversationConversationItemtitleWrapper"]');
        let name = '';
        if (titleWrapper) {
            const children = titleWrapper.children;
            for (let i = 0; i < children.length; i++) {
                const childCls = (children[i].className || '').toString();
                if (childCls.includes('conversationConversationItemtitle')
                    && !childCls.includes('Wrapper')) {
                    name = children[i].innerText.trim().split('\\n')[0].trim();
                    break;
                }
            }
        }
        if (!name) continue;
        if (seen.has(name)) continue;
        seen.add(name);

        const numEl = row.querySelector('[class*="commonStreaknormalText"]');
        const streakNum = numEl ? parseInt(numEl.innerText.trim(), 10) || 0 : 0;

        out.push({name, hasStreak: true, iconSrc: src.split('/').pop(), streakNum, method: 'icon'});
    }
    return out;
}
"""

_JS_SCROLL_LIST = """
() => {
    // 优先在已知列表容器中滚动
    const candidates = document.querySelectorAll(
        '[class*="conversationList"], [class*="chatList"], [class*="sessionList"], [data-e2e*="chat"]'
    );
    for (const el of candidates) {
        if (el.scrollHeight > el.clientHeight + 50) {
            el.scrollTop = el.scrollHeight;
            return true;
        }
    }
    // 兜底: 查找所有可滚动容器
    for (const el of document.querySelectorAll('div')) {
        const style = window.getComputedStyle(el);
        if ((style.overflow === 'auto' || style.overflow === 'scroll'
             || style.overflowY === 'auto' || style.overflowY === 'scroll')
            && el.scrollHeight > el.clientHeight + 100) {
            el.scrollTop = el.scrollHeight;
            return true;
        }
    }
    return false;
}
"""

_JS_CHECK_SCROLLABLE = """
() => {
    // 检查是否有可滚动内容
    const candidates = document.querySelectorAll(
        '[class*="conversationList"], [class*="chatList"], [class*="sessionList"], [data-e2e*="chat"]'
    );
    for (const el of candidates) {
        if (el.scrollHeight > el.clientHeight + 50) {
            return {hasMore: true, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight};
        }
    }
    return {hasMore: false, scrollHeight: 0, clientHeight: 0};
}
"""

_JS_STREAK_COUNT = (
    "() => document.querySelectorAll('[class*=\"commonStreakstreakContainer\"]').length"
)


def _wait_for_streaks(page, max_wait_ms: int | None = None) -> bool:
    """等待火花图标渲染完成（名单先渲染, 火花图标懒加载, 需轮询等待）。

    返回是否检测到至少一个火花容器；超时返回 False（不阻塞, 交由后续策略兜底）。
    """
    if max_wait_ms is None:
        max_wait_ms = TIMEOUTS["streak_wait"]
    """等待火花图标渲染完成（名单先渲染, 火花图标懒加载, 需轮询等待）。

    返回是否检测到至少一个火花容器；超时返回 False（不阻塞, 交由后续策略兜底）。
    """
    import time as _time

    deadline = _time.monotonic() + max_wait_ms / 1000
    while _time.monotonic() < deadline:
        try:
            n = int(page.evaluate(_JS_STREAK_COUNT) or 0)
        except Exception:
            n = 0
        if n > 0:
            log(f"[spark] 火花图标已渲染 ({n} 个容器)")
            return True
        page.wait_for_timeout(1000)
    return False


def _classify_icon(icon_src: str) -> str:
    """根据图标名称分类火花状态。"""
    if not icon_src:
        return "unknown"
    s = icon_src.lower()
    if "gray" in s or "grey" in s:
        return "need"
    return "active"


def is_session_healthy(page) -> bool:
    """检查session是否有效。

    通过URL和DOM元素双重验证，避免仅依赖cookie判断导致的误判。
    """
    try:
        # 检查是否在登录页面
        current_url = page.url.lower()
        if "passport" in current_url or "login" in current_url:
            log("[session] 当前在登录页，session已失效")
            return False
        # 检查关键元素是否存在
        page.locator('[class*="userInfo"]').first.wait_for(timeout=3000)
        return True
    except Exception as exc:
        log(f"[session] session健康检查失败: {exc}")
        return False


def _run_discover(page) -> list[dict]:
    seen: dict[str, dict] = {}
    methods_used: list[str] = []

    try:
        items = page.evaluate(_JS_DISCOVER_BY_CLASS)
        if items:
            methods_used.append("class")
            for item in items:
                if item.get("hasStreak") or item.get("isPinned"):
                    seen[item["name"]] = item
    except Exception:
        pass

    try:
        items = page.evaluate(_JS_DISCOVER_BY_TEXT)
        if items:
            methods_used.append("text")
            for item in items:
                if (item.get("hasStreak") or item.get("isPinned")) and item[
                    "name"
                ] not in seen:
                    seen[item["name"]] = item
    except Exception:
        pass

    try:
        items = page.evaluate(_JS_DISCOVER_BY_ICON)
        if items:
            methods_used.append("icon")
            for item in items:
                if (item.get("hasStreak") or item.get("isPinned")) and item[
                    "name"
                ] not in seen:
                    seen[item["name"]] = item
    except Exception:
        pass

    if not seen and not methods_used:
        log("[spark] 所有检测策略均未找到火花 (CSS/文本/图标全部未命中)")
        raise SparkDiscoveryError(
            "火花检测三策略( CSS class / 文字特征 / 图标扫描 )全部未命中, "
            "疑似抖音页面改版导致选择器失效"
        )

    if methods_used:
        log(f"[spark] 检测策略: {', '.join(methods_used)}")

    # 注意: 不要在此处告警「无火花标记」。本函数每个滚动 pass 都会被调用, 中间 pass
    # 火花图标尚未渲染时会误报(会话19 遗留①)。改由调用方在汇总后判定, 见
    # discover_friends_with_spark。
    return list(seen.values())


def discover_friends_with_spark(page) -> list[dict]:
    """发现所有有火花的好友，带智能滚动优化。"""
    all_items: dict[str, dict] = {}
    _wait_for_streaks(page)
    max_scrolls = TIMEOUTS["scroll_max"]

    try:
        items = _run_discover(page)
        for item in items:
            if item.get("hasStreak") or item.get("isPinned"):
                all_items[item["name"]] = item
    except SparkDiscoveryError:
        raise
    except Exception as exc:
        log(f"[spark] 初始扫描火花失败: {exc}")
        return []

    for scroll_idx in range(max_scrolls):
        try:
            # 智能滚动：检查是否还有更多内容
            scroll_check = page.evaluate(_JS_CHECK_SCROLLABLE)
            if not scroll_check.get("hasMore", False):
                log(f"[spark] 已无更多内容可滚动")
                break

            # 动态调整延迟：前3次快速，后续放慢
            delay = (
                TIMEOUTS["smart_scroll_initial"]
                if scroll_idx < 3
                else TIMEOUTS["smart_scroll_later"]
            )
            scrolled = page.evaluate(_JS_SCROLL_LIST)
            if not scrolled:
                break
            page.wait_for_timeout(delay)
            new_items = _run_discover(page)
            new_count = 0
            for item in new_items:
                if (item.get("hasStreak") or item.get("isPinned")) and item[
                    "name"
                ] not in all_items:
                    all_items[item["name"]] = item
                    new_count += 1
            if new_count == 0:
                log(f"[spark] 滚动{scroll_idx + 1}次无新内容，停止")
                break
        except Exception as exc:
            log(f"[spark] 滚动第{scroll_idx + 1}次异常: {exc}")
            break

    result = []
    for item in all_items.values():
        icon = item.get("iconSrc", "")
        is_pinned = item.get("isPinned", False)
        if is_pinned and not item.get("hasStreak"):
            status = "pinned"
        else:
            status = _classify_icon(icon)
        entry = {
            "name": item["name"],
            "streak_days": item.get("streakNum", 0),
            "status": status,
            "isPinned": is_pinned,
        }
        result.append(entry)
        log(
            f"[spark] 发现: {item['name']} {item.get('streakNum', 0)}天 "
            f"status={status} pinned={is_pinned} icon={icon} method={item.get('method', '?')}"
        )

    # 只有「滚完所有 pass 仍未发现任何火花好友」才算异常信号; 单个 pass 无火花是正常的
    # (图标懒加载)。会话列表完全不存在时 _run_discover 已抛 SparkDiscoveryError。
    if not result:
        log(
            "[spark][warn] 检测到会话列表但无任何火花标记(hasStreak/isPinned 全 False), "
            "疑似选择器退化或确无火花, 请人工留意"
        )

    log(f"[spark] 共发现 {len(result)} 个有火花的好友")
    return result
