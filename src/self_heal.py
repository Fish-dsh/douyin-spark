"""兼容垫片: 统一转发到根目录 self_heal(单一实现)。

2026-09-30 code review 实证: 本文件曾是完整副本, 且 _PROJECT_DIR 误解析为
src/ —— 调度器侧自愈(src/scheduler.py、src/streak_history.py 经本模块导入)
的 dry-run 以 cwd=src 运行 `python spark.py` 必然失败(实测 rc=2 can't open
file), 自愈恒回滚、白烧 AI 预算, 备份/冷却/缓存状态也分裂到 src/runtime/。

现全部转发根副本(唯一实现), 消除双份漂移与状态目录分裂。历史教训: 双份
副本必须人工同步, 一旦漏同步会出现「测试覆盖的副本」与「生产跑的副本」不一致。
"""

from self_heal import *  # re-export 全部符号(含 HealComponents)
from self_heal import HealComponents, self_heal  # noqa: F401