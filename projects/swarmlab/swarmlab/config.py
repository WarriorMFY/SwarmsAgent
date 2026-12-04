"""集中配置：模型、目录、预算、价格表。

workspace 布局（本仓库根）：

    <workspace>/doc/.env           共享配置（Key / 模型 / 预算）
    <workspace>/doc/pricing.json   价格表
    <workspace>/projects/<name>/   一个项目一个目录

本包属于 `projects/swarmlab`（L2 编排框架项目）。
配置从 workspace 的 `doc/` 显式加载，不依赖当前工作目录；
同时允许项目级覆盖：`projects/swarmlab/.env` 优先于 `doc/.env`。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, Optional

from dotenv import load_dotenv

PACKAGE_DIR = Path(__file__).resolve().parent  # projects/swarmlab/swarmlab
PROJECT_DIR = PACKAGE_DIR.parent  # projects/swarmlab


def _locate_workspace(start: Path) -> Path:
    """向上查找 workspace 根：含 `doc/` 或 `AGENTS.md` 的目录。

    找不到时退回项目目录——此时只读系统环境变量，方便把框架单独拷出去用。
    """
    for candidate in (start, *start.parents):
        if (candidate / "doc").is_dir() or (candidate / "AGENTS.md").is_file():
            return candidate
    return PROJECT_DIR


WORKSPACE_ROOT = _locate_workspace(PACKAGE_DIR)
DOC_DIR = WORKSPACE_ROOT / "doc"

# 项目级 .env 优先；load_dotenv 默认不覆盖已存在的环境变量，所以先加载者胜
ENV_FILE: Optional[Path] = None
for _candidate in (PROJECT_DIR / ".env", DOC_DIR / ".env"):
    if _candidate.is_file():
        load_dotenv(_candidate)
        ENV_FILE = _candidate
        break

# ── 模型 ────────────────────────────────────────────────────────────
# 候选模型统一由 .env 控制，实验中途禁止修改。
MODEL = os.getenv("SWARMS_MODEL", "deepseek-flash")
# 评判用独立模型：与被评模型分离，避免自评偏好。
JUDGE_MODEL = os.getenv("SWARMS_JUDGE_MODEL") or os.getenv(
    "SWARMS_MODEL_LIGHT", MODEL
)
TEMPERATURE = float(os.getenv("SWARMS_TEMPERATURE", "0"))

# ── 目录 ────────────────────────────────────────────────────────────
# 数据目录跟随项目：runs / tasks / experiments / findings 都是项目资产
RUNS_DIR = PROJECT_DIR / "runs"
TASKS_DIR = PROJECT_DIR / "tasks"
SUITES_DIR = TASKS_DIR / "suites"
EXPERIMENTS_DIR = PROJECT_DIR / "experiments"
FINDINGS_DIR = PROJECT_DIR / "findings"

# ── 预算保护 ────────────────────────────────────────────────────────
# 单条任务（含所有 agent 的往返）允许的最大 token 数，超出只标记不中断。
MAX_TOKENS_PER_TASK = int(os.getenv("SWARMS_MAX_TOKENS_PER_TASK", "30000"))

PRICING_FILE = next(
    (
        path
        for path in (PROJECT_DIR / "pricing.json", DOC_DIR / "pricing.json")
        if path.is_file()
    ),
    DOC_DIR / "pricing.json",
)


def load_pricing() -> Dict[str, Dict[str, float]]:
    """读取 pricing.json；文件不存在或格式异常时返回空表。

    格式：{"<model>": {"input_per_mtok": 0.0, "output_per_mtok": 0.0}}
    价格未配置时 cost 记为 None，报告里显示为 "-"，绝不假装是 0。
    """
    if not PRICING_FILE.exists():
        return {}
    try:
        data = json.loads(PRICING_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def cost_usd(model: str, usage: dict) -> Optional[float]:
    """按 pricing.json 计算单次运行成本；未配置价格返回 None。"""
    prices = load_pricing().get(model)
    if not prices:
        return None
    price_in = prices.get("input_per_mtok", 0.0)
    price_out = prices.get("output_per_mtok", 0.0)
    if not price_in and not price_out:
        return None
    # reasoning_tokens 通常按输出计费，已包含在 total 内，单独不重复计价
    input_tokens = usage.get("input_tokens", 0) + usage.get("cached_tokens", 0)
    output_tokens = usage.get("output_tokens", 0)
    return (
        input_tokens / 1_000_000 * price_in
        + output_tokens / 1_000_000 * price_out
    )


def describe() -> Dict[str, object]:
    """运行环境快照，写入 runs/<run_id>/meta.json 以便事后复现。"""
    return {
        "model": MODEL,
        "judge_model": JUDGE_MODEL,
        "temperature": TEMPERATURE,
        "max_tokens_per_task": MAX_TOKENS_PER_TASK,
        "workspace_dir": os.getenv("WORKSPACE_DIR", ""),
        "project_dir": str(PROJECT_DIR),
        "workspace_root": str(WORKSPACE_ROOT),
        "env_file": str(ENV_FILE) if ENV_FILE else "",
    }
