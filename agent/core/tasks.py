"""Executor de tarefas em segundo plano, sem dependência de aplicação."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Coroutine


class TaskRunner:
    """Mantém tarefas de fundo vivas, registrando falhas sem propagá-las.

    Usado pela memória, mas reutilizável para telemetria, consolidação, cache etc.
    """

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self._tasks: set[asyncio.Task[Any]] = set()
        self._log = logger or logging.getLogger("core.tasks")

    @property
    def pending(self) -> int:
        return len(self._tasks)

    def submit(self, name: str, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return task

    def _finished(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            self._log.warning("tarefa de fundo %s falhou: %s", task.get_name(), exc)

    async def wait_idle(self, timeout: float | None = None) -> bool:
        """Espera as tarefas atuais; ``False`` indica que o timeout venceu."""
        pending = set(self._tasks)
        if not pending:
            return True
        _done, still_pending = await asyncio.wait(pending, timeout=timeout)
        return not still_pending

    async def aclose(self, timeout: float = 2.0) -> None:
        pending = list(self._tasks)
        if pending:
            await asyncio.wait(pending, timeout=timeout)
        for task in pending:
            if not task.done():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
