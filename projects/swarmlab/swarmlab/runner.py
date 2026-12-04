"""统一执行入口。

    python -m swarmlab.runner --exp experiments/E01_single_vs_fanout/experiment.yaml
    python -m swarmlab.runner --exp ... --dry-run          # 只验证配置，不调模型
    python -m swarmlab.runner --exp ... --limit 2          # 每个任务集只跑前 2 条
    python -m swarmlab.runner --exp ... --suite smoke-05
    python -m swarmlab.runner --exp ... --topology single,fanout_fanin

产物：runs/<run_id>/{meta.json, records.jsonl, summary.md, summary.json, errors.log}
"""

from __future__ import annotations

import argparse
import json
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from swarmlab import accounting, config, graders, report
from swarmlab import tasks as tasks_mod
from swarmlab.quiet import silence
from swarmlab.topologies import TOPOLOGIES, build, label_of


def load_experiment(path: Path) -> Dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"实验配置不存在：{path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    if not data.get("id"):
        raise ValueError(f"{path.name} 缺少 id")
    if not data.get("topologies"):
        raise ValueError(f"{path.name} 缺少 topologies")

    for spec in data["topologies"]:
        name = spec.get("name")
        if name not in TOPOLOGIES:
            raise ValueError(
                f"{path.name} 引用了未注册拓扑 '{name}'，可用：{', '.join(TOPOLOGIES)}"
            )

    data["_path"] = str(path)
    return data


def _select_suites(exp: Dict[str, Any], override: Optional[List[str]]) -> List[str]:
    if override:
        return override
    suites = exp.get("suites") or tasks_mod.suite_names()
    if not suites:
        raise ValueError("没有可用的任务集，请检查 tasks/suites/")
    return list(suites)


def _select_topologies(
    exp: Dict[str, Any], override: Optional[List[str]]
) -> List[Dict[str, Any]]:
    specs = list(exp["topologies"])
    if override:
        wanted = set(override)
        specs = [s for s in specs if label_of(s) in wanted]
        if not specs:
            raise ValueError(f"没有匹配的拓扑：{override}")
    return specs


def _run_once(
    spec: Dict[str, Any],
    label: str,
    task: tasks_mod.Task,
    repeat: int,
    run_id: str,
    judge_enabled: bool,
) -> Dict[str, Any]:
    started = time.perf_counter()
    error = ""
    error_traceback = ""
    final = ""
    usage = accounting.empty_usage()
    node_outputs: Dict[str, str] = {}
    agents_total = 0

    try:
        topology = build(spec)
        result = topology.run(task.prompt)
        final = result.final or ""
        node_outputs = result.node_outputs or {}
        agents_total = len(result.agents)
        usage = accounting.collect(result.agents)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        # traceback 只落盘不刷屏：批量跑时逐条打印会让日志彻底不可读
        error_traceback = traceback.format_exc()

    latency_ms = int((time.perf_counter() - started) * 1000)

    grade = graders.Grade(score=None, passed=False, method="skipped", detail="")
    if not error:
        if task.grader == "judge" and not judge_enabled:
            grade.detail = "judge disabled by experiment config"
        else:
            grade = graders.grade(task, final)

    overlap = accounting.node_overlap(node_outputs, final) if not error else {}
    low_overlap = (
        accounting.low_overlap_nodes(node_outputs, final) if not error else []
    )

    record: Dict[str, Any] = {
        "run_id": run_id,
        "topology": label,
        "topology_name": spec.get("name"),
        "topology_config": spec.get("config", {}),
        "suite": task.suite,
        "task_id": task.id,
        "repeat": repeat,
        "ok": not error,
        "error": error,
        "quality": grade.score,
        "passed": bool(grade.passed),
        "grader": grade.method,
        "grader_detail": grade.detail,
        **accounting.summarize(usage),
        "judge_tokens": int(grade.judge_usage.get("total_tokens", 0) or 0),
        "judge_cost_usd": accounting.cost(grade.judge_usage, config.JUDGE_MODEL),
        "latency_ms": latency_ms,
        "agents_total": agents_total,
        "nodes": len(node_outputs),
        "node_overlap": overlap,
        "low_overlap_nodes": low_overlap,
        # 截断落盘：重合度争议时需要回看原文才能定性，不存就只能重跑
        "node_outputs": {
            name: (text or "")[:800] for name, text in node_outputs.items()
        },
        "final_chars": len(final),
        "final": final[:2000],
        "over_budget": usage.get("total_tokens", 0) > config.MAX_TOKENS_PER_TASK,
        "ts": datetime.now().isoformat(timespec="seconds"),
    }
    if error_traceback:
        record["error_traceback"] = error_traceback[-4000:]
    return record


# 网络抖动（DNS / 连接 / 限流）与模型拒绝不是一回事：前者重试是安全的，
# 因为没有任何响应被当成结果写入，不会给指标引入偏差。
TRANSIENT_MARKERS = (
    "networkconnectionerror",
    "apiconnectionerror",
    "connecterror",
    "getaddrinfo",
    "connection error",
    "timeout",
    "ratelimit",
    "rate limit",
    "temporarily unavailable",
)

MAX_ATTEMPTS = 3


def _is_transient(error: str) -> bool:
    lowered = (error or "").lower()
    return any(marker in lowered for marker in TRANSIENT_MARKERS)


def _execute_one(
    spec: Dict[str, Any],
    label: str,
    task: tasks_mod.Task,
    repeat: int,
    run_id: str,
    judge_enabled: bool,
) -> Dict[str, Any]:
    """跑一次拓扑，网络类错误自动重试。

    注意：重试前已消耗的 token 拿不回来（异常路径拿不到 agent 引用），
    因此记录里的 token 是最后一次尝试的账，略低于真实花费。
    """
    record = _run_once(spec, label, task, repeat, run_id, judge_enabled)
    attempts = 1
    while (
        not record["ok"]
        and attempts < MAX_ATTEMPTS
        and _is_transient(record["error"])
    ):
        wait = 5 * attempts
        print(
            f"    瞬时错误，{wait}s 后重试 ({attempts + 1}/{MAX_ATTEMPTS})："
            f"{record['error'][:100]}"
        )
        time.sleep(wait)
        record = _run_once(spec, label, task, repeat, run_id, judge_enabled)
        attempts += 1
    record["attempts"] = attempts
    return record


def run_experiment(
    exp_path: Path,
    limit: Optional[int] = None,
    suites: Optional[List[str]] = None,
    topologies: Optional[List[str]] = None,
    repeats: Optional[int] = None,
    judge_enabled: bool = True,
    dry_run: bool = False,
) -> Optional[Path]:
    silence()

    exp = load_experiment(exp_path)
    specs = _select_topologies(exp, topologies)
    suite_names = _select_suites(exp, suites)
    repeat_count = max(1, int(repeats or exp.get("repeats", 1)))
    judge_enabled = judge_enabled and bool(
        (exp.get("judge") or {}).get("enabled", True)
    )

    task_sets: Dict[str, List[tasks_mod.Task]] = {}
    for name in suite_names:
        items = tasks_mod.load_suite(name)
        task_sets[name] = items[:limit] if limit else items

    total = len(specs) * repeat_count * sum(len(v) for v in task_sets.values())

    if dry_run:
        print(f"实验      : {exp['id']}")
        print(f"模型      : {config.MODEL} / judge {config.JUDGE_MODEL}")
        print(f"repeats   : {repeat_count}     judge: {'on' if judge_enabled else 'off'}")
        print(f"拓扑      : {', '.join(label_of(s) for s in specs)}")
        for name, items in task_sets.items():
            graders_used = sorted({t.grader for t in items})
            print(f"任务集    : {name} ({len(items)} 条, 评分器={','.join(graders_used)})")
        for spec in specs:
            build(spec)  # 构造即校验配置，不触发任何调用
        print(f"预计调用  : {total} 次拓扑执行（不包含 judge）")
        print("dry-run 通过：配置、拓扑、任务集均可加载。")
        return None

    run_id = f"{exp['id']}-{datetime.now():%Y%m%d-%H%M%S}"
    run_dir = config.RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    meta: Dict[str, Any] = {
        "run_id": run_id,
        "experiment": exp["id"],
        "experiment_name": exp.get("name", ""),
        "experiment_file": exp["_path"],
        "hypothesis": exp.get("hypothesis", ""),
        "decision_rule": exp.get("decision_rule", {}),
        "repeats": repeat_count,
        "judge_enabled": judge_enabled,
        "suites": {k: len(v) for k, v in task_sets.items()},
        "topologies": [label_of(s) for s in specs],
        "started_at": datetime.now().isoformat(timespec="seconds"),
        **config.describe(),
    }
    (run_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"run_id    : {run_id}")
    print(f"run_dir   : {run_dir}")
    print(f"计划执行  : {total} 次\n")

    index = 0
    with (run_dir / "records.jsonl").open("w", encoding="utf-8") as handle:
        for spec in specs:
            label = label_of(spec)
            for suite_name, items in task_sets.items():
                for task in items:
                    for repeat in range(repeat_count):
                        index += 1
                        record = _execute_one(
                            spec, label, task, repeat, run_id, judge_enabled
                        )
                        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                        handle.flush()

                        status = "ok" if record["ok"] else "ERR"
                        quality = (
                            f"{record['quality']:.2f}"
                            if record["quality"] is not None
                            else "-"
                        )
                        print(
                            f"[{index}/{total}] {label:<14} {suite_name:<14} "
                            f"{task.id:<12} q={quality:<5} "
                            f"tok={record['total_tokens']:<6} "
                            f"{record['latency_ms'] / 1000:5.1f}s {status}"
                        )

                        if not record["ok"]:
                            with (run_dir / "errors.log").open(
                                "a", encoding="utf-8"
                            ) as err:
                                err.write(
                                    f"{task.id} / {label} / repeat={repeat} "
                                    f"/ attempts={record.get('attempts', 1)}\n"
                                    f"{record['error']}\n"
                                    f"{record.get('error_traceback', '')}\n\n"
                                )

    meta["finished_at"] = datetime.now().isoformat(timespec="seconds")
    (run_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    summary = report.write(run_dir, meta)
    print("\n" + summary)
    return run_dir


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Swarm 编排对照实验执行器",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python -m swarmlab.runner --exp experiments/E01_single_vs_fanout/experiment.yaml --dry-run\n"
            "  python -m swarmlab.runner --exp experiments/E01_single_vs_fanout/experiment.yaml --limit 2\n"
        ),
    )
    parser.add_argument("--exp", required=True, type=Path, help="实验 yaml 路径")
    parser.add_argument("--limit", type=int, default=None, help="每个任务集只跑前 N 条")
    parser.add_argument("--suite", default=None, help="逗号分隔的任务集名，覆盖 yaml")
    parser.add_argument("--topology", default=None, help="逗号分隔的拓扑 label，覆盖 yaml")
    parser.add_argument("--repeats", type=int, default=None, help="覆盖 yaml 的 repeats")
    parser.add_argument("--no-judge", action="store_true", help="关闭 judge 评分")
    parser.add_argument("--dry-run", action="store_true", help="只校验配置，不调模型")
    args = parser.parse_args()

    run_experiment(
        exp_path=args.exp,
        limit=args.limit,
        suites=args.suite.split(",") if args.suite else None,
        topologies=args.topology.split(",") if args.topology else None,
        repeats=args.repeats,
        judge_enabled=not args.no_judge,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
