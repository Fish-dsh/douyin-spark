#!/bin/bash
cd /opt/douyin-spark 2>>/tmp/run_cron.err || {
    echo "$(date '+%F %T') run_cron.sh: cd /opt/douyin-spark 失败" >> /tmp/run_cron.err
    exit 1
}
mkdir -p runtime
# cron 默认 PATH 只有 /usr/bin:/bin, 找不到 /usr/local/bin 下的 pi 与 node(v22):
# 自愈 AI 通过 _PI_CMD="pi" 调用, PATH 缺失会直接 FileNotFoundError。
export PATH="/usr/local/bin:$PATH"
# 有头 chromium 跑在 Xvfb 虚拟显示上(规避抖音 headless 拦截, 2026-09-24)
# Xvfb 由 xvfb.service 常驻 :99; 可用 SPARK_DISPLAY 覆盖
export DISPLAY="${SPARK_DISPLAY:-:99}"
# 退出码语义:
#   0 = 成功/无待续好友/窗口外
#   3 = 自愈成功但本进程重试失败(代码已修复) → 冷却180s冷启动重跑, 最多3次
#   其他(1/2) = 一般异常/未登录 → 直接退出, 不重试
# 130(Ctrl+C)人工中断, 不重跑
for attempt in 1 2 3; do
    .venv/bin/python spark.py >/dev/null 2>>runtime/spark.log
    rc=$?
    if [ "$rc" -eq 130 ]; then
        exit 130
    fi
    if [ "$rc" -eq 0 ]; then
        exit 0
    fi
    if [ "$rc" -eq 3 ]; then
        echo "$(date '+%F %T') [run_cron] 自愈后重试失败(rc=3), ${attempt}/3 次, 冷却 180s 后冷启动重跑" >> runtime/spark.log
        sleep 180
    else
        echo "$(date '+%F %T') [run_cron] 运行失败(rc=${rc}), 非重试退出码, 直接退出" >> runtime/spark.log
        exit "$rc"
    fi
done
echo "$(date '+%F %T') [run_cron] 已重试 3 次均失败(rc=3), 放弃" >> runtime/spark.log
exit 1
