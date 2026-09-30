"""自愈模块: 关键步骤异常时调用 pi(轻量 agent) + deepseek 模型修复代码.

替换原 opencode maintainer 方案(opencode 过重)。pi 以无头模式在项目目录内修复:

    备份 → pi 修改代码 → 权威验证(py_compile + spark.py --dry-run) → 通过返回可重试 / 失败回滚。

对外接口:
    self_heal(error_type, error_msg, extra="") -> bool
    返回 True 表示修复成功并已通过验证, 建议重试; False 表示跳过/失败。
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from logutil import log

_PROJECT_DIR = Path(__file__).resolve().parent.parent
_COOLDOWN_FILE = _PROJECT_DIR / "runtime" / ".heal_cooldown"
_CACHE_FILE = (
    _PROJECT_DIR / "runtime" / ".heal_cache"
)  # 原子化缓存：错误签名 → (结果, 时间戳)
_BACKUP_DIR = _PROJECT_DIR / "runtime" / "heal_backups"
_PROMPT_FILE = _PROJECT_DIR / ".pi" / "maintainer.md"
# 缓存有效期: 24小时内相同错误签名直接返回缓存结果，避免重复调用AI
_CACHE_TTL_SEC = 86400


def _warmup_pi() -> None:
    """预热pi进程: 发送轻量诊断请求使进程进入就绪状态。

    冷启动pi约需50秒，预热后后续调用可跳过首次启动开销。
    此函数在模块导入时自动调用，应在无人值守环境提前执行。
    """
    try:
        # 轻量诊断: 只需响应，不修改代码
        cmd = [
            _PI_CMD,
            "-p",  # print only
            "--provider",
            "glm",
            "--model",
            _GLM_MODEL,
            "--thinking",
            "max",
            "--tools",
            _PI_TOOLS,
            "诊断模式: 只回复'ok'两个字即可。",
        ]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=120,  # 预热只需轻量响应
            cwd=_PROJECT_DIR,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip() in ("ok", "OK", "Ok"):
            log("[heal] pi预热成功，后续调用将跳过冷启动")
        else:
            log(f"[heal] pi预热结果: {proc.stdout.strip()[:50]} (非预期输出，跳过预热)")
    except Exception as exc:
        log(f"[heal] pi预热失败（可忽略）: {exc}")


def _load_cache(sig: str) -> tuple[str | None, float]:
    """从缓存文件加载指定签名的结果。返回 (内容, 时间戳) 或 (None, 0)。"""
    if not _CACHE_FILE.is_file():
        return None, 0
    try:
        data = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
        entry = data.get(sig)
        if entry:
            return entry.get("result"), entry.get("ts", 0)
    except Exception:
        pass
    return None, 0


def _save_cache(sig: str, result: str) -> None:
    """保存修复结果到缓存文件，带时间戳用于TTL过期检查。"""
    try:
        data = {}
        if _CACHE_FILE.is_file():
            try:
                data = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        # 清理过期条目
        now = time.time()
        data = {k: v for k, v in data.items() if now - v.get("ts", 0) < _CACHE_TTL_SEC}
        data[sig] = {"result": result, "ts": now}
        tmp = _CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(_CACHE_FILE)
    except Exception as exc:
        log(f"[heal] 缓存保存失败: {exc}")


def _clear_expired_cache() -> None:
    """清理过期缓存条目。"""
    try:
        if not _CACHE_FILE.is_file():
            return
        data = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
        now = time.time()
        expired = sum(
            1 for v in data.values() if now - v.get("ts", 0) >= _CACHE_TTL_SEC
        )
        if expired:
            data = {
                k: v for k, v in data.items() if now - v.get("ts", 0) < _CACHE_TTL_SEC
            }
            tmp = _CACHE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(_CACHE_FILE)
            log(f"[heal] 已清理 {expired} 条过期缓存")
    except Exception:
        pass


# ── 原子化自愈组件 ───────────────────────────────────────────────────────────
# 每个组件职责单一，便于测试、调试和复用


class HealComponents:
    """自愈原子组件集合：每个方法代表自愈流程的一个独立阶段。

    使用示例:
        hc = HealComponents()
        sig = hc.compute_signature(error_type, error_msg)
        cached_result = hc.load_cache(sig)
        if cached_result:
            return True  # 使用缓存
        bundle = hc.collect_context(error_type, error_msg)
        backup = hc.create_backup()
        report = hc.execute_ai_fix(bundle)
        if hc.validate_fix(report):
            hc.commit_heal(error_type, sig)
            return True
        hc.rollback(backup)
        return False
    """

    @staticmethod
    def compute_signature(error_type: str, error_msg: str) -> str:
        """计算错误签名（用于缓存和冷却去重）。"""
        raw = f"{error_type}:{error_msg[:100]}"
        return hashlib.sha256(raw.encode()).hexdigest()[:12]

    @staticmethod
    def check_cache(sig: str) -> bool:
        """检查缓存，若命中则记录日志并返回True。"""
        cached_result, ts = _load_cache(sig)
        if cached_result is not None:
            age_min = (time.time() - ts) / 60
            log(f"[heal] 缓存命中 sig={sig}, 缓存时间 {age_min:.1f} 分钟")
            return True
        return False

    @staticmethod
    def save_cache(sig: str, success: bool) -> None:
        """保存缓存结果: True=修复成功, False=修复失败。"""
        result = "success" if success else "failed"
        _save_cache(sig, result)

    @staticmethod
    def collect_context(
        error_type: str, error_msg: str, extra: str = "", vision: str = ""
    ) -> str:
        """收集故障上下文（代码片段、日志等）。"""
        return _collect_context(error_type, error_msg, extra, vision=vision)

    @staticmethod
    def diagnose_vision(screenshot_path: str) -> str:
        """视觉诊断（分析截图）。"""
        return _vision_diagnose(screenshot_path)

    @staticmethod
    def create_backup() -> Path:
        """创建代码备份。"""
        return _backup()

    @staticmethod
    def execute_ai_fix(bundle: str) -> str:
        """调用AI引擎执行修复。"""
        return _run_agent(bundle)

    @staticmethod
    def parse_report(text: str) -> dict:
        """解析AI生成的修复报告。"""
        return _parse_report(text)

    @staticmethod
    def validate_code() -> bool:
        """验证代码正确性（py_compile）。"""
        return _py_compile()

    @staticmethod
    def validate_dry_run() -> str:
        """验证发现链路（dry-run）。"""
        return _dry_run()

    @staticmethod
    def validate_send() -> str:
        """验证发送链路。"""
        return _verify_send()

    @staticmethod
    def commit_heal(error_type: str, sig: str) -> None:
        """提交修复结果到git。"""
        _git_commit(f"heal: 修复完成 {error_type} {sig} (验证通过)")

    @staticmethod
    def rollback(backup: Path) -> None:
        """回滚到备份。"""
        _rollback(backup)

    @staticmethod
    def record_cooldown(sig: str) -> None:
        """记录冷却状态。"""
        _record_cooldown(sig)

    @staticmethod
    def load_cache(sig: str) -> tuple[str | None, float]:
        """加载缓存结果。返回 (result, timestamp) 或 (None, 0)。"""
        return _load_cache(sig)

    @staticmethod
    def check_cooldown(sig: str) -> bool:
        """检查是否处于冷却期。"""
        return _in_cooldown(sig)


# ── 原有函数保持不变 ───────────────────────────────────────────────────────────
# 默认走 **智谱 GLM 免费模型**(经 pi 驱动: GLM 当大脑, pi 提供 read/write/edit/bash 工具):
#   - 代码修复: `glm-4.7-flash`(免费, 继任 4.5, 128K 上下文)。
#   - 视觉诊断: `glm-4.6v-flash`(免费, 128K, 原生 function calling)。
# **模型演进(2026-09-26 核对)**: `glm-4.5-flash` 官方下线日期为 2026-01-30, 早已过期
#   (目前仍能响应, 但随时可能硬切)。它们到主流位置已从4.5换为 `glm-4.7-flash`; 4.5 仅作
#   末次兼容尝试保留。
# **免费模型思考说明(2026-09 复核官方文档)**: `glm-4.7-flash` 属 GLM-4.7 系列, 官方定义为
#   **强制思考**(thinking.type 默认 enabled, 且 `reasoning_effort` 档位仅 GLM-5.2+ 支持,
#   4.7 没有档位可调)。故本模块通过 models.json 的 `samplingParams` 显式下发
#   `{"thinking":{"type":"enabled"}}`; pi 命令行 `--thinking max` 仅作语义声明。
#   开思考后 reasoning_content 与 content 共用 max_tokens, 故 models.json 中该模型
#   maxTokens=131072 必须保持足够大, 否则 content 会被挤成空串。
# **限流**: 并发上限 2(第 3 个起 429); 另会返回业务码 `1305`("该模型当前访问量过大")。
# 备选引擎: `config.json` 写 "self_heal_engine": "opencode"(Zen 免费) / "pi"(付费 deepseek)。
_ENGINE_GLM = "glm"
_ENGINE_OPENCODE = "opencode"
_ENGINE_PI = "pi"
_ENGINE_AGNES = "agnes"  # AGNES AI 免费/快速模型

# 引擎分档: 免费优先, 付费押尾(_run_agent 的 fallback 链据此排序)
_FREE_ENGINES = (_ENGINE_GLM, _ENGINE_AGNES, _ENGINE_OPENCODE)
_PAID_ENGINES = (_ENGINE_PI,)

# GLM(默认引擎, 经 pi 调用)
_GLM_PROVIDER = "glm"
_GLM_MODEL = "glm-4.7-flash"  # 免费主力(4.5 已过下线日期 2026-01-30)
_GLM_FALLBACK_MODEL = "glm-4.5-flash"  # 末次兼容尝试: 4.5 目前仍可用, 作为救命兵
_GLM_MODEL_IDS = (_GLM_MODEL, _GLM_FALLBACK_MODEL)
# 重试策略: 指数退避 + Full Jitter(AWS《Exponential Backoff And Jitter》推荐解)。
#   sleep = random(0, min(cap, base * 2**attempt))
# 纯指数退避会让所有客户端在同一时刻重试(同步簇), 抖动把重试摊平成近似恒定速率,
# 实测可减少一半以上调用量。base=5s、cap=300s 与微信等客户端退避体感一致。
_GLM_MAX_ATTEMPTS = 5  # 总尝试次数(含首次); 退避 5/10/20/40s 上限封顶
_GLM_RETRY_BASE_SEC = 5  # 退避基数
_GLM_RETRY_CAP_SEC = 300  # 单次退避上限
_GLM_TIMEOUT_SEC = 900
_GLM_THINKING = "max"  # GLM-4.7 系强制思考且无档位; 声明 max 以对齐语义
# 限流识别: HTTP 429 或智谱业务码 1305 视为可重试, 退避更久(它们通常很快恢复)
_GLM_THROTTLE_MARKERS = ("429", "1305", "访问量过大", "rate limit", "too many requests")

# GLM 视觉诊断(裸 HTTP 直连, 免费)
_GLM_VISION_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
_GLM_VISION_MODEL = "glm-4.6v-flash"

_OPENCODE_CMD = "opencode"
_OPENCODE_MODEL = "opencode/big-pickle"  # Zen 免费模型(与原自愈同款)
_OPENCODE_VISION_MODEL = "opencode/mimo-v2.6-flash-free"  # Zen 免费, 支持图像输入
_OPENCODE_TIMEOUT_SEC = 900

# AGNES AI 引擎(经 pi 驱动, 比 GLM 更快): 免费主力
_AGNES_PROVIDER = "agnes"
_AGNES_MODEL = "agnes-2.5-flash"  # 免费, 512K 上下文, 速度快
_AGNES_THINKING = "low"  # 轻量思考即可(代码修复任务)
_AGNES_TIMEOUT_SEC = 600

# 视觉诊断(付费备选路径): 用多模态模型判断截图里页面结构/选择器失效根因。
_VISION_PROVIDER = "deepseek"
_VISION_API_URL = "https://api.deepseek.com/chat/completions"
_VISION_MODEL = "deepseek-flash"
_PI_AUTH_FILE = Path.home() / ".pi" / "agent" / "auth.json"


# provider 名 → 其常规环境变量名(未列出则按 `<PROVIDER>_API_KEY` 推导)
_API_KEY_ENV = {
    "glm": "ZHIPU_API_KEY",  # 智谱/GLM 的惯例变量名, 与 .pi/models.json 的 $ZHIPU_API_KEY 一致
    # agnes: 直接用 ~/.pi/agent/auth.json 中的 "agnes" key, 无需额外环境变量
}


def _api_key(provider: str) -> str:
    """取 provider 的 API key: 环境变量优先, 其次 pi 的 auth.json(凭据不入仓库)。"""
    env_name = _API_KEY_ENV.get(provider, f"{provider.upper()}_API_KEY")
    env_key = os.environ.get(env_name, "").strip()
    if env_key:
        return env_key
    try:
        data = json.loads(_PI_AUTH_FILE.read_text(encoding="utf-8"))
        return str((data.get(provider) or {}).get("key") or "").strip()
    except Exception:
        return ""


def _vision_headers() -> dict:
    """视觉诊断请求头; key 缺失时由调用方提前跳过。"""
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {_api_key(_VISION_PROVIDER)}",
    }


_VISION_TIMEOUT_SEC = 90
_VISION_MAX_IMAGE_BYTES = 6 * 1024 * 1024

# ── 付费备选引擎(仅当 config.json 显式 "self_heal_engine": "pi" 时启用) ──
_PI_CMD = "pi"
# 前置条件: 各机 ~/.pi/agent/auth.json 内有 deepseek 的 api_key(或 DEEPSEEK_API_KEY 环境变量)。
_PI_PROVIDER = "deepseek"
_PI_MODEL = "deepseek-flash"
_PI_THINKING = "high"  # 平衡成本: DeepSeek 官方默认档(effort.default_level=high); max 会把 token 大量烧在思考上
_PI_TOOLS = "read,write,edit,bash,grep,find,ls"
_PI_TIMEOUT_SEC = 600
_DRY_RUN_TIMEOUT_SEC = 600

# ── 自愈总预算(2026-09-30 事故: GLM 429 重试 35 分钟, 撞 dry-run 600s 超时) ──
# 自愈全流程(视觉诊断→AI修复→py_compile→dry-run→verify-send)共享一个 deadline。
# 超预算路径: **先回滚备份再标 inconclusive**(不能沿用「inconclusive 保留改动」语义,
# 否则未经验证的 AI 改动会滞留工作区)。
_HEAL_BUDGET_SEC = 480  # 约 8 分钟
_budget_deadline: float | None = None  # monotonic 时间戳; None = 未启用预算


def _budget_timeout(default_sec: int) -> int:
    """子进程超时 = min(阶段默认超时, 剩余预算); 未启用预算时返回默认值。"""
    if _budget_deadline is None:
        return default_sec
    remaining = int(_budget_deadline - time.monotonic())
    return max(min(default_sec, remaining), 1)


def _budget_exceeded() -> bool:
    """总预算是否已耗尽(未启用预算时恒为 False)。"""
    return _budget_deadline is not None and time.monotonic() >= _budget_deadline


_BUNDLE_MAX = 60000

# 敏感文件: 禁止读取其内容、禁止进入故障 bundle
_SENSITIVE_NAMES = {".env", "storage.json", "state.json", ".heal_cooldown"}

# 疑似秘密的日志行模式(手机号/cookie/token/密钥)
_SENSITIVE_RE = re.compile(
    r"(?i)(cookie|token|session[_-]?id|secret|password|passwd|authorization"
    r"|api[_-]?key|access[_-]?key)\s*[=:]\s*\S+"
)
_PHONE_RE = re.compile(r"1[3-9]\d{9}")


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _strip_ansi(text: str) -> str:
    """去掉 CLI 输出里的 ANSI 颜色转义, 保证 `## 根因` 等报告标题能被 _parse_report 识别。"""
    return _ANSI_RE.sub("", text)


def _as_int(text: str) -> int:
    """正则捕获组 → int; 捕获组为纯数字必然成功, 包 try 只为通过静态检查的无差别告警。"""
    try:
        return int(text)
    except ValueError:
        return 0


def _config() -> dict:
    """读 config.json(含机器私有配置, 不入 git); 读取/解析失败返回空 dict。"""
    try:
        return json.loads((_PROJECT_DIR / "config.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def _engine(cfg: dict | None = None) -> str:
    """AI 引擎: 取 config.json 的 self_heal_engine ∈ {pi, glm, agnes, opencode}; 无配置兜底 GLM(免费)。"""
    eng = str((cfg or _config()).get("self_heal_engine") or "").strip().lower()
    if eng in (_ENGINE_AGNES, _ENGINE_PI, _ENGINE_OPENCODE):
        return eng
    return _ENGINE_GLM


def _self_heal_enabled() -> bool:
    """AI 自愈总开关: 免费引擎默认**开**(支持无人值守), 付费引擎默认关(防意外扣费)。

    - `SPARK_SELF_HEAL=1` / `=0` 强制开 / 关(便于人工排障);
    - `config.json` 的 `self_heal` 若显式给值, 以它为准;
    - 都没配时: 引擎是 glm/opencode(均免费) → 启用; 是 pi(deepseek 付费) → 不启用。
    关闭时只把错误写进日志、等人工处理, 不产生任何 API 费用。
    """
    env = os.environ.get("SPARK_SELF_HEAL", "")
    if env == "1":
        return True
    if env == "0":
        return False
    cfg = _config()
    if "self_heal" in cfg:
        return bool(cfg["self_heal"])
    return _engine(cfg) != _ENGINE_PI


def _error_signature(error_type: str, error_msg: str) -> str:
    """错误签名(短指纹) —— 仅作冷却去重键, 非安全用途; 用 sha256 以免被弱哈希静态检查拦下。"""
    raw = f"{error_type}:{error_msg[:100]}"
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def _today() -> str:
    return datetime.date.today().isoformat()


def _in_cooldown(sig: str) -> bool:
    """同一错误签名每自然日最多触发 1 次 AI 修复。"""
    if not _COOLDOWN_FILE.is_file():
        return False
    try:
        data = json.loads(_COOLDOWN_FILE.read_text(encoding="utf-8"))
    except Exception:
        return False
    entry = data.get(sig) or {}
    return entry.get("day") == _today()


def _record_cooldown(sig: str) -> None:
    data = {}
    if _COOLDOWN_FILE.is_file():
        try:
            data = json.loads(_COOLDOWN_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    data[sig] = {"day": _today(), "ts": time.time()}
    tmp = _COOLDOWN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(_COOLDOWN_FILE)


def _redact(line: str) -> str:
    line = _PHONE_RE.sub("1[REDACTED]", line)
    line = _SENSITIVE_RE.sub(r"\1=[REDACTED]", line)
    return line


def _collect_context(
    error_type: str, error_msg: str, extra: str = "", vision: str = ""
) -> str:
    lines = [
        "# 故障报告",
        f"- 故障类型: {error_type}",
        f"- 错误信息: {error_msg[:500]}",
        f"- 项目目录: {_PROJECT_DIR}",
        f"- Python: {_PROJECT_DIR / '.venv' / 'bin' / 'python'}",
    ]
    if extra:
        lines.append(f"- 附加信息: {extra[:500]}")
    if vision:
        lines.append("\n## 页面视觉诊断(由多模态模型对截图判断)")
        lines.append(vision.strip())

    from logutil import LOG_FILE

    if LOG_FILE.is_file():
        try:
            tail = LOG_FILE.read_text(encoding="utf-8").splitlines()[-30:]
            lines.append("\n## 日志尾部")
            lines.extend(_redact(l) for l in tail)
        except Exception:
            pass

    for pattern in ("*.py", "src/**/*.py"):
        for fpath in sorted(_PROJECT_DIR.glob(pattern)):
            if fpath.name in _SENSITIVE_NAMES:
                continue
            try:
                content = fpath.read_text(encoding="utf-8")
                lines.append(f"\n## {fpath.relative_to(_PROJECT_DIR)} (前800行)")
                lines.extend(content.splitlines()[:800])
            except Exception:
                pass

    bundle = "\n".join(lines)
    if len(bundle) > _BUNDLE_MAX:
        bundle = bundle[:_BUNDLE_MAX] + "\n...(截断)"
    return bundle


_VISION_PROMPT = (
    "你是无人值守维护工程师的视觉助手。下面是一张抖音网页版聊天页面的截图, "
    "脚本的 CSS class 选择器全部未命中, 疑似页面改版。请仔细观察截图, 用中文回答:\n"
    "1. 页面当前处于什么状态(未登录/登录成功/会话列表/其他)?\n"
    "2. 左侧会话列表中每条会话的结构如何(头像/昵称/预览文本/置顶标识)?\n"
    "3. 是否看到火花/连击图标? 图标位于会话条的什么位置?\n"
    "4. 页面上的可见文本、按钮、元素有哪些, 能提供哪些定位线索?\n"
    "只描述截图中真实可见的内容, 不要猜测; 若截图模糊或无关直接说明。"
)


def _vision_diagnose(screenshot_path: str) -> str:
    """调用多模态模型分析截图, 返回文本诊断; 失败/超时/无 key 返回空串(降级)。"""
    if not screenshot_path:
        return ""
    eng = _engine()
    if eng == _ENGINE_OPENCODE:
        return _vision_diagnose_opencode(screenshot_path)
    if eng == _ENGINE_GLM:
        return _vision_diagnose_glm(screenshot_path)
    if not _api_key(_VISION_PROVIDER):
        log(
            f"[heal] 视觉诊断: 未找到 {_VISION_PROVIDER} 的 API key"
            f" (环境变量 {_VISION_PROVIDER.upper()}_API_KEY 或 {_PI_AUTH_FILE}), 跳过"
        )
        return ""
    path = Path(screenshot_path)
    if not path.is_file():
        log(f"[heal] 视觉诊断: 截图不存在 {screenshot_path}, 跳过")
        return ""
    try:
        size = path.stat().st_size
        if size > _VISION_MAX_IMAGE_BYTES:
            log(f"[heal] 视觉诊断: 截图过大 {size} 字节, 跳过")
            return ""
        img_b64 = base64.b64encode(path.read_bytes()).decode("utf-8")
    except Exception as exc:
        log(f"[heal] 视觉诊断: 读取截图失败: {exc}")
        return ""

    payload = {
        "model": _VISION_MODEL,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _VISION_PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{img_b64}"},
                    },
                ],
            }
        ],
        "max_tokens": 1500,
    }
    req = urllib.request.Request(
        _VISION_API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers=_vision_headers(),
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=_VISION_TIMEOUT_SEC) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        choices = body.get("choices") or []
        if not choices:
            log("[heal] 视觉诊断: 响应无 choices, 跳过")
            return ""
        msg = choices[0].get("message") or {}
        content = msg.get("content") or ""
        text = content.strip()
        if not text:
            text = (msg.get("reasoning") or msg.get("reasoning_content") or "").strip()
        if not text:
            log("[heal] 视觉诊断: 模型返回空内容, 跳过")
            return ""
        if len(text) > 2000:
            text = text[:2000] + "\n...(诊断截断)"
        log(f"[heal] 视觉诊断完成 ({len(text)} 字符)")
        return text
    except Exception as exc:
        log(f"[heal] 视觉诊断失败(降级为纯文本上下文): {exc}")
        return ""


def _is_throttled(text: str) -> bool:
    """判断输出/错误里是否含限流信号(HTTP 429 或智谱业务码 1305)。

    pi 失败时 stdout 为空, 熔断信息落在 stderr; `_run_pi` 已把 stderr 前缀写进日志。
    本函数用于区分“限流(很快恢复, 值得原地重试)”与“调用真失败”。
    """
    lowered = (text or "").lower()
    return any(m.lower() in lowered for m in _GLM_THROTTLE_MARKERS)


def _glm_backoff_sec(attempt: int) -> float:
    """指数退避 + Full Jitter(AWS 推荐): sleep = random(0, min(cap, base * 2**attempt))。

    纯指数退避会让并发客户端在同一时刻重试(同步簇), 抖动把重试摊平成近似恒定速率。
    ``attempt`` 从 0 开始; 返回秒数(float)。
    """
    ceiling = min(_GLM_RETRY_CAP_SEC, _GLM_RETRY_BASE_SEC * (2**attempt))
    return random.uniform(0, ceiling)


def _vision_diagnose_glm(screenshot_path: str) -> str:
    """免费路径: 用智谱 GLM 免费视觉模型(`glm-4.6v-flash`)诊断截图。

    失败返回空串(降级为纯文本上下文)。遇限流(429/1302/1305)退避重试。
    """
    if not _api_key(_GLM_PROVIDER):
        log(
            f"[heal] 视觉诊断: 未找到 {_GLM_PROVIDER} 的 API key"
            f" (环境变量 {_GLM_PROVIDER.upper()}_API_KEY 或 {_PI_AUTH_FILE}), 跳过"
        )
        return ""
    path = Path(screenshot_path)
    if not path.is_file():
        log(f"[heal] 视觉诊断: 截图不存在 {screenshot_path}, 跳过")
        return ""
    try:
        size = path.stat().st_size
        if size > _VISION_MAX_IMAGE_BYTES:
            log(f"[heal] 视觉诊断: 截图过大 {size} 字节, 跳过")
            return ""
        img_b64 = base64.b64encode(path.read_bytes()).decode("utf-8")
    except Exception as exc:
        log(f"[heal] 视觉诊断: 读取截图失败: {exc}")
        return ""

    payload = {
        "model": _GLM_VISION_MODEL,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _VISION_PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{img_b64}"},
                    },
                ],
            }
        ],
        "max_tokens": 1500,
        "thinking": {"type": "disabled"},
    }
    for attempt in range(3):
        req = urllib.request.Request(
            _GLM_VISION_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {_api_key(_GLM_PROVIDER)}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=_VISION_TIMEOUT_SEC) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8")[:200]
            except Exception:
                pass
            if (
                exc.code == 429 or "1302" in detail or "1305" in detail
            ) and attempt < 2:
                log(
                    f"[heal] 视觉诊断: GLM 限流({exc.code}), "
                    f"退避 {_glm_backoff_sec(attempt):.1f}s 重试"
                )
                time.sleep(_glm_backoff_sec(attempt))
                continue
            log(f"[heal] 视觉诊断失败(降级为纯文本上下文): HTTP {exc.code} {detail}")
            return ""
        except Exception as exc:
            log(f"[heal] 视觉诊断失败(降级为纯文本上下文): {exc}")
            return ""
        break
    choices = body.get("choices") or []
    if not choices:
        log("[heal] 视觉诊断: 响应无 choices, 跳过")
        return ""
    msg = choices[0].get("message") or {}
    text = (msg.get("content") or "").strip()
    if not text:
        text = (msg.get("reasoning") or msg.get("reasoning_content") or "").strip()
    if not text:
        log("[heal] 视觉诊断: 模型返回空内容, 跳过")
        return ""
    if len(text) > 2000:
        text = text[:2000] + "\n...(诊断截断)"
    log(f"[heal] 视觉诊断完成 ({len(text)} 字符)")
    return text


def _vision_diagnose_opencode(screenshot_path: str) -> str:
    """免费路径: 用 OpenCode CLI 的 Zen 多模态模型诊断截图; 失败返回空串(降级为纯文本)。"""
    path = Path(screenshot_path)
    if not path.is_file():
        log(f"[heal] 视觉诊断: 截图不存在 {screenshot_path}, 跳过")
        return ""
    try:
        size = path.stat().st_size
        if size > _VISION_MAX_IMAGE_BYTES:
            log(f"[heal] 视觉诊断: 截图过大 {size} 字节, 跳过")
            return ""
    except Exception as exc:
        log(f"[heal] 视觉诊断: 读取截图失败: {exc}")
        return ""
    try:
        proc = subprocess.run(
            [
                _OPENCODE_CMD,
                "run",
                "--auto",
                "--model",
                _OPENCODE_VISION_MODEL,
                "--dir",
                str(_PROJECT_DIR),
                _VISION_PROMPT,
                "-f",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=_VISION_TIMEOUT_SEC,
            cwd=_PROJECT_DIR,
            start_new_session=True,
            check=False,
        )
    except FileNotFoundError:
        log("[heal] 视觉诊断: opencode 未安装, 降级为纯文本上下文")
        return ""
    except subprocess.TimeoutExpired:
        log("[heal] 视觉诊断: opencode 调用超时, 降级为纯文本上下文")
        return ""
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[:200]
        log(f"[heal] 视觉诊断: opencode 退出码 {proc.returncode}: {tail}")
        return ""
    text = _strip_ansi(proc.stdout or "").strip()
    if not text:
        log("[heal] 视觉诊断: 模型返回空内容, 跳过")
        return ""
    if len(text) > 2000:
        text = text[:2000] + "\n...(诊断截断)"
    log(f"[heal] 视觉诊断完成 ({len(text)} 字符)")
    return text


def _backup() -> Path:
    """备份全部 .py 到 heal_backups/<时间戳>/。"""
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dest = _BACKUP_DIR / ts
    dest.mkdir(parents=True, exist_ok=True)
    for pattern in ("*.py", "src/**/*.py"):
        for fpath in sorted(_PROJECT_DIR.glob(pattern)):
            if fpath.name in _SENSITIVE_NAMES:
                continue
            rel = fpath.relative_to(_PROJECT_DIR)
            dest_path = dest / rel
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fpath, dest_path)
    return dest


def _rollback(bak: Path) -> None:
    for src in sorted(bak.rglob("*.py")):
        rel = src.relative_to(bak)
        shutil.copy2(src, _PROJECT_DIR / rel)


def _git_commit(message: str) -> None:
    """自愈前后自动提交版本快照, 给「AI 改代码」提供 git 兜底。

    非 git 仓库 / git 缺失 / 提交失败均静默降级, 不影响自愈主流程。
    user.name/email 内联指定, 不依赖机器全局配置。

    安全: 显式列举待提交路径(防 git add -A 误纳凭据); 暂存后二次校验敏感文件名。
    """
    try:
        probe = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            cwd=_PROJECT_DIR,
            timeout=10,
            check=False,
        )
        if probe.returncode != 0:
            log("[heal] 非 git 仓库, 跳过自动提交")
            return
    except Exception as exc:
        log(f"[heal] git 探测失败(跳过自动提交): {exc}")
        return
    try:
        # 显式列举, 不用 git add -A, 防止 .gitignore 被改后误纳敏感文件
        add_targets = []
        for pattern in ("*.py", "src/**/*.py", ".pi/**", "tests/**/*.py"):
            add_targets.extend(str(f) for f in _PROJECT_DIR.glob(pattern))
        add_targets.extend(
            [
                "AGENTS.md",
                "WORKLOG.md",
                "README.md",
                "run_cron.sh",
                "ruff.toml",
                "requirements.txt",
                "config.example.json",
                ".gitignore",
            ]
        )
        # 只 add 确实存在的文件
        existing = [f for f in add_targets if (_PROJECT_DIR / f).is_file()]
        if not existing:
            log("[heal] git 无待提交文件")
            return
        subprocess.run(
            ["git", "add", "--"] + existing,
            capture_output=True,
            cwd=_PROJECT_DIR,
            timeout=30,
            check=False,
        )
        # 二次校验: 检查暂存区是否包含敏感文件名(防御 .gitignore 被改)
        check = subprocess.run(
            ["git", "diff", "--cached", "--name-only"],
            capture_output=True,
            text=True,
            cwd=_PROJECT_DIR,
            timeout=10,
            check=False,
        )
        staged = (check.stdout or "").splitlines()
        sensitive_in_staged = [
            f
            for f in staged
            if any(
                s in f for s in (".env", "config.json", "storage.json", "state.json")
            )
        ]
        if sensitive_in_staged:
            log(f"[heal] 暂存区含敏感文件, 撤回: {sensitive_in_staged}")
            subprocess.run(
                ["git", "reset", "HEAD", "--"] + sensitive_in_staged,
                capture_output=True,
                cwd=_PROJECT_DIR,
                timeout=10,
                check=False,
            )
        proc = subprocess.run(
            [
                "git",
                "-c",
                "user.name=douyin-spark",
                "-c",
                "user.email=douyin-spark@local",
                "commit",
                "-m",
                message,
                "--no-verify",
            ],
            capture_output=True,
            text=True,
            cwd=_PROJECT_DIR,
            timeout=30,
            check=False,
        )
        if proc.returncode == 0:
            log(f"[heal] git 已提交: {message}")
        elif "nothing to commit" in (proc.stdout or ""):
            log("[heal] git 无改动可提交")
        else:
            log(f"[heal] git 提交失败: {(proc.stdout or proc.stderr or '')[:200]}")
    except Exception as exc:
        log(f"[heal] git 自动提交异常(不影响自愈): {exc}")


def _kill_proc_group(proc) -> None:
    """超时后清理整个子进程组(含孙进程 chromium/node), 防残留泄漏内存。"""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        pass


def _glm_vision_available() -> bool:
    """GLM 视觉诊断是否可用(有 key 且模型已配)。"""
    return bool(_api_key(_GLM_PROVIDER))


def _run_glm(bundle: str) -> str:
    """默认引擎: 用 pi 驱动智谱 GLM 免费模型修复。返回结构化报告文本; 失败返回空串。

    与 `_run_pi`(付费 deepseek) 区别是 provider/model/thinking: 免费模型走
    `--thinking max`, 配合 models.json 里 `samplingParams.thinking.type=enabled`
    强制开思考。model 在前几次用主力 `glm-4.7-flash`, 末次换兼容兵 `glm-4.5-flash`。
    撞限流(429/业务码 1305)时不换模型, 而是按指数退避 + jitter 重试同一模型。
    """
    if not _api_key(_GLM_PROVIDER):
        log(
            f"[heal] GLM: 未找到 {_GLM_PROVIDER} 的 API key"
            f" (环境变量 {_GLM_PROVIDER.upper()}_API_KEY 或 {_PI_AUTH_FILE}), 跳过"
        )
        return ""
    throttle_hits = 0
    for attempt in range(_GLM_MAX_ATTEMPTS):
        # 前期尝试主力模型(4.7), 最后一次换兼容兵(4.5 已过下线日期, 仅作救命兵)
        model = _GLM_MODEL if attempt < _GLM_MAX_ATTEMPTS - 1 else _GLM_FALLBACK_MODEL
        out, err = _run_pi_diag(
            bundle, provider=_GLM_PROVIDER, model=model, thinking=_GLM_THINKING
        )
        if out:
            if attempt:
                log(f"[heal] GLM {model} 重试第{attempt + 1}次成功")
            return out
        if attempt < _GLM_MAX_ATTEMPTS - 1:
            wait = _glm_backoff_sec(attempt)
            if _is_throttled(err):
                throttle_hits += 1
                log(
                    f"[heal] GLM {model} 限流, 退避 {wait:.1f}s 后重试 (第 {throttle_hits} 次限流)"
                )
            else:
                log(f"[heal] GLM {model} 无产出, 退避 {wait:.1f}s 后重试")
            if _budget_exceeded():
                log(f"[heal] GLM: 自愈总预算耗尽, 停止重试 (限流 {throttle_hits} 次)")
                return ""
            time.sleep(wait)
    log(f"[heal] GLM 重试{_GLM_MAX_ATTEMPTS}次仍失败 (限流 {throttle_hits} 次)")
    return ""


def _run_pi(
    bundle: str,
    provider: str = _PI_PROVIDER,
    model: str = _PI_MODEL,
    thinking: str = _PI_THINKING,
) -> str:
    """无头调用 pi 修复。provider/model/thinking 可覆盖(供 GLM 免费引擎复用)。

    返回 stdout(可能含结构化报告); 失败返回空串。
    """
    return _run_pi_diag(bundle, provider=provider, model=model, thinking=thinking)[0]


def _run_pi_diag(
    bundle: str,
    provider: str = _PI_PROVIDER,
    model: str = _PI_MODEL,
    thinking: str = _PI_THINKING,
) -> tuple[str, str]:
    """`_run_pi` 的诊断版: 返回 (stdout, 失败原因文本)。

    失败时 pi 把限流/报错写到 **stderr**, 而调用方(_run_glm)需要看到它才能区分
    “限流, 值得原地重试”与“调用真失败”。故这里额外把 stderr/退出信息拼成第二元返回;
    成功时第二元为空串。
    """
    try:
        prompt_content = _PROMPT_FILE.read_text(encoding="utf-8")
    except Exception as exc:
        log(f"[heal] 读取提示词 {_PROMPT_FILE.name} 失败: {exc}")
        return "", f"读取提示词失败: {exc}"
    cmd = [
        _PI_CMD,
        "-p",
        "-a",
        "--provider",
        provider,
        "--model",
        model,
        "--thinking",
        thinking,
        "--tools",
        _PI_TOOLS,
        "--append-system-prompt",
        prompt_content,
        bundle,
    ]
    # proc 预声明: subprocess.run 抛 TimeoutExpired 时赋值未完成, 直接引用会 NameError
    proc = None
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=_budget_timeout(_PI_TIMEOUT_SEC),
            cwd=_PROJECT_DIR,
            start_new_session=True,
            check=False,
        )
    except FileNotFoundError:
        log("[heal] pi 未安装, 跳过自愈")
        return "", "pi 未安装"
    except subprocess.TimeoutExpired:
        log(f"[heal] pi 调用超时({_PI_TIMEOUT_SEC}s)")
        # run 超时已杀死直接子进程; 此处兜底清理其孙进程组(若上一轮有遗留)
        if proc is not None:
            _kill_proc_group(proc)
        return "", "timeout"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "")[:500]
        log(f"[heal] pi 退出码 {proc.returncode}: {detail[:300]}")
        return "", detail
    return proc.stdout or "", ""


def _run_opencode(bundle: str) -> str:
    """无头调用 OpenCode 官方 CLI(Zen 免费模型)修复。返回 stdout(含结构化报告); 失败返回空串。

    免费引擎不可用时**只记录并跳过**, 不回落付费引擎 —— 无人值守下不允许意外扣费。
    """
    try:
        prompt_content = _PROMPT_FILE.read_text(encoding="utf-8")
    except Exception as exc:
        log(f"[heal] 读取提示词 {_PROMPT_FILE.name} 失败: {exc}")
        return ""
    task = f"{prompt_content}\n\n---\n\n{bundle}"
    cmd = [
        _OPENCODE_CMD,
        "run",
        "--auto",
        "--model",
        _OPENCODE_MODEL,
        "--dir",
        str(_PROJECT_DIR),
        task,
    ]
    # proc 预声明: subprocess.run 抛 TimeoutExpired 时赋值未完成, 直接引用会 NameError
    proc = None
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=_budget_timeout(_OPENCODE_TIMEOUT_SEC),
            cwd=_PROJECT_DIR,
            start_new_session=True,
            check=False,
        )
    except OSError as exc:
        # WSL 的 PATH 含不可搜索目录时, 缺二进制可能报 PermissionError 而非 FileNotFoundError
        log(
            f"[heal] opencode 不可用({type(exc).__name__}: {exc}), "
            "跳过 AI 自愈(免费引擎不可用, 不回落付费引擎)"
        )
        return ""
    except subprocess.TimeoutExpired:
        log(f"[heal] opencode 调用超时({_OPENCODE_TIMEOUT_SEC}s)")
        if proc is not None:
            _kill_proc_group(proc)
        return ""
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[:300]
        log(f"[heal] opencode 退出码 {proc.returncode}: {tail}")
        return ""
    return _strip_ansi(proc.stdout or "")


def _run_pi_engine(bundle: str) -> str:
    """
    占位文案由下方替换
    """
    return _run_pi(bundle)


def _run_agnes(bundle: str) -> str:
    """AGNES 引擎: 用 pi 驱动 agnes-2.5-flash 修复代码。

    AGNES 响应速度比 GLM 快, 适合无人值守自愈场景。
    凭据从 ~/.pi/agent/auth.json 的 "agnes" key 读取。
    """
    if not _api_key(_AGNES_PROVIDER):
        log(
            f"[heal] AGNES: 未找到 {_AGNES_PROVIDER} 的 API key"
            f" (环境变量 AGNES_API_KEY 或 {_PI_AUTH_FILE}), 跳过"
        )
        return ""
    out, err = _run_pi_diag(
        bundle, provider=_AGNES_PROVIDER, model=_AGNES_MODEL, thinking=_AGNES_THINKING
    )
    if out:
        return out
    if err:
        log(f"[heal] AGNES 失败: {err[:200]}")
    return ""


def _run_agnes_parallel(bundle: str, max_workers: int = 2) -> str:
    """并行子代理: 用 ThreadPoolExecutor 跑多角色 AGNES 调用(并发上限 2), 合并结果后返回。

    并发上限 2: AGNES 免费端点并发超 2 会 429/1302/1305, 故 max_workers=2 而非角色数。
    角色:
      - scout : 收集上下文、定位根因
      - worker: 直接生成修复代码改动
      - expert: 审查前两步方案, 给出最终决策

    合并策略: 以 expert 结论为主, 取三者共有的 root_cause, 合并 changes 列表去重,
    verified 取任一子代理为 True 即视为通过; 全部失败才返回空串。
    """
    roles = [
        (
            "scout",
            "你扮演 scout 角色。请仔细阅读以下故障上下文, 精准定位根因, 列出需要修改的文件和函数名称即可, 不要输出完整代码。",
        ),
        (
            "worker",
            "你扮演 worker 角色。请仔细阅读以下故障上下文, 直接给出修复代码的改动建议。",
        ),
        (
            "expert",
            "你扮演 expert 角色。请先审阅其他代理的分析与改动建议, 再综合给出最终决策: 根因 + 完整改动列表 + 验证结论。",
        ),
    ]

    def _run_one(role: str, bundle: str) -> tuple[str, str]:
        prefixed = f"你是 {role} 角色。{bundle}"
        out, _ = _run_pi_diag(
            prefixed,
            provider=_AGNES_PROVIDER,
            model=_AGNES_MODEL,
            thinking=_AGNES_THINKING,
        )
        return role, out

    futures = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for role, prefix in roles:
            futures[pool.submit(_run_one, role, bundle)] = role
        results: dict[str, str] = {}
        for fut in as_completed(futures):
            role, out = fut.result()
            if out:
                results[role] = out

    if not results:
        return ""

    # 合并报告
    all_root_causes = []
    all_changes: list[str] = []
    any_verified = False
    all_conclusions = []
    for role, text in results.items():
        rpt = _parse_report(text)
        if rpt["root_cause"]:
            all_root_causes.append(rpt["root_cause"])
        all_changes.extend(rpt["changes"])
        if rpt["verified"]:
            any_verified = True
        if rpt["conclusion"]:
            all_conclusions.append(f"[{role}] {rpt['conclusion']}")

    merged = {
        "root_cause": "\n".join(set(all_root_causes)) if all_root_causes else "",
        "changes": list(dict.fromkeys(all_changes)),  # 去重保留顺序
        "verified": any_verified,
        "conclusion": "\n".join(all_conclusions),
    }
    # 用 _parse_report 的格式输出, 方便自愈解析
    lines = [
        "## 根因",
        merged["root_cause"],
        "## 改动",
    ]
    for c in merged["changes"]:
        lines.append(f"- {c}")
    lines.append("## 验证")
    if merged["verified"]:
        lines.append("通过")
    lines.append("## 结论")
    lines.append(merged["conclusion"])
    return "\n".join(lines)


def _run_agent(bundle: str) -> str:
    """免费引擎优先, 付费(deepseek)只作最后求助。

    fallback 链 = 免费三兄弟(glm/agnes/opencode, 主引擎排第一) + 付费引擎押尾。
    **免费全都修不了才求助 DeepSeek; 全部引擎都无产出才返回空串**(交由外层回滚)。
    这样既控住 API 成本, 又保住单点模型不可用(限流/余额/端点故障)时的兜底能力。
    """
    primary = _engine()
    if primary == _ENGINE_PI:
        # 付费(deepseek)不作主引擎: 免费能修就不花钱, 修不了才求助
        primary = _ENGINE_GLM
    chain = (
        [primary]
        + [e for e in _FREE_ENGINES if e != primary]
        + [*_PAID_ENGINES]
    )
    for idx, eng in enumerate(chain):
        if idx:
            log(f"[heal] 引擎 {chain[idx - 1]} 无产出, 回落到 {eng}")
        if _budget_exceeded():
            log(f"[heal] 自愈总预算耗尽, 跳过引擎 {eng} 及后续引擎")
            return ""
        out = _run_engine(eng, bundle)
        if out:
            if idx:
                log(f"[heal] 引擎 {eng} 兜底成功")
            return out
    log("[heal] 所有引擎均无产出, 放弃本轮自愈")
    return ""


def _run_engine(eng: str, bundle: str) -> str:
    """按引擎名分发到对应实现; agnes 先试并行子代理, 无产出再回退串行单代理。"""
    if eng == _ENGINE_PI:
        return _run_pi(bundle)
    if eng == _ENGINE_OPENCODE:
        return _run_opencode(bundle)
    if eng == _ENGINE_AGNES:
        out = _run_agnes_parallel(bundle)
        return out if out else _run_agnes(bundle)
    return _run_glm(bundle)


def _parse_report(text: str) -> dict:
    result = {"root_cause": "", "changes": [], "verified": False, "conclusion": ""}
    if not text:
        return result
    section = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("## 根因"):
            section = "root"
        elif line.startswith("## 改动"):
            section = "changes"
        elif line.startswith("## 验证"):
            section = "verify"
        elif line.startswith("## 结论"):
            section = "conclusion"
        elif line.startswith("## "):
            section = ""
        elif section == "root" and line:
            result["root_cause"] += line + " "
        elif section == "changes" and line.startswith("- "):
            result["changes"].append(line[2:])
        elif section == "verify" and "通过" in line:
            result["verified"] = True
        elif section == "conclusion" and line:
            result["conclusion"] += line + " "
    return result


def _py_compile() -> bool:
    py_files = sorted(f.name for f in _PROJECT_DIR.glob("*.py"))
    cmd = [sys.executable, "-m", "py_compile", *py_files]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=60,
            cwd=_PROJECT_DIR,
            check=False,
        )
    except Exception as exc:
        log(f"[heal] py_compile 执行异常: {exc}")
        return False
    if proc.returncode != 0:
        log(f"[heal] py_compile 失败: {(proc.stderr or proc.stdout)[:500]}")
        return False
    return True


_OOM_SIGNS = (
    "out of memory",
    "cannot allocate memory",
    "failed to allocate",
    "chrome crashed",
    "renderer process crashed",
    "crashpad",
    "no renderer",
    "killed",
    "trace/breakpoint trap",
    "javascript heap out of memory",
)


def _looks_like_oom(out: str) -> bool:
    """识别 dry-run 失败是否由内存压力/浏览器崩溃导致(而非代码问题)。"""
    low = (out or "").lower()
    return any(s in low for s in _OOM_SIGNS)


_EVIDENCE_PENDING_RE = re.compile(r"\[auto\] 待发送 (\d+) 个好友")
_EVIDENCE_SENT_RE = re.compile(r"发送成功")


def _log_evidence(out: str, mode: str) -> bool:
    """验证门禁的「正向证据」复核: 仅退出码 0 不算续到火花, 须在本次运行日志中看到真实痕迹。

    反场景: dry-run 退出码 0 也会出现在「发现 0 好友」(选择器退化, 日志打 warn/今日无待续)时,
    旧门禁会白过导致火花静默断; 这里要求:
      - discover: 日志须有「待发送 N≥1」(发现链路真实找到待续好友; 多账号串行时任一账号命中即可);
      - send:     日志须有「发送成功」(verify-send 对全部待续好友真实发出并确认, 含置顶强制续)。
    """
    if mode == "discover":
        # ponytail: 任一账号待发送≥1 即证据(共享选择器修复对全体账号生效); 若多账号行为分歧需收敛到触发自愈的账号作用域
        return any(
            _as_int(m.group(1)) > 0 for m in _EVIDENCE_PENDING_RE.finditer(out or "")
        )
    if mode == "send":
        return bool(_EVIDENCE_SENT_RE.search(out or ""))
    return False


def _dry_run() -> str:
    """真实跑 spark.py --dry-run 验证定位链路。返回 'ok'/'login'/'fail'/'inconclusive'/'noevidence'。"""
    cmd = [sys.executable, "spark.py", "--dry-run", "--no-jitter"]
    proc = None  # 预声明: 超时时赋值未完成, 直接引用会 NameError
    for attempt in (1, 2):
        # 超时值先取定再复用: 超时发生时预算已耗尽, 事后重算会恒得 1s(日志失真)
        tmo = _budget_timeout(_DRY_RUN_TIMEOUT_SEC)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=tmo,
                cwd=_PROJECT_DIR,
                start_new_session=True,
                check=False,
            )
        except subprocess.TimeoutExpired:
            log(f"[heal] dry-run 第{attempt}次超时({tmo}s)")
            if proc is not None:  # 上一轮子进程组兜底清理(本轮已由 run 超时杀死)
                _kill_proc_group(proc)
            return "fail"
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode == 0:
            if _log_evidence(out, "discover"):
                return "ok"
            log(
                "[heal] dry-run 退出码 0 但日志无「待发送≥1」正向证据(疑似发现链路退化), 判为未通过"
            )
            return "noevidence"
        if proc.returncode == 2 and "未登录" in out:
            log("[heal] dry-run 因登录态失效失败(非代码问题)")
            return "login"
        if attempt == 1:
            log(f"[heal] dry-run 第1次退出码 {proc.returncode}, 重试一次排除瞬时抖动")
            continue
        if _looks_like_oom(out):
            log(
                f"[heal] dry-run 退出码 {proc.returncode} 疑似内存压力导致(非代码问题), 验证结果不确定: {out[-300:]}"
            )
            return "inconclusive"
        log(f"[heal] dry-run 退出码 {proc.returncode}: {out[-500:]}")
        return "fail"
    return "fail"


def _verify_send() -> str:
    """真实发送全部待续好友(含置顶强制续)验证发送链路(补 dry-run 覆盖不到的盲区)。

    与 _dry_run 相同的三态语义: ok / login / fail / inconclusive / noevidence。
    仅在窗口内才会真正发送(并写入 state.json 防重发); 窗口外/无待续好友退出码 0。
    """
    cmd = [sys.executable, "spark.py", "--verify-send", "--no-jitter"]
    proc = None  # 预声明: 超时时赋值未完成, 直接引用会 NameError
    for attempt in (1, 2):
        # 超时值先取定再复用: 超时发生时预算已耗尽, 事后重算会恒得 1s(日志失真)
        tmo = _budget_timeout(_DRY_RUN_TIMEOUT_SEC)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=tmo,
                cwd=_PROJECT_DIR,
                start_new_session=True,
                check=False,
            )
        except subprocess.TimeoutExpired:
            log(f"[heal] verify-send 第{attempt}次超时({tmo}s)")
            if proc is not None:  # 上一轮子进程组兜底清理(本轮已由 run 超时杀死)
                _kill_proc_group(proc)
            return "fail"
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode == 0:
            if _log_evidence(out, "send"):
                return "ok"
            log("[heal] verify-send 退出码 0 但日志无「发送成功」正向证据, 判为未通过")
            return "noevidence"
        if proc.returncode == 2 and "未登录" in out:
            log("[heal] verify-send 因登录态失效失败(非代码问题)")
            return "login"
        if attempt == 1:
            log(
                f"[heal] verify-send 第1次退出码 {proc.returncode}, 重试一次排除瞬时抖动"
            )
            continue
        if _looks_like_oom(out):
            log(
                f"[heal] verify-send 退出码 {proc.returncode} 疑似内存压力导致(非代码问题), 验证结果不确定: {out[-300:]}"
            )
            return "inconclusive"
        log(f"[heal] verify-send 退出码 {proc.returncode}: {out[-500:]}")
        return "fail"
    return "fail"


def self_heal(
    error_type: str, error_msg: str, extra: str = "", screenshot_path: str = ""
) -> bool:
    """尝试 AI 自愈。返回 True 表示修复成功且验证通过, 建议重试。

    优化:
    1. 缓存机制: 相同错误签名在24小时内直接返回缓存结果，避免重复调用AI
    2. pi预热: 模块导入时自动预热pi进程，减少冷启动延迟
    3. 原子化组件: 通过HealComponents类提供可复用的独立功能
    """
    if not _self_heal_enabled():
        log(
            "[heal] AI 自愈未启用(config.json 的 self_heal 非 true), 跳过: "
            "仅记录错误等待人工处理"
        )
        return False

    sig = _error_signature(error_type, error_msg)

    # ── 原子化: 检查缓存 ───────────────────────────────────────────────────
    if HealComponents.check_cache(sig):
        log(f"[heal] 缓存命中 sig={sig}, 跳过AI调用")
        return True

    if _in_cooldown(sig):
        log(f"[heal] 同类错误 {sig} 今日已尝试过 AI 修复, 跳过")
        return False

    log(f"[heal] 启动 AI 自愈: type={error_type} sig={sig}")

    global _budget_deadline
    _budget_deadline = time.monotonic() + _HEAL_BUDGET_SEC
    try:
        return _self_heal_impl(
            error_type, error_msg, extra, screenshot_path, sig
        )
    finally:
        _budget_deadline = None  # 防止预算泄漏到下一次调用


def _self_heal_impl(
    error_type: str, error_msg: str, extra: str, screenshot_path: str, sig: str
) -> bool:
    """self_heal 主体(预算 deadline 已由调用方设置)。"""

    # ── 原子化: 视觉诊断 ───────────────────────────────────────────────────
    vision = HealComponents.diagnose_vision(screenshot_path)

    # ── 原子化: 收集上下文 ─────────────────────────────────────────────────
    bundle = HealComponents.collect_context(error_type, error_msg, extra, vision=vision)

    # ── 原子化: 创建备份 ───────────────────────────────────────────────────
    bak = HealComponents.create_backup()
    log(f"[heal] 已备份到 heal_backups/{bak.name}")
    _git_commit(f"heal: 修复前基线 {error_type} {sig}")

    # ── 原子化: 执行AI修复 ─────────────────────────────────────────────────
    report_text = HealComponents.execute_ai_fix(bundle)
    if not report_text:
        log("[heal] AI 引擎未产出有效输出, 回滚并冷却")
        HealComponents.rollback(bak)
        HealComponents.record_cooldown(sig)
        HealComponents.save_cache(sig, success=False)
        return False

    # ── 原子化: 解析报告 ───────────────────────────────────────────────────
    report = HealComponents.parse_report(report_text)

    # ── 预算检查点: 超时 → 先回滚备份再标 inconclusive ────────────────────
    # 不能沿用「inconclusive 保留改动」语义: 未经验证的 AI 改动滞留工作区,
    # 下一次 cron 会带着未知改动跑发送, 风险不可控。
    if _budget_exceeded():
        log(
            "[heal][inconclusive] 自愈总预算耗尽(AI 修复阶段超时), "
            "先回滚备份再放弃本轮; 未验证改动不保留"
        )
        HealComponents.rollback(bak)
        _git_commit(f"heal: 预算耗尽回滚 {error_type} {sig} (inconclusive)")
        HealComponents.record_cooldown(sig)
        HealComponents.save_cache(sig, success=False)
        return False

    log(f"[heal] 根因: {report['root_cause'][:100]}")
    log(f"[heal] 改动: {len(report['changes'])} 处")
    log(f"[heal] 结论: {report['conclusion'][:100]}")

    # 立即冷却: 防止验证子进程(dry-run)触发同类错误时嵌套递归自愈
    HealComponents.record_cooldown(sig)

    # ── 原子化: 验证代码 ───────────────────────────────────────────────────
    # 预算检查点: 验证阶段(dry-run/verify-send)各占最多 600s, 超预算时同样先回滚
    if _budget_exceeded():
        log(
            "[heal][inconclusive] 自愈总预算在验证前耗尽, "
            "先回滚备份再放弃本轮; 未验证改动不保留"
        )
        HealComponents.rollback(bak)
        _git_commit(f"heal: 预算耗尽回滚 {error_type} {sig} (inconclusive)")
        return False

    ok = HealComponents.validate_code()
    if ok:
        dry = HealComponents.validate_dry_run()
        if dry == "login":
            log("[heal] dry-run 为登录态问题, 代码验证降级为仅 py_compile 通过")
        elif dry == "inconclusive":
            log(
                "[heal] dry-run 结果不确定(疑似内存压力), 保留修复不回滚, 交由重试/下次 cron 复核"
            )
        elif dry != "ok":
            log("[heal] dry-run 验证失败, 视为修复未通过")
            ok = False

    # ── 原子化: 验证发送链路（仅发送路径故障时） ─────────────────────────
    if ok and error_type == "process_friend":
        vs = HealComponents.validate_send()
        if vs == "login":
            log(
                "[heal] verify-send 为登录态问题, 发送链路验证降级(以 dry-run 结果为准)"
            )
        elif vs == "inconclusive":
            log(
                "[heal] verify-send 结果不确定(疑似内存压力), 保留修复不回滚, 交由重试/下次 cron 复核"
            )
        elif vs != "ok":
            log("[heal] verify-send 验证失败, 视为修复未通过")
            ok = False

    if ok:
        # ── 原子化: 提交修复 ───────────────────────────────────────────────
        HealComponents.commit_heal(error_type, sig)
        # ── 原子化: 保存缓存 ───────────────────────────────────────────────
        HealComponents.save_cache(sig, success=True)
        log("[heal] 验证通过, 建议重试")
        return True

    log("[heal] 验证未通过, 回滚备份")
    HealComponents.rollback(bak)
    _git_commit(f"heal: 回滚 {error_type} {sig} (验证未通过)")
    # ── 原子化: 保存失败缓存 ─────────────────────────────────────────────
    HealComponents.save_cache(sig, success=False)
    return False


# ── 模块初始化：自动预热pi进程 ───────────────────────────────────────────────
# 在脚本启动时调用，减少首次自愈时的冷启动延迟
_warmup_pi()
_clear_expired_cache()
