"""滚动放量与回落复核的本地模拟包。

只读取 ``data/`` 下预先登记的交换文件，所有处置（核准、回落、日志）都写入
本地 ``runtime/``，不连接任何真实派单系统。

核心口径见 :mod:`rollout_review.exposure` 与 :mod:`rollout_review.windows`。
"""

__all__ = ["store", "exposure", "windows", "stats", "review", "impact", "decisions", "query"]
