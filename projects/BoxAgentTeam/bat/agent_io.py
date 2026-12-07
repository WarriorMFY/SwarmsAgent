"""swarms Agent 返回值归一化。

两处坑集中在这里，改一处全局生效：

1. 工具调用判断：swarms 归一化后是 ``[{id, type:"function", function:{...}, index}]``，
   **没有** ``tool_calls`` 这个键名，照字面找会永远判成「本轮没有工具调用」，
   于是工具刚执行完就结束，把工具结果当成答复发给客户；
2. 结束标记：分轮推理会追加 ``### End of Loop N`` / ``**Final Answer:**``，
   这些是给终端看的，不能进消息流。
"""

from __future__ import annotations

import re
from typing import Any

_LOOP_MARK = re.compile(r"(?im)^\s*#{0,3}\s*End of Loop\s*\d+\s*$")
_FINAL_MARK = re.compile(r"(?im)^\s*\*{0,2}\s*Final Answer:?\s*\*{0,2}\s*$")


class AgentBusy(RuntimeError):
    """上一个任务还没跑完（Agent 实例不是线程安全的，只能串行）。

    单独一个异常类型，是为了让调度层能分清「忙」和「错」：
    忙 → 工单/消息退回队列，不算失败、不累加重试次数；
    错 → 计一次失败，按上限决定是否放弃。
    """


def has_tool_calls(response: Any) -> bool:
    """本轮模型是否请求了工具调用。"""
    if response is None or isinstance(response, str):
        return False
    if isinstance(response, dict):
        return "tool_calls" in response or "function" in response
    if isinstance(response, list):
        return any(
            isinstance(item, dict)
            and ("function" in item or item.get("type") == "function")
            for item in response
        )
    return False


def turn_finished(response: Any) -> bool:
    """停止条件：本轮没有工具调用，说明已经给出最终答复。"""
    return not has_tool_calls(response)


def clean_text(text: str) -> str:
    """去掉 swarms 追加的结束标记与多余空白。"""
    return _FINAL_MARK.sub("", _LOOP_MARK.sub("", text)).strip()
