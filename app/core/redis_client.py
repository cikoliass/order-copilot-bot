import json
import logging
import time
import uuid
from typing import Any, Optional
import redis.asyncio as aioredis
from redis.exceptions import RedisError
from app.core.config import settings
from app.core.security import mask_url_credentials, sanitize_error_msg

logger = logging.getLogger(__name__)

REDIS_SOCKET_TIMEOUT_SEC = 2.0
REDIS_RECONNECT_TIMEOUT_SEC = 0.5
REDIS_RECONNECT_INTERVAL_SEC = 15.0
REDIS_MAX_RECONNECT_INTERVAL_SEC = 120.0
DEFAULT_LOCK_TTL_SEC = 60
DEFAULT_DRAFT_TTL_SEC = 86400
DEFAULT_DEDUP_TTL_SEC = 300
DEFAULT_RATE_LIMIT_MAX_REQUESTS = 30
DEFAULT_RATE_LIMIT_WINDOW_SEC = 60

MAX_FALLBACK_ENTRIES = 5000
MAX_EXPIRED_DRAFT_EVICT_BATCH = 1000
MAX_OLD_DRAFT_EVICT_BATCH = 500
MAX_EXPIRED_RATE_LIMIT_EVICT_BATCH = 1000
MAX_HELD_LOCKS_TRACKED = 5000

STOP_LIST_KEY = "catalog:stop_list"
STOCKS_KEY = "catalog:stocks"
DRAFT_KEY_PREFIX = "order:draft:"
RATE_LIMIT_KEY_PREFIX = "rate_limit:"

LUA_RELEASE_LOCK = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


class RedisClient:
    """Пул соединений с Redis с поддержкой распределенных локов и кэширования сессий."""

    def __init__(self, url: str) -> None:
        self.url = url
        self._redis: Optional[aioredis.Redis] = None
        self._in_memory_fallback: dict[str, Any] = {}
        # lock_key -> (token, expire_at)
        self._in_memory_locks: dict[str, tuple[str, float]] = {}
        # lock_key -> token used by this client instance
        self._held_lock_tokens: dict[str, str] = {}
        self._use_fallback = False
        self._last_reconnect_attempt = 0.0
        self._reconnect_interval = REDIS_RECONNECT_INTERVAL_SEC
        self._reconnecting = False

    async def _try_reconnect(self) -> None:
        """Попытка переподключения к Redis с экспоненциальным backoff, без блокировки запросов."""
        if not self._use_fallback or self._reconnecting:
            return
        now = time.time()
        if now - self._last_reconnect_attempt < self._reconnect_interval:
            return
        self._last_reconnect_attempt = now
        self._reconnecting = True
        try:
            probe = aioredis.from_url(
                self.url,
                encoding="utf-8",
                decode_responses=True,
                socket_timeout=REDIS_RECONNECT_TIMEOUT_SEC,
                socket_connect_timeout=REDIS_RECONNECT_TIMEOUT_SEC,
            )
            try:
                await probe.ping()
            except Exception:
                try:
                    await probe.aclose()
                except Exception:
                    pass
                raise
            if self._redis is not None:
                try:
                    await self._redis.aclose()
                except Exception:
                    pass
            self._redis = aioredis.from_url(
                self.url,
                encoding="utf-8",
                decode_responses=True,
                socket_timeout=REDIS_SOCKET_TIMEOUT_SEC,
                socket_connect_timeout=REDIS_SOCKET_TIMEOUT_SEC,
            )
            await probe.aclose()
            self._use_fallback = False
            self._reconnect_interval = REDIS_RECONNECT_INTERVAL_SEC
            logger.info("Подключение к Redis восстановлено: %s", mask_url_credentials(self.url))
        except (RedisError, OSError, ValueError) as exc:
            self._reconnect_interval = min(self._reconnect_interval * 2.0, REDIS_MAX_RECONNECT_INTERVAL_SEC)
            logger.debug("Переподключение к Redis не удалось: %s", sanitize_error_msg(exc))
        finally:
            self._reconnecting = False

    async def _get_active_redis(self) -> Optional[aioredis.Redis]:
        await self._try_reconnect()
        if not self._use_fallback and self._redis is not None:
            return self._redis
        return None

    def _evict_expired_locks(self, now: float) -> None:
        if len(self._in_memory_locks) <= MAX_HELD_LOCKS_TRACKED:
            return
        expired = [k for k, (_, exp) in self._in_memory_locks.items() if exp <= now]
        for key in expired:
            self._in_memory_locks.pop(key, None)
            self._held_lock_tokens.pop(key, None)

    def _evict_stale_drafts(self, now: float) -> None:
        """Безопасное вытеснение ТОЛЬКО черновиков для защиты от OOM/DoS."""
        if len(self._in_memory_fallback) <= MAX_FALLBACK_ENTRIES:
            return
        expired_drafts = [
            k for k, v in self._in_memory_fallback.items()
            if k.startswith(DRAFT_KEY_PREFIX) and isinstance(v, tuple) and len(v) == 2 and v[1] < now
        ]
        for ek in expired_drafts[:MAX_EXPIRED_DRAFT_EVICT_BATCH]:
            self._in_memory_fallback.pop(ek, None)
        if len(self._in_memory_fallback) > MAX_FALLBACK_ENTRIES:
            draft_keys = [k for k in self._in_memory_fallback if k.startswith(DRAFT_KEY_PREFIX)]
            for old_k in draft_keys[:MAX_OLD_DRAFT_EVICT_BATCH]:
                self._in_memory_fallback.pop(old_k, None)

    async def connect(self) -> None:
        try:
            self._redis = aioredis.from_url(
                self.url,
                encoding="utf-8",
                decode_responses=True,
                socket_timeout=REDIS_SOCKET_TIMEOUT_SEC,
                socket_connect_timeout=REDIS_SOCKET_TIMEOUT_SEC,
            )
            await self._redis.ping()
            self._use_fallback = False
            self._reconnect_interval = REDIS_RECONNECT_INTERVAL_SEC
            logger.info("Успешное подключение к Redis: %s", mask_url_credentials(self.url))
        except (RedisError, OSError, ValueError) as exc:
            self._use_fallback = True
            self._last_reconnect_attempt = time.time()
            self._reconnect_interval = REDIS_RECONNECT_INTERVAL_SEC
            if self._redis is not None:
                try:
                    await self._redis.aclose()
                except Exception:
                    pass
                self._redis = None
            logger.warning(
                "Redis недоступен (%s). Переключение на встроенный in-memory fallback: %s",
                mask_url_credentials(self.url),
                sanitize_error_msg(exc),
            )

    async def close(self) -> None:
        if self._redis and not self._use_fallback:
            try:
                await self._redis.aclose()
            except (RedisError, OSError) as exc:
                logger.warning("Ошибка закрытия соединения с Redis: %s", sanitize_error_msg(exc))

    async def ping(self) -> bool:
        client = await self._get_active_redis()
        if not client:
            return False
        try:
            return bool(await client.ping())
        except (RedisError, OSError):
            return False

    async def acquire_lock(self, key: str, timeout: int = DEFAULT_LOCK_TTL_SEC, lock_token: Optional[str] = None) -> bool:
        """
        Атомарный distributed lock с уникальным токеном владения.
        Возвращает True, если лок успешно взят, иначе False.
        """
        client = await self._get_active_redis()
        lock_key = f"lock:{key}"
        token = lock_token or str(uuid.uuid4())

        if client:
            try:
                acquired = await client.set(lock_key, token, nx=True, ex=timeout)
                if acquired:
                    if lock_token is None:
                        if len(self._held_lock_tokens) >= MAX_HELD_LOCKS_TRACKED:
                            oldest_key = next(iter(self._held_lock_tokens))
                            self._held_lock_tokens.pop(oldest_key, None)
                        self._held_lock_tokens[lock_key] = token
                    return True
                return False
            except (RedisError, OSError) as exc:
                logger.warning("Сбой Redis при acquire_lock: %s. Используем fallback-лок.", sanitize_error_msg(exc))

        now = time.time()
        self._evict_expired_locks(now)
        if lock_key in self._in_memory_locks:
            _, expire_at = self._in_memory_locks[lock_key]
            if now < expire_at:
                return False

        self._in_memory_locks[lock_key] = (token, now + timeout)
        if lock_token is None:
            if len(self._held_lock_tokens) >= MAX_HELD_LOCKS_TRACKED:
                oldest_key = next(iter(self._held_lock_tokens))
                self._held_lock_tokens.pop(oldest_key, None)
            self._held_lock_tokens[lock_key] = token
        return True

    async def release_lock(self, key: str, lock_token: Optional[str] = None) -> None:
        """Безопасное освобождение распределенного лока (синхронно в Redis и локальном кэше)."""
        client = await self._get_active_redis()
        lock_key = f"lock:{key}"
        held_local = self._held_lock_tokens.get(lock_key)
        token = lock_token or held_local
        if not token:
            return
        if held_local == token:
            self._held_lock_tokens.pop(lock_key, None)

        if lock_key in self._in_memory_locks:
            held_token, _ = self._in_memory_locks[lock_key]
            if held_token == token:
                self._in_memory_locks.pop(lock_key, None)

        if client:
            try:
                await client.eval(LUA_RELEASE_LOCK, 1, lock_key, token)
            except (RedisError, OSError) as exc:
                logger.warning("Сбой Redis при release_lock: %s", sanitize_error_msg(exc))

    async def set_order_draft(self, session_id: str, data: dict[str, Any], ttl: int = DEFAULT_DRAFT_TTL_SEC) -> None:
        """Сохранение черновика заказа сессии в Redis с защитой от переполнения памяти."""
        client = await self._get_active_redis()
        key = f"{DRAFT_KEY_PREFIX}{session_id}"
        serialized = json.dumps(data, ensure_ascii=False)
        if client:
            try:
                await client.set(key, serialized, ex=ttl)
                return
            except (RedisError, OSError) as exc:
                logger.warning("Сбой Redis при сохранении черновика: %s", sanitize_error_msg(exc))

        now = time.time()
        self._in_memory_fallback[key] = (serialized, now + ttl)
        self._evict_stale_drafts(now)

    async def get_order_draft(self, session_id: str) -> Optional[dict[str, Any]]:
        """Получение сохраненного черновика заказа."""
        client = await self._get_active_redis()
        key = f"{DRAFT_KEY_PREFIX}{session_id}"
        if client:
            try:
                raw = await client.get(key)
                return json.loads(raw) if raw else None
            except (RedisError, OSError, json.JSONDecodeError) as exc:
                logger.warning("Сбой Redis при чтении черновика: %s", sanitize_error_msg(exc))

        item = self._in_memory_fallback.get(key)
        if not item:
            return None
        raw, expire_at = item
        if time.time() > expire_at:
            self._in_memory_fallback.pop(key, None)
            return None
        return json.loads(raw)

    async def clear_order_draft(self, session_id: str) -> None:
        """Удаление черновика заказа после подтверждения или отмены."""
        client = await self._get_active_redis()
        key = f"{DRAFT_KEY_PREFIX}{session_id}"
        if client:
            try:
                await client.delete(key)
                return
            except (RedisError, OSError) as exc:
                logger.warning("Сбой Redis при удалении черновика: %s", sanitize_error_msg(exc))

        self._in_memory_fallback.pop(key, None)

    async def check_and_set_dedup(self, update_key: str, ttl_sec: int = DEFAULT_DEDUP_TTL_SEC) -> bool:
        """Возвращает True, если апдейт УЖЕ обрабатывался (дубликат)."""
        client = await self._get_active_redis()
        key = f"dedup:upd:{update_key}"
        if client:
            try:
                created = await client.set(key, "1", nx=True, ex=ttl_sec)
                return not bool(created)
            except (RedisError, OSError) as exc:
                logger.warning("Сбой Redis при дедупликации апдейта: %s", sanitize_error_msg(exc))
        return False

    async def add_stop_list_item(self, sku_id: str) -> None:
        client = await self._get_active_redis()
        if client:
            try:
                await client.sadd(STOP_LIST_KEY, str(sku_id))
                return
            except (RedisError, OSError) as exc:
                logger.warning("Сбой Redis при добавлении в стоп-лист: %s", sanitize_error_msg(exc))
        self._in_memory_fallback.setdefault(STOP_LIST_KEY, set()).add(str(sku_id))

    async def remove_stop_list_item(self, sku_id: str) -> None:
        client = await self._get_active_redis()
        if client:
            try:
                await client.srem(STOP_LIST_KEY, str(sku_id))
                return
            except (RedisError, OSError) as exc:
                logger.warning("Сбой Redis при удалении из стоп-листа: %s", sanitize_error_msg(exc))
        stop_set = self._in_memory_fallback.get(STOP_LIST_KEY)
        if isinstance(stop_set, set):
            stop_set.discard(str(sku_id))

    async def get_stop_list(self) -> set[str]:
        client = await self._get_active_redis()
        if client:
            try:
                members = await client.smembers(STOP_LIST_KEY)
                return set(members or [])
            except (RedisError, OSError) as exc:
                logger.warning("Сбой Redis при чтении стоп-листа: %s", sanitize_error_msg(exc))
        res = self._in_memory_fallback.get(STOP_LIST_KEY)
        return set(res) if isinstance(res, set) else set()

    async def set_stock_override(self, sku_id: str, qty: float) -> None:
        client = await self._get_active_redis()
        if client:
            try:
                await client.hset(STOCKS_KEY, str(sku_id), str(qty))
                return
            except (RedisError, OSError) as exc:
                logger.warning("Сбой Redis при обновлении остатка: %s", sanitize_error_msg(exc))
        self._in_memory_fallback.setdefault(STOCKS_KEY, {})[str(sku_id)] = qty

    async def get_stock_overrides(self) -> dict[str, float]:
        client = await self._get_active_redis()
        if client:
            try:
                raw_dict = await client.hgetall(STOCKS_KEY)
                return {k: float(v) for k, v in raw_dict.items()}
            except (RedisError, OSError, ValueError) as exc:
                logger.warning("Сбой Redis при чтении остатков: %s", sanitize_error_msg(exc))
        res = self._in_memory_fallback.get(STOCKS_KEY)
        return dict(res) if isinstance(res, dict) else {}

    async def check_rate_limit(
        self,
        key: str,
        max_requests: int = DEFAULT_RATE_LIMIT_MAX_REQUESTS,
        window_sec: int = DEFAULT_RATE_LIMIT_WINDOW_SEC,
    ) -> bool:
        """Rate-limiting по скользящему окну (Sliding Window Log) в Redis / fallback."""
        client = await self._get_active_redis()
        rl_key = f"{RATE_LIMIT_KEY_PREFIX}{key}"
        now = time.time()
        if client:
            try:
                pipe = client.pipeline()
                pipe.zremrangebyscore(rl_key, 0, now - window_sec)
                pipe.zadd(rl_key, {f"{now}:{uuid.uuid4().hex[:8]}": now})
                pipe.zcard(rl_key)
                pipe.expire(rl_key, window_sec)
                results = await pipe.execute()
                return int(results[2]) <= max_requests
            except (RedisError, OSError) as exc:
                logger.warning("Сбой Redis при проверке rate limit: %s", sanitize_error_msg(exc))

        bucket = self._in_memory_fallback.setdefault(rl_key, [])
        if isinstance(bucket, list):
            cutoff = now - window_sec
            filtered = [ts for ts in bucket if ts > cutoff]
            allowed = len(filtered) < max_requests
            if allowed:
                filtered.append(now)
            self._in_memory_fallback[rl_key] = filtered
            if len(self._in_memory_fallback) > MAX_FALLBACK_ENTRIES:
                stale_keys = [
                    k for k, v in self._in_memory_fallback.items()
                    if k.startswith(RATE_LIMIT_KEY_PREFIX) and isinstance(v, list) and (not v or v[-1] <= cutoff)
                ]
                for sk in stale_keys[:MAX_EXPIRED_RATE_LIMIT_EVICT_BATCH]:
                    self._in_memory_fallback.pop(sk, None)
            return allowed
        return True


redis_client = RedisClient(settings.REDIS_URL)
