"""后台队列调度器：把「谁在后台跑、多久一次、超时怎么办」收拢到一处。

之前三条队列写在 web.lifespan 里，各一个 while True：新增一条队列要改三处
（函数、任务列表、间隔），单条卡住也没有超时边界。这里把队列变成**可注册的条目**：

    Scheduler([Job("reply", _drain_pending, 0.5, timeout=90)]).start()

带来的三件事：
- 扩展：加一个后台阶段 = 往列表里加一个 Job，不动调度代码；
- 健壮：每 tick 有超时（`asyncio.wait_for`），卡死的那一轮不会永久占住循环；
- 可观测：每 tick 都往 observe.queue() 记心跳，/api/diag 能看见「活着但一直报错」。

超时退出时线程还在跑（Python 线程无法强杀），但队列本身继续，不影响其它阶段；
代价是那一轮的结果没人接收，因此业务侧必须把「认领 → 完成」做得幂等。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Dict, List, Optional

from bat import observe

log = logging.getLogger("bat")


@dataclass
class Job:
    """一个后台阶段。interval 是空闲间隔，失败后按指数退避再上。"""

    name: str
    step: Callable[[], Awaitable[None]]
    interval: float
    timeout: float = 120.0
    max_delay: float = 10.0
    tasks: List[asyncio.Task] = field(default_factory=list)


class Scheduler:
    def __init__(self, jobs: Optional[List[Job]] = None) -> None:
        self.jobs: List[Job] = list(jobs or [])
        self._tasks: List[asyncio.Task] = []
        self._started_at = 0.0

    def add(self, job: Job) -> None:
        self.jobs.append(job)

    def start(self) -> None:
        """启动所有队列；重复调用是安全的（已启动就忽略）。"""
        if self._tasks:
            return
        self._started_at = time.time()
        for job in self.jobs:
            self._tasks.append(asyncio.create_task(self._run(job), name=f"bat.{job.name}"))
        log.warning("后台队列已启动：%s", ", ".join(j.name for j in self.jobs))

    async def stop(self) -> None:
        """取消并等待全部队列退出，给 lifespan 收尾用。"""
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()

    def running(self) -> bool:
        return bool(self._tasks) and not all(t.done() for t in self._tasks)

    async def _run(self, job: Job) -> None:
        failures = 0
        while True:
            began = time.time()
            ok, error = True, ""
            try:
                await asyncio.wait_for(job.step(), timeout=job.timeout)
                failures = 0
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                ok, error = False, f"timeout>{job.timeout:g}s"
                failures += 1
            except Exception as exc:  # 任何异常都不能让这条队列退出
                ok, error = False, f"{type(exc).__name__}: {exc}"
                failures += 1

            observe.queue(job.name, ok, round((time.time() - began) * 1000, 1), error)
            if not ok:
                log.warning("队列 %s 异常（连续 %s 次）：%s", job.name, failures, error)

            delay = job.interval
            if failures:
                # 连续失败就退避，别拿 0.5s 的间隔去撞同一个坏输入
                delay = min(job.interval * (2 ** min(failures, 4)), job.max_delay)
            await asyncio.sleep(delay)
