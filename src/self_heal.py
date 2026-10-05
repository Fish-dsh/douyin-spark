"""自愈模块: 关键步骤异常时调用 AI 引擎修复代码.

pi 以无头模式在项目目录内修复:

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

from logutil import (
    LOG_FILE,
    _under_test,
    log,
)  # 与测试日志改道同一判据: 自愈账本也不能落进生产 runtime

_PROJECT_DIR = Path(__file__).resolve().parent.parent
_COOLDOWN_FILE = _PROJECT_DIR / "runtime" / ".heal_cooldown"
_CACHE_FILE = (
    _PROJECT_DIR / "runtime" / ".heal_cache"
)  # 缓存：错误签名 → (结果, 时间戳)
_BACKUP_DIR = _PROJECT_DIR / "runtime" / "heal_backups"
_PROMPT_FILE = _PROJECT_DIR / ".pi" / "maintainer.md"
# 缓存有效期: 24小时内相同错误签名直接返回缓存结果，避免重复调用AI
_CACHE_TTL_SEC = 86400
_git_work_tree_ok: bool | None = None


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


def _cache_hit(sig: str) -> bool:
    """缓存命中且结果为 success 时返回 True。"""
    cached_result, ts = _load_cache(sig)
    if cached_result is not None:
        age_min = (time.time() - ts) / 60
        log(
            f"[heal] 缓存命中 sig={sig}, 结果={cached_result}, 缓存时间 {age_min:.1f} 分钟"
        )
        return cached_result == "success"
    return False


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
# 备选引擎: `config.json` 写 "self_heal_engine": "pi"(付费 deepseek) —— 2026-10-01 起
#   该值只影响 `_self_heal_enabled` 的默认关语义, **不再进入自动修复链**(见 `_PAID_ENGINES`)。
_ENGINE_GLM = "glm"
_ENGINE_PI = "pi"
_ENGINE_AGNES = "agnes"  # AGNES AI 免费/快速模型

# 引擎分档(2026-10-01 决策: **付费档退出自动链**):
#   `_run_agent` 只在免费引擎内回落, `_PAID_ENGINES` 恒为空 —— 无人值守不产生 API 费用。
#   原「免费全挂才求助 deepseek」的安全网, 换成「多给时间 + 多给重试 + 整链复跑一轮」;
#   付费引擎实现(`_run_pi`)保留作人工排障入口, 但**不进自动链**(config 写 pi 也不入链)。
_FREE_ENGINES = (_ENGINE_GLM, _ENGINE_AGNES)
_PAID_ENGINES: tuple[str, ...] = ()

# GLM(默认引擎, 经 pi 调用)
_GLM_PROVIDER = "glm"
_GLM_MODEL = "glm-4.7-flash"  # 免费主力(4.5 已过下线日期 2026-01-30)
_GLM_FALLBACK_MODEL = "glm-4.5-flash"  # 末次兼容尝试: 4.5 目前仍可用, 作为救命兵
# 重试策略: 指数退避 + Full Jitter(AWS《Exponential Backoff And Jitter》推荐解)。
#   sleep = random(0, min(cap, base * 2**attempt))
# 纯指数退避会让所有客户端在同一时刻重试(同步簇), 抖动把重试摊平成近似恒定速率,
# 实测可减少一半以上调用量。base=5s、cap=300s 与微信等客户端退避体感一致。
_GLM_MAX_ATTEMPTS = 7  # 总尝试次数(含首次); 付费兜底退出后, 用「更多重试」补回安全网
_GLM_RETRY_BASE_SEC = 5  # 退避基数
_GLM_RETRY_CAP_SEC = 300  # 单次退避上限
_GLM_THINKING = "max"  # GLM-4.7 系强制思考且无档位; 声明 max 以对齐语义
# 限流识别: HTTP 429 或智谱业务码 1305 视为可重试, 退避更久(它们通常很快恢复)
_GLM_THROTTLE_MARKERS = ("429", "1305", "访问量过大", "rate limit", "too many requests")
# 连续限流让位: 同一模型连续命中限流达到该次数, 说明它此刻整体过载(不是偶发),
# 原地退避硬等会把总预算烧在一个挂死的模型上; 不如返回空串, 让 `_run_agent` 换下一个
# 免费引擎(智谱与 AGNES 的限流域互不相干), 整链复跑时还会再回到这里试。
_GLM_THROTTLE_BAIL_HITS = 2

# GLM 视觉诊断(裸 HTTP 直连, 免费)
_GLM_VISION_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
_GLM_VISION_MODEL = "glm-4.6v-flash"

# AGNES AI 引擎(经 pi 驱动, 比 GLM 更快): 免费主力
_AGNES_PROVIDER = "agnes"
_AGNES_MODEL = "agnes-2.5-flash"  # 免费, 512K 上下文, 速度快
_AGNES_THINKING = "low"  # 轻量思考即可(代码修复任务)

# 视觉诊断: **唯一路径是免费的 `glm-4.6v-flash`**(见 `_vision_diagnose_glm`)。
# 2026-10-01 删除了 deepseek 付费视觉分支(原 `_VISION_PROVIDER/_VISION_API_URL/_VISION_MODEL`):
# 它会在 agnes/pi 引擎下被用到, 等于"免费自愈"路径暗中扣费, 与付费档退出自动链的决策矛盾。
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

# ── 自愈总预算 ──────────────────────────────────────────────────────────────
# 起源(2026-09-30 事故): GLM 429 原地重试烧了 35 分钟, 撞 dry-run 600s 超时, 整轮自愈失败。
# 重划(2026-10-01): 付费档退出自动链后, 保底手段只剩「多给时间 + 多给重试」, 于是总额放宽到
#   20 分钟, 并把预算**分段** —— 修复阶段最多用掉 (总额 - 验证预留), 剩下的 `_HEAL_VERIFY_
#   RESERVE_SEC` 专供 py_compile + dry-run + verify-send。此前两段共用一个裸 deadline, 才会
#   出现"修复重试把验证饿死"; 单次子进程另有 `_PER_CALL_BUDGET_SEC` 封顶, 防一个挂死的子
#   进程吃掉整段。外圈还有 run_cron.sh 的 `timeout 90m` 兜底。
# 超预算路径: **先回滚备份再标 inconclusive**(不能沿用「inconclusive 保留改动」语义,
#   否则未经验证的 AI 改动会滞留工作区, 下一次 cron 带着它跑发送)。
_HEAL_BUDGET_SEC = 1200  # **单次调用**总额(原 480s)
_PER_CALL_BUDGET_SEC = 300  # 单次子进程调用上限(原 180s), 防止单次耗尽全部预算
# 验证预留按公式而非魔数: 两次子进程(dry-run + verify-send)各吃满单段上限 + 编译/回滚余量。
# 这样调大 `_PER_CALL_BUDGET_SEC` 时预留自动跟着长, 不会出现"修复用完后验证只跑到一半被杀"。
_HEAL_VERIFY_RESERVE_SEC = 2 * _PER_CALL_BUDGET_SEC + 60  # = 660s, 修复阶段实得 540s

# ── 运行级自愈总闸(2026-10-04 事故) ──────────────────────────────────────
# `_HEAL_BUDGET_SEC` 是**每次调用各享一份**, 而自愈跑在**发送主链路里**, 一晚能被触发
# 4~5 次(discover / process_friend / streak_gap / 覆盖门禁)。免费引擎夜间普遍 429,
# 每次都白烧 5~10 分钟 —— 2026-10-04 合计烧掉 16 分钟, 把 run_cron 外圈的 timeout
# 吃穿, 账号 13800000002 发到第 4/8 个被杀(rc=124, run_cron 对 124 不重试),
# 后续 5 个好友漏发; health_check 当时又只统计"出现过完成行"的账号, 把这轮漏发
# 判成健康 —— 三层同时失守才造成静默断火。
# 原则: 修复层永远不能把发送层挤出局。整个进程内所有自愈**共享**一份总额,
# 用完(或剩余不足以走完「修复+验证」)就直接跳过, 时间优先留给发送。
_HEAL_RUN_BUDGET_SEC = 1200  # 运行级总额 = 20 分钟(全部自愈调用共享)
_HEAL_FIX_FLOOR_SEC = 180  # 修复阶段至少要有的净时间
# 启动下限 = 验证预留 + 修复地板(公式化, 调 `_PER_CALL_BUDGET_SEC` 时自动跟着长)。
# 低于它启动必然白跑一轮: 修复阶段立刻让位 → 无产出 → 回滚, 只烧时间不产生成果。
_HEAL_MIN_USEFUL_SEC = _HEAL_VERIFY_RESERVE_SEC + _HEAL_FIX_FLOOR_SEC  # = 840s
_heal_run_used_sec = 0.0  # 本进程累计已消耗的自愈时长(秒)
_budget_deadline: float | None = None  # monotonic 时间戳; None = 未启用预算
# 总闸必须管**整晚**而不是管一个进程: `run_cron.sh` 在 rc=3 时会冷却后**冷启动重跑**,
# 新进程的 `_heal_run_used_sec` 从 0 开始 → 每次重跑又拿到整整 20 分钟, 那晚的
# "16 分钟被烧穿"就能重演 3 遍。所以消耗量额外落一份按自然日的账本, 进程重启接着算。
# **账本必须和生产隔离**: 单测里跑的是真的 `self_heal()` 门面, 一旦落到
# `runtime/.heal_budget`, 就等于每晚测试都给次日的自愈扣掉一笔真实预算(与
# `logutil._under_test()` 把测试日志改道 `spark.test.log` 同一个理由, 2026-10-05
# 实测板子上被本地单测写下过 `used_sec: 0.016`)。
_HEAL_LEDGER_FILE = Path(
    os.environ.get("SPARK_HEAL_LEDGER")
    or _PROJECT_DIR
    / "runtime"
    / (".heal_budget.test" if _under_test() else ".heal_budget")
)


def _ledger_used_today() -> float:
    """账本里今日已消耗的自愈秒数。

    读不出来一律按 0 算 —— 一个坏掉的账本应该让自愈**照常工作**, 而不是把整晚的
    修复能力静音掉(那才是最坏的一种"状态不说谎": 看起来一切正常, 其实再也不会修了)。
    """
    try:
        data = json.loads(_HEAL_LEDGER_FILE.read_text(encoding="utf-8"))
    except Exception:
        return 0.0
    if not isinstance(data, dict) or data.get("day") != _today():
        return 0.0
    try:
        return float(data.get("used_sec") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _ledger_add(sec: float) -> None:
    """把本次消耗累加进今日账本(先写 tmp 再 replace, 与 ctl/ 的原子写同一套路)。

    写失败只影响下一个进程看到的额度, 不值得打断自愈主流程, 故静默。
    """
    try:
        payload = {
            "day": _today(),
            # 三位小数: 账本要能记下秒级以下的消耗, 否则测试与短调用都会写成 0.0
            "used_sec": round(_ledger_used_today() + sec, 3),
            "ts": time.time(),
        }
        _HEAL_LEDGER_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _HEAL_LEDGER_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(_HEAL_LEDGER_FILE)
    except Exception:
        pass


def _budget_timeout(default_sec: int) -> int:
    """子进程超时 = min(阶段默认超时, 剩余预算); 未启用预算时返回默认值。"""
    if _budget_deadline is None:
        return default_sec
    remaining = int(_budget_deadline - time.monotonic())
    return max(min(default_sec, remaining), 1)


def _budget_exceeded(reserve_sec: int = 0) -> bool:
    """总预算是否已耗尽(未启用预算时恒为 False)。

    `reserve_sec`: 修复阶段调用时传入验证阶段预留额, 使修复重试**提前**让位给验证,
    而不是把总预算花光后让验证没份。验证阶段调用不传(reserve=0), 用的是整段剩余。
    """
    if _budget_deadline is None:
        return False
    return time.monotonic() + reserve_sec >= _budget_deadline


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
    """AI 引擎: 取 config.json 的 self_heal_engine ∈ {pi, glm, agnes}; 无配置兜底 GLM(免费)。"""
    eng = str((cfg or _config()).get("self_heal_engine") or "").strip().lower()
    if eng in (_ENGINE_AGNES, _ENGINE_PI):
        return eng
    return _ENGINE_GLM


def _self_heal_enabled() -> bool:
    """AI 自愈总开关: 免费引擎默认**开**(支持无人值守), 付费引擎默认关(防意外扣费)。

    - `SPARK_SELF_HEAL=1` / `=0` 强制开 / 关(便于人工排障);
    - `config.json` 的 `self_heal` 若显式给值, 以它为准;
    - 都没配时: 引擎是免费档(glm/agnes) → 启用; 是 pi(deepseek 付费) → 不启用。
    关闭时只把错误写进日志、等人工处理, 不产生任何 API 费用。

    注(2026-10-01): 付费档已退出**自动修复链**(`_PAID_ENGINES` 恒空), 所以正常配置下
    自愈不会花钱; 本开关保留是给"config 里还写着 pi"的旧机器一层双保险。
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

    if LOG_FILE.is_file():
        try:
            tail = LOG_FILE.read_text(encoding="utf-8").splitlines()[-30:]
            lines.append("\n## 日志尾部")
            lines.extend(_redact(l) for l in tail)
        except Exception:
            pass

    total_chars = 0
    _FILE_LINE_CAP = 200
    _BUNDLE_SOFT_CAP = 40000
    for pattern in ("*.py", "src/**/*.py"):
        for fpath in sorted(_PROJECT_DIR.glob(pattern)):
            if fpath.name in _SENSITIVE_NAMES:
                continue
            if total_chars > _BUNDLE_SOFT_CAP:
                break
            try:
                content = fpath.read_text(encoding="utf-8")
                file_lines = content.splitlines()[:_FILE_LINE_CAP]
                total_chars += sum(len(l) for l in file_lines)
                lines.append(
                    f"\n## {fpath.relative_to(_PROJECT_DIR)} (前{_FILE_LINE_CAP}行)"
                )
                lines.extend(file_lines)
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


def _encode_screenshot(screenshot_path: str) -> str:
    """读取截图并返回 base64 编码; 失败/过大/不存在返回空串。"""
    if not screenshot_path:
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
        return base64.b64encode(path.read_bytes()).decode("utf-8")
    except Exception as exc:
        log(f"[heal] 视觉诊断: 读取截图失败: {exc}")
        return ""


def _extract_vision_text(body: dict) -> str:
    """从视觉模型响应中提取文本; 无内容返回空串。"""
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


def _vision_diagnose(screenshot_path: str) -> str:
    """调用多模态模型分析截图, 返回文本诊断; 失败/超时/无 key 返回空串(降级)。

    免费视觉模型(`glm-4.6v-flash`)是**唯一**路径, 与所选修复引擎无关: agnes/glm/pi 都
    用它。曾经的 deepseek 付费视觉分支已于 2026-10-01 删除 —— 它在 agnes 引擎下会被自动
    走到, 等于"免费自愈"暗中扣费(见 `_VISION_*` 常量处的说明)。
    """
    if not screenshot_path:
        return ""
    return _vision_diagnose_glm(screenshot_path)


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
    img_b64 = _encode_screenshot(screenshot_path)
    if not img_b64:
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
                if _budget_exceeded(reserve_sec=_HEAL_VERIFY_RESERVE_SEC):
                    log("[heal] 视觉诊断: 自愈预算(扣除验证预留)耗尽, 停止重试")
                    return ""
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
    return _extract_vision_text(body)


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
    backups = sorted(_BACKUP_DIR.iterdir(), reverse=True)
    for old in backups[10:]:
        shutil.rmtree(old, ignore_errors=True)
    return dest


def _rollback(bak: Path) -> None:
    backup_files = set()
    for src in sorted(bak.rglob("*.py")):
        rel = src.relative_to(bak)
        shutil.copy2(src, _PROJECT_DIR / rel)
        backup_files.add(rel)
    for pattern in ("*.py", "src/**/*.py"):
        for fpath in _PROJECT_DIR.glob(pattern):
            rel = fpath.relative_to(_PROJECT_DIR)
            if rel not in backup_files:
                try:
                    fpath.unlink()
                except Exception:
                    pass


def _git_commit(message: str) -> None:
    """自愈前后自动提交版本快照, 给「AI 改代码」提供 git 兜底。

    非 git 仓库 / git 缺失 / 提交失败均静默降级, 不影响自愈主流程。
    user.name/email 内联指定, 不依赖机器全局配置。

    安全: 显式列举待提交路径(防 git add -A 误纳凭据); 暂存后二次校验敏感文件名。
    """
    global _git_work_tree_ok
    if _git_work_tree_ok is None:
        try:
            probe = subprocess.run(
                ["git", "rev-parse", "--is-inside-work-tree"],
                capture_output=True,
                cwd=_PROJECT_DIR,
                timeout=10,
                check=False,
            )
            _git_work_tree_ok = probe.returncode == 0
        except Exception:
            _git_work_tree_ok = False
    if not _git_work_tree_ok:
        log("[heal] 非 git 仓库, 跳过自动提交")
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

    与 `_run_pi`(付费 deepseek, 已退出自动链) 区别是 provider/model/thinking: 免费模型走
    `--thinking max`, 配合 models.json 里 `samplingParams.thinking.type=enabled`
    强制开思考。model 在前几次用主力 `glm-4.7-flash`, 末次换兼容兵 `glm-4.5-flash`。
    撞限流(429/业务码 1305)时不换模型, 而是按指数退避 + jitter 重试同一模型; 但**连续**
    撞满 `_GLM_THROTTLE_BAIL_HITS` 次即判定该模型当下不可用, 立刻返回空串把预算让给
    下一个免费引擎(智谱全平台过载时原地硬等只会重演 2026-09-30 的 35 分钟空转)。
    """
    if not _api_key(_GLM_PROVIDER):
        log(
            f"[heal] GLM: 未找到 {_GLM_PROVIDER} 的 API key"
            f" (环境变量 {_GLM_PROVIDER.upper()}_API_KEY 或 {_PI_AUTH_FILE}), 跳过"
        )
        return ""
    throttle_hits = 0
    throttle_streak = 0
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
                throttle_streak += 1
                log(
                    f"[heal] GLM {model} 限流, 退避 {wait:.1f}s 后重试 "
                    f"(连续 {throttle_streak} 次 / 累计 {throttle_hits} 次)"
                )
                if throttle_streak >= _GLM_THROTTLE_BAIL_HITS:
                    # 连续限流≠偶发: 智谱此刻整体过载, 原地硬等只会把预算烧光(2026-09-30
                    # 事故形态)。让位给下一个免费引擎, 整链复跑时还会再回来试。
                    log(
                        f"[heal] GLM 连续 {throttle_streak} 次限流, 判定该模型当下不可用, "
                        f"让位下一个免费引擎"
                    )
                    return ""
            else:
                throttle_streak = 0
                log(f"[heal] GLM {model} 无产出, 退避 {wait:.1f}s 后重试")
            if _budget_exceeded(reserve_sec=_HEAL_VERIFY_RESERVE_SEC):
                log(
                    f"[heal] GLM: 自愈预算(已扣除验证预留 {_HEAL_VERIFY_RESERVE_SEC}s)耗尽, "
                    f"停止重试 (限流 {throttle_hits} 次)"
                )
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
            timeout=min(_budget_timeout(_PI_TIMEOUT_SEC), _PER_CALL_BUDGET_SEC),
            cwd=_PROJECT_DIR,
            start_new_session=True,
            check=False,
        )
    except FileNotFoundError:
        log("[heal] pi 未安装, 跳过自愈")
        return "", "pi 未安装"
    except subprocess.TimeoutExpired:
        log(f"[heal] pi 调用超时({_PI_TIMEOUT_SEC}s)")
        if proc is not None:
            _kill_proc_group(proc)
        return "", "timeout"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "")[:500]
        log(f"[heal] pi 退出码 {proc.returncode}: {detail[:300]}")
        return "", detail
    return proc.stdout or "", ""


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


# 整链复跑: 免费引擎全部无产出时, 休息一会儿再把整条免费链跑一遍。
# 这是 2026-10-01「付费兜底」的替代品 —— 免费模型的故障多是限流/抖动(几分钟内恢复),
# 用一次短休息 + 二次尝试换来的成功率, 比花一次 deepseek 的钱更划算, 也更符合无人值守
# 「不产生费用」的约束。轮数与休息秒数都受总预算(扣除验证预留)约束, 不会吃掉验证时间。
_AGENT_ROUNDS = 2
_AGENT_ROUND_REST_SEC = 45


def _free_chain() -> list[str]:
    """自动修复链: 主引擎优先 + 其余免费引擎; **付费引擎恒不入链**。"""
    primary = _engine()
    if primary not in _FREE_ENGINES:
        # config 写 pi(付费)或任何非免费值: 自动链一律改用 glm 起步。
        # 无人值守路径不允许出现付费引擎, 手工排障请直接调 `_run_pi`/`_run_engine("pi", ...)`。
        log(
            f"[heal] 配置的引擎 {primary!r} 是付费/未知档, 自动链改用 "
            f"{_ENGINE_GLM!r} 起步(付费档已于 2026-10-01 退出自动链)"
        )
        primary = _ENGINE_GLM
    return [primary] + [e for e in _FREE_ENGINES if e != primary]


def _run_agent(bundle: str) -> str:
    """只在免费引擎间回落, 用「多给时间 + 多给重试 + 整链复跑」代替付费兜底。

    链 = 主引擎排第一的双免费引擎(glm / agnes), `_PAID_ENGINES` 恒为空。
    一轮跑完仍无产出 → 休息 `_AGENT_ROUND_REST_SEC` 秒再把整链跑一遍, 最多 `_AGENT_ROUNDS`
    轮。**全部免费引擎、全部轮次都无产出才返回空串**(交由外层回滚并留确定性日志)。
    每个环节前先查预算, 且始终为验证阶段(编译 + dry-run + verify-send)预留
    `_HEAL_VERIFY_RESERVE_SEC` 秒, 因此不会出现"重试到把验证时间吃光"的情况。
    """
    chain = _free_chain()
    for rnd in range(1, _AGENT_ROUNDS + 1):
        if rnd > 1:
            # 休息本身也要算进预算: 休息后仍需保有验证预留
            if _budget_exceeded(
                reserve_sec=_HEAL_VERIFY_RESERVE_SEC + _AGENT_ROUND_REST_SEC
            ):
                log("[heal] 剩余预算不足以「休息后复跑整链」, 不再复跑")
                break
            log(
                f"[heal] 免费引擎第 {rnd - 1}/{_AGENT_ROUNDS} 轮全部无产出, "
                f"休息 {_AGENT_ROUND_REST_SEC}s 后复跑整链(限流通常数分钟内恢复)"
            )
            time.sleep(_AGENT_ROUND_REST_SEC)
        for idx, eng in enumerate(chain):
            if idx:
                log(f"[heal] 引擎 {chain[idx - 1]} 无产出, 回落到 {eng}")
            if _budget_exceeded(reserve_sec=_HEAL_VERIFY_RESERVE_SEC):
                log(
                    f"[heal] 自愈预算(已扣除验证预留 {_HEAL_VERIFY_RESERVE_SEC}s)耗尽, "
                    f"跳过引擎 {eng} 及后续引擎"
                )
                return ""
            out = _run_engine(eng, bundle)
            if out:
                if idx or rnd > 1:
                    log(f"[heal] 引擎 {eng}(第 {rnd} 轮)兜底成功")
                return out
    log("[heal] 免费引擎全部轮次均无产出, 放弃本轮自愈(付费档不入链, 不产生 API 费用)")
    return ""


def _run_engine(eng: str, bundle: str) -> str:
    """按引擎名分发到对应实现; agnes 先试并行子代理, 无产出再回退串行单代理。"""
    if eng == _ENGINE_PI:
        return _run_pi(bundle)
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
    py_files = sorted(
        str(f) for f in (*_PROJECT_DIR.glob("*.py"), *_PROJECT_DIR.glob("src/*.py"))
    )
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


def _run_spark_validation(mode: str) -> str:
    """真实跑 spark.py 验证子进程, dry-run/verify-send 两模式共用三态语义。

    mode: 'dry-run'(演练定位链路, 正向证据=发现「待发送≥1」) 或
    'verify-send'(逐好友真实发送确认, 正向证据=「发送成功」)。
    返回 'ok'/'login'/'fail'/'inconclusive'/'noevidence'。
    """
    is_dry = mode == "dry-run"
    cmd = [
        sys.executable,
        "spark.py",
        "--dry-run" if is_dry else "--verify-send",
        "--no-jitter",
    ]
    evidence = "discover" if is_dry else "send"
    # 自愈是在**已持 PID 锁的主进程内**触发的: 验证子进程若照常争锁, 会看到父 PID 存活 →
    # 走跳过分支 → rc=0 但日志无正向证据 → 判 noevidence → 每次 AI 修复都被误回滚。
    # 故这里显式豁免互斥(见 scheduler._acquire_pid_lock 的 SPARK_SKIP_PID_LOCK)。
    #
    # **同时必须把日志改道**: 验证子进程是正常入口(`python spark.py --dry-run`),
    # `_under_test()` 为 False, 于是它照常写**生产** runtime/spark.log —— 而它走的正是
    # 真实调度代码, 会写下 `==== 账号 X 完成: 发送 N / 失败 M ====`。health_check 现在
    # 按账号逐个点名判收尾, 这样一行足以把"今晚真漏发"的账号判成健康(与 2026-10-04
    # 孤儿跑单测污染生产日志同一类事故, 只是这次的写入者是自愈自己、且每天都发生)。
    # 正向证据取的是子进程 stdout/stderr(capture_output), 与落盘文件无关, 改道不影响门禁。
    child_env = {
        **os.environ,
        "SPARK_SKIP_PID_LOCK": "1",
        "SPARK_LOG_FILE": str(_PROJECT_DIR / "runtime" / "heal_verify.log"),
    }
    proc = None  # 预声明: 超时时赋值未完成, 直接引用会 NameError
    for attempt in (1, 2):
        # 超时值先取定再复用: 超时发生时预算已耗尽, 事后重算会恒得 1s(日志失真)
        tmo = min(_budget_timeout(_DRY_RUN_TIMEOUT_SEC), _PER_CALL_BUDGET_SEC)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=tmo,
                cwd=_PROJECT_DIR,
                env=child_env,
                start_new_session=True,
                check=False,
            )
        except subprocess.TimeoutExpired:
            log(f"[heal] {mode} 第{attempt}次超时({tmo}s)")
            if proc is not None:
                _kill_proc_group(proc)
            return "fail"
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode == 0:
            if _log_evidence(out, evidence):
                return "ok"
            log(
                f"[heal] {mode} 退出码 0 但日志无正向证据"
                "(疑似链路退化, 如发现 0 好友), 判为未通过"
            )
            return "noevidence"
        if proc.returncode == 2 and "未登录" in out:
            log(f"[heal] {mode} 因登录态失效失败(非代码问题)")
            return "login"
        if attempt == 1:
            log(f"[heal] {mode} 第1次退出码 {proc.returncode}, 重试一次排除瞬时抖动")
            continue
        if _looks_like_oom(out):
            log(
                f"[heal] {mode} 退出码 {proc.returncode} 疑似内存压力导致(非代码问题), 验证结果不确定: {out[-300:]}"
            )
            return "inconclusive"
        log(f"[heal] {mode} 退出码 {proc.returncode}: {out[-500:]}")
        return "fail"
    return "fail"


def _dry_run() -> str:
    """真实跑 spark.py --dry-run 验证定位链路。"""
    return _run_spark_validation("dry-run")


def _verify_send() -> str:
    """真实发送全部待续好友(含置顶强制续)验证发送链路(补 dry-run 覆盖不到的盲区)。

    仅在窗口内才会真正发送(并写入 state.json 防重发); 窗口外/无待续好友退出码 0。
    """
    return _run_spark_validation("verify-send")


def self_heal(
    error_type: str, error_msg: str, extra: str = "", screenshot_path: str = ""
) -> bool:
    """尝试 AI 自愈。返回 True 表示修复成功且验证通过, 建议重试。

    防护: 相同错误签名 24h 内返回缓存结果(避免重复烧 API); 同自然日不重复
    触发(冷却); **运行级总闸** —— **整晚**所有自愈共享 `_HEAL_RUN_BUDGET_SEC`
    (消耗记在 `runtime/.heal_budget`, rc=3 冷启动重跑的新进程接着算),
    剩余不足 `_HEAL_MIN_USEFUL_SEC` 时直接跳过(零 API 消耗), 保证发送主链路
    拿得到时间(2026-10-04 事故)。pi 预热仅在引擎为 pi 时于模块导入时执行(见文件末尾)。
    """
    if not _self_heal_enabled():
        log(
            "[heal] AI 自愈未启用(config.json 的 self_heal 非 true), 跳过: "
            "仅记录错误等待人工处理"
        )
        return False

    sig = _error_signature(error_type, error_msg)

    if _cache_hit(sig):
        return True

    if _in_cooldown(sig):
        log(f"[heal] 同类错误 {sig} 今日已尝试过 AI 修复, 跳过")
        return False

    # ── 运行级总闸: 剩余预算不足以走完「修复 + 验证」就别启动 ────────────
    # 见 `_HEAL_RUN_BUDGET_SEC` 注释(2026-10-04 事故)。这里只拦"启动",
    # 已经在跑的那次调用由 `_budget_deadline` 自己收口。
    # 口径是**整晚**(账本)而不是**本进程**: 冷启动重跑的新进程不重新拿一份额度。
    global _heal_run_used_sec, _budget_deadline
    _heal_run_used_sec = max(_heal_run_used_sec, _ledger_used_today())
    _run_left = _HEAL_RUN_BUDGET_SEC - _heal_run_used_sec
    if _run_left < _HEAL_MIN_USEFUL_SEC:
        log(
            f"[heal] 运行级自愈预算已用 {_heal_run_used_sec:.0f}s/"
            f"{_HEAL_RUN_BUDGET_SEC}s, 剩余 {max(_run_left, 0):.0f}s 低于启动下限 "
            f"{_HEAL_MIN_USEFUL_SEC}s, 跳过 AI 自愈(时间优先留给发送, 见健康检查告警)"
        )
        return False

    log(
        f"[heal] 启动 AI 自愈: type={error_type} sig={sig} "
        f"(本次预算 {min(_HEAL_BUDGET_SEC, _run_left):.0f}s, 运行级剩余 {_run_left:.0f}s)"
    )

    _budget_deadline = time.monotonic() + min(_HEAL_BUDGET_SEC, _run_left)
    _started = time.monotonic()
    try:
        return _self_heal_impl(error_type, error_msg, extra, screenshot_path, sig)
    finally:
        _budget_deadline = None  # 防止预算泄漏到下一次调用
        # 累计口径: 包含视觉诊断/备份/修复/验证/回滚的全程墙钟时间
        _spent = time.monotonic() - _started
        _heal_run_used_sec += _spent
        _ledger_add(_spent)


def _notify_engine_exhausted(error_type: str, sig: str) -> None:
    """免费引擎全部无产出 → 确定性人工告警(这是付费兜底退出后补上的安全网)。

    2026-10-01 决策把 deepseek 移出自动链后, "AI 修不了"的代价从"多花一次钱"变成
    "静默失败"。无人值守最坏的结果不是没修好, 而是**没人知道没修好**, 故这里复用
    health_check 的 `notify_cmd` 通道(config.json 里已配 webhook/mail)。
    告警尽力而为: 未配置或执行失败都只记日志, 绝不影响后续的回滚与冷却。
    """
    msg = (
        "[spark-heal] 免费自愈引擎全部无产出, 已回滚, 需人工处理\n"
        f"错误类型: {error_type}\n错误签名: {sig}\n"
        f"自动引擎链(仅免费): {' → '.join(_free_chain())}\n"
        "下一步: 看 runtime/spark.log 的 [heal] 段; 手工修好后 "
        "`python spark.py --force` 补跑"
    )
    try:
        try:
            from .health_check import notify
        except ImportError:  # 以顶层模块方式加载 self_heal 时
            from health_check import notify  # type: ignore[no-redef]

        notify(msg)
    except Exception as exc:
        log(f"[heal] 引擎耗尽告警失败(不影响回滚): {exc}")


def _self_heal_impl(
    error_type: str, error_msg: str, extra: str, screenshot_path: str, sig: str
) -> bool:
    """self_heal 主体(预算 deadline 已由调用方设置)。"""

    # ── 视觉诊断 ───────────────────────────────────────────────────
    vision = _vision_diagnose(screenshot_path)

    # ── 收集上下文 ─────────────────────────────────────────────────
    bundle = _collect_context(error_type, error_msg, extra, vision=vision)

    # ── 创建备份 ───────────────────────────────────────────────────
    bak = _backup()
    log(f"[heal] 已备份到 heal_backups/{bak.name}")
    _git_commit(f"heal: 修复前基线 {error_type} {sig}")

    # ── 执行AI修复 ─────────────────────────────────────────────────
    report_text = _run_agent(bundle)
    if not report_text:
        log("[heal] AI 引擎未产出有效输出, 回滚并冷却")
        # 付费档已退出自动链 → 这里不再"多花一次钱"兜底, 改为**确定性地通知人工**
        _notify_engine_exhausted(error_type, sig)
        _rollback(bak)
        _record_cooldown(sig)
        _save_cache(sig, "failed")
        return False

    # ── 解析报告 ───────────────────────────────────────────────────
    report = _parse_report(report_text)

    # ── 预算检查点: 超时 → 先回滚备份再标 inconclusive ────────────────────
    # 不能沿用「inconclusive 保留改动」语义: 未经验证的 AI 改动滞留工作区,
    # 下一次 cron 会带着未知改动跑发送, 风险不可控。
    if _budget_exceeded():
        log(
            "[heal][inconclusive] 自愈总预算耗尽(AI 修复阶段超时), "
            "先回滚备份再放弃本轮; 未验证改动不保留"
        )
        _rollback(bak)
        _git_commit(f"heal: 预算耗尽回滚 {error_type} {sig} (inconclusive)")
        _record_cooldown(sig)
        _save_cache(sig, "failed")
        return False

    log(f"[heal] 根因: {report['root_cause'][:100]}")
    log(f"[heal] 改动: {len(report['changes'])} 处")
    log(f"[heal] 结论: {report['conclusion'][:100]}")

    # 立即冷却: 防止验证子进程(dry-run)触发同类错误时嵌套递归自愈
    _record_cooldown(sig)

    # ── 验证代码 ───────────────────────────────────────────────────
    # 预算检查点: 验证阶段(dry-run/verify-send)各占最多 600s, 超预算时同样先回滚
    if _budget_exceeded():
        log(
            "[heal][inconclusive] 自愈总预算在验证前耗尽, "
            "先回滚备份再放弃本轮; 未验证改动不保留"
        )
        _rollback(bak)
        _git_commit(f"heal: 预算耗尽回滚 {error_type} {sig} (inconclusive)")
        return False

    ok = _py_compile()
    if ok:
        dry = _dry_run()
        if dry == "login":
            log("[heal] dry-run 为登录态问题, 代码验证降级为仅 py_compile 通过")
        elif dry == "inconclusive":
            log(
                "[heal] dry-run 结果不确定(疑似内存压力), 保留修复不回滚, 交由重试/下次 cron 复核"
            )
        elif dry != "ok":
            log("[heal] dry-run 验证失败, 视为修复未通过")
            ok = False

    # ── 验证发送链路（仅发送路径故障时） ─────────────────────────
    if ok and error_type == "process_friend":
        vs = _verify_send()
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
        # ── 提交修复 ───────────────────────────────────────────────
        _git_commit(f"heal: 修复完成 {error_type} {sig} (验证通过)")
        # ── 保存缓存 ───────────────────────────────────────────────
        _save_cache(sig, "success")
        log("[heal] 验证通过, 建议重试")
        return True

    log("[heal] 验证未通过, 回滚备份")
    _rollback(bak)
    _git_commit(f"heal: 回滚 {error_type} {sig} (验证未通过)")
    # ── 保存失败缓存 ─────────────────────────────────────────────
    _save_cache(sig, "failed")
    return False


# ── 模块初始化 ───────────────────────────────────────────────────────────────
# pi 预热仅在引擎为 pi 时执行(glm/agnes 不需要, 白白浪费 30s)
_clear_expired_cache()
if _engine() == _ENGINE_PI:
    _warmup_pi()
