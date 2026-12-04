"""结果汇总：把 records.jsonl 变成可直接看的对比表。

输出：
    runs/<run_id>/summary.md    人读
    runs/<run_id>/summary.json  机读

关键列：
    成本倍数    相对同任务集 single 基线的 total_tokens 倍数
    低重合节点  输出与最终答案 n-gram 重合度低于 0.10 的分支数（伪并行可疑信号，非结论）
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional

BASELINE_LABEL = "single"


def load_records(run_dir: Path) -> List[Dict[str, Any]]:
    path = run_dir / "records.jsonl"
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records


def _percentile(values: List[float], pct: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    k = (len(ordered) - 1) * pct
    low, high = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (k - low)


def _mean(values: List[float]) -> Optional[float]:
    return round(statistics.fmean(values), 4) if values else None


def _group(records: List[Dict[str, Any]], key) -> Dict[Any, List[Dict[str, Any]]]:
    grouped: Dict[Any, List[Dict[str, Any]]] = {}
    for record in records:
        grouped.setdefault(key(record), []).append(record)
    return grouped


def _row(label: str, suite: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    ok_items = [r for r in items if r.get("ok")]
    scores = [r["quality"] for r in ok_items if r.get("quality") is not None]
    tokens = [r["total_tokens"] for r in ok_items]
    latencies = [r["latency_ms"] for r in ok_items]

    return {
        "topology": label,
        "suite": suite,
        "n": len(items),
        "errors": len(items) - len(ok_items),
        "quality": _mean(scores),
        "pass_rate": (
            round(sum(1 for r in ok_items if r.get("passed")) / len(scores), 3)
            if scores
            else None
        ),
        "tokens_mean": int(statistics.fmean(tokens)) if tokens else None,
        "token_ratio": None,
        "latency_p50": int(_percentile(latencies, 0.5) or 0) if latencies else None,
        "latency_p95": int(_percentile(latencies, 0.95) or 0) if latencies else None,
        "latency_p95_ratio": None,
        "agents_mean": _mean([r.get("agents_total", 0) for r in ok_items]),
        "low_overlap_mean": _mean(
            [len(r.get("low_overlap_nodes", [])) for r in ok_items]
        ),
        "cost_mean": (
            _mean([r["cost_usd"] for r in ok_items if r.get("cost_usd") is not None])
            if any(r.get("cost_usd") is not None for r in ok_items)
            else None
        ),
    }


def aggregate(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按 (拓扑, 任务集) 与 (拓扑, 全部) 两个层级产出汇总行。"""
    rows: List[Dict[str, Any]] = []

    per_suite = _group(records, lambda r: (r["topology"], r["suite"]))
    for (label, suite), items in sorted(per_suite.items()):
        rows.append(_row(label, suite, items))

    # 成本倍数与 p95 倍数：同任务集内相对 single 基线
    baseline = {
        row["suite"]: row["tokens_mean"]
        for row in rows
        if row["topology"] == BASELINE_LABEL
    }
    baseline_p95 = {
        row["suite"]: row["latency_p95"]
        for row in rows
        if row["topology"] == BASELINE_LABEL
    }
    for row in rows:
        base = baseline.get(row["suite"])
        if base and row["tokens_mean"]:
            row["token_ratio"] = round(row["tokens_mean"] / base, 2)
        base_p95 = baseline_p95.get(row["suite"])
        if base_p95 and row["latency_p95"]:
            row["latency_p95_ratio"] = round(row["latency_p95"] / base_p95, 2)

    per_topology = _group(records, lambda r: r["topology"])
    overall = [
        _row(label, "ALL", items)
        for label, items in sorted(per_topology.items())
    ]
    base_tokens = next(
        (row["tokens_mean"] for row in overall if row["topology"] == BASELINE_LABEL),
        None,
    )
    base_p95_all = next(
        (
            row["latency_p95"]
            for row in overall
            if row["topology"] == BASELINE_LABEL
        ),
        None,
    )
    for row in overall:
        if base_tokens and row["tokens_mean"]:
            row["token_ratio"] = round(row["tokens_mean"] / base_tokens, 2)
        if base_p95_all and row["latency_p95"]:
            row["latency_p95_ratio"] = round(row["latency_p95"] / base_p95_all, 2)

    return rows + overall


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.3f}".rstrip("0").rstrip(".")
    return str(value)


def render_markdown(rows: List[Dict[str, Any]], meta: Dict[str, Any]) -> str:
    header = (
        "| 拓扑 | 任务集 | n | 错误 | 质量(0-1) | 通过率 | tokens均值 | 成本倍数 | p50(ms) | p95(ms) | p95倍数 | agent数 | 低重合节点 |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|\n"
    )
    body = ""
    for row in rows:
        body += (
            f"| {row['topology']} | {row['suite']} | {row['n']} | {row['errors']} "
            f"| {_fmt(row['quality'])} | {_fmt(row['pass_rate'])} "
            f"| {_fmt(row['tokens_mean'])} | {_fmt(row['token_ratio'])} "
            f"| {_fmt(row['latency_p50'])} | {_fmt(row['latency_p95'])} "
            f"| {_fmt(row['latency_p95_ratio'])} "
            f"| {_fmt(row['agents_mean'])} | {_fmt(row['low_overlap_mean'])} |\n"
        )

    info = (
        f"- run_id: `{meta.get('run_id')}`\n"
        f"- 实验: `{meta.get('experiment')}`\n"
        f"- 模型: `{meta.get('model')}` / judge `{meta.get('judge_model')}`\n"
        f"- repeats: {meta.get('repeats')}\n"
        f"- 生成时间: {meta.get('finished_at')}\n"
    )
    note = (
        "\n> 质量、通过率仅统计成功评分的记录；成本倍数与 p95 倍数相对同一任务集内的 "
        "`single` 基线（token 口径，未配置价格时不换算美元）。\n"
        "> 低重合节点是 n-gram 重合度 < 0.10 的分支数，仅为伪并行信号，"
        "判定前需回看 records.jsonl 的 node_outputs。\n"
    )
    return "# 实验结果汇总\n\n" + info + "\n" + header + body + note


def write(run_dir: Path, meta: Dict[str, Any]) -> str:
    records = load_records(run_dir)
    rows = aggregate(records)
    markdown = render_markdown(rows, meta)

    (run_dir / "summary.md").write_text(markdown, encoding="utf-8")
    (run_dir / "summary.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return markdown
