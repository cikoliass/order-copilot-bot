from decimal import Decimal
from unittest.mock import AsyncMock, patch
import pytest

from app.services.matcher import CatalogMatcher
from app.services.parser_yandex import extract_order_from_text
from app.services.schemas import MatchStatus, calculate_order_total


@pytest.fixture
def horeca_matcher() -> CatalogMatcher:
    """Реалистичный прайс-лист HoReCa с разными единицами и коэффициентами фасовки."""
    matcher = CatalogMatcher()
    matcher.reload([
        {
            "sku_id": "HORECA-01",
            "name": "Помидоры черри",
            "base_unit": "кг",
            "price": 450.00,
            "aliases": ["томаты черри", "черри"],
            "conversion_rates": {"ящ": 3.0, "ящик": 3.0},
            "stock_quantity": 100.0,
        },
        {
            "sku_id": "HORECA-02",
            "name": "Масло оливковое Extra Virgin",
            "base_unit": "л",
            "price": 1200.00,
            "aliases": ["оливковое масло", "масло оливковое"],
            "conversion_rates": {"бут": 1.5, "бутылка": 1.5, "полторашка": 1.5},
            "stock_quantity": 50.0,
        },
        {
            "sku_id": "HORECA-03",
            "name": "Сёмга с/с нарезка",
            "base_unit": "кг",
            "price": 2800.00,
            "aliases": ["семга с/с нарезка", "семга нарезка", "сёмга нарезка"],
            "stock_quantity": 30.0,
        },
        {
            "sku_id": "HORECA-04",
            "name": "Яйцо куриное С0",
            "base_unit": "шт",
            "price": 14.50,
            "aliases": ["яйца с0", "яйцо с0", "яйца куриные с0"],
            "conversion_rates": {"дес": 10.0, "десяток": 10.0, "лот": 30.0, "лоток": 30.0},
            "stock_quantity": 1000.0,
        },
        {
            "sku_id": "HORECA-05",
            "name": "Картофель фри",
            "base_unit": "кг",
            "price": 240.00,
            "aliases": ["картошка фри", "картоха фри"],
            "conversion_rates": {"пак": 2.5, "пакет": 2.5, "кор": 2.5, "коробка": 2.5},
            "stock_quantity": 200.0,
        },
        {
            "sku_id": "HORECA-06",
            "name": "Лосось филе охлаждённый",
            "base_unit": "кг",
            "price": 2400.00,
            "aliases": ["лосось", "лосось охлажденный"],
            "stock_quantity": 40.0,
        },
        {
            "sku_id": "HORECA-07",
            "name": "Лосось тушка с/м",
            "base_unit": "кг",
            "price": 1650.00,
            "aliases": ["лосось", "лосось замороженный"],
            "stock_quantity": 40.0,
        },
        {
            "sku_id": "HORECA-08",
            "name": "Сыр Моцарелла для пиццы 45%",
            "base_unit": "кг",
            "price": 680.00,
            "aliases": ["моцарелла для пиццы", "моцарелла 45%"],
            "conversion_rates": {"бат": 1.0, "батон": 1.0},
            "stock_quantity": 60.0,
        },
        {
            "sku_id": "HORECA-09",
            "name": "Сыр Моцарелла мини в рассоле",
            "base_unit": "шт",
            "price": 320.00,
            "aliases": ["моцарелла мини"],
            "stock_quantity": 60.0,
        },
        {
            "sku_id": "HORECA-10",
            "name": "Сливки Petmol 33%",
            "base_unit": "л",
            "price": 520.00,
            "aliases": ["сливки петмол 33", "сливки 33 петмол", "сливки 33% петмол"],
            "conversion_rates": {"пач": 1.0, "пачка": 1.0},
            "stock_quantity": 100.0,
        },
        {
            "sku_id": "HORECA-11",
            "name": "Сливки Petmol 10%",
            "base_unit": "л",
            "price": 210.00,
            "aliases": ["сливки петмол 10", "сливки 10 петмол"],
            "conversion_rates": {"пач": 1.0, "пачка": 1.0},
            "stock_quantity": 100.0,
        },
        {
            "sku_id": "HORECA-12",
            "name": "Салат Айсберг",
            "base_unit": "кг",
            "price": 310.00,
            "aliases": ["айсберг", "салат айсберг"],
            "conversion_rates": {"коч": 0.5, "кочан": 0.5},
            "stock_quantity": 80.0,
        },
        {
            "sku_id": "HORECA-13",
            "name": "Филе куриное охлаждённое",
            "base_unit": "кг",
            "price": 410.00,
            "aliases": ["куриное филе", "филе куриное"],
            "stock_quantity": 150.0,
        },
        {
            "sku_id": "HORECA-14",
            "name": "Масло подсолнечное",
            "base_unit": "л",
            "price": 145.00,
            "aliases": ["масло подс", "подсолнечное масло"],
            "stock_quantity": 200.0,
        },
        {
            "sku_id": "HORECA-15",
            "name": "Сахар-песок",
            "base_unit": "кг",
            "price": 75.00,
            "aliases": ["сахар"],
            "conversion_rates": {"меш": 10.0, "мешок": 10.0},
            "stock_quantity": 300.0,
        },
        {
            "sku_id": "HORECA-16",
            "name": "Кетчуп Heinz",
            "base_unit": "кг",
            "price": 340.00,
            "aliases": ["кетчуп хайнц"],
            "conversion_rates": {"вед": 5.0, "ведро": 5.0},
            "stock_quantity": 90.0,
        },
        {
            "sku_id": "HORECA-17",
            "name": "Креветки тигровые 16/20",
            "base_unit": "кг",
            "price": 1500.00,
            "aliases": ["креветки тигровые"],
            "stock_quantity": 40.0,
        },
        {
            "sku_id": "HORECA-18",
            "name": "Устрицы Фин де Клер",
            "base_unit": "шт",
            "price": 390.00,
            "aliases": ["устрицы фин де клер"],
            "stock_quantity": 120.0,
        },
        {
            "sku_id": "HORECA-19",
            "name": "Кола 0.33 стекло",
            "base_unit": "шт",
            "price": 110.00,
            "aliases": ["кола 0.33", "кока-кола 0.33 стекло"],
            "stock_quantity": 500.0,
        },
    ])
    return matcher


PIPELINE_SCENARIOS = [
    pytest.param(
        "Кинь пару ящиков помидоров черри и полторашку оливкового",
        {
            "delivery_date": None,
            "items": [
                {"raw_name": "помидоры черри", "quantity": 2, "unit": "ящик"},
                {"raw_name": "оливковое масло", "quantity": 1, "unit": "полторашка"},
            ],
        },
        [
            {"sku_id": "HORECA-01", "final_quantity": 6.0, "total_sum": 2700.00, "status": MatchStatus.RECOGNIZED},
            {"sku_id": "HORECA-02", "final_quantity": 1.5, "total_sum": 1800.00, "status": MatchStatus.RECOGNIZED},
        ],
        Decimal("4500.00"),
        id="01_cherry_boxes_and_olive_bottle",
    ),
    pytest.param(
        "Семги 300 грамм нарезки",
        {
            "delivery_date": None,
            "items": [{"raw_name": "семга нарезка", "quantity": 300, "unit": "г"}],
        },
        [
            {"sku_id": "HORECA-03", "final_quantity": 0.3, "total_sum": 840.00, "status": MatchStatus.RECOGNIZED},
        ],
        Decimal("840.00"),
        id="02_salmon_300g_to_kg",
    ),
    pytest.param(
        "Десяток яиц С0 и два лотка",
        {
            "delivery_date": None,
            "items": [
                {"raw_name": "яйца С0", "quantity": 1, "unit": "десяток"},
                {"raw_name": "яйца С0", "quantity": 2, "unit": "лоток"},
            ],
        },
        [
            {"sku_id": "HORECA-04", "final_quantity": 10.0, "total_sum": 145.00, "status": MatchStatus.RECOGNIZED},
            {"sku_id": "HORECA-04", "final_quantity": 60.0, "total_sum": 870.00, "status": MatchStatus.RECOGNIZED},
        ],
        Decimal("1015.00"),
        id="03_eggs_dozen_and_trays",
    ),
    pytest.param(
        "Картохи фри 4 пакета по 2.5",
        {
            "delivery_date": None,
            "items": [{"raw_name": "картошка фри", "quantity": 4, "unit": "пакет"}],
        },
        [
            {"sku_id": "HORECA-05", "final_quantity": 10.0, "total_sum": 2400.00, "status": MatchStatus.RECOGNIZED},
        ],
        Decimal("2400.00"),
        id="04_fries_4_packs",
    ),
    pytest.param(
        "Надо лосось 5 кг",
        {
            "delivery_date": None,
            "items": [{"raw_name": "лосось", "quantity": 5, "unit": "кг"}],
        },
        [
            {"status": MatchStatus.AMBIGUOUS, "min_candidates": 2},
        ],
        Decimal("0.00"),
        id="05_salmon_ambiguous",
    ),
    pytest.param(
        "Моцарелла для пиццы 3 батона",
        {
            "delivery_date": None,
            "items": [{"raw_name": "моцарелла для пиццы", "quantity": 3, "unit": "батон"}],
        },
        [
            {"sku_id": "HORECA-08", "final_quantity": 3.0, "total_sum": 2040.00, "status": MatchStatus.RECOGNIZED},
        ],
        Decimal("2040.00"),
        id="06_mozzarella_pizza_3_loaves",
    ),
    pytest.param(
        "Сливки 33 петмол 6 пачек",
        {
            "delivery_date": None,
            "items": [{"raw_name": "сливки 33 петмол", "quantity": 6, "unit": "пачка"}],
        },
        [
            {"sku_id": "HORECA-10", "final_quantity": 6.0, "total_sum": 3120.00, "status": MatchStatus.RECOGNIZED},
        ],
        Decimal("3120.00"),
        id="07_cream_33_petmol_translit",
    ),
    pytest.param(
        "Айсберг 4 кочана",
        {
            "delivery_date": None,
            "items": [{"raw_name": "айсберг", "quantity": 4, "unit": "кочан"}],
        },
        [
            {"sku_id": "HORECA-12", "final_quantity": 2.0, "total_sum": 620.00, "status": MatchStatus.RECOGNIZED},
        ],
        Decimal("620.00"),
        id="08_iceberg_4_heads",
    ),
    pytest.param(
        "Запиши: куриное феле 12кг, масло подс 5л и 2 мешка сахара по 10",
        {
            "delivery_date": None,
            "items": [
                {"raw_name": "куриное феле", "quantity": 12, "unit": "кг"},
                {"raw_name": "масло подс", "quantity": 5, "unit": "л"},
                {"raw_name": "сахар", "quantity": 2, "unit": "мешок"},
            ],
        },
        [
            {"sku_id": "HORECA-13", "final_quantity": 12.0, "total_sum": 4920.00, "status": MatchStatus.RECOGNIZED},
            {"sku_id": "HORECA-14", "final_quantity": 5.0, "total_sum": 725.00, "status": MatchStatus.RECOGNIZED},
            {"sku_id": "HORECA-15", "final_quantity": 20.0, "total_sum": 1500.00, "status": MatchStatus.RECOGNIZED},
        ],
        Decimal("7145.00"),
        id="09_typos_abbreviations_sugar_sacks",
    ),
    pytest.param(
        "Эээ ну короче нам на завтра надо... 4 коробки картошки фри, ой не, давай 5, и кетчуп хайнц ведро",
        {
            "delivery_date": "завтра",
            "items": [
                {"raw_name": "картошка фри", "quantity": 5, "unit": "коробка"},
                {"raw_name": "кетчуп хайнц", "quantity": 1, "unit": "ведро"},
            ],
        },
        [
            {"sku_id": "HORECA-05", "final_quantity": 12.5, "total_sum": 3000.00, "status": MatchStatus.RECOGNIZED},
            {"sku_id": "HORECA-16", "final_quantity": 5.0, "total_sum": 1700.00, "status": MatchStatus.RECOGNIZED},
        ],
        Decimal("4700.00"),
        id="10_self_correction_and_ketchup_bucket",
    ),
    pytest.param(
        "Креветки тигровые 0.333 кг",
        {
            "delivery_date": None,
            "items": [{"raw_name": "креветки тигровые", "quantity": 0.333, "unit": "кг"}],
        },
        [
            {"sku_id": "HORECA-17", "final_quantity": 0.333, "total_sum": 499.50, "status": MatchStatus.RECOGNIZED},
        ],
        Decimal("499.50"),
        id="11_tiger_shrimp_decimal_rounding",
    ),
    pytest.param(
        "Устрицы фин де клер 0 шт и трюфель белый 2 кг",
        {
            "delivery_date": None,
            "items": [
                {"raw_name": "устрицы фин де клер", "quantity": 0, "unit": "шт"},
                {"raw_name": "трюфель белый", "quantity": 2, "unit": "кг"},
            ],
        },
        [
            {"sku_id": "HORECA-18", "quantity_invalid": True, "total_sum": 0.0, "status": MatchStatus.NEEDS_REVIEW},
            {"sku_id": None, "status": MatchStatus.NOT_FOUND},
        ],
        Decimal("0.00"),
        id="12_zero_qty_and_nonexistent_sku",
    ),
    pytest.param(
        "Кола 0.33 стекло — 24 шт",
        {
            "delivery_date": None,
            "items": [{"raw_name": "кола 0.33 стекло", "quantity": 24, "unit": "шт"}],
        },
        [
            {"sku_id": "HORECA-19", "final_quantity": 24.0, "total_sum": 2640.00, "status": MatchStatus.RECOGNIZED},
        ],
        Decimal("2640.00"),
        id="13_cola_033_attribute_preserved",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_text,llm_payload,expected_items,expected_total", PIPELINE_SCENARIOS)
async def test_order_pipeline_end_to_end(
    horeca_matcher: CatalogMatcher,
    raw_text: str,
    llm_payload: dict,
    expected_items: list[dict],
    expected_total: Decimal,
):
    with patch(
        "app.services.parser_yandex._call_yandex_gpt",
        new=AsyncMock(return_value=llm_payload),
    ):
        extracted = await extract_order_from_text(raw_text)

    matched = await horeca_matcher.match_order_async(extracted.items)
    assert len(matched) == len(expected_items)

    for actual, exp in zip(matched, expected_items):
        if "sku_id" in exp:
            assert actual.sku_id == exp["sku_id"]
        if "final_quantity" in exp:
            assert actual.final_quantity == exp["final_quantity"]
        if "total_sum" in exp:
            assert actual.total_sum == exp["total_sum"]
        if "status" in exp:
            assert actual.status == exp["status"]
        if "min_candidates" in exp:
            assert len(actual.ambiguous_candidates) >= exp["min_candidates"]
        if "quantity_invalid" in exp:
            assert actual.quantity_invalid is exp["quantity_invalid"]

    # Для неоднозначного заказа чек не должен считаться финализированным
    if all(it.status != MatchStatus.AMBIGUOUS for it in matched):
        assert calculate_order_total(matched) == expected_total


@pytest.mark.asyncio
async def test_potato_fries_beats_washed_potato() -> None:
    """Модификатор «фри» должен выигрывать у «Картофель свежий мытый»."""
    matcher = CatalogMatcher()
    matcher.reload([
        {
            "sku_id": "POT-WASHED",
            "name": "Картофель свежий мытый калиброванный 1кг",
            "base_unit": "кг",
            "price": 85.0,
            "stock_quantity": 500.0,
        },
        {
            "sku_id": "POT-FRIES",
            "name": "Картофель фри замороженный 9x9 мм Farm Frites 1кг",
            "base_unit": "кг",
            "price": 260.0,
            "stock_quantity": 200.0,
        },
    ])

    from app.services.schemas import RawItem

    matched = await matcher.match_order_async([RawItem(raw_name="картошки фри", quantity=10.0, unit="кг")])
    assert len(matched) == 1
    assert matched[0].sku_id == "POT-FRIES"
    assert matched[0].status == MatchStatus.RECOGNIZED


@pytest.mark.asyncio
async def test_cabbage_heads_preserves_quantity_needs_review() -> None:
    """При отсутствии коэффициента для 'коч' на весовом товаре количество не обнуляется."""
    matcher = CatalogMatcher()
    matcher.reload([
        {
            "sku_id": "CAB-01",
            "name": "Капуста белокочанная свежая 1кг",
            "base_unit": "кг",
            "price": 45.0,
            "stock_quantity": 500.0,
            "conversion_rates": {"кг": 1.0},
        }
    ])

    from app.services.schemas import RawItem

    matched = await matcher.match_order_async([RawItem(raw_name="капусты белокочанной", quantity=4.0, unit="кочана")])
    assert len(matched) == 1
    item = matched[0]
    assert item.sku_id == "CAB-01"
    assert item.final_quantity == 4.0
    assert item.unit_incompatible is True
    assert item.status == MatchStatus.NEEDS_REVIEW
    assert item.total_sum == 180.0
    assert item.recalculation_hint and "уточните вес" in item.recalculation_hint.lower()


def test_seed_catalog_strict_category_units_and_sanitization() -> None:
    """Сидер и фильтр Битрикс24 не допускают овощи/фрукты с единицей 'л'."""
    from app.services.bitrix_sync import _build_bitrix_catalog_items, generate_demo_catalog

    seeded = generate_demo_catalog()
    names = [it["name"].lower() for it in seeded]
    assert any("капуста белокочанная" in n for n in names)
    assert any("картофель фри" in n for n in names)
    for it in seeded:
        if it["category"] == "produce":
            assert it["base_unit"] in ("кг", "ящ", "уп")

    cleaned = _build_bitrix_catalog_items([
        {"ID": "370", "NAME": "Цветная капуста HoReCa (Беларусь) 1 л #370", "PRICE": "150", "MEASURE": "3"},
        {"ID": "346", "NAME": "Виноград Премиум (Аргентина) 1 л #346", "PRICE": "300", "MEASURE": "3"},
        {"ID": "500", "NAME": "Масло оливковое Extra Virgin 1 л", "PRICE": "1200", "MEASURE": "3"},
    ])
    cleaned_names = [it["name"] for it in cleaned]
    assert not any("#370" in n or "#346" in n for n in cleaned_names)
    assert any("Масло оливковое" in n for n in cleaned_names)
    assert any("Капуста белокочанная" in n for n in cleaned_names)
    assert any("Картофель фри" in n for n in cleaned_names)
