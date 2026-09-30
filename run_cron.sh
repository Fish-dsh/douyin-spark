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
#   1 = 一般异常 → 重试 1 次(2026-09-30 事故: main 失败后 qyf 根本没跑;
#       但 rc=1 重试前必须检查剩余窗口, 00:20 后不重试, 避免耗尽整窗)
#   2 = 未登录 → 直接退出, 不重试
# 130(Ctrl+C)人工中断, 不重跑
_rc1_retried=0
for attempt in 1 2 3; do
    .venv/bin/python spark.py >/dev/null 2>>runtime/spark.log
    rc=$?
    if [ "$rc" -eq 130 ]; then
        exit 130
    fi
    if [ "$rc" -eq 0 ]; then
        exit 0
    fi
    if [ "$rc" -ne 1 ] && [ "$rc" -ne 3 ]; then
        echo "$(date '+%F %T') [run_cron] 运行失败(rc=${rc}), 非重试退出码, 直接退出" >> runtime/spark.log
        exit "$rc"
    fi
    # 重试前检查剩余窗口: 发送窗口 23:30-00:30 跨午夜; 00:20 后(且未到 23:30)不重试
    _now=$(date +%H:%M)
    if [[ "$_now" > "00:20" && "$_now" < "23:30" ]]; then
        echo "$(date '+%F %T') [run_cron] 当前 ${_now} 已过窗口重试截止(00:20), 不再重试(rc=${rc})" >> runtime/spark.log
        exit "$rc"
    fi
    if [ "$rc" -eq 1 ]; then
        if [ "$_rc1_retried" -ge 1 ]; then
            echo "$(date '+%F %T') [run_cron] rc=1 已重试过 1 次仍失败, 放弃" >> runtime/spark.log
            exit 1
        fi
        _rc1_retried=1
        echo "$(date '+%F %T') [run_cron] 运行失败(rc=1), 冷却 60s 后重试 1/1 次" >> runtime/spark.log
        sleep 60
    else
        echo "$(date '+%F %T') [run_cron] 自愈后重试失败(rc=3), ${attempt}/3 次, 冷却 180s 后冷启动重跑" >> runtime/spark.log
        sleep 180
    fi
done
echo "$(date '+%F %T') [run_cron] 已重试 3 次均失败(rc=3), 放弃" >> runtime/spark.log
exit 1
