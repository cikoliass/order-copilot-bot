import html
from typing import Any, Optional
from app.core.config import settings
from app.services.schemas import MatchStatus, MatchedItem, OutboundButton

PLAIN_TEXT_PLATFORMS: frozenset[str] = frozenset({"vk", "max"})
MAX_CARD_LENGTH = 3900
TRUNCATED_CARD_SLICE = 3750
MAX_DELETE_BUTTON_ROWS = 4
ACTION_BUTTONS_PER_ROW = 2


def tg_emoji(fallback: str, custom_emoji_id: str = "") -> str:
    """Рендерит кастом-эмодзи Telegram (<tg-emoji>) при включенной настройке, иначе fallback."""
    if custom_emoji_id and getattr(settings, "TELEGRAM_USE_CUSTOM_EMOJI", False):
        return f'<tg-emoji emoji-id="{html.escape(custom_emoji_id)}">{fallback}</tg-emoji>'
    return fallback


def fmt_msg(platform: str, plain: str, html_text: str) -> str:
    """Возвращает plain или HTML-версию текста в зависимости от возможностей платформы."""
    return plain if platform in PLAIN_TEXT_PLATFORMS else html_text


def _format_item_lines(idx: int, item: MatchedItem, *, plain: bool) -> tuple[list[str], float, bool]:
    esc = (lambda s: s) if plain else html.escape
    arrow = "   ▫ " if plain else "   └ "
    lines: list[str] = []

    if item.status == MatchStatus.OUT_OF_STOCK or item.is_out_of_stock:
        icon, needs_review = "🔴", True
    elif item.status == MatchStatus.RECOGNIZED and item.sku_id is not None:
        icon, needs_review = "🟢", False
    else:
        icon, needs_review = "🟡", True

    if item.sku_id:
        recalc = (
            (f" ({item.recalculation_hint})" if item.recalculation_hint else "")
            if plain
            else (f" <i>({esc(item.recalculation_hint)})</i>" if item.recalculation_hint else "")
        )
        note = (
            (f"\n   💬 {item.note}" if item.note else "")
            if plain
            else (f"\n   💬 <i>Комментарий: {esc(item.note)}</i>" if item.note else "")
        )
        if plain:
            lines.append(
                f"{idx}. {icon} {item.catalog_name or item.raw_name} [{item.sku_id}]\n"
                f"{arrow}Заказ: {item.final_quantity:g} {item.base_unit}{recalc} × {item.price:g} ₽ = {item.total_sum:,.2f} ₽{note}"
            )
            if item.is_out_of_stock and item.suggested_analog_name:
                lines.append(
                    f"   🔄 Нет на складе! Предложен аналог: {item.suggested_analog_name} "
                    f"[{item.suggested_analog_sku}] ({item.suggested_analog_price:g} ₽)"
                )
            if item.pack_warning:
                lines.append(f"   📦 {item.pack_warning}")
        else:
            lines.append(
                f"<b>{idx}.</b> {icon} <code>[{esc(item.sku_id)}]</code> <b>{esc(item.catalog_name or item.raw_name)}</b>\n"
                f"{arrow}Заказ: <b>{item.final_quantity:g} {esc(item.base_unit)}</b>{recalc} × {item.price:g} ₽ = <b>{item.total_sum:,.2f} ₽</b>{note}"
            )
            if item.is_out_of_stock and item.suggested_analog_name:
                lines.append(
                    f"   └ 🔄 <b>Нет на складе! Предложен аналог:</b> <code>[{esc(item.suggested_analog_sku or '')}]</code> "
                    f"<b>{esc(item.suggested_analog_name)}</b> — {item.suggested_analog_price:g} ₽/{esc(item.suggested_analog_unit or item.base_unit)}"
                )
            if item.pack_warning:
                lines.append(f"   └ 📦 <i>{esc(item.pack_warning)}</i>")
        return lines, item.total_sum, needs_review

    if plain:
        lines.append(f"{idx}. 🟡 {item.raw_name} (нет в каталоге)\n{arrow}Запрос: {item.raw_quantity:g} {item.raw_unit}")
    else:
        lines.append(f"<b>{idx}.</b> 🟡 <b>НЕ НАЙДЕНО В КАТАЛОГЕ</b>\n{arrow}Запрос: «{esc(item.raw_name)}» — {item.raw_quantity:g} {esc(item.raw_unit)}")
    return lines, 0.0, needs_review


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
    """Генерация сводки Co-Pilot с бейджами 🟢 / 🟡 и пересчетом тары."""
    plain = platform in PLAIN_TEXT_PLATFORMS
    esc = (lambda s: s) if plain else html.escape
    lines: list[str] = []

    if recognized_speech:
        lines.append(
            f"🎙 Распознано: «{recognized_speech}»\n"
            if plain
            else f"🎙 <i>Распознано (SpeechKit): «{esc(recognized_speech)}»</i>\n"
        )

    lines.append("🧾 Состав заказа:" if plain else "🧾 <b>Сводка заказа (Co-Pilot):</b>")
    if delivery_date:
        lines.append(
            f"📅 Дата доставки: {delivery_date}"
            if plain
            else f"📅 <b>Дата доставки:</b> {esc(delivery_date)}"
        )
    lines.append("")

    total_sum = 0.0
    needs_review = 0

    for idx, it in enumerate(items, 1):
        item_lines, item_sum, item_needs_review = _format_item_lines(idx, it, plain=plain)
        lines.extend(item_lines)
        total_sum += item_sum
        if item_needs_review:
            needs_review += 1

    lines.append(f"\n{'─' * (22 if plain else 28)}")
    lines.append(
        f"💰 Итого к оплате: {total_sum:,.2f} ₽"
        if plain
        else f"💰 <b>Итого по распознанным SKU:</b> {total_sum:,.2f} ₽"
    )

    if needs_review > 0:
        lines.append(
            f"\n⚠️ Внимание (🔴/🟡): {needs_review} поз. требуют проверки.\nСверьте позиции или выберите замену перед отправкой."
            if plain
            else f"\n⚠️ <i>Позиций, требующих внимания (🔴/🟡): <b>{needs_review} шт.</b> Сверьте количество или подтвердите замену перед отправкой.</i>"
        )
    else:
        lines.append("✨ Все позиции найдены в каталоге" if plain else "✨ <i>Все позиции уверенно распознаны.</i>")

    if missing_hints:
        hints = ", ".join(
            f"{m.catalog_name or m.raw_name} ({m.final_quantity:g} {m.base_unit})"
            if plain
            else f"<b>{esc(m.catalog_name or m.raw_name)}</b> ({m.final_quantity:g} {esc(m.base_unit)})"
            for m in missing_hints
        )
        lines.append(
            f"\n💡 Не забудьте заказать: {hints}"
            if plain
            else f"\n💡 <i>Забытые товары (из регулярных закупок): {hints}</i>"
        )

    lines.append(
        "\n💡 Изменить заказ: «удали 2», «измени 1 на 10 кг» или «добавь 5 кг сахара»."
        if plain
        else "\n💡 <i>Чтобы изменить заказ, напишите: «удали 2», «измени 1 на 10 кг» или «добавь 5 кг сахара».</i>"
    )
    return _truncate_card_safely("\n".join(lines), plain=plain)


def get_default_buttons(
    items_data: Any = 0,
    draft_id: Optional[str] = None,
    revision: Optional[int] = None,
) -> list[list[OutboundButton]]:
    """Стандартные интуитивные кнопки Co-Pilot с быстрыми действиями и привязкой к ревизии корзины."""
    confirm_payload = (
        f"copilot:confirm:{str(draft_id)[:8]}:{int(revision)}"
        if draft_id and revision is not None
        else "copilot:confirm"
    )
    send_btn_emoji = (getattr(settings, "TELEGRAM_EMOJI_SEND_BTN_ID", "") or "").strip() or None
    buttons: list[list[OutboundButton]] = [
        [
            OutboundButton(
                text="🚀  ОТПРАВИТЬ ЗАКАЗ  ➔",
                payload=confirm_payload,
                style="success",
                icon_custom_emoji_id=send_btn_emoji,
            )
        ],
        [OutboundButton(text="🗑 Отменить заказ", payload="copilot:cancel", style="danger")],
    ]

    items_list = (
        items_data
        if isinstance(items_data, list)
        else [None] * (items_data if isinstance(items_data, int) else 0)
    )
    action_row: list[OutboundButton] = []

    for i, it in enumerate(items_list, 1):
        if not it:
            continue
        is_oos = getattr(it, "is_out_of_stock", False) or (isinstance(it, dict) and it.get("is_out_of_stock"))
        analog = getattr(it, "suggested_analog_sku", None) or (isinstance(it, dict) and it.get("suggested_analog_sku"))
        pack = getattr(it, "suggested_pack_quantity", None) or (isinstance(it, dict) and it.get("suggested_pack_quantity"))
        if is_oos and analog:
            action_row.append(OutboundButton(text=f"🔄 Аналог #{i}", payload=f"copilot:analog:{i}"))
        elif pack:
            action_row.append(OutboundButton(text=f"📦 #{i} до {pack:g}", payload=f"copilot:round:{i}"))

    for k in range(0, len(action_row), ACTION_BUTTONS_PER_ROW):
        buttons.append(action_row[k : k + ACTION_BUTTONS_PER_ROW])

    count = len(items_list)
    if 1 <= count <= MAX_DELETE_BUTTON_ROWS:
        buttons.append([OutboundButton(text=f"✖️ Убрать #{i}", payload=f"copilot:del:{i}") for i in range(1, count + 1)])

    buttons.append([
        OutboundButton(text="⭐ Идеальный заказ", payload="copilot:predict"),
        OutboundButton(text="📦 Мои заказы", payload="copilot:my_orders"),
    ])

    return buttons
