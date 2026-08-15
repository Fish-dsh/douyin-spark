# 板子同步核对清单（2026-08-15 修复批次）

目的：把本机已就绪的修复（git 兜底 / `health_check` / `--verify-send` / 时区约定 / ruff 配置）
同步到板子 `/opt/douyin-spark/`，并完成部署验证。逐项勾选，全部 ✅ 才算同步完成。

## 1. 代码同步

- [ ] 整目录 scp（带 `.git`）：`scp -r /home/dev/douyin-spark root@orangepi:/opt/`
      （或只传代码文件，见下条 git 处理）
- [ ] 属主/权限（scp 会丢 x 位，这是 8/10 事故根因）：
      `chown -R orangepi:orangepi /opt/douyin-spark && chmod +x /opt/douyin-spark/run_cron.sh && test -x /opt/douyin-spark/run_cron.sh`
- [ ] 若只传了代码文件：板子上 `cd /opt/douyin-spark && git init -b main && git add -A && git commit -m "chore: board import"`
      （整目录 scp 自带 `.git` 则跳过；`self_heal` 自愈自动 commit 对非 git 仓库静默降级）
- [ ] 确认 `.gitignore` 生效：`git status --short` 无 `.env` / `runtime/` / `config.json`
- [ ] 板子 Python 3.11 编译校验：`.venv/bin/python -m py_compile spark.py login.py self_heal.py health_check.py src/*.py`
- [ ] 板子单测（可选，依赖齐全时）：`.venv/bin/python -m unittest discover -s tests`

## 2. 时区核对（历史静默事故的潜在根因，必查）

- [ ] `timedatectl`：Time zone 必须为 **UTC**（窗口/state/健康检查全按 UTC，cron 00:00 = 北京时间 08:00）
- [ ] `date -u` 与 `date` 输出一致
- [ ] 若为北京时间：`sudo timedatectl set-timezone UTC`（改完复查 `date -u`）；
      不想改时区则必须改 `config.json` 窗口 + crontab + 文档，过「四方一致」

## 3. config.json（板子）

- [ ] `send_window` 保持 `23:30`–`00:30`（UTC 口径，与 crontab 00:00 命中）
- [ ] 可选：新增 `"notify_cmd": "<webhook/curl 命令>"`——健康检查失败时执行，失败摘要经环境变量 `HEALTH_FAIL_MSG` 传入
- [ ] `config.json` 不入 git（已 gitignore，属机器本地配置）

## 4. cron

- [ ] 主任务保留：`0 0 * * * /opt/douyin-spark/run_cron.sh`
- [ ] 新增健康检查（晚于主任务，堵静默失败）：
      `15 1 * * * /opt/douyin-spark/.venv/bin/python /opt/douyin-spark/health_check.py --quiet --notify-only-on-change`
- [ ] `crontab -l` 复核两条；**不要在 crontab 里写 `%`**（Debian cron 把未转义 `%` 当换行，静默失败）

## 5. 板子真机验证

- [ ] dry-run：`cd /opt/douyin-spark && .venv/bin/python spark.py --dry-run --no-jitter`
      （窗口内：发现+定位全链路；窗口外：仅发现，退出 0 即链路可用）
- [ ] 健康检查手动跑一次：`.venv/bin/python health_check.py`
      → 主任务当日未跑时应 FAIL（退出码 1、stderr 有诊断），确认不是误报
- [ ] 今晚 00:00（UTC）后复核：
      - `tail -5 runtime/spark.log` 有 `==== 完成:` 收尾
      - `cat runtime/state.json` 的 `date` == 今天（UTC）
      - `.venv/bin/python health_check.py --quiet` 转 OK（退出码 0）
- [ ] 自愈链路抽查（可选）：`ls runtime/heal_backups/ | tail` 与 `git -C /opt/douyin-spark log --oneline | head`
      确认自愈自动 commit 生效

## 6. 四方一致复核（AGENTS.md「完成前四问」①）

- [ ] `config.json` send_window × `src/config.py` × crontab × `docs/operations.md` 一致
- [ ] 板子 Python 3.11 与版本相关改动（若有）已真机复验
