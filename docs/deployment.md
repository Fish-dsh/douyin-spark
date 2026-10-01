# 部署到 OrangePi Zero 3

生产推荐：**在本机生成 runtime/storage.json 再传给板子**，板子全程无头。

## 方式 A：本机 `login.py --password` → 传到板子

1. 本机把账号密码填入 `.env`，跑 `python login.py --password`（有头会话）生成 `runtime/storage.json`。
2. 把项目同步到板子（**本机 = 唯一正源，板子单向镜像**，完整流程见 `docs/board-sync-checklist.md` 第 1 节）：
   ```bash
   git bundle create /tmp/spark-mirror.bundle --all && scp /tmp/spark-mirror.bundle orangepi:/tmp/
   ssh orangepi 'git -C /opt/douyin-spark fetch -q /tmp/spark-mirror.bundle "refs/heads/main:refs/remotes/localsrc/main" && git -C /opt/douyin-spark merge --ff-only refs/remotes/localsrc/main && chown -R orangepi:orangepi /opt/douyin-spark'
   ```

账号需重新登录时，见 `docs/operations.md`「登录管理」。

## 手动部署步骤

> 一键部署脚本 `deploy_orangepi.sh` 已弃用并移除。当前按以下手动步骤部署：
> 2026-08-15 起有逐项可勾选的同步清单：`docs/board-sync-checklist.md`（代码同步/时区/健康检查 cron/真机验证）。

1. 依赖：`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/rustwright install chromium`
2. 安装自愈引擎（需要 Node.js 18+）：`apt install nodejs npm`（版本不足可走 nodesource）→ `npm install -g --ignore-scripts @earendil-works/pi-coding-agent`。
3. 准备 `config.json`（`engine: chromium`、自动发现、`send_window` 对齐 cron）。
4. **git 兜底**：项目已是 git 仓库（自愈前后自动 commit）。scp 整目录会带上 `.git`；若只传代码文件，板子上执行 `git init && git add -A && git commit -m "chore: board import"`。自愈的自动提交对 git 缺失/非仓库静默降级，不影响功能。
5. 板子上配 cron：`crontab -e` 写入 `0 0 * * * /opt/douyin-spark/run_cron.sh`，并确保脚本可执行：`chmod +x /opt/douyin-spark/run_cron.sh && chown -R orangepi:orangepi /opt/douyin-spark`（**scp/覆盖更新脚本会丢 x 位，cron 调用将 Permission denied 且无日志，务必校验**）。
6. **健康检查 cron**（堵静默失败，晚于主任务）：`15 1 * * * /opt/douyin-spark/.venv/bin/python /opt/douyin-spark/health_check.py --quiet --notify-only-on-change`（如需告警，先在 `config.json` 配 `notify_cmd`，见 `docs/operations.md`）。
7. 建议配 512M swap 或 zram，保证 chromium 内存余量。

## cron 行为

cron 每天 00:00 调用包装脚本 `run_cron.sh`：

```cron
0 0 * * * /opt/douyin-spark/run_cron.sh
```

```bash
#!/bin/bash
cd /opt/douyin-spark 2>>/tmp/run_cron.err || exit 1
mkdir -p runtime
# 退出码 3 = 自愈成功但本进程重试失败, 冷却 180s 后冷启动重跑(最多 3 次)
for attempt in 1 2 3; do
    .venv/bin/python spark.py >/dev/null 2>>runtime/spark.log
    rc=$?
    if [ "$rc" -eq 3 ]; then
        echo "$(date '+%F %T') [run_cron] 自愈后重试失败(rc=3), ${attempt}/3 次, 冷却 180s 后冷启动重跑" >> runtime/spark.log
        sleep 180
    else
        exit "$rc"
    fi
done
exit 1
```

- `spark.py` 自带 ±5 分钟抖动，无需在 cron 里额外 sleep。
- 窗口（`send_window`）只约束**开始时刻**：启动时一次性判定是否在窗口内，发送循环不强制截止，实际可能发到窗口结束后一小段时间（允许晚发）。
- **陷阱**：不要在 crontab 命令里写 `$(( RANDOM % 600 ))`。Debian cron 会把未转义的 `%` 当作换行符（须转义为 `\%`），导致整条命令语法错误、静默失败。shell 逻辑放进 wrapper 脚本即可绕开。
- `> /dev/null 2>>runtime/spark.log`：`logutil` 已自行写 runtime/spark.log，stdout 再重定向进去会造成每行日志双写；stderr 保留以便捕获崩溃堆栈。
- `spark.py` 自己判断窗口与已发送，非窗口期或今日已发完就静默退出。

## 内存优化（1.5G 板子）

- chromium **headless** 启动，禁用 GPU、静音，`--disable-dev-shm-usage`（详见 `spark.py` 的 `LAUNCH_ARGS`）。
- 发送时专门注入 JS 拦截图片/视频资源、降低渲染负载。
- 系统层建议 512M swap，进一步建议开启 zram 压缩内存以延长 eMMC 寿命。
- 默认共享单个浏览器实例（`browser_reuse: true`），每好友仅新建 context/page，处理完按 `browser_recycle_mem_mb`（默认 300MB）查 `MemAvailable`，低于阈值才回收实例；内存紧张异常时可设 `browser_reuse: false` 回到每好友独立实例（见 `docs/operations.md` 配置说明），开启前须板子真机验证 `[mem:*]` 记录。

## 开发约定（与板子操作相关）

- **本机优先调试**：本机 WSL 已安装 python3（3.14.4）并重建 `.venv`（rustwright 0.3.0 + ruff 0.16.8，版本已锁在 `requirements.txt`），代码编译、`--dry-run`、单测一律在本机 `.venv/bin/python` 上做，跑通后再同步板子。
- **注意版本差异**：板子生产 venv 为 Python 3.11，本机为 3.14；涉及版本相关行为差异的改动，仍需在板子真机复验一次。
- **操作板子走 ssh 免密直连**：`ssh orangepi "<命令>"`（`~/.ssh/config` 已配 Host orangepi = user@192.168.1.100，ControlPersist 复用），传文件用 `scp`。历史方案（ssh-mcp / `ssh_mcp.py` / `sshpass`）已弃用。
