import asyncio
import logging
from typing import Optional
from weakref import WeakKeyDictionary
import httpx

logger = logging.getLogger(__name__)

ClientKey = tuple[bool, Optional[str], bool]
_loop_clients: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[ClientKey, httpx.AsyncClient]] = WeakKeyDictionary()


def get_http_client(
    *,
    timeout: float = 10.0,
    verify: bool = True,
    proxy: Optional[str] = None,
    trust_env: bool = True,
) -> httpx.AsyncClient:
    """
    Возвращает переиспользуемый httpx.AsyncClient, привязанный к текущему event loop.
    Исключает повторные TCP/TLS рукопожатия в production и безопасен при смене циклов в тестах.
    """
    loop = asyncio.get_running_loop()
    pool = _loop_clients.setdefault(loop, {})
    key: ClientKey = (verify, proxy, trust_env)
    client = pool.get(key)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=timeout,
            verify=verify,
            proxy=proxy,
            trust_env=trust_env,
        )
        pool[key] = client
    return client


async def close_http_clients() -> None:
    """Закрывает все кэшированные HTTP-клиенты текущего event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    pool = _loop_clients.pop(loop, None)
    if not pool:
        return
    for client in pool.values():
        if not client.is_closed:
            try:
                await client.aclose()
            except Exception as exc:
                logger.warning("Ошибка закрытия HTTP-клиента: %s", exc)
