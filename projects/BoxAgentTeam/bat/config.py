"""BAT 最小原型的集中配置。

workspace 布局沿用仓库约定：

    <workspace>/doc/.env                     共享 Key / 模型
    <workspace>/projects/<name>/             一个项目一个目录
    <workspace>/projects/BoxAgentTeam/.env   项目级覆盖（优先于 doc/.env）

配置从 workspace 的 doc/ 显式加载，不依赖当前工作目录。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

PACKAGE_DIR = Path(__file__).resolve().parent  # projects/BoxAgentTeam/bat
PROJECT_DIR = PACKAGE_DIR.parent  # projects/BoxAgentTeam


def _locate_workspace(start: Path) -> Path:
    """向上查找 workspace 根。

    判据优先「含 doc/.env」，其次「含 AGENTS.md」：
    只看 doc/ 目录会把项目自己的 doc/（存架构文档的地方）误认成根。
    """
    for candidate in (start, *start.parents):
        if (candidate / "doc" / ".env").is_file():
            return candidate
    for candidate in (start, *start.parents):
        if (candidate / "AGENTS.md").is_file():
            return candidate
    return PROJECT_DIR


WORKSPACE_ROOT = _locate_workspace(PACKAGE_DIR)
DOC_DIR = WORKSPACE_ROOT / "doc"

# 项目级 .env 优先；load_dotenv 默认不覆盖已有环境变量，所以先加载者胜
ENV_FILE: Optional[Path] = None
for _candidate in (PROJECT_DIR / ".env", DOC_DIR / ".env"):
    if _candidate.is_file():
        load_dotenv(_candidate)
        ENV_FILE = _candidate
        break

# ── 服务 ────────────────────────────────────────────────────────────
HOST = os.getenv("BAT_HOST", "127.0.0.1")
PORT = int(os.getenv("BAT_PORT", "8787"))

# ── 前台客服 Agent（2.1）────────────────────────────────────────────
CS_NAME = os.getenv("BAT_CS_NAME", "前台客服")
# 客服必须跑在支持原生 function calling 的模型上，否则工具 schema 会被当成文本回显。
# 实测：swarms 的 deepseek-flash 路由不支持 tools；deepseek 官方通道支持。
CS_MODEL = os.getenv("BAT_MODEL") or "deepseek/deepseek-chat"
CS_TEMPERATURE = float(os.getenv("BAT_TEMPERATURE", "0.3"))
CS_MAX_REPLY_CHARS = int(os.getenv("BAT_CS_MAX_REPLY_CHARS", "400"))
# Agent 单次接待最多跑几轮：客服要追问 → 开单/写回工单 → 总结，至少留 3 轮余量
CS_MAX_LOOPS = int(os.getenv("BAT_CS_MAX_LOOPS", "4"))
# 同一条客户消息最多重试几次；超过就记一条系统消息并放过，避免死循环烧钱
CS_RETRY = int(os.getenv("BAT_CS_RETRY", "2"))
# 服务重启时回灌多少条历史给 Agent 当记忆
SEED_HISTORY = int(os.getenv("BAT_SEED_HISTORY", "40"))

# ── 研发节点（2.2）───────────────────────────────────
# 通讯纪律（总纲 2.0）：研发不回复用户、不感知网页，只能读工单、写交付物。
DEV_NAME = os.getenv("BAT_DEV_NAME", "研发")
DEV_MODEL = os.getenv("BAT_DEV_MODEL") or CS_MODEL
DEV_TEMPERATURE = float(os.getenv("BAT_DEV_TEMPERATURE", "0.2"))
# 研发要多轮调工具：写多个文件 → 打包交付 → 回写工单，轮数要比客服宽
DEV_MAX_LOOPS = int(os.getenv("BAT_DEV_MAX_LOOPS", "8"))
# 同一张工单最多重试几次；超过标 blocked，避免死循环烧钱
DEV_RETRY = int(os.getenv("BAT_DEV_RETRY", "2"))
# 单个交付物（内部文稿）内容上限，防止模型写成长篇小说
DEV_MAX_DELIVERABLE_CHARS = int(os.getenv("BAT_DEV_MAX_DELIVERABLE_CHARS", "8000"))
# 产品包里单个文件的内容上限，以及整个包最多几个文件
DEV_MAX_FILE_CHARS = int(os.getenv("BAT_DEV_MAX_FILE_CHARS", "30000"))
DEV_MAX_FILES = int(os.getenv("BAT_DEV_MAX_FILES", "8"))

# ── 监控与上下文 ────────────────────────────────────────────────────
# 客服的「监控」粒度：网页侧轮询间隔之外，后端按此间隔扫描未回复消息
MONITOR_INTERVAL = float(os.getenv("BAT_MONITOR_INTERVAL", "0.5"))
# 喂给 Agent 的最近消息条数（无状态调用，靠它维持上下文）
HISTORY_LIMIT = int(os.getenv("BAT_HISTORY_LIMIT", "10"))

# ── 目录 ────────────────────────────────────────────────────────────
DATA_DIR = PROJECT_DIR / "data"
WEB_DIR = PROJECT_DIR / "web"
MESSAGES_FILE = DATA_DIR / "messages.jsonl"
TICKETS_FILE = DATA_DIR / "tickets.jsonl"
# 对外可下载的成品：产品包压缩包，客户能直接拿走的只剩这里
DELIVERABLES_DIR = DATA_DIR / "deliverables"
# 产品包目录：一单一个，里面只放客户要用的软件（html/css/js）
PACKAGES_DIR = DATA_DIR / "packages"
# 内部文稿：需求说明书、设计笔记等，不对外、不进聊天流
INTERNAL_DIR = DATA_DIR / "internal"

# 单条消息长度上限，防止把整个文件粘进来
MAX_MESSAGE_CHARS = int(os.getenv("BAT_MAX_MESSAGE_CHARS", "2000"))


def ensure_dirs() -> None:
    """首次启动时补齐数据目录与消息文件。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DELIVERABLES_DIR.mkdir(parents=True, exist_ok=True)
    PACKAGES_DIR.mkdir(parents=True, exist_ok=True)
    INTERNAL_DIR.mkdir(parents=True, exist_ok=True)
    MESSAGES_FILE.touch(exist_ok=True)


def describe() -> dict:
    """运行环境快照，方便排查「为什么没回复」。"""
    return {
        "model": CS_MODEL,
        "dev_model": DEV_MODEL,
        "temperature": CS_TEMPERATURE,
        "max_loops": CS_MAX_LOOPS,
        "env_file": str(ENV_FILE) if ENV_FILE else "",
        "project_dir": str(PROJECT_DIR),
        "data_dir": str(DATA_DIR),
        "deliverables_dir": str(DELIVERABLES_DIR),
        "packages_dir": str(PACKAGES_DIR),
        "host": HOST,
        "port": PORT,
    }
