import html
from typing import Any, Optional
from app.core.config import settings
from app.services.schemas import MatchStatus, MatchedItem, OutboundButton

PLAIN_TEXT_PLATFORMS: frozenset[str] = frozenset({"vk", "max"})
MAX_CARD_LENGTH = 3900
TRUNCATED_CARD_SLICE = 3750
MAX_DELETE_BUTTON_ROWS = 4
ACTION_BUTTONS_PER_ROW = 2


def _fmt_money(amount: float) -> str:
    """Форматирует сумму с пробелами-разделителями разрядов (без лишних .00 для целых)."""
    if abs(amount - round(amount)) < 1e-6:
        return f"{int(round(amount)):,}".replace(",", " ")
    return f"{amount:,.2f}".replace(",", " ")


def tg_emoji(fallback: str, custom_emoji_id: str = "") -> str:
    """Рендерит кастом-эмодзи Telegram (<tg-emoji>) при включенной настройке, иначе fallback."""
    if custom_emoji_id and getattr(settings, "TELEGRAM_USE_CUSTOM_EMOJI", False):
        return f'<tg-emoji emoji-id="{html.escape(custom_emoji_id)}">{fallback}</tg-emoji>'
    return fallback


def fmt_msg(platform: str, plain: str, html_text: str) -> str:
    """Возвращает plain или HTML-версию текста в зависимости от возможностей платформы."""
    return plain if platform in PLAIN_TEXT_PLATFORMS else html_text


def _is_item_confirmed(item: Any) -> bool:
    """Проверяет, что позиция полностью распознана (🟢) и имеет валидное количество > 0."""
    if isinstance(item, dict):
        status_val = item.get("status")
        sku_id = item.get("sku_id")
        qty = float(item.get("final_quantity") or 0.0)
        oos = bool(item.get("is_out_of_stock"))
        qty_inv = bool(item.get("quantity_invalid"))
        price_miss = bool(item.get("price_missing"))
    else:
        status_val = getattr(item, "status", None)
        sku_id = getattr(item, "sku_id", None)
        qty = float(getattr(item, "final_quantity", 0.0) or 0.0)
        oos = bool(getattr(item, "is_out_of_stock", False))
        qty_inv = bool(getattr(item, "quantity_invalid", False))
        price_miss = bool(getattr(item, "price_missing", False))
    is_rec = status_val == MatchStatus.RECOGNIZED or status_val == "RECOGNIZED"
    return bool(is_rec and sku_id and qty > 0 and not oos and not qty_inv and not price_miss)


def _format_item_lines(idx: int, item: MatchedItem, *, plain: bool) -> tuple[list[str], float, bool]:
    esc = (lambda s: s) if plain else html.escape
    lines: list[str] = []

    qty = float(item.final_quantity or 0.0)
    has_qty = qty > 0 and not item.quantity_invalid
    clean_name = item.catalog_name or item.raw_name

    # 1. Нет на складе (🔴)
    if item.status == MatchStatus.OUT_OF_STOCK or item.is_out_of_stock:
        if plain:
            lines.append(f"{idx}. 🔴 {clean_name} — нет на складе")
            if item.suggested_analog_name:
                lines.append(f"   🔄 Аналог: {item.suggested_analog_name} ({_fmt_money(item.suggested_analog_price or 0)} ₽/{item.suggested_analog_unit or item.base_unit})")
        else:
            lines.append(f"<b>{idx}.</b> 🔴 <b>{esc(clean_name)}</b> — нет на складе")
            if item.suggested_analog_name:
                lines.append(f"   └ 🔄 <i>Аналог: {esc(item.suggested_analog_name)} ({_fmt_money(item.suggested_analog_price or 0)} ₽/{esc(item.suggested_analog_unit or item.base_unit)})</i>")
        return lines, 0.0, True

    # 2. Не найдено в каталоге (🟡 NOT_FOUND)
    if not item.sku_id or item.status == MatchStatus.NOT_FOUND:
        qty_part = f" ({item.raw_quantity:g} {item.raw_unit})" if item.raw_quantity and item.raw_quantity > 0 else ""
        if plain:
            lines.append(f"{idx}. 🟡 {item.raw_name}{qty_part} — нет в каталоге (обучить: «запомни {item.raw_name} = ...»)")
        else:
            lines.append(f"<b>{idx}.</b> 🟡 <b>{esc(item.raw_name)}</b>{esc(qty_part)} — <i>нет в каталоге (обучить: «запомни {esc(item.raw_name)} = ...»)</i>")
        return lines, 0.0, True

    # 3. Неоднозначный выбор сорта (🟡 AMBIGUOUS) — без стены текста кандидатов!
    if item.status == MatchStatus.AMBIGUOUS:
        if not has_qty:
            txt = (
                f"{idx}. 🟡 {item.raw_name} — выберите сорт ниже и укажите вес (например: «5 кг»)"
                if plain
                else f"<b>{idx}.</b> 🟡 <b>{esc(item.raw_name)}</b> — <i>выберите сорт ниже и укажите вес (например: «5 кг»)</i>"
            )
        else:
            txt = (
                f"{idx}. 🟡 {item.raw_name} ({qty:g} {item.base_unit}) — выберите точный сорт ниже"
                if plain
                else f"<b>{idx}.</b> 🟡 <b>{esc(item.raw_name)}</b> ({qty:g} {esc(item.base_unit)}) — <i>выберите точный сорт ниже</i>"
            )
        lines.append(txt)
        return lines, 0.0, True

    # 4. SKU распознан, но количество не указано (qty <= 0)
    if not has_qty:
        price_str = f" ({_fmt_money(item.price)} ₽/{item.base_unit})" if item.price > 0 else ""
        txt = (
            f"{idx}. 🟡 {clean_name}{price_str} — укажите нужное количество"
            if plain
            else f"<b>{idx}.</b> 🟡 <b>{esc(clean_name)}</b>{esc(price_str)} — <i>укажите нужное количество</i>"
        )
        lines.append(txt)
        return lines, 0.0, True

    # 5. SKU распознан и количество > 0 (🟢 RECOGNIZED или 🟡 NEEDS_REVIEW)
    is_green = _is_item_confirmed(item)
    icon = "🟢" if is_green else "🟡"
    hint_clean = item.recalculation_hint
    if hint_clean and (
        hint_clean.startswith("Найдено несколько похожих товаров")
        or "→" in hint_clean
        or "≈" in hint_clean
    ):
        hint_clean = None
    recalc = (
        ""
        if is_green or not hint_clean
        else (f" ({hint_clean})" if plain else f" <i>({esc(hint_clean)})</i>")
    )
    note = (
        (f"\n   💬 {item.note}" if item.note else "")
        if plain
        else (f"\n   💬 <i>{esc(item.note)}</i>" if item.note else "")
    )

    if plain:
        lines.append(
            f"{idx}. {icon} {clean_name} — {qty:g} {item.base_unit}{recalc} × {_fmt_money(item.price)} ₽ = {_fmt_money(item.total_sum)} ₽{note}"
        )
        if item.pack_warning:
            lines.append(f"   📦 {item.pack_warning}")
    else:
        lines.append(
            f"<b>{idx}.</b> {icon} <b>{esc(clean_name)}</b> — <b>{qty:g} {esc(item.base_unit)}</b>{recalc} × {_fmt_money(item.price)} ₽ = <b>{_fmt_money(item.total_sum)} ₽</b>{note}"
        )
        if item.pack_warning:
            lines.append(f"   └ 📦 <i>{esc(item.pack_warning)}</i>")

    return lines, (item.total_sum if is_green else 0.0), (not is_green)


def _truncate_card_safely(text: str, *, plain: bool) -> str:
    if len(text) <= MAX_CARD_LENGTH:
        return text
    truncated = text[:TRUNCATED_CARD_SLICE]
    if not plain:
        for tag in ("i", "b", "code"):
            if truncated.count(f"<{tag}>") > truncated.count(f"</{tag}>"):
                truncated += f"</{tag}>"
        return truncated + "\n... <i>[Часть позиций скрыта из-за лимита длины]</i>"
    return truncated + "\n... [Часть позиций скрыта из-за лимита длины]"


def format_copilot_card(
    items: list[MatchedItem],
    delivery_date: Optional[str] = None,
    recognized_speech: Optional[str] = None,
    missing_hints: Optional[list[MatchedItem]] = None,
    platform: str = "telegram",
) -> str:
    """Чистая сводка заказа без внутренних SKU-кодов, дублирования кандидатов и 0.00 ₽."""
    plain = platform in PLAIN_TEXT_PLATFORMS
    esc = (lambda s: s) if plain else html.escape
    lines: list[str] = []

    if recognized_speech:
        lines.append(
            f"🎙 Распознано: «{recognized_speech}»\n"
            if plain
            else f"🎙 <i>Распознано: «{esc(recognized_speech)}»</i>\n"
        )

    lines.append("📋 Сводка заказа" if plain else "📋 <b>Сводка заказа</b>")
    if delivery_date:
        lines.append(
            f"📅 Доставка: {delivery_date}"
            if plain
            else f"📅 <b>Доставка:</b> {esc(delivery_date)}"
        )
    lines.append("")

    confirmed_total = 0.0
    needs_review = 0

    for idx, it in enumerate(items, 1):
        item_lines, item_sum, item_needs_review = _format_item_lines(idx, it, plain=plain)
        lines.extend(item_lines)
        confirmed_total += item_sum
        if item_needs_review:
            needs_review += 1

    lines.append(f"\n{'─' * (22 if plain else 28)}")
    if confirmed_total > 0:
        lines.append(
            f"💰 Итого: {_fmt_money(confirmed_total)} ₽"
            if plain
            else f"💰 <b>Итого:</b> <b>{_fmt_money(confirmed_total)} ₽</b>"
        )
    else:
        lines.append(
            "💰 Итого: ожидает уточнения позиций"
            if plain
            else "💰 <b>Итого:</b> <i>ожидает уточнения позиций</i>"
        )

    if needs_review == 0 and missing_hints:
        hints = ", ".join(
            f"{m.catalog_name or m.raw_name} ({m.final_quantity:g} {m.base_unit})"
            if plain
            else f"<b>{esc(m.catalog_name or m.raw_name)}</b> ({m.final_quantity:g} {esc(m.base_unit)})"
            for m in missing_hints
        )
        lines.append(
            f"\n✨ Ничего не забыли? {hints}"
            if plain
            else f"\n✨ <i>Ничего не забыли?</i> {hints}"
        )

    return _truncate_card_safely("\n".join(lines), plain=plain)


def _lookup_candidate_price_label(cand_name: str) -> str:
    """Форматирует кнопку кандидата: '{Название} • {Цена} ₽/{ед.изм.}'."""
    from app.services.matcher import catalog_matcher

    sku = next((s for s in catalog_matcher.catalog if s.name == cand_name), None)
    short = cand_name.strip()
    if len(short) > 34:
        short = short[:33].rstrip() + "…"
    if sku and sku.price > 0:
        return f"{short} • {_fmt_money(sku.price)} ₽/{sku.base_unit}"
    return short


def get_default_buttons(
    items_data: Any = 0,
    draft_id: Optional[str] = None,
    revision: Optional[int] = None,
    missing_hints: Optional[list[Any]] = None,
    delivery_date: Optional[str] = None,
) -> list[list[OutboundButton]]:
    """
    State-Driven билдер инлайн-клавиатуры:
    - Состояние А (есть нерешённые 🟡/🔴 или qty <= 0): скрывает Отправку и Допродажи,
      показывает кнопки выбора кандидатов по 1 в строку + [Открыть в корзине | Отмена].
    - Состояние Б (все 🟢 и сумма > 0): [✅ Отправить заказ • N ₽], опционально [✨ Ничего не забыли? (+K)],
      и нижний ряд [✏️ Изменить | ✕ Отмена].
    """
    confirm_payload = (
        f"copilot:confirm:{str(draft_id)[:8]}:{int(revision)}"
        if draft_id and revision is not None
        else "copilot:confirm"
    )
    send_btn_emoji = (getattr(settings, "TELEGRAM_EMOJI_SEND_BTN_ID", "") or "").strip() or None
    webapp_url = (getattr(settings, "TELEGRAM_WEBAPP_URL", "") or "").strip()
    has_webapp = webapp_url.startswith("https://")

    items_list = (
        items_data
        if isinstance(items_data, list)
        else []
    )

    has_unresolved = False
    confirmed_total = 0.0
    actionable_idx: Optional[int] = None
    actionable_item: Any = None
    unit_fix_idx: Optional[int] = None
    unit_fix_item: Any = None

    for i, it in enumerate(items_list, 1):
        if not it:
            continue
        if _is_item_confirmed(it):
            confirmed_total += float(it.get("total_sum", 0.0) if isinstance(it, dict) else getattr(it, "total_sum", 0.0))
        else:
            has_unresolved = True
            is_oos = it.get("is_out_of_stock") if isinstance(it, dict) else getattr(it, "is_out_of_stock", False)
            analog_sku = it.get("suggested_analog_sku") if isinstance(it, dict) else getattr(it, "suggested_analog_sku", None)
            amb_cands = it.get("ambiguous_candidates") if isinstance(it, dict) else getattr(it, "ambiguous_candidates", None)
            pack = it.get("suggested_pack_quantity") if isinstance(it, dict) else getattr(it, "suggested_pack_quantity", None)
            unit_incomp = it.get("unit_incompatible") if isinstance(it, dict) else getattr(it, "unit_incompatible", False)
            sku_id = it.get("sku_id") if isinstance(it, dict) else getattr(it, "sku_id", None)

            if actionable_idx is None and ((is_oos and analog_sku) or amb_cands or pack):
                actionable_idx = i
                actionable_item = it
            elif unit_fix_idx is None and unit_incomp and sku_id:
                unit_fix_idx = i
                unit_fix_item = it

    buttons: list[list[OutboundButton]] = []

    # --- СОСТОЯНИЕ А: Режим уточнения (есть нерешённые позиции или сумма <= 0) ---
    if items_list and (has_unresolved or confirmed_total <= 0):
        if actionable_item is not None and actionable_idx is not None:
            it = actionable_item
            is_oos = it.get("is_out_of_stock") if isinstance(it, dict) else getattr(it, "is_out_of_stock", False)
            analog_sku = it.get("suggested_analog_sku") if isinstance(it, dict) else getattr(it, "suggested_analog_sku", None)
            analog_name = it.get("suggested_analog_name") if isinstance(it, dict) else getattr(it, "suggested_analog_name", None)
            analog_price = it.get("suggested_analog_price") if isinstance(it, dict) else getattr(it, "suggested_analog_price", 0.0)
            analog_unit = it.get("suggested_analog_unit") if isinstance(it, dict) else getattr(it, "suggested_analog_unit", "шт")
            amb_cands = it.get("ambiguous_candidates") if isinstance(it, dict) else getattr(it, "ambiguous_candidates", None)
            pack = it.get("suggested_pack_quantity") if isinstance(it, dict) else getattr(it, "suggested_pack_quantity", None)
            unit = it.get("base_unit") if isinstance(it, dict) else getattr(it, "base_unit", "шт")

            if is_oos and analog_sku and analog_name:
                label = f"🔄 {str(analog_name)[:28]} • {_fmt_money(float(analog_price or 0))} ₽/{analog_unit}"
                buttons.append([OutboundButton(text=label, payload=f"copilot:analog:{actionable_idx}")])
            elif amb_cands:
                # Строго по 1 кнопке в ряд на всю ширину
                for c_idx, cname in enumerate(list(amb_cands)[:3]):
                    buttons.append([
                        OutboundButton(
                            text=_lookup_candidate_price_label(str(cname)),
                            payload=f"copilot:pick:{actionable_idx}:{c_idx}",
                        )
                    ])
            elif pack:
                buttons.append([
                    OutboundButton(
                        text=f"📦 Исправить #{actionable_idx} на {float(pack):g} {unit}",
                        payload=f"copilot:round:{actionable_idx}",
                    )
                ])
        elif unit_fix_item is not None and unit_fix_idx is not None:
            qty_u = float(unit_fix_item.get("final_quantity", 1.0) if isinstance(unit_fix_item, dict) else getattr(unit_fix_item, "final_quantity", 1.0))
            base_u = unit_fix_item.get("base_unit", "шт") if isinstance(unit_fix_item, dict) else getattr(unit_fix_item, "base_unit", "шт")
            buttons.append([
                OutboundButton(
                    text=f"✅ Принять #{unit_fix_idx} как {qty_u:g} {base_u}",
                    payload=f"copilot:accept_unit:{unit_fix_idx}",
                )
            ])

        bottom_row: list[OutboundButton] = []
        if has_webapp:
            bottom_row.append(OutboundButton(text="📱 В приложении", payload="", web_app_url=webapp_url))
        bottom_row.append(OutboundButton(text="✕ Отмена", payload="copilot:cancel", style="danger"))
        buttons.append(bottom_row)
        return buttons

    # --- СОСТОЯНИЕ Б: Все позиции валидны (🟢) и сумма > 0 ---
    # 1-й ряд (во всю ширину): Отправить заказ
    total_label = f" • {_fmt_money(confirmed_total)} ₽" if confirmed_total > 0 else ""
    buttons.append([
        OutboundButton(
            text=f"✅ Отправить заказ{total_label}",
            payload=confirm_payload,
            style="success",
            icon_custom_emoji_id=send_btn_emoji,
        )
    ])

    # 2-й ряд (1 или 2 кнопки): Дата доставки + рекомендации дозаказа
    raw_date = (delivery_date or "На завтра").strip()
    if raw_date.lower() in ("послезавтра", "на послезавтра"):
        date_label = "Послезавтра"
    elif raw_date.lower() in ("завтра", "на завтра"):
        date_label = "На завтра"
    else:
        date_label = (raw_date[0].upper() + raw_date[1:]) if raw_date else "На завтра"
    date_label = date_label[:20]

    second_row: list[OutboundButton] = [
        OutboundButton(text=f"📅 Доставка: {date_label}", payload="copilot:cycle_date"),
    ]
    if missing_hints:
        second_row.append(
            OutboundButton(
                text=f"✨ Ничего не забыли? (+{len(missing_hints)})",
                payload="copilot:add_missing",
            )
        )
    buttons.append(second_row)

    # 3-й ряд (2 кнопки): В приложении и Отмена
    third_row: list[OutboundButton] = []
    if has_webapp:
        third_row.append(OutboundButton(text="📱 В приложении", payload="", web_app_url=webapp_url))
    third_row.append(OutboundButton(text="✕ Отмена", payload="copilot:cancel", style="danger"))
    buttons.append(third_row)

    return buttons
