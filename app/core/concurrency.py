import asyncio
import logging
import time
from collections import OrderedDict, defaultdict
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Coroutine, Optional

logger = logging.getLogger(__name__)

DEFAULT_LOCK_POOL_MAXSIZE = 5000
DEFAULT_DEDUP_MAXSIZE = 15000
DEFAULT_DEDUP_TTL_SEC = 300.0
MAX_BACKGROUND_TASKS = 200

_background_tasks: set[asyncio.Task[Any]] = set()


def spawn_background_task(coro: Coroutine[Any, Any, Any]) -> Optional[asyncio.Task[Any]]:
    """Безопасный запуск фоновой корутины с лимитом пула и защитой от преждевременной сборки мусора (GC)."""
    if len(_background_tasks) >= MAX_BACKGROUND_TASKS:
        logger.warning(
            "Превышен лимит фоновых задач (%d/%d), входящая задача отброшена.",
            len(_background_tasks),
            MAX_BACKGROUND_TASKS,
        )
        coro.close()
        return None
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


async def wait_pending_inbound_tasks(timeout: float = 15.0) -> None:
    """Ожидание завершения активных обработчиков заказов перед закрытием соединений с БД и Redis."""
    if not _background_tasks:
        return
    logger.info("Ожидание завершения %d активных задач обработки заказов...", len(_background_tasks))
    _, pending = await asyncio.wait(list(_background_tasks), timeout=timeout)
    for task in pending:
        task.cancel()


class SessionLockManager:
    """Потокобезопасный пул блокировок сессий с подсчетом ссылок и защитой от гонок при вытеснении."""

    def __init__(self, maxsize: int = DEFAULT_LOCK_POOL_MAXSIZE) -> None:
        self._locks: OrderedDict[str, asyncio.Lock] = OrderedDict()
        self._refs: dict[str, int] = defaultdict(int)
        self._maxsize = maxsize

    def get_lock(self, session_id: str) -> asyncio.Lock:
        if session_id in self._locks:
            self._locks.move_to_end(session_id)
            return self._locks[session_id]

        if len(self._locks) >= self._maxsize:
            for key in list(self._locks.keys()):
                if not self._locks[key].locked() and self._refs.get(key, 0) == 0:
                    self._locks.pop(key, None)
                    self._refs.pop(key, None)
                    if len(self._locks) < self._maxsize:
                        break

        lock = asyncio.Lock()
        self._locks[session_id] = lock
        return lock

    @asynccontextmanager
    async def session_context(self, session_id: str) -> AsyncIterator[None]:
        lock = self.get_lock(session_id)
        self._refs[session_id] += 1
        try:
            async with lock:
                yield
        finally:
            remaining = self._refs[session_id] - 1
            if remaining <= 0:
                self._refs.pop(session_id, None)
            else:
                self._refs[session_id] = remaining

    def __getitem__(self, session_id: str) -> asyncio.Lock:
        return self.get_lock(session_id)


class BoundedTTLSet:
    """Кольцевой кэш дедупликации входящих обновлений со временем жизни TTL и фиксированной памятью."""

    def __init__(self, maxsize: int = DEFAULT_DEDUP_MAXSIZE, ttl_sec: float = DEFAULT_DEDUP_TTL_SEC) -> None:
        self._maxsize = maxsize
        self._ttl_sec = ttl_sec
        self._items: OrderedDict[str, float] = OrderedDict()

    def is_duplicate_and_add(self, key: str) -> bool:
        now = time.time()
        while self._items and next(iter(self._items.values())) < now:
            self._items.popitem(last=False)

        if key in self._items:
            return True

        if len(self._items) >= self._maxsize:
            self._items.popitem(last=False)

        self._items[key] = now + self._ttl_sec
        return False
