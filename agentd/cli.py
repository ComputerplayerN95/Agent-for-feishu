"""命令行入口：agentd {serve,worker,migrate,version}。"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from . import __version__
from .config import Settings


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        stream=sys.stdout,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentd", description="飞书 Agent 守护进程")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="启动长连接与健康检查端点")

    worker = sub.add_parser("worker", help="从仓库拉任务、执行后推送到结果分支")
    worker.add_argument("--once", action="store_true", help="只跑一轮就退出")
    worker.add_argument("--dry-run", action="store_true", help="只生成文件，不提交不推送")
    worker.add_argument("--poll", type=float, default=None, help="空闲时的轮询间隔（秒）")
    worker.add_argument(
        "--repo",
        default=None,
        help="worker 专用的 git 克隆路径（覆盖 AGENTD_WORKER_REPO）",
    )

    sub.add_parser("migrate", help="初始化 SQLite 表结构后退出（幂等）")
    sub.add_parser("version", help="打印版本并退出")
    return parser


async def _run_worker(settings: Settings, args: argparse.Namespace) -> int:
    from .llm import LlmClient
    from .worker import GitWorker

    if args.repo:
        settings.worker_repo = Path(args.repo).expanduser()

    llm = LlmClient(settings)
    try:
        worker = GitWorker(settings, llm, dry_run=args.dry_run)
        if args.once:
            handled = await worker.run_once()
            print(f"worker: 处理了 {handled} 个任务")
            return handled
        await worker.run_forever(args.poll)
        return 0
    finally:
        await llm.aclose()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "version":
        print(f"agentd {__version__}")
        return 0

    settings = Settings()
    _configure_logging(settings.log_level)

    if args.command == "migrate":
        from .store import Store

        store = Store(settings.db_path)
        store.connect()
        store.close()
        print(f"migrate: ok ({settings.db_path})")
        return 0

    if args.command == "worker":
        from .worker import WorkerError

        try:
            asyncio.run(_run_worker(settings, args))
        except WorkerError as exc:
            print(f"worker: {exc}", file=sys.stderr)
            return 1
        return 0

    import uvicorn

    from .app import create_app
    from .runtime import Runtime

    runtime = Runtime(settings)
    uvicorn.run(
        create_app(runtime),
        host=settings.http_host,
        port=settings.http_port,
        log_level=settings.log_level.lower(),
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
