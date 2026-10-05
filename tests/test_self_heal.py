"""self_heal.py 单测: 冷却 / 脱敏 / 报告解析 / 备份回滚 / py_compile。

运行: .venv/bin/python -m unittest test_self_heal -v
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from src import self_heal

# ── 测试隔离: 缓存文件指向临时目录, 避免命中真实项目 runtime/ 下的残留缓存 ──────
# 若命中历史缓存, self_heal() 会在 check_cache 处直接 return True,
# 令门禁/冷却类断言失去意义, 且结果随上次运行残留而漂移(跨运行不稳定)。
_ORIG_CACHE_FILE = self_heal._CACHE_FILE
_TMP_CACHE_DIR: tempfile.TemporaryDirectory | None = None


def setUpModule() -> None:
    global _TMP_CACHE_DIR
    _TMP_CACHE_DIR = tempfile.TemporaryDirectory()
    self_heal._CACHE_FILE = Path(_TMP_CACHE_DIR.name) / ".heal_cache.json"


def tearDownModule() -> None:
    self_heal._CACHE_FILE = _ORIG_CACHE_FILE
    if _TMP_CACHE_DIR is not None:
        _TMP_CACHE_DIR.cleanup()


class TestRedact(unittest.TestCase):
    def test_phone(self):
        self.assertNotIn("13800138000", self_heal._redact("联系 13800138000 号"))
        self.assertIn("REDACTED", self_heal._redact("联系 13800138000 号"))

    def test_token(self):
        line = "cookie: abc.def.ghi"
        self.assertNotIn("abc.def.ghi", self_heal._redact(line))

    def test_plain_line_unchanged(self):
        self.assertEqual(
            self_heal._redact("普通日志行 spark.py:1082"), "普通日志行 spark.py:1082"
        )


class TestSignatureAndCooldown(unittest.TestCase):
    def test_signature_stable(self):
        a = self_heal._error_signature("process_friend", "boom")
        b = self_heal._error_signature("process_friend", "boom")
        self.assertEqual(a, b)
        self.assertNotEqual(a, self_heal._error_signature("process_friend", "boom2"))

    def test_cooldown_same_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            self_heal._COOLDOWN_FILE = Path(tmp) / ".heal_cooldown"
            sig = self_heal._error_signature("t", "m")
            self.assertFalse(self_heal._in_cooldown(sig))
            self_heal._record_cooldown(sig)
            self.assertTrue(self_heal._in_cooldown(sig))


class TestParseReport(unittest.TestCase):
    def test_full_report(self):
        text = """## 根因
选择器失效。

## 改动
- spark_status.py: 新增 class 候选

## 验证
- py_compile: 通过

## 结论
已修复
"""
        r = self_heal._parse_report(text)
        self.assertIn("选择器失效", r["root_cause"])
        self.assertEqual(len(r["changes"]), 1)
        self.assertTrue(r["verified"])
        self.assertIn("已修复", r["conclusion"])

    def test_empty(self):
        r = self_heal._parse_report("")
        self.assertFalse(r["verified"])


class TestBackupRollback(unittest.TestCase):
    def _make_project(self, tmp: Path):
        (tmp / "spark.py").write_text("print('orig-spark')\n", encoding="utf-8")
        (tmp / "spark_status.py").write_text("print('orig-status')\n", encoding="utf-8")

    def test_backup_rollback(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = Path(tmpd) / "proj"
            proj.mkdir()
            self._make_project(proj)
            old_dir = self_heal._PROJECT_DIR
            old_backup = self_heal._BACKUP_DIR
            self_heal._PROJECT_DIR = proj
            self_heal._BACKUP_DIR = proj / "heal_backups"
            try:
                bak = self_heal._backup()
                self.assertTrue((bak / "spark.py").is_file())

                (proj / "spark.py").write_text("print('broken')\n", encoding="utf-8")
                self.assertEqual((proj / "spark.py").read_text(), "print('broken')\n")

                self_heal._rollback(bak)
                self.assertEqual(
                    (proj / "spark.py").read_text(), "print('orig-spark')\n"
                )
                self.assertEqual(
                    (proj / "spark_status.py").read_text(), "print('orig-status')\n"
                )
            finally:
                self_heal._PROJECT_DIR = old_dir
                self_heal._BACKUP_DIR = old_backup


class TestCollectContext(unittest.TestCase):
    def test_sensitive_excluded(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = Path(tmpd) / "proj"
            proj.mkdir()
            (proj / "spark.py").write_text("print(1)\n", encoding="utf-8")
            (proj / ".env").write_text(
                "DOUYIN_ACCOUNT=secret_phone\n", encoding="utf-8"
            )
            old = self_heal._PROJECT_DIR
            self_heal._PROJECT_DIR = proj
            # Mock LOG_FILE to avoid reading real log file which contains ".env" from other tests
            # (self_heal 模块级绑定 LOG_FILE, 须 patch 消费者命名空间而非 logutil)
            old_log_file = self_heal.LOG_FILE
            self_heal.LOG_FILE = proj / "nonexistent.log"
            try:
                bundle = self_heal._collect_context("t", "m")
                self.assertIn("spark.py", bundle)
                self.assertNotIn("secret_phone", bundle)
                self.assertNotIn(".env", bundle)
            finally:
                self_heal._PROJECT_DIR = old
                self_heal.LOG_FILE = old_log_file


class TestPyCompile(unittest.TestCase):
    def test_bad_py_fails(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = Path(tmpd) / "proj"
            proj.mkdir()
            (proj / "bad.py").write_text("def f(:\n", encoding="utf-8")
            old = self_heal._PROJECT_DIR
            self_heal._PROJECT_DIR = proj
            try:
                self.assertFalse(self_heal._py_compile())
            finally:
                self_heal._PROJECT_DIR = old

    def test_good_py_passes(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = Path(tmpd) / "proj"
            proj.mkdir()
            (proj / "good.py").write_text("x = 1\n", encoding="utf-8")
            old = self_heal._PROJECT_DIR
            self_heal._PROJECT_DIR = proj
            try:
                self.assertTrue(self_heal._py_compile())
            finally:
                self_heal._PROJECT_DIR = old


class TestSelfHealCooldownBeforeVerify(unittest.TestCase):
    """C3: 冷却必须在权威验证之前记录, 防验证子进程触发嵌套递归自愈。"""

    def test_cooldown_engaged_during_verify(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = Path(tmpd) / "proj"
            proj.mkdir()
            (proj / "spark.py").write_text("x = 1\n", encoding="utf-8")
            (proj / "spark_status.py").write_text("y = 1\n", encoding="utf-8")
            old = (
                self_heal._PROJECT_DIR,
                self_heal._BACKUP_DIR,
                self_heal._COOLDOWN_FILE,
            )
            self_heal._PROJECT_DIR = proj
            self_heal._BACKUP_DIR = proj / "heal_backups"
            self_heal._COOLDOWN_FILE = proj / ".heal_cooldown"

            captured: dict = {}

            def fake_report(_bundle):
                return "## 根因\nx\n\n## 改动\n- spark.py: x\n\n## 验证\n- 通过\n\n## 结论\n修复\n"

            def fake_compile():
                captured["cooled"] = self_heal._in_cooldown(sig)
                return True

            def fake_dryrun():
                return "ok"

            orig = (
                self_heal._run_agent,
                self_heal._py_compile,
                self_heal._dry_run,
                self_heal._backup,
                self_heal._rollback,
                self_heal._self_heal_enabled,
            )
            self_heal._run_agent = fake_report
            self_heal._py_compile = fake_compile
            self_heal._dry_run = fake_dryrun
            self_heal._backup = lambda: proj / "heal_backups" / "t"
            self_heal._rollback = lambda _bak: None
            self_heal._self_heal_enabled = lambda: True
            try:
                sig = self_heal._error_signature("discover", "三策略全未命中")
                self.assertTrue(self_heal.self_heal("discover", "三策略全未命中"))
                self.assertTrue(
                    captured.get("cooled"),
                    "验证期间冷却应已生效(防止 dry-run 子进程触发嵌套递归自愈)",
                )
            finally:
                (
                    self_heal._run_agent,
                    self_heal._py_compile,
                    self_heal._dry_run,
                    self_heal._backup,
                    self_heal._rollback,
                    self_heal._self_heal_enabled,
                ) = orig
                (
                    self_heal._PROJECT_DIR,
                    self_heal._BACKUP_DIR,
                    self_heal._COOLDOWN_FILE,
                ) = old


class TestVerifySend(unittest.TestCase):
    """_verify_send: 退出码 → 状态语义映射(ok/login/inconclusive/fail/noevidence)。"""

    @staticmethod
    def _fake_run(rc: int, out: str = ""):
        proc = MagicMock()
        proc.returncode = rc
        proc.stdout = out
        proc.stderr = ""
        return proc

    @patch("src.self_heal.subprocess.run")
    def test_rc0_with_send_evidence_ok(self, mock_run):
        mock_run.return_value = self._fake_run(
            0, "[verify-send] 『A』发送成功并确认, 门禁通过"
        )
        self.assertEqual(self_heal._verify_send(), "ok")

    @patch("src.self_heal.subprocess.run")
    def test_rc0_without_evidence_noevidence(self, mock_run):
        """退出码 0 但日志无「发送成功」正向证据 → noevidence(须回滚)。"""
        mock_run.return_value = self._fake_run(
            0, "[verify-send] 无待续好友, 发送链路验证通过"
        )
        self.assertEqual(self_heal._verify_send(), "noevidence")

    @patch("src.self_heal.subprocess.run")
    def test_rc2_login(self, mock_run):
        mock_run.return_value = self._fake_run(2, "【未登录】请运行 login.py")
        self.assertEqual(self_heal._verify_send(), "login")

    @patch("src.self_heal.subprocess.run")
    def test_oom_inconclusive(self, mock_run):
        mock_run.side_effect = [
            self._fake_run(1, "Chromium: out of memory"),
            self._fake_run(1, "Chromium: out of memory"),
        ]
        self.assertEqual(self_heal._verify_send(), "inconclusive")

    @patch("src.self_heal.subprocess.run")
    def test_fail_after_two_attempts(self, mock_run):
        mock_run.side_effect = [self._fake_run(1, "boom"), self._fake_run(1, "boom")]
        self.assertEqual(self_heal._verify_send(), "fail")
        self.assertEqual(mock_run.call_count, 2)


class TestLogEvidence(unittest.TestCase):
    """_log_evidence: 日志正向证据判据(仅退出码 0 不算续到火花)。"""

    def test_discover_positive(self):
        self.assertTrue(self_heal._log_evidence("[auto] 待发送 2 个好友", "discover"))

    def test_discover_zero_negative(self):
        self.assertFalse(self_heal._log_evidence("[auto] 待发送 0 个好友", "discover"))
        self.assertFalse(
            self_heal._log_evidence("今日没有需要续火花的好友", "discover")
        )
        self.assertFalse(self_heal._log_evidence("", "discover"))
        self.assertFalse(self_heal._log_evidence(None, "discover"))

    def test_discover_multi_account_any_positive(self):
        """多账号串行: main=0 + qyf=2 → 任一账号≥1 即证据, 防误回滚有效修复。"""
        self.assertTrue(
            self_heal._log_evidence(
                "[auto] 待发送 0 个好友\n[auto] 待发送 2 个好友", "discover"
            )
        )

    def test_send_positive(self):
        self.assertTrue(
            self_heal._log_evidence("【A】发送成功, state.json 已更新", "send")
        )
        self.assertTrue(
            self_heal._log_evidence(
                "[verify-send] 『A』发送成功并确认, 门禁通过", "send"
            )
        )

    def test_send_negative(self):
        self.assertFalse(self_heal._log_evidence("[失败] 『A』发送未确认成功", "send"))
        self.assertFalse(
            self_heal._log_evidence("[确认] 未能确认发送 (输入框未清空)", "send")
        )
        self.assertFalse(self_heal._log_evidence("", "send"))

    def test_unknown_mode_false(self):
        self.assertFalse(self_heal._log_evidence("任意日志", "other"))


class TestDryRun(unittest.TestCase):
    """_dry_run: 退出码 0 叠加「待发送≥1」正向证据才算 ok, 防选择器退化白过门禁。"""

    @staticmethod
    def _fake_run(rc: int, out: str = ""):
        proc = MagicMock()
        proc.returncode = rc
        proc.stdout = out
        proc.stderr = ""
        return proc

    @patch("src.self_heal.subprocess.run")
    def test_rc0_with_pending_ok(self, mock_run):
        mock_run.return_value = self._fake_run(0, "[auto] 待发送 3 个好友")
        self.assertEqual(self_heal._dry_run(), "ok")

    @patch("src.self_heal.subprocess.run")
    def test_rc0_no_pending_noevidence(self, mock_run):
        """旧门禁的最大盲区: 发现 0 人也会退出码 0, 必须判 noevidence 回滚。"""
        mock_run.return_value = self._fake_run(
            0, "[auto] 待发送 0 个好友\n今日没有需要续火花的好友"
        )
        self.assertEqual(self_heal._dry_run(), "noevidence")

    @patch("src.self_heal.subprocess.run")
    def test_rc2_login(self, mock_run):
        mock_run.return_value = self._fake_run(2, "【未登录】请运行 login.py")
        self.assertEqual(self_heal._dry_run(), "login")


class TestSelfHealVerifySendGate(unittest.TestCase):
    """process_friend 类故障时, 门禁额外跑 verify-send; 失败视为修复未通过并回滚。"""

    def _setup(self, tmpd):
        proj = Path(tmpd) / "proj"
        proj.mkdir()
        (proj / "spark.py").write_text("x = 1\n", encoding="utf-8")
        (proj / "spark_status.py").write_text("y = 1\n", encoding="utf-8")
        old = (self_heal._PROJECT_DIR, self_heal._BACKUP_DIR, self_heal._COOLDOWN_FILE)
        self_heal._PROJECT_DIR = proj
        self_heal._BACKUP_DIR = proj / "heal_backups"
        self_heal._COOLDOWN_FILE = proj / ".heal_cooldown"
        return proj, old

    def _fake_report(self, _bundle):
        return (
            "## 根因\nx\n\n## 改动\n- spark.py: x\n\n## 验证\n- 通过\n\n## 结论\n修复\n"
        )

    def test_verify_send_fail_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj, old = self._setup(tmpd)
            calls = {"rolled_back": False}

            orig = (
                self_heal._run_agent,
                self_heal._py_compile,
                self_heal._dry_run,
                self_heal._verify_send,
                self_heal._backup,
                self_heal._rollback,
                self_heal._git_commit,
                self_heal._self_heal_enabled,
            )
            self_heal._run_agent = self._fake_report
            self_heal._py_compile = lambda: True
            self_heal._dry_run = lambda: "ok"
            self_heal._verify_send = lambda: "fail"
            self_heal._backup = lambda: proj / "heal_backups" / "t"
            self_heal._rollback = lambda _bak: calls.__setitem__("rolled_back", True)
            self_heal._git_commit = lambda _m: None
            self_heal._self_heal_enabled = lambda: True
            try:
                self.assertFalse(self_heal.self_heal("process_friend", "boom"))
                self.assertTrue(calls["rolled_back"], "verify-send 失败应回滚")
            finally:
                (
                    self_heal._run_agent,
                    self_heal._py_compile,
                    self_heal._dry_run,
                    self_heal._verify_send,
                    self_heal._backup,
                    self_heal._rollback,
                    self_heal._git_commit,
                    self_heal._self_heal_enabled,
                ) = orig
                (
                    self_heal._PROJECT_DIR,
                    self_heal._BACKUP_DIR,
                    self_heal._COOLDOWN_FILE,
                ) = old

    def test_discover_heal_skips_verify_send(self):
        """发现类故障(dry-run 已权威)不额外跑 verify-send, 避免无谓的真实发送。"""
        with tempfile.TemporaryDirectory() as tmpd:
            proj, old = self._setup(tmpd)
            verify_called = []

            def boom(*_a, **_k):
                verify_called.append(1)
                raise AssertionError("discover 类故障不应调用 verify-send")

            orig = (
                self_heal._run_agent,
                self_heal._py_compile,
                self_heal._dry_run,
                self_heal._verify_send,
                self_heal._backup,
                self_heal._rollback,
                self_heal._git_commit,
                self_heal._self_heal_enabled,
            )
            self_heal._run_agent = self._fake_report
            self_heal._py_compile = lambda: True
            self_heal._dry_run = lambda: "ok"
            self_heal._verify_send = boom
            self_heal._backup = lambda: proj / "heal_backups" / "t"
            self_heal._rollback = lambda _bak: None
            self_heal._git_commit = lambda _m: None
            self_heal._self_heal_enabled = lambda: True
            try:
                self.assertTrue(self_heal.self_heal("discover", "三策略全未命中"))
                self.assertEqual(verify_called, [])
            finally:
                (
                    self_heal._run_agent,
                    self_heal._py_compile,
                    self_heal._dry_run,
                    self_heal._verify_send,
                    self_heal._backup,
                    self_heal._rollback,
                    self_heal._git_commit,
                    self_heal._self_heal_enabled,
                ) = orig
                (
                    self_heal._PROJECT_DIR,
                    self_heal._BACKUP_DIR,
                    self_heal._COOLDOWN_FILE,
                ) = old


class TestSelfHealGate(unittest.TestCase):
    """AI 自愈开关: 免费引擎(glm)默认开(无人值守), 付费引擎(pi/deepseek)默认关。"""

    def _env(self, **kv):
        return patch.dict(self_heal.os.environ, {"SPARK_SELF_HEAL": "", **kv})

    def test_disabled_unless_enabled(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = Path(tmpd)
            (proj / "config.json").write_text('{"self_heal": false}', encoding="utf-8")
            with (
                patch.object(self_heal, "_PROJECT_DIR", proj),
                self._env(),
            ):
                self.assertFalse(self_heal._self_heal_enabled())

    def test_enabled_by_config(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = Path(tmpd)
            (proj / "config.json").write_text('{"self_heal": true}', encoding="utf-8")
            with (
                patch.object(self_heal, "_PROJECT_DIR", proj),
                self._env(),
            ):
                self.assertTrue(self_heal._self_heal_enabled())

    def test_missing_config_defaults_on_for_free_engine(self):
        """未配置任何开关时, 免费引擎默认启用 —— 无人值守的前提(不花钱)。"""
        with (
            tempfile.TemporaryDirectory() as tmpd,
            patch.object(self_heal, "_PROJECT_DIR", Path(tmpd)),
            self._env(),
        ):
            self.assertTrue(self_heal._self_heal_enabled())

    def test_missing_config_off_for_paid_engine(self):
        """显式选了付费引擎且没写 self_heal → 不自动启用(防意外扣费)。"""
        with tempfile.TemporaryDirectory() as tmpd:
            proj = Path(tmpd)
            (proj / "config.json").write_text(
                '{"self_heal_engine": "pi"}', encoding="utf-8"
            )
            with (
                patch.object(self_heal, "_PROJECT_DIR", proj),
                self._env(),
            ):
                self.assertFalse(self_heal._self_heal_enabled())

    def test_env_forces_off_even_when_config_enables(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = Path(tmpd)
            (proj / "config.json").write_text('{"self_heal": true}', encoding="utf-8")
            with (
                patch.object(self_heal, "_PROJECT_DIR", proj),
                self._env(SPARK_SELF_HEAL="0"),
            ):
                self.assertFalse(self_heal._self_heal_enabled())

    def test_enabled_by_env_for_manual_debug(self):
        with self._env(SPARK_SELF_HEAL="1"):
            self.assertTrue(self_heal._self_heal_enabled())

    def test_disabled_short_circuits_before_any_api_call(self):
        with (
            patch.object(self_heal, "_self_heal_enabled", return_value=False),
            patch.object(self_heal, "_run_agent") as run_agent,
            patch.object(self_heal, "_vision_diagnose") as vision,
        ):
            self.assertFalse(self_heal.self_heal("discover", "boom"))
            run_agent.assert_not_called()
            vision.assert_not_called()


class TestEngineSelection(unittest.TestCase):
    """引擎选择: 默认 glm(智谱免费, 经 pi 驱动); 显式 pi(付费 deepseek)。"""

    def test_engine_defaults_to_glm(self):
        with (
            tempfile.TemporaryDirectory() as tmpd,
            patch.object(self_heal, "_PROJECT_DIR", Path(tmpd)),
        ):
            self.assertEqual(self_heal._engine(), self_heal._ENGINE_GLM)

    def test_engine_glm_by_config(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = Path(tmpd)
            (proj / "config.json").write_text(
                '{"self_heal_engine": "glm"}', encoding="utf-8"
            )
            with patch.object(self_heal, "_PROJECT_DIR", proj):
                self.assertEqual(self_heal._engine(), self_heal._ENGINE_GLM)

    def test_engine_unknown_value_falls_back_to_glm(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = Path(tmpd)
            (proj / "config.json").write_text(
                '{"self_heal_engine": "nonsense"}', encoding="utf-8"
            )
            with patch.object(self_heal, "_PROJECT_DIR", proj):
                self.assertEqual(self_heal._engine(), self_heal._ENGINE_GLM)

    def test_engine_pi_by_config(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = Path(tmpd)
            (proj / "config.json").write_text(
                '{"self_heal_engine": "pi"}', encoding="utf-8"
            )
            with patch.object(self_heal, "_PROJECT_DIR", proj):
                self.assertEqual(self_heal._engine(), self_heal._ENGINE_PI)

    def test_run_agent_uses_glm_by_default(self):
        with (
            patch.object(self_heal, "_config", return_value={}),
            patch.object(self_heal, "_run_glm", return_value="glm") as glm,
            patch.object(self_heal, "_run_pi", return_value="pi") as pi,
        ):
            self.assertEqual(self_heal._run_agent("bundle"), "glm")
            glm.assert_called_once_with("bundle")
            pi.assert_not_called()

    def test_vision_uses_glm_by_default(self):
        with (
            patch.object(self_heal, "_config", return_value={}),
            patch.object(self_heal, "_vision_diagnose_glm", return_value="d") as glm,
        ):
            self.assertEqual(self_heal._vision_diagnose("/tmp/x.png"), "d")
            glm.assert_called_once_with("/tmp/x.png")

    def test_vision_uses_free_glm_even_for_other_engines(self):
        """视觉诊断恒走免费 GLM: 曾因引擎=agnes/pi 落到 deepseek 付费路径(2026-10-01 删除)。

        回归锁: `_VISION_*`(deepseek 付费)常量已不存在, 任何非 glm 引擎都不该产生扣费。
        """
        self.assertFalse(hasattr(self_heal, "_VISION_PROVIDER"))
        self.assertFalse(hasattr(self_heal, "_VISION_API_URL"))
        self.assertFalse(hasattr(self_heal, "_vision_headers"))
        for eng in (self_heal._ENGINE_AGNES, self_heal._ENGINE_PI):
            with (
                self.subTest(engine=eng),
                patch.object(self_heal, "_engine", return_value=eng),
                patch.object(
                    self_heal, "_vision_diagnose_glm", return_value="d"
                ) as glm,
            ):
                self.assertEqual(self_heal._vision_diagnose("/tmp/x.png"), "d")
                glm.assert_called_once_with("/tmp/x.png")

    def test_glm_agent_passes_provider_model_thinking_to_pi(self):
        """_run_glm 必须把 GLM 的 provider/model/thinking 传给 _run_pi_diag。"""
        with (
            patch.object(self_heal, "_api_key", return_value="k"),
            patch.object(self_heal, "_run_pi_diag", return_value=("ok", "")) as pi,
        ):
            self.assertEqual(self_heal._run_glm("bundle"), "ok")
        _args, kwargs = pi.call_args
        self.assertEqual(kwargs["provider"], self_heal._GLM_PROVIDER)
        self.assertEqual(kwargs["model"], self_heal._GLM_MODEL)
        self.assertEqual(kwargs["thinking"], self_heal._GLM_THINKING)

    def test_glm_agent_without_key_skips(self):
        """无 key 时不调用任何引擎。"""
        with (
            patch.object(self_heal, "_api_key", return_value=""),
            patch.object(self_heal, "_run_pi_diag") as pi,
        ):
            self.assertEqual(self_heal._run_glm("bundle"), "")
            pi.assert_not_called()

    def test_glm_agent_falls_back_to_second_model(self):
        """主力模型无产出时, 最后一次尝试必须换成备用模型。"""
        seen = []

        def fake_pi(bundle, provider, model, thinking):
            seen.append(model)
            return "", ""

        with (
            patch.object(self_heal, "_api_key", return_value="k"),
            patch.object(self_heal, "_run_pi_diag", side_effect=fake_pi),
            patch.object(self_heal.time, "sleep"),
        ):
            self.assertEqual(self_heal._run_glm("bundle"), "")
        self.assertEqual(len(seen), self_heal._GLM_MAX_ATTEMPTS)
        self.assertEqual(seen[-1], self_heal._GLM_FALLBACK_MODEL)

    def test_free_engine_used_and_paid_not_called(self):
        """免费引擎能修就不用付费引擎。"""
        with (
            patch.object(self_heal, "_engine", return_value=self_heal._ENGINE_GLM),
            patch.object(self_heal, "_run_glm", return_value="glm") as glm,
            patch.object(self_heal, "_run_pi", return_value="pi") as pi,
        ):
            self.assertEqual(self_heal._run_agent("bundle"), "glm")
            glm.assert_called_once_with("bundle")
            pi.assert_not_called()

    def test_paid_engine_never_enters_chain(self):
        """免费全挂**不**求助付费: 付费档已于 2026-10-01 退出自动链(无人值守零扣费)。"""
        with (
            patch.object(self_heal, "_engine", return_value=self_heal._ENGINE_GLM),
            patch.object(self_heal, "_run_glm", return_value="") as glm,
            patch.object(self_heal, "_run_agnes_parallel", return_value=""),
            patch.object(self_heal, "_run_agnes", return_value=""),
            patch.object(self_heal, "_run_pi", return_value="pi") as pi,
            patch.object(self_heal.time, "sleep"),
        ):
            self.assertEqual(self_heal._run_agent("bundle"), "")
            self.assertTrue(glm.call_count >= self_heal._AGENT_ROUNDS)
            pi.assert_not_called()

    def test_free_chain_contains_only_free_engines(self):
        """`_free_chain` 在任何配置下都不含付费引擎, 且覆盖全部免费引擎。"""
        for eng in (
            self_heal._ENGINE_GLM,
            self_heal._ENGINE_AGNES,
            self_heal._ENGINE_PI,
            "unknown-engine",
        ):
            with (
                self.subTest(engine=eng),
                patch.object(self_heal, "_engine", return_value=eng),
            ):
                chain = self_heal._free_chain()
                self.assertNotIn(self_heal._ENGINE_PI, chain)
                self.assertEqual(
                    set(chain), set(self_heal._FREE_ENGINES), "免费引擎必须全部入链"
                )
                self.assertEqual(chain[0] in self_heal._FREE_ENGINES, True)
        self.assertEqual(self_heal._PAID_ENGINES, ())

    def test_run_agent_reruns_free_chain_after_rest(self):
        """整链复跑: 第一轮全空 → 休息 `_AGENT_ROUND_REST_SEC` 后第二轮再试, 成功即返回。"""
        with (
            patch.object(self_heal, "_engine", return_value=self_heal._ENGINE_GLM),
            patch.object(self_heal, "_run_glm", side_effect=["", "glm-第二轮"]) as glm,
            patch.object(self_heal, "_run_agnes_parallel", return_value=""),
            patch.object(self_heal, "_run_agnes", return_value=""),
            patch.object(self_heal.time, "sleep") as sleep,
        ):
            self.assertEqual(self_heal._run_agent("bundle"), "glm-第二轮")
            self.assertEqual(glm.call_count, 2)
            sleep.assert_called_once_with(self_heal._AGENT_ROUND_REST_SEC)

    def test_run_agent_stops_before_verifying_loses_reserve(self):
        """预算分段: 剩余不足「验证预留」时修复阶段就让位, 不把验证饿死(2026-09-30 事故)。"""
        with (
            patch.object(self_heal, "_engine", return_value=self_heal._ENGINE_GLM),
            patch.object(self_heal, "_run_glm") as glm,
            patch.object(self_heal, "_run_pi") as pi,
            patch.object(
                self_heal,
                "_budget_deadline",
                self_heal.time.monotonic() + self_heal._HEAL_VERIFY_RESERVE_SEC - 60,
            ),
        ):
            self.assertEqual(self_heal._run_agent("bundle"), "")
            glm.assert_not_called()
            pi.assert_not_called()

    def test_glm_bails_after_consecutive_throttle(self):
        """连续限流达到阈值 → 立刻让位下一个免费引擎, 不在过载模型上原地硬等。"""
        with (
            patch.object(self_heal, "_api_key", return_value="k"),
            patch.object(
                self_heal,
                "_run_pi_diag",
                return_value=("", "HTTP 429 Too Many Requests"),
            ) as pi,
            patch.object(self_heal.time, "sleep"),
        ):
            self.assertEqual(self_heal._run_glm("bundle"), "")
        self.assertEqual(pi.call_count, self_heal._GLM_THROTTLE_BAIL_HITS)

    def test_glm_throttle_streak_resets_on_non_throttle(self):
        """限流→非限流→限流 不算「连续」, 不应触发让位(让位只针对整体过载)。"""
        seq = [("", "429"), ("", "boom"), ("", "429"), ("", "boom"), ("ok", "")]
        with (
            patch.object(self_heal, "_api_key", return_value="k"),
            patch.object(self_heal, "_run_pi_diag", side_effect=seq) as pi,
            patch.object(self_heal.time, "sleep"),
        ):
            self.assertEqual(self_heal._run_glm("bundle"), "ok")
        self.assertEqual(pi.call_count, 5)

    def test_pi_config_is_demoted_to_last_resort(self):
        """config 写 pi(付费) 时自动链一律从免费引擎起步(付费档不入链)。"""
        with (
            patch.object(self_heal, "_engine", return_value=self_heal._ENGINE_PI),
            patch.object(self_heal, "_run_glm", return_value="glm") as glm,
            patch.object(self_heal, "_run_pi", return_value="pi") as pi,
        ):
            self.assertEqual(self_heal._run_agent("bundle"), "glm")
            glm.assert_called_once_with("bundle")
            pi.assert_not_called()

    def test_run_agent_falls_back_when_primary_fails(self):
        """主引擎无产出时应依次尝试其余引擎, 直到某个成功(单点模型不可用不影响自愈)。"""
        with (
            patch.object(self_heal, "_engine", return_value=self_heal._ENGINE_PI),
            patch.object(self_heal, "_run_pi", return_value="") as pi,
            patch.object(self_heal, "_run_glm", return_value="glm") as glm,
            patch.object(self_heal, "_run_agnes_parallel", return_value=""),
            patch.object(self_heal, "_run_agnes", return_value=""),
        ):
            self.assertEqual(self_heal._run_agent("bundle"), "glm")
            glm.assert_called_once_with("bundle")
            pi.assert_not_called()  # 免费引擎成功 -> 不求助付费

    def test_run_agent_gives_up_when_all_engines_fail(self):
        """全部免费引擎、全部轮次都无产出时返回空串, 交由外层回滚(不误报成功)。"""
        with (
            patch.object(self_heal, "_engine", return_value=self_heal._ENGINE_PI),
            patch.object(self_heal, "_run_pi", return_value="") as pi,
            patch.object(self_heal, "_run_glm", return_value=""),
            patch.object(self_heal, "_run_agnes_parallel", return_value=""),
            patch.object(self_heal, "_run_agnes", return_value=""),
            patch.object(self_heal.time, "sleep"),
        ):
            self.assertEqual(self_heal._run_agent("bundle"), "")
            pi.assert_not_called()  # 付费引擎不入链: 连"最后求助"都不发生


class TestValidationChildLockExemption(unittest.TestCase):
    """P0-1 回归: 自愈验证子进程必须豁免 PID 互斥, 否则每次 AI 修复都被误判失败。

    原缺陷: 自愈在**已持锁的主进程内部**派生 `spark.py --dry-run/--verify-send`, 子进程照常
    争锁时看到父 PID 存活 → 走"另一实例运行中"分支 → 裸 return → rc=0 且日志无「待发送≥1」
    → `_log_evidence` 判 `noevidence` → 无条件回滚。即"AI 自愈"从未真正生效过。
    """

    @staticmethod
    def _fake_run(rc: int, out: str = ""):
        proc = MagicMock()
        proc.returncode = rc
        proc.stdout = out
        proc.stderr = ""
        return proc

    @patch("src.self_heal.subprocess.run")
    def test_dry_run_child_env_sets_exemption(self, mock_run):
        mock_run.return_value = self._fake_run(0, "[auto] 待发送 3 个好友")
        self.assertEqual(self_heal._run_spark_validation("dry-run"), "ok")
        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env.get("SPARK_SKIP_PID_LOCK"), "1")

    @patch("src.self_heal.subprocess.run")
    def test_verify_send_child_env_sets_exemption(self, mock_run):
        mock_run.return_value = self._fake_run(0, "发送成功")
        self.assertEqual(self_heal._run_spark_validation("verify-send"), "ok")
        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env.get("SPARK_SKIP_PID_LOCK"), "1")

    @patch("src.self_heal.subprocess.run")
    def test_exemption_keeps_parent_environment(self, mock_run):
        """豁免位是**追加**而非替换环境: DISPLAY/PATH 等必须原样传给子进程。"""
        mock_run.return_value = self._fake_run(0, "[auto] 待发送 3 个好友")
        with patch.dict(self_heal.os.environ, {"SPARK_TEST_PROBE": "keep-me"}):
            self_heal._run_spark_validation("dry-run")
        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env.get("SPARK_TEST_PROBE"), "keep-me")
        self.assertEqual(env.get("SPARK_SKIP_PID_LOCK"), "1")


class TestEngineExhaustedAlert(unittest.TestCase):
    """付费兜底退出后补的安全网: 免费引擎全部无产出必须**确定性**通知人工。"""

    def test_notify_uses_health_check_channel(self):
        with patch("src.health_check.notify") as n:
            self_heal._notify_engine_exhausted("TimeoutError", "abc123")
        msg = n.call_args.args[0]
        self.assertIn("免费自愈引擎全部无产出", msg)
        self.assertIn("abc123", msg)
        self.assertIn("TimeoutError", msg)

    def test_notify_failure_never_breaks_rollback(self):
        """告警尽力而为: notify 抛异常(未配 notify_cmd / webhook 挂了)只记日志。"""
        with patch("src.health_check.notify", side_effect=RuntimeError("boom")):
            self_heal._notify_engine_exhausted("TimeoutError", "abc123")


class TestRunBudgetGate(unittest.TestCase):
    """运行级自愈总闸(2026-10-04 事故)。

    事故链: 免费引擎夜间双 429 → 每次 `self_heal()` 各享 1200s 预算 → 一晚触发
    5 次合计烧 16 分钟 → 把外圈 timeout 吃穿(rc=124) → 账号 13800000002 只发出
    3/8、后 5 个好友漏发。修复层永远不能把发送层挤出局。
    """

    def setUp(self):
        self._used = self_heal._heal_run_used_sec
        self._ledger = self_heal._HEAL_LEDGER_FILE
        # 账本按**自然日**累计: 不隔离的话, 本机今天真跑过一轮自愈就会把这里的用例全挡住;
        # 写回临时目录而不是生产 runtime/, 单测永远不该碰生产状态文件。
        self._tmp = tempfile.TemporaryDirectory()
        self_heal._HEAL_LEDGER_FILE = Path(self._tmp.name) / ".heal_budget"
        self_heal._heal_run_used_sec = 0.0

    def tearDown(self):
        self_heal._heal_run_used_sec = self._used
        self_heal._HEAL_LEDGER_FILE = self._ledger
        self_heal._budget_deadline = None
        self._tmp.cleanup()

    @staticmethod
    def _gates():
        return (
            patch.object(self_heal, "_self_heal_enabled", return_value=True),
            patch.object(self_heal, "_cache_hit", return_value=False),
            patch.object(self_heal, "_in_cooldown", return_value=False),
        )

    def test_skips_when_run_budget_exhausted(self):
        self_heal._heal_run_used_sec = float(self_heal._HEAL_RUN_BUDGET_SEC)
        g1, g2, g3 = self._gates()
        with (
            g1,
            g2,
            g3,
            patch.object(self_heal, "_self_heal_impl") as impl,
        ):
            self.assertFalse(self_heal.self_heal("discover", "三策略全未命中"))
        impl.assert_not_called()
        self.assertIsNone(self_heal._budget_deadline, "跳过时不得留下预算")

    def test_skips_when_remaining_below_minimum_start_threshold(self):
        """剩余不足以走完「修复+验证」→ 启动必然白跑(修复即让位→无产出→回滚)。"""
        self_heal._heal_run_used_sec = (
            self_heal._HEAL_RUN_BUDGET_SEC - self_heal._HEAL_MIN_USEFUL_SEC + 1
        )
        g1, g2, g3 = self._gates()
        with (
            g1,
            g2,
            g3,
            patch.object(self_heal, "_self_heal_impl") as impl,
        ):
            self.assertFalse(self_heal.self_heal("discover", "三策略全未命中"))
        impl.assert_not_called()

    def test_budget_is_scoped_to_call_and_accumulates(self):
        captured: dict = {}

        def fake_impl(*_a, **_k):
            captured["deadline"] = self_heal._budget_deadline
            time.sleep(0.02)
            return True

        g1, g2, g3 = self._gates()
        with (
            g1,
            g2,
            g3,
            patch.object(self_heal, "_self_heal_impl", side_effect=fake_impl),
        ):
            self.assertTrue(self_heal.self_heal("discover", "三策略全未命中"))
        self.assertIsNotNone(
            captured.get("deadline"), "修复期间必须启用预算(否则单次调用无界)"
        )
        self.assertIsNone(
            self_heal._budget_deadline, "预算必须在调用结束时收口, 不得泄漏到下次"
        )
        self.assertGreaterEqual(
            self_heal._heal_run_used_sec, 0.02, "消耗必须按墙钟累计到运行级总闸"
        )

    def test_second_call_sees_reduced_budget(self):
        """第二次调用必须看到**第一次真的烧掉的时间**并被启动下限拦住。

        原先这版是把 `_heal_run_used_sec` 直接设成耗尽值再连调两次 —— 两次都在
        同一句"已耗尽"上跳过, 从没证明过"累计"这件事(评审 P4)。
        """
        spent = self_heal._HEAL_RUN_BUDGET_SEC - self_heal._HEAL_MIN_USEFUL_SEC + 1

        def burn(*_a, **_k):
            # 让本次调用真消耗这么多秒(直接记账, 不 sleep 真实时间)
            self_heal._heal_run_used_sec += spent
            return False

        g1, g2, g3 = self._gates()
        with g1, g2, g3, patch.object(self_heal, "_self_heal_impl", side_effect=burn):
            self.assertFalse(self_heal.self_heal("discover", "三策略全未命中"))
        self.assertGreaterEqual(self_heal._heal_run_used_sec, spent)
        with g1, g2, g3, patch.object(self_heal, "_self_heal_impl") as impl:
            self.assertFalse(self_heal.self_heal("process_friend", "好友X 发送失败"))
        impl.assert_not_called()

    def test_spent_time_lands_in_ledger(self):
        """消耗要落到当日账本, 否则冷启动重跑的新进程会重新拿一份额度。"""

        def fake_impl(*_a, **_k):
            time.sleep(0.02)
            return True

        g1, g2, g3 = self._gates()
        with (
            g1,
            g2,
            g3,
            patch.object(self_heal, "_self_heal_impl", side_effect=fake_impl),
        ):
            self.assertTrue(self_heal.self_heal("discover", "三策略全未命中"))
        data = json.loads(self_heal._HEAL_LEDGER_FILE.read_text(encoding="utf-8"))
        self.assertEqual(data["day"], self_heal._today())
        self.assertGreaterEqual(data["used_sec"], 0.02)
        self.assertAlmostEqual(
            self_heal._heal_run_used_sec, data["used_sec"], delta=0.5
        )

    def test_ledger_carries_budget_across_restart(self):
        """2026-10-04 事故的真正收口: 那晚烧穿 timeout 的是**一晚多个进程**, 不是一个进程。"""
        self_heal._HEAL_LEDGER_FILE.write_text(
            json.dumps({"day": self_heal._today(), "used_sec": 1000.0}),
            encoding="utf-8",
        )
        self_heal._heal_run_used_sec = 0.0  # 新进程: 内存计数归零, 账本还在
        g1, g2, g3 = self._gates()
        with g1, g2, g3, patch.object(self_heal, "_self_heal_impl") as impl:
            self.assertFalse(self_heal.self_heal("discover", "三策略全未命中"))
        impl.assert_not_called()
        self.assertEqual(
            self_heal._heal_run_used_sec,
            1000.0,
            "跳过前必须先把账本读进运行级计数(否则日志里的「已用」会说谎)",
        )

    def test_stale_or_broken_ledger_counts_as_zero(self):
        """账本读不出来一律按 0: 一个坏文件不该把整晚的自愈能力静音掉。"""
        for body in (
            json.dumps({"day": "1999-01-01", "used_sec": 5000.0}),
            json.dumps({"day": self_heal._today(), "used_sec": "不是数"}),
            "{ 坏 JSON",
        ):
            self_heal._HEAL_LEDGER_FILE.write_text(body, encoding="utf-8")
            self.assertEqual(self_heal._ledger_used_today(), 0.0)
        self_heal._HEAL_LEDGER_FILE.unlink(missing_ok=True)
        self.assertEqual(self_heal._ledger_used_today(), 0.0)


class TestLedgerProductionIsolation(unittest.TestCase):
    """账本的**模块默认路径**必须随入口分流(2026-10-05 实测泄漏)。

    单测里跑的是真的 `self_heal()` 门面, `_ledger_add()` 会落盘; 只要有一个用例
    忘了 patch `_HEAL_LEDGER_FILE`(本文件内就有一个类 patch 了、其余没 patch),
    每晚单测都往生产 `runtime/.heal_budget` 写一笔真实消耗 —— 等于让测试日历
    给次日的自愈扣预算。与 `logutil` 把测试日志改道 `spark.test.log` 同一理由。
    """

    def test_module_default_ledger_follows_entry_point(self):
        # 本类不 patch, 读到的就是模块默认值(其他类的临时路径在 tearDown 已还原)
        expected = ".heal_budget.test" if self_heal._under_test() else ".heal_budget"
        self.assertEqual(self_heal._HEAL_LEDGER_FILE.name, expected)


class TestValidationLogIsolation(unittest.TestCase):
    """自愈的验证子进程必须把日志改道(2026-10-04 评审)。

    它跑的是**真实调度代码**、入口是 `python spark.py --dry-run`(不是单测入口,
    `_under_test()` 为 False), 于是照常写生产 runtime/spark.log, 并落下
    `==== 账号 X 完成: 发送 N / 失败 M ====`。health_check 现在逐账号判收尾,
    这一行足以把"今晚真漏发"判成健康 —— 写入者是自愈自己, 且每晚都可能发生。
    """

    def test_validation_subprocess_gets_its_own_log(self):
        cap: dict = {}

        def fake_run(cmd, **kw):
            cap["env"] = dict(kw.get("env") or {})
            return subprocess.CompletedProcess(cmd, 0, "[auto] 待发送 2 个好友\n", "")

        with patch.object(self_heal.subprocess, "run", side_effect=fake_run):
            self.assertEqual(self_heal._run_spark_validation("dry-run"), "ok")
        log_file = cap["env"].get("SPARK_LOG_FILE", "")
        self.assertIn("heal_verify.log", log_file)
        self.assertNotIn("spark.log", log_file)
        self.assertEqual(cap["env"].get("SPARK_SKIP_PID_LOCK"), "1")


class TestRunCron(unittest.TestCase):
    """run_cron.sh 退出码 3 → 冷却后冷启动重跑(最多 3 次)的语义。"""

    FAKE_SPARK = (
        "#!/bin/bash\n"
        "count=$(cat count 2>/dev/null || echo 0)\n"
        "count=$((count + 1))\n"
        "echo $count > count\n"
        "if [ $count -le 2 ]; then exit 3; fi\n"
        "exit 0\n"
    )
    FAKE_SPARK_ALWAYS3 = "#!/bin/bash\ncount=$(cat count 2>/dev/null || echo 0); echo $((count+1)) > count; exit 3\n"

    def _setup(self, tmpd, spark_src, clock="00:05"):
        proj = Path(tmpd) / "spark-dir"
        proj.mkdir()
        (proj / "spark.py").write_text(spark_src, encoding="utf-8")
        (proj / "count").write_text("0", encoding="utf-8")
        (proj / "spark.log").write_text("", encoding="utf-8")
        bin_dir = proj / ".venv" / "bin"
        bin_dir.mkdir(parents=True)
        fake_py = bin_dir / "python"
        fake_py.write_text('#!/bin/bash\nexec bash "$@"\n', encoding="utf-8")
        fake_py.chmod(0o755)
        src = (
            Path(__file__)
            .resolve()
            .parent.parent.joinpath("run_cron.sh")
            .read_text(encoding="utf-8")
        )
        src = src.replace("/opt/douyin-spark", str(proj)).replace(
            "sleep 180", "sleep 0"
        )
        src = src.replace("/tmp/run_cron.err", str(proj / "run_cron.err"))
        # 把窗口检查与硬截止共用的时钟固定住: 白天跑测试时(如 13:xx 落在 00:20~23:30)
        # 会直接退出不重试, 所以默认钉在 00:05(重试窗口内、距硬截止 90 分钟)。
        src = src.replace("date +%H:%M", f"echo {clock}")
        (proj / "run_cron.sh").write_text(src, encoding="utf-8")
        return proj

    def test_rc3_reruns_then_success(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = self._setup(tmpd, self.FAKE_SPARK)
            r = subprocess.run(
                ["bash", str(proj / "run_cron.sh")],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(r.returncode, 0)
            self.assertEqual((proj / "count").read_text().strip(), "3")

    def test_rc3_always_fails_after_3(self):
        with tempfile.TemporaryDirectory() as tmpd:
            proj = self._setup(tmpd, self.FAKE_SPARK_ALWAYS3)
            r = subprocess.run(
                ["bash", str(proj / "run_cron.sh")],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(r.returncode, 1)
            self.assertEqual((proj / "count").read_text().strip(), "3")

    def test_hard_stop_refuses_a_late_attempt(self):
        """01:30 起的一轮 90m 会跑到 03:00 —— 01:45 的健康检查只能"不判定"地退 0。

        硬截止必须在这种情况下**不起新轮**, 把这一晚交给告警, 而不是让它无人判过。
        """
        with tempfile.TemporaryDirectory() as tmpd:
            proj = self._setup(tmpd, self.FAKE_SPARK, clock="01:30")
            r = subprocess.run(
                ["bash", str(proj / "run_cron.sh")],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual((proj / "count").read_text().strip(), "0")
            self.assertNotEqual(r.returncode, 0)
            log = (proj / "runtime" / "spark.log").read_text(encoding="utf-8")
            self.assertIn("不再起第 1 轮", log)

    def test_timeout_narrows_to_remaining_budget(self):
        """第一轮从 00:30 起只剩 65 分钟到硬截止 → timeout 必须收窄, 不能默认 90m。"""
        with tempfile.TemporaryDirectory() as tmpd:
            proj = self._setup(tmpd, self.FAKE_SPARK_ALWAYS3, clock="00:30")
            subprocess.run(
                ["bash", str(proj / "run_cron.sh")],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            log = (proj / "runtime" / "spark.log").read_text(encoding="utf-8")
            self.assertIn("timeout: 65m", log)

    def test_first_attempt_still_gets_full_90m(self):
        """收窄只管"起得晚"的晚上: 正常 00:00 起的一晚必须是完整 90m(2026-10-04 事故的教训)。"""
        with tempfile.TemporaryDirectory() as tmpd:
            proj = self._setup(tmpd, self.FAKE_SPARK, clock="00:05")
            subprocess.run(
                ["bash", str(proj / "run_cron.sh")],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            log = (proj / "runtime" / "spark.log").read_text(encoding="utf-8")
            self.assertNotIn("收窄 timeout", log)

    def test_late_evening_manual_run_is_not_locked_out(self):
        """发送窗口跨午夜(23:30-00:30): 夜里手动补跑不能被硬截止当成"已过期"直接拒。"""
        with tempfile.TemporaryDirectory() as tmpd:
            proj = self._setup(tmpd, self.FAKE_SPARK, clock="23:35")
            subprocess.run(
                ["bash", str(proj / "run_cron.sh")],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertNotEqual((proj / "count").read_text().strip(), "0")


class TestOomDetection(unittest.TestCase):
    """dry-run 失败时区分「内存压力假失败」与「代码真失败」。"""

    def test_detects_oom_signs(self):
        self.assertTrue(self_heal._looks_like_oom("Chromium: out of memory"))
        self.assertTrue(self_heal._looks_like_oom("Renderer process crashed"))
        self.assertTrue(self_heal._looks_like_oom("javascript heap out of memory"))
        self.assertTrue(self_heal._looks_like_oom("Killed"))

    def test_not_oom_signs(self):
        self.assertFalse(self_heal._looks_like_oom("Timeout waiting for element"))
        self.assertFalse(self_heal._looks_like_oom("登录态失效"))
        self.assertFalse(self_heal._looks_like_oom(""))


class TestVisionDiagnose(unittest.TestCase):
    """视觉诊断: 降级/不阻塞/上下文并入。"""

    def test_missing_path_returns_empty(self):
        self.assertEqual(self_heal._vision_diagnose(""), "")
        self.assertEqual(self_heal._vision_diagnose("/nonexistent/x.png"), "")

    def test_bundle_includes_vision_section(self):
        bundle = self_heal._collect_context("t", "m", vision="看到会话列表, 昵称正常")
        self.assertIn("## 页面视觉诊断", bundle)
        self.assertIn("看到会话列表", bundle)

    def test_bundle_without_vision(self):
        bundle = self_heal._collect_context("t", "m")
        self.assertNotIn("看到会话列表", bundle)


if __name__ == "__main__":
    unittest.main()
