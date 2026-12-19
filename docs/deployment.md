# 部署到 Linux 机器

推荐：**在有屏幕的机器上登录一次生成 `runtime/storage.json`，再传给部署机**；部署机全程无人值守，靠 Xvfb 虚拟显示提供有头环境。

## 方式 A：本地 `login.py --password` → 传到部署机

1. 本地把账号密码填入 `.env`，跑 `python login.py --password`（有头会话）生成 `runtime/storage.json`。
2. 把项目同步到部署机（仓库是公开版，同步时把 `runtime/` 一起带上，登录态就在里面；`REMOTE` 换成你自己的 `user@host`）：
   ```bash
   git bundle create /tmp/spark-mirror.bundle --all && scp /tmp/spark-mirror.bundle REMOTE:/tmp/
   ssh REMOTE 'git -C /opt/douyin-spark fetch -q /tmp/spark-mirror.bundle "refs/heads/main:refs/remotes/localsrc/main" && git -C /opt/douyin-spark merge --ff-only refs/remotes/localsrc/main && chown -R USER:GROUP /opt/douyin-spark'
   ```

账号需重新登录时，见 `docs/operations.md`「登录管理」。

## 手动部署步骤

> 一键部署脚本已弃用并移除，当前按以下手动步骤部署：
> 部署完逐项核对：代码同步（`git status` 应为干净）／时区（`timedatectl` 应为 Asia/Shanghai）／健康检查 cron（01:45）／当晚真机跑一次看日志收尾。

1. 依赖：`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/playwright install chromium`
2. 准备 `config.json`（`engine: chromium`、自动发现、`send_window` 对齐 cron）。
3. **git 兜底**：项目已是 git 仓库。scp 整目录会带上 `.git`；若只传代码文件，部署机上执行 `git init && git add -A && git commit -m "chore: import"`。
4. 部署机上配 cron：`crontab -e` 写入 `0 0 * * * /opt/douyin-spark/run_cron.sh`，并确保脚本可执行：`chmod +x /opt/douyin-spark/run_cron.sh && chown -R USER:GROUP /opt/douyin-spark`（**scp/覆盖更新脚本会丢 x 位，cron 调用将 Permission denied 且无日志，务必校验**）。
5. **健康检查 cron**（堵静默失败，**晚于主任务最晚可能的收尾时刻**）：`45 1 * * * /opt/douyin-spark/.venv/bin/python /opt/douyin-spark/src/health_check.py --quiet --notify-only-on-change`（如需告警，先在 `config.json` 配 `notify_cmd`，见 `docs/operations.md`）。原为 `15 1`，2026-10-04 随 `timeout 45m → 90m` 推迟到 **01:45**。**"最晚 01:30 收尾"这个前提现在由 `run_cron.sh` 的硬截止 `_HARD_STOP_MIN=95`（01:35）保证**：距 01:35 不足 20 分钟不再起新一轮，每轮 timeout 也按剩余时间收窄（00:00 起的第一轮仍是完整 90m）。否则 rc=3 的重跑能跑到 01:53，而 health_check 见"主任务还在跑"会**不判定地退 0**——那一晚等于没人检查过。
6. 建议配 512M swap 或 zram，保证 chromium 内存余量。

## cron 行为

cron 每天 00:00 调用包装脚本 `run_cron.sh`：

```cron
0 0 * * * /opt/douyin-spark/run_cron.sh
```

```bash
# 脚本内容不在本文档复制(此前已与实际 run_cron.sh 漂移)，正源就是仓库根那份文件。
# 它负责: cd 失败告警 / export DISPLAY=${SPARK_DISPLAY:-:99}(Xvfb 有头) /
#         export SPARK_PERF_PROFILE=low(生产档位焊死, 见"性能档位") /
#         export SPARK_DEADLINE_EPOCH(给 spark.py 算补扫余量的硬截止时刻;
#           按逻辑运行日算 —— 23 点后手动补跑时取**明天** 00:00 + 95 分钟) /
# timeout 90m 外圈兜底(防进程挂死长驻持 PID 锁; 45m → 90m 见下) / 退出码分流。
```

退出码语义（`run_cron.sh` 分流，`spark.py` 侧勿改）：见 [operations.md 的「退出码」一节](operations.md)。

- **`timeout 90m`（原 45m，2026-10-04 重排）**：两账号串行发送实测需 **~60 分钟**（逐好友 1.3~3.5 分钟），再叠加 ±5 分钟抖动，45 分钟在**无故障的正常夜里**都不够——10-04 就是发到第 4/8 个被 timeout 杀掉（rc=124，且 run_cron 对 124 不重试）→ 后 5 个好友漏发。90m 留足余量。发送窗口只约束**开始时刻**，跑到凌晨一点不违规；健康检查 cron 因此定在 01:45。
- **timeout 每轮都按剩余分钟收窄**（`run_cron.sh:56-57`）：`_tmo=90`，然后 `[ "$_left" -lt "$_tmo" ] && _tmo="$_left"`，即取 `min(90, 距 01:35 的剩余分钟)`，**没有额外的 -5 预留**。正常 00:00 起步的第一轮 `_left=95 > 90`，所以仍是完整 90m；只有已经烧过一轮、或夜里手动补跑的场合才会看到收窄（日志「按硬截止收窄 timeout」）。
- **性能档位**：`run_cron.sh` 里 `export SPARK_PERF_PROFILE=low` 把生产档位焊死，不依赖 `config.json` 是否写了 `perf_profile`。**不要**在低配机上配 `mid` / `high` —— 瓶颈在抖音侧渲染而不是本机 CPU，高档位只是把超时改短、更快失败；`list_budget_ms`（150s）和 `login_state_deadline_ms`（45s）已三档统一，改档位省不到这两项。排查时先看 `runtime/spark.log` 里的 `[perf] perf_profile=...` 那一行；若出现 `[perf][warn]`，说明环境变量和 `config.json` 不一致（等待按环境变量、浏览器资源按 `config.json`）。
- **硬截止 `_HARD_STOP_MIN=95`（01:35，2026-10-04 评审补上）**：90m 的额度只给"从 00:00 起的第一轮"。rc=3 冷启动重跑若发生在 00:16，一轮 90m 就到 01:46，**越过 01:45 的检查点** → health_check 撞上"主任务还在跑"直接退 0 → 整晚没人判定。所以：距 01:35 不足 20 分钟不再起新一轮（日志「不再起第 N 轮」），起得了的轮次 timeout 收窄到剩余分钟数（日志「按硬截止收窄 timeout」）。**被收窄的只是已经烧过一轮的晚上**，正常一晚不受影响——这条与"45m 砍死正常夜"是相反方向的教训，两者一起才把时间预算钉住。
- **硬截止挂在「逻辑运行日」上，不是墙上今天**：`_now_min()` 把 23:30 记成 `-30`（窗口跨午夜），硬截止也必须跟着取**明天** 00:00 + 95 分钟；照「今天零点」算，23:30 手动补跑时截止时刻已是 22 小时前的过去值，`_budget_left_min()` 返回负数 → 补扫阶段恒放弃（2026-11-20 审查发现，`run_cron.sh` 与 `run_cron.ps1` 同型，两侧一起改）。
- `spark.py` 自带 10–25 分钟随机抖动（`scheduler._START_JITTER_MIN/MAX`，2026-12-19 从 0–30 分钟收窄；`--no-jitter` 可跳过），无需在 cron 里额外 sleep。
- 窗口（`send_window`）只约束**开始时刻**：启动时一次性判定是否在窗口内，发送循环不强制截止，实际可能发到窗口结束后一小段时间（允许晚发）。
- **陷阱**：不要在 crontab 命令里写 `$(( RANDOM % 600 ))`。Debian cron 会把未转义的 `%` 当作换行符（须转义为 `\%`），导致整条命令语法错误、静默失败。shell 逻辑放进 wrapper 脚本即可绕开。
- `> /dev/null 2>>runtime/spark.log`：`logutil` 已自行写 runtime/spark.log，stdout 再重定向进去会造成每行日志双写；stderr 保留以便捕获崩溃堆栈。
- `spark.py` 自己判断窗口与已发送，非窗口期或今日已发完就静默退出。

## Windows（计划任务）

Windows 上没有 bash / `date -d` / `timeout`，仓库根多一份 `run_cron.ps1`：判据与 `run_cron.sh` **一一对应**（首轮 90 分钟、距 01:35 不足 20 分钟不再起新一轮、timeout 按剩余分钟收窄、退出码 0/1/2/3/4/124/130 分流、rc=1 重试一次、rc=3 最多 3 轮），差别只在实现手段：

| | Linux | Windows |
| --- | --- | --- |
| 定时 | crontab | 计划任务（`schtasks`） |
| 显示 | Xvfb `:99`（`display: ":99"`） | 桌面会话，`display` 留 `null` |
| 超时兜底 | `timeout Nm` | `Start-Process` + `Wait-Process -Timeout`，超时 `Stop-Process` 并置 rc=124 |
| 日志 | `>> runtime/spark.log` | `-RedirectStandardError runtime/.run_cron.err`，脚本自己往 `runtime/spark.log` 追加收尾行 |
| 告警命令 | `sh -c "<notify_cmd>"` | `cmd /c "<notify_cmd>"` |
| 内存读数 | `/proc/meminfo` 的 `MemAvailable` | `GlobalMemoryStatusEx` 的 `AvailPhys` |

```powershell
# 主任务：每天 00:00
schtasks /Create /TN douyin-spark /SC DAILY /ST 00:00 /TR ^
  "powershell -NoProfile -ExecutionPolicy Bypass -File C:\douyin-spark\run_cron.ps1"

# 巡检：每天 01:45（与 Linux 的 45 1 * * * 同一时刻）
schtasks /Create /TN douyin-spark-check /SC DAILY /ST 01:45 /TR ^
  "powershell -NoProfile -ExecutionPolicy Bypass -Command ^"cd C:\douyin-spark; .venv\Scripts\python -m src.health_check --quiet --notify-only-on-change^""
```

计划任务的 `/ST` 只在机器醒着时触发，**默认不会唤醒睡眠中的机器**，也不会在错过后补跑；想稳一点就在「任务属性 → 条件」里勾「唤醒计算机运行此任务」，并给主任务加「如果错过计划开始时间，则尽快启动」（这与 Linux 侧「窗口只约束开始时刻」的宽容口径一致）。

Windows 上 `display` 留空、Xvfb 巡检项自动跳过（`src/health_check.py::check_xvfb_display` 找不到 `systemctl` 就跳过）。**生产验证仍在 Linux 板子上做**：Windows 分支有单测、能跑通，但没有一整季的真机账单。

## 内存优化（1.5G 级低配机）

- **必须 headed（有头）+ Xvfb，不能用 headless**：抖音对 headless chromium 会弹登录拦截页，且弱机（1.5G、无 GPU）headless 下渲染挂死 → 发现策略全未命中 → 2026-09-30 事故漏发 10 人。生产配置 = `config.json` 里 `"headless": false, "display": ":99"`（`config.example.json` 已同步），Xvfb 由 `xvfb.service` 常驻 `:99`；`health_check.py` 的 `check_headed_config` 会断言这两键，写成 headless 直接 FAIL。启动参数见 `src/session.py` 的 `LAUNCH_ARGS`（禁 GPU、静音、`--disable-dev-shm-usage`；有头分支会**移除** `--disable-software-rasterizer` 并补 SwiftShader 参数，`launch_browser()` 实现）。
- 发送时专门注入 JS 拦截图片/视频资源、降低渲染负载。
- 系统层建议 512M swap，进一步建议开启 zram 压缩内存以延长 eMMC 寿命。
- 默认共享单个浏览器实例（`browser_reuse: true`），每好友仅新建 context/page，处理完按 `browser_recycle_mem_mb`（默认 300MB）查 `MemAvailable`，低于阈值才回收实例；内存紧张异常时可设 `browser_reuse: false` 回到每好友独立实例（见 `docs/operations.md` 配置说明），开启前须真机验证 `[mem:*]` 记录。

## 开发与调试约定

- **本地先跑通**：编译、`--dry-run`、单测都在本地虚拟环境里做（`python -m venv .venv && .venv/bin/pip install -r requirements.txt`），跑通后再同步到部署机。
- **版本要对齐**：本地与部署机 Python 版本可能不同，涉及版本相关行为的改动，以部署机真机复验一次为准。
- **同步方式自选**：`git bundle` + `scp`、`rsync`、`git pull` 都行，关键是 `runtime/`（登录态与账本）跟着走、脚本保留可执行位。