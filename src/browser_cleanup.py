"""浏览器进程清理模块.

用于清理僵尸chromium进程, 防止内存泄漏。
"""

from __future__ import annotations

import subprocess
import time

from logutil import log


def cleanup_browser_processes(timeout: int = 5) -> int:
    """清理僵尸chromium进程, 返回清理数量。"""
    try:
        result = subprocess.run(
            ["pgrep", "-f", "chromium"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        pids = result.stdout.strip().split("\n")
        pids = [p for p in pids if p and p.isdigit()]

        if not pids:
            log("[cleanup] 无僵尸浏览器进程")
            return 0

        log(f"[cleanup] 发现{len(pids)}个chromium进程: {pids}")

        for pid in pids:
            try:
                subprocess.run(
                    ["kill", "-15", pid],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                log(f"[cleanup] 已终止进程 {pid}")
            except Exception as exc:
                log(f"[cleanup] 终止进程{pid}失败: {exc}")

        return len(pids)
    except Exception as exc:
        log(f"[cleanup] 清理浏览器进程异常: {exc}")
        return 0


def wait_for_browser_cleanup(max_wait: int = 10) -> bool:
    """等待所有chromium进程退出。"""
    deadline = time.monotonic() + max_wait
    while time.monotonic() < deadline:
        try:
            result = subprocess.run(
                ["pgrep", "-f", "chromium"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if not result.stdout.strip():
                log("[cleanup] 所有chromium进程已退出")
                return True
        except Exception:
            pass
        time.sleep(1)

    log("[cleanup] 等待超时, 部分进程可能仍在运行")
    return False
