# AGENTS.md · douyin-spark

抖音自动续火花：每天 00:00（cron 调 `run_cron.sh`）用 rustwright（Playwright 兼容的 Rust 实现，requirements 已弃 playwright）+ chromium 给「有火花且需续」好友发"续火花"。**表情面板关闭=发送成功**（`src/sender.py` 的 `send_sticker` 判定，勿改）。**置顶好友不受状态检测影响、一律强制续**（防误判断火花）。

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
.venv/bin/python -m unittest discover -s tests -v   # 全量单测（170 项，已验证）
ruff check .                                        # lint（配置见 ruff.toml，豁免项有注释）
.venv/bin/python -m py_compile <file>               # 编译校验（自愈验证门禁用）
.venv/bin/python health_check.py --quiet            # 健康检查：当日日志+state 校验，失败退出 1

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

## 核心模块

- `spark.py`：精简入口，仅转调 `src/scheduler.run()`（`src/scheduler.py` 才是主流程）。两阶段（发现→发送）、窗口校验（`send_window` 23:30–00:30 跨天，只约束开始时刻）、±5min jitter、逐好友发送（默认每好友独立浏览器实例防 OOM；`browser_reuse:true` 时共享浏览器省冷启动，故障时丢弃重建）；**失败好友全部结束后换新会话补扫一轮**；`--verify-send` 对全部待续好友逐一真实发送，全过才门禁通过。`_HEALABLE_ERRORS` = 瞬时故障，先免费重启浏览器重试，再 AI 自愈。
- `spark_status.py`：`discover_friends_with_spark` 三策略降级（CSS class / 文字特征 / 图标扫描）。全部未命中抛 `SparkDiscoveryError` → 触发自愈。**抖音改版需改这里的选择器**。
- `src/` 分包：`discovery.py`=发现编排（调 spark_status，置顶 `isPinned` 强制续、`active` 跳过、`need` 待发）；`sender.py`=点击/发送/确认（`click_friend` 三策略 + reload 重试）；`session.py`=会话生命周期+登录保障+内存控制（未登录 `sys.exit(2)`）；`config.py`=配置/state/窗口判定/.env；`finder.py`=选择器工具；`debug.py`=截图 dump（`runtime/heal_screenshots/`）。
- `login.py`：登录态存取（`runtime/storage.json`）、`auto_login` 密码重登、失败退避写 `runtime/login_state.json`。
- `self_heal.py`：pi + opencode-fix 插件（`pi-opencode-native`，provider=`opencode-fix`，模型 `big-pickle`，`--thinking high`）修复代码；视觉诊断 mimo 直连 zen 也带 opencode UA（**zen 按 User-Agent 放行免费模型，非 opencode UA 一律 429**）；`_collect_context` 脱敏，不读 `.env`/`storage.json`/`state.json`；验证门禁（py_compile + dry-run，发送路径故障时 `--verify-send`）须通过**日志正向证据复核**（dry-run 须「待发送≥1」、verify-send 须「发送成功」，仅退出码 0 不算，防选择器退化白过门禁）**仅 `fail`/`noevidence` 回滚**，OOM→`inconclusive` 不回滚；同错误签名每自然日冷却 1 次；**自愈前后自动 git commit**（非 git 仓库静默降级）。板子部署过 `pi install npm:pi-opencode-native`（root 用户，`~/.pi/agent/settings.json` 的 `packages`）。
- `health_check.py`：健康检查（state 日期=今天 + spark.log 当日有收尾记录）；失败执行 `config.json` 的 `notify_cmd`（摘要走环境变量 `HEALTH_FAIL_MSG`）、退出码 1。**刻意不写 spark.log**（防自证循环）。
- `logutil.py`：`log()` 统一日志（控制台 + `runtime/spark.log` 持久句柄），勿各模块另写。
- `run_cron.sh`：cron 入口。**stdout 重定向到 `> /dev/null`**（logutil 已写 runtime/spark.log，勿双写）。

## 必知约定与坑

- **多账户**：`config.json` 的 `accounts` 字段为账号列表，每个账号含 `name`/`account`/`password`/`storage_file`/`state_file`。`storage_file` 和 `state_file` 可自定义，否则按 `{name}` 派生。账号凭据优先从 config.json 的 account dict 读取，回退到 `.env`。`auto_login` 将登录态保存到对应 `storage_file`。**调度放行判据 `has_login_state`**：配置了凭据或 storage 含未过期 douyin.com cookie 之一即处理，两者皆无则跳过该账号。**新账号需先获取有效登录态**（`python login.py --password --storage runtime/storage_{name}.json`）。
- **配置**：`config.json` 的 `friends` 字段已废弃，好友固定自动发现（`engine` 固定 `chromium`）；不写死好友昵称/手机号等隐私，凭据只放 `.env`（须 `chmod 600`）。
- **`.pi/maintainer.md` 铁律**：含字面量 `XX` 后缀的选择器（如 `conversationConversationItemwrapperXX`）一律无条件删除 `XX` 恢复原类名，是唯一正确的最小修复，禁止借机新增策略/JS/兜底逻辑。pi 只 py_compile 自证，权威验证由外层跑。
- **状态文件**（`runtime/`，gitignored，勿改勿复述）：`storage.json`=登录态、`state.json`=幂等（date+sent 昵称）、`state.json` 日期不匹配则重置当天空列表；`login_state.json`=自动重登退避；`.health_failed`=健康检查失败标记。
- **时间口径**：全部按**机器本地时**判定（板子 Asia/Shanghai，cron 00:00 = 北京 00:00 命中窗口 23:30-00:30）；2026-08-15 曾误用 UTC（cron 北京 00:00=UTC 16:00 永远不在 UTC 窗口→静默不发送）已改回本地时，勿再引入时区；改时机配置过「四方一致」。
- **cron 陷阱**：`run_cron.sh` 的 shell 逻辑承载了 cron 对 `%` 的解析规避；部署后必须 `chmod +x` 且属主 `orangepi:orangepi`（scp/覆盖会丢 x 位→cron 静默 Permission denied，无日志）。
- **启动时机**：`send_window` 必须包住 cron 00:00 时刻；改运行时机配置要过「四方一致」（配置×代码×cron×文档）。
- **板子操作**：opencode 走 **ssh 插件**（`opencode-ssh-session`）——`ssh orangepi "<命令>"`，`~/.ssh/config` 已配免密（Host orangepi，user@192.168.1.100，ControlPersist 复用），文件传输用 `ssh_upload`/`ssh_download`。**deepseek harness 无 ssh 插件** → 用 `ssh_mcp.py "<命令>"` 兜底（bash 封装，沙箱 npm/XDG 重定向已内置）。需以 orangepi 身份写文件用 `runuser` 或事后 `chown`（root 无需 sudo）。直连 ssh 兜底：WSL `/etc/ssh/ssh_config.d/20-systemd-ssh-proxy.conf` 权限坏，须 `ssh -F /dev/null -i ~/.ssh/id_ed25519 user@192.168.1.100`；scp 才回退 `sshpass -p orangepi`。板子 Python 3.11 vs 本机 3.14，版本相关改动需板子真机复验。**部署命令**：`ssh orangepi "cp /home/dev/projects/douyin-spark/{file} /opt/douyin-spark/"` 或 `scp`/`tar` 管道同步。板子离线时（ssh 超时）需等板子上线后再同步。

## 双环境兼容（opencode / deepseek harness）

项目由 **两个 agent 环境共同维护**：opencode 与 deepseek harness。两者能力不同，同一约定的落地方式不同，按下表执行：

| 操作 | opencode 环境 | deepseek harness 环境 |
|---|---|---|
| 板子执行命令 | 调 ssh 插件（`opencode-ssh-session`）`ssh orangepi "<命令>"`（`~/.ssh/config` 免密） | 无 ssh 插件 → `ssh_mcp.py "<命令>"`（bash 封装，沙箱 npm/XDG 重定向内置） |
| 板子文件传输 | ssh 插件 `ssh_upload`/`ssh_download` | scp 回退 `sshpass -p orangepi`，或 `tar` 管道 + ssh |
| 代码审查（完成前四问④） | `requesting-code-review` skill / code-reviewer、architect 预设 agent | subagent 派审查代理（给完整自包含 prompt），如会话 11b |
| 测试 / lint / 运行 | `.venv/bin/python ...`（与本表无关，两边命令相同） | 同左 |
| 日志记录 | 按 WORKLOG 维护约定追加时间线条目 | 同左 |
| 自愈 / pi | 无差别（`self_heal.py` 子进程调 pi） | 同左 |

原则：**约定单一定义（板子走 ssh 插件/免密直连、审查过门禁、时间口径北京时等），落地按环境选择工具**；WORKLOG 历史条目记录的是当时环境，操作提示以本表为准。

## 破坏性操作前必备份

```bash
cp -r ~/projects/douyin-spark /tmp/opencode-config-backup-$(date +%s)
ls -dt /tmp/opencode-config-backup-* | tail -n +6 | xargs rm -rf
```

## 完成前四问（声称完成/请求部署前必过）

1. **配置/时机**：四方一致（配置×代码×cron×文档）？时机命中？
2. **逆场景**：什么场景会绕过验证或门禁（如网络 TimeoutError 不进重试链 / 验证子进程触发同签名递归自愈 / 先重改后重试顺序错）？
3. **文档**：需同步？是否与实现矛盾？
4. **审查门槛**：>30 行 / 配置联动 / 关键路径 → 派审查代理（opencode 用 `requesting-code-review` skill；deepseek harness 用 subagent 派审查代理，给完整自包含 prompt），重点查「配置-代码联动」「逆场景绕过」盲区。

**小改动（≤30 行、行为零变化）可逐项声明「不涉及①/②/③/④」替代；涉及四项任一必须显式给结论。**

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
| **第三方免费 API 限流(429)** | 先怀疑 **User-Agent 门控**：zen 免费模型非 opencode UA 恒定 429。改自愈模型/视觉诊断前，**先联网搜索现成适配**（如 pi-opencode-native 插件），别手写 UA/消息转换造轮子 |

## 环境差异

| 项 | 本机 (WSL) | 板子 |
|---|---|---|
| Python | 3.14 | 3.11 |
| 内存 | 充足 | 1.5G（≤1G 占用） |
| 操作方式 | 直接运行 | ssh 插件/`ssh orangepi` 免密 / scp 回退 sshpass |
| 真机验证 | .venv/bin/python | 需板子真机复验版本相关改动 |