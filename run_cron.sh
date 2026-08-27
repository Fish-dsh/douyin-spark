#!/bin/bash
cd /opt/douyin-spark 2>>/tmp/run_cron.err || {
    echo "$(date '+%F %T') run_cron.sh: cd /opt/douyin-spark 失败" >> /tmp/run_cron.err
    exit 1
}
mkdir -p runtime
# 非零退出码均冷启动重跑:
#   rc=3 = 自愈成功但本进程重试失败(代码已修复)
#   rc=1 = 发现阶段异常/瞬时崩溃(如内存不足被杀)
# state.json 幂等保证重跑不会对已成功好友重发; 130(Ctrl+C)人工中断, 不重跑
for attempt in 1 2 3; do
    .venv/bin/python spark.py >/dev/null 2>>runtime/spark.log
    rc=$?
    if [ "$rc" -eq 130 ]; then
        exit 130
    fi
    if [ "$rc" -ne 0 ]; then
        echo "$(date '+%F %T') [run_cron] 运行失败(rc=${rc}), ${attempt}/3 次, 冷却 180s 后冷启动重跑" >> runtime/spark.log
        sleep 180
    else
        exit 0
    fi
done
exit 1
