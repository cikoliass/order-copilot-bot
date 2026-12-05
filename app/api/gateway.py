import hashlib
import hmac
import html
import inspect
import json
import logging
import re
import uuid
from typing import Any, Optional
import httpx
from fastapi import APIRouter, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from app.core.concurrency import (
    BoundedTTLSet,
    SessionLockManager,
    _background_tasks,
    spawn_background_task,
    wait_pending_inbound_tasks,
)
from app.core.config import settings
from app.core.database import update_order_status_by_document_number
from app.core.http import get_http_client
from app.core.redis_client import redis_client
from app.core.security import (
    ALLOWED_MEDIA_HOSTS,
    ALLOWED_MEDIA_SUFFIXES,
    FORBIDDEN_DEFAULT_SECRETS,
    escape_like_wildcards as _escape_like_wildcards,
    is_safe_ip as _is_safe_ip,
    is_safe_url_for_download as _is_safe_url_for_download,
    is_valid_channel_secret as _is_valid_channel_secret,
    safe_compare_digest as _safe_compare_digest,
    sanitize_error_msg,
    sanitize_log_value,
    verify_webhook_auth,
)
from app.services.bitrix_sync import sync_catalog_from_bitrix
from app.services.cart import (
    DIRECT_CANCEL_PHRASES,
    DIRECT_CONFIRM_PHRASES,
    DIRECT_PREDICT_PHRASES,
    MAX_CART_ITEMS,
    NEGATION_PATTERNS,
    apply_analog_swap as _apply_analog_swap,
    apply_cart_add as _apply_cart_add,
    apply_cart_delete as _apply_cart_delete,
    apply_cart_update as _apply_cart_update,
    apply_new_order as _apply_new_order,
    apply_round_pack as _apply_round_pack,
    classify_action_text,
    execute_order_confirmation,
    find_cart_item_index as _find_cart_item_index,
    handle_cancel_command as _handle_cancel_command,
    handle_predict_command as _handle_predict_command,
    is_duplicate_update as _is_duplicate_update,
    is_duplicate_update_async as _is_duplicate_update_async,
    merge_items as _merge_items,
    process_inbound_core_impl as _cart_process_inbound_core_impl,
    save_and_send_card as _save_and_send_card,
    session_locks as _session_locks,
    try_handle_cart_edit as _cart_try_handle_cart_edit,
    update_deduplicator as _update_deduplicator,
    verify_draft_ownership as _verify_draft_ownership,
)
from app.services.channel_parsers import (
    build_inbound_safe as _build_inbound_safe,
    extract_max_audio_url,
    extract_vk_callback_action,
    extract_vk_voice_url,
    parse_whatsapp_incoming,
)
from app.services.dispatcher import dispatcher
from app.services.formatter import fmt_msg as _fmt_msg, format_copilot_card, get_default_buttons
from app.services.matcher import catalog_matcher
from app.services.media import (
    download_audio as _media_download_audio,
    download_telegram_file as _download_tg_file,
)
from app.services.parser_yandex import analyze_cart_intent, extract_order_from_text
from app.services.schemas import InboundMessage, extract_chat_id_from_session

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhook", tags=["Webhooks"])

_DOC_NUMBER_RE = re.compile(r"^[A-Za-zА-Яа-яЁё0-9_\-]+$")
_ACK_HTTP_TIMEOUT_SEC = 5.0
_SYNC_LOCK_TTL_SEC = 15


async def _download_audio(url: str, *, allow_max_auth: bool = True) -> Optional[bytes]:
    return await _media_download_audio(
        url,
        safety_checker=_is_safe_url_for_download,
        allow_max_auth=allow_max_auth,
    )


async def try_handle_cart_edit(
    order_text: str,
    session_id: str,
    platform: str,
    chat_id: str,
    draft: dict[str, Any],
    platform_user_id: str = "",
) -> bool:
    """Интеллектуальная обработка управления корзиной (команды, сленг, YandexGPT)."""
    return await _cart_try_handle_cart_edit(
        order_text,
        session_id,
        platform,
        chat_id,
        draft,
        platform_user_id,
        on_analog_swap=_apply_analog_swap,
        on_round_pack=_apply_round_pack,
        intent_analyzer=analyze_cart_intent,
        order_extractor=extract_order_from_text,
        order_confirmer=execute_order_confirmation,
    )


async def _process_inbound_core_impl(inbound: InboundMessage) -> None:
    """Внутренняя логика обработки входящих сообщений."""
    await _cart_process_inbound_core_impl(
        inbound,
        tg_file_downloader=_download_tg_file,
        audio_downloader=_download_audio,
        cart_edit_handler=try_handle_cart_edit,
        order_extractor=extract_order_from_text,
        order_confirmer=execute_order_confirmation,
        analog_swapper=_apply_analog_swap,
        pack_rounder=_apply_round_pack,
    )


async def process_inbound_core(inbound: InboundMessage) -> None:
    """Единое ядро обработки входящих сообщений изо всех каналов с глобальным перехватом ошибок."""
    try:
        await _process_inbound_core_impl(inbound)
    except Exception as exc:
        logger.error(
            "Критический сбой обработки сообщения (%s:%s): %s",
            sanitize_log_value(inbound.platform, 32),
            sanitize_log_value(inbound.platform_user_id, 64),
            sanitize_error_msg(exc),
        )
        try:
            await dispatcher.send(_build_error_outbound(inbound))
        except Exception:
            pass


def _build_error_outbound(inbound: InboundMessage) -> Any:
    from app.services.schemas import OutboundMessage

    return OutboundMessage(
        platform=inbound.platform,
        chat_id=inbound.chat_id,
        text="⚠️ <b>Произошла временная ошибка при обработке заказа.</b> Пожалуйста, повторите попытку.",
    )


async def _dispatch_inbound(inbound: Optional[InboundMessage]) -> None:
    if not inbound:
        return
    if settings.APP_ENV == "test":
        await process_inbound_core(inbound)
    else:
        spawn_background_task(process_inbound_core(inbound))


async def _parse_json_dict(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Invalid JSON payload")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Expected JSON object")
    return data


async def _ack_telegram_callback(cb_id: str, token: str) -> None:
    try:
        client = get_http_client(timeout=_ACK_HTTP_TIMEOUT_SEC, proxy=settings.TELEGRAM_PROXY)
        await client.post(
            f"https://api.telegram.org/bot{token}/answerCallbackQuery",
            json={"callback_query_id": cb_id},
            timeout=_ACK_HTTP_TIMEOUT_SEC,
        )
    except httpx.HTTPError:
        pass


async def _ack_vk_callback(event_id: Any, user_id: int, peer_id: int, token: str) -> None:
    try:
        client = get_http_client(timeout=_ACK_HTTP_TIMEOUT_SEC)
        await client.post(
            "https://api.vk.com/method/messages.sendMessageEventAnswer",
            data={"event_id": event_id, "user_id": user_id, "peer_id": peer_id, "access_token": token, "v": "5.199"},
            timeout=_ACK_HTTP_TIMEOUT_SEC,
        )
    except httpx.HTTPError:
        pass


def _verify_vk_webhook_secret(request: Request, data: dict[str, Any], *, is_confirmation: bool) -> None:
    is_test_env = (settings.APP_ENV or "").lower().strip() == "test"
    if is_confirmation and is_test_env:
        return
    if settings.VK_SECRET_KEY:
        if not is_test_env and not _is_valid_channel_secret(settings.VK_SECRET_KEY):
            logger.critical("Запрос VK отклонен: используется небезопасный дефолтный VK_SECRET_KEY!")
            raise HTTPException(status_code=500, detail="Insecure VK_SECRET_KEY configuration")
        provided_secret = data.get("secret")
        if not isinstance(provided_secret, str) or not _safe_compare_digest(provided_secret, settings.VK_SECRET_KEY):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid VK secret")
    else:
        verify_webhook_auth(request)


# =========================================================================
# ВЕБХУКИ МЕССЕНДЖЕРОВ С АВТОРИЗАЦИЕЙ И БЫСТРЫМ ОТВЕТОМ
# =========================================================================
@router.post("/telegram")
async def telegram_webhook(request: Request) -> dict[str, Any]:
    """Вебхук Telegram Bot API с авторизацией secret_token и защитой от дублей."""
    verify_webhook_auth(
        request,
        secret_header_name="X-Telegram-Bot-Api-Secret-Token",
        expected_secret=settings.TELEGRAM_WEBHOOK_SECRET,
    )
    data = await _parse_json_dict(request)

    if update_id := data.get("update_id"):
        if await _is_duplicate_update_async(f"tg:{update_id}"):
            return {"ok": True}

    inbound: Optional[InboundMessage] = None
    if isinstance(cb := data.get("callback_query"), dict):
        from_obj = cb.get("from")
        u_id = str(from_obj.get("id", "")) if isinstance(from_obj, dict) else ""
        msg_obj = cb.get("message")
        chat_obj = msg_obj.get("chat") if isinstance(msg_obj, dict) else None
        chat_id = str(chat_obj.get("id", u_id)) if isinstance(chat_obj, dict) else u_id
        cb_id = cb.get("id")
        if cb_id and settings.TELEGRAM_BOT_TOKEN:
            spawn_background_task(_ack_telegram_callback(str(cb_id), settings.TELEGRAM_BOT_TOKEN))
        if u_id:
            inbound = _build_inbound_safe(
                platform="telegram", platform_user_id=u_id, chat_id=chat_id, callback_data=cb.get("data")
            )
    elif isinstance(msg := data.get("message"), dict):
        from_obj = msg.get("from")
        u_id = str(from_obj.get("id", "")) if isinstance(from_obj, dict) else ""
        chat_obj = msg.get("chat")
        chat_id = str(chat_obj.get("id", u_id)) if isinstance(chat_obj, dict) else u_id
        voice = msg.get("voice") or msg.get("audio") or msg.get("video_note")
        file_id = str(voice.get("file_id"))[:256] if isinstance(voice, dict) and voice.get("file_id") else None
        text = msg.get("text") or msg.get("caption")
        if u_id:
            inbound = _build_inbound_safe(
                platform="telegram", platform_user_id=u_id, chat_id=chat_id, text=text, voice_file_id=file_id
            )

    await _dispatch_inbound(inbound)
    return {"ok": True}


@router.post("/vk")
async def vk_webhook(request: Request) -> Response:
    """Вебхук ВКонтакте Callback API с обязательной валидацией secret / WEBHOOK_SECRET и confirmation."""
    max_bytes = max(1, int(settings.MAX_REQUEST_BODY_SIZE_MB)) * 1024 * 1024
    raw_cl = request.headers.get("content-length") if hasattr(request, "headers") else None
    if isinstance(raw_cl, (str, int)):
        try:
            if int(raw_cl) > max_bytes:
                return Response(content="Payload Too Large", status_code=413, media_type="text/plain")
        except ValueError:
            return Response(content="Invalid Content-Length", status_code=400, media_type="text/plain")

    try:
        body_fn = getattr(request, "body", None)
        raw_body: Any = None
        if callable(body_fn):
            maybe_coro = body_fn()
            if inspect.isawaitable(maybe_coro):
                raw_body = await maybe_coro
        if isinstance(raw_body, (bytes, bytearray)):
            if len(raw_body) > max_bytes:
                return Response(content="Payload Too Large", status_code=413, media_type="text/plain")
            data = json.loads(raw_body.decode("utf-8"))
        else:
            data = await request.json()
    except (ValueError, UnicodeDecodeError):
        return Response(content="Invalid JSON", status_code=400, media_type="text/plain")

    if not isinstance(data, dict):
        return Response(content="Expected JSON object", status_code=400, media_type="text/plain")

    event_type = data.get("type")
    if event_type == "confirmation":
        _verify_vk_webhook_secret(request, data, is_confirmation=True)
        if not settings.VK_CONFIRMATION_CODE:
            logger.warning("VK_CONFIRMATION_CODE не настроен в .env")
        return Response(content=settings.VK_CONFIRMATION_CODE or "", media_type="text/plain")

    _verify_vk_webhook_secret(request, data, is_confirmation=False)
    obj = data.get("object") if isinstance(data.get("object"), dict) else {}
    inbound: Optional[InboundMessage] = None

    if event_type == "message_new":
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        uid = str(msg.get("from_id") or "").strip()
        peer_id = str(msg.get("peer_id") or uid).strip()
        msg_id = msg.get("id")
        conv_msg_id = msg.get("conversation_message_id")
        dedup_key = f"vk:{msg_id}" if msg_id else (f"vk_cm:{peer_id}:{conv_msg_id}" if conv_msg_id else None)
        if dedup_key and await _is_duplicate_update_async(dedup_key):
            return Response(content="ok", media_type="text/plain")

        voice_url = extract_vk_voice_url(msg.get("attachments"))
        if uid:
            inbound = _build_inbound_safe(
                platform="vk", platform_user_id=uid, chat_id=peer_id, text=msg.get("text", ""), voice_url=voice_url
            )
    elif event_type == "message_event":
        uid = str(obj.get("user_id") or "").strip()
        peer_id = str(obj.get("peer_id") or uid).strip()
        ev_id = obj.get("event_id")
        if ev_id and await _is_duplicate_update_async(f"vk_ev:{uid}:{ev_id}"):
            return Response(content="ok", media_type="text/plain")
        if ev_id and settings.VK_GROUP_TOKEN and uid.isdigit() and peer_id.lstrip("-").isdigit():
            spawn_background_task(_ack_vk_callback(ev_id, int(uid), int(peer_id), settings.VK_GROUP_TOKEN))
        if uid:
            inbound = _build_inbound_safe(
                platform="vk",
                platform_user_id=uid,
                chat_id=peer_id,
                callback_data=extract_vk_callback_action(obj.get("payload")),
            )

    await _dispatch_inbound(inbound)
    return Response(content="ok", media_type="text/plain")


@router.post("/whatsapp")
async def whatsapp_webhook(request: Request) -> dict[str, str]:
    """Вебхук WhatsApp (Green-API) с авторизацией и дедупликацией."""
    verify_webhook_auth(request, expected_secret=settings.WHATSAPP_WEBHOOK_SECRET)
    data = await _parse_json_dict(request)

    if data.get("typeWebhook") != "incomingMessageReceived":
        return {"status": "ok"}

    msg_id = data.get("idMessage") or data.get("receiptId")
    if msg_id and await _is_duplicate_update_async(f"wa:{msg_id}"):
        return {"status": "ok"}

    await _dispatch_inbound(parse_whatsapp_incoming(data))
    return {"status": "ok"}


@router.post("/max")
async def max_webhook(request: Request) -> dict[str, str]:
    """Вебхук корпоративного мессенджера MAX с поддержкой событийного/прямого формата и дедупликацией."""
    verify_webhook_auth(request, secret_header_name="X-Max-Bot-Api-Secret", expected_secret=settings.MAX_WEBHOOK_SECRET)
    data = await _parse_json_dict(request)

    msg_obj = data.get("message") if isinstance(data.get("message"), dict) else {}
    body_obj = msg_obj.get("body") if isinstance(msg_obj.get("body"), dict) else {}
    cb_obj = data.get("callback") if isinstance(data.get("callback"), dict) else {}
    update_key = (
        data.get("update_id")
        or data.get("message_id")
        or data.get("callback_id")
        or cb_obj.get("callback_id")
        or body_obj.get("mid")
        or body_obj.get("message_id")
    )
    if update_key and await _is_duplicate_update_async(f"max:{update_key}"):
        return {"status": "ok"}

    uid, chat_id, text, voice_url, callback_data = "", "", None, None, None
    u_type = data.get("update_type")

    if u_type == "bot_started":
        user_obj = data.get("user") if isinstance(data.get("user"), dict) else {}
        uid = str(user_obj.get("user_id") or data.get("chat_id") or "").strip()
        if not uid:
            return {"status": "error", "message": "Missing bot_started user_id"}
        chat_id = str(data.get("chat_id") or uid).strip()
        text = "/start"
    elif u_type == "message_created":
        sender = msg_obj.get("sender") if isinstance(msg_obj.get("sender"), dict) else {}
        uid = str(sender.get("user_id") or msg_obj.get("sender_id") or "").strip()
        if not uid:
            logger.warning("Отклонено сообщение MAX без user_id (keys=%s)", list(data.keys())[:10])
            return {"status": "error", "message": "Missing sender user_id"}
        recipient_obj = msg_obj.get("recipient") if isinstance(msg_obj.get("recipient"), dict) else {}
        chat_id = str(recipient_obj.get("chat_id") or uid).strip()
        link_msg = msg_obj.get("link", {}).get("message") if isinstance(msg_obj.get("link"), dict) else {}
        link_msg = link_msg if isinstance(link_msg, dict) else {}
        text = body_obj.get("text") or link_msg.get("text")
        voice_url = extract_max_audio_url(body_obj.get("attachments")) or extract_max_audio_url(link_msg.get("attachments"))
    elif u_type == "message_callback":
        cb = data.get("callback") if isinstance(data.get("callback"), dict) else {}
        user_obj = cb.get("user") if isinstance(cb.get("user"), dict) else {}
        uid = str(user_obj.get("user_id") or cb.get("user_id") or "").strip()
        if not uid:
            logger.warning("Отклонен callback MAX без user_id (keys=%s)", list(data.keys())[:10])
            return {"status": "error", "message": "Missing callback user_id"}
        cb_msg = cb.get("message") if isinstance(cb.get("message"), dict) else {}
        recipient_obj = cb_msg.get("recipient") if isinstance(cb_msg.get("recipient"), dict) else {}
        chat_id = str(recipient_obj.get("chat_id") or uid)
        callback_data = str(cb.get("payload") or "")
        if cb_id := cb.get("callback_id"):
            async def _ack_max_cb(cid_val: str) -> None:
                if not settings.MAX_BOT_TOKEN:
                    return
                api_base = (settings.MAX_API_BASE_URL or "https://platform-api.max.ru").rstrip("/")
                try:
                    client = get_http_client(timeout=_ACK_HTTP_TIMEOUT_SEC)
                    await client.post(
                        f"{api_base}/answers",
                        params={"callback_id": cid_val},
                        headers={"Authorization": settings.MAX_BOT_TOKEN},
                        json={"notification": "Обрабатываю..."},
                        timeout=_ACK_HTTP_TIMEOUT_SEC,
                    )
                except httpx.HTTPError:
                    pass

            spawn_background_task(_ack_max_cb(str(cb_id)))
    else:
        uid = str(data.get("user_id") or data.get("sender_id") or "").strip()
        if not uid or uid == "default_user":
            logger.warning("Отклонен прямой запрос MAX без валидного user_id (keys=%s)", list(data.keys())[:10])
            return {"status": "error", "message": "Missing or invalid user_id"}
        chat_id = str(data.get("chat_id") or uid)
        text = data.get("text")
        voice_url = data.get("voice_url") or data.get("audio_url")
        callback_data = data.get("payload") or data.get("callback_data")

    inbound = _build_inbound_safe(
        platform="max",
        platform_user_id=uid,
        chat_id=chat_id,
        text=text,
        voice_url=voice_url,
        callback_data=callback_data,
    )
    await _dispatch_inbound(inbound)
    return {"status": "ok"}


# =========================================================================
# ВЕБХУКИ 1C И БИТРИКС24 С АВТОРИЗАЦИЕЙ И ТОЧНЫМ ПОИСКОМ
# =========================================================================
class OrderStatusUpdateRequest(BaseModel):
    document_number: str = Field(..., min_length=1, max_length=128)
    status: str = Field(..., min_length=1, max_length=255)
    comment: Optional[str] = Field(default=None, max_length=1000)


@router.post("/1c/status", tags=["1C API"])
@router.post("/orders/{doc_num}/status", tags=["1C API"])
async def update_order_status(
    payload: OrderStatusUpdateRequest,
    request: Request,
    doc_num: Optional[str] = None,
) -> dict[str, Any]:
    """Вебхук обновления статуса из 1С с точным поиском номера документа и валидацией формата."""
    verify_webhook_auth(request, expected_secret=settings.INTERNAL_WEBHOOK_SECRET)
    target_doc = (doc_num or payload.document_number).strip()
    if not target_doc or len(target_doc) > 128 or not _DOC_NUMBER_RE.match(target_doc):
        raise HTTPException(status_code=400, detail="Invalid document number format")

    order = await update_order_status_by_document_number(target_doc, payload.status)
    if not order:
        raise HTTPException(status_code=404, detail=f"Заказ {target_doc} не найден в базе данных.")

    from app.services.schemas import OutboundMessage

    chat_id = extract_chat_id_from_session(order.session_id)
    comment_part = f"\n💬 <i>{html.escape(payload.comment)}</i>" if payload.comment else ""
    text = (
        f"🚚 <b>Статус заказа <code>{html.escape(target_doc)}</code> обновлен!</b>\n\n"
        f"📌 Новый статус: <b>{html.escape(payload.status)}</b>"
        f"{comment_part}\n\n"
        f"💰 Сумма: {order.total_amount:,.2f} ₽"
    )
    await dispatcher.send(OutboundMessage(platform=order.platform, chat_id=chat_id, text=text))
    return {
        "status": "ok",
        "document_number": target_doc,
        "order_id": order.id,
        "new_status": payload.status,
        "notified_platform": order.platform,
    }


@router.post("/bitrix/product-sync", tags=["Catalog"])
@router.get("/catalog/sync", tags=["Catalog"])
async def bitrix_catalog_webhook(request: Request) -> dict[str, Any]:
    """Вебхук синхронизации каталога из Битрикс24 с защитой от параллельного шторма запросов."""
    verify_webhook_auth(request, expected_secret=settings.INTERNAL_WEBHOOK_SECRET)
    sync_lock_key = "catalog_sync_cooldown"
    lock_token = str(uuid.uuid4())
    if not await redis_client.acquire_lock(sync_lock_key, timeout=_SYNC_LOCK_TTL_SEC, lock_token=lock_token):
        return {
            "status": "skipped",
            "items_count": len(catalog_matcher.catalog),
            "message": "Синхронизация каталога уже выполняется.",
        }
    try:
        synced = await sync_catalog_from_bitrix()
        if synced:
            catalog_matcher.reload(synced)
            return {
                "status": "ok",
                "items_count": len(synced),
                "message": f"Каталог успешно синхронизирован: {len(synced)} позиций в памяти.",
            }
        return {
            "status": "warning",
            "items_count": len(catalog_matcher.catalog),
            "message": "Битрикс24 вернул пустой список товаров или недоступен. Локальный каталог не изменен.",
        }
    finally:
        await redis_client.release_lock(sync_lock_key, lock_token=lock_token)


class OneCStockUpdate(BaseModel):
    sku_id: str = Field(..., min_length=1, max_length=128)
    stock_quantity: float = Field(default=0.0, ge=0.0, le=1000000.0)
    in_stop_list: bool = False


@router.post("/1c/stock", tags=["1C Integration"])
async def onec_stock_webhook(payload: OneCStockUpdate, request: Request) -> dict[str, Any]:
    """Вебхук обновления остатков и стоп-листа из 1С с авторизацией."""
    verify_webhook_auth(request, expected_secret=settings.INTERNAL_WEBHOOK_SECRET)
    is_oos = payload.in_stop_list or payload.stock_quantity <= 0
    if is_oos:
        catalog_matcher.mark_out_of_stock(payload.sku_id)
        action_desc = "помещен в стоп-лист (остаток 0)"
    else:
        catalog_matcher.mark_in_stock(payload.sku_id, payload.stock_quantity)
        action_desc = f"остаток обновлен: {payload.stock_quantity:g}"

    logger.info("1С Stock Webhook: товар %s %s", sanitize_log_value(payload.sku_id, 128), action_desc)
    return {
        "status": "ok",
        "sku_id": payload.sku_id,
        "stock": payload.stock_quantity,
        "is_out_of_stock": is_oos,
        "message": f"Товар {payload.sku_id} {action_desc}",
    }
