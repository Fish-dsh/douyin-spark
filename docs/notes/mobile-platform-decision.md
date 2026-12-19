# 要不要支持手机端 / 多平台（2026-11-28 判断，未实施任何改动）

## 结论先说

**不做手机端。缺的不是「手机上能跑」，是「手机上能看见」。**

## 起因

作者提到三月七助手「同时支持手机端和电脑端，手机端用云游戏」，问要不要模仿。

## 三月七助手的手机端到底是什么（已核实）

仓库 `moesnow/March7thAssistant`（13026 stars），README 里的三条路：

| 它叫什么 | 实际跑在哪 | 怎么实现的 |
|---|---|---|
| 云·星穹铁道 | **PC 端** | 官方云游戏客户端,支持后台/无窗口/Docker |
| 安卓版 | **手机本机** | 装 `March7thAssistant_full_android.apk`,靠 **Shizuku 或 Root** 授权,游戏在手机后台虚拟屏里跑 |
| 消息推送 | 手机只当收件箱 | 任务完成情况推到手机 |

关键:它**没有**「手机唤醒电脑」这种反向结构。所谓手机端,是「没有电脑的人,让手机自己当执行机器」。

## 为什么这个结论搬到我们身上不成立

1. **执行机器已经在那了。** 我们的执行体是 Orange Pi Zero3(4 核 A53 / 1483MB / Debian 12 / Xvfb `:99` 软渲染),常开,`run_cron.sh` 每晚定时跑。没有「机器不在身边」这个问题,所以不需要第二个执行体。
2. **抖音这条路没法搬到手机上。** AGENTS 硬约束:必须 headed + Xvfb(抖音对 headless chromium 弹登录拦截页);不做协议逆向(火花天数走 WS protobuf)。手机上要么跑安卓 chromium + 一套 Xvfb 等价物(内存不够,板子才 1.5G),要么改协议(明令禁止)。
3. **它的多平台是被用户结构逼出来的**(用户是散落在各种设备上的玩家)。我们只有一个用户、一台板子,多平台是纯成本。
4. **板子已经在贴极限跑。** `docs/notes/board-perf.md`:2 个账号、每晚约 8 个待续好友,单核约为开发机的 1/10。往上加任何常驻服务都是往饱和的机器上加负担。

## 「自动唤醒」这个担心是伪需求

要唤醒的是**人**,不是机器。板子常开、cron 定点,不存在叫醒问题(Wake-on-LAN 这类方案在我们这儿没有落点)。

真问题在另一头:现在只有**失败**会走 `notify_cmd`(webhook curl,见 `src/health_check.py:411 notify()`),**成功悄无声息**。作者住校一周回来,不知道这七晚跑没跑、续了几个、谁没续上。

## 真要动,按性价比排这三件

| 优先级 | 做什么 | 成本 | 值不值 |
|---|---|---|---|
| P1 | 每轮跑完把摘要推到手机(续了几个/跳过谁/失败谁),复用现成 `notify_cmd` 机制 | 半天 | 值。这是唯一真正缺的东西 |
| P2 | 手机上能触发一次「现在补跑」(板子上一个小 HTTP 入口 + 内网穿透或 Tailscale) | 1 天 | 看需要。跑挂了才知道、又想当场重试时才有用 |
| P3 | 手机当执行器 | 不可行 | 不做。理由见上第 2、4 条 |

## 落地时要守的边界

- 推送内容不含账号昵称以外的隐私,不含 cookie/token。
- 推送失败不许影响主流程(现在是 `notify()` 返回 False 只打日志,保持这个语义)。
- 板子内存:任何新增常驻进程先量峰值,净增 >50MB 就不做。

## 2026-12-18 跨平台同类项目调研（回答「旧手机 + Termux 有没有必要」）

问题：只有一部闲置旧手机、没有电脑的人，能不能跑续火花？有没有现成手机版？

结论：**手机版有，而且都是原生安卓路线**（在抖音 App 进程内动手），不是浏览器自动化。**未发现任何 Termux / proot-distro 版本。**

| 项目 | 路线 | 门槛 | 关键点 |
| --- | --- | --- | --- |
| tiantong007/io.github.tiantong007.douyinspark（抖音续火花cc / 抖音procc） | LSPosed 模块 | Android 9+ / LSPosed 2.x；免 root 走抖音 provider 通道 | v3.6.24；定时唤醒 + JobScheduler 15 分钟兜底；DexKit 抗混淆；仍在更新 |
| WorldMargin/SparkFlame（星火燎原） | LSPosed 模块 | LSPosed | 会话四态（待发/待对方回复/今日已续/待重燃）、模板+变量+宏、控制中心 Tile、保守/激进定时；Apache-2.0（v1.8 新增改 PolyForm Shield） |
| KID-1912/autojs6-douyin-sendMessage | AutoJs6 脚本 | 无需 root，无障碍服务 | 定时、数字密码解锁、发文字 + 抖音交互表情；README 自己建议「闲置备用机、平时息屏、保持充电」 |

同构的服务器/云端项目：Luolingli/DouYinSparkFlow（Playwright + chrome-headless-shell + GitHub Actions）、halfwaystudent/douyin-sparkflow（多账号 + Web 控制台 + Docker）、diyiqiuye/douyin-keeper、youge12388-create/douyin-cloud-streak、bling-yshs/douyin-auto-spark；unmev/douyin-auto-fire 于 2026-12-16 公告暂停维护（称抖音安全策略调整，云/GitHub Actions 不推荐）。

判断：手机端更优雅的是原生路线（无需 Xvfb/chromium，操作即抖音客户端本身，可锁屏/定时唤醒）；proot 浏览器方案是「在手机上再养一台小电脑」，只在没有原生方案时才是退路。本项目不新增 Termux 分支；文档指路到上面两个现成项目即可。
