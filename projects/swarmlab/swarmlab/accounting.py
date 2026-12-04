"""Token 记账。

唯一数据源是 swarms Agent 的 `usage` 属性：
    {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0,
     "reasoning_tokens": 0, "total_tokens": 0}

注意：reasoning_tokens 已包含在 output/total 内，不单独计价。
"""

from __future__ import annotations

from typing import Iterable, List, Optional

from swarmlab import config

USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "reasoning_tokens",
    "total_tokens",
)


def empty_usage() -> dict:
    return {key: 0 for key in USAGE_KEYS}


def add_usage(total: dict, usage: Optional[dict]) -> dict:
    """把一次调用的 usage 累加进 total（原地修改并返回）。"""
    if not usage:
        return total
    for key in USAGE_KEYS:
        total[key] = total.get(key, 0) + int(usage.get(key, 0) or 0)
    return total


def collect(agents: Iterable) -> dict:
    """汇总一批 agent 的 usage。"""
    total = empty_usage()
    for agent in agents:
        add_usage(total, getattr(agent, "usage", None))
    return total


def cost(usage: dict, model: Optional[str] = None) -> Optional[float]:
    """转为美元成本；pricing.json 未配置该模型时返回 None。"""
    return config.cost_usd(model or config.MODEL, usage)


def ratio(numerator: Optional[int], denominator: Optional[int]) -> Optional[float]:
    """成本倍数：多 Agent 相对基线的 token 倍数。"""
    if not numerator or not denominator:
        return None
    return round(numerator / denominator, 3)


def summarize(usage: dict, model: Optional[str] = None) -> dict:
    """打包成可直接写入 records.jsonl 的字段。"""
    return {
        **usage,
        "cost_usd": cost(usage, model),
    }


NGRAM_SIZE = 4
LOW_OVERLAP_THRESHOLD = 0.10


def _ngrams(text: str, n: int = NGRAM_SIZE) -> set:
    """去掉空白后按字符切 n-gram。中文无需分词，字符 n-gram 已足够稳。"""
    compact = "".join((text or "").split())
    if not compact:
        return set()
    if len(compact) < n:
        return {compact}
    return {compact[i : i + n] for i in range(len(compact) - n + 1)}


def node_overlap(node_outputs: dict, final: str, n: int = NGRAM_SIZE) -> dict:
    """每个节点输出有多大比例（n-gram 包含度）出现在最终答案里。

    用 n-gram 而非定长切片：汇总节点（Writer）会改写措辞，
    定长字面切片必然大面积失配，会把正常采用误报成「丢弃」。
    该值是启发式，只用来发现可疑的伪并行，不构成质量结论。
    """
    if not node_outputs or not final:
        return {name: 0.0 for name in (node_outputs or {})}

    final_grams = _ngrams(final, n)
    scores: dict = {}
    for name, output in node_outputs.items():
        grams = _ngrams(output, n)
        if not grams:
            scores[name] = 0.0
            continue
        scores[name] = round(len(grams & final_grams) / len(grams), 3)
    return scores


def low_overlap_nodes(
    node_outputs: dict,
    final: str,
    n: int = NGRAM_SIZE,
    threshold: float = LOW_OVERLAP_THRESHOLD,
) -> List[str]:
    """输出与最终答案重合度过低的节点，是伪并行的可疑信号。

    注意：重合度低不等于「无用」——汇总节点可能做了抽象归纳而不再复述原文。
    需要人工看 records 里的 node_outputs 才能下结论。
    """
    scores = node_overlap(node_outputs, final, n)
    return [name for name, score in scores.items() if score < threshold]
