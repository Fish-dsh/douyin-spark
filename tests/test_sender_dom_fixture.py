"""用真实 DOM 验证 sender.py 的消息行/表情识别 JS（2026-12-18 板端结构的本地夹具）。

动机: _JS_MSG_TAIL / _JS_LAST_BUBBLE_SELF 的选择器与排序逻辑只在板端真实抖音页面上验证过，
单测里全是假 page（page.evaluate 直接返回写死的 dict），选择器写错、排序写反都不会红。
这里用 Playwright + chromium 载入一段本地 HTML（板端实测结构: 行是 div[data-message-server-id],
新消息在 DOM 前面 index 0, 气泡按垂直位置排），把 source 里的 JS 原样跑一遍。

跳过规则: 没装 playwright 或没装 chromium 时 skip —— 跳过不是通过，用例名带 skip 字样。
"""

from __future__ import annotations

import unittest

from src import sender


def _browser_available():
    """能不能尝试跑夹具。

    只看 playwright 包在不在 —— 具体用系统 Chrome/Edge 还是 playwright 自带的
    chromium, 由 setUpClass 去挑(板端就是自带的 chromium, 没有 channel 可填)。
    早先这里还要求 _find_browser() 非空, 那三个候选全是 Windows 路径, 于是板端
    整类被静默 skip(2026-12-18 实测 2 skipped "--没装 playwright")。
    """
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except Exception:
        return False
    return True


_BROWSER_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def _find_browser():
    """找一个能用的 Chromium 内核浏览器。

    playwright 自带的 chromium 下载目录在本机不存在(只装了 python 包没下浏览器),
    所以允许用系统已装的 Chrome / Edge, 也可以用 SPARK_DOM_BROWSER 指定路径。
    """
    import os

    env = os.environ.get("SPARK_DOM_BROWSER", "")
    if env and os.path.exists(env):
        return env
    for p in _BROWSER_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


_HTML_COLUMN = """
<html><body>
<!-- 普通 column 布局: DOM 顺序与垂直顺序一致(最新在 DOM 末尾且最靠下) —— review 点 6:
     旧夹具只有 column-reverse, 把 sorted() 删掉测试照样绿, 夹具证不了排序方向。 -->
<div class="messageMessageListlist" style="position:absolute;left:100px;top:0;width:600px;height:800px;overflow:auto;
     display:flex; flex-direction:column">
  <div data-message-server-id="1001" style="height:60px; width:200px">
    <div class="MessageItemTextbubbleTextContent">好的</div>
  </div>
  <div data-message-server-id="1002" style="height:60px; width:200px">
    <div class="MessageItemTextbubbleTextContent">续火花</div>
  </div>
  <div data-message-server-id="1003" style="height:60px; width:200px; margin-left:400px">
    <img class="MessageItemEmojiimage" src="/img/im-resource/1687263281313~tplv-x.image" alt="" title="">
  </div>
</div>
</body></html>
"""


_HTML = """
<html><body>
<!-- column-reverse 复现板端现象: DOM index 0 是最新消息, 同时它的底边在所有行里最靠下 -->
<div class="messageMessageListlist" style="position:absolute;left:100px;top:0;width:600px;height:800px;overflow:auto;
     display:flex; flex-direction:column-reverse">
  <div data-message-server-id="1003" style="height:60px; width:200px; margin-left:400px">
    <!-- 用相对路径, 不触发外网请求; 选择器只认 src 里的 im-resource/<id> -->
    <img class="MessageItemEmojiimage" src="/img/im-resource/1687263281313~tplv-x.image" alt="" title="">
  </div>
  <div data-message-server-id="1002" style="height:60px; width:200px">
    <div class="MessageItemTextbubbleTextContent">续火花</div>
  </div>
  <div data-message-server-id="1001" style="height:60px; width:200px">
    <div class="MessageItemTextbubbleTextContent">好的</div>
  </div>
</div>
</body></html>
"""


@unittest.skipUnless(_browser_available(), "没装 playwright, 真实 DOM 夹具跳过(skip 不是通过)")
class TestSenderDomFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        cls._pw = sync_playwright().start()
        exe = _find_browser()
        # 两条路: 有系统 Chrome/Edge 就用 channel(直接传 executable_path 在默认 headless 下
        # 会立刻退出, 本机实测 "Target page, context or browser has been closed");
        # 没有就走 playwright 自带的 chromium(板端就是这么装的, 无 channel 可填)。
        attempts = [{"channel": "msedge" if "msedge" in exe.lower() else "chrome"}, {}] if exe else [{}]
        # 板端(2026-12-18 实测): playwright 包升级后去找 chromium_headless_shell-1169,
        # 但 /home/orangepi/.cache/ms-playwright 里装的是 chromium-1234 —— 直接 launch({})
        # 报 Executable doesn't exist。生产走的 src.session 用 _resolve_chromium() 自己
        # glob 出 chrome 可执行文件再传 executable_path, 夹具也照这条走。
        from src.login import _resolve_chromium

        repo_exe = _resolve_chromium()
        if repo_exe:
            attempts.append({"executable_path": repo_exe})
        cls._browser = None
        last_err = None
        for kw in attempts:
            try:
                cls._browser = cls._pw.chromium.launch(**kw)
                break
            except Exception as exc2:  # pragma: no cover - 环境缺浏览器
                last_err = exc2
        if cls._browser is None:  # pragma: no cover - 环境缺浏览器
            cls._pw.stop()
            raise unittest.SkipTest(f"chromium 不可用: {last_err}")
        cls._page = cls._browser.new_page(viewport={"width": 1280, "height": 900})
        cls._page.set_content(_HTML)

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._pw.stop()

    def test_tail_rows_counted_once_and_latest_by_vertical_position(self):
        n, last, prev = sender._norm_tail(self._page.evaluate(sender._JS_MSG_TAIL))
        self.assertEqual(n, 3, "真实行 div[data-message-server-id] 3 行, 不该把嵌套元素数进去")
        self.assertEqual(last, "表情:1687263281313", "最新一条必须是垂直最靠下的那一行")
        self.assertEqual(prev, "续火花")

    def test_last_bubble_is_self_uses_same_latest_row(self):
        # 最新那行(表情, 贴右)是我方; 如果它错取到最老那行(贴左)就会是 False
        self.assertIs(self._page.evaluate(sender._JS_LAST_BUBBLE_SELF), True)

    def test_column_layout_latest_is_dom_last_and_bottommost(self):
        """普通 column 布局(DOM 末尾=最下=最新)下 _JS_MSG_TAIL 也必须取到同一条。

        review 点 6: 只靠 column-reverse 夹具, 删掉按 bottomOf 排序也可能绿。
        """
        try:
            self._page.set_content(_HTML_COLUMN)
            n, last, prev = sender._norm_tail(self._page.evaluate(sender._JS_MSG_TAIL))
            self.assertEqual(n, 3)
            self.assertEqual(last, "表情:1687263281313")
            self.assertEqual(prev, "续火花")
            self.assertIs(self._page.evaluate(sender._JS_LAST_BUBBLE_SELF), True)
        finally:
            self._page.set_content(_HTML)


if __name__ == "__main__":
    unittest.main()
