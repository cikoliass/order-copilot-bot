import asyncio
import hashlib
import hmac
import math
from unittest.mock import AsyncMock, MagicMock, patch
import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.core.config import settings
from app.api.gateway import (
    FORBIDDEN_DEFAULT_SECRETS,
    _background_tasks,
    _build_inbound_safe,
    _is_valid_channel_secret,
    _verify_draft_ownership,
    _apply_cart_update,
    _apply_analog_swap,
    _apply_round_pack,
    spawn_background_task,
    wait_pending_inbound_tasks,
    vk_webhook,
    viber_webhook,
    try_handle_cart_edit,
    process_inbound_core,
    execute_order_confirmation,
)
from app.core.database import (
    OrderOutbox,
    OrderRecord,
    async_session_factory,
    claim_outbox_entries,
    init_db,
    mark_outbox_failure,
    update_order_doc_number,
)
from app.services.bitrix_sync import _parse_description_meta
from app.services.dispatcher import _redact_dispatcher_secrets
from app.services.matcher import CatalogMatcher
from app.services.schemas import CatalogSKU, InboundMessage, MatchStatus, MatchedItem, RawItem


# =========================================================================
# РАУНД 26: Обход WEBHOOK_SECRET через публичные заглушки VK_SECRET_KEY и VIBER_AUTH_TOKEN
# =========================================================================
@pytest.mark.asyncio
async def test_round26_vk_and_viber_insecure_default_secret_rejected():
    """Проверка запрета использования дефолтных плейсхолдеров и коротких секретов в production."""
    # 1. Проверка функции _is_valid_channel_secret
    assert not _is_valid_channel_secret("")
    assert not _is_valid_channel_secret("   ")
    assert not _is_valid_channel_secret("your_vk_secret")
    assert not _is_valid_channel_secret("your_viber_auth_token")
    assert not _is_valid_channel_secret("your_vk_group_token")
    assert not _is_valid_channel_secret("changeme")
    assert not _is_valid_channel_secret("secret")

    with patch.object(settings, "APP_ENV", "production"):
        assert not _is_valid_channel_secret("short_key")  # < 12 символов
        assert _is_valid_channel_secret("very_strong_production_secret_key_123")

    # 2. Проверка вебхука VK с дефолтной заглушкой в production
    req_vk = MagicMock()
    req_vk.json = AsyncMock(return_value={"type": "message_new", "secret": "your_vk_secret", "object": {}})
    with patch.object(settings, "APP_ENV", "production"), \
         patch.object(settings, "VK_SECRET_KEY", "your_vk_secret"):
        with pytest.raises(HTTPException) as exc_info:
            await vk_webhook(req_vk)
        assert exc_info.value.status_code == 500
        assert "Insecure VK_SECRET_KEY" in exc_info.value.detail

    # 3. Проверка вебхука Viber с дефолтной заглушкой в production
    req_viber = MagicMock()
    req_viber.body = AsyncMock(return_value=b'{"event":"message"}')
    with patch.object(settings, "APP_ENV", "production"), \
         patch.object(settings, "VIBER_AUTH_TOKEN", "your_viber_auth_token"):
        with pytest.raises(HTTPException) as exc_info:
            await viber_webhook(req_viber, x_viber_content_signature="some_sig")
        assert exc_info.value.status_code == 500
        assert "Insecure VIBER_AUTH_TOKEN" in exc_info.value.detail


# =========================================================================
# РАУНД 27: Защита от неизвестной тары (NEEDS_REVIEW) без хардкода 1.0 в bitrix_sync
# =========================================================================
def test_round27_parse_description_meta_conversions_only_for_base_unit():
    """Коэффициент 1.0 присваивается только реальной базовой единице товара."""
    # Весовой товар (кг) без фасовки в описании
    aliases, conversions = _parse_description_meta("Картофель мытый", "Свежий урожай", base_unit="кг")
    assert conversions == {"кг": 1.0}
    assert "уп" not in conversions
    assert "пач" not in conversions
    assert "шт" not in conversions
    assert "бут" not in conversions

    # Штучный товар (шт) с явной строкой Фасовка:
    desc = "Фасовка: 1 кор = 10 кг, 1 уп = 2.5 кг"
    aliases2, conversions2 = _parse_description_meta("Соус Табаско", desc, base_unit="шт")
    assert conversions2["шт"] == 1.0
    assert conversions2["кор"] == 10.0
    assert conversions2["уп"] == 2.5
    assert "л" not in conversions2


def test_round27_matcher_unknown_container_results_in_needs_review():
    """Заказ товара в неизвестной таре переводится в NEEDS_REVIEW, а не в RECOGNIZED."""
    matcher = CatalogMatcher()
    matcher.reload([
        {
            "sku_id": "SKU-POTATO",
            "name": "Картофель мытый",
            "base_unit": "кг",
            "price": 45.0,
            "stock_quantity": 1000.0,
            "conversion_rates": {"кг": 1.0},  # Нет фасовки для "уп" или "бут"
        }
    ])

    matched = matcher._match_single_sync(RawItem(raw_name="Картофель мытый", quantity=10, unit="уп"))
    assert matched.status == MatchStatus.NEEDS_REVIEW
    assert "неизвестная тара «уп»" in (matched.recalculation_hint or "")


# =========================================================================
# РАУНД 28: Лимит 50000.0 при пересчете тары и кратности упаковки
# =========================================================================
def test_round28_unit_recalculation_caps_at_50000_and_needs_review():
    """Если пересчет тары превышает 50000.0, устанавливается лимит 50000.0 и статус NEEDS_REVIEW."""
    matcher = CatalogMatcher()
    matcher.reload([
        {
            "sku_id": "SKU-BOXES",
            "name": "Томаты грунтовые",
            "base_unit": "кг",
            "price": 100.0,
            "stock_quantity": 200000.0,
            "conversion_rates": {"кг": 1.0, "кор": 10.0},
        }
    ])

    # 10 000 коробок × 10 кг = 100 000 кг (превышение лимита 50 000)
    matched = matcher._match_single_sync(RawItem(raw_name="Томаты грунтовые", quantity=10000, unit="кор"))
    assert matched.final_quantity == 50000.0
    assert matched.status == MatchStatus.NEEDS_REVIEW
    assert "превышен лимит 50 000 кг" in (matched.recalculation_hint or "")


def test_round28_pack_multiple_rounding_does_not_exceed_50000():
    """Округление до упаковки не превышает лимит 50000.0 и не вызывает ValidationError."""
    matcher = CatalogMatcher()
    matcher.reload([
        {
            "sku_id": "SKU-PACK-12",
            "name": "Сливки 33%",
            "base_unit": "шт",
            "price": 200.0,
            "stock_quantity": 100000.0,
            "pack_multiple": 12.0,
        }
    ])

    # 49999 шт при кратности 12 (без ограничения ceil дал бы 50004.0)
    matched = matcher._match_single_sync(RawItem(raw_name="Сливки 33%", quantity=49999, unit="шт"))
    assert matched.suggested_pack_quantity is not None
    assert matched.suggested_pack_quantity <= 50000.0
    # Проверяем, что suggested_pack_quantity валидируется Pydantic без ошибок
    raw_item = RawItem(raw_name="Сливки 33%", quantity=matched.suggested_pack_quantity, unit="шт")
    assert raw_item.quantity <= 50000.0


# =========================================================================
# РАУНД 29: Безопасный конструктор InboundMessage (_build_inbound_safe)
# =========================================================================
def test_round29_build_inbound_safe_prevents_unhandled_validation_error():
    """Слишком длинные поля нормализуются или отклоняются без ValidationError."""
    # Пустой или слишком длинный user_id / chat_id отклоняется
    assert _build_inbound_safe("telegram", "", "123") is None
    assert _build_inbound_safe("telegram", "x" * 150, "123") is None
    assert _build_inbound_safe("telegram", "123", "y" * 150) is None

    # callback_data и voice_file_id длиннее 256 символов обрезаются
    long_cb = "a" * 300
    msg = _build_inbound_safe("telegram", "user_1", "chat_1", callback_data=long_cb)
    assert msg is not None
    assert len(msg.callback_data) == 256

    long_vf = "v" * 300
    msg2 = _build_inbound_safe("telegram", "user_1", "chat_1", voice_file_id=long_vf)
    assert msg2 is not None
    assert len(msg2.voice_file_id) == 256


# =========================================================================
# РАУНД 30: Fail-Closed проверка прав владения черновиком (_verify_draft_ownership)
# =========================================================================
@pytest.mark.asyncio
async def test_round30_verify_draft_ownership_fail_closed():
    """При REQUIRE_CLIENT_AUTH сбой БД или отсутствие привязки блокирует операцию."""
    with patch.object(settings, "REQUIRE_CLIENT_AUTH", True):
        # 1. Сбой БД -> Fail-Closed (allowed=False)
        with patch("app.core.database.get_client_binding", AsyncMock(side_effect=Exception("DB connection error"))), \
             patch("app.services.dispatcher.dispatcher.send", AsyncMock()) as mock_send:
            allowed, cid = await _verify_draft_ownership({}, "telegram", "u1", "c1")
            assert not allowed
            assert cid is None
            mock_send.assert_called_once()
            assert "Временная ошибка проверки авторизации" in mock_send.call_args[0][0].text

        # 2. Пользователь не привязан к контрагенту -> Fail-Closed
        with patch("app.core.database.get_client_binding", AsyncMock(return_value=None)), \
             patch("app.services.dispatcher.dispatcher.send", AsyncMock()) as mock_send:
            allowed, cid = await _verify_draft_ownership({}, "telegram", "u2", "c2")
            assert not allowed
            assert cid is None
            mock_send.assert_called_once()
            assert "Доступ заблокирован" in mock_send.call_args[0][0].text

        # 3. Сотрудник другого контрагента пытается модифицировать чужой черновик
        draft = {"creator_user_id": "chef_alpha", "matched_items": [{"catalog_name": "Сыр"}]}
        binding_alpha = MagicMock(counterparty_1c_id="CP-ALPHA")
        binding_beta = MagicMock(counterparty_1c_id="CP-BETA")

        async def fake_get_binding(platform, uid):
            return binding_alpha if uid == "chef_alpha" else binding_beta

        with patch("app.core.database.get_client_binding", side_effect=fake_get_binding), \
             patch("app.services.dispatcher.dispatcher.send", AsyncMock()) as mock_send:
            allowed, cid = await _verify_draft_ownership(draft, "telegram", "chef_beta", "c3")
            assert not allowed
            mock_send.assert_called_once()
            assert "Ошибка доступа" in mock_send.call_args[0][0].text


# =========================================================================
# РАУНД 31: Сохранение target_sku_id при операциях с корзиной
# =========================================================================
def test_round31_matcher_direct_target_sku_id_lookup():
    """Наличие target_sku_id гарантирует возврат точного SKU даже при совпадающих названиях."""
    matcher = CatalogMatcher()
    matcher.reload([
        {"sku_id": "B24-10", "name": "Томаты розовые", "base_unit": "кг", "price": 100.0, "stock_quantity": 50.0},
        {"sku_id": "B24-11", "name": "Томаты розовые", "base_unit": "кг", "price": 150.0, "stock_quantity": 50.0},
    ])

    matched_10 = matcher._match_single_sync(RawItem(raw_name="Томаты розовые", quantity=2, unit="кг", target_sku_id="B24-10"))
    assert matched_10.sku_id == "B24-10"
    assert matched_10.price == 100.0

    matched_11 = matcher._match_single_sync(RawItem(raw_name="Томаты розовые", quantity=2, unit="кг", target_sku_id="B24-11"))
    assert matched_11.sku_id == "B24-11"
    assert matched_11.price == 150.0


# =========================================================================
# РАУНД 32: Маскирование секретов в диспетчере и trust_env=False в _download_audio
# =========================================================================
def test_round32_redact_dispatcher_secrets():
    """Маскирование секретов мессенджеров и токенов в URL ошибок."""
    with patch.object(settings, "GREEN_API_TOKEN", "SECRET_GREEN_API_12345"), \
         patch.object(settings, "TELEGRAM_BOT_TOKEN", "SECRET_TG_TOKEN_67890"):
        # Прямая подстрока
        err_text = "Connection error to https://api.green-api.com/waInstance111/sendMessage/SECRET_GREEN_API_12345 timeout"
        redacted = _redact_dispatcher_secrets(err_text)
        assert "SECRET_GREEN_API_12345" not in redacted
        assert "***REDACTED***" in redacted

        # Regex для URL-путей
        url_err = "Failed at /sendMessage/abc123456xyz"
        redacted_url = _redact_dispatcher_secrets(url_err)
        assert "/sendMessage/***REDACTED***" in redacted_url


# =========================================================================
# РАУНД 33: Outbox worker leader timeout, сортировка и FAILED статус
# =========================================================================
@pytest.mark.asyncio
async def test_round33_mark_outbox_failure_exhaustion():
    """mark_outbox_failure возвращает True при исчерпании попыток (status=FAILED)."""
    await init_db()
    async with async_session_factory() as session:
        entry = OrderOutbox(
            session_id="tg:test33",
            order_id=999933,
            payload_json="{}",
            status="PENDING",
            retry_count=0,
            max_retries=3,
        )
        session.add(entry)
        await session.commit()
        entry_id = entry.id

    # Попытка 1
    exhausted_1 = await mark_outbox_failure(entry_id, "Error 1")
    assert not exhausted_1

    # Попытка 2
    exhausted_2 = await mark_outbox_failure(entry_id, "Error 2")
    assert not exhausted_2

    # Попытка 3 (max_retries достигнут)
    exhausted_3 = await mark_outbox_failure(entry_id, "Error 3")
    assert exhausted_3

    async with async_session_factory() as session:
        updated = await session.get(OrderOutbox, entry_id)
        assert updated.status == "FAILED"
        assert updated.retry_count == 3


# =========================================================================
# РАУНД 34: Защита фоновых задач от сборщика мусора (spawn_background_task)
# =========================================================================
@pytest.mark.asyncio
async def test_round34_spawn_background_task_and_wait():
    """spawn_background_task удерживает сильную ссылку, wait_pending_inbound_tasks ожидает завершения."""
    async def sample_coro():
        await asyncio.sleep(0.05)
        return "done"

    task = spawn_background_task(sample_coro())
    assert task in _background_tasks

    await wait_pending_inbound_tasks(timeout=2.0)
    assert task.done()
    assert task not in _background_tasks
