from unittest.mock import AsyncMock, patch
import httpx
import pytest

from app.core.config import settings
from app.core.database import init_db
from app.core.redis_client import redis_client
from app.core.tg_webapp_auth import WebAppUser, get_webapp_user
from app.main import app as main_app
from app.services.matcher import catalog_matcher
from app.services.schemas import ExtractedOrder, RawItem


@pytest.mark.asyncio
async def test_webapp_voice_parse_success_short_and_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "APP_ENV", "test")
    await init_db()
    await redis_client.connect()
    catalog_matcher.reload([
        {
            "sku_id": "POT-FRIES",
            "name": "Картофель фри замороженный 9x9 мм Farm Frites 1кг",
            "base_unit": "кг",
            "price": 260.0,
            "stock_quantity": 100.0,
        }
    ])

    fake_user = WebAppUser(
        telegram_user_id="999001",
        username="test_chef",
        first_name="Тест",
        session_id="tg:999001",
        counterparty_name="Тест Ресторан",
        is_authorized=True,
    )
    main_app.dependency_overrides[get_webapp_user] = lambda: fake_user
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main_app),
            base_url="http://test",
        ) as client:
            # 1. Слишком короткая запись -> 400 с понятным сообщением, не 500
            short_res = await client.post(
                "/api/webapp/cart/parse",
                files={"voice": ("voice.webm", b"\x1a\x45\xdf\xa3short", "audio/webm")},
            )
            assert short_res.status_code == 400
            assert "короткая" in short_res.json()["detail"].lower()

            # 2. Сбой распознавания речи -> 502 с читаемым JSON, не необработанный 500
            with patch(
                "app.api.webapp.transcribe_voice_yandex",
                new=AsyncMock(side_effect=RuntimeError("STT unavailable")),
            ):
                err_res = await client.post(
                    "/api/webapp/cart/parse",
                    files={"voice": ("voice.webm", b"\x1a\x45\xdf\xa3" + b"0" * 1024, "audio/webm")},
                )
            assert err_res.status_code == 502
            assert "распознать" in err_res.json()["detail"].lower()

            # 3. Успешное распознавание WebM и добавление в корзину
            extracted = ExtractedOrder(
                delivery_date=None,
                items=[RawItem(raw_name="картошки фри", quantity=2.5, unit="кг")],
            )
            with (
                patch(
                    "app.api.webapp.transcribe_voice_yandex",
                    new=AsyncMock(return_value="картошки фри 2.5 кг"),
                ),
                patch(
                    "app.api.webapp.extract_order_from_text",
                    new=AsyncMock(return_value=extracted),
                ),
            ):
                ok_res = await client.post(
                    "/api/webapp/cart/parse",
                    files={"voice": ("voice.webm", b"\x1a\x45\xdf\xa3" + b"1" * 2048, "audio/webm")},
                )
            assert ok_res.status_code == 200
            data = ok_res.json()
            assert data["status"] == "DRAFT"
            assert data["items"][0]["sku_id"] == "POT-FRIES"
    finally:
        main_app.dependency_overrides.pop(get_webapp_user, None)


@pytest.mark.asyncio
async def test_transcribe_voice_yandex_retries_on_503(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ретраи при временном HTTP 503 от SpeechKit и осмысленное исключение при полном отказе."""
    from unittest.mock import MagicMock
    from app.services.asr_yandex import transcribe_voice_yandex

    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "YANDEX_API_KEY", "test_key_123")

    resp_503 = MagicMock(status_code=503, text="Service Unavailable")
    resp_200 = MagicMock(status_code=200)
    resp_200.json.return_value = {"result": "два килограмма картофеля фри"}

    mock_client = MagicMock()
    mock_client.post = AsyncMock(side_effect=[resp_503, resp_200])

    with (
        patch("app.services.asr_yandex.get_http_client", return_value=mock_client),
        patch("app.services.asr_yandex.asyncio.sleep", new=AsyncMock()),
    ):
        text = await transcribe_voice_yandex(b"OggS\x00\x02" + b"a" * 600)

    assert text == "два килограмма картофеля фри"
    assert mock_client.post.await_count == 2
