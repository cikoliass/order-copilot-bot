import asyncio
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

import httpx

from app.core.config import BASE_DIR, settings
from app.core.security import sanitize_error_msg

logger = logging.getLogger("app.services.tunnel")

_TRYCLOUDFLARE_RE = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
_TUNA_RE = re.compile(r"https://[a-zA-Z0-9.-]+\.(?:tuna\.am|tuna\.free|2na\.am)")
_DEFAULT_PORT = 8001
_TUNNEL_STARTUP_TIMEOUT_SEC = 10.0
_MAX_START_ATTEMPTS = 2
_RETRY_BACKOFF_SEC = 2.0
_WATCHDOG_INTERVAL_SEC = 10.0
_WATCHDOG_MAX_BACKOFF_SEC = 60.0

_proc: Optional[subprocess.Popen[str]] = None
_proc_lock = threading.Lock()
_prefer_tuna = False


def _find_tuna() -> Optional[str]:
    """Ищет исполняемый файл tuna в PATH и директориях WinGet."""
    found = shutil.which("tuna")
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        winget_pkgs = Path(local_app) / "Microsoft" / "WinGet" / "Packages"
        if winget_pkgs.exists():
            for match in winget_pkgs.glob("yuccastream.tuna*/tuna.exe"):
                if match.is_file():
                    return str(match)
    return None


def _find_cloudflared() -> Optional[str]:
    """Ищет исполняемый файл cloudflared в PATH и стандартных директориях Windows."""
    found = shutil.which("cloudflared")
    if found:
        return found
    for candidate in (
        r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
        r"C:\Program Files\cloudflared\cloudflared.exe",
    ):
        if os.path.isfile(candidate):
            return candidate
    return None


def should_auto_start_tunnel() -> bool:
    """Определяет, нужно ли автоматически поднимать временный Cloudflare Tunnel."""
    if (settings.APP_ENV or "").lower().strip() == "test":
        return False
    if not settings.ENABLE_POLLING_BRIDGES:
        return False
    current_url = (settings.TELEGRAM_WEBAPP_URL or "").strip().lower()
    return (
        not current_url
        or "trycloudflare.com" in current_url
        or "tuna.am" in current_url
        or "tuna.free" in current_url
        or "2na.am" in current_url
    )


def _update_env_webapp_url(new_url: str, env_path: Optional[Path] = None) -> None:
    """Обновляет TELEGRAM_WEBAPP_URL в файле .env, сохраняя остальные строки."""
    target = env_path or (BASE_DIR / ".env")
    if not target.exists():
        return
    try:
        content = target.read_text(encoding="utf-8")
        lines = content.splitlines(keepends=True)
        updated = False
        new_lines: list[str] = []
        for line in lines:
            if line.lstrip().startswith("TELEGRAM_WEBAPP_URL="):
                ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
                new_lines.append(f"TELEGRAM_WEBAPP_URL={new_url}{ending}")
                updated = True
            else:
                new_lines.append(line)
        if not updated:
            if new_lines and not new_lines[-1].endswith("\n"):
                new_lines[-1] += "\n"
            new_lines.append(f"TELEGRAM_WEBAPP_URL={new_url}\n")
        new_content = "".join(new_lines)
        if new_content != content:
            target.write_text(new_content, encoding="utf-8")
    except Exception as exc:
        logger.warning("Не удалось обновить TELEGRAM_WEBAPP_URL в .env: %s", sanitize_error_msg(exc))


def _drain_output(
    proc: subprocess.Popen[str],
    url_event: threading.Event,
    url_holder: list[str],
    pattern: re.Pattern[str] = _TRYCLOUDFLARE_RE,
) -> None:
    """Читает вывод туннеля в реальном времени и фиксирует публичный URL."""
    if proc.stdout is None:
        return
    try:
        for line in proc.stdout:
            if not url_event.is_set():
                match = pattern.search(line)
                if match:
                    url_holder.append(match.group(0))
                    url_event.set()
    except Exception:
        pass


def _start_single_attempt_sync(exe: str, local_port: int) -> Optional[str]:
    """Одна попытка запуска cloudflared с таймаутом _TUNNEL_STARTUP_TIMEOUT_SEC."""
    global _proc
    stop_cloudflared_tunnel()

    url_event = threading.Event()
    url_holder: list[str] = []

    cmd = [
        exe,
        "tunnel",
        "--url",
        f"http://127.0.0.1:{local_port}",
        "--protocol",
        "http2",
        "--edge-ip-version",
        "4",
        "--no-autoupdate",
    ]

    with _proc_lock:
        _proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        reader = threading.Thread(
            target=_drain_output,
            args=(_proc, url_event, url_holder, _TRYCLOUDFLARE_RE),
            daemon=True,
        )
        reader.start()

    if not url_event.wait(timeout=_TUNNEL_STARTUP_TIMEOUT_SEC) or not url_holder:
        stop_cloudflared_tunnel()
        return None

    return f"{url_holder[0]}/webapp"


def _start_tuna_fallback_sync(local_port: int) -> Optional[str]:
    """Резервный запуск Tuna, если cloudflared недоступен на текущей сети."""
    global _proc
    tuna_exe = _find_tuna()
    if not tuna_exe:
        return None
    stop_cloudflared_tunnel()
    url_event = threading.Event()
    url_holder: list[str] = []
    with _proc_lock:
        _proc = subprocess.Popen(
            [tuna_exe, "http", str(local_port), "--subdomain=polar-lagoon-9030"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        reader = threading.Thread(
            target=_drain_output,
            args=(_proc, url_event, url_holder, _TUNA_RE),
            daemon=True,
        )
        reader.start()
    if not url_event.wait(timeout=10.0) or not url_holder:
        stop_cloudflared_tunnel()
        return None
    return f"{url_holder[0]}/webapp"


def _start_process_sync(local_port: int) -> Optional[str]:
    """Запускает туннель (cloudflared или резервный Tuna) и обновляет TELEGRAM_WEBAPP_URL."""
    global _prefer_tuna
    current_url = (settings.TELEGRAM_WEBAPP_URL or "").strip().lower()
    tuna_configured = any(dom in current_url for dom in ("tuna.am", "tuna.free", "2na.am"))

    if (_prefer_tuna or tuna_configured) and _find_tuna():
        tuna_url = _start_tuna_fallback_sync(local_port)
        if tuna_url:
            settings.TELEGRAM_WEBAPP_URL = tuna_url
            _update_env_webapp_url(tuna_url)
            logger.info("🌐 Tuna Tunnel запущен: %s", tuna_url)
            return tuna_url

    exe = _find_cloudflared()
    if exe:
        for attempt in range(1, _MAX_START_ATTEMPTS + 1):
            started_at = time.monotonic()
            webapp_url = _start_single_attempt_sync(exe, local_port)
            elapsed = time.monotonic() - started_at
            if webapp_url:
                _prefer_tuna = False
                settings.TELEGRAM_WEBAPP_URL = webapp_url
                _update_env_webapp_url(webapp_url)
                logger.info(
                    "🌐 Cloudflare Tunnel запущен за %.2f сек (попытка %d/%d): %s",
                    elapsed,
                    attempt,
                    _MAX_START_ATTEMPTS,
                    webapp_url,
                )
                return webapp_url
            logger.warning(
                "cloudflared не выдал URL за %.0f сек (попытка %d/%d).",
                _TUNNEL_STARTUP_TIMEOUT_SEC,
                attempt,
                _MAX_START_ATTEMPTS,
            )
            if attempt < _MAX_START_ATTEMPTS:
                time.sleep(_RETRY_BACKOFF_SEC)
        _prefer_tuna = True

    tuna_url = _start_tuna_fallback_sync(local_port)
    if tuna_url:
        settings.TELEGRAM_WEBAPP_URL = tuna_url
        _update_env_webapp_url(tuna_url)
        logger.info("🌐 Резервный Tuna Tunnel запущен: %s", tuna_url)
        return tuna_url
    return None


async def start_cloudflared_tunnel(local_port: int = _DEFAULT_PORT) -> Optional[str]:
    """Асинхронно запускает cloudflared и обновляет TELEGRAM_WEBAPP_URL."""
    return await asyncio.to_thread(_start_process_sync, local_port)


async def _sync_telegram_menu_button(webapp_url: str) -> None:
    """Принудительно обновляет кнопку меню Mini App в Telegram через Bot API."""
    token = (settings.TELEGRAM_BOT_TOKEN or "").strip()
    if not token or not webapp_url.startswith("https://"):
        return
    try:
        async with httpx.AsyncClient(proxy=settings.TELEGRAM_PROXY, timeout=10.0) as client:
            resp = await client.post(
                f"https://api.telegram.org/bot{token}/setChatMenuButton",
                json={
                    "menu_button": {
                        "type": "web_app",
                        "text": "📱 Приложение",
                        "web_app": {"url": webapp_url},
                    }
                },
            )
            if resp.status_code == 200:
                logger.info("✅ Telegram MenuButtonWebApp обновлён: %s", webapp_url)
            else:
                logger.warning("setChatMenuButton вернул HTTP %d: %s", resp.status_code, resp.text[:200])
    except Exception as exc:
        logger.warning("Не удалось обновить MenuButtonWebApp: %s", sanitize_error_msg(exc))


async def _sync_max_webhook(webapp_url: str) -> None:
    """Авторегистрация вебхука MAX на актуальный URL туннеля."""
    token = (settings.MAX_BOT_TOKEN or "").strip()
    if not token or not webapp_url.startswith("https://"):
        return
    base_host = webapp_url.removesuffix("/webapp").rstrip("/")
    webhook_url = f"{base_host}/webhook/max"
    api_base = (settings.MAX_API_BASE_URL or "https://platform-api.max.ru").rstrip("/")
    headers = {"Authorization": token, "Content-Type": "application/json"}
    payload: dict[str, object] = {
        "url": webhook_url,
        "update_types": ["message_created", "message_callback", "bot_started"],
    }
    secret = (settings.MAX_WEBHOOK_SECRET or settings.WEBHOOK_SECRET or "").strip()
    if secret:
        payload["secret"] = secret
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(f"{api_base}/subscriptions", headers=headers, json=payload)
            if resp.status_code in (200, 201):
                logger.info("✅ MAX Webhook зарегистрирован: %s", webhook_url)
            else:
                logger.warning("MAX /subscriptions вернул HTTP %d: %s", resp.status_code, resp.text[:200])
    except Exception as exc:
        logger.warning("Не удалось зарегистрировать MAX Webhook: %s", sanitize_error_msg(exc))


async def run_tunnel_watchdog(local_port: int = _DEFAULT_PORT) -> None:
    """Запускает и контролирует процесс туннеля, перезапуская с экспоненциальной задержкой при обрыве."""
    consecutive_failures = 0
    try:
        while True:
            with _proc_lock:
                exited = _proc is None or _proc.poll() is not None
            if exited:
                new_url = await start_cloudflared_tunnel(local_port)
                if new_url:
                    consecutive_failures = 0
                    await _sync_telegram_menu_button(new_url)
                    await _sync_max_webhook(new_url)
                else:
                    consecutive_failures += 1
                    wait_sec = min(_WATCHDOG_INTERVAL_SEC * (2 ** min(consecutive_failures - 1, 3)), _WATCHDOG_MAX_BACKOFF_SEC)
                    logger.warning(
                        "⚠️ Туннель не удалось поднять (серия %d); повтор через %.0f сек.",
                        consecutive_failures,
                        wait_sec,
                    )
                    await asyncio.sleep(wait_sec)
                    continue
            await asyncio.sleep(_WATCHDOG_INTERVAL_SEC)
    except asyncio.CancelledError:
        pass


def stop_cloudflared_tunnel() -> None:
    """Останавливает дочерний процесс cloudflared при завершении работы."""
    global _proc
    with _proc_lock:
        proc = _proc
        _proc = None
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3.0)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
