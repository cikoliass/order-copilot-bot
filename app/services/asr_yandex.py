import asyncio
import logging
import os
import shutil
import subprocess
import tempfile
from typing import Optional
import httpx
from app.core.config import settings
from app.core.http import get_http_client
from app.core.security import sanitize_error_msg

logger = logging.getLogger(__name__)

MAX_AUDIO_BYTES = 20 * 1024 * 1024  # 20 МБ лимит для защиты от OOM и DoS
FFMPEG_MAX_DURATION_SEC = "120"
FFMPEG_TIMEOUT_SEC = 15.0
STT_TIMEOUT_SEC = 15.0
LPCM_SAMPLE_RATE_HZ = 16000

_ffmpeg_semaphore = asyncio.Semaphore(2)


def detect_audio_format(audio_bytes: bytes) -> str:
    """Определение формата аудиофайла по сигнатурам байт (magic bytes)."""
    if audio_bytes.startswith(b"OggS"):
        return "oggopus"
    if audio_bytes.startswith(b"ID3") or (len(audio_bytes) > 2 and audio_bytes[0] == 0xFF and (audio_bytes[1] & 0xE0) == 0xE0):
        return "mp3"
    if audio_bytes.startswith(b"RIFF") and len(audio_bytes) > 12 and audio_bytes[8:12] == b"WAVE":
        return "lpcm"
    return "unknown"


def _resolve_ffmpeg_bin() -> str:
    """Возвращает путь к системному ffmpeg или встроенному бинарнику imageio-ffmpeg."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe:
            return exe
    except Exception as exc:
        logger.warning("imageio-ffmpeg недоступен: %s", sanitize_error_msg(exc))
    return "ffmpeg"


def _infer_input_suffix(
    audio_bytes: bytes,
    detected: str,
    filename: Optional[str] = None,
    content_type: Optional[str] = None,
) -> str:
    """Подбирает корректное расширение временного файла для ffmpeg."""
    if audio_bytes.startswith(b"\x1a\x45\xdf\xa3"):
        return ".webm"
    if len(audio_bytes) > 8 and audio_bytes[4:8] == b"ftyp":
        return ".mp4"
    if detected == "oggopus":
        return ".ogg"
    if detected == "lpcm":
        return ".wav"
    if detected == "mp3":
        return ".mp3"
    ct = (content_type or "").lower()
    if "webm" in ct:
        return ".webm"
    if "ogg" in ct:
        return ".ogg"
    if "mp4" in ct or "m4a" in ct or "aac" in ct:
        return ".mp4"
    if "wav" in ct:
        return ".wav"
    if filename:
        _, ext = os.path.splitext(filename.lower())
        if ext in (".webm", ".ogg", ".oga", ".mp4", ".m4a", ".wav", ".mp3"):
            return ext
    return ".webm"


def _convert_audio_with_ffmpeg(
    audio_bytes: bytes,
    filename: Optional[str] = None,
    content_type: Optional[str] = None,
) -> tuple[bytes, str]:
    """
    Синхронная конвертация любого аудио/видео (WebM, OGG, MP4, WAV и video_note)
    в потоковый формат OGG Opus для Yandex SpeechKit.
    """
    detected = detect_audio_format(audio_bytes)
    ffmpeg_bin = _resolve_ffmpeg_bin()
    suffix = _infer_input_suffix(audio_bytes, detected, filename=filename, content_type=content_type)
    tmp_path: Optional[str] = None
    proc: Optional[subprocess.Popen[bytes]] = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp_path = tmp.name

        proc = subprocess.Popen(
            [
                ffmpeg_bin, "-y",
                "-nostdin",
                "-loglevel", "error",
                "-threads", "1",
                "-i", tmp_path,
                "-t", FFMPEG_MAX_DURATION_SEC,
                "-vn",
                "-ac", "1",
                "-ar", "48000",
                "-c:a", "libopus",
                "-application", "voip",
                "-b:a", "24k",
                "-f", "ogg",
                "pipe:1",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        converted, err_bytes = proc.communicate(timeout=FFMPEG_TIMEOUT_SEC)
        if proc.returncode == 0 and converted:
            logger.info("ffmpeg: успешно извлечен и сконвертирован звук (%d байт).", len(converted))
            return converted, "oggopus"
        err_text = err_bytes.decode("utf-8", errors="replace").strip()[:200] if err_bytes else ""
        logger.warning("ffmpeg конвертация вернула код %s: %s", proc.returncode, err_text)
    except subprocess.TimeoutExpired:
        if proc:
            proc.kill()
            proc.wait()
        logger.error("Таймаут ffmpeg при конвертации аудио (более %.0f сек).", FFMPEG_TIMEOUT_SEC)
    except (subprocess.SubprocessError, OSError) as conv_err:
        logger.warning("Ошибка вызова ffmpeg (%s). Используем исходный формат: %s", conv_err, detected)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return audio_bytes, (detected if detected != "unknown" else "oggopus")


async def transcribe_voice_yandex(
    audio_bytes: bytes,
    audio_format: str = "oggopus",
    folder_id: Optional[str] = None,
    filename: Optional[str] = None,
    content_type: Optional[str] = None,
) -> str:
    """
    Асинхронное распознавание речи через Yandex SpeechKit API (v1/stt:recognize).
    Соответствует 152-ФЗ РФ.
    Поддерживает аудио OGG/Opus, MP3, WAV (lpcm) и видео-кружочки (video_note mp4).
    """
    if not audio_bytes:
        logger.warning("Переданы пустые байты аудио для распознавания SpeechKit.")
        return ""

    if len(audio_bytes) > MAX_AUDIO_BYTES:
        logger.warning("Размер аудио (%d байт) превышает допустимый лимит %d байт.", len(audio_bytes), MAX_AUDIO_BYTES)
        raise ValueError("Аудиофайл слишком большой. Максимальный размер 20 МБ.")

    api_key = settings.YANDEX_API_KEY
    target_folder_id = folder_id or settings.YANDEX_FOLDER_ID

    if settings.APP_ENV == "test" or not api_key:
        logger.warning("YANDEX_API_KEY не задан или тестовый режим. Распознавание речи недоступно.")
        return ""

    detected = detect_audio_format(audio_bytes)
    if detected == "oggopus":
        audio_format = "oggopus"
    else:
        async with _ffmpeg_semaphore:
            audio_bytes, audio_format = await asyncio.to_thread(
                _convert_audio_with_ffmpeg,
                audio_bytes,
                filename,
                content_type,
            )

    params: dict[str, str | int] = {
        "topic": "general",
        "lang": "ru-RU",
        "format": audio_format,
    }
    if target_folder_id:
        params["folderId"] = target_folder_id

    fmt_lower = audio_format.lower()
    if "mp3" in fmt_lower:
        params["format"] = "mp3"
    elif "wav" in fmt_lower or "pcm" in fmt_lower:
        params["format"] = "lpcm"
        params["sampleRateHertz"] = LPCM_SAMPLE_RATE_HZ
    else:
        params["format"] = "oggopus"

    headers = {"Authorization": f"Api-Key {api_key}"}
    client = get_http_client(timeout=STT_TIMEOUT_SEC)
    last_error: Optional[str] = None
    for attempt in range(1, 4):
        try:
            response = await client.post(
                settings.YANDEX_STT_URL,
                params=params,
                headers=headers,
                content=audio_bytes,
                timeout=STT_TIMEOUT_SEC,
            )
            if response.status_code == 200:
                return str(response.json().get("result", "")).strip()
            last_error = f"HTTP {response.status_code}: {sanitize_error_msg(response.text[:300])}"
            if response.status_code in (429, 502, 503, 504) and attempt < 3:
                logger.warning("SpeechKit временно вернул %s (попытка %d/3), повтор...", response.status_code, attempt)
                await asyncio.sleep(0.4 * attempt)
                continue
            logger.error("SpeechKit вернул ошибку %s", last_error)
            if response.status_code >= 500 or response.status_code == 429:
                raise RuntimeError(f"SpeechKit service error: {last_error}")
            return ""
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            last_error = sanitize_error_msg(exc)
            if attempt < 3:
                logger.warning("Сетевой сбой SpeechKit (попытка %d/3): %s", attempt, last_error)
                await asyncio.sleep(0.4 * attempt)
                continue
            logger.error("Сбой запроса к Yandex SpeechKit STT после 3 попыток: %s", last_error)
            raise RuntimeError(f"SpeechKit connection error: {last_error}") from exc
        except (httpx.HTTPError, ValueError) as exc:
            logger.error("Сбой разбора ответа Yandex SpeechKit STT: %s", sanitize_error_msg(exc))
            return ""
    raise RuntimeError(f"SpeechKit unavailable: {last_error}")
