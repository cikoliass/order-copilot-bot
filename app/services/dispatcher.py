import html as html_lib
import json
import logging
import re
import sys
import time
from typing import Any, Callable, Coroutine, Optional
import httpx
from app.core.config import settings
from app.core.http import get_http_client
from app.core.security import (
    redact_dispatcher_secrets as _redact_dispatcher_secrets,
    sanitize_error_msg,
    sanitize_log_value,
)
from app.services.channel_parsers import build_green_api_host
from app.services.schemas import OutboundMessage

logger = logging.getLogger(__name__)

DISPATCH_HTTP_TIMEOUT_SEC = 10.0
VK_RANDOM_ID_MODULO = 2_147_483_647
MAX_VK_BUTTON_LABEL_LEN = 40
MAX_WA_BUTTONS = 3
MAX_WA_BUTTON_LABEL_LEN = 20

_HTML_BOLD_RE = re.compile(r"<(?:b|strong)>(.*?)</(?:b|strong)>", re.DOTALL)
_HTML_ITALIC_RE = re.compile(r"<i>(.*?)</i>", re.DOTALL)
_HTML_CODE_RE = re.compile(r"<code>(.*?)</code>", re.DOTALL)
_HTML_BREAK_RE = re.compile(r"<br\s*/?>|</p>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_VK_MD_STRIP_RE = re.compile(r"[*_`]")
_MULTI_NEWLINES_RE = re.compile(r"\n{3,}")

redact_dispatcher_secrets = _redact_dispatcher_secrets


def html_to_plain_text(html_text: str) -> str:
    """Удаляет HTML-теги для мессенджеров, не поддерживающих HTML (VK, WhatsApp)."""
    text = _HTML_BOLD_RE.sub(r"*\1*", html_text)
    text = _HTML_ITALIC_RE.sub(r"_\1_", text)
    text = _HTML_CODE_RE.sub(r"`\1`", text)
    text = _HTML_BREAK_RE.sub("\n", text)
    text = _HTML_TAG_RE.sub("", text)
    return html_lib.unescape(text).strip()


def clean_text_for_vk(text: str) -> str:
    """Форматирует текст специально для ВКонтакте (без HTML и сырого markdown)."""
    plain = html_to_plain_text(text)
    plain = _VK_MD_STRIP_RE.sub("", plain)
    return _MULTI_NEWLINES_RE.sub("\n\n", plain).strip()


_tg_bot: Any = None


def create_telegram_bot(token: str) -> Any:
    """Создает экземпляр aiogram Bot с пулом соединений HTTP Keep-Alive."""
    from aiogram import Bot
    from aiogram.client.session.aiohttp import AiohttpSession

    proxy = getattr(settings, "TELEGRAM_PROXY", None)
    session = AiohttpSession(proxy=proxy) if proxy else AiohttpSession()
    session._connector_init["force_close"] = False
    session._connector_init["keepalive_timeout"] = 30.0
    session._connector_init["limit"] = 32
    return Bot(token=token, session=session)


def get_telegram_bot() -> Any:
    global _tg_bot
    if _tg_bot is None and settings.TELEGRAM_BOT_TOKEN and not settings.TELEGRAM_BOT_TOKEN.startswith("YOUR_"):
        try:
            _tg_bot = create_telegram_bot(settings.TELEGRAM_BOT_TOKEN)
        except Exception as exc:
            logger.warning("Не удалось инициализировать Telegram Bot: %s", sanitize_error_msg(exc))
    return _tg_bot


async def close_dispatcher_sessions() -> None:
    """Безопасное закрытие HTTP-сессий диспетчера при остановке приложения."""
    global _tg_bot
    bot = _tg_bot
    _tg_bot = None
    if bot and hasattr(bot, "session") and bot.session:
        try:
            await bot.session.close()
        except Exception as exc:
            logger.warning("Ошибка закрытия сессии Telegram Bot: %s", sanitize_error_msg(exc))


PlatformHandler = Callable[[OutboundMessage], Coroutine[Any, Any, bool]]


class OmnichannelDispatcher:
    """Универсальный диспетчер исходящих сообщений во все поддерживаемые мессенджеры."""

    def __init__(self) -> None:
        self._handlers: dict[str, PlatformHandler] = {
            "telegram": self._send_telegram,
            "vk": self._send_vk,
            "whatsapp": self._send_whatsapp,
            "wa": self._send_whatsapp,
            "greenapi": self._send_whatsapp,
            "max": self._send_max,
        }

    def set_telegram_bot(self, bot: Any) -> None:
        global _tg_bot
        _tg_bot = bot

    async def send(self, msg: OutboundMessage) -> bool:
        platform = msg.platform.lower().strip()
        handler = self._handlers.get(platform)
        if not handler:
            logger.error("Неизвестная платформа отправки: %s", platform)
            return False
        try:
            return await handler(msg)
        except Exception as exc:
            logger.error("Ошибка отправки сообщения в %s: %s", platform, sanitize_error_msg(_redact_dispatcher_secrets(exc)))
            return False

    async def send_document(
        self,
        platform: str,
        chat_id: str,
        file_bytes: bytes,
        filename: str,
        caption: str = "",
    ) -> bool:
        """Отправка PDF-файла (фактуры) пользователю в мессенджер."""
        plat = platform.lower().strip()
        if plat != "telegram":
            return False
        bot = get_telegram_bot()
        if not bot:
            return False
        from aiogram.types import BufferedInputFile

        target_chat_id: int | str = int(chat_id) if chat_id.lstrip("-").isdigit() else chat_id
        try:
            await bot.send_document(
                chat_id=target_chat_id,
                document=BufferedInputFile(file_bytes, filename=filename),
                caption=caption or None,
                parse_mode="HTML" if caption else None,
            )
            return True
        except Exception as exc:
            logger.warning("Не удалось отправить PDF-документ в Telegram: %s", sanitize_error_msg(_redact_dispatcher_secrets(exc)))
            return False

    async def _send_telegram(self, msg: OutboundMessage) -> bool:
        bot = get_telegram_bot()
        if not bot:
            logger.warning("TELEGRAM_BOT_TOKEN не задан. Сообщение не отправлено в Telegram.")
            return False

        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

        reply_markup = None
        if msg.buttons:
            tg_rows: list[list[InlineKeyboardButton]] = []
            for row in msg.buttons:
                tg_row: list[InlineKeyboardButton] = []
                for b in row:
                    btn_kwargs: dict[str, Any] = {"text": b.text}
                    if getattr(b, "style", None):
                        btn_kwargs["style"] = b.style
                    if getattr(b, "icon_custom_emoji_id", None) and getattr(settings, "TELEGRAM_USE_CUSTOM_EMOJI", False):
                        btn_kwargs["icon_custom_emoji_id"] = b.icon_custom_emoji_id
                    if b.web_app_url:
                        btn_kwargs["web_app"] = WebAppInfo(url=b.web_app_url)
                    else:
                        btn_kwargs["callback_data"] = b.payload
                    tg_row.append(InlineKeyboardButton(**btn_kwargs))
                if tg_row:
                    tg_rows.append(tg_row)
            if tg_rows:
                reply_markup = InlineKeyboardMarkup(inline_keyboard=tg_rows)
        target_chat_id: int | str = int(msg.chat_id) if msg.chat_id.lstrip("-").isdigit() else msg.chat_id

        try:
            sent = await bot.send_message(
                chat_id=target_chat_id,
                text=msg.text,
                parse_mode=msg.parse_mode,
                reply_markup=reply_markup,
            )
            self.last_tg_message_id = getattr(sent, "message_id", None)
            return True
        except Exception as exc:
            logger.warning("Сбой отправки с форматированием HTML (%s). Пробуем plain text...", sanitize_error_msg(_redact_dispatcher_secrets(exc)))
            try:
                sent = await bot.send_message(
                    chat_id=target_chat_id,
                    text=html_to_plain_text(msg.text),
                    parse_mode=None,
                    reply_markup=reply_markup,
                )
                self.last_tg_message_id = getattr(sent, "message_id", None)
                return True
            except Exception as exc2:
                logger.error("Ошибка Telegram API при отправке через aiogram: %s", sanitize_error_msg(_redact_dispatcher_secrets(exc2)))
                return False

    async def edit_telegram_message(
        self,
        chat_id: str,
        message_id: int,
        text: str,
        buttons: Optional[list[list[Any]]] = None,
    ) -> bool:
        """Обновляет существующее сообщение в Telegram (в т.ч. кнопки с WebApp и стилями)."""
        bot = get_telegram_bot()
        if not bot or not message_id:
            return False
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

        reply_markup = None
        if buttons:
            tg_rows: list[list[InlineKeyboardButton]] = []
            for row in buttons:
                tg_row: list[InlineKeyboardButton] = []
                for b in row:
                    btn_kwargs: dict[str, Any] = {"text": b.text}
                    if getattr(b, "style", None):
                        btn_kwargs["style"] = b.style
                    if getattr(b, "web_app_url", None):
                        btn_kwargs["web_app"] = WebAppInfo(url=b.web_app_url)
                    else:
                        btn_kwargs["callback_data"] = b.payload
                    tg_row.append(InlineKeyboardButton(**btn_kwargs))
                if tg_row:
                    tg_rows.append(tg_row)
            if tg_rows:
                reply_markup = InlineKeyboardMarkup(inline_keyboard=tg_rows)
        target_chat_id: int | str = int(chat_id) if chat_id.lstrip("-").isdigit() else chat_id
        try:
            await bot.edit_message_text(
                chat_id=target_chat_id,
                message_id=message_id,
                text=text,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
            return True
        except Exception:
            return False

    async def clear_reply_markup(self, platform: str, chat_id: str, message_id: Any) -> bool:
        """Снимает устаревшую инлайн-клавиатуру со старого сообщения со сводкой."""
        if not message_id:
            return False
        plat = platform.lower().strip()
        if plat == "telegram":
            bot = get_telegram_bot()
            if not bot:
                return False
            target_chat_id: int | str = int(chat_id) if str(chat_id).lstrip("-").isdigit() else chat_id
            try:
                await bot.edit_message_reply_markup(
                    chat_id=target_chat_id,
                    message_id=int(message_id),
                    reply_markup=None,
                )
                return True
            except Exception:
                return False
        return False

    async def _send_vk(self, msg: OutboundMessage) -> bool:
        token = settings.VK_GROUP_TOKEN
        if not token:
            logger.warning("VK_GROUP_TOKEN не задан. Сообщение не отправлено в VK.")
            return False

        chat_id_str = str(msg.chat_id).strip()
        if not chat_id_str.lstrip("-").isdigit():
            logger.error("Некорректный peer_id для VK (не число): %s", sanitize_log_value(msg.chat_id, 64))
            return False

        payload: dict[str, Any] = {
            "access_token": token,
            "v": "5.199",
            "peer_id": int(chat_id_str),
            "random_id": int(time.time() * 1000) % VK_RANDOM_ID_MODULO,
            "message": clean_text_for_vk(msg.text),
        }

        if msg.buttons:
            vk_btns = [
                [
                    {
                        "action": {
                            "type": "callback",
                            "label": b.text[:MAX_VK_BUTTON_LABEL_LEN],
                            "payload": json.dumps({"action": b.payload}, ensure_ascii=False),
                        },
                        "color": "primary" if "Подтвердить" in b.text else "secondary",
                    }
                    for b in row
                ]
                for row in msg.buttons
            ]
            payload["keyboard"] = json.dumps({"inline": True, "buttons": vk_btns}, ensure_ascii=False)

        client = get_http_client(timeout=DISPATCH_HTTP_TIMEOUT_SEC)
        resp = await client.post("https://api.vk.com/method/messages.send", data=payload, timeout=DISPATCH_HTTP_TIMEOUT_SEC)
        data = resp.json()
        if "error" in data:
            logger.error("Ошибка VK API: %s", _redact_dispatcher_secrets(data["error"]))
            return False
        return True

    async def _send_whatsapp(self, msg: OutboundMessage) -> bool:
        inst_id, token = settings.GREEN_API_INSTANCE_ID, settings.GREEN_API_TOKEN
        if not inst_id or not token:
            logger.warning("Параметры GREEN_API не заданы. Сообщение не отправлено в WhatsApp.")
            return False

        host = build_green_api_host(inst_id)
        clean_cid = str(msg.chat_id).lstrip("+").strip()
        chat_id = clean_cid if clean_cid.endswith(("@c.us", "@g.us")) else f"{clean_cid}@c.us"
        plain_text = html_to_plain_text(msg.text)

        flat_buttons = [
            {"buttonId": b.payload or b.text, "buttonText": b.text[:MAX_WA_BUTTON_LABEL_LEN]}
            for row in msg.buttons
            for b in row
        ][:MAX_WA_BUTTONS]

        if msg.buttons:
            plain_text += (
                "\n\n📋 *Действия:*\n"
                "• Нажмите кнопку ниже или напишите *«Подтвердить»* (или *1*)\n"
                "• Чтобы отменить — *«Отменить»* (или *2*)\n\n"
                "✏️ *Правки:* напишите изменения обычным языком (например: _«добавь 2 кг картофеля»_)."
            )

        client = get_http_client(timeout=DISPATCH_HTTP_TIMEOUT_SEC)
        if flat_buttons:
            btn_payload = {
                "chatId": chat_id,
                "header": "📦 Заказ Co-Pilot",
                "body": plain_text,
                "footer": "Нажмите кнопку или ответьте текстом",
                "buttons": flat_buttons,
            }
            try:
                btn_resp = await client.post(
                    f"{host}/waInstance{inst_id}/sendInteractiveButtonsReply/{token}",
                    json=btn_payload,
                    timeout=DISPATCH_HTTP_TIMEOUT_SEC,
                )
                if btn_resp.status_code == 200:
                    return True
                logger.warning(
                    "Green-API sendInteractiveButtonsReply вернул %d: %s",
                    btn_resp.status_code,
                    _redact_dispatcher_secrets(btn_resp.text),
                )
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Ошибка вызова sendInteractiveButtonsReply: %s", sanitize_error_msg(_redact_dispatcher_secrets(exc)))

        resp = await client.post(
            f"{host}/waInstance{inst_id}/sendMessage/{token}",
            json={"chatId": chat_id, "message": plain_text},
            timeout=DISPATCH_HTTP_TIMEOUT_SEC,
        )
        if resp.status_code != 200:
            logger.error("Ошибка Green-API HTTP %d: %s", resp.status_code, _redact_dispatcher_secrets(resp.text))
            return False
        return True

    async def _send_max(self, msg: OutboundMessage) -> bool:
        token = settings.MAX_BOT_TOKEN
        if not token:
            logger.warning("MAX_BOT_TOKEN не задан. Сообщение не отправлено в MAX.")
            return False

        raw_base = settings.MAX_API_BASE_URL or "https://platform-api.max.ru"
        base_url = "https://platform-api.max.ru" if "max-chat.ru" in raw_base else raw_base.rstrip("/")
        headers = {"Authorization": token, "Content-Type": "application/json"}
        payload: dict[str, Any] = {"text": clean_text_for_vk(msg.text)}

        if msg.buttons:
            max_btns = [
                row_btns
                for row in msg.buttons
                if (
                    row_btns := [
                        {"type": "callback", "text": b.text, "payload": b.payload or b.text}
                        for b in row
                        if not getattr(b, "web_app_url", None)
                    ]
                )
            ]
            if max_btns:
                payload["attachments"] = [{"type": "inline_keyboard", "payload": {"buttons": max_btns}}]

        client = get_http_client(timeout=DISPATCH_HTTP_TIMEOUT_SEC)
        cid = str(msg.chat_id).strip()
        last_resp: Optional[httpx.Response] = None
        for query_params in ({"chat_id": cid}, {"user_id": cid}):
            resp = await client.post(
                f"{base_url}/messages",
                params=query_params,
                json=payload,
                headers=headers,
                timeout=DISPATCH_HTTP_TIMEOUT_SEC,
            )
            last_resp = resp
            if resp.status_code in (200, 201):
                try:
                    mid = resp.json().get("message", {}).get("body", {}).get("mid")
                    self.last_max_message_id = str(mid) if mid else None
                except Exception:
                    self.last_max_message_id = None
                return True
            if resp.status_code not in (400, 404):
                break

        if last_resp is not None:
            logger.error(
                "Ошибка MAX API (chat_id %s) HTTP %d: %s",
                sanitize_log_value(msg.chat_id, 128),
                last_resp.status_code,
                _redact_dispatcher_secrets(last_resp.text),
            )
        return False

    async def edit_max_message(
        self,
        message_id: str,
        text: str,
        buttons: Optional[list[list[Any]]] = None,
    ) -> bool:
        """Обновляет существующее сообщение в MAX (замена индикатора ожидания на карточку заказа)."""
        token = settings.MAX_BOT_TOKEN
        if not token or not message_id:
            return False
        raw_base = settings.MAX_API_BASE_URL or "https://platform-api.max.ru"
        base_url = "https://platform-api.max.ru" if "max-chat.ru" in raw_base else raw_base.rstrip("/")
        headers = {"Authorization": token, "Content-Type": "application/json"}
        payload: dict[str, Any] = {"text": clean_text_for_vk(text)}
        if buttons:
            max_btns = [
                row_btns
                for row in buttons
                if (
                    row_btns := [
                        {"type": "callback", "text": b.text, "payload": b.payload or b.text}
                        for b in row
                        if not getattr(b, "web_app_url", None)
                    ]
                )
            ]
            if max_btns:
                payload["attachments"] = [{"type": "inline_keyboard", "payload": {"buttons": max_btns}}]
        try:
            client = get_http_client(timeout=DISPATCH_HTTP_TIMEOUT_SEC)
            resp = await client.put(
                f"{base_url}/messages",
                params={"message_id": message_id},
                json=payload,
                headers=headers,
                timeout=DISPATCH_HTTP_TIMEOUT_SEC,
            )
            return resp.status_code in (200, 201)
        except Exception:
            return False

    async def delete_message(self, platform: str, chat_id: str, message_id: Any) -> bool:
        """Удаляет временное служебное сообщение-подсказку, чтобы не засорять чат."""
        if not message_id:
            return False
        plat = platform.lower().strip()
        if plat == "telegram":
            bot = get_telegram_bot()
            if not bot:
                return False
            target_chat_id: int | str = int(chat_id) if str(chat_id).lstrip("-").isdigit() else chat_id
            try:
                await bot.delete_message(chat_id=target_chat_id, message_id=int(message_id))
                return True
            except Exception:
                return False
        if plat == "max" and settings.MAX_BOT_TOKEN:
            raw_base = settings.MAX_API_BASE_URL or "https://platform-api.max.ru"
            base_url = "https://platform-api.max.ru" if "max-chat.ru" in raw_base else raw_base.rstrip("/")
            try:
                client = get_http_client(timeout=DISPATCH_HTTP_TIMEOUT_SEC)
                resp = await client.delete(
                    f"{base_url}/messages",
                    params={"message_id": str(message_id)},
                    headers={"Authorization": settings.MAX_BOT_TOKEN},
                    timeout=DISPATCH_HTTP_TIMEOUT_SEC,
                )
                return resp.status_code in (200, 204)
            except Exception:
                return False
        return False


dispatcher = OmnichannelDispatcher()
