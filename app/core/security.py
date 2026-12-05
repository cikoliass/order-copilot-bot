import hmac
import ipaddress
import logging
import re
import socket
import urllib.parse
from typing import Any, Optional
from fastapi import HTTPException, Request, status
from app.core.config import settings

logger = logging.getLogger(__name__)

MIN_PROD_WEBHOOK_SECRET_LEN = 16
MIN_PROD_CHANNEL_SECRET_LEN = 12
MAX_DOWNLOAD_URL_LENGTH = 2048
MAX_SANITIZED_ERR_LENGTH = 500
MIN_MASKABLE_SECRET_LEN = 6

FORBIDDEN_DEFAULT_SECRETS: frozenset[str] = frozenset({
    "",
    "super_secret_webhook_salt_123",
    "your_super_secret_webhook_salt_here",
    "your_telegram_bot_token",
    "your_vk_secret",
    "your_vk_group_token",
    "your_green_api_token",
    "your_max_bot_token",
    "your_yandex_api_key",
    "changeme",
    "changeme_redis_pass",
    "changeme_pg_pass",
    "secret",
})

ALLOWED_MEDIA_HOSTS: frozenset[str] = frozenset({
    "api.telegram.org",
    "psv4.userapi.com",
    "platform-api.max.ru",
    "platform-api2.max.ru",
    "media.green-api.com",
    "storage.yandexcloud.net",
})

ALLOWED_MEDIA_SUFFIXES: tuple[str, ...] = (
    ".userapi.com",
    ".vkuseraudio.net",
    ".greenapi.com",
    ".green-api.com",
    ".max.ru",
    ".oneme.ru",
    ".mycdn.me",
    ".okcdn.ru",
    ".vkcdn.ru",
    ".tamtam.chat",
)

_IPV6_NAT64_NET = ipaddress.IPv6Network("64:ff9b::/96")
_IPV6_6TO4_NET = ipaddress.IPv6Network("2002::/16")
_IPV6_TEREDO_NET = ipaddress.IPv6Network("2001::/32")

_RESERVED_IPV4_NETS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("0.0.0.0/8"),       # RFC 1122: "This network"
    ipaddress.IPv4Network("100.64.0.0/10"),   # Carrier-Grade NAT (RFC 6598)
    ipaddress.IPv4Network("192.0.0.0/24"),    # IETF Protocol Assignments (RFC 6890)
    ipaddress.IPv4Network("198.18.0.0/15"),   # Network Benchmark tests (RFC 2544)
    ipaddress.IPv4Network("240.0.0.0/4"),     # Class E Reserved (RFC 1112)
)

_BITRIX_REST_URL_RE = re.compile(r"https?://[^\s/]+/rest/\d+/[^/\s]+")
_DISPATCHER_PATH_TOKEN_RE = re.compile(
    r"/(sendMessage|sendInteractiveButtonsReply|receiveNotification|deleteNotification)/[^/\s?]+"
)
_AUTH_HEADER_RE = re.compile(r"(?i)\b(Api-Key|Bearer)\s+[^\s,;\"']+")
_QUERY_SECRET_RE = re.compile(r"(?i)([?&](?:secret|token|access_token|key)=)[^&\s\"']+")
_TG_BOT_TOKEN_RE = re.compile(r"bot[0-9]+:[A-Za-z0-9_\-]+")
_URL_CREDS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+\-.]*://)([^/\s@:]*):([^/\s@]+)@")
_LOG_CTRL_RE = re.compile(r"[\r\n\x00-\x1f\x7f]+")


def mask_url_credentials(url: Optional[str]) -> str:
    """Маскирует логин/пароль в URL (например Redis/PostgreSQL/HTTP proxy) перед логированием."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    return _URL_CREDS_RE.sub(lambda m: f"{m.group(1)}{'***' if m.group(2) else ''}:***@", raw)


def safe_compare_digest(a: Optional[str], b: Optional[str]) -> bool:
    """Constant-time сравнение строк в UTF-8 без падения TypeError на не-ASCII символах."""
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def is_valid_channel_secret(secret_val: Optional[str]) -> bool:
    """Проверяет, что секрет канала задан и не является публичной заглушкой из .env.example."""
    secret = (secret_val or "").strip()
    if not secret or secret in FORBIDDEN_DEFAULT_SECRETS:
        return False
    if (settings.APP_ENV or "").lower().strip() != "test" and len(secret) < MIN_PROD_CHANNEL_SECRET_LEN:
        return False
    return True


def verify_webhook_auth(
    request: Request,
    secret_header_name: Optional[str] = None,
    allow_query: bool = False,
    expected_secret: Optional[str] = None,
) -> None:
    """
    Проверка подлинности вебхука по переданному секрету или WEBHOOK_SECRET:
    - Защищает эндпоинты от подделки запросов и несанкционированного доступа.
    - Запрещает передачу секрета через URL-параметры (?secret=...) по умолчанию (защита от утечки в логах).
    """
    explicit = (expected_secret or "").strip()
    expected = explicit if explicit else (settings.WEBHOOK_SECRET or "").strip()
    if expected in FORBIDDEN_DEFAULT_SECRETS or len(expected) < MIN_PROD_WEBHOOK_SECRET_LEN:
        logger.critical("Запрос отклонен: WEBHOOK_SECRET не настроен или использует небезопасное дефолтное значение!")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Server security misconfiguration: insecure or missing WEBHOOK_SECRET",
        )

    if secret_header_name:
        header_val = request.headers.get(secret_header_name)
        if header_val and safe_compare_digest(header_val, expected):
            return

    generic_val = request.headers.get("X-Webhook-Secret")
    if generic_val and safe_compare_digest(generic_val, expected):
        return

    auth_hdr = request.headers.get("Authorization", "")
    if auth_hdr.startswith("Bearer "):
        token = auth_hdr.split(" ", 1)[1].strip()
        if safe_compare_digest(token, expected):
            return
    elif auth_hdr and safe_compare_digest(auth_hdr, expected):
        return

    if allow_query:
        query_secret = request.query_params.get("secret") or request.query_params.get("token")
        if query_secret and safe_compare_digest(query_secret, expected):
            return

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Forbidden: Invalid or missing webhook secret",
    )


def is_safe_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Проверка IP на отсутствие в приватных, петлевых, сервисных и зарезервированных диапазонах."""
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped:
            ip_obj = ip_obj.ipv4_mapped
        elif ip_obj in _IPV6_NAT64_NET:
            return is_safe_ip(ipaddress.IPv4Address(ip_obj.packed[-4:]))
        elif ip_obj in _IPV6_6TO4_NET:
            return is_safe_ip(ipaddress.IPv4Address(ip_obj.packed[2:6]))
        elif ip_obj in _IPV6_TEREDO_NET:
            return is_safe_ip(ipaddress.IPv4Address(bytes(b ^ 0xFF for b in ip_obj.packed[-4:])))

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    ):
        return False

    if isinstance(ip_obj, ipaddress.IPv4Address):
        for net in _RESERVED_IPV4_NETS:
            if ip_obj in net:
                return False

    return True


def is_safe_url_for_download(url: str) -> bool:
    """Строгая проверка URL: только HTTPS, только доверенные CDN мессенджеров и безопасные IP."""
    try:
        if not url or len(url) > MAX_DOWNLOAD_URL_LENGTH:
            return False
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.fragment:
            return False

        hostname = (parsed.hostname or "").strip().lower()
        if not hostname:
            return False

        if parsed.port is not None and parsed.port != 443:
            return False

        is_allowed_host = (
            hostname in ALLOWED_MEDIA_HOSTS
            or any(hostname.endswith(sfx) for sfx in ALLOWED_MEDIA_SUFFIXES)
        )
        if not is_allowed_host:
            return False

        addr_info = socket.getaddrinfo(hostname, 443)
        if not addr_info:
            return False

        return all(is_safe_ip(ipaddress.ip_address(item[4][0])) for item in addr_info)
    except (OSError, ValueError):
        return False


def escape_like_wildcards(val: str) -> str:
    """Экранирует специальные символы SQL LIKE (%, _, \\) для предотвращения wildcard-инъекций."""
    return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def sanitize_log_value(value: Any, max_len: int = 200) -> str:
    """Удаляет управляющие символы и переводы строк для защиты от CRLF Log Injection."""
    cleaned = _LOG_CTRL_RE.sub(" ", str(value or "")).strip()
    return cleaned[:max_len]


def sanitize_error_msg(err: Exception | str) -> str:
    """Удаляет секретные URL вебхуков Битрикс24, API-ключи и учетные данные из текста ошибок."""
    msg = str(err).strip() or repr(err)
    if settings.BITRIX_WEBHOOK_URL:
        msg = msg.replace(settings.BITRIX_WEBHOOK_URL.rstrip("/"), "https://***BITRIX_REDACTED***")
    for secret in (
        settings.ONEC_PASSWORD,
        settings.ONEC_FRESH_PASSWORD,
        settings.YANDEX_API_KEY,
        settings.WEBHOOK_SECRET,
        settings.TELEGRAM_WEBHOOK_SECRET,
        settings.WHATSAPP_WEBHOOK_SECRET,
        settings.MAX_WEBHOOK_SECRET,
        settings.INTERNAL_WEBHOOK_SECRET,
        settings.VK_SECRET_KEY,
        settings.VK_CONFIRMATION_CODE,
        settings.TELEGRAM_BOT_TOKEN,
        settings.VK_GROUP_TOKEN,
        settings.GREEN_API_TOKEN,
        settings.MAX_BOT_TOKEN,
    ):
        if secret and len(secret) >= MIN_MASKABLE_SECRET_LEN:
            msg = msg.replace(secret, "***")
    msg = _URL_CREDS_RE.sub(lambda m: f"{m.group(1)}{'***' if m.group(2) else ''}:***@", msg)
    msg = _TG_BOT_TOKEN_RE.sub("bot***:***", msg)
    msg = _BITRIX_REST_URL_RE.sub("https://***/rest/***/***", msg)
    msg = _AUTH_HEADER_RE.sub(r"\1 ***", msg)
    msg = _QUERY_SECRET_RE.sub(r"\1***", msg)
    msg = _DISPATCHER_PATH_TOKEN_RE.sub(r"/\1/***", msg)
    return _LOG_CTRL_RE.sub(" ", msg).strip()[:MAX_SANITIZED_ERR_LENGTH]


def redact_dispatcher_secrets(err: Any) -> str:
    """Маскирует токены мессенджеров (Green-API, Telegram, VK, MAX) в тексте ошибок."""
    msg = str(err)
    for secret in (
        settings.GREEN_API_TOKEN,
        settings.TELEGRAM_BOT_TOKEN,
        settings.VK_GROUP_TOKEN,
        settings.VK_SECRET_KEY,
        settings.MAX_BOT_TOKEN,
    ):
        if secret and len(secret) >= MIN_MASKABLE_SECRET_LEN:
            msg = msg.replace(secret, "***REDACTED***")
    msg = _TG_BOT_TOKEN_RE.sub("bot***REDACTED***", msg)
    msg = _URL_CREDS_RE.sub(lambda m: f"{m.group(1)}{'***' if m.group(2) else ''}:***REDACTED***@", msg)
    msg = _QUERY_SECRET_RE.sub(r"\1***REDACTED***", msg)
    msg = _DISPATCHER_PATH_TOKEN_RE.sub(r"/\1/***REDACTED***", msg)
    return _LOG_CTRL_RE.sub(" ", msg).strip()
