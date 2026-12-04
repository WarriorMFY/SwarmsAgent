"""评分器：规则打分 + LLM-as-judge。

所有评分最终归一到 0..1，便于跨任务集比较：
    exact     命中=1.0，否则 0.0
    keywords  命中关键词比例（>= min_keywords 视为通过）
    judge     judge 给出的 1..5 分除以 5

judge 的 token 单独记账（record 里的 judge_tokens），不计入候选拓扑成本，
否则「多一轮评判」会被误算成「拓扑更贵」。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from swarmlab import config
from swarmlab.agents import make_agent
from swarmlab.tasks import Task

PASS_THRESHOLD = 0.6

_PUNCT = re.compile(
    r"[\s，。、；：？！“”‘’（）《》〈〉【】…—\-_,.;:?!\"'()\[\]{}<>|/\\]+"
)

JUDGE_PROMPT = """你是严格的评测员。只依据给定评分标准评判候选回答，不要考虑回答的篇幅长短。

【任务】
{task}

【评分标准】
{rubric}

【候选回答】
{answer}

打分口径：
1 分 = 完全错误或答非所问
3 分 = 方向正确但有关键遗漏或明显不准确
5 分 = 完整、准确、无可指摘

严格按两行输出，不要输出其它内容：
SCORE=<1-5 的整数>
REASON=<不超过 30 字的理由>"""


@dataclass
class Grade:
    score: Optional[float]
    passed: bool
    method: str
    detail: str = ""
    judge_usage: dict = field(default_factory=dict)


def normalize(text: str) -> str:
    return _PUNCT.sub("", (text or "")).casefold()


def grade(task: Task, answer: str) -> Grade:
    answer = answer or ""
    if task.grader == "exact":
        return _grade_exact(task, answer)
    if task.grader == "keywords":
        return _grade_keywords(task, answer)
    return _grade_judge(task, answer)


def _grade_exact(task: Task, answer: str) -> Grade:
    hit = normalize(task.expect or "") in normalize(answer)
    return Grade(
        score=1.0 if hit else 0.0,
        passed=hit,
        method="exact",
        detail=f"expect={task.expect!r}",
    )


def _grade_keywords(task: Task, answer: str) -> Grade:
    text = normalize(answer)
    if not task.keywords:
        return Grade(0.0, False, "keywords", "任务未配置 keywords")

    hits = [kw for kw in task.keywords if normalize(kw) in text]
    score = len(hits) / len(task.keywords)
    return Grade(
        score=round(score, 3),
        passed=score >= task.min_keywords,
        method="keywords",
        detail=f"命中 {len(hits)}/{len(task.keywords)}：{', '.join(hits) or '无'}",
    )


def _grade_judge(task: Task, answer: str) -> Grade:
    judge = make_agent(
        agent_name=f"Judge-{task.id}",
        system_prompt="你是严格、稳定的评分员，只输出规定格式。",
        model=config.JUDGE_MODEL,
        temperature=0.0,
    )
    prompt = JUDGE_PROMPT.format(
        task=task.prompt,
        rubric=task.rubric or "回答必须直接解决任务，信息准确、无编造。",
        answer=answer[:4000] or "（空回答）",
    )

    try:
        verdict = str(judge.run(prompt))
    except Exception as exc:  # 评分失败不应污染候选拓扑的指标
        return Grade(
            score=None,
            passed=False,
            method="judge_error",
            detail=f"{type(exc).__name__}: {exc}",
            judge_usage=dict(getattr(judge, "usage", {}) or {}),
        )

    score_1_5 = _parse_score(verdict)
    usage = dict(getattr(judge, "usage", {}) or {})
    if score_1_5 is None:
        return Grade(
            score=None,
            passed=False,
            method="judge_parse_error",
            detail=verdict[:120],
            judge_usage=usage,
        )

    normalized = round(score_1_5 / 5, 3)
    reason = _parse_reason(verdict)
    return Grade(
        score=normalized,
        passed=normalized >= PASS_THRESHOLD,
        method="judge",
        detail=f"raw={score_1_5} {reason}".strip(),
        judge_usage=usage,
    )


def _parse_score(text: str) -> Optional[float]:
    match = re.search(r"SCORE\s*[=:：]\s*([0-5](?:\.\d+)?)", text)
    if not match:
        # 兼容模型只回了一个数字的情况
        match = re.search(r"\b([1-5](?:\.\d+)?)\b", text)
    if not match:
        return None
    value = float(match.group(1))
    return value if 0 <= value <= 5 else None


def _parse_reason(text: str) -> str:
    match = re.search(r"REASON\s*[=:：]\s*(.+)", text)
    return match.group(1).strip()[:60] if match else ""
