"""控制台净化。

swarms 18 在解析响应时会无条件把 reasoning_content 打印成 rich 面板
（swarms/utils/litellm_wrapper.py: print_thinking_panel），批量跑几十条任务时
会把终端刷满。这里在 runner 启动时摘掉面板输出，只保留 WARNING 以上的日志。
"""

from __future__ import annotations

import sys

_patched = False


def silence() -> None:
    """幂等地关闭 swarms 的面板输出与 INFO 日志。"""
    global _patched
    if _patched:
        return

    try:
        from swarms.utils.formatter import formatter

        # 这两个方法的返回值本来就没被使用，替换成空实现是安全的
        formatter.print_thinking_panel = lambda *args, **kwargs: None
        formatter.print_panel = lambda *args, **kwargs: None
    except Exception:  # pragma: no cover - 库版本变化时不应影响主流程
        pass

    try:
        from loguru import logger

        logger.remove()
        logger.add(sys.stderr, level="WARNING", format="{level}: {message}")
    except Exception:  # pragma: no cover
        pass

    _patched = True
