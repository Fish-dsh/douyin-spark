# 自愈机制（无人值守）

程序出错时自动尝试修复，全程无需人工。两层配合：

1. **运行时自愈（进程内，无 AI）**：浏览器崩溃自动重启会话重试、登录失效自动重登、页面加载失败重载（`spark.py` 内部）。
2. **AI 修复（`self_heal.py` + opencode CLI，默认免费）**：运行时自愈仍失败时，在项目根目录调 **opencode 官方 CLI**（`opencode run --auto --model opencode/big-pickle`，`--dir <项目根>`）修复代码。**2026-09-23 变更**：Zen 匿名免费层已收紧为「只允许 OpenCode 本体调用」——任何伪装 UA/头/ULID 的第三方调用均返回 `403 FreeTierError`（旧「按 User-Agent 放行」的 429 规避手段失效），但 **opencode 官方 CLI 本体仍免费**，故改为直接调它。**付费备选（默认不用）**：`config.json` 显式 `"self_heal_engine": "pi"` 时改用 pi 接 **deepseek**（provider `deepseek`，模型 `deepseek-flash`，`--thinking high`），需各机 `~/.pi/agent/auth.json` 里有 `deepseek` 的 `api_key`（或环境变量 `DEEPSEEK_API_KEY`）；凭据不入仓库。**开关（2026-09-25 新增）**：优先级 env `SPARK_SELF_HEAL=1/0` > `config.json` 的 `self_heal` > 默认（**免费引擎=开、付费引擎=关**，兼顾无人值守与不意外扣费）；关闭时只记日志、等人工处理（第 1 层运行时自愈与第 3 层保底重跑不受影响）。**前置**：`opencode` 须在 PATH；opencode 不可用（未装/不可执行）时只跳过、**不回落付费引擎**。

## 流程

- **触发场景**：`process_friend` 关键异常（超时/连接/EPIPE/Target closed）——先免费重启浏览器重试一次，仍失败才 AI 修；火花发现三策略全部未命中（疑似抖音改版选择器失效，抛 `SparkDiscoveryError`）。
- **流程**：**备份** → **git 提交修复前基线**（2026-08-15 起，项目已是 git 仓库，自愈前后自动 commit；非 git 仓库静默降级）→ pi 无头修复（`pi -p --append-system-prompt .pi/maintainer.md`）→ 立即冷却（防验证子进程嵌套递归）→ **权威验证**（`py_compile` 全量 + `spark.py --dry-run` 真实执行，并对本次运行日志做**正向证据复核**；发送路径故障时额外 `spark.py --verify-send` 真实发送**全部待续好友**（含置顶强制续）验证**发送链路**，成功会写 `state.json` 防主流程重发）→ 通过则 git 提交修复结果并重试；失败自动重试一次排除瞬时抖动，仍失败则回滚备份并 git 提交回滚结果；若失败疑似内存压力导致（验证子进程 OOM/浏览器崩溃），**保留修复不回滚**（交由重试/次日 cron 复核）。
- **视觉诊断**：触发自愈时 `_dump_page` 先保存页面截图到 `runtime/heal_screenshots/`，`self_heal` 调多模态模型判断页面结构/选择器失效根因，结论并入故障报告给 AI 参考。默认用 opencode 免费多模态 `opencode/mimo-v2.6-flash-free`（`opencode run --auto --model ... "<提示词>" -f <png>`；**注意 message 位置参数必须放在 `-f` 之前**，否则被 `-f`(array) 吞掉报 `File not found`）；仅 `self_heal_engine: "pi"` 时走 deepseek `deepseek-flash` HTTP（key 取 `~/.pi/agent/auth.json` 或 `DEEPSEEK_API_KEY`）。无 key/调用失败/超时/截图不可用一律降级为纯文本上下文，不阻塞自愈。
- **验证**：由 `self_heal.py` 本地执行，不信任 AI 自证；**仅退出码 0 不算通过**——`dry-run` 还须本次日志出现「待发送 N≥1」（防选择器退化静默发现 0 好友白过门禁），`verify-send` 还须出现「发送成功」（防发送链路退化）；验证因登录态失效（非代码问题）时降级为仅 py_compile（`--verify-send` 同规则）。
- **已知边界（2026-09-06 审查记录，暂不处理，功能可能后续再做）**：① 多账号下 `--verify-send` 只覆盖 `accounts[0]`（首个账号后退出），故障落在其他账号时日志证据可能"代过门禁"或误回滚——现生产单账号、多账号暂停，启用前需先处理；② 窗口外 `--verify-send` 退出码 0 且无证据 → 判 `noevidence` 会回滚本有效的修复——自愈只在窗口内 cron 触发，属理论边界。
- **冷却**：同一错误签名每自然日最多修复 1 次，防死循环；失败当日不再重试。
- **常驻性**：AI 引擎不常驻内存，仅在故障时拉起（默认拉起 `opencode` CLI；它是 npm 包 `opencode-ai`，本机 `npm i -g opencode-ai`，板子装在 `/opt/opencode` 并软链 `/usr/local/bin/opencode`）。
- **安全**：故障报告与 AI 输出均不含 `.env` / `runtime/storage.json` / `runtime/state.json` 内容（脱敏）。
- **保底重跑**：自愈成功后进程内 reload/冷开重试仍失败时，`spark.py` 返回退出码 3，`run_cron.sh` 冷却 180s 后**冷启动重跑**（最多 3 次）——新进程选择器已修复，直接续上火花，避免「修复成功但当天发不出」。

## 已知局限（无人值守下接受）

- pi 修复耗时波动大（数分钟～600s 超时）。
- free 模型对「最小修改」遵从不稳定，可能做过度修改（如新增兜底策略），但只要通过验证门禁即视为修复成功。
- 免费模式依赖 `opencode` 与 Zen 在线；付费模式（`self_heal_engine: "pi"`）依赖 deepseek 网关与 pi。引擎不可用（`OSError`：未安装/不可执行/调用超时）时**跳过自愈且不回落付费引擎**；**cron 环境须能解析 `opencode`**（`run_cron.sh` 已显式 `export PATH="/usr/local/bin:$PATH"`，否则 cron 默认 PATH 只有 `/usr/bin:/bin` → `FileNotFoundError`）。

## 设计文档

架构决策、组件拆分、验证门禁三态等历史设计见 `docs/decisions/2026-08-09-self-heal-pi-design.md`；pi 的提示词约束见 `.pi/maintainer.md`。
