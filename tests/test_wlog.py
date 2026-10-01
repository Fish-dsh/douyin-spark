"""tools/wlog.py 单测: 在临时 git 仓里验证记档守卫的三类行为(不触碰真实 WORKLOG)。"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "wlog", Path(__file__).resolve().parent.parent / "tools" / "wlog.py"
)
wlog = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(wlog)

_SKELETON = """# WORKLOG.md · 项目工作日志

## 会话时间线

- **2026-10-01 · 会话 32（示例）**：① 已记档的内容。
"""


class TestIsStatePath(unittest.TestCase):
    def test_state_files(self):
        for p in ("src/scheduler.py", "spark.py", "requirements.txt", "run_cron.sh"):
            self.assertTrue(wlog.is_state_path(p), p)

    def test_non_state_files(self):
        for p in ("WORKLOG.md", "README.md", "docs/deployment.md", "AGENTS.md"):
            self.assertFalse(wlog.is_state_path(p), p)


class TempRepoCase(unittest.TestCase):
    """建一个一次性 git 仓, 并把 wlog 的 REPO_DIR/WORKLOG 指过去。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.worklog = self.root / "WORKLOG.md"
        self.worklog.write_text(_SKELETON, encoding="utf-8")
        self._old = (wlog.REPO_DIR, wlog.WORKLOG)
        wlog.REPO_DIR = self.root
        wlog.WORKLOG = self.worklog
        self._git("init", "-q")
        self._git("config", "user.email", "t@example.com")
        self._git("config", "user.name", "t")

    def tearDown(self):
        wlog.REPO_DIR, wlog.WORKLOG = self._old
        self.tmp.cleanup()

    def _git(self, *args, date="2026-10-01T12:00:00"):
        env = {
            **os.environ,
            "GIT_AUTHOR_DATE": date,
            "GIT_COMMITTER_DATE": date,
        }
        proc = subprocess.run(
            ["git", *args],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def _commit(self, name: str, subject: str, date="2026-10-01T12:00:00") -> str:
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(f"# {name}\n", encoding="utf-8")
        self._git("add", name)
        self._git(
            "-c", "commit.gpgsign=false", "commit", "-q", "-m", subject, date=date
        )
        return self._git("rev-parse", "--short", "HEAD")

    def _commit_all(self, subject: str, date="2026-10-01T12:00:00") -> str:
        self._git("add", "-A")
        self._git(
            "-c", "commit.gpgsign=false", "commit", "-q", "-m", subject, date=date
        )
        return self._git("rev-parse", "--short", "HEAD")


class TestAppendToSession(TempRepoCase):
    def test_appends_to_matching_session(self):
        msg = wlog.append_to_session("② 新追加。", "32")
        self.assertIn("会话 32", msg)
        self.assertIn("② 新追加。", self.worklog.read_text(encoding="utf-8"))

    def test_missing_anchor_is_error(self):
        with self.assertRaises(ValueError):
            wlog.append_to_session("x", "99")

    def test_ambiguous_anchor_is_error(self):
        text = self.worklog.read_text(encoding="utf-8")
        # 同一会话号出现两条(重号/误复制)时宁可不动, 也不猜要追加哪条
        self.worklog.write_text(text + text[text.index("- **") :], encoding="utf-8")
        with self.assertRaises(ValueError):
            wlog.append_to_session("x", "32")

    def test_dry_run_does_not_write(self):
        before = self.worklog.read_text(encoding="utf-8")
        wlog.append_to_session("② 不该落盘。", "32", dry_run=True)
        self.assertEqual(before, self.worklog.read_text(encoding="utf-8"))


class TestInsertStub(TempRepoCase):
    def test_stub_lands_above_oldest_and_is_idempotent(self):
        sha = self._commit("src/x.py", "fix: 改了点东西")
        msg = wlog.insert_stub(sha, "fix: 改了点东西", "2026-10-01")
        self.assertIn("已留 stub", msg)
        lines = self.worklog.read_text(encoding="utf-8").split("\n")
        head = lines.index("## 会话时间线")
        self.assertIn(sha, lines[head + 2])  # 空行后第一条即最新欠债
        again = wlog.insert_stub(sha, "fix: 改了点东西", "2026-10-01")
        self.assertIn("无需留痕", again)
        text = self.worklog.read_text(encoding="utf-8")
        self.assertEqual(text.count("(auto-stub)"), 1, "重复留痕会刷脏日志")


class TestUnrecorded(TempRepoCase):
    def test_day_granularity_and_strict(self):
        # 会话 32 已记 2026-10-01 → 当天状态提交按天判不算欠账
        self._commit("src/a.py", "fix: 当天已记档的改动", date="2026-10-01T12:00:00")
        # 另一天(无条目)的状态提交 = 真欠账
        sha_late = self._commit(
            "src/b.py", "refactor: 漏记的引擎迁移", date="2026-10-02T12:00:00"
        )
        todo, _heal = wlog.unrecorded_commits()
        self.assertEqual([e["sha"] for e in todo], [sha_late])
        strict, _ = wlog.unrecorded_commits(strict=True)
        self.assertIn(sha_late, [e["sha"] for e in strict])
        self.assertEqual(len(strict), 2, "--strict 应把两个未引用的状态提交都列出")

    def test_ignores_docs_only_and_heal_commits(self):
        (self.root / "docs").mkdir()
        self._commit("docs/x.md", "docs: 只改文档", date="2026-10-03T12:00:00")
        self._commit("src/y.py", "heal: 修复前基线 abc", date="2026-10-03T12:00:00")
        todo, heal = wlog.unrecorded_commits()
        self.assertEqual(todo, [])
        self.assertEqual(len(heal), 1)

    def test_stub_then_check_clean(self):
        """闭环: stub 留痕后, --strict 不再报该 commit(欠债行即算已记)。"""
        sha = self._commit(
            "requirements.txt", "refactor: 换引擎", date="2026-10-02T12:00:00"
        )
        self.assertIn(sha, [e["sha"] for e in wlog.unrecorded_commits(strict=True)[0]])
        wlog.insert_stub(sha, "refactor: 换引擎", "2026-10-02")
        self.assertEqual(wlog.unrecorded_commits(strict=True)[0], [])


class TestCli(TempRepoCase):
    def _run(self, argv):
        """CLI 测试会 print, 吞掉以免污染单测输出(看起来像动了真仓)。"""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            return wlog.main(argv)

    def test_stub_skips_commit_that_already_touches_worklog(self):
        """代码与记档同提交(理想姿势): 不该再被留 stub。"""
        (self.root / "src").mkdir()
        (self.root / "src" / "a.py").write_text("# a\n", encoding="utf-8")
        self.worklog.write_text(
            _SKELETON.replace("① 已记档的内容。", "① 已记档 src/a.py。"),
            encoding="utf-8",
        )
        sha = self._commit_all("fix: 代码与 WORKLOG 同提交", date="2026-10-02T12:00:00")
        self.assertEqual(self._run(["stub", "--rev", sha]), 0)
        self.assertNotIn("(auto-stub)", self.worklog.read_text(encoding="utf-8"))

    def test_stub_writes_for_state_only_commit(self):
        sha = self._commit("src/b.py", "refactor: 只改代码", date="2026-10-02T12:00:00")
        self.assertEqual(self._run(["stub", "--rev", sha]), 0)
        self.assertIn(sha, self.worklog.read_text(encoding="utf-8"))

    def test_add_from_text_file(self):
        """--text-file 绕开 shell: 含反引号的文本原样入库。"""
        f = self.root / "tail.txt"
        f.write_text("⑬ 用 `wlog.py add` 记档。", encoding="utf-8")
        self.assertEqual(
            self._run(["add", "--session", "32", "--text-file", str(f)]), 0
        )
        self.assertIn(
            "⑬ 用 `wlog.py add` 记档。", self.worklog.read_text(encoding="utf-8")
        )

    def test_add_requires_exactly_one_text_source(self):
        self.assertEqual(self._run(["add", "--session", "32"]), 2)
        self.assertEqual(
            self._run(["add", "--session", "32", "--text", "x", "--text-file", "y"]), 2
        )

    def test_check_exit_code(self):
        self._commit("src/q.py", "fix: 欠账", date="2026-10-05T12:00:00")
        self.assertEqual(self._run(["check"]), 1)
        self.assertEqual(self._run(["add", "--session", "99", "--text", "x"]), 2)


if __name__ == "__main__":
    unittest.main()
