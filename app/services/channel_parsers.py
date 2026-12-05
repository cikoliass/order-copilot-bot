import json
import logging
from typing import Any, Optional
from pydantic import ValidationError
from app.services.schemas import InboundMessage

logger = logging.getLogger(__name__)

MAX_USER_OR_CHAT_ID_LEN = 128
MAX_FIELD_LEN = 256
GREEN_API_PREFIX_LEN = 4

_VK_VOICE_ATTACHMENT_TYPES = ("audio_message", "doc")
_MAX_AUDIO_ATTACHMENT_TYPES = ("audio", "voice", "file", "audio_message", "video")
_WA_BUTTON_RESPONSE_TYPES = (
    "buttonsResponseMessage",
    "templateButtonReplyMessage",
    "interactiveButtonsResponse",
)


def build_green_api_host(instance_id: str) -> str:
    """Формирует базовый URL Green-API по префиксу instance_id."""
    if len(instance_id) >= GREEN_API_PREFIX_LEN:
        return f"https://{instance_id[:GREEN_API_PREFIX_LEN]}.api.greenapi.com"
    return "https://api.green-api.com"


def build_inbound_safe(
    platform: str,
    platform_user_id: Any,
    chat_id: Any,
    text: Optional[str] = None,
    voice_bytes: Optional[bytes] = None,
    voice_url: Optional[str] = None,
    voice_file_id: Optional[str] = None,
    callback_data: Optional[str] = None,
) -> Optional[InboundMessage]:
    """Безопасная сборка InboundMessage с защитой от неперехваченного ValidationError в вебхуках."""
    uid_str = str(platform_user_id or "").strip()
    cid_str = str(chat_id or uid_str).strip()
    if (
        not uid_str
        or len(uid_str) > MAX_USER_OR_CHAT_ID_LEN
        or not cid_str
        or len(cid_str) > MAX_USER_OR_CHAT_ID_LEN
    ):
        logger.warning("Отклонен вебхук %s с некорректным user_id/chat_id", platform)
        return None

    cb_clean = str(callback_data).strip()[:MAX_FIELD_LEN] if callback_data is not None else None
    vf_clean = str(voice_file_id).strip()[:MAX_FIELD_LEN] if voice_file_id is not None else None
    try:
        return InboundMessage(
            platform=platform,
            platform_user_id=uid_str,
            chat_id=cid_str,
            text=text if isinstance(text, str) else None,
            voice_bytes=voice_bytes,
            voice_url=voice_url if isinstance(voice_url, str) else None,
            voice_file_id=vf_clean,
            callback_data=cb_clean,
        )
    except ValidationError as exc:
        logger.warning("Ошибка валидации InboundMessage (%s): %s", platform, exc)
        return None


def extract_vk_voice_url(raw_attachments: Any) -> Optional[str]:
    """Извлекает ссылку на голосовое сообщение из вложений VK."""
    attachments = raw_attachments if isinstance(raw_attachments, list) else []
    for att in attachments:
        if not isinstance(att, dict):
            continue
        att_type = att.get("type")
        if att_type in _VK_VOICE_ATTACHMENT_TYPES:
            sub_dict = att.get(att_type)
            if isinstance(sub_dict, dict):
                voice_url = sub_dict.get("link_ogg") or sub_dict.get("url")
                if voice_url:
                    return str(voice_url)
    return None


def extract_vk_callback_action(raw_payload: Any) -> Optional[str]:
    """Извлекает action из payload callback-кнопки VK."""
    if isinstance(raw_payload, str):
        try:
            parsed = json.loads(raw_payload)
            return parsed.get("action") if isinstance(parsed, dict) else str(parsed)
        except (json.JSONDecodeError, TypeError):
            return raw_payload
    if isinstance(raw_payload, dict):
        action = raw_payload.get("action")
        return str(action) if action is not None else None
    if raw_payload is not None:
        return str(raw_payload)
    return None


def parse_whatsapp_incoming(
    data: dict[str, Any],
) -> Optional[InboundMessage]:
    """Парсит входящее сообщение WhatsApp (Green-API) в InboundMessage."""
    if data.get("typeWebhook") != "incomingMessageReceived":
        return None

    raw_mdata = data.get("messageData")
    msg_data = raw_mdata if isinstance(raw_mdata, dict) else {}
    raw_sdata = data.get("senderData")
    sender_data = raw_sdata if isinstance(raw_sdata, dict) else {}
    sender_id = str(sender_data.get("sender") or "").replace("@c.us", "").strip()
    chat_id = str(sender_data.get("chatId") or sender_id).strip()
    type_msg = msg_data.get("typeMessage")

    text: Optional[str] = None
    voice_url: Optional[str] = None
    callback_data: Optional[str] = None

    if type_msg == "textMessage":
        raw_tdata = msg_data.get("textMessageData")
        text = raw_tdata.get("textMessage") if isinstance(raw_tdata, dict) else None
    elif type_msg == "extendedTextMessage":
        raw_edata = msg_data.get("extendedTextMessageData")
        text = raw_edata.get("text") if isinstance(raw_edata, dict) else None
    elif type_msg in ("audioMessage", "voiceMessage"):
        raw_fdata = msg_data.get("fileMessageData")
        voice_url = raw_fdata.get("downloadUrl") if isinstance(raw_fdata, dict) else None
    elif type_msg in _WA_BUTTON_RESPONSE_TYPES:
        btn = (
            msg_data.get("interactiveButtonsResponse")
            or msg_data.get("buttonsResponseMessage")
            or msg_data.get("buttonsResponseMessageData")
            or msg_data.get("templateButtonReplyMessage")
        )
        if isinstance(btn, dict):
            callback_data = btn.get("selectedId") or btn.get("selectedButtonId")
            text = btn.get("selectedDisplayText") or btn.get("selectedButtonText") or callback_data

    if not sender_id or not (text or voice_url or callback_data):
        return None

    return build_inbound_safe(
        platform="whatsapp",
        platform_user_id=sender_id,
        chat_id=chat_id,
        text=text,
        voice_url=voice_url,
        callback_data=callback_data,
    )


def extract_max_audio_url(raw_attachments: Any) -> Optional[str]:
    """Извлекает ссылку на аудио/файл из вложений MAX."""
    attachments = raw_attachments if isinstance(raw_attachments, list) else []
    for att in attachments:
        if isinstance(att, dict) and att.get("type") in _MAX_AUDIO_ATTACHMENT_TYPES:
            payload = att.get("payload")
            url = payload.get("url") if isinstance(payload, dict) else att.get("url")
            if url:
                return str(url)
    return None
