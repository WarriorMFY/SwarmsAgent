"""BAT 启动入口。

    python server.py                 # http://127.0.0.1:8787
    python server.py --reload        # 调试用
    python server.py --port 9000

网页即总纲里的「公共通讯工具」，客户与研发团队只在这里交互。
"""

from __future__ import annotations

import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

# 允许直接 `python server.py` 运行：把本项目目录放进 sys.path
PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import uvicorn  # noqa: E402

from bat import config  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="BoxAgentTeam 最小原型")
    parser.add_argument("--host", default=config.HOST)
    parser.add_argument("--port", type=int, default=config.PORT)
    parser.add_argument("--reload", action="store_true", help="代码变更自动重载")
    args = parser.parse_args()

    # 日志双写：控制台给人看，文件给事后查（2MB 轮转，留 3 代）
    handlers: list = [logging.StreamHandler()]
    try:
        config.ensure_dirs()
        handlers.append(
            RotatingFileHandler(
                config.LOG_FILE, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
        )
    except OSError:  # 目录只读时不能因为日志就起不来
        pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )
    config.ensure_dirs()

    logging.getLogger("bat").warning(
        "BAT v%s 启动中：http://%s:%s/  （自检：python -m bat.cli health / probe / diag）",
        config.VERSION,
        args.host,
        args.port,
    )

    uvicorn.run(
        "bat.web:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
    )


if __name__ == "__main__":
    main()
