# AGENTS.md · douyin-spark

抖音自动续火花：每天 00:00（cron 调 `run_cron.sh`）用 playwright + chromium 给「有火花且需续」好友发"续火花"。**表情面板关闭=发送成功**（`src/sender.py` 的 `send_sticker` 判定，勿改）。**置顶好友不受状态检测影响、一律强制续**（防误判断火花）。

生产跑在 OrangePi Zero 3（1.5G 内存，占用须 ≤1G）；本机 WSL 是调试环境。**本仓库是 git repo**（2026-08-15 起，`self_heal.py` 自愈前后自动 commit 兜底），破坏性操作仍先备份。

## 关键文档

| 文件 | 用途 |
|---|---|
| `docs/operations.md` | config.json、登录管理、FAQ |
| `docs/deployment.md` | 板子部署、cron、内存优化、板子操作约定 |
| `docs/self-heal.md` | 自愈机制（运行时自愈 + AI 修复 + 保底重跑） |
| `WORKLOG.md` | 会话时间线、事故复盘（跨会话先读） |
| `.pi/maintainer.md` | pi 修复 agent 硬性约束（含 `XX` 后缀铁律） |

## 命令（一律用 `.venv/bin/python`）

```bash
# 测试/校验
.venv/bin/python -m unittest discover -s tests -v   # 全量单测（数量以末行 `Ran N tests` 为准，别信文档里写死的数字）
ruff check .                                        # lint（配置见 ruff.toml，豁免项有注释）
.venv/bin/python -m py_compile <file>               # 编译校验（自愈验证门禁用）
.venv/bin/python tools/wlog.py check                # 记档对账（按天）：有状态类改动未记 WORKLOG 则退出 1
.venv/bin/python tools/wlog.py check --strict --after 008676d  # 逐 commit 对账，只认守卫装好之后
.venv/bin/python tools/wlog.py new --date YYYY-MM-DD --subject "会话 Nb（补记：…）" --text-file /tmp/n.txt  # 整天漏档补记
.venv/bin/python src/health_check.py --quiet       # 健康检查：当日日志+state 校验，失败退出 1

# 运行
.venv/bin/python spark.py --dry-run   # 演练：定位链路、不真正发送
.venv/bin/python spark.py --force     # 强制：忽略发送窗口+今日幂等
.venv/bin/python spark.py --no-jitter # 跳过 ±5min 抖动
.venv/bin/python spark.py --verify-send  # 发送链路门禁：窗口内对全部待续好友逐一真实发送并确认（自愈验证用）
.venv/bin/python login.py --password  # 用 .env 账号密码登录(自动重登入口, 可带 --storage)
```

> 运行 `spark.py` 会真实启动浏览器访问抖音。自愈流程中验证门禁 = `py_compile` + `spark.py --dry-run`（发现链路）+ 发送路径故障时额外 `--verify-send`（发送链路），由 `self_heal.py` 外层执行。所有运行时生成物在 `runtime/`。**时间口径=机器本地时**：窗口/state 日期/健康检查均按本地时判定（板子时区 Asia/Shanghai，cron 00:00 本地命中窗口 23:30-00:30；曾误用 UTC 已改回，勿再引入）。

## spark.py 退出码（勿改语义）

| 码 | 含义 |
|---|---|
| 0 | 成功 / 无待续好友 / 窗口外 |
| 1 | 一般异常 |
| 2 | 未登录（提示走 `login.py --password`） |
| 3 | 自愈成功但本进程重试仍失败 → `run_cron.sh` 冷却 180s 冷启动重跑 ≤3 次 |
| 4 | 未获得 PID 互斥锁（另一实例持锁）→ 本次跳过；**不得当成功**（2026-10-01 新增：原先裸 return 得 rc=0，锁被挂死实例长期持有时 cron 天天"成功"、静默断火）。`run_cron.sh` 对 4 不重试；子进程被 `timeout` 杀掉是 124（2026-10-04 前是 45m——两账号串行实测需 ~60 分钟，45 分钟在**无故障的正常夜里**都不够，已放宽并据此把健康检查 cron 推迟到 01:45）。**整晚有硬截止 `_HARD_STOP_MIN=95`（01:35）**：距它不足 20 分钟就不再起新一轮，每轮 timeout 按剩余时间收窄——00:00 起的第一轮仍是完整 90m，被收窄的只是"已经烧过一轮"的晚上。没有这条的话，rc=3 的重跑会跑到 01:53，而 health_check 有一条"主任务还在跑就不判定、直接退 0"的豁免 → **那一晚谁都没判过**（2026-10-04 评审 P1） |

## 核心模块

- `spark.py`：精简入口，仅转调 `src/scheduler.run()`（`src/scheduler.py` 才是主流程）。两阶段（发现→发送）、窗口校验（`send_window` 23:30–00:30 跨天，只约束开始时刻）、±5min jitter、逐好友发送（默认复用同一浏览器实例省冷启动：`browser_reuse` 默认 true，每处理完一个好友按 `browser_recycle_mem_mb`(默认 300MB) 查 `MemAvailable`，低于阈值才回收实例、下个好友冷启动重建；故障时丢弃重建；设 `browser_reuse:false` 回到每好友独立实例）；**失败好友全部结束后换新会话补扫一轮**；`--verify-send` 对全部待续好友逐一真实发送，全过才门禁通过。`_HEALABLE_ERRORS` = 瞬时故障，先免费重启浏览器重试，再 AI 自愈；**发送阶段渲染挂死（`wait_chat_list` 超时且 `page_render_state`=blank）抛 `RenderHangDetected` → 重开会话重试一次，不烧 AI**（与发现阶段 `_discover_with_hang_retry` 同口径；2026-10-01 事故：好友在 150s 空页上硬撑，必然「未找到表情按钮」→静默失败，再白烧一轮自愈）；**发送静默失败也会补一次自愈**（`_heal_after_send_failure`）——`confirm_send` 返回 fail 而非抛异常，落在 except 白名单之外的盲区，抖音改版若造成"点了没发出去"，此前 AI 永不介入；同日冷却限一次，不重复烧 API。
- `src/spark_status.py`：`discover_friends_with_spark` 三策略降级（CSS class / 文字特征 / 图标扫描）。全部未命中抛 `SparkDiscoveryError` → 触发自愈。**抖音改版需改这里的选择器**。（2026-10-01 从根迁入 `src/`）
- `src/` 分包：`discovery.py`=发现编排（调 spark_status，置顶 `isPinned` 强制续、`active` 跳过、`need` 待发）；`sender.py`=点击/发送/确认（`click_friend` 三策略 + reload 重试）；`session.py`=会话生命周期+登录保障+内存控制（未登录 `sys.exit(2)`）；`config.py`=配置/state/窗口判定/.env；`finder.py`=选择器工具；`debug.py`=截图 dump（`runtime/heal_screenshots/`）；`login.py`=登录逻辑（根 `login.py` 仅 CLI 壳）；`self_heal.py`=AI 自愈引擎（从根迁入，2026-10-01）；`spark_status.py`=火花状态发现（从根迁入，2026-10-01）；`health_check.py`=健康检查（从根迁入，2026-10-01）。
- `login.py`：**根文件为 CLI 薄壳**（`python login.py --password/--manual`，re-export 兼容 `import login`）；**登录逻辑实现在 `src/login.py`**（登录态存取 `runtime/storage.json`、`auto_login` 密码重登、失败退避写 `runtime/login_state.json`）。2026-09-30 下沉以消除「根 `login` ↔ `src.session`」双向交叉依赖，依赖方向改为「入口(根) → 包(src) → 根叶模块(logutil/self_heal/spark_status)」。
- `src/self_heal.py`（2026-10-01 从根迁入 `src/`）：**AI 修复引擎由 `config.json` 的 `self_heal_engine` 选择；当前部署配 `"glm"` + `self_heal: true`（2026-09-30 核实板子 `config.json` 实际值，免费）**。**付费档已退出自动链（2026-10-01 决策，用户原话「付费档没必要使用了，我觉得。多点时间、重试之类的吧」）**：`_PAID_ENGINES` 恒空，`_free_chain()` 只在 `{glm, agnes}` 之间回落，config 写 `pi` 也一律从免费引擎起步；`_run_pi`（DeepSeek 付费实现）保留但只有人工显式调用才走到。**"免费全挂"的替代安全网**＝**运行级总闸 `_HEAL_RUN_BUDGET_SEC=1200s`（**整晚**共享一份，消耗记在 `runtime/.heal_budget`（按自然日），rc=3 冷启动重跑的新进程**接着算**而不是重新拿一份额度；剩余 < `_HEAL_MIN_USEFUL_SEC`(=验证预留 660 + 修复地板 180 = 840s) 时直接跳过、零 API 消耗，时间优先留给发送——2026-10-04 事故根因：老口径每次调用各享 1200s、一晚叠加 5 次烧 16 分钟，把外圈 timeout 吃穿 → 账号 13800000002 发到第 4/8 被杀、后 5 人漏发；而"进程内共享"仍不够，因为重跑是新进程、计数会归零）** + 单次预算 `_HEAL_BUDGET_SEC=1200s` + 分段预留（验证预留 = 2×`_PER_CALL_BUDGET_SEC(300)` + 60 = 660s，修复阶段实得 540s）+ `_GLM_MAX_ATTEMPTS=7` 指数退避重试 + **连续限流 2 次即让位**（`_GLM_THROTTLE_BAIL_HITS`，不再原地硬等重演 2026-09-30 的 35 分钟 429 空转）+ 整链跑空后休息 45s **复跑一轮**（`_AGENT_ROUNDS=2`）+ 两轮全空时经 `_notify_engine_exhausted` 复用 `health_check.notify_cmd` **确定性告警**。免费引擎：`"glm"` 智谱（`--provider glm --model glm-4.7-flash --thinking max`；`glm-4.5-flash` 官方下线日 2026-01-30 早已过期，仅作末次兼容"救命兵"，故 `_GLM_MODEL`=4.7 / `_GLM_FALLBACK_MODEL`=4.5）、`"agnes"` AGNES（并发上限 2，`_run_agnes_parallel(max_workers=2)`）。**思考口径（2026-09-26 复核官方文档，勿再改回 minimal）**：GLM-4.7 系**强制思考**且无档位可调，靠 `~/.pi/agent/models.json` 的 `samplingParams:{"thinking":{"type":"enabled"}}` 下发（pi 的 `--thinking` 只是语义声明），思考与 content 共用 `maxTokens`，该值必须够大否则 content 空串；视觉请求例外，发 `thinking:{"type":"disabled"}`。引擎选择：`"self_heal_engine"` ∈ {`glm`(**当前部署**), `agnes`, `pi`(付费、不入链)}，无配置兜底 GLM。开关优先级：env `SPARK_SELF_HEAL=1/0` > `config.json` `self_heal` > 默认（免费引擎开、付费引擎关）；**免费引擎不可用时只跳过错、绝不回落付费引擎**（这条现在是代码事实，此前文档与链尾的 `*_PAID_ENGINES` 相矛盾）。**视觉诊断**：唯一路径 = 免费 `glm-4.6v-flash`（裸 HTTP），deepseek 付费视觉分支 2026-10-01 已删（曾让 agnes 引擎下的"免费自愈"暗中扣费）。`_collect_context` 脱敏，不读 `.env`/`storage.json`/`state.json`；验证门禁（py_compile + dry-run，发送路径故障时 `--verify-send`）须通过**日志正向证据复核**（dry-run 须「待发送≥1」、verify-send 须「发送成功」，仅退出码 0 不算，防选择器退化白过门禁），**且验证子进程必须带 `SPARK_SKIP_PID_LOCK=1`**——自愈跑在已持 PID 锁的主进程内，子进程照常争锁会看到父 PID 存活而裸 return（rc=0 无证据→`noevidence`→每次 AI 修复都被误回滚，2026-10-01 评审 P0-1）；**也必须带 `SPARK_LOG_FILE=runtime/heal_verify.log`**——验证子进程是正常入口（`python spark.py --dry-run`），`_under_test()` 为 False，它会用真实调度代码往**生产** `spark.log` 写 `==== 账号 X 完成: 发送 N / 失败 M ====`，足以把"今晚真漏发"的账号判成健康（正向证据取子进程 stdout/stderr，与落盘文件无关，改道不伤门禁；2026-10-04 评审）；**仅 `fail`/`noevidence` 回滚**，OOM→`inconclusive` 不回滚；同错误签名每自然日冷却 1 次；**自愈前后自动 git commit**（非 git 仓库静默降级）。**前置（GLM 路径，各机都要）**：① pi 须在 PATH（板子 `/usr/local/bin/pi`，cron 下靠 `run_cron.sh` 的 `export PATH="/usr/local/bin:$PATH"`）；② `~/.pi/agent/models.json` 内有 `glm` provider（三模型：`glm-4.5-flash`/`glm-4.7-flash`/`glm-4.6v-flash`，`apiKey: "$ZHIPU_API_KEY"`）；③ `~/.pi/agent/auth.json` 内有 `glm` 的 api_key（或环境变量 `ZHIPU_API_KEY`）——**注意 cron 以 `orangepi` 身份跑，故板子上是 `/home/orangepi/.pi/agent/` 而非 `/root/.pi/agent/`**。**并发上限 2**（第 3 个起 429/1302/1305）。**`glm` provider 配置在 `~/.pi/agent/models.json`（agent 目录），不是项目 `.pi/models.json`** —— pi 只读 agent 目录那份；项目 `.pi/models.json` 仅作 canonical 源供部署参考。
- `src/health_check.py`（2026-10-01 从根迁入 `src/`）：健康检查（state 日期=今天 + spark.log 当日**逐账号**收尾）；失败执行 `config.json` 的 `notify_cmd`（摘要走环境变量 `HEALTH_FAIL_MSG`）、退出码 1。**刻意不写 spark.log**（防自证循环）。**逐账号口径（2026-10-04 事故）**：老口径只统计"出现过 `完成:` 行"的账号，账号 A 正常收尾就足以让整轮判健康 → 账号 B 被 timeout 杀在半路（5 人漏发）仍无告警；现按 `config.accounts` 逐个点名，缺收尾行／被跳过（登录态失效）都判失败。**运行中不判定**：`runtime/.spark.pid` 指向活的 `spark.py` 进程时直接退出 0 且**不改** `.health_failed`（判定过早=假告警=告警疲劳；陈旧锁/PID 复用不算运行中）。**cmdline 判据必须写 `spark.py` 而不是裸 `spark`**：项目路径本身就是 `/opt/douyin-spark`，一个残留的自愈子代理或任何带该路径的进程都会命中裸词 → "还在跑"→ 退 0 → 整晚没人判定，后果与静默断火相同（2026-10-04 评审）。**这条豁免的前提是 `run_cron.sh` 的硬截止**（见上面的 `_HARD_STOP_MIN`），否则"还在跑"会变成一条长期免判定通道。
- `logutil.py`：`log()` 统一日志（控制台 + `runtime/spark.log` 持久句柄），勿各模块另写。**src 包一律 `from logutil import log` 绝对导入根实现**（9/27 曾出现 `src/logutil.py` 整份副本、后又收敛为转发垫片 → 日志分裂到 `src/runtime/`、health_check 成功夜恒误报；2026-09-30 统一导入风格后 `src/logutil.py`、`src/self_heal.py` 两块垫片**已删**，勿再放副本/垫片）。**单测入口日志隔离（2026-10-04 事故）**：`python -m unittest` / `python tests/test_x.py` 下 `LOG_FILE` 自动改写 `runtime/spark.test.log`（`SPARK_LOG_FILE` 可显式覆盖）——单测跑的是真实调度代码，写进生产 `spark.log` 就会注入伪造的 `==== 账号 X 完成:` 行顶掉真实告警（板子上实测一晚 42 条）。子进程（`python -c` 等探测不到的入口）须显式传 `SPARK_LOG_FILE`。
- `run_cron.sh`：cron 入口。**stdout 重定向到 `> /dev/null`**（logutil 已写 runtime/spark.log，勿双写）。

## 必知约定与坑

- **多账户**：`config.json` 的 `accounts` 字段为账号列表，每个账号含 `name`/`account`/`password`/`storage_file`/`state_file`。`storage_file` 和 `state_file` 可自定义，否则按 `{name}` 派生。账号凭据从 config.json 的 account dict 读取；**`auto_login` 不回退 `.env`**（多账号下回退即跨账号误登，2026-09-24 事故，2026-10 移除；仅人工 `--password` 登录命令在无参时才读 `.env`）。`auto_login` 将登录态保存到对应 `storage_file`。**调度放行判据 `has_login_state`**：配置了凭据或 storage 含未过期 douyin.com cookie 之一即处理，两者皆无则跳过该账号。**新账号需先获取有效登录态**（`python login.py --password --storage runtime/storage_{name}.json`）。
- **配置**：`config.json` 的 `friends` 字段已废弃，好友固定自动发现（`engine` 固定 `chromium`）；不写死好友昵称/手机号等隐私，凭据只放 `.env`（须 `chmod 600`）。
- **`.pi/maintainer.md` 铁律**：含字面量 `XX` 后缀的选择器（如 `conversationConversationItemwrapperXX`）一律无条件删除 `XX` 恢复原类名，是唯一正确的最小修复，禁止借机新增策略/JS/兜底逻辑。pi 只 py_compile 自证，权威验证由外层跑。
- **状态文件**（`runtime/`，gitignored，勿改勿复述）：`storage.json`=登录态、`state.json`=幂等（date+sent 昵称）、`state.json` 日期不匹配则重置当天空列表；`login_state.json`=自动重登退避；`.health_failed`=健康检查失败标记；`.heal_budget`=**整晚**共享的自愈预算账本（`{day, used_sec}`；**它是实时累加账本，不是历史**——当天任何一次真修复都会写它，**据它判断"昨晚没触发自愈"是错的**）；`.heal_budget.test`=同一账本在**单测入口**下的隔离副本（`_under_test()` 分流，勿删——测试写进生产账本等于每晚给次日的自愈扣真实预算，2026-10-05 实测泄漏过一次）；`heal_verify.log`=自愈验证子进程的日志（**故意与 spark.log 分开**，防伪造完成行）。
- **时间口径**：全部按**机器本地时**判定（板子 Asia/Shanghai，cron 00:00 = 北京 00:00 命中窗口 23:30-00:30）；2026-08-15 曾误用 UTC（cron 北京 00:00=UTC 16:00 永远不在 UTC 窗口→静默不发送）已改回本地时，勿再引入时区；改时机配置过「四方一致」。
- **cron 陷阱**：`run_cron.sh` 的 shell 逻辑承载了 cron 对 `%` 的解析规避；部署后必须 `chmod +x` 且属主 `orangepi:orangepi`（scp/覆盖会丢 x 位→cron 静默 Permission denied，无日志）。
- **启动时机**：`send_window` 必须包住 cron 00:00 时刻；改运行时机配置要过「四方一致」（配置×代码×cron×文档）。
- **板子操作**：`ssh orangepi "<命令>"` + `scp`——本机（Ubuntu WSL）`~/.ssh/config` 已配免密直连（Host orangepi，user@192.168.1.100，ControlPersist 复用）。需以 orangepi 身份写文件用 `runuser` 或事后 `chown`（root 无需 sudo）。板子 Python 3.11 vs 本机 3.14，版本相关改动需板子真机复验。**同步（本机 = 唯一正源，板子单向镜像）**：本机 commit 后 `git bundle create /tmp/spark-mirror.bundle --all && scp /tmp/spark-mirror.bundle orangepi:/tmp/` → 板子 `git -C /opt/douyin-spark fetch -q /tmp/spark-mirror.bundle "refs/heads/main:refs/remotes/localsrc/main" && git -C /opt/douyin-spark merge --ff-only refs/remotes/localsrc/main` → `ssh orangepi "chown -R orangepi:orangepi /opt/douyin-spark"`（cron 以 orangepi 跑，root 属主会挡住自愈改文件）。小改单文件也可直接 `scp <file> orangepi:/opt/douyin-spark/` 后同样 chown。板子离线时（ssh 超时）等板子上线后再同步。
- **记档纪律（会话 32 立，机制而非自觉）**：动了**状态类文件**（`src/*.py`、根级 `.py`、`requirements.txt`、`config*.json`、`run_cron.sh`、`logrotate.conf`、`ruff.toml`）就必须在**同一轮**记 WORKLOG——`git commit` 后立刻 `.venv/bin/python tools/wlog.py add --session N --text "…"`。该工具做锚点唯一性校验 + 原子写，**禁止手搓 `text.replace()` 追加**（曾把相邻历史条目的尾句整段覆盖）。整天漏档（`check` 报某天零条目）用 `tools/wlog.py new --date 该天 --subject "会话 Nb（补记：…）" --text-file …` 补一条、自动落到该日位置，条目里写清「按 diff 补记」并把当天 sha 列进去——补记走工具，正源永不手改。收尾前 `tools/wlog.py check` 须退出 0（1=有欠账，2=被拒/未配置）；`--strict` 逐 commit 判，须配 `--after <守卫装好那笔提交>` 用（基线之前的旧账不是它的 claim），且同提交自带 WORKLOG 改动不算欠账（理想姿势）。动机查不真就 `tools/wlog.py stub` 留一行待补欠债，**不许编动机**。归因前先查 `%an/%cn` 与会话记录，别把改动推到别的 harness 头上。跨项目版本已做成 user-scoped skill `ai-project-memory-audit`（自带通用 `scripts/wlog.py`）——换项目用它审计+加固；**不用 git 钩子**（`.git/hooks` 不进仓库、跟着人走不了，且钩子会挡住无人值守的自愈提交）。

## 维护环境（pi）

项目现由 **pi** 单环境维护；WORKLOG 历史条目里的 deepseek harness / ssh-mcp 均已弃用（见 WORKLOG「已弃用」）。

| 操作 | 做法 |
|---|---|
| 板子执行命令 / 传文件 | `ssh orangepi "<命令>"`、`scp`（`~/.ssh/config` 免密直连；同步方式见上「板子操作」） |
| 代码审查（完成前五问④） | 派 subagent 审查代理（给完整自包含 prompt），如会话 11b |
| 测试 / lint / 运行 | `.venv/bin/python ...`、`.venv/bin/ruff check .`（ruff 版本见 `requirements.txt`，已锁） |
| 日志记录 | **同轮**追加时间线条目：`.venv/bin/python tools/wlog.py add --session N --text "…"`（整天漏档 `new --date/--subject`，对账 `check`，补欠债 `stub`）；勿手搓字符串替换 |
| 自愈 | `src/self_heal.py` 子进程调 **pi CLI 作驱动**，大脑模型由 `config.json` 的 `"self_heal_engine"` 选（**本部署 `glm`（智谱免费）**，可切 `agnes`；`pi`=deepseek 付费，2026-10-01 起不入自动链）。`SPARK_SELF_HEAL`/`self_heal` 可覆盖开关。自愈验证子进程自动带 `SPARK_SKIP_PID_LOCK=1`（人工在持锁期间跑验证时也手动export） |

原则：**约定单一定义（板子免密直连、审查过门禁、时间口径北京时等），落地按环境选择工具**；WORKLOG 历史条目记录的是当时环境，操作提示以本表为准。

## 破坏性操作前必备份

```bash
cp -r ~/projects/douyin-spark /tmp/spark-config-backup-$(date +%s)
ls -dt /tmp/spark-config-backup-* | tail -n +6 | xargs rm -rf
```

## 完成前五问（声称完成/请求部署前必过）

1. **配置/时机**：四方一致（配置×代码×cron×文档）？时机命中？
2. **逆场景**：什么场景会绕过验证或门禁（如网络 TimeoutError 不进重试链 / 验证子进程触发同签名递归自愈 / 先重改后重试顺序错）？
3. **文档**：需同步？是否与实现矛盾？
4. **审查门槛**：>30 行 / 配置联动 / 关键路径 → 派 subagent 审查代理（给完整自包含 prompt），重点查「配置-代码联动」「逆场景绕过」盲区。
5. **记档**：本轮动过状态类文件吗？已在同一轮落 WORKLOG 动机+结论？`tools/wlog.py check` 退出 0？（漏记的根因永远是「留到以后再写」）

## 本机（WSL）不做生产监控

板子才是生产：本机无 cron，`runtime/state.json` 日期不会自动跟当天 → 在本机手动跑 `src/health_check.py` 会判 FAIL 并**真实执行 notify_cmd 推送告警**。健康检查只在板子跑；本机调试用 `--dry-run`/单测，勿在本机跑 `src/health_check.py`。

**小改动（≤30 行、行为零变化）可逐项声明「不涉及①/②/③/④」替代；但⑤记档不适用此豁免——动了状态类文件就必须同轮记档。涉及五项任一必须显式给结论。**

## 常见故障速查

| 现象 | 排查方向 |
|---|---|
| 找不到好友 | `click_friend`（src/sender.py）三策略 + reload 重试仍失败 → 入 failure 列表，末尾补扫仍败则跳过 |
| 火花状态误判 | `spark_status.py` 三策略选择器失效 → 触发自愈或手动改选择器 |
| 滑块验证 | 密码自动登录触发 → 记录 `last_fail` 退避 1 小时，次日再试 |
| 内存不足 | 检查 swap/zram；确认 chromium headless + 禁 GPU；缩小 viewport |
| 登录失效当天 | `auto_login` 失败记录 `login_state.json`，当日不再重试 |
| cron 无日志 | `test -x run_cron.sh` 校验可执行；`chown -R orangepi:orangepi` |
| 板子断网 | YT8531 PHY 缺陷 → 固定 100M (`nmcli 802-3-ethernet.speed 100`)；无线强制 5G |

## 环境差异

| 项 | 本机 (WSL) | 板子 |
|---|---|---|
| Python | 3.14 | 3.11 |
| 内存 | 充足 | 1.5G（≤1G 占用） |
| 操作方式 | 直接运行 | ssh 插件/`ssh orangepi` 免密 / scp 回退 sshpass |
| 真机验证 | .venv/bin/python | 需板子真机复验版本相关改动 |