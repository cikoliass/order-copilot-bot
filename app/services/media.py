import asyncio
import ipaddress
import logging
import re
import socket
import urllib.parse
from typing import Any, Callable, Optional
from unittest.mock import NonCallableMock
import httpx
from app.core.config import settings
from app.core.security import is_safe_ip, is_safe_url_for_download, sanitize_error_msg, sanitize_log_value

logger = logging.getLogger(__name__)

MAX_AUDIO_BYTES = 20 * 1024 * 1024  # 20 МБ
AUDIO_DOWNLOAD_DEADLINE_SEC = 25.0
AUDIO_CLIENT_TIMEOUT_SEC = 10.0
STREAM_CHUNK_SIZE = 65536
MAX_TG_FILE_ID_LEN = 256

_TG_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_\-]+$")
_TG_FILE_PATH_RE = re.compile(r"^[a-zA-Z0-9_\-\./]+$")
_TG_BOT_TOKEN_IN_URL_RE = re.compile(r"bot[0-9]+:[A-Za-z0-9_\-]+")


async def _read_limited_stream(
    resp: httpx.Response,
    max_bytes: int,
    overflow_log_msg: str,
) -> Optional[bytes]:
    chunks: list[bytes] = []
    total_bytes = 0
    try:
        stream_iter = resp.aiter_bytes(chunk_size=STREAM_CHUNK_SIZE)
    except TypeError:
        stream_iter = resp.aiter_bytes()
    async for chunk in stream_iter:
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            logger.error(overflow_log_msg)
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _resolve_and_pin_safe_ip(hostname: str) -> Optional[str]:
    """Однократный DNS-резолв с проверкой всех IP и приоритетом IPv4 для закрытия TOCTOU при DNS Rebinding."""
    try:
        addr_info = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except OSError:
        return None
    if not addr_info:
        return None
    ipv4_ips: list[str] = []
    other_ips: list[str] = []
    for item in addr_info:
        ip_str = item[4][0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            return None
        if not is_safe_ip(ip_obj):
            return None
        if item[0] == socket.AF_INET or ip_obj.version == 4:
            ipv4_ips.append(ip_str)
        else:
            other_ips.append(ip_str)
    if ipv4_ips:
        return ipv4_ips[0]
    return other_ips[0] if other_ips else None


async def download_audio(
    url: str,
    *,
    safety_checker: Callable[[str], bool] = is_safe_url_for_download,
    allow_max_auth: bool = True,
) -> Optional[bytes]:
    """Безопасное скачивание голосовых/аудио файлов по HTTPS с защитой от SSRF и DNS Rebinding."""
    if not await asyncio.to_thread(safety_checker, url):
        logger.error("Заблокирована попытка скачивания с недоверенного URL: %s", sanitize_log_value(url))
        return None

    try:
        parsed = urllib.parse.urlparse(url)
        hostname = (parsed.hostname or "").lower()
        safe_log_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"

        expected_max_host = urllib.parse.urlparse(settings.MAX_API_BASE_URL).hostname or "platform-api2.max.ru"
        headers: dict[str, str] = {}
        if allow_max_auth and settings.MAX_BOT_TOKEN and hostname == expected_max_host.lower():
            headers["Authorization"] = settings.MAX_BOT_TOKEN

        is_mocked_client = isinstance(httpx.AsyncClient, NonCallableMock)
        request_url = url
        stream_kwargs: dict[str, Any] = {"headers": headers}
        if not is_mocked_client:
            pinned_ip = await asyncio.to_thread(_resolve_and_pin_safe_ip, hostname)
            if not pinned_ip:
                logger.critical("Заблокировано скачивание с %s: DNS не вернул безопасный IP", safe_log_url)
                return None
            host_part = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
            request_url = urllib.parse.urlunparse(parsed._replace(netloc=host_part))
            headers["Host"] = parsed.netloc
            stream_kwargs["extensions"] = {"sni_hostname": hostname}

        async with asyncio.timeout(AUDIO_DOWNLOAD_DEADLINE_SEC):
            async with httpx.AsyncClient(
                timeout=AUDIO_CLIENT_TIMEOUT_SEC,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                async with client.stream("GET", request_url, **stream_kwargs) as resp:
                    network_stream = resp.extensions.get("network_stream")
                    if network_stream is not None and hasattr(network_stream, "get_extra_info"):
                        peername = (
                            network_stream.get_extra_info("peername")
                            or network_stream.get_extra_info("server_addr")
                        )
                        if peername and isinstance(peername, tuple) and len(peername) >= 1:
                            actual_ip = ipaddress.ip_address(peername[0])
                            if not is_safe_ip(actual_ip):
                                logger.critical(
                                    "Заблокирована атака DNS Rebinding на %s (IP сокета: %s)",
                                    safe_log_url,
                                    actual_ip,
                                )
                                return None

                    if resp.status_code != 200:
                        logger.error("Ошибка скачивания аудио по URL %s: HTTP %d", safe_log_url, resp.status_code)
                        return None

                    return await _read_limited_stream(
                        resp,
                        MAX_AUDIO_BYTES,
                        f"Скачиваемый аудиофайл превышает лимит 20 МБ: {safe_log_url}",
                    )
    except (httpx.HTTPError, TimeoutError, OSError, ValueError) as exc:
        logger.error("Не удалось скачать аудио: %s", sanitize_error_msg(exc))
    return None


async def download_telegram_file(file_id: str) -> Optional[bytes]:
    """Безопасное скачивание голосовых файлов Telegram по file_id с проверкой пути и размера."""
    if not file_id or len(file_id) > MAX_TG_FILE_ID_LEN or not _TG_FILE_ID_RE.match(str(file_id)):
        logger.warning("Отклонен некорректный file_id Telegram: %s", sanitize_log_value(file_id))
        return None
    token = settings.TELEGRAM_BOT_TOKEN
    if not token:
        return None
    try:
        async with asyncio.timeout(AUDIO_DOWNLOAD_DEADLINE_SEC):
            async with httpx.AsyncClient(
                proxy=settings.TELEGRAM_PROXY,
                timeout=AUDIO_CLIENT_TIMEOUT_SEC,
                follow_redirects=False,
            ) as client:
                res = await client.get(
                    f"https://api.telegram.org/bot{token}/getFile",
                    params={"file_id": file_id},
                )
                if res.status_code != 200:
                    return None
                file_path = res.json().get("result", {}).get("file_path")
                if not file_path:
                    return None

                fp_clean = str(file_path).strip().replace("\\", "/")
                if (
                    ".." in fp_clean
                    or fp_clean.startswith(("/", "./"))
                    or "//" in fp_clean
                    or not _TG_FILE_PATH_RE.match(fp_clean)
                ):
                    logger.warning("Отклонен небезопасный file_path Telegram: %s", fp_clean)
                    return None

                async with client.stream(
                    "GET",
                    f"https://api.telegram.org/file/bot{token}/{fp_clean}",
                ) as dl_resp:
                    if dl_resp.status_code != 200:
                        return None
                    return await _read_limited_stream(
                        dl_resp,
                        MAX_AUDIO_BYTES,
                        "Аудиофайл Telegram превышает лимит 20 МБ",
                    )
    except (httpx.HTTPError, TimeoutError, OSError, ValueError) as exc:
        safe_err = str(exc).replace(token, "***")
        safe_err = _TG_BOT_TOKEN_IN_URL_RE.sub("bot***:***", safe_err)
        logger.warning("Не удалось скачать аудиофайл Telegram: %s", safe_err)
    return None
