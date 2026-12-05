import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator
import httpx
from fastapi import FastAPI, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from app.api.gateway import (
    router as gateway_router,
    wait_pending_inbound_tasks,
)
from app.api.webapp import webapp_router
from app.core.config import settings
from app.core.database import engine, init_db, load_products_cache
from app.core.http import close_http_clients
from app.core.redis_client import redis_client
from app.core.security import FORBIDDEN_DEFAULT_SECRETS, MIN_PROD_WEBHOOK_SECRET_LEN, sanitize_error_msg
from app.services.bitrix_sync import sync_catalog_from_bitrix
from app.services.dispatcher import close_dispatcher_sessions
from app.services.integrations import run_outbox_worker
from app.services.matcher import catalog_matcher
from app.services.slang_dict import slang_dict
from app.services.polling import (
    run_max_polling_bridge as _run_max_polling_bridge,
    run_telegram_polling_bridge as _run_telegram_polling_bridge,
    run_vk_polling_bridge as _run_vk_polling_bridge,
    run_whatsapp_polling_bridge as _run_whatsapp_polling_bridge,
)
from app.services.tunnel import (
    run_tunnel_watchdog,
    should_auto_start_tunnel,
    start_cloudflared_tunnel,
    stop_cloudflared_tunnel,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("order_copilot")

BYTES_PER_MB = 1024 * 1024
SHUTDOWN_TASK_WAIT_SEC = 15.0
TELEGRAM_WEBHOOK_TIMEOUT_SEC = 10.0

_outbox_task: Any = None
_tg_task: Any = None
_vk_task: Any = None
_wa_task: Any = None
_max_task: Any = None
_tunnel_task: Any = None
_catalog_sync_task: Any = None


def _payload_too_large_response(detail: str) -> Response:
    return Response(
        content=json.dumps({"detail": detail}),
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        media_type="application/json",
    )


async def _register_telegram_webhook() -> None:
    wh_payload: dict[str, Any] = {"url": settings.TELEGRAM_WEBHOOK_URL}
    tg_secret = (settings.TELEGRAM_WEBHOOK_SECRET or settings.WEBHOOK_SECRET or "").strip()
    if tg_secret:
        wh_payload["secret_token"] = tg_secret
    try:
        async with httpx.AsyncClient(proxy=settings.TELEGRAM_PROXY, timeout=TELEGRAM_WEBHOOK_TIMEOUT_SEC) as client:
            res = await client.post(
                f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/setWebhook",
                json=wh_payload,
            )
            res_data = res.json()
            logger.info(
                "Telegram Webhook установлен: ok=%s, description=%s",
                res_data.get("ok"),
                res_data.get("description", ""),
            )
    except Exception as exc:
        safe_err = str(exc)
        if settings.TELEGRAM_BOT_TOKEN:
            safe_err = safe_err.replace(settings.TELEGRAM_BOT_TOKEN, "***BOT_TOKEN***")
        if settings.WEBHOOK_SECRET:
            safe_err = safe_err.replace(settings.WEBHOOK_SECRET, "***WEBHOOK_SECRET***")
        logger.warning("Не удалось автоматически установить Telegram Webhook: %s", sanitize_error_msg(safe_err))


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    global _outbox_task, _tg_task, _vk_task, _wa_task, _max_task, _tunnel_task, _catalog_sync_task
    logger.info("🚀 Инициализация ядра B2B HoReCa Order Co-Pilot (152-ФЗ)...")

    if (settings.APP_ENV or "").lower().strip() != "test":
        wh_secret = (settings.WEBHOOK_SECRET or "").strip()
        if wh_secret in FORBIDDEN_DEFAULT_SECRETS or len(wh_secret) < MIN_PROD_WEBHOOK_SECRET_LEN:
            logger.critical(
                "⚠️ КРИТИЧЕСКОЕ ПРЕДУПРЕЖДЕНИЕ БЕЗОПАСНОСТИ: WEBHOOK_SECRET не задан, "
                "использует дефолтное значение или короче %d символов!",
                MIN_PROD_WEBHOOK_SECRET_LEN,
            )

    if (settings.APP_ENV or "").lower().strip() == "production":
        for env_name, url_val in (
            ("ONEC_ODATA_URL", settings.ONEC_ODATA_URL),
            ("ONEC_WEB_URL", settings.ONEC_WEB_URL),
            ("ONEC_URL", settings.ONEC_URL),
            ("BITRIX_WEBHOOK_URL", settings.BITRIX_WEBHOOK_URL),
        ):
            clean_url = (url_val or "").strip()
            if clean_url and not clean_url.lower().startswith("https://"):
                logger.critical("Небезопасный URL интеграции %s в production (требуется https://)", env_name)
                raise RuntimeError(f"Insecure integration URL for {env_name}: https:// is required in production")

    try:
        await init_db()
        logger.info("✅ База данных успешно инициализирована.")
    except Exception as exc:
        logger.error("❌ Критический сбой инициализации базы данных: %s", sanitize_error_msg(exc))
        raise

    try:
        await slang_dict.load_from_db()
    except Exception as exc:
        logger.warning("⚠️ Не удалось загрузить словарь сленга: %s", sanitize_error_msg(exc))

    try:
        await redis_client.connect()
        await catalog_matcher.restore_state_from_redis()
    except Exception as exc:
        logger.warning("⚠️ Сбой при подключении к Redis: %s", sanitize_error_msg(exc))

    try:
        cached_items = await load_products_cache()
        if cached_items:
            catalog_matcher.reload(cached_items)
            logger.info("⚡ Мгновенно загружено %d товаров из SQLite-кэша в RAM.", len(cached_items))
    except Exception as exc:
        logger.warning("⚠️ Не удалось прочитать кэш каталога из SQLite: %s", sanitize_error_msg(exc))

    async def _bg_catalog_sync() -> None:
        try:
            items = await sync_catalog_from_bitrix()
            if items:
                catalog_matcher.reload(items)
                logger.info("✅ Фоновая синхронизация каталога завершена: %d товаров в RAM.", len(items))
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("⚠️ Не удалось синхронизировать каталог товаров в фоне: %s", sanitize_error_msg(exc))

    if (settings.APP_ENV or "").lower().strip() != "test":
        _catalog_sync_task = asyncio.create_task(_bg_catalog_sync())

    _outbox_task = asyncio.create_task(run_outbox_worker())

    if should_auto_start_tunnel():
        _tunnel_task = asyncio.create_task(run_tunnel_watchdog())

    if settings.TELEGRAM_BOT_TOKEN:
        if settings.TELEGRAM_WEBHOOK_URL:
            await _register_telegram_webhook()
        else:
            _tg_task = asyncio.create_task(_run_telegram_polling_bridge(settings.TELEGRAM_BOT_TOKEN))

    if settings.ENABLE_POLLING_BRIDGES:
        logger.info("📡 Режим Long-Polling ВКЛЮЧЕН (локальная разработка без вебхуков).")
        if settings.VK_GROUP_TOKEN:
            _vk_task = asyncio.create_task(_run_vk_polling_bridge(settings.VK_GROUP_TOKEN))
        if settings.GREEN_API_INSTANCE_ID and settings.GREEN_API_TOKEN:
            _wa_task = asyncio.create_task(
                _run_whatsapp_polling_bridge(settings.GREEN_API_INSTANCE_ID, settings.GREEN_API_TOKEN)
            )
        if settings.MAX_BOT_TOKEN:
            _max_task = asyncio.create_task(_run_max_polling_bridge(settings.MAX_BOT_TOKEN))
    else:
        logger.info("🔒 Режим Вебхуков: Long-polling мосты отключены во избежание дублирования сообщений.")

    logger.info("⚡ Бэкенд запущен и готов к работе со всеми каналами: TG, VK, WhatsApp, MAX.")
    yield

    logger.info("🛑 Завершение работы бэкенда Order Co-Pilot...")
    tasks = [t for t in (_outbox_task, _tg_task, _vk_task, _wa_task, _max_task, _tunnel_task, _catalog_sync_task) if t]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    stop_cloudflared_tunnel()

    await wait_pending_inbound_tasks(timeout=SHUTDOWN_TASK_WAIT_SEC)
    await redis_client.close()
    await engine.dispose()
    await close_http_clients()
    try:
        await close_dispatcher_sessions()
    except Exception as exc:
        logger.warning("Ошибка закрытия сессий диспетчера: %s", sanitize_error_msg(exc))
    logger.info("💤 Все соединения безопасно закрыты.")


_is_production_env = (settings.APP_ENV or "").lower().strip() == "production"
app = FastAPI(
    title="B2B HoReCa Order Co-Pilot Enterprise",
    description="Мультиплатформенный шлюз приема заказов HoReCa (TG, VK, WhatsApp, MAX) на суверенном стеке Yandex Cloud (152-ФЗ)",
    version="2.0.0",
    lifespan=lifespan,
    docs_url=None if _is_production_env else "/docs",
    redoc_url=None if _is_production_env else "/redoc",
    openapi_url=None if _is_production_env else "/openapi.json",
)

cors_origins = list(settings.ALLOWED_ORIGINS)
for _demo_origin in ("http://127.0.0.1:8765", "http://localhost:8765"):
    if _demo_origin not in cors_origins and "*" not in cors_origins:
        cors_origins.append(_demo_origin)
allow_wildcard = "*" in cors_origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=not allow_wildcard,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


class _BodyTooLargeError(Exception):
    """Внутреннее исключение при превышении потокового лимита тела запроса."""


class SecurityHeadersMiddleware:
    """Чистый ASGI-middleware для установки заголовков безопасности HTTP без буферизации BaseHTTPMiddleware."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req_headers = Headers(scope=scope)
        is_https = scope.get("scheme") == "https" or req_headers.get("x-forwarded-proto") == "https"

        async def send_with_security_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                is_webapp = str(scope.get("path", "")).startswith("/webapp")
                headers["X-Content-Type-Options"] = "nosniff"
                if not is_webapp:
                    headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
                headers["X-XSS-Protection"] = "1; mode=block"
                headers["Permissions-Policy"] = (
                    "geolocation=(), camera=(), microphone=(self)"
                    if is_webapp
                    else "geolocation=(), camera=(), microphone=()"
                )
                headers["X-Permitted-Cross-Domain-Policies"] = "none"
                if is_webapp:
                    headers["Content-Security-Policy"] = (
                        "default-src 'self' https://telegram.org; "
                        "script-src 'self' 'unsafe-inline' https://telegram.org; "
                        "style-src 'self' 'unsafe-inline'; "
                        "frame-ancestors https://web.telegram.org https://*.telegram.org"
                    )
                else:
                    headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
                headers["Cache-Control"] = "no-store"
                if is_https:
                    headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
            await send(message)

        await self.app(scope, receive, send_with_security_headers)


class RequestBodySizeLimitMiddleware:
    """Чистый ASGI-middleware защиты от DoS и исчерпания памяти при отправке аномально больших payload (в т.ч. chunked)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        max_bytes = settings.MAX_REQUEST_BODY_SIZE_MB * BYTES_PER_MB
        req_headers = Headers(scope=scope)
        content_length = req_headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > max_bytes:
                    resp = _payload_too_large_response(
                        f"Payload Too Large: request body exceeds {settings.MAX_REQUEST_BODY_SIZE_MB}MB limit"
                    )
                    await resp(scope, receive, send)
                    return
            except ValueError:
                pass

        received_bytes = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received_bytes
            msg = await receive()
            if msg.get("type") == "http.request":
                received_bytes += len(msg.get("body", b""))
                if received_bytes > max_bytes:
                    raise _BodyTooLargeError()
            return msg

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _BodyTooLargeError:
            if not response_started:
                resp = _payload_too_large_response(
                    f"Payload Too Large: streaming body exceeds {settings.MAX_REQUEST_BODY_SIZE_MB}MB limit"
                )
                await resp(scope, receive, send)


app.add_middleware(RequestBodySizeLimitMiddleware)
app.add_middleware(SecurityHeadersMiddleware)


app.include_router(gateway_router)
app.include_router(webapp_router)

_webapp_assets_dir = settings.BASE_DIR / "webapp" / "dist" / "assets" if hasattr(settings, "BASE_DIR") else None
if _webapp_assets_dir is None:
    from app.core.config import BASE_DIR as _BASE_DIR
    _webapp_assets_dir = _BASE_DIR / "webapp" / "dist" / "assets"
if _webapp_assets_dir.exists():
    app.mount("/webapp/assets", StaticFiles(directory=str(_webapp_assets_dir)), name="webapp_assets")


@app.get("/", tags=["Info"])
async def root_info() -> dict[str, Any]:
    return {
        "service": "B2B HoReCa Order Co-Pilot Enterprise",
        "version": "2.0.0",
        "status": "operational",
    }


@app.get("/health", status_code=status.HTTP_200_OK, tags=["Health"])
async def health_check() -> dict[str, Any]:
    redis_alive = await redis_client.ping()
    return {
        "status": "healthy" if redis_alive else "degraded",
        "redis_connected": redis_alive,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=settings.APP_HOST, port=settings.APP_PORT, reload=False)
