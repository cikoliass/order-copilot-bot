import pytest
import httpx
from app.main import app as main_app
from app.core.config import settings
from app.core.redis_client import redis_client
from app.core.tg_webapp_auth import WebAppUser, get_webapp_user
from app.services.bitrix_sync import _build_bitrix_catalog_items
from app.services.matcher import CatalogMatcher, catalog_matcher
from app.services.schemas import MatchStatus, RawItem


def test_bitrix_sync_filters_synthetic_hash_and_preserves_solid_kg_units():
    raw_products = [
        {"ID": "732", "NAME": "Сахар-песок белый свекловичный 1кг", "PRICE": "85", "MEASURE": "7", "DESCRIPTION": ""},
        {"ID": "426", "NAME": "Шоколад молочный темперированный в каллетах Barry Callebaut 1кг", "PRICE": "1650", "MEASURE": "7", "DESCRIPTION": ""},
        {"ID": "180", "NAME": "Морской гребешок филе 20/30 свежемороженое 1кг", "PRICE": "2100", "MEASURE": "7", "DESCRIPTION": ""},
        {"ID": "6", "NAME": "Ананасы кусочками в легком сиропе 1кг Del Monte", "PRICE": "403", "MEASURE": "7", "DESCRIPTION": ""},
        {"ID": "166", "NAME": "Молоко Простоквашино 3.2% 1л", "PRICE": "91", "MEASURE": "7", "DESCRIPTION": ""},
        {"ID": "2692", "NAME": "Томаты Стандарт (Турция) 1 л #846", "PRICE": "2732.90", "MEASURE": "7", "DESCRIPTION": "Синонимы: томаты"},
        {"ID": "2976", "NAME": "Фарш говяжий Экстра (Турция) 1 л #988", "PRICE": "3323.59", "MEASURE": "7", "DESCRIPTION": "Синонимы: фарш говяжий"},
    ]

    built = _build_bitrix_catalog_items(raw_products)
    by_id = {it["sku_id"]: it for it in built}

    # Мусорные #NNN товары должны быть полностью отброшены
    assert "B24-2692" not in by_id
    assert "B24-2976" not in by_id

    # Весовые/консервированные/замороженные товары не должны мутировать в литры
    assert by_id["B24-732"]["base_unit"] == "кг"
    assert "1кг" in by_id["B24-732"]["name"]
    assert by_id["B24-426"]["base_unit"] == "кг"
    assert by_id["B24-180"]["base_unit"] == "кг"
    assert by_id["B24-6"]["base_unit"] == "кг"

    # Настоящее молоко 1л должно получить base_unit="л"
    assert by_id["B24-166"]["base_unit"] == "л"


def test_matcher_translit_cases_homoglyphs_and_head_noun_priority():
    m = CatalogMatcher()
    m.reload([
        {"sku_id": "SKU-CREM", "name": "Сыр творожный Cremette Professional 65% 2кг", "base_unit": "кг", "price": 1200.0},
        {"sku_id": "SKU-MOZ", "name": "Cыр Моцарелла Pizza Cheese 40% блок 1кг Bonfesto", "base_unit": "кг", "price": 680.0},
        {"sku_id": "SKU-CUC", "name": "Огурцы свежие короткоплодные 1кг", "base_unit": "кг", "price": 180.0, "aliases": ["огурцы", "огурец", "огурцов"]},
        {"sku_id": "SKU-SUG", "name": "Сахар-песок белый свекловичный 1кг", "base_unit": "кг", "price": 85.0},
        {"sku_id": "SKU-VAN", "name": "Ванильный сахар 10г", "base_unit": "кг", "price": 20.0},
    ])

    # Транслит Cremette <-> креметте
    res_crem = m._match_single_sync(RawItem(raw_name="сыр креметте", quantity=2, unit="кг"))
    assert res_crem.sku_id == "SKU-CREM"
    assert res_crem.status == MatchStatus.RECOGNIZED

    # Латинская буква 'C' в 'Cыр Моцарелла'
    res_moz = m._match_single_sync(RawItem(raw_name="сыр моцарелла бонфесто", quantity=1, unit="кг"))
    assert res_moz.sku_id == "SKU-MOZ"
    assert res_moz.status == MatchStatus.RECOGNIZED

    # Падеж 'огурцов' -> RECOGNIZED (не AMBIGUOUS)
    res_cuc = m._match_single_sync(RawItem(raw_name="огурцов", quantity=5, unit="кг"))
    assert res_cuc.sku_id == "SKU-CUC"
    assert res_cuc.status == MatchStatus.RECOGNIZED

    # Приоритет главного существительного: 'сахар' -> Сахар-песок, а не Ванильный сахар
    res_sug = m._match_single_sync(RawItem(raw_name="сахар", quantity=10, unit="кг"))
    assert res_sug.sku_id == "SKU-SUG"


@pytest.mark.asyncio
async def test_webapp_direct_cart_add_without_llm_and_total_amount(monkeypatch):
    monkeypatch.setattr(settings, "APP_ENV", "test")

    def _forbid_llm(*args, **kwargs):
        raise AssertionError("LLM extract_order_from_text must NOT be called by /api/webapp/cart/add")

    monkeypatch.setattr("app.api.webapp.extract_order_from_text", _forbid_llm)

    catalog_matcher.reload([
        {"sku_id": "B24-10", "name": "Томаты свежие розовые 1кг", "base_unit": "кг", "price": 280.0, "stock_quantity": 100.0},
        {"sku_id": "B24-20", "name": "Огурцы свежие 1кг", "base_unit": "кг", "price": 180.0, "stock_quantity": 100.0},
    ])

    test_user = WebAppUser(
        telegram_user_id="777001",
        session_id="telegram:777001",
        first_name="Шеф",
        counterparty_name="Тест",
        is_authorized=True,
    )
    main_app.dependency_overrides[get_webapp_user] = lambda: test_user
    try:
        await redis_client.clear_order_draft(test_user.session_id)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main_app), base_url="http://test") as client:
            r1 = await client.post("/api/webapp/cart/add", json={"sku_id": "B24-10", "quantity": 2})
            assert r1.status_code == 200
            data1 = r1.json()
            assert len(data1["items"]) == 1
            assert data1["total_amount"] == 560.0

            r2 = await client.post("/api/webapp/cart/add", json={"sku_id": "B24-20", "quantity": 3})
            assert r2.status_code == 200
            data2 = r2.json()
            assert len(data2["items"]) == 2
            assert data2["total_amount"] == 1100.0
    finally:
        main_app.dependency_overrides.pop(get_webapp_user, None)
        await redis_client.clear_order_draft(test_user.session_id)


def test_matcher_modifier_conflict_blocks_false_substitution():
    m = CatalogMatcher()
    m.reload([
        {"sku_id": "SKU-CAUL", "name": "Цветная капуста свежая 1кг", "base_unit": "кг", "price": 190.0},
        {"sku_id": "SKU-CABB", "name": "Капуста белокочанная свежая 1кг", "base_unit": "кг", "price": 45.0},
        {"sku_id": "SKU-PEK", "name": "Капуста пекинская свежая 1кг", "base_unit": "кг", "price": 120.0},
    ])
    res = m._match_single_sync(RawItem(raw_name="квашеная капуста", quantity=2, unit="кг"))
    assert res.status == MatchStatus.NOT_FOUND


def test_matcher_green_recognized_with_country_noise_and_pack_conversion():
    m = CatalogMatcher()
    m.reload([
        {"sku_id": "SKU-TOM-PINK", "name": "Томаты розовые свежие (Азербайджан) 1кг", "base_unit": "кг", "price": 280.0},
        {"sku_id": "SKU-TOM-CHERRY", "name": "Томаты черри красные (Турция) 1кг", "base_unit": "кг", "price": 320.0},
        {
            "sku_id": "SKU-CREM",
            "name": "Сыр творожный Cremette Professional 65% (РФ) 2кг",
            "base_unit": "кг",
            "price": 1200.0,
            "conversion_rates": {"кг": 1.0, "пач": 2.0},
        },
    ])

    res_tom = m._match_single_sync(RawItem(raw_name="розовые томаты", quantity=3, unit="кг"))
    assert res_tom.sku_id == "SKU-TOM-PINK"
    assert res_tom.status == MatchStatus.RECOGNIZED
    assert res_tom.confidence >= 0.90

    res_crem = m._match_single_sync(RawItem(raw_name="сыр креметте", quantity=2, unit="пачка"))
    assert res_crem.sku_id == "SKU-CREM"
    assert res_crem.status == MatchStatus.RECOGNIZED
    assert res_crem.final_quantity == 4.0
    assert res_crem.unit_incompatible is False

