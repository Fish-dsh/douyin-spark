"""兼容垫片: 转发到根 logutil(单一实现, 与 src/self_heal.py 同法)。

原为整份副本(2026-09-27 混入), 按自身位置解析 LOG_FILE → 日志分裂到
src/runtime/spark.log; 而 scheduler 的收尾行「==== 账号 X 完成: ...」经
`from .logutil import` 落进这份文件, health_check 只读根 runtime/spark.log
→ 成功夜恒判「有记录但未见收尾」(2026-09-30 架构复查实证)。收敛为垫片,
日志统一落根 runtime/spark.log, 勿再放整份副本。
"""

from logutil import LOG_FILE, log  # noqa: F401