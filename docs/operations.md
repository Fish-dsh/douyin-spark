# 配置与运维

## 配置说明（config.json）

| 字段 | 类型 | 说明 |
| ---- | ---- | ---- |
| `send_window` | object | `{ "start": "23:30", "end": "00:30" }` 允许发送时间段，跨天（如 `21:00–09:00`）也会正确处理；cron 在 00:00 运行必须保证该时刻在窗口内 |
| `auto_login` | bool | `true` 时登录态失效会自动用 `.env` 账号密码重登 |
| `block_resources` | bool | `true` 时屏蔽图片/视频等非关键资源，降低内存占用（默认 `true`） |
| `browser_reuse` | bool | `true` 时所有待续好友共享单个浏览器实例，每好友仅新建 context/page，省冷启动；`false` 时每好友独立浏览器（默认 `false`，防内存累积崩溃） |
| `engine` | string | 固定 `"chromium"`（唯一支持的引擎） |
| `friends` | array | **已废弃**，脚本固定自动发现，忽略此字段 |
| `notify_cmd` | string | **可选**。健康检查（`health_check.py`）失败时执行的 shell 命令（如 webhook curl）。失败摘要通过环境变量 `HEALTH_FAIL_MSG` 传入；留空则不执行 |

好友列表不手动配置，脚本自动扫描聊天列表中「火花需续」的好友并发送固定内容"续火花"（表情优先，文字兜底）。

## 时区与时间口径（重要）

**脚本内部所有时间判定一律按 UTC**：

- `send_window` 起止（`config.json`）按 **UTC** 解析与判定；
- `state.json` 的 `date` 用 **UTC** 日期（`datetime.now(timezone.utc)`）；
- `health_check.py` 的「今天」也用 UTC。

因此**板子系统时钟必须设为 UTC**，cron `0 0 * * *` 的 00:00 即 UTC 00:00 = **北京时间 08:00**，正好落在窗口 23:30–00:30（UTC）内。若板子误设为北京时间（UTC+8），cron 00:00 = UTC 16:00，**永远不在窗口内**，会像历史事故一样静默不发送（退出码 0 无日志异常）。

> 核对方法（板子）：`timedatectl` 查看 `Time zone` 是否为 UTC；`date -u` 与 `date` 应一致。改配置/改时区时必须过「四方一致」：`config.json` × `src/config.py` × crontab × 本文档。

## 健康检查（堵静默失败）

无人值守的静默失败（cron 脚本丢执行权限、板子断网、登录失效、自愈链未收尾）不会主动报错，靠 `health_check.py` 定时巡检兜底：

```bash
.venv/bin/python health_check.py                    # 完整检查
.venv/bin/python health_check.py --quiet            # 健康时静默（cron 用）
.venv/bin/python health_check.py --notify-only-on-change  # 状态翻转才提醒
```

检查项：① `runtime/state.json` 的 `date` 等于今天（UTC）；② `runtime/spark.log` 含今天的日期且有**收尾记录**（`==== 完成:` 或 `今日没有需要续火花的好友`，而非中途退出/自愈链失败）。任一不满足即失败：打印诊断到 stderr、执行 `notify_cmd`（若配置）、退出码 1。

cron 建议（板子，晚于 00:00 主任务）：

```cron
15 1 * * * /opt/douyin-spark/.venv/bin/python /opt/douyin-spark/health_check.py --quiet --notify-only-on-change
```

`--notify-only-on-change` 用 `runtime/.health_failed` 标记避免连续失败刷屏；恢复健康自动清除。**注意**：本脚本刻意不写 `spark.log`，避免自身的日志满足日志检查（自证循环）。

## 登录管理

- **storage.json 复用**：`login.py` 扫码或自动重登成功后，把 cookie 与 localStorage 写入 `runtime/storage.json`。`spark.py` 每次启动先恢复该状态；`is_logged_in()` 检测登录弹层、已登录路径、用户信息元素与会话 cookie 综合判定。
- **密码登录（自动重登）**：`config.json` 开 `auto_login` 且 `.env` 填好 `DOUYIN_ACCOUNT` / `DOUYIN_PASSWORD`，登录态失效时脚本自动走账号密码重登（`login.py --password` 的按钮流程）。出现滑块/行为验证或超时即失败。
- **二维码兜底（`--qr`）**：无人值守/无头环境无法看到浏览器时，`python login.py --qr runtime/login_qr.png` 以无头模式把二维码截图存为 PNG，通过 scp/网盘等方式取图后，用手机抖音「扫一扫 → 相册」扫码即可。二维码约 2–5 分钟过期，超时重跑一次。
- **有效期与退避**：登录态自然有效期约数月；失效被 `auto_login` 自动补救。每次密码登录失败会记录 `last_fail` 到 `runtime/login_state.json`，1 小时内不再次重试，避免高频登录取证风控。

## 常见问题

| 问题 | 说明 |
| ---- | ---- |
| 找不到好友 | 未命中完整匹配时自动回退到模糊文本 / `title` / `data-name` 属性兜底；仍失败则该好友标记 fail 跳过，不中断其他好友 |
| 火花状态误判 | 火花检测基于图标 class（灰=需续，正常=已续），若抖音改版导致误判，需更新 `spark_status.py` 的选择器 |
| 滑块验证 | 出现在密码自动登录时；脚本记录失败时间退避，下一次窗口重试，或改走扫码 |
| 内存不足 | 检查 swap/zram；确认 chromium 以 headless + 禁 GPU 启动；缩小 viewport；可试开 `browser_reuse: true` 共享浏览器减少并发进程（内存紧张时若出现页面累积，需观察 `runtime/spark.log` 的 `[mem:*]` 记录） |
| 登录失效当天 | 自动重登失败当日不再重试（`runtime/login_state.json` 退避），记录 `last_fail`，次日窗口再试 |

## 维护

- **查看日志**：`tail -f runtime/spark.log` 实时观察；每轮结束会打印「成功 / 失败」统计（跳过项不再单独计数，见日志中「已发送/已续/非待续」的逐条跳过行）。日志文件通过 logrotate 按天轮转，不会撑爆磁盘。
- **手动强制发送**：`python spark.py --force` 忽略发送窗口与今日幂等限制，立即尝试给所有需续好友发送（用于补发或测试）。
- **发送链路验证**：`python spark.py --verify-send` 窗口内对第一个待续好友真实发送并确认（自愈验证门禁用；会写 `state.json` 防重发）。
- **重新登录**：登录态彻底失效时，重跑 `python login.py`（有头）或 `--qr`（无头截图扫码）。

## 开发约定

- **代码不写死好友昵称/手机号等隐私**，凭据只放 `.env`（chmod 600）与 `config.json`。
- **发送内容固定**"续火花"，表情优先、文字兜底；「表情面板关闭」视为发送成功，不再用消息数二次确认。
- 项目历史与决策记录见 `WORKLOG.md` 与 `docs/decisions/`。
