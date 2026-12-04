import pytest
from datetime import datetime, timedelta
from app.services.bitrix_sync import load_base_csv
from app.services.client_1c_web import format_1c_shipment_date
from app.services.matcher import CatalogMatcher
from app.services.schemas import RawItem, MatchStatus
from app.services.parser_yandex import _fallback_rule_based_parser


def test_load_base_csv():
    items = load_base_csv("base.csv")
    assert len(items) == 500, f"Ожидалось 500 товаров из base.csv, получено {len(items)}"
    
    # Проверяем ключевые поля первого и произвольных товаров
    first = items[0]
    assert "sku_id" in first
    assert "name" in first
    assert "price" in first
    assert "base_unit" in first
    assert first["stock_quantity"] == 999.0
    assert len(first["aliases"]) > 0

    # Проверяем наличие картофеля и томатов
    names_lower = [it["name"].lower() for it in items]
    assert any("картофель" in n for n in names_lower)
    assert any("томаты" in n or "помидор" in n for n in names_lower)


def test_matcher_strict_nomenclature_no_hallucinations():
    items = load_base_csv("base.csv")
    matcher = CatalogMatcher()
    matcher.reload(items)

    # 1. Реальный товар из номенклатуры 1С
    res_potato = matcher.match_order_sync([RawItem(raw_name="картофель свежий", quantity=5.0, unit="кг")])
    assert len(res_potato) == 1
    assert res_potato[0].status == MatchStatus.RECOGNIZED
    assert "картофель" in res_potato[0].catalog_name.lower()
    assert res_potato[0].confidence >= 0.85

    # 2. Несуществующий / посторонний товар НЕ должен сопоставляться или выдумываться!
    res_fake = matcher.match_order_sync([RawItem(raw_name="айфон 15 про макс", quantity=1.0, unit="шт")])
    assert len(res_fake) == 1
    assert res_fake[0].status == MatchStatus.NOT_FOUND

    res_shoes = matcher.match_order_sync([RawItem(raw_name="кроссовки найк", quantity=2.0, unit="шт")])
    assert len(res_shoes) == 1
    assert res_shoes[0].status == MatchStatus.NOT_FOUND


def test_shipment_date_formatting():
    now = datetime.now()
    tomorrow = (now + timedelta(days=1)).strftime("%d.%m.%Y")
    
    # 1. По умолчанию или пусто
    assert format_1c_shipment_date(None) == tomorrow
    assert format_1c_shipment_date("") == tomorrow

    # 2. Относительные фразы
    assert format_1c_shipment_date("на завтра") == tomorrow
    assert format_1c_shipment_date("завтра к 10:00") == tomorrow
    assert format_1c_shipment_date("сегодня срочно") == now.strftime("%d.%m.%Y")
    assert format_1c_shipment_date("послезавтра") == (now + timedelta(days=2)).strftime("%d.%m.%Y")

    # 3. Точные даты
    assert format_1c_shipment_date("доставка 25.12.2026") == "25.12.2026"
    assert format_1c_shipment_date("2026-11-20") == "20.11.2026"


def test_parser_no_invented_items_on_chatter():
    # Фразы без товаров не должны создавать выдуманных позиций
    order = _fallback_rule_based_parser("Привет! Как дела? Что нового?")
    assert len(order.items) == 0

    order_empty = _fallback_rule_based_parser("Подскажи статус нашего прошлого заказа")
    assert len(order_empty.items) == 0
