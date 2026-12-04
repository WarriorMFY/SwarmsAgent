"""任务集加载。

任务以 JSONL 存放，一行一个任务，字段：

    id            必填，任务唯一标识
    prompt        必填，送入拓扑的原始任务
    grader        exact | keywords | judge（默认 judge）
    expect        grader=exact 时的标准答案
    keywords      grader=keywords 时的关键点列表
    min_keywords  grader=keywords 的通过阈值（默认 0.6）
    rubric        grader=judge 时的评分标准
    note          备注，仅作说明
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from swarmlab import config

GRADERS = ("exact", "keywords", "judge")


@dataclass(frozen=True)
class Task:
    id: str
    suite: str
    prompt: str
    grader: str = "judge"
    expect: Optional[str] = None
    keywords: Tuple[str, ...] = field(default_factory=tuple)
    min_keywords: float = 0.6
    rubric: Optional[str] = None
    note: str = ""


def suite_files() -> List[Path]:
    if not config.SUITES_DIR.exists():
        return []
    return sorted(config.SUITES_DIR.glob("*.jsonl"))


def suite_names() -> List[str]:
    return [path.stem for path in suite_files()]


def load_suite(name: str) -> List[Task]:
    """读取 tasks/suites/<name>.jsonl 并做字段校验。"""
    path = config.SUITES_DIR / f"{name}.jsonl"
    if not path.exists():
        raise FileNotFoundError(
            f"任务集不存在：{path}\n可用任务集：{', '.join(suite_names()) or '（空）'}"
        )

    tasks: List[Task] = []
    for line_no, raw in enumerate(_iter_jsonl(path), start=1):
        if "id" not in raw or "prompt" not in raw:
            raise ValueError(f"{path.name}:{line_no} 缺少 id 或 prompt 字段")

        grader = raw.get("grader", "judge")
        if grader not in GRADERS:
            raise ValueError(
                f"{path.name}:{line_no} grader='{grader}' 不合法，可用：{GRADERS}"
            )
        if grader == "exact" and not raw.get("expect"):
            raise ValueError(f"{path.name}:{line_no} grader=exact 必须提供 expect")
        if grader == "judge" and not raw.get("rubric"):
            raise ValueError(f"{path.name}:{line_no} grader=judge 必须提供 rubric")

        tasks.append(
            Task(
                id=str(raw["id"]),
                suite=raw.get("suite", name),
                prompt=str(raw["prompt"]),
                grader=grader,
                expect=raw.get("expect"),
                keywords=tuple(raw.get("keywords", ())),
                min_keywords=float(raw.get("min_keywords", 0.6)),
                rubric=raw.get("rubric"),
                note=raw.get("note", ""),
            )
        )

    if not tasks:
        raise ValueError(f"任务集为空：{path}")
    return tasks


def _iter_jsonl(path: Path) -> Iterator[dict]:
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        yield json.loads(stripped)
