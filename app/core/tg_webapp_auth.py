import hashlib
import hmac
import json
import time
import urllib.parse
from typing import Any, Optional
from fastapi import HTTPException, Request, status
from pydantic import BaseModel
from app.core import database as db
from app.core.config import settings

MAX_INIT_DATA_AGE_SEC = 86400


class WebAppUser(BaseModel):
    """Авторизованный пользователь Telegram Mini App."""
    telegram_user_id: str
    session_id: str
    first_name: str = ""
    username: str = ""
    is_authorized: bool = True
    counterparty_name: str = ""
    inn: str = ""
    counterparty_1c_id: Optional[str] = None


def verify_telegram_init_data(
    init_data: str,
    bot_token: str,
    max_age_sec: int = MAX_INIT_DATA_AGE_SEC,
) -> Optional[dict[str, Any]]:
    """Криптографическая проверка Telegram Mini App initData (HMAC-SHA256)."""
    if not init_data or not bot_token:
        return None
    parsed = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        return None

    auth_date_raw = parsed.get("auth_date")
    if auth_date_raw and auth_date_raw.isdigit() and max_age_sec > 0:
        if (time.time() - int(auth_date_raw)) > max_age_sec:
            return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calc_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc_hash, received_hash):
        return None

    user_raw = parsed.get("user")
    if not user_raw:
        return None
    try:
        user_obj = json.loads(user_raw)
        return user_obj if isinstance(user_obj, dict) and user_obj.get("id") else None
    except (ValueError, TypeError):
        return None


def _extract_init_data_from_request(request: Request) -> str:
    hdr = (request.headers.get("X-Telegram-Init-Data") or "").strip()
    if hdr:
        return hdr
    auth = (request.headers.get("Authorization") or "").strip()
    if auth.lower().startswith("tma "):
        return auth[4:].strip()
    return ""


async def get_webapp_user(request: Request) -> WebAppUser:
    """FastAPI-зависимость: проверяет initData и привязку клиента в client_bindings."""
    init_data = _extract_init_data_from_request(request)
    user_obj = verify_telegram_init_data(init_data, settings.TELEGRAM_BOT_TOKEN)
    if not user_obj:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing Telegram initData",
        )

    uid = str(user_obj["id"]).strip()
    binding = await db.get_client_binding("telegram", uid)
    if settings.REQUIRE_CLIENT_AUTH and not binding:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is not bound to an active counterparty",
        )

    return WebAppUser(
        telegram_user_id=uid,
        session_id=f"telegram:{uid}",
        first_name=str(user_obj.get("first_name") or ""),
        username=str(user_obj.get("username") or ""),
        is_authorized=bool(binding) or not settings.REQUIRE_CLIENT_AUTH,
        counterparty_name=binding.counterparty_name if binding else "",
        inn=binding.inn if binding else "",
        counterparty_1c_id=(binding.counterparty_1c_id or None) if binding else None,
    )
