import asyncio
import logging
from typing import Any, Optional
import httpx
from app.core.concurrency import spawn_background_task
from app.core.config import settings
from app.core.security import sanitize_error_msg
from app.services.cart import is_duplicate_update_async, process_inbound_core
from app.services.channel_parsers import (
    build_green_api_host,
    build_inbound_safe,
    extract_max_audio_url,
    extract_vk_callback_action,
    extract_vk_voice_url,
    parse_whatsapp_incoming,
)
from app.services.dispatcher import create_telegram_bot, dispatcher, redact_dispatcher_secrets
from app.services.media import MAX_AUDIO_BYTES
from app.services.schemas import InboundMessage

logger = logging.getLogger("order_copilot")

POLL_HTTP_TIMEOUT_SEC = 35.0
POLL_WAIT_SEC = 25
RETRY_SLEEP_SEC = 2.0
ERROR_BACKOFF_SLEEP_SEC = 3.0


async def _ack_vk_event_safe(client: httpx.AsyncClient, event_id: Any, uid: str, peer_id: str, token: str) -> None:
    if not event_id:
        return
    try:
        await client.post(
            "https://api.vk.com/method/messages.sendMessageEventAnswer",
            data={"event_id": event_id, "user_id": int(uid), "peer_id": int(peer_id), "access_token": token, "v": "5.199"},
        )
    except (httpx.HTTPError, ValueError):
        pass


async def run_vk_polling_bridge(token: str) -> None:
    """Фоновый мост Long-Polling для ВКонтакте при локальной разработке с автоперезапуском."""
    backoff = RETRY_SLEEP_SEC
    while True:
        try:
            async with httpx.AsyncClient(timeout=POLL_HTTP_TIMEOUT_SEC) as client:
                res = await client.post(
                    "https://api.vk.com/method/groups.getById",
                    data={"access_token": token, "v": "5.199"},
                )
                g_data = res.json()
                groups = g_data.get("response", {}).get("groups", [])
                if not groups or "error" in g_data:
                    logger.error("Не удалось получить данные группы VK: %s", g_data.get("error"))
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2.0, 30.0)
                    continue

                group_id, group_name = groups[0]["id"], groups[0]["name"]
                await client.post(
                    "https://api.vk.com/method/groups.setLongPollSettings",
                    data={
                        "group_id": group_id,
                        "enabled": 1,
                        "message_new": 1,
                        "message_event": 1,
                        "access_token": token,
                        "v": "5.199",
                    },
                )

                async def _get_lp_server() -> tuple[Optional[str], Optional[str], Any]:
                    r = await client.post(
                        "https://api.vk.com/method/groups.getLongPollServer",
                        data={"group_id": group_id, "access_token": token, "v": "5.199"},
                    )
                    d = r.json().get("response", {})
                    return d.get("server"), d.get("key"), d.get("ts")

                server, key, ts = await _get_lp_server()
                if not server:
                    logger.error("Не удалось получить VK LongPoll сервер, повтор через %.0f сек...", backoff)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2.0, 30.0)
                    continue

                backoff = RETRY_SLEEP_SEC
                logger.info("📡 Запуск VK Long-Polling для сообщества «%s» (id=%s)...", group_name, group_id)
                while True:
                    try:
                        if not server:
                            server, key, ts = await _get_lp_server()
                            if not server:
                                await asyncio.sleep(ERROR_BACKOFF_SLEEP_SEC)
                                continue
                        resp = await client.get(f"{server}?act=a_check&key={key}&ts={ts}&wait={POLL_WAIT_SEC}")
                        if resp.status_code != 200:
                            logger.warning("VK LongPoll вернул HTTP %d", resp.status_code)
                            await asyncio.sleep(ERROR_BACKOFF_SLEEP_SEC)
                            continue
                        data = resp.json()
                        if "failed" in data:
                            if data["failed"] == 1:
                                ts = data["ts"]
                            else:
                                server, key, ts = await _get_lp_server()
                            continue

                        backoff = RETRY_SLEEP_SEC
                        ts = data.get("ts", ts)
                        for update in data.get("updates", []):
                            ev_type, obj = update.get("type"), update.get("object", {})
                            if ev_type == "message_new":
                                msg = obj.get("message", {})
                                uid = str(msg.get("from_id", ""))
                                peer_id = str(msg.get("peer_id", uid))
                                msg_id = msg.get("id")
                                conv_msg_id = msg.get("conversation_message_id")
                                dedup_key = (
                                    f"vk:{msg_id}"
                                    if msg_id
                                    else (f"vk_cm:{peer_id}:{conv_msg_id}" if conv_msg_id else None)
                                )
                                if dedup_key and await is_duplicate_update_async(dedup_key):
                                    continue
                                inb = build_inbound_safe(
                                    platform="vk",
                                    platform_user_id=uid,
                                    chat_id=peer_id,
                                    text=msg.get("text", ""),
                                    voice_url=extract_vk_voice_url(msg.get("attachments")),
                                )
                                if inb:
                                    spawn_background_task(process_inbound_core(inb))
                            elif ev_type == "message_event":
                                uid = str(obj.get("user_id", ""))
                                peer_id = str(obj.get("peer_id", uid))
                                ev_id = obj.get("event_id")
                                if ev_id and await is_duplicate_update_async(f"vk_ev:{uid}:{ev_id}"):
                                    continue
                                await _ack_vk_event_safe(client, ev_id, uid, peer_id, token)
                                inb = build_inbound_safe(
                                    platform="vk",
                                    platform_user_id=uid,
                                    chat_id=peer_id,
                                    callback_data=extract_vk_callback_action(obj.get("payload")),
                                )
                                if inb:
                                    spawn_background_task(process_inbound_core(inb))
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning("Ошибка цикла VK Long-Polling: %s", redact_dispatcher_secrets(exc))
                        await asyncio.sleep(RETRY_SLEEP_SEC)
        except asyncio.CancelledError:
            logger.info("VK Long-Polling остановлен.")
            return
        except Exception as exc:
            logger.error("Сбой VK Long-Polling (%s), перезапуск через %.0f сек...", redact_dispatcher_secrets(exc), backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, 30.0)


async def run_telegram_polling_bridge(token: str) -> None:
    """Фоновый мост Long-Polling для Telegram при локальной разработке с автоперезапуском."""
    from aiogram import Dispatcher
    from aiogram.types import CallbackQuery, Message

    backoff = RETRY_SLEEP_SEC
    while True:
        bot = None
        try:
            bot = create_telegram_bot(token)
            dispatcher.set_telegram_bot(bot)
            dp = Dispatcher()

            @dp.message()
            async def on_message(message: Message) -> None:
                if not message.from_user:
                    return
                async def _send_action_bg(chat_id_val: int, action_val: str) -> None:
                    try:
                        await bot.send_chat_action(chat_id=chat_id_val, action=action_val)
                    except Exception:
                        pass

                voice_file_id: Optional[str] = None
                if media := (message.voice or message.audio or message.video_note):
                    if getattr(media, "file_size", None) and media.file_size > MAX_AUDIO_BYTES:
                        await message.answer("⚠️ Аудиофайл слишком большой. Максимальный размер 20 МБ.")
                        return
                    voice_file_id = media.file_id
                    spawn_background_task(_send_action_bg(message.chat.id, "record_voice"))
                else:
                    spawn_background_task(_send_action_bg(message.chat.id, "typing"))

                inbound = build_inbound_safe(
                    platform="telegram",
                    platform_user_id=str(message.from_user.id),
                    chat_id=str(message.chat.id),
                    text=message.text or message.caption,
                    voice_file_id=voice_file_id,
                )
                if not inbound:
                    return
                try:
                    await process_inbound_core(inbound)
                except Exception as exc:
                    logger.error("Ошибка обработки входящего сообщения: %s", sanitize_error_msg(redact_dispatcher_secrets(exc)))
                    try:
                        await message.answer("⚠️ Ошибка при обработке заказа. Попробуйте еще раз.")
                    except Exception:
                        pass

            @dp.callback_query()
            async def on_callback(callback: CallbackQuery) -> None:
                if not callback.from_user:
                    return
                chat_id = str(callback.message.chat.id) if callback.message else str(callback.from_user.id)
                inbound = build_inbound_safe(
                    platform="telegram",
                    platform_user_id=str(callback.from_user.id),
                    chat_id=chat_id,
                    callback_data=callback.data,
                )
                if inbound:
                    try:
                        await process_inbound_core(inbound)
                    except Exception as exc:
                        logger.error("Ошибка обработки callback: %s", sanitize_error_msg(redact_dispatcher_secrets(exc)))
                try:
                    await callback.answer()
                except Exception:
                    pass

            logger.info("📡 Запуск Telegram Long-Polling (локальный режим без вебхука)...")
            webapp_url = (getattr(settings, "TELEGRAM_WEBAPP_URL", "") or "").strip()
            if webapp_url.startswith("https://"):
                try:
                    from aiogram.types import MenuButtonWebApp, WebAppInfo

                    await bot.set_chat_menu_button(
                        menu_button=MenuButtonWebApp(text="📱 Приложение", web_app=WebAppInfo(url=webapp_url))
                    )
                except Exception as mb_err:
                    logger.warning("Не удалось установить MenuButtonWebApp: %s", sanitize_error_msg(mb_err))
            await bot.delete_webhook(drop_pending_updates=False)
            backoff = RETRY_SLEEP_SEC
            await dp.start_polling(bot, handle_signals=False)
        except asyncio.CancelledError:
            logger.info("Telegram Long-Polling остановлен.")
            return
        except Exception as exc:
            logger.error(
                "Ошибка Telegram Long-Polling (%s), перезапуск через %.0f сек...",
                redact_dispatcher_secrets(exc),
                backoff,
            )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, 30.0)
        finally:
            dispatcher.set_telegram_bot(None)
            if bot is not None and getattr(bot, "session", None):
                try:
                    await bot.session.close()
                except Exception:
                    pass


async def _delete_wa_notification_safe(client: httpx.AsyncClient, url_del: str, receipt_id: Any, *, warn: bool = True) -> None:
    try:
        await client.delete(f"{url_del}/{receipt_id}")
    except Exception as del_exc:
        if warn:
            logger.warning("Ошибка удаления уведомления WhatsApp %s: %s", receipt_id, redact_dispatcher_secrets(del_exc))


async def run_whatsapp_polling_bridge(instance_id: str, token: str) -> None:
    """Фоновый мост Long-Polling для WhatsApp (Green-API) при локальной разработке."""
    try:
        logger.info("📡 Запуск WhatsApp Long-Polling (Green-API локальный режим без вебхука)...")
        host = build_green_api_host(instance_id)
        url_recv = f"{host}/waInstance{instance_id}/receiveNotification/{token}"
        url_del = f"{host}/waInstance{instance_id}/deleteNotification/{token}"

        async with httpx.AsyncClient(timeout=POLL_HTTP_TIMEOUT_SEC) as client:
            while True:
                try:
                    resp = await client.get(url_recv, params={"receiveTimeout": 10})
                    if resp.status_code == 200 and resp.text.strip():
                        item = resp.json()
                        if isinstance(item, dict) and "receiptId" in item:
                            receipt_id = item["receiptId"]
                            data = item.get("body", {})
                            msg_id = data.get("idMessage") or receipt_id
                            if msg_id and await is_duplicate_update_async(f"wa:{msg_id}"):
                                await _delete_wa_notification_safe(client, url_del, receipt_id, warn=False)
                                await asyncio.sleep(0.1)
                                continue

                            inb = parse_whatsapp_incoming(data)
                            if inb:
                                spawn_background_task(process_inbound_core(inb))

                            await _delete_wa_notification_safe(client, url_del, receipt_id, warn=True)
                            await asyncio.sleep(0.2)
                            continue
                    elif resp.status_code != 200:
                        logger.warning(
                            "WhatsApp receiveNotification вернул HTTP %d: %s",
                            resp.status_code,
                            redact_dispatcher_secrets(resp.text[:200]),
                        )
                        await asyncio.sleep(ERROR_BACKOFF_SLEEP_SEC)

                    await asyncio.sleep(RETRY_SLEEP_SEC)
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    logger.warning("Ошибка цикла WhatsApp Long-Polling: %s", redact_dispatcher_secrets(exc))
                    await asyncio.sleep(RETRY_SLEEP_SEC)
    except asyncio.CancelledError:
        logger.info("WhatsApp Long-Polling остановлен.")
    except Exception as exc:
        logger.error("Критический сбой WhatsApp Long-Polling: %s", redact_dispatcher_secrets(exc))


async def run_max_polling_bridge(token: str) -> None:
    """Фоновый мост Long-Polling для корпоративного мессенджера MAX."""
    try:
        base_url = (settings.MAX_API_BASE_URL or "https://platform-api.max.ru").rstrip("/")
        logger.info("📡 Запуск MAX Long-Polling (%s локальный режим)...", base_url)
        headers = {"Authorization": token}
        marker: Optional[int] = None

        async with httpx.AsyncClient(timeout=POLL_HTTP_TIMEOUT_SEC) as client:
            while True:
                try:
                    params: dict[str, Any] = {"timeout": POLL_WAIT_SEC, "limit": 100}
                    if marker is not None:
                        params["marker"] = marker

                    resp = await client.get(f"{base_url}/updates", headers=headers, params=params)
                    if resp.status_code == 200:
                        data = resp.json()
                        if data.get("marker") is not None:
                            marker = data["marker"]
                        for upd in data.get("updates", []):
                            update_key = (
                                upd.get("update_id")
                                or upd.get("callback", {}).get("callback_id")
                                or upd.get("message", {}).get("body", {}).get("mid")
                                or upd.get("message", {}).get("body", {}).get("message_id")
                                or upd.get("message", {}).get("message_id")
                            )
                            if update_key and await is_duplicate_update_async(f"max:{update_key}"):
                                continue

                            u_type = upd.get("update_type")
                            if u_type == "bot_started":
                                uid = str(upd.get("user", {}).get("user_id") or upd.get("chat_id") or "")
                                if uid:
                                    inb = build_inbound_safe(platform="max", platform_user_id=uid, chat_id=uid, text="/start")
                                    if inb:
                                        spawn_background_task(process_inbound_core(inb))
                            elif u_type == "message_created":
                                msg = upd.get("message", {})
                                body, sender = msg.get("body", {}), msg.get("sender", {})
                                uid = str(sender.get("user_id", ""))
                                chat_id = str(msg.get("recipient", {}).get("chat_id") or uid)
                                link_msg = msg.get("link", {}).get("message") if isinstance(msg.get("link"), dict) else {}
                                link_msg = link_msg if isinstance(link_msg, dict) else {}
                                msg_text = body.get("text") or link_msg.get("text")
                                voice_url = extract_max_audio_url(body.get("attachments")) or extract_max_audio_url(link_msg.get("attachments"))
                                if uid and (msg_text or voice_url):
                                    inb = build_inbound_safe(
                                        platform="max",
                                        platform_user_id=uid,
                                        chat_id=chat_id,
                                        text=msg_text,
                                        voice_url=voice_url,
                                    )
                                    if inb:
                                        spawn_background_task(process_inbound_core(inb))
                            elif u_type == "message_callback":
                                cb = upd.get("callback", {})
                                uid = str(cb.get("user", {}).get("user_id") or cb.get("user_id") or "")
                                chat_id = str(cb.get("message", {}).get("recipient", {}).get("chat_id") or uid)
                                if cb_id := cb.get("callback_id"):
                                    try:
                                        await client.post(
                                            f"{base_url}/answers",
                                            params={"callback_id": cb_id},
                                            headers=headers,
                                            json={"notification": "Обрабатываю..."},
                                        )
                                    except httpx.HTTPError:
                                        pass
                                if uid and (payload := cb.get("payload")):
                                    inb = build_inbound_safe(
                                        platform="max",
                                        platform_user_id=uid,
                                        chat_id=chat_id,
                                        callback_data=str(payload),
                                    )
                                    if inb:
                                        spawn_background_task(process_inbound_core(inb))
                    else:
                        logger.warning("MAX polling /updates вернул HTTP %d: %s", resp.status_code, redact_dispatcher_secrets(resp.text[:200]))
                        await asyncio.sleep(ERROR_BACKOFF_SLEEP_SEC)

                    await asyncio.sleep(0.5)
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    logger.warning("Ошибка цикла MAX Long-Polling: %s", redact_dispatcher_secrets(exc))
                    await asyncio.sleep(RETRY_SLEEP_SEC)
    except asyncio.CancelledError:
        logger.info("MAX Long-Polling остановлен.")
    except Exception as exc:
        logger.error("Критический сбой MAX Long-Polling: %s", redact_dispatcher_secrets(exc))
