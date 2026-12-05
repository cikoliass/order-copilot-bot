from app.services.formatter import format_copilot_card, get_default_buttons
from app.services.matcher import catalog_matcher
from app.services.schemas import MatchStatus, MatchedItem


def test_state_a_ambiguous_single_word_pomidor():
    catalog_matcher.reload([
        {"sku_id": "B24-370", "name": "Томаты розовые отборные", "base_unit": "кг", "price": 280.0},
        {"sku_id": "B24-371", "name": "Томаты черри на ветке", "base_unit": "кг", "price": 320.0},
    ])
    item = MatchedItem(
        raw_name="помидор",
        raw_quantity=0.0,
        raw_unit="кг",
        sku_id="B24-370",
        catalog_name="Томаты розовые отборные",
        final_quantity=0.0,
        base_unit="кг",
        price=280.0,
        total_sum=0.0,
        confidence=0.9,
        status=MatchStatus.AMBIGUOUS,
        quantity_invalid=True,
        ambiguous_candidates=["Томаты розовые отборные", "Томаты черри на ветке"],
    )

    text = format_copilot_card([item], platform="telegram")
    # Никаких технических ID, дублирования кандидатов, 0.00 ₽ или простыни инструкций
    assert "[B24-370]" not in text
    assert "Найдено несколько похожих товаров" not in text
    assert "0.00 ₽" not in text
    assert "ожидает уточнения позиций" in text
    assert "удали 2" not in text

    btns = get_default_buttons([item], draft_id="draft123", revision=1)
    flat_texts = [b.text for row in btns for b in row]
    # В состоянии А НЕТ кнопки отправки и НЕТ допродаж
    assert not any("Отправить заказ" in t for t in flat_texts)
    assert not any("Ничего не забыли" in t for t in flat_texts)
    assert not any("Мои заказы" in t for t in flat_texts)
    # Кнопки кандидатов по 1 в строку с ценой
    assert len(btns[0]) == 1 and "Томаты розовые отборные • 280 ₽/кг" in btns[0][0].text
    assert len(btns[1]) == 1 and "Томаты черри на ветке • 320 ₽/кг" in btns[1][0].text


def test_state_b_ready_order_pomidory_rozovye_5kg():
    item = MatchedItem(
        raw_name="помидоры розовые",
        raw_quantity=5.0,
        raw_unit="кг",
        sku_id="B24-370",
        catalog_name="Томаты розовые отборные",
        final_quantity=5.0,
        base_unit="кг",
        price=280.0,
        total_sum=1400.0,
        confidence=0.95,
        status=MatchStatus.RECOGNIZED,
    )

    text = format_copilot_card([item], platform="telegram")
    assert "[B24-370]" not in text
    assert "Томаты розовые отборные" in text
    assert "1 400 ₽" in text
    assert "удали 2" not in text

    btns = get_default_buttons([item], draft_id="draft123", revision=2, missing_hints=[])
    assert len(btns[0]) == 1
    assert btns[0][0].text == "✅ Отправить заказ • 1 400 ₽"
    flat_texts = [b.text for row in btns for b in row]
    # Если рекомендаций 0 — кнопка дозаказа не рендерится
    assert not any("Ничего не забыли" in t for t in flat_texts)
    # При 1 позиции нет дублирующей кнопки «Убрать #1»
    assert not any("Убрать #1" in t for t in flat_texts)
    assert any("Отмена" in t for t in flat_texts)
