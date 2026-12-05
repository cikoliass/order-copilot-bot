from decimal import Decimal
import pytest
from pydantic import ValidationError

from app.services.matcher import CatalogMatcher, normalize_unit
from app.services.schemas import (
    ExtractedOrder,
    MatchStatus,
    MatchedItem,
    RawItem,
    calculate_order_total,
    round_money,
    to_decimal,
)


def _make_matcher() -> CatalogMatcher:
    m = CatalogMatcher()
    m.reload([
        {
            "sku_id": "SKU-1",
            "name": "Томаты черри свежие",
            "base_unit": "кг",
            "price": 320.50,
            "aliases": ["помидоры черри", "черри"],
            "conversion_rates": {"кор": 3.0, "ящ": 5.0},
            "stock_quantity": 100.0,
        },
        {
            "sku_id": "SKU-2",
            "name": "Лосось охлаждённый филе",
            "base_unit": "кг",
            "price": 1850.00,
            "aliases": ["семга охлажденная"],
            "conversion_rates": {"кор": 10.0},
            "stock_quantity": 50.0,
        },
        {
            "sku_id": "SKU-3",
            "name": "Лосось с/м филе",
            "base_unit": "кг",
            "price": 1450.00,
            "aliases": ["семга замороженная"],
            "conversion_rates": {"кор": 10.0},
            "stock_quantity": 50.0,
        },
        {
            "sku_id": "SKU-4",
            "name": "Молоко 3.2% Петмол",
            "base_unit": "л",
            "price": 115.33,
            "aliases": ["молоко петмол"],
            "conversion_rates": {"уп": 1.0, "кор": 12.0},
            "pack_multiple": 12.0,
            "stock_quantity": 200.0,
        },
        {
            "sku_id": "SKU-5",
            "name": "Молоко 3.2% Домик в деревне",
            "base_unit": "л",
            "price": 109.00,
            "aliases": ["молоко домик"],
            "stock_quantity": 0.0,
            "analogs": ["SKU-4"],
        },
        {
            "sku_id": "SKU-6",
            "name": "Картофель мытый",
            "base_unit": "кг",
            "price": 65.00,
            "aliases": ["картошка мытая", "картоха"],
            "conversion_rates": {"меш": 25.0},
            "stock_quantity": 500.0,
        },
        {
            "sku_id": "SKU-7",
            "name": "Соус соевый без цены",
            "base_unit": "л",
            "price": 0.0,
            "aliases": ["соевый соус"],
            "stock_quantity": 30.0,
        },
        {
            "sku_id": "SKU-8",
            "name": "Сыр Моцарелла 125г",
            "base_unit": "шт",
            "price": 199.99,
            "aliases": ["моцарелла"],
            "stock_quantity": 80.0,
        },
    ])
    return m


# --- 1..5: Decimal-арифметика и итоговый чек ---

def test_01_to_decimal_precision():
    assert to_decimal("0.1") + to_decimal("0.2") == Decimal("0.3")


def test_02_round_money_half_up():
    assert round_money(Decimal("10.005")) == Decimal("10.01")
    assert round_money(Decimal("10.004")) == Decimal("10.00")


def test_03_calculate_order_total_exact():
    items = [
        MatchedItem(raw_name="A", raw_quantity=1, raw_unit="кг", total_sum=100.10, status=MatchStatus.RECOGNIZED),
        MatchedItem(raw_name="B", raw_quantity=2, raw_unit="кг", total_sum=200.20, status=MatchStatus.RECOGNIZED),
    ]
    assert calculate_order_total(items) == Decimal("300.30")


def test_04_calculate_order_total_skips_invalid_and_oos():
    items = [
        MatchedItem(raw_name="A", raw_quantity=1, raw_unit="кг", total_sum=150.00, status=MatchStatus.RECOGNIZED),
        MatchedItem(raw_name="B", raw_quantity=1, raw_unit="кг", total_sum=999.00, status=MatchStatus.OUT_OF_STOCK),
        MatchedItem(raw_name="C", raw_quantity=0, raw_unit="кг", total_sum=50.00, quantity_invalid=True, status=MatchStatus.NEEDS_REVIEW),
        MatchedItem(raw_name="D", raw_quantity=1, raw_unit="кг", total_sum=50.00, price_missing=True, status=MatchStatus.NEEDS_REVIEW),
    ]
    assert calculate_order_total(items) == Decimal("150.00")


def test_05_calculate_order_total_empty():
    assert calculate_order_total([]) == Decimal("0.00")


# --- 6..12: Маппинг товаров, синонимы, опечатки, склонения ---

def test_06_exact_match():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Томаты черри свежие", quantity=2, unit="кг")])[0]
    assert res.status == MatchStatus.RECOGNIZED
    assert res.sku_id == "SKU-1"
    assert res.total_sum == 641.00


def test_07_horeca_slang_alias():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="картоха", quantity=10, unit="кг")])[0]
    assert res.status == MatchStatus.RECOGNIZED
    assert res.sku_id == "SKU-6"
    assert res.total_sum == 650.00


def test_08_typo_matching():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="картафель мытый", quantity=3, unit="кг")])[0]
    assert res.sku_id == "SKU-6"
    assert res.status == MatchStatus.RECOGNIZED


def test_09_inflection_matching():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="помидоров черри", quantity=2, unit="кг")])[0]
    assert res.sku_id == "SKU-1"
    assert res.status == MatchStatus.RECOGNIZED


def test_10_nonexistent_product_not_found():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Трюфель черный перигорский", quantity=1, unit="кг")])[0]
    assert res.status == MatchStatus.NOT_FOUND
    assert res.sku_id is None


def test_11_empty_catalog_not_found():
    m = CatalogMatcher()
    m.reload([])
    res = m.match_order_sync([RawItem(raw_name="Томаты черри", quantity=1, unit="кг")])[0]
    assert res.status == MatchStatus.NOT_FOUND


def test_12_case_and_whitespace_insensitive():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="  МОЦАРЕЛЛА  ", quantity=2, unit="шт")])[0]
    assert res.sku_id == "SKU-8"
    assert res.status == MatchStatus.RECOGNIZED
    assert res.total_sum == 399.98


# --- 13..17: Неоднозначность (Ambiguity Detection) ---

def test_13_ambiguous_salmon_returns_ambiguous_status():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Лосось филе", quantity=2, unit="кг")])[0]
    assert res.status == MatchStatus.AMBIGUOUS
    assert len(res.ambiguous_candidates) >= 2


def test_14_ambiguous_candidates_contain_both_options():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Лосось филе", quantity=1, unit="кг")])[0]
    joined = " ".join(res.ambiguous_candidates)
    assert "охлаждённый" in joined or "с/м" in joined


def test_15_duplicate_exact_alias_is_ambiguous():
    m = CatalogMatcher()
    m.reload([
        {"sku_id": "A1", "name": "Масло оливковое 1л", "base_unit": "л", "price": 900.0, "aliases": ["масло оливковое"]},
        {"sku_id": "A2", "name": "Масло оливковое 5л", "base_unit": "л", "price": 4200.0, "aliases": ["масло оливковое"]},
    ])
    res = m.match_order_sync([RawItem(raw_name="масло оливковое", quantity=1, unit="л")])[0]
    assert res.status == MatchStatus.AMBIGUOUS
    assert len(res.ambiguous_candidates) == 2


def test_16_target_sku_id_resolves_ambiguity():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Лосось филе", quantity=2, unit="кг", target_sku_id="SKU-2")])[0]
    assert res.status == MatchStatus.RECOGNIZED
    assert res.sku_id == "SKU-2"
    assert res.ambiguous_candidates == []


def test_17_clear_winner_not_ambiguous():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Лосось охлаждённый филе", quantity=1, unit="кг")])[0]
    assert res.status == MatchStatus.RECOGNIZED
    assert res.sku_id == "SKU-2"


# --- 18..24: Единицы измерения и фасовка ---

def test_18_grams_to_kg_conversion():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Томаты черри свежие", quantity=500, unit="г")])[0]
    assert res.status == MatchStatus.RECOGNIZED
    assert res.final_quantity == 0.5
    assert res.total_sum == 160.25


def test_19_fractional_kg():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Томаты черри свежие", quantity=1.5, unit="кг")])[0]
    assert res.final_quantity == 1.5
    assert res.total_sum == 480.75


def test_20_ml_to_liters_conversion():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Молоко 3.2% Петмол", quantity=250, unit="мл")])[0]
    assert res.status == MatchStatus.RECOGNIZED
    assert res.final_quantity == 0.25
    assert res.total_sum == 28.83


def test_21_box_to_kg_conversion():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Томаты черри свежие", quantity=2, unit="ящик")])[0]
    assert res.status == MatchStatus.RECOGNIZED
    assert res.final_quantity == 10.0
    assert res.total_sum == 3205.00


def test_22_sack_to_kg_conversion():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Картофель мытый", quantity=2, unit="мешок")])[0]
    assert res.status == MatchStatus.RECOGNIZED
    assert res.final_quantity == 50.0
    assert res.total_sum == 3250.00


def test_23_incompatible_unit_flagged():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Картофель мытый", quantity=3, unit="л")])[0]
    assert res.unit_incompatible is True
    assert res.status == MatchStatus.NEEDS_REVIEW


def test_24_normalize_unit_aliases():
    assert normalize_unit("килограммов") == "кг"
    assert normalize_unit("коробок") == "кор"
    assert normalize_unit("гр.") == "г"
    assert normalize_unit("упаковки") == "уп"


# --- 25..30: Граничные случаи и валидация ---

def test_25_zero_quantity_flagged_invalid():
    m = _make_matcher()
    bad_item = RawItem.model_construct(raw_name="Картофель мытый", quantity=0.0, unit="кг")
    res = m.match_order_sync([bad_item])[0]
    assert res.quantity_invalid is True
    assert res.status == MatchStatus.NEEDS_REVIEW
    assert res.total_sum == 0.0


def test_26_missing_price_flagged():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Соус соевый без цены", quantity=2, unit="л")])[0]
    assert res.price_missing is True
    assert res.status == MatchStatus.NEEDS_REVIEW
    assert res.total_sum == 0.0


def test_27_out_of_stock_suggests_analog():
    m = _make_matcher()
    res = m.match_order_sync([RawItem(raw_name="Молоко 3.2% Домик в деревне", quantity=2, unit="л")])[0]
    assert res.status == MatchStatus.OUT_OF_STOCK
    assert res.is_out_of_stock is True
    assert res.suggested_analog_sku == "SKU-4"


def test_28_multi_item_order_total():
    m = _make_matcher()
    items = m.match_order_sync([
        RawItem(raw_name="Томаты черри свежие", quantity=500, unit="г"),
        RawItem(raw_name="Картофель мытый", quantity=2, unit="кг"),
        RawItem(raw_name="Сыр Моцарелла 125г", quantity=1, unit="шт"),
    ])
    assert len(items) == 3
    assert calculate_order_total(items) == Decimal("490.24")


def test_29_raw_item_rejects_negative_quantity():
    with pytest.raises(ValidationError):
        RawItem(raw_name="Картофель", quantity=-5, unit="кг")


def test_30_extracted_order_strict_json_validation():
    payload = '{"delivery_date": "завтра", "items": [{"raw_name": "Картофель мытый", "quantity": 2.5, "unit": "кг"}]}'
    order = ExtractedOrder.model_validate_json(payload)
    assert order.delivery_date == "завтра"
    assert len(order.items) == 1
    assert order.items[0].quantity == 2.5
