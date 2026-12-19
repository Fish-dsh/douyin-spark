"""Xvfb 分辨率三处一致性的守护（同 test_budget_consistency.py 的路子）。

分辨率是**跨文件的文本常量**，没有被任何 Python 代码引用，只能断言原文：

1. `deploy/xvfb.service` 的 `ExecStart` —— 生产实际起的那一条（唯一权威）；
2. `install.sh` 第 5 步的提示 —— 装不上时人照着敲的那一条；
3. `src/doctor.py::_check_display` 的 fix 文案 —— 诊断时人照着敲的那一条。

为什么必须一致：`src/login.py` 的 viewport 写死 800x600，`sender.py` 有 6 处
`page.mouse.click(x, y)` 按截图坐标点，`src/vision_cv.py` 的红色按钮面积阈值
（200~5000px，实测直径约 27px）也是按 800x600 截图标定的。三者任意一处对不上，
表现是"点到了但没发出去"——不报错、不抛异常，只是今晚白跑。

2026-11-28 实测发现：service 是 800x600，install.sh 与 doctor.py 都写 1280x800，
且没有任何断言管这件事。本文件补上。
"""

import re
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
XVFB_SERVICE = BASE_DIR / "deploy" / "xvfb.service"
INSTALL_SH = BASE_DIR / "install.sh"
DOCTOR_PY = BASE_DIR / "src" / "doctor.py"
LOGIN_PY = BASE_DIR / "src" / "login.py"

_GEOMETRY = re.compile(r"-screen\s+0\s+(\d+)x(\d+)x(\d+)")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _service_geometry() -> tuple[int, int, int]:
    """deploy/xvfb.service 是唯一权威来源。"""
    text = _read(XVFB_SERVICE)
    matches = _GEOMETRY.findall(text)
    assert len(matches) == 1, f"xvfb.service 里 -screen 0 应恰好一处, 实际 {len(matches)}"
    w, h, d = matches[0]
    return int(w), int(h), int(d)


class TestXvfbGeometryIsOneSource(unittest.TestCase):
    """三处提示必须和 service 的 ExecStart 逐字一致。"""

    def test_service_geometry_is_800x600(self):
        # 板端实测口径(docs/notes/board-perf.md): Xvfb :99 800x600 软渲染。
        # 改这个数等于改所有坐标点击与视觉阈值的基准, 必须同步 login.py viewport。
        self.assertEqual(_service_geometry(), (800, 600, 24))

    def test_install_sh_hint_matches_service(self):
        text = _read(INSTALL_SH)
        w, h, d = _service_geometry()
        want = f"-screen 0 {w}x{h}x{d}"
        # 只认「教人怎么起 Xvfb」的那一行, 注释里提到旧数字不算错。
        hint_lines = [
            ln.strip()
            for ln in text.splitlines()
            if "Xvfb :99" in ln and "warn" in ln
        ]
        self.assertEqual(len(hint_lines), 1, f"install.sh 里应有且仅有一条 Xvfb 启动提示, 实际 {hint_lines}")
        self.assertIn(want, hint_lines[0], f"install.sh 提示与 xvfb.service 不一致, 要 {want}")

    def test_doctor_fix_hint_matches_service(self):
        text = _read(DOCTOR_PY)
        w, h, d = _service_geometry()
        want = f"-screen 0 {w}x{h}x{d}"
        self.assertIn(want, text, f"doctor.py 的 fix 提示与 xvfb.service 不一致, 要 {want}")

    def test_no_stale_geometry_anywhere(self):
        """全仓不许再出现与 service 不同的 -screen 0 WxH 写法。"""
        want = _service_geometry()
        offenders = []
        for path in (INSTALL_SH, DOCTOR_PY):
            for i, ln in enumerate(_read(path).splitlines(), 1):
                # 注释里解释「以前写错过」是允许的, 只禁真在教人执行的命令。
                if ln.strip().startswith("#"):
                    continue
                for w, h, d in _GEOMETRY.findall(ln):
                    if (int(w), int(h), int(d)) != want:
                        offenders.append(f"{path.name}:{i}: {ln.strip()[:80]}")
        self.assertEqual(
            offenders,
            [],
            f"这些行在教人起与 xvfb.service({want[0]}x{want[1]}x{want[2]}) 不同的分辨率:\n"
            + "\n".join(offenders),
        )


class TestViewportMatchesGeometry(unittest.TestCase):
    """登录用的 viewport 必须和 Xvfb 分辨率对得上, 否则截图与点击坐标系不同源。"""

    def test_login_viewport_is_800x600(self):
        text = _read(LOGIN_PY)
        w, h, _d = _service_geometry()
        self.assertIn(f'viewport={{"width": {w}, "height": {h}}}', text)

    def test_login_has_no_other_viewport(self):
        """login.py 里所有 viewport 都必须是同一个尺寸。"""
        text = _read(LOGIN_PY)
        found = re.findall(r'viewport=\{"width":\s*(\d+),\s*"height":\s*(\d+)\}', text)
        self.assertTrue(found, "login.py 里没找到 viewport 定义")
        self.assertEqual(len(set(found)), 1, f"login.py 出现多种 viewport: {set(found)}")


if __name__ == "__main__":
    unittest.main()
