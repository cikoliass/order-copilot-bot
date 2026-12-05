import asyncio
import hashlib
import html
import inspect
import logging
import math
import re
import urllib.parse
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any, AsyncIterator, Awaitable, Callable, Optional
from rapidfuzz import fuzz
from app.core import database as db
from app.core.concurrency import BoundedTTLSet, SessionLockManager
from app.core.config import settings
from app.core.redis_client import redis_client
from app.core.security import sanitize_error_msg, sanitize_log_value
from app.services.asr_yandex import transcribe_voice_yandex
from app.services.bitrix_sync import HORECA_SYNONYMS, sync_catalog_from_bitrix
from app.services.dispatcher import dispatcher
from app.services.formatter import fmt_msg, format_copilot_card, get_default_buttons, tg_emoji
from app.services.integrations import integrations_service
from app.services.matcher import catalog_matcher
from app.services.media import download_audio, download_telegram_file
from app.services.parser_yandex import analyze_cart_intent, extract_order_from_text
from app.services.pdf_invoice import generate_invoice_pdf
from app.services.predictor import order_predictor
from app.services.slang_dict import DEFAULT_DISTRIBUTOR_ID, slang_dict
from app.services.schemas import (
    MAX_CART_ITEMS,
    MAX_ORDER_QUANTITY,
    MIN_ORDER_QUANTITY,
    CartIntentResult,
    ExtractedOrder,
    InboundMessage,
    MatchStatus,
    MatchedItem,
    OutboundButton,
    OutboundMessage,
    RawItem,
    compute_pack_rounding,
)

logger = logging.getLogger(__name__)

MAX_CALLBACK_LENGTH = 256
MAX_ACTION_TEXT_LENGTH = 256
MAX_CALLBACK_IDX_DIGITS = 4
DEDUP_TTL_SECONDS = 300
CATALOG_SYNC_COOLDOWN_SEC = 30
CART_SEARCH_MIN_SCORE = 50.0
CART_SEARCH_MIN_WORD_LEN = 3

session_locks = SessionLockManager(maxsize=5000)
update_deduplicator = BoundedTTLSet(maxsize=15000, ttl_sec=float(DEDUP_TTL_SECONDS))
_pending_status_msg: ContextVar[Optional[tuple[str, Any]]] = ContextVar("_pending_status_msg", default=None)

DIRECT_CONFIRM_PHRASES: set[str] = {
    "1", "да", "ок", "ok", "yes", "беру", "берем", "подтверждаю", "подтвердить",
    "подтверждаю заказ", "подтвердить заказ", "отправляй", "отправь", "оформить",
    "оформи заказ", "оформи", "заказываю", "все верно", "всё верно", "добро",
    "погнали", "все ништяк везите", "ништяк везите", "везите", "вези",
}

DIRECT_CANCEL_PHRASES: set[str] = {
    "2", "отмени все", "отмени всё", "отмени заказ", "отмена заказа", "отмени весь заказ",
    "сбрось заказ", "сбросить все", "сбросить всё", "сбрось все", "сбрось всё",
    "очисти корзину", "очистить корзину", "отмена", "отбой", "забей на заказ",
}

DIRECT_PREDICT_PHRASES: set[str] = {
    "3", "повтор", "повтори", "идеальный", "идеальный заказ", "✨ идеальный заказ",
    "✨ собрать идеальный заказ", "обычно берёте", "обычно берете",
    "✨ обычно берёте", "✨ обычно берете",
}

NEGATION_PATTERNS: list[str] = [
    r"\bне\b", r"\bнет\b", r"\bни\b", r"\bне\s+надо\b", r"\bне\s+отправляй\b",
    r"\bне\s+подтверждаю\b", r"\bстоп\b", r"\bstop\b",
]
_NEGATION_RES: tuple[re.Pattern[str], ...] = tuple(re.compile(pat) for pat in NEGATION_PATTERNS)

_PUNCT_RE = re.compile(r"[^\w\s]")
_WS_RE = re.compile(r"\s+")
_UNIT_QTY_RE = re.compile(r"\d+\s*(?:кг|гр|г|мл|л|литр|шт|упак|пач|кор|бут|ящик|бан|порц)")
_LEADING_QTY_UNIT_RE = re.compile(
    r"^\d+(?:[.,]\d+)?\s*(?:кг|гр|г|л|литр|шт|упак|пач|кор|бут|ящик|бан|порц)?\s*"
)
_CART_DEL_CMD_RE = re.compile(r"^(?:удали|убери|минус|вычеркни|сними)\s+(?:поз(?:ицию)?\s*)?#?(\d+)$")
_CART_UPD_CMD_RE = re.compile(
    r"^(?:поменяй|измени|сделай)\s+(?:поз(?:ицию)?\s*)?#?(\d+)\s+(?:на\s+)?(\d+(?:[.,]\d+)?)\s*([a-zA-Zа-яА-ЯёЁ]+)?$"
)
_QUICK_QTY_UNIT_RE = re.compile(
    r"^(\d+(?:[.,]\d+)?)\s*(кг|г|гр|л|мл|шт|уп|упаковк\w*|кор|коробк\w*|ящ|ящик\w*|пач|пачк\w*)\.?$",
    re.IGNORECASE,
)
_ANALOG_CMD_RE = re.compile(
    r"^(?:copilot:analog:(\d+)|(?:замени|давай|положи|возьми)\s+(?:поз(?:ицию)?\s*)?#?(\d+)?\s*(?:на\s+)?аналог.*)$"
)
_ANALOG_INLINE_RE = re.compile(r"\b(?:давай|положи|возьми|замени\s+на)\s+аналог\b")
_ROUND_CMD_RE = re.compile(
    r"^(?:copilot:round:(\d+)|(?:округли|кратно|добавь\s+до\s+пачки)\s*(?:поз(?:ицию)?\s*)?#?(\d+)?.*)$"
)
_ROUND_INLINE_RE = re.compile(r"^(?:округли|давай\s+кратно|округляй)\b")
_CONTROL_CHARS_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u2028-\u202f\u2060-\u206f\ufeff\ufff9-\ufffb]"
)


def is_duplicate_update(update_key: str) -> bool:
    """Синхронная дедупликация через локальный кольцевой буфер (для обратной совместимости)."""
    return update_deduplicator.is_duplicate_and_add(update_key)


async def is_duplicate_update_async(update_key: str) -> bool:
    """Глобальная дедупликация через Redis + локальный кольцевой буфер."""
    if update_deduplicator.is_duplicate_and_add(update_key):
        return True
    return await redis_client.check_and_set_dedup(update_key, ttl_sec=DEDUP_TTL_SECONDS)


def classify_action_text(text: str) -> Optional[str]:
    """
    Распознает команды подтверждения/отмены только при явном и однозначном намерении.
    Защищено от ложных срабатываний при отрицании («не отправляй», «не подтверждаю»)
    и при операциях с отдельными товарами («верни лимоны», «отмени лимоны»).
    """
    text_lower = text.strip().lower()
    if not text_lower or len(text_lower) > MAX_ACTION_TEXT_LENGTH:
        return None
    cleaned = _WS_RE.sub(" ", _PUNCT_RE.sub(" ", text_lower).strip())
    if not cleaned:
        return None

    for neg_re in _NEGATION_RES:
        if neg_re.search(text_lower):
            if any(w in text_lower for w in ("отправ", "подтверд", "оформ", "заказ")):
                return None
            if "не надо" in text_lower or "стоп" in text_lower or "нет" in text_lower:
                if len(cleaned.split()) <= 2:
                    return "copilot:cancel"
            return None

    if cleaned in DIRECT_CONFIRM_PHRASES:
        return "copilot:confirm"
    if cleaned in DIRECT_CANCEL_PHRASES:
        return "copilot:cancel"
    if cleaned in DIRECT_PREDICT_PHRASES:
        return "copilot:predict"

    if _UNIT_QTY_RE.search(text_lower):
        return None

    words = cleaned.split()
    if len(words) > 1 and any(w.startswith(("отмен", "удал", "убер", "вычерк", "верн")) for w in words):
        return None

    return None


def find_cart_item_index(target_name: str, items: list[dict[str, Any]]) -> int:
    """Нечеткий поиск позиции в корзине с учетом кулинарных синонимов и сленга."""
    if not target_name or not items:
        return -1

    target_lower = target_name.strip().lower()
    raw_clean = _LEADING_QTY_UNIT_RE.sub("", target_lower).strip()
    search = raw_clean or target_lower

    if search.isdigit():
        idx = int(search) - 1
        if 0 <= idx < len(items):
            return idx
    if search.startswith("#") and search[1:].isdigit():
        idx = int(search[1:]) - 1
        if 0 <= idx < len(items):
            return idx

    search_variants: set[str] = {search}
    for key_syn, syn_list in HORECA_SYNONYMS.items():
        if key_syn in search:
            search_variants.update(syn_list)
        if any(s in search for s in syn_list):
            search_variants.add(key_syn)
            search_variants.update(syn_list)

    best_idx, best_score = -1, 0.0
    for i, it in enumerate(items):
        candidates = ((it.get("raw_name") or "").lower(), (it.get("catalog_name") or "").lower())
        for svar in search_variants:
            svar_words = [w for w in svar.split() if len(w) >= CART_SEARCH_MIN_WORD_LEN]
            for cand in candidates:
                cand_lower = cand.strip()
                if not cand_lower:
                    continue
                if svar == cand_lower:
                    score = 100.0
                elif svar in cand_lower or cand_lower in svar:
                    score = 92.0
                else:
                    score = float(
                        max(
                            fuzz.token_set_ratio(svar, cand_lower),
                            fuzz.token_sort_ratio(svar, cand_lower),
                            fuzz.partial_ratio(svar, cand_lower),
                        )
                    )
                    if any(w in cand_lower for w in svar_words):
                        score = max(score, 85.0)
                if score > best_score:
                    best_score, best_idx = score, i

    return best_idx if best_score >= CART_SEARCH_MIN_SCORE else -1


def _can_merge_recognized_items(ex: MatchedItem, nm: MatchedItem) -> bool:
    """Запрещает слияние позиций, если хотя бы одна из них требует ручной проверки или уточнения тары."""
    if ex.status == MatchStatus.NEEDS_REVIEW or nm.status == MatchStatus.NEEDS_REVIEW:
        return False
    if ex.recalculation_hint and ("неизвестная тара" in ex.recalculation_hint or "превышен лимит" in ex.recalculation_hint):
        return False
    if nm.recalculation_hint and ("неизвестная тара" in nm.recalculation_hint or "превышен лимит" in nm.recalculation_hint):
        return False
    return True


def merge_items(existing: list[MatchedItem], new_items: list[MatchedItem]) -> list[MatchedItem]:
    """Объединяет новые позиции с существующей корзиной, пересчитывая суммы, статусы и кратность тары."""
    for nm in new_items:
        merged = False
        if nm.sku_id:
            for ex in existing:
                if ex.sku_id == nm.sku_id and ex.base_unit == nm.base_unit and _can_merge_recognized_items(ex, nm):
                    combined_qty = round(ex.final_quantity + nm.final_quantity, 3)
                    if combined_qty > MAX_ORDER_QUANTITY:
                        ex.final_quantity = MAX_ORDER_QUANTITY
                        ex.status = MatchStatus.NEEDS_REVIEW
                        ex.recalculation_hint = f"превышен лимит {MAX_ORDER_QUANTITY:g} {ex.base_unit}"
                    else:
                        ex.final_quantity = combined_qty
                    if nm.price > 0:
                        ex.price = nm.price
                    ex.total_sum = round(ex.final_quantity * ex.price, 2)
                    ex.raw_quantity = min(MAX_ORDER_QUANTITY, round(ex.raw_quantity + nm.raw_quantity, 3))
                    if nm.is_out_of_stock or nm.status == MatchStatus.OUT_OF_STOCK:
                        ex.is_out_of_stock = True
                        ex.status = MatchStatus.OUT_OF_STOCK
                        ex.suggested_analog_sku = nm.suggested_analog_sku or ex.suggested_analog_sku
                        ex.suggested_analog_name = nm.suggested_analog_name or ex.suggested_analog_name
                        ex.suggested_analog_price = nm.suggested_analog_price or ex.suggested_analog_price
                        ex.suggested_analog_unit = nm.suggested_analog_unit or ex.suggested_analog_unit
                    ex.suggested_pack_quantity, ex.pack_warning = compute_pack_rounding(
                        ex.final_quantity, ex.pack_multiple, ex.base_unit
                    )
                    merged = True
                    break
        else:
            nm_key = nm.raw_name.lower().strip()
            for ex in existing:
                if not ex.sku_id and ex.raw_name.lower().strip() == nm_key and ex.raw_unit == nm.raw_unit:
                    ex.raw_quantity = min(MAX_ORDER_QUANTITY, round(ex.raw_quantity + nm.raw_quantity, 3))
                    ex.final_quantity = ex.raw_quantity
                    merged = True
                    break

        if not merged:
            if len(existing) >= MAX_CART_ITEMS:
                break
            existing.append(nm)
    return existing


def _bindings_share_counterparty(b1: Any, b2: Any) -> bool:
    """Проверяет, принадлежат ли две привязки одному подтвержденному непустому контрагенту."""
    if not b1 or not b2:
        return False
    c1 = getattr(b1, "counterparty_1c_id", None)
    c2 = getattr(b2, "counterparty_1c_id", None)
    c1_str = c1.strip() if isinstance(c1, str) else ""
    c2_str = c2.strip() if isinstance(c2, str) else ""
    if c1_str and c2_str:
        return c1_str == c2_str
    if c1_str or c2_str:
        return False

    inn1 = getattr(b1, "inn", None)
    inn2 = getattr(b2, "inn", None)
    inn1_str = inn1.strip() if isinstance(inn1, str) else ""
    inn2_str = inn2.strip() if isinstance(inn2, str) else ""
    if inn1_str and inn2_str:
        return inn1_str == inn2_str
    if inn1_str or inn2_str:
        return False

    b24_1 = getattr(b1, "b24_company_id", None)
    b24_2 = getattr(b2, "b24_company_id", None)
    return (
        isinstance(b24_1, int)
        and not isinstance(b24_1, bool)
        and isinstance(b24_2, int)
        and not isinstance(b24_2, bool)
        and b24_1 > 0
        and b24_1 == b24_2
    )


async def _resolve_group_history_scope(
    session_id: str,
    platform: str,
    platform_user_id: Optional[str],
) -> Optional[set[str]]:
    """В групповых чатах при REQUIRE_CLIENT_AUTH ограничивает историю заказов рамками своего контрагента."""
    if not settings.REQUIRE_CLIENT_AUTH or ":group:" not in session_id:
        return None
    uid = str(platform_user_id or "").strip()
    if not uid:
        return set()
    return await db.get_counterparty_user_ids(platform, uid)


async def verify_draft_ownership(
    draft: Optional[dict[str, Any]],
    platform: str,
    platform_user_id: str,
    chat_id: str,
) -> tuple[bool, Optional[str]]:
    """
    Строгая Fail-Closed проверка прав пользователя на изменение/подтверждение черновика заказа.
    Возвращает (allowed, counterparty_1c_id).
    """
    if settings.APP_ENV == "test" and not settings.REQUIRE_CLIENT_AUTH:
        return True, None

    clean_uid = str(platform_user_id or "").strip()
    if settings.REQUIRE_CLIENT_AUTH and not clean_uid:
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text="🔒 <b>Доступ заблокирован:</b> ваш аккаунт не привязан к действующему контрагенту.",
            )
        )
        return False, None

    try:
        binding = await db.get_client_binding(platform, clean_uid) if clean_uid else None
    except Exception as exc:
        logger.error(
            "Ошибка БД при проверке привязки клиента (%s:%s): %s",
            sanitize_log_value(platform, 32),
            sanitize_log_value(clean_uid, 64),
            sanitize_error_msg(exc),
        )
        if settings.REQUIRE_CLIENT_AUTH:
            await dispatcher.send(
                OutboundMessage(
                    platform=platform,
                    chat_id=chat_id,
                    text="⚠️ <b>Временная ошибка проверки авторизации.</b> Пожалуйста, повторите попытку через пару секунд.",
                )
            )
            return False, None
        return True, None

    if settings.REQUIRE_CLIENT_AUTH and not binding:
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text="🔒 <b>Доступ заблокирован:</b> ваш аккаунт не привязан к действующему контрагенту.",
            )
        )
        return False, None

    if draft:
        creator_uid = draft.get("creator_user_id")
        if creator_uid and str(creator_uid) != clean_uid and settings.REQUIRE_CLIENT_AUTH:
            try:
                creator_binding = await db.get_client_binding(platform, str(creator_uid))
                if not _bindings_share_counterparty(creator_binding, binding):
                    await dispatcher.send(
                        OutboundMessage(
                            platform=platform,
                            chat_id=chat_id,
                            text="⛔ <b>Ошибка доступа:</b> вы не можете изменять или подтверждать заказ, созданный сотрудником другого контрагента.",
                        )
                    )
                    return False, None
            except Exception as exc:
                logger.error("Ошибка БД при сверке creator_user_id: %s", sanitize_error_msg(exc))
                return False, None

    return True, (binding.counterparty_1c_id if binding and binding.counterparty_1c_id else None)


def _bump_draft_revision(draft: dict[str, Any]) -> int:
    rev = int(draft.get("revision") or 0) + 1
    draft["revision"] = rev
    return rev


async def save_and_send_card(
    session_id: str,
    platform: str,
    chat_id: str,
    draft: dict[str, Any],
    prefix: str = "",
    missing_hints: Optional[list[MatchedItem]] = None,
) -> None:
    draft.setdefault("draft_id", str(uuid.uuid4()))
    draft.setdefault("revision", 1)
    draft.setdefault("status", "DRAFT")
    await redis_client.set_order_draft(session_id, draft)
    matched_items = [MatchedItem.model_validate(it) for it in draft.get("matched_items", [])]
    card = prefix + format_copilot_card(
        items=matched_items,
        delivery_date=draft.get("delivery_date"),
        recognized_speech=draft.get("recognized_speech"),
        missing_hints=missing_hints,
        platform=platform,
    )

    buttons = get_default_buttons(
        matched_items,
        draft_id=draft["draft_id"],
        revision=draft["revision"],
        missing_hints=missing_hints,
        delivery_date=draft.get("delivery_date"),
    )
    prev_active_mid = draft.get("active_draft_message_id")
    pending = _pending_status_msg.get()
    if pending and pending[0] == platform and pending[1]:
        _pending_status_msg.set(None)
        if prev_active_mid and str(prev_active_mid) != str(pending[1]):
            await dispatcher.clear_reply_markup(platform, chat_id, prev_active_mid)
        edited = False
        if platform == "telegram":
            edited = await dispatcher.edit_telegram_message(chat_id, int(pending[1]), card, buttons=buttons)
        elif platform == "max":
            edited = await dispatcher.edit_max_message(str(pending[1]), card, buttons=buttons)
        if edited:
            draft["active_draft_message_id"] = pending[1]
            await redis_client.set_order_draft(session_id, draft)
            return
    elif prev_active_mid and (settings.APP_ENV or "").lower().strip() != "test":
        edited = False
        if platform == "telegram":
            edited = await dispatcher.edit_telegram_message(chat_id, int(prev_active_mid), card, buttons=buttons)
        elif platform == "max":
            edited = await dispatcher.edit_max_message(str(prev_active_mid), card, buttons=buttons)
        if edited:
            return

    if prev_active_mid and (settings.APP_ENV or "").lower().strip() != "test":
        await dispatcher.clear_reply_markup(platform, chat_id, prev_active_mid)

    sent_ok = await dispatcher.send(
        OutboundMessage(
            platform=platform,
            chat_id=chat_id,
            text=card,
            buttons=buttons,
        )
    )
    if sent_ok and (settings.APP_ENV or "").lower().strip() != "test":
        new_mid = (
            getattr(dispatcher, "last_tg_message_id", None)
            if platform == "telegram"
            else getattr(dispatcher, "last_max_message_id", None)
        )
        if new_mid:
            draft["active_draft_message_id"] = new_mid
            await redis_client.set_order_draft(session_id, draft)


async def apply_cart_delete(
    session_id: str,
    platform: str,
    chat_id: str,
    draft: dict[str, Any],
    idx: int,
    by_name: bool = False,
) -> bool:
    items = draft.get("matched_items", [])
    if not (0 <= idx < len(items)):
        return False
    removed = items.pop(idx)
    name = removed.get("catalog_name") or removed.get("raw_name") or ""
    if not items:
        await redis_client.clear_order_draft(session_id)
        msg = fmt_msg(
            platform,
            "🗑 Все позиции удалены. Корзина пуста. Отправьте новый заказ.",
            "🗑 <b>Все позиции удалены. Корзина пуста.</b> Отправьте новый заказ.",
        )
        await dispatcher.send(OutboundMessage(platform=platform, chat_id=chat_id, text=msg))
        return True

    draft["matched_items"] = items
    _bump_draft_revision(draft)
    plain_p = f"🗑 Позиция «{name}» удалена из заказа.\n\n" if by_name else f"🗑 Позиция #{idx + 1} «{name}» удалена.\n\n"
    html_p = (
        f"🗑 <i>Позиция «{html.escape(name)}» удалена из заказа.</i>\n\n"
        if by_name
        else f"🗑 <i>Позиция #{idx + 1} «{html.escape(name)}» удалена.</i>\n\n"
    )
    await save_and_send_card(session_id, platform, chat_id, draft, prefix=fmt_msg(platform, plain_p, html_p))
    return True


async def apply_cart_update(
    session_id: str,
    platform: str,
    chat_id: str,
    draft: dict[str, Any],
    idx: int,
    new_qty: float,
    unit_str: Optional[str] = None,
) -> bool:
    items = draft.get("matched_items", [])
    if not (0 <= idx < len(items)) or math.isnan(new_qty) or math.isinf(new_qty):
        return False
    if new_qty <= 0:
        return await apply_cart_delete(session_id, platform, chat_id, draft, idx)
    if new_qty > MAX_ORDER_QUANTITY:
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text="⚠️ <i>Количество превышает допустимый максимум (50 000).</i>",
            )
        )
        return True

    matched_it = MatchedItem.model_validate(items[idx])
    target_unit = unit_str or matched_it.raw_unit or matched_it.base_unit
    re_matched = await catalog_matcher.match_order_async([
        RawItem(
            raw_name=matched_it.catalog_name or matched_it.raw_name,
            quantity=new_qty,
            unit=target_unit,
            note=matched_it.note,
            target_sku_id=matched_it.sku_id,
        )
    ])
    if not re_matched:
        return False

    items[idx] = re_matched[0].model_dump()
    draft["matched_items"] = items
    _bump_draft_revision(draft)
    prefix = fmt_msg(
        platform,
        f"✏️ Позиция #{idx + 1} изменена на {new_qty:g} {target_unit}.\n\n",
        f"✏️ <i>Позиция #{idx + 1} изменена на {new_qty:g} {html.escape(target_unit)}.</i>\n\n",
    )
    await save_and_send_card(session_id, platform, chat_id, draft, prefix=prefix)
    return True


async def apply_analog_swap(
    session_id: str,
    platform: str,
    chat_id: str,
    draft: dict[str, Any],
    target_idx: int = -1,
) -> bool:
    items = draft.get("matched_items", [])
    if target_idx < 0:
        target_idx = next(
            (i for i, it in enumerate(items) if it.get("suggested_analog_name") or it.get("is_out_of_stock")),
            -1,
        )
    if not (0 <= target_idx < len(items)) or not items[target_idx].get("suggested_analog_name"):
        return False

    old = items[target_idx]
    analog_name, qty = old["suggested_analog_name"], old["final_quantity"]
    unit = old.get("suggested_analog_unit") or old["base_unit"]
    re_matched = await catalog_matcher.match_order_async([
        RawItem(
            raw_name=analog_name,
            quantity=qty,
            unit=unit,
            target_sku_id=old.get("suggested_analog_sku"),
        )
    ])
    if not re_matched:
        return False

    new_item = re_matched[0]
    merged = False
    for j, it in enumerate(items):
        if j != target_idx and it.get("sku_id") == new_item.sku_id and it.get("base_unit") == new_item.base_unit:
            existing_item = MatchedItem.model_validate(it)
            if not _can_merge_recognized_items(existing_item, new_item):
                continue
            merged_list = merge_items([existing_item], [new_item])
            items[j] = merged_list[0].model_dump()
            items.pop(target_idx)
            merged = True
            break

    if not merged:
        items[target_idx] = new_item.model_dump()
    draft["matched_items"] = items
    _bump_draft_revision(draft)
    prefix = fmt_msg(
        platform,
        f"🔄 Позиция #{target_idx + 1} заменена на аналог «{analog_name}»!\n\n",
        f"🔄 <i>Позиция #{target_idx + 1} заменена на аналог «{html.escape(analog_name)}»!</i>\n\n",
    )
    await save_and_send_card(session_id, platform, chat_id, draft, prefix=prefix)
    return True


async def apply_round_pack(
    session_id: str,
    platform: str,
    chat_id: str,
    draft: dict[str, Any],
    target_idx: int = -1,
) -> bool:
    items = draft.get("matched_items", [])
    if target_idx < 0:
        target_idx = next((i for i, it in enumerate(items) if it.get("suggested_pack_quantity")), -1)
    if not (0 <= target_idx < len(items)) or not items[target_idx].get("suggested_pack_quantity"):
        return False

    old = items[target_idx]
    new_qty = float(old["suggested_pack_quantity"])
    target_name = old.get("catalog_name") or old["raw_name"]
    unit = old["base_unit"]
    re_matched = await catalog_matcher.match_order_async([
        RawItem(raw_name=target_name, quantity=new_qty, unit=unit, target_sku_id=old.get("sku_id"))
    ])
    if not re_matched:
        return False

    items[target_idx] = re_matched[0].model_dump()
    draft["matched_items"] = items
    _bump_draft_revision(draft)
    prefix = fmt_msg(
        platform,
        f"📦 Позиция #{target_idx + 1} округлена до упаковки ({new_qty:g} {unit})!\n\n",
        f"📦 <i>Позиция #{target_idx + 1} округлена до упаковки ({new_qty:g} {html.escape(unit)})!</i>\n\n",
    )
    await save_and_send_card(session_id, platform, chat_id, draft, prefix=prefix)
    return True


async def apply_cart_add(
    session_id: str,
    platform: str,
    chat_id: str,
    draft: dict[str, Any],
    items_to_add: list[RawItem],
    delivery_date: Optional[str] = None,
) -> bool:
    if not items_to_add:
        return False
    new_matched = await catalog_matcher.match_order_async(items_to_add)
    existing = [MatchedItem.model_validate(it) for it in draft.get("matched_items", [])]
    merged = merge_items(existing, new_matched)
    draft["matched_items"] = [it.model_dump() for it in merged]
    if delivery_date:
        draft["delivery_date"] = delivery_date
    _bump_draft_revision(draft)
    prefix = fmt_msg(platform, "➕ Добавлено в текущий заказ:\n\n", "➕ <i>Добавлено в текущий заказ:</i>\n\n")
    await save_and_send_card(session_id, platform, chat_id, draft, prefix=prefix)
    return True


async def apply_new_order(
    session_id: str,
    platform: str,
    chat_id: str,
    order_text: str,
    items_to_add: list[RawItem],
    delivery_date: Optional[str] = None,
    creator_user_id: Optional[str] = None,
) -> bool:
    if not items_to_add:
        return False
    new_matched = await catalog_matcher.match_order_async(items_to_add)
    new_draft = {
        "draft_id": str(uuid.uuid4()),
        "status": "DRAFT",
        "raw_text": order_text,
        "delivery_date": delivery_date or "По регламенту",
        "matched_items": [it.model_dump() for it in new_matched],
        "creator_user_id": creator_user_id,
    }
    prefix = fmt_msg(
        platform,
        "🆕 Предыдущий черновик отменен. Новый заказ:\n\n",
        "🆕 <i>Предыдущий черновик отменен. Новый заказ:</i>\n\n",
    )
    await save_and_send_card(session_id, platform, chat_id, new_draft, prefix=prefix)
    return True


async def handle_cancel_command(session_id: str, platform: str, chat_id: str) -> None:
    existing = await redis_client.get_order_draft(session_id)
    if existing and existing.get("active_draft_message_id"):
        await dispatcher.clear_reply_markup(platform, chat_id, existing["active_draft_message_id"])
    await redis_client.clear_order_draft(session_id)
    msg = fmt_msg(
        platform,
        "❌ Заказ отменен. Отправьте новый заказ текстом или голосом.",
        "❌ <b>Заказ отменен.</b> Отправьте новый заказ текстом или голосом.",
    )
    await dispatcher.send(OutboundMessage(platform=platform, chat_id=chat_id, text=msg))


def _is_draft_confirming(draft: Optional[dict[str, Any]]) -> bool:
    return bool(draft and draft.get("status") == "CONFIRMING")


async def _notify_confirming_in_progress(platform: str, chat_id: str) -> None:
    await dispatcher.send(
        OutboundMessage(
            platform=platform,
            chat_id=chat_id,
            text="⏳ <b>Заказ уже отправляется в 1С/Битрикс24, подождите...</b>",
        )
    )


class _SessionBusyError(Exception):
    """Внутреннее исключение при невозможности захватить распределенный лок сессии (fail-closed)."""


@asynccontextmanager
async def _distributed_session_edit_lock(session_id: str, timeout: int = 30) -> AsyncIterator[None]:
    """Сериализует модификации черновика сессии между воркерами через Redis lock (fail-closed)."""
    edit_lock_key = f"sess_edit:{session_id}"
    lock_token = str(uuid.uuid4())
    acquired = False
    for _ in range(15):
        if await redis_client.acquire_lock(edit_lock_key, timeout=timeout, lock_token=lock_token):
            acquired = True
            break
        await asyncio.sleep(0.1)
    if not acquired:
        raise _SessionBusyError(f"Session edit lock busy: {session_id}")
    try:
        yield
    finally:
        await redis_client.release_lock(edit_lock_key, lock_token=lock_token)


async def handle_predict_command(
    session_id: str,
    platform: str,
    chat_id: str,
    platform_user_id: Optional[str] = None,
) -> None:
    existing_draft = await redis_client.get_order_draft(session_id)
    if _is_draft_confirming(existing_draft):
        await _notify_confirming_in_progress(platform, chat_id)
        return
    if existing_draft and existing_draft.get("matched_items"):
        allowed, _ = await verify_draft_ownership(existing_draft, platform, platform_user_id or "", chat_id)
        if not allowed:
            return
    elif settings.REQUIRE_CLIENT_AUTH:
        allowed, _ = await verify_draft_ownership(None, platform, platform_user_id or "", chat_id)
        if not allowed:
            return

    allowed_user_ids = await _resolve_group_history_scope(session_id, platform, platform_user_id)
    if allowed_user_ids is not None:
        ideal_items = await order_predictor.predict_ideal_order(
            session_id, top_k=6, allowed_user_ids=allowed_user_ids
        )
    else:
        ideal_items = await order_predictor.predict_ideal_order(session_id, top_k=6)
    if not ideal_items:
        msg = fmt_msg(
            platform,
            "✨ История заказов пока пуста. Оформите первый заказ, чтобы обучить систему.",
            "✨ <b>История заказов пока пуста.</b> Оформите первый заказ, чтобы обучить систему.",
        )
        await dispatcher.send(OutboundMessage(platform=platform, chat_id=chat_id, text=msg))
        return

    prefix = fmt_msg(
        platform,
        "✨ «Ничего не забыли?» — подборка на основе ваших прошлых закупок:\n\n",
        "✨ <b>«Ничего не забыли?» — подборка на основе ваших прошлых закупок:</b>\n\n",
    )
    draft = {
        "draft_id": str(uuid.uuid4()),
        "revision": 1,
        "status": "DRAFT",
        "raw_text": "[ИИ: Рекомендованный заказ]",
        "delivery_date": "На завтра",
        "matched_items": [it.model_dump() for it in ideal_items],
        "creator_user_id": platform_user_id,
    }
    await save_and_send_card(session_id, platform, chat_id, draft, prefix=prefix)


async def _sync_items_against_live_catalog(
    all_items: list[MatchedItem],
) -> tuple[bool, list[tuple[MatchedItem, float]]]:
    """Синхронизирует черновик с актуальными остатками, стоп-листом и ценами каталога."""
    await catalog_matcher.sync_state_from_redis_if_stale()
    has_catalog = bool(catalog_matcher.catalog)
    cart_changed = False
    insufficient_stock_items: list[tuple[MatchedItem, float]] = []
    sku_total_qty: dict[str, float] = {}
    reported_insufficient_skus: set[str] = set()

    for it in all_items:
        if it.sku_id and not it.is_out_of_stock and it.status != MatchStatus.OUT_OF_STOCK:
            sku_total_qty[it.sku_id] = round(sku_total_qty.get(it.sku_id, 0.0) + max(0.0, it.final_quantity), 3)

    for it in all_items:
        if not it.sku_id:
            continue
        live_sku = catalog_matcher.get_sku_by_id(it.sku_id)
        if has_catalog and live_sku is None:
            if not (it.is_out_of_stock and it.status == MatchStatus.OUT_OF_STOCK):
                it.is_out_of_stock = True
                it.status = MatchStatus.OUT_OF_STOCK
                cart_changed = True
            continue

        if live_sku is not None:
            live_stock = catalog_matcher.get_stock(live_sku)
            total_requested = sku_total_qty.get(it.sku_id, it.final_quantity)
            if live_stock <= 0 or it.sku_id in catalog_matcher._stop_list:
                was_oos = it.is_out_of_stock and it.status == MatchStatus.OUT_OF_STOCK
                it.is_out_of_stock = True
                it.status = MatchStatus.OUT_OF_STOCK
                analog = await catalog_matcher.find_best_analog_async(live_sku, query=it.raw_name)
                if analog and it.suggested_analog_sku != analog.sku_id:
                    it.suggested_analog_sku = analog.sku_id
                    it.suggested_analog_name = analog.name
                    it.suggested_analog_price = analog.price
                    it.suggested_analog_unit = analog.base_unit
                    cart_changed = True
                if not was_oos:
                    cart_changed = True
            elif total_requested > live_stock and it.sku_id not in reported_insufficient_skus:
                reported_insufficient_skus.add(it.sku_id)
                report_item = it.model_copy(update={"final_quantity": total_requested})
                insufficient_stock_items.append((report_item, live_stock))

            safe_live_price = max(0.0, live_sku.price)
            if not math.isclose(it.price, safe_live_price, rel_tol=1e-4):
                it.price = safe_live_price
                it.total_sum = round(it.final_quantity * it.price, 2)
                cart_changed = True
            else:
                expected_sum = round(it.final_quantity * it.price, 2)
                if not math.isclose(it.total_sum, expected_sum, abs_tol=1e-2):
                    it.total_sum = expected_sum
                    cart_changed = True

    return cart_changed, insufficient_stock_items


async def _validate_items_before_submit(
    all_items: list[MatchedItem],
    insufficient_stock_items: list[tuple[MatchedItem, float]],
    platform: str,
    chat_id: str,
) -> Optional[list[MatchedItem]]:
    """Проверяет все бизнес-правила перед отправкой в 1С; при ошибке уведомляет клиента и возвращает None."""

    async def _reject(text: str, *, with_buttons: bool = True) -> None:
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text=text,
                buttons=get_default_buttons(all_items) if with_buttons else [],
            )
        )

    if insufficient_stock_items:
        details = ", ".join(
            f"«{it.catalog_name or it.raw_name}» (запрошено {it.final_quantity:g}, доступно {avail:g} {it.base_unit})"
            for it, avail in insufficient_stock_items
        )
        await _reject(
            f"🚫 <b>Недостаточно товара на складе!</b>\n\n"
            f"Превышен доступный остаток: <b>{html.escape(details)}</b>.\n\n"
            f"<i>Уменьшите количество позиций перед подтверждением заказа.</i>"
        )
        return None

    oos_items = [it for it in all_items if it.status == MatchStatus.OUT_OF_STOCK or it.is_out_of_stock]
    if oos_items:
        names = ", ".join(f"«{it.catalog_name or it.raw_name}»" for it in oos_items)
        await _reject(
            f"🚫 <b>Невозможно подтвердить заказ!</b>\n\n"
            f"Товары отсутствуют на складе: <b>{html.escape(names)}</b>.\n\n"
            f"<i>Выберите предложенную замену (кнопка 🔄) или удалите позицию («удали #{all_items.index(oos_items[0]) + 1}») перед подтверждением.</i>"
        )
        return None

    not_found_items = [it for it in all_items if it.status == MatchStatus.NOT_FOUND or not it.sku_id]
    if not_found_items:
        names = ", ".join(f"«{it.raw_name}»" for it in not_found_items)
        await _reject(
            f"🚫 <b>Невозможно подтвердить заказ!</b>\n\n"
            f"Позиции не найдены в каталоге поставщика: <b>{html.escape(names)}</b>.\n\n"
            f"<i>Удалите ненайденные позиции («удали #{all_items.index(not_found_items[0]) + 1}») или уточните их названия.</i>"
        )
        return None

    review_items = [
        it for it in all_items
        if it.status == MatchStatus.NEEDS_REVIEW
        or (it.recalculation_hint and "неизвестная тара" in it.recalculation_hint)
    ]
    if review_items:
        names = ", ".join(f"«{it.catalog_name or it.raw_name}» ({it.raw_quantity:g} {it.raw_unit})" for it in review_items)
        await _reject(
            f"⚠️ <b>Внимание: тара требует уточнения!</b>\n\n"
            f"Не удалось пересчитать единицы измерения: <b>{html.escape(names)}</b>.\n\n"
            f"<i>Уточните количество в базовых единицах (например: «измени #{all_items.index(review_items[0]) + 1} на 10 кг») перед отправкой.</i>"
        )
        return None

    valid_items = [it for it in all_items if it.sku_id]
    if not valid_items:
        await _reject("⚠️ В заказе нет распознанных позиций для создания накладной в 1С.", with_buttons=False)
        return None

    zero_price_items = [it for it in valid_items if it.price <= 0 or math.isnan(it.price) or math.isinf(it.price)]
    if zero_price_items:
        names = ", ".join(f"«{it.catalog_name or it.raw_name}»" for it in zero_price_items)
        await _reject(
            f"🚫 <b>Невозможно подтвердить заказ!</b>\n\n"
            f"Для позиций не установлена цена в 1С: <b>{html.escape(names)}</b>.\n\n"
            f"<i>Удалите позиции без цены («удали #{all_items.index(zero_price_items[0]) + 1}») или обратитесь к менеджеру.</i>"
        )
        return None

    invalid_qty_items = [
        it for it in valid_items
        if it.final_quantity < MIN_ORDER_QUANTITY
        or it.final_quantity > MAX_ORDER_QUANTITY
        or math.isnan(it.final_quantity)
        or math.isinf(it.final_quantity)
    ]
    if invalid_qty_items:
        names = ", ".join(f"«{it.catalog_name or it.raw_name}»" for it in invalid_qty_items)
        await _reject(
            f"🚫 <b>Невозможно подтвердить заказ!</b>\n\n"
            f"Некорректное количество товаров (допустимо от {MIN_ORDER_QUANTITY:g} до {MAX_ORDER_QUANTITY:g}): <b>{html.escape(names)}</b>.\n\n"
            f"<i>Уточните количество позиций перед подтверждением.</i>"
        )
        return None

    zero_sum_items = [
        it for it in valid_items
        if it.total_sum <= 0 or math.isnan(it.total_sum) or math.isinf(it.total_sum)
    ]
    if zero_sum_items:
        names = ", ".join(f"«{it.catalog_name or it.raw_name}»" for it in zero_sum_items)
        await _reject(
            f"🚫 <b>Невозможно подтвердить заказ!</b>\n\n"
            f"Нулевая итоговая сумма по позициям: <b>{html.escape(names)}</b>.\n\n"
            f"<i>Увеличьте количество или удалите позицию («удали #{all_items.index(zero_sum_items[0]) + 1}»).</i>"
        )
        return None

    return valid_items


async def _run_cancel_countdown_tg(
    session_id: str,
    draft_id: str,
    chat_id: str,
    message_id: int,
    base_html: str,
    seconds: int = 60,
) -> None:
    """Интерактивный обратный отсчет окна отмены заказа в Telegram (каждую секунду)."""
    cancel_key = f"cancel_submit:{session_id}:{draft_id}"
    for rem in range(seconds - 1, -1, -1):
        await asyncio.sleep(1)
        flag = await redis_client.get_order_draft(cancel_key)
        if flag and flag.get("cancelled"):
            return
        if rem > 0:
            await dispatcher.edit_telegram_message(
                chat_id=chat_id,
                message_id=message_id,
                text=f"{base_html}\n\n⏱ <i>Окно отмены: {rem} сек.</i>",
                buttons=[[OutboundButton(text=f"❌ Отменить отправку ({rem}с)", payload=f"copilot:cancel_submit:{draft_id}")]],
            )
        else:
            await dispatcher.edit_telegram_message(
                chat_id=chat_id,
                message_id=message_id,
                text=f"{base_html}\n\n🔒 <i>Время отмены истекло, заявка передана в работу.</i>",
                buttons=None,
            )


async def execute_order_confirmation(
    session_id: str,
    platform: str,
    chat_id: str,
    platform_user_id: str,
) -> None:
    """
    Атомарная отправка заказа в 1С и Битрикс24 с защитой от повторных нажатий (Distributed Lock)
    и блокировкой при наличии нераспознанных позиций / товаров не на складе.
    """
    confirm_lock_ttl = max(
        settings.LOCK_TIMEOUT_SEC,
        int(settings.ONEC_TIMEOUT_SEC + settings.BITRIX_TIMEOUT_SEC + 30),
    )
    lock_token = str(uuid.uuid4())
    if not await redis_client.acquire_lock(session_id, timeout=confirm_lock_ttl, lock_token=lock_token):
        await _notify_confirming_in_progress(platform, chat_id)
        return

    try:
        draft = await redis_client.get_order_draft(session_id)
        if not draft or not draft.get("matched_items"):
            await dispatcher.send(
                OutboundMessage(
                    platform=platform,
                    chat_id=chat_id,
                    text="⚠️ <b>Корзина пуста или устарела.</b> Отправьте состав заказа заново.",
                )
            )
            return

        if _is_draft_confirming(draft):
            await _notify_confirming_in_progress(platform, chat_id)
            return

        allowed, client_1c_id = await verify_draft_ownership(draft, platform, platform_user_id, chat_id)
        if not allowed:
            return

        all_items = [MatchedItem.model_validate(it) for it in draft["matched_items"]]
        cart_changed, insufficient_stock_items = await _sync_items_against_live_catalog(all_items)
        if cart_changed:
            draft["matched_items"] = [it.model_dump() for it in all_items]
            _bump_draft_revision(draft)
            await save_and_send_card(
                session_id,
                platform,
                chat_id,
                draft,
                prefix=fmt_msg(
                    platform,
                    "⚠️ Цены или остатки обновились! Проверьте актуальную сумму и подтвердите заказ повторно.\n\n",
                    "⚠️ <b>Цены или остатки обновились!</b> Пожалуйста, проверьте актуальную сумму и подтвердите заказ повторно.\n\n",
                ),
            )
            return

        valid_items = await _validate_items_before_submit(all_items, insufficient_stock_items, platform, chat_id)
        if valid_items is None:
            return

        draft_id = str(draft.get("draft_id") or uuid.uuid4())
        draft["draft_id"] = draft_id
        draft["status"] = "CONFIRMING"
        if draft.get("active_draft_message_id"):
            await dispatcher.clear_reply_markup(platform, chat_id, draft["active_draft_message_id"])
        await redis_client.set_order_draft(session_id, draft, ttl=confirm_lock_ttl)

        delivery_date, raw_text = draft.get("delivery_date"), draft.get("raw_text", "")
        total_amount = round(sum(it.total_sum for it in valid_items), 2)
        is_test_env = (settings.APP_ENV or "").lower().strip() == "test"
        cancel_key = f"cancel_submit:{session_id}:{draft_id}"

        try:
            from app.core.dates import resolve_delivery_date as _resolve_dt

            resolved_dt = _resolve_dt(delivery_date)
            clean_cp = str(client_1c_id or session_id).strip()[:128]
            items_1c_pre = [
                {
                    "sku_id": it.sku_id or "SKU-000",
                    "name": it.catalog_name or it.raw_name,
                    "qty": it.final_quantity,
                    "unit": it.base_unit,
                    "price": it.price,
                }
                for it in valid_items
            ]
            fp = f"sess-{session_id}:{resolved_dt}:{[(i['sku_id'], i['qty']) for i in items_1c_pre]}"
            pre_idem = f"order-{hashlib.sha256(fp.encode()).hexdigest()[:16]}"
            outbox_init_payload = {
                "session_id": session_id,
                "client_id": clean_cp,
                "items": items_1c_pre,
                "delivery_date": resolved_dt,
                "total_amount": total_amount,
                "raw_text": raw_text,
                "completed_docs": [],
                "idempotency_key": pre_idem,
                "platform": platform,
                "chat_id": chat_id,
            }
            dests: tuple[str, ...] = ("1C", "BITRIX24") if settings.BITRIX_WEBHOOK_URL else ("1C",)
            order_record, outbox_entries = await db.save_order_with_outbox(
                session_id=session_id,
                platform=platform,
                platform_user_id=platform_user_id,
                raw_text=raw_text,
                delivery_date=delivery_date,
                items_data=[it.model_dump() for it in valid_items],
                total_amount=total_amount,
                status="Отправка в учетные системы",
                outbox_payload=outbox_init_payload,
                destinations=dests,
                document_number_1c=None,
            )

            if not is_test_env:
                await redis_client.clear_order_draft(cancel_key)
                wait_plain = (
                    "⏳ Отправляю заказ в 1С и Битрикс24 (до 60 сек)...\n"
                    "Нажмите «Отменить отправку», если передумали."
                )
                wait_html = (
                    f"{tg_emoji('⏳', '5386367538735104399')} <b>Отправляю заказ в 1С и Битрикс24 (до 60 сек)...</b>\n"
                    "Одновременно формирую для вас PDF-фактуру. Если нужно прервать — нажмите кнопку ниже."
                )
                await dispatcher.send(
                    OutboundMessage(
                        platform=platform,
                        chat_id=chat_id,
                        text=fmt_msg(platform, wait_plain, wait_html),
                        buttons=[[OutboundButton(text="❌ Отменить отправку (60с)", payload=f"copilot:cancel_submit:{draft_id}")]],
                    )
                )
                if platform == "telegram" and getattr(dispatcher, "last_tg_message_id", None):
                    from app.core.concurrency import spawn_background_task

                    spawn_background_task(
                        _run_cancel_countdown_tg(
                            session_id=session_id,
                            draft_id=draft_id,
                            chat_id=chat_id,
                            message_id=int(dispatcher.last_tg_message_id),
                            base_html=wait_html,
                            seconds=60,
                        )
                    )
                try:
                    pdf_bytes = await asyncio.to_thread(
                        generate_invoice_pdf,
                        valid_items,
                        doc_number=f"DRAFT-{order_record.id}",
                        total_amount=total_amount,
                        delivery_date=delivery_date,
                        client_label=client_1c_id or f"{platform}:{platform_user_id}",
                    )
                    await dispatcher.send_document(
                        platform=platform,
                        chat_id=chat_id,
                        file_bytes=pdf_bytes,
                        filename=f"invoice_{order_record.id}.pdf",
                        caption=f"📄 Предварительная счет-фактура по заказу №{order_record.id} на сумму {total_amount:,.2f} ₽",
                    )
                except Exception as pdf_err:
                    logger.warning("Ошибка генерации/отправки PDF-фактуры: %s", sanitize_error_msg(pdf_err))

            send_coro = integrations_service.send_order(
                session_id=session_id,
                valid_items=valid_items,
                delivery_date=delivery_date,
                raw_text=raw_text,
                order_id=order_record.id,
                platform=platform,
                chat_id=chat_id,
                counterparty_1c_id=client_1c_id,
                precreated_outbox=outbox_entries,
            )

            if is_test_env:
                result = await send_coro
            else:
                send_task = asyncio.create_task(send_coro)
                cancelled_by_user = False
                while not send_task.done():
                    try:
                        await asyncio.wait_for(asyncio.shield(send_task), timeout=1.0)
                        break
                    except asyncio.TimeoutError:
                        cancel_flag = await redis_client.get_order_draft(cancel_key)
                        if cancel_flag and cancel_flag.get("cancelled"):
                            cancelled_by_user = True
                            send_task.cancel()
                            try:
                                await send_task
                            except (asyncio.CancelledError, Exception):
                                pass
                            break

                if cancelled_by_user:
                    await redis_client.clear_order_draft(cancel_key)
                    for ob in outbox_entries:
                        await db.mark_outbox_success(ob.id, lease_token=getattr(ob, "lease_token", None))
                    draft["status"] = "DRAFT"
                    await redis_client.set_order_draft(session_id, draft)
                    try:
                        await db.update_order_doc_number(order_record.id, f"CANCEL-{order_record.id}", "Отменено пользователем")
                    except Exception:
                        pass
                    await dispatcher.send(
                        OutboundMessage(
                            platform=platform,
                            chat_id=chat_id,
                            text=fmt_msg(
                                platform,
                                "❌ Отправка заказа отменена. Корзина сохранена — можете изменить или подтвердить снова.",
                                "❌ <b>Отправка заказа отменена.</b>\nКорзина сохранена — вы можете отредактировать её или подтвердить снова.",
                            ),
                            buttons=get_default_buttons(all_items),
                        )
                    )
                    return

                result = await send_task
        except Exception:
            draft["status"] = "DRAFT"
            try:
                await redis_client.set_order_draft(session_id, draft)
            except Exception:
                pass
            raise

        try:
            await db.update_order_doc_number(order_record.id, result.document_number, result.state)
        except Exception as upd_err:
            logger.warning("Не удалось обновить статус OrderRecord #%s: %s", order_record.id, sanitize_error_msg(upd_err))

        latest_draft = await redis_client.get_order_draft(session_id)
        if not latest_draft or not latest_draft.get("draft_id") or latest_draft.get("draft_id") == draft_id:
            await redis_client.clear_order_draft(session_id)

        delivery_label = delivery_date or "по графику поставок"
        pending_icon = tg_emoji("⏳", settings.TELEGRAM_EMOJI_PENDING_ID)
        amount_icon = tg_emoji("💰", settings.TELEGRAM_EMOJI_AMOUNT_ID)
        delivery_icon = tg_emoji("📅", settings.TELEGRAM_EMOJI_DELIVERY_ID)
        success_icon = tg_emoji("✅", settings.TELEGRAM_EMOJI_SUCCESS_ID)

        if result.is_outbox:
            plain_reply = (
                f"⏳ Заказ {result.document_number} принят и ожидает подтверждения\n\n"
                f"Сумма: {total_amount:,.2f} ₽\n"
                f"Доставка: {delivery_label}\n\n"
                "Мы уже передаём заявку в систему. Как только она будет проведена, статус обновится в разделе «Мои заказы»."
            )
            html_reply = (
                f"{pending_icon} <b>Заказ <code>{html.escape(result.document_number)}</code> принят и ожидает подтверждения</b>\n\n"
                f"{amount_icon} <b>Сумма:</b> {total_amount:,.2f} ₽\n"
                f"{delivery_icon} <b>Доставка:</b> {html.escape(delivery_label)}\n\n"
                "<i>Мы уже передаём заявку в систему. Как только она будет проведена, статус обновится в разделе «Мои заказы».</i>"
            )
        else:
            plain_reply = (
                f"✅ Заказ отправлен в 1С\n\n"
                f"📄 Номер документа: {result.document_number}\n"
                f"💰 Сумма: {total_amount:,.2f} ₽\n"
                f"📅 Дата доставки: {delivery_label}\n\n"
                "Для нового заказа пришлите текст или голосовое."
            )
            html_reply = (
                f"{success_icon} <b>{html.escape(result.state)}</b>\n\n"
                f"📄 <b>Номер документа:</b> <code>{html.escape(result.document_number)}</code>\n"
                f"{amount_icon} <b>Сумма:</b> {total_amount:,.2f} ₽\n"
                f"{delivery_icon} <b>Дата доставки:</b> {html.escape(delivery_label)}\n\n"
                "<i>Чтобы сделать новый заказ, просто пришлите текст или голосовое сообщение.</i>"
            )
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text=fmt_msg(platform, plain_reply, html_reply),
                parse_mode="HTML",
                buttons=[
                    [
                        OutboundButton(text="🔁 Повторить заказ", payload="copilot:predict"),
                    ],
                    [
                        OutboundButton(text="📝 Новый заказ", payload="copilot:new_order"),
                        OutboundButton(text="📋 Мои заказы", payload="copilot:my_orders"),
                    ],
                ],
            )
        )
    finally:
        await redis_client.release_lock(session_id, lock_token=lock_token)


async def try_handle_cart_edit(
    order_text: str,
    session_id: str,
    platform: str,
    chat_id: str,
    draft: dict[str, Any],
    platform_user_id: str = "",
    *,
    on_analog_swap: Callable[..., Awaitable[bool]] = apply_analog_swap,
    on_round_pack: Callable[..., Awaitable[bool]] = apply_round_pack,
    intent_analyzer: Callable[[str, list[str]], Awaitable[CartIntentResult]] = analyze_cart_intent,
    order_extractor: Callable[[str], Awaitable[ExtractedOrder]] = extract_order_from_text,
    order_confirmer: Callable[[str, str, str, str], Awaitable[None]] = execute_order_confirmation,
) -> bool:
    """Интеллектуальная обработка управления корзиной (команды, сленг, YandexGPT)."""
    raw_lower = order_text.strip().lower()
    items = draft.get("matched_items", [])
    if not items:
        return False

    if draft:
        allowed, _ = await verify_draft_ownership(draft, platform, platform_user_id, chat_id)
        if not allowed:
            return True

    if m := _CART_DEL_CMD_RE.match(raw_lower):
        try:
            del_idx = int(m.group(1)) - 1
            if await apply_cart_delete(session_id, platform, chat_id, draft, del_idx):
                return True
        except (ValueError, OverflowError):
            pass

    if m := _CART_UPD_CMD_RE.match(raw_lower):
        idx_str, qty_str, unit_str = m.groups()
        try:
            target_idx = int(idx_str) - 1
            qty_val = float(qty_str.replace(",", "."))
            if await apply_cart_update(session_id, platform, chat_id, draft, target_idx, qty_val, unit_str):
                return True
        except (ValueError, OverflowError):
            pass

    if m := _QUICK_QTY_UNIT_RE.match(raw_lower):
        qty_str, unit_str = m.groups()
        unresolved_idx = next(
            (
                i for i, it in enumerate(items)
                if it.get("unit_incompatible")
                or it.get("quantity_invalid")
                or float(it.get("final_quantity") or 0) <= 0
            ),
            -1,
        )
        if unresolved_idx >= 0:
            try:
                qty_val = float(qty_str.replace(",", "."))
                if await apply_cart_update(session_id, platform, chat_id, draft, unresolved_idx, qty_val, unit_str):
                    return True
            except (ValueError, OverflowError):
                pass

    has_negation = any(neg_re.search(raw_lower) for neg_re in _NEGATION_RES)

    if not has_negation and ((m := _ANALOG_CMD_RE.match(raw_lower)) or _ANALOG_INLINE_RE.search(raw_lower)):
        try:
            idx = int(m.group(1) or m.group(2)) - 1 if m and (m.group(1) or m.group(2)) else -1
            if await on_analog_swap(session_id, platform, chat_id, draft, idx):
                return True
        except (ValueError, OverflowError):
            pass

    if not has_negation and ((m := _ROUND_CMD_RE.match(raw_lower)) or _ROUND_INLINE_RE.search(raw_lower)):
        try:
            idx = int(m.group(1) or m.group(2)) - 1 if m and (m.group(1) or m.group(2)) else -1
            if await on_round_pack(session_id, platform, chat_id, draft, idx):
                return True
        except (ValueError, OverflowError):
            pass

    cart_item_names = [
        f"{(it.get('catalog_name') or 'позиция из каталога') if it.get('sku_id') else 'нераспознанная позиция'} ({it.get('final_quantity', 1):g} {it.get('base_unit', 'шт')})"
        for it in items
    ]
    cart_intent = await intent_analyzer(order_text, cart_item_names)
    action = cart_intent.action

    if action == "remove":
        target = cart_intent.target_item or order_text
        match_idx = find_cart_item_index(target, items)
        if match_idx >= 0:
            extra_to_add = list(cart_intent.items_to_add or [])
            if not extra_to_add:
                add_split = re.search(r"\b(?:и\s+)?(?:давай|добавь|докинь|плюс|вместо\s+него|вместо\s+нее|вместо\s+этого)\s+(.+)$", raw_lower)
                if add_split:
                    extra_to_add = (await order_extractor(add_split.group(1).strip())).items
            if extra_to_add:
                removed_item = items.pop(match_idx)
                removed_name = removed_item.get("catalog_name") or removed_item.get("raw_name") or target
                scope_key = await _resolve_slang_scope(session_id, platform, platform_user_id)
                new_matched = await catalog_matcher.match_order_async(extra_to_add, scope_key=scope_key)
                existing = [MatchedItem.model_validate(it) for it in items]
                merged = merge_items(existing, new_matched)
                draft["matched_items"] = [it.model_dump() for it in merged]
                _bump_draft_revision(draft)
                prefix = fmt_msg(
                    platform,
                    f"🔄 Убрано «{removed_name}» и добавлены новые позиции:\n\n",
                    f"🔄 <i>Убрано «{html.escape(str(removed_name))}» и добавлены новые позиции:</i>\n\n",
                )
                await save_and_send_card(session_id, platform, chat_id, draft, prefix=prefix)
                return True
            return await apply_cart_delete(session_id, platform, chat_id, draft, match_idx, by_name=True)
        prefix = fmt_msg(
            platform,
            f"⚠️ Позиция «{target}» не найдена в текущем заказе.\n\n",
            f"⚠️ <i>Позиция «{html.escape(target)}» не найдена в текущем заказе.</i>\n\n",
        )
        await save_and_send_card(session_id, platform, chat_id, draft, prefix=prefix)
        return True

    if action == "update":
        match_idx = find_cart_item_index(cart_intent.target_item or "", items)
        if match_idx >= 0:
            matched_it = MatchedItem.model_validate(items[match_idx])
            new_qty = cart_intent.new_quantity if cart_intent.new_quantity is not None else matched_it.final_quantity
            if new_qty <= 0:
                return await apply_cart_delete(session_id, platform, chat_id, draft, match_idx, by_name=True)
            unit = cart_intent.new_unit or matched_it.raw_unit or matched_it.base_unit
            return await apply_cart_update(session_id, platform, chat_id, draft, match_idx, new_qty, unit)

    if action == "add":
        items_to_add = cart_intent.items_to_add
        if not items_to_add:
            from app.services.parser_yandex import _fallback_rule_based_parser

            items_to_add = _fallback_rule_based_parser(order_text).items
        if not items_to_add:
            items_to_add = (await order_extractor(order_text)).items
        return await apply_cart_add(session_id, platform, chat_id, draft, items_to_add, cart_intent.delivery_date)

    if action == "confirm":
        if classify_action_text(order_text) == "copilot:confirm":
            await order_confirmer(session_id, platform, chat_id, platform_user_id)
            return True
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text="Подтверждаете отправку заказа в 1С?",
                buttons=[[OutboundButton(text="✅ Да, отправить", payload="copilot:confirm"), OutboundButton(text="❌ Нет", payload="copilot:cancel")]],
            )
        )
        return True

    if action == "cancel":
        if classify_action_text(order_text) == "copilot:cancel":
            await handle_cancel_command(session_id, platform, chat_id)
            return True

    if action == "new_order":
        items_to_add = cart_intent.items_to_add or (await order_extractor(order_text)).items
        return await apply_new_order(
            session_id,
            platform,
            chat_id,
            order_text,
            items_to_add,
            cart_intent.delivery_date,
            creator_user_id=platform_user_id,
        )

    if action == "swap_analog":
        return await on_analog_swap(session_id, platform, chat_id, draft)

    if action == "round_pack":
        return await on_round_pack(session_id, platform, chat_id, draft)

    return False


_LEARN_SLANG_RE = re.compile(
    r"^(?:запомни\s+(?:что\s+)?|обучи\s+)?([а-яА-ЯёЁa-zA-Z0-9\-\s]{2,40}?)\s*(?:=|\bэто\b)\s*([а-яА-ЯёЁa-zA-Z0-9\-\s%.]{2,80})$",
    re.IGNORECASE,
)


async def _resolve_slang_scope(session_id: str, platform: str, platform_user_id: str) -> str:
    """Возвращает локальный ключ области сленга для конкретного дистрибьютора/контрагента."""
    try:
        binding = await db.get_client_binding(platform, platform_user_id) if platform_user_id else None
        if binding:
            if (binding.counterparty_1c_id or "").strip():
                return f"cp:{binding.counterparty_1c_id.strip()}"
            if binding.b24_company_id:
                return f"b24:{binding.b24_company_id}"
    except Exception:
        pass
    return f"sess:{session_id}"


def _parse_callback_index(action: str) -> Optional[int]:
    raw_idx_str = action.split(":")[-1]
    if not raw_idx_str.isdigit() or len(raw_idx_str) > MAX_CALLBACK_IDX_DIGITS:
        return None
    return int(raw_idx_str) - 1


async def _handle_action_callback(
    action: str,
    session_id: str,
    platform: str,
    chat_id: str,
    platform_user_id: str,
    *,
    order_confirmer: Callable[[str, str, str, str], Awaitable[None]],
    analog_swapper: Callable[..., Awaitable[bool]],
    pack_rounder: Callable[..., Awaitable[bool]],
) -> bool:
    """Обрабатывает кнопки/команды действий. Возвращает True, если обработка завершена."""
    if action == "copilot:confirm" or action.startswith("copilot:confirm:"):
        if action.startswith("copilot:confirm:"):
            parts = action.split(":")
            if len(parts) == 4 and parts[3].isdigit():
                expected_prefix, expected_rev = parts[2], int(parts[3])
                draft = await redis_client.get_order_draft(session_id)
                cur_draft_id = str((draft or {}).get("draft_id") or "")
                cur_rev = int((draft or {}).get("revision") or 1)
                if not draft or not draft.get("matched_items") or not cur_draft_id.startswith(expected_prefix) or cur_rev != expected_rev:
                    if draft and draft.get("matched_items"):
                        await save_and_send_card(
                            session_id,
                            platform,
                            chat_id,
                            draft,
                            prefix=fmt_msg(
                                platform,
                                "⚠️ Корзина изменилась, эта кнопка устарела. Проверьте актуальный состав и подтвердите снова.\n\n",
                                "⚠️ <b>Корзина изменилась, эта кнопка устарела.</b> Проверьте актуальный состав и подтвердите снова.\n\n",
                            ),
                        )
                    else:
                        await dispatcher.send(
                            OutboundMessage(
                                platform=platform,
                                chat_id=chat_id,
                                text="⚠️ <b>Корзина пуста или устарела.</b> Отправьте состав заказа заново.",
                            )
                        )
                    return True
        await order_confirmer(session_id, platform, chat_id, platform_user_id)
        return True

    if action == "copilot:cancel":
        draft = await redis_client.get_order_draft(session_id)
        if _is_draft_confirming(draft):
            await _notify_confirming_in_progress(platform, chat_id)
            return True
        if draft:
            allowed, _ = await verify_draft_ownership(draft, platform, platform_user_id, chat_id)
            if not allowed:
                return True
        await handle_cancel_command(session_id, platform, chat_id)
        return True

    if action == "copilot:predict":
        await handle_predict_command(session_id, platform, chat_id, platform_user_id)
        return True

    if action == "copilot:my_orders":
        await handle_my_orders_command(session_id, platform, chat_id, platform_user_id)
        return True

    if action == "copilot:cycle_date":
        draft = await redis_client.get_order_draft(session_id)
        if draft and draft.get("matched_items"):
            base_cycle = ["На завтра", "Послезавтра", "По графику"]
            custom_dt = str(draft.get("custom_delivery_date") or "").strip()
            cycle = ([custom_dt] + [d for d in base_cycle if d.lower() != custom_dt.lower()]) if custom_dt else base_cycle
            cur = str(draft.get("delivery_date") or "На завтра").strip()
            cur_lower = cur.lower()
            idx = next((i for i, d in enumerate(cycle) if d.lower() == cur_lower), -1)
            next_idx = (idx + 1) % len(cycle) if idx >= 0 else 1
            draft["delivery_date"] = cycle[next_idx]
            _bump_draft_revision(draft)
            await save_and_send_card(session_id, platform, chat_id, draft)
        return True

    if action == "copilot:add_missing":
        draft = await redis_client.get_order_draft(session_id)
        if draft and draft.get("matched_items"):
            existing = [MatchedItem.model_validate(it) for it in draft["matched_items"]]
            allowed_user_ids = await _resolve_group_history_scope(session_id, platform, platform_user_id)
            missing = await order_predictor.suggest_missing_items(
                session_id, existing, top_k=3, allowed_user_ids=allowed_user_ids
            )
            if missing:
                merged = merge_items(existing, missing)
                draft["matched_items"] = [it.model_dump() for it in merged]
                _bump_draft_revision(draft)
                prefix = fmt_msg(
                    platform,
                    f"✨ Добавлены регулярные позиции (+{len(missing)}):\n\n",
                    f"✨ <i>Добавлены регулярные позиции (+{len(missing)}):</i>\n\n",
                )
                await save_and_send_card(session_id, platform, chat_id, draft, prefix=prefix)
        return True

    if action.startswith("copilot:accept_unit:"):
        idx = _parse_callback_index(action)
        if idx is not None:
            draft = await redis_client.get_order_draft(session_id)
            if draft and draft.get("matched_items") and 0 <= idx < len(draft["matched_items"]):
                it_dict = draft["matched_items"][idx]
                base_u = str(it_dict.get("base_unit") or "шт")
                qty_val = float(it_dict.get("final_quantity") or 1.0)
                scope_key = await _resolve_slang_scope(session_id, platform, platform_user_id)
                re_matched = await catalog_matcher.match_order_async(
                    [
                        RawItem(
                            raw_name=str(it_dict.get("catalog_name") or it_dict.get("raw_name") or ""),
                            quantity=qty_val,
                            unit=base_u,
                            target_sku_id=it_dict.get("sku_id"),
                        )
                    ],
                    scope_key=scope_key,
                )
                if re_matched:
                    draft["matched_items"][idx] = re_matched[0].model_dump()
                    _bump_draft_revision(draft)
                    await save_and_send_card(session_id, platform, chat_id, draft)
        return True

    if action.startswith("copilot:pick:"):
        parts = action.split(":")
        if len(parts) == 4 and parts[2].isdigit() and parts[3].isdigit():
            item_idx = int(parts[2]) - 1
            cand_idx = int(parts[3])
            draft = await redis_client.get_order_draft(session_id)
            if draft and draft.get("matched_items") and 0 <= item_idx < len(draft["matched_items"]):
                it_dict = draft["matched_items"][item_idx]
                cands = it_dict.get("ambiguous_candidates") or []
                if 0 <= cand_idx < len(cands):
                    chosen_name = str(cands[cand_idx])
                    chosen_sku = next(
                        (s for s in catalog_matcher.catalog if s.name == chosen_name),
                        None,
                    )
                    if chosen_sku:
                        scope_key = await _resolve_slang_scope(session_id, platform, platform_user_id)
                        re_matched = await catalog_matcher.match_order_async(
                            [
                                RawItem(
                                    raw_name=it_dict.get("raw_name") or chosen_name,
                                    quantity=float(it_dict.get("raw_quantity") or it_dict.get("final_quantity") or 1.0),
                                    unit=str(it_dict.get("raw_unit") or chosen_sku.base_unit),
                                    target_sku_id=chosen_sku.sku_id,
                                )
                            ],
                            scope_key=scope_key,
                        )
                        if re_matched:
                            draft["matched_items"][item_idx] = re_matched[0].model_dump()
                            _bump_draft_revision(draft)
                            raw_word = str(it_dict.get("raw_name") or "").strip()
                            if raw_word:
                                await slang_dict.record_pick(
                                    raw_word,
                                    chosen_sku.name,
                                    chosen_sku.sku_id,
                                    distributor_id=DEFAULT_DISTRIBUTOR_ID,
                                    scope_key=scope_key,
                                )
                            prefix = fmt_msg(
                                platform,
                                f"✅ Выбран вариант #{item_idx + 1}: {chosen_sku.name} (запомнил для вас)\n\n",
                                f"✅ <i>Выбран вариант #{item_idx + 1}: <b>{html.escape(chosen_sku.name)}</b> (запомнил для вас)</i>\n\n",
                            )
                            await save_and_send_card(session_id, platform, chat_id, draft, prefix=prefix)
                            return True
        return True

    if action == "copilot:sync":
        await _handle_sync_command(platform, chat_id, platform_user_id)
        return True

    if action == "copilot:new_order":
        plain_tip = (
            "📝 Чтобы составить заказ, просто напишите список товаров текстом или запишите голосовое сообщение (ГС).\n\n"
            "Например: «На завтра: 2 кг томатов, 3 кг огурцов и 5 кг картофеля»"
        )
        html_tip = (
            "📝 <b>Чтобы составить заказ</b>, просто напишите список товаров <b>текстом</b> или запишите <b>голосовое сообщение (ГС)</b>.\n\n"
            "<i>Например: «На завтра: 2 кг томатов, 3 кг огурцов и 5 кг картофеля»</i>"
        )
        await dispatcher.send(
            OutboundMessage(platform=platform, chat_id=chat_id, text=fmt_msg(platform, plain_tip, html_tip))
        )
        return True

    if action.startswith("copilot:del:"):
        try:
            del_idx = _parse_callback_index(action)
            if del_idx is None:
                return True
            draft = await redis_client.get_order_draft(session_id)
            if _is_draft_confirming(draft):
                await _notify_confirming_in_progress(platform, chat_id)
                return True
            if not draft or not draft.get("matched_items"):
                await dispatcher.send(
                    OutboundMessage(
                        platform=platform,
                        chat_id=chat_id,
                        text="⚠️ <i>Корзина пуста или заказ уже оформлен.</i>",
                    )
                )
                return True
            allowed, _ = await verify_draft_ownership(draft, platform, platform_user_id, chat_id)
            if not allowed:
                return True
            if not await apply_cart_delete(session_id, platform, chat_id, draft, del_idx):
                await dispatcher.send(
                    OutboundMessage(
                        platform=platform,
                        chat_id=chat_id,
                        text="ℹ️ <i>Эта позиция уже была удалена ранее.</i>",
                    )
                )
            return True
        except Exception as exc:
            logger.warning("Ошибка обработки copilot:del: %s", sanitize_error_msg(exc))
            return True

    for prefix, handler in (("copilot:analog:", analog_swapper), ("copilot:round:", pack_rounder)):
        if action.startswith(prefix):
            try:
                idx = _parse_callback_index(action)
                if idx is None:
                    return True
                draft = await redis_client.get_order_draft(session_id)
                if _is_draft_confirming(draft):
                    await _notify_confirming_in_progress(platform, chat_id)
                    return True
                if draft and draft.get("matched_items"):
                    allowed, _ = await verify_draft_ownership(draft, platform, platform_user_id, chat_id)
                    if not allowed:
                        return True
                    if await handler(session_id, platform, chat_id, draft, idx):
                        return True
            except Exception as exc:
                logger.warning("Ошибка обработки %s: %s", prefix.rstrip(":"), sanitize_error_msg(exc))
            break

    return False


def _resolve_tg_webapp_url() -> Optional[str]:
    """Возвращает HTTPS URL Telegram Mini App, если задан TELEGRAM_WEBAPP_URL или HTTPS TELEGRAM_WEBHOOK_URL."""
    explicit = (getattr(settings, "TELEGRAM_WEBAPP_URL", "") or "").strip()
    if explicit.startswith("https://"):
        return explicit
    hook = (settings.TELEGRAM_WEBHOOK_URL or "").strip()
    if hook.startswith("https://"):
        parsed = urllib.parse.urlparse(hook)
        if parsed.scheme == "https" and parsed.netloc:
            return f"https://{parsed.netloc}/webapp"
    return None


async def handle_my_orders_command(
    session_id: str,
    platform: str,
    chat_id: str,
    platform_user_id: str,
) -> None:
    """Показывает последние заказы пользователя."""
    allowed_ids = await _resolve_group_history_scope(session_id, platform, platform_user_id)
    orders = await db.get_user_orders_summary(session_id, limit=6, allowed_user_ids=allowed_ids)
    if not orders:
        plain_empty = "📋 У вас пока нет оформленных заказов.\n\nЧтобы составить первый заказ, напишите сообщение или запишите голосовое (ГС)."
        html_empty = "📋 <b>У вас пока нет оформленных заказов.</b>\n\n<i>Чтобы составить первый заказ, просто напишите текст или запишите голосовое (ГС).</i>"
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text=fmt_msg(platform, plain_empty, html_empty),
                buttons=[[OutboundButton(text="📝 Начать заказ", payload="copilot:new_order")]],
            )
        )
        return

    plain_lines = ["📋 Ваши последние заказы:\n"]
    html_lines = ["📋 <b>Ваши последние заказы:</b>\n"]
    for idx, ord_item in enumerate(orders, start=1):
        dt = f" ({ord_item['created_at']})" if ord_item.get("created_at") else ""
        plain_lines.append(
            f"{idx}. № {ord_item['doc']}{dt} — {ord_item['total_amount']:,.2f} ₽\n"
            f"   Статус: {ord_item['status']} | Доставка: {ord_item['delivery_date']}"
        )
        html_lines.append(
            f"<b>{idx}.</b> <code>{html.escape(str(ord_item['doc']))}</code>{html.escape(dt)} — <b>{ord_item['total_amount']:,.2f} ₽</b>\n"
            f"   └ {html.escape(str(ord_item['status']))} | 📅 {html.escape(str(ord_item['delivery_date']))}"
        )

    await dispatcher.send(
        OutboundMessage(
            platform=platform,
            chat_id=chat_id,
            text=fmt_msg(platform, "\n".join(plain_lines), "\n".join(html_lines)),
            buttons=[
                [
                    OutboundButton(text="📝 Новый заказ", payload="copilot:new_order"),
                    OutboundButton(text="✨ Ничего не забыли?", payload="copilot:predict"),
                ]
            ],
        )
    )


async def _handle_start_command(platform: str, chat_id: str) -> None:
    app_title = settings.APP_TITLE
    plain_welcome = (
        f"👨‍🍳 {app_title}\n\n"
        "Чтобы начать составление заказа, просто напишите список товаров текстом или запишите голосовое сообщение (ГС).\n\n"
        "Примеры:\n"
        "• «На завтра: 2 кг томатов, 5 кг огурцов и 3 кг картошки»\n"
        "• Или выберите действие кнопками ниже.\n\n"
        "Команды:\n"
        "• /sync — Синхронизация каталога\n"
        "• /predict — Собрать «Ничего не забыли?»\n"
        "• /orders — Мои заказы\n"
        "• «запомни газява = кола 1л» — обучить бот вашему локальному сленгу"
    )
    html_welcome = (
        f"{tg_emoji('👨‍🍳', '5386367538735104399')} <b>{html.escape(app_title)}</b>\n\n"
        "Чтобы начать составление заказа, просто <b>напишите сообщение текстом</b> или <b>запишите голосовое (ГС)</b>.\n\n"
        "<b>Примеры:</b>\n"
        "• <i>«На завтра: 2 кг томатов, 5 кг огурцов и 3 кг картофеля»</i>\n"
        "• <i>«запомни газява = кола 1л»</i> — бот запомнит ваш локальный сленг для этого поставщика\n\n"
        "<b>Команды (нажмите, чтобы сразу отправить):</b>\n"
        "• /sync — Синхронизация каталога\n"
        "• /predict — Сформировать «Ничего не забыли?»\n"
        "• /orders — Мои заказы"
    )
    buttons: list[list[OutboundButton]] = [
        [
            OutboundButton(text="📝 Начать заказ", payload="copilot:new_order"),
            OutboundButton(text="📋 Мои заказы", payload="copilot:my_orders"),
        ],
        [
            OutboundButton(text="✨ Ничего не забыли?", payload="copilot:predict"),
            OutboundButton(text="🔄 Синхронизация", payload="copilot:sync"),
        ],
    ]

    await dispatcher.send(
        OutboundMessage(
            platform=platform,
            chat_id=chat_id,
            text=fmt_msg(platform, plain_welcome, html_welcome),
            buttons=buttons,
        )
    )


async def _handle_sync_command(platform: str, chat_id: str, platform_user_id: str) -> None:
    is_admin = (
        (settings.APP_ENV or "").lower().strip() == "test"
        or f"{platform}:{platform_user_id}" in settings.ADMIN_USER_IDS
        or (platform_user_id in settings.ADMIN_USER_IDS and platform == "telegram")
    )
    if not is_admin:
        logger.warning(
            "Попытка несанкционированного вызова /sync пользователем %s:%s",
            sanitize_log_value(platform, 32),
            sanitize_log_value(platform_user_id, 64),
        )
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text="⛔ <i>Команда доступна только администраторам системы.</i>",
            )
        )
        return

    cooldown_key = "catalog_sync_cmd_cooldown"
    acquired_cooldown = await redis_client.acquire_lock(cooldown_key, timeout=CATALOG_SYNC_COOLDOWN_SEC)
    if not acquired_cooldown:
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text="⏳ <i>Синхронизация уже запущена или выполнялась менее 30 сек. назад. Подождите...</i>",
            )
        )
        return

    sync_lock_key = "catalog_sync_cooldown"
    sync_lock_token = str(uuid.uuid4())
    if not await redis_client.acquire_lock(sync_lock_key, timeout=CATALOG_SYNC_COOLDOWN_SEC, lock_token=sync_lock_token):
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text="⏳ <i>Синхронизация каталога уже выполняется другим процессом. Подождите...</i>",
            )
        )
        return

    try:
        synced = await sync_catalog_from_bitrix()
        if synced:
            catalog_matcher.reload(synced)
            msg = f"✅ <b>Каталог синхронизирован с Битрикс24!</b>\nЗагружено: <b>{len(synced)} позиций</b>."
        else:
            msg = "⚠️ Каталог пуст или Битрикс24 недоступен. Используется локальный кэш."
    except Exception as exc:
        logger.error("Ошибка при выполнении /sync: %s", sanitize_error_msg(exc))
        msg = "❌ Ошибка синхронизации каталога. Пожалуйста, обратитесь к администратору."
    finally:
        await redis_client.release_lock(sync_lock_key, lock_token=sync_lock_token)
    await dispatcher.send(OutboundMessage(platform=platform, chat_id=chat_id, text=msg))


async def _call_audio_downloader(
    audio_downloader: Callable[..., Awaitable[Optional[bytes]]],
    voice_url: str,
    *,
    allow_max_auth: bool,
) -> Optional[bytes]:
    try:
        params = inspect.signature(audio_downloader).parameters
        if "allow_max_auth" in params:
            return await audio_downloader(voice_url, allow_max_auth=allow_max_auth)
    except (TypeError, ValueError):
        pass
    return await audio_downloader(voice_url)


async def _process_inbound_locked(
    inbound: InboundMessage,
    session_id: str,
    platform: str,
    chat_id: str,
    *,
    tg_file_downloader: Callable[[str], Awaitable[Optional[bytes]]],
    audio_downloader: Callable[[str], Awaitable[Optional[bytes]]],
    cart_edit_handler: Callable[..., Awaitable[bool]],
    order_extractor: Callable[[str], Awaitable[ExtractedOrder]],
    order_confirmer: Callable[[str, str, str, str], Awaitable[None]],
    analog_swapper: Callable[..., Awaitable[bool]],
    pack_rounder: Callable[..., Awaitable[bool]],
) -> None:
    if inbound.text and len(inbound.text) > settings.MAX_TEXT_LENGTH * 2:
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text=f"⚠️ Текст заказа слишком длинный (максимум {settings.MAX_TEXT_LENGTH} символов). Пожалуйста, сократите заказ.",
            )
        )
        return

    raw_callback = (inbound.callback_data or "").strip()
    if raw_callback and len(raw_callback) > MAX_CALLBACK_LENGTH:
        logger.warning(
            "Отклонена аномально длинная callback_data (%d символов) от %s:%s",
            len(raw_callback),
            sanitize_log_value(platform, 32),
            sanitize_log_value(inbound.platform_user_id, 64),
        )
        raw_callback = ""

    action = raw_callback or (classify_action_text(inbound.text) if inbound.text else None)
    if action:
        handled = await _handle_action_callback(
            action,
            session_id,
            platform,
            chat_id,
            inbound.platform_user_id,
            order_confirmer=order_confirmer,
            analog_swapper=analog_swapper,
            pack_rounder=pack_rounder,
        )
        if handled:
            return

    has_voice_payload = bool(inbound.voice_bytes or inbound.voice_file_id or inbound.voice_url)
    if has_voice_payload and (settings.APP_ENV or "").lower().strip() != "test":
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text=fmt_msg(
                    platform,
                    "🎙️ Распознаю голосовое сообщение, подождите...",
                    "🎙️ <i>Распознаю голосовое сообщение, подождите...</i>",
                ),
            )
        )

    voice_bytes = (
        inbound.voice_bytes
        or (await tg_file_downloader(inbound.voice_file_id) if inbound.voice_file_id else None)
        or (
            await _call_audio_downloader(
                audio_downloader,
                inbound.voice_url,
                allow_max_auth=(platform == "max"),
            )
            if inbound.voice_url
            else None
        )
    )
    recognized_text: Optional[str] = None
    if voice_bytes:
        try:
            recognized_text = await transcribe_voice_yandex(voice_bytes)
            if not recognized_text:
                msg = fmt_msg(
                    platform,
                    "🎙 Не удалось разобрать речь в сообщении. Пожалуйста, проговорите заказ четче или напишите текстом.",
                    "🎙 <i>Не удалось разобрать речь в сообщении. Пожалуйста, проговорите заказ четче или напишите текстом.</i>",
                )
                await dispatcher.send(OutboundMessage(platform=platform, chat_id=chat_id, text=msg))
                return
        except Exception as exc:
            logger.error("Сбой распознавания аудио: %s", sanitize_error_msg(exc))
            await dispatcher.send(
                OutboundMessage(
                    platform=platform,
                    chat_id=chat_id,
                    text="❌ Не удалось распознать речь. Попробуйте написать заказ текстом.",
                )
            )
            return

    order_text = _CONTROL_CHARS_RE.sub("", (recognized_text or inbound.text or "").strip().replace("\x00", "")).strip()
    if not order_text:
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text="⚠️ Пожалуйста, отправьте заказ текстом или голосовым сообщением.",
            )
        )
        return

    if len(order_text) > settings.MAX_TEXT_LENGTH:
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text=f"⚠️ Текст заказа слишком длинный (максимум {settings.MAX_TEXT_LENGTH} символов). Пожалуйста, сократите заказ.",
            )
        )
        return

    if order_text in ("/start", "start"):
        await _handle_start_command(platform, chat_id)
        return
    if order_text in ("/sync", "sync"):
        await _handle_sync_command(platform, chat_id, inbound.platform_user_id)
        return
    if order_text in ("/predict", "predict", "✨ Собрать идеальный заказ", "✨ Обычно берёте", "Обычно берёте"):
        await handle_predict_command(session_id, platform, chat_id, inbound.platform_user_id)
        return
    if order_text.lower() in ("/orders", "orders", "мои заказы", "📋 мои заказы"):
        await handle_my_orders_command(session_id, platform, chat_id, inbound.platform_user_id)
        return

    if m_learn := _LEARN_SLANG_RE.match(order_text.strip()):
        slang_raw, canon_raw = m_learn.group(1).strip(), m_learn.group(2).strip()
        if slang_raw and canon_raw and len(slang_raw.split()) <= 3:
            scope_key = await _resolve_slang_scope(session_id, platform, inbound.platform_user_id)
            await slang_dict.learn(
                slang_raw,
                canon_raw,
                distributor_id=DEFAULT_DISTRIBUTOR_ID,
                scope_key=scope_key,
                confirm_count=1,
                is_pinned=True,
            )
            msg_ok = fmt_msg(
                platform,
                f"🧠 Запомнил для вашего поставщика: «{slang_raw}» → «{canon_raw}».\nТеперь можете заказывать этим словом!",
                f"🧠 <b>Запомнил для вашего поставщика:</b> «{html.escape(slang_raw)}» → <b>«{html.escape(canon_raw)}»</b>.\n<i>Теперь можете заказывать этим словом!</i>",
            )
            await dispatcher.send(OutboundMessage(platform=platform, chat_id=chat_id, text=msg_ok))
            return

    draft = await redis_client.get_order_draft(session_id)
    if _is_draft_confirming(draft):
        await _notify_confirming_in_progress(platform, chat_id)
        return

    if draft and draft.get("matched_items"):
        if await cart_edit_handler(order_text, session_id, platform, chat_id, draft, inbound.platform_user_id):
            return

    extracted = await order_extractor(order_text)
    if not extracted.items:
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text="⚠️ Не удалось распознать товарные позиции в сообщении.\nПожалуйста, укажите названия и количества (например: <i>«2 коробки сливок и 5 кг томатов»</i>).",
            )
        )
        return

    scope_key = await _resolve_slang_scope(session_id, platform, inbound.platform_user_id)
    matched_items = await catalog_matcher.match_order_async(extracted.items, scope_key=scope_key)
    allowed_user_ids_pre = await _resolve_group_history_scope(session_id, platform, inbound.platform_user_id)
    matched_items = await order_predictor.detect_volume_anomalies(
        session_id, matched_items, allowed_user_ids=allowed_user_ids_pre
    )

    is_appended = False
    if draft and draft.get("matched_items"):
        allowed, _ = await verify_draft_ownership(draft, platform, inbound.platform_user_id, chat_id)
        if not allowed:
            return
        existing_items = [MatchedItem.model_validate(it) for it in draft["matched_items"]]
        matched_items = merge_items(existing_items, matched_items)
        is_appended = True

    allowed_user_ids = await _resolve_group_history_scope(session_id, platform, inbound.platform_user_id)
    if allowed_user_ids is not None:
        missing_items = await order_predictor.suggest_missing_items(
            session_id, matched_items, top_k=3, allowed_user_ids=allowed_user_ids
        )
    else:
        missing_items = await order_predictor.suggest_missing_items(session_id, matched_items, top_k=3)
    raw_eff_date = (extracted.delivery_date or (draft.get("delivery_date") if draft else None) or "На завтра").strip()
    if raw_eff_date.lower() in ("завтра", "на завтра"):
        eff_delivery_date = "На завтра"
    elif raw_eff_date.lower() in ("послезавтра", "на послезавтра"):
        eff_delivery_date = "Послезавтра"
    else:
        eff_delivery_date = raw_eff_date[0].upper() + raw_eff_date[1:] if raw_eff_date else "На завтра"

    custom_delivery_date = (
        eff_delivery_date
        if eff_delivery_date.lower() not in ("на завтра", "послезавтра", "по графику")
        else (draft.get("custom_delivery_date") if is_appended and draft else None)
    )

    new_draft = {
        "draft_id": (draft.get("draft_id") if is_appended and draft else None) or str(uuid.uuid4()),
        "revision": (int(draft.get("revision") or 1) + 1) if is_appended and draft else 1,
        "status": "DRAFT",
        "raw_text": order_text,
        "delivery_date": eff_delivery_date,
        "custom_delivery_date": custom_delivery_date,
        "matched_items": [it.model_dump() for it in matched_items],
        "recognized_speech": recognized_text,
        "creator_user_id": (draft.get("creator_user_id") if draft else None) or inbound.platform_user_id,
    }
    prefix = (
        fmt_msg(platform, "➕ Добавлено к текущему заказу:\n\n", "➕ <i>Добавлено к текущему заказу:</i>\n\n")
        if is_appended
        else ""
    )
    await save_and_send_card(
        session_id,
        platform,
        chat_id,
        new_draft,
        prefix=prefix,
        missing_hints=missing_items,
    )


async def process_inbound_core_impl(
    inbound: InboundMessage,
    *,
    tg_file_downloader: Callable[[str], Awaitable[Optional[bytes]]] = download_telegram_file,
    audio_downloader: Callable[[str], Awaitable[Optional[bytes]]] = download_audio,
    cart_edit_handler: Callable[..., Awaitable[bool]] = try_handle_cart_edit,
    order_extractor: Callable[[str], Awaitable[ExtractedOrder]] = extract_order_from_text,
    order_confirmer: Callable[[str, str, str, str], Awaitable[None]] = execute_order_confirmation,
    analog_swapper: Callable[..., Awaitable[bool]] = apply_analog_swap,
    pack_rounder: Callable[..., Awaitable[bool]] = apply_round_pack,
) -> None:
    """Внутренняя логика обработки входящих сообщений."""
    session_id, platform, chat_id = inbound.session_id, inbound.platform, inbound.chat_id

    raw_cb_fast = (inbound.callback_data or "").strip()
    if raw_cb_fast.startswith("copilot:cancel_submit:"):
        target_draft_id = raw_cb_fast.split("copilot:cancel_submit:", 1)[1].strip()[:64]
        if target_draft_id:
            await redis_client.set_order_draft(
                f"cancel_submit:{session_id}:{target_draft_id}",
                {"cancelled": True},
                ttl=120,
            )
            cur_draft = await redis_client.get_order_draft(session_id)
            if _is_draft_confirming(cur_draft):
                await dispatcher.send(
                    OutboundMessage(
                        platform=platform,
                        chat_id=chat_id,
                        text=fmt_msg(
                            platform,
                            "⏳ Отменяю отправку заказа...",
                            "⏳ <i>Отменяю отправку заказа...</i>",
                        ),
                    )
                )
            else:
                cancelled_outbox = await db.cancel_pending_outbox_by_session(session_id)
                msg_text = (
                    fmt_msg(
                        platform,
                        "❌ Отправка заказа отменена. Заявка снята с очереди.",
                        "❌ <b>Отправка заказа отменена.</b> Заявка снята с очереди.",
                    )
                    if cancelled_outbox
                    else fmt_msg(
                        platform,
                        "ℹ️ Заказ уже обработан. Проверьте статус в разделе «Мои заказы».",
                        "ℹ️ <i>Заказ уже обработан. Проверьте статус в разделе «Мои заказы».</i>",
                    )
                )
                await dispatcher.send(OutboundMessage(platform=platform, chat_id=chat_id, text=msg_text))
        return

    user_rl_key = f"{platform}:user:{inbound.platform_user_id}"
    user_allowed = await redis_client.check_rate_limit(user_rl_key, max_requests=settings.RATE_LIMIT_PER_MINUTE)
    if not user_allowed:
        if not await is_duplicate_update_async(f"rl_warn:{user_rl_key}"):
            await dispatcher.send(
                OutboundMessage(
                    platform=platform,
                    chat_id=chat_id,
                    text="⏳ <b>Слишком много запросов.</b> Пожалуйста, подождите минуту перед следующим сообщением.",
                )
            )
        return

    if settings.REQUIRE_CLIENT_AUTH and (settings.APP_ENV or "").lower().strip() != "test":
        client = await db.get_client_binding(platform, inbound.platform_user_id)
        if not client:
            if (inbound.text or "").strip().lower() in ("/start", "start"):
                msg = (
                    f"👋 <b>Добро пожаловать в {html.escape(settings.APP_TITLE)}!</b>\n\n"
                    "Ваш аккаунт еще не привязан к договору поставки.\n"
                    f"Ваш личный ID: <code>{html.escape(inbound.platform_user_id)}</code> ({platform}).\n\n"
                    "Передайте этот ID вашему персональному менеджеру для привязки карточки ресторана."
                )
            else:
                msg = (
                    "🔒 <b>Доступ заблокирован</b>\n\n"
                    "Вы не авторизованы как представитель контрагента.\n"
                    f"Передайте менеджеру ваш личный ID: <code>{html.escape(inbound.platform_user_id)}</code> ({platform}) для привязки к ИНН."
                )
            await dispatcher.send(OutboundMessage(platform=platform, chat_id=chat_id, text=msg))
            return

    session_allowed = await redis_client.check_rate_limit(session_id, max_requests=settings.RATE_LIMIT_PER_MINUTE)
    if not session_allowed:
        if not await is_duplicate_update_async(f"rl_warn:{user_rl_key}"):
            await dispatcher.send(
                OutboundMessage(
                    platform=platform,
                    chat_id=chat_id,
                    text="⏳ <b>Слишком много запросов.</b> Пожалуйста, подождите минуту перед следующим сообщением.",
                )
            )
        return

    status_token = None
    try:
        async with session_locks.session_context(session_id), _distributed_session_edit_lock(session_id):
            is_voice = bool(inbound.voice_file_id or inbound.voice_url)
            is_order_text = bool((inbound.text or "").strip()) and not (inbound.text or "").strip().startswith("/")
            if (
                (settings.APP_ENV or "").lower().strip() != "test"
                and platform in ("telegram", "max")
                and not inbound.callback_data
                and (is_voice or is_order_text)
            ):
                wait_text = (
                    "⏳ Слушаю голосовое и сверяю с прайсом..."
                    if is_voice
                    else "⏳ Разбираю заявку..."
                )
                try:
                    if await dispatcher.send(OutboundMessage(platform=platform, chat_id=chat_id, text=wait_text)):
                        mid = (
                            getattr(dispatcher, "last_tg_message_id", None)
                            if platform == "telegram"
                            else getattr(dispatcher, "last_max_message_id", None)
                        )
                        if mid:
                            status_token = _pending_status_msg.set((platform, mid))
                except Exception:
                    pass
            await _process_inbound_locked(
                inbound,
                session_id,
                platform,
                chat_id,
                tg_file_downloader=tg_file_downloader,
                audio_downloader=audio_downloader,
                cart_edit_handler=cart_edit_handler,
                order_extractor=order_extractor,
                order_confirmer=order_confirmer,
                analog_swapper=analog_swapper,
                pack_rounder=pack_rounder,
            )
    except _SessionBusyError:
        logger.warning(
            "Пропущена параллельная обработка сообщения: сессия %s занята",
            sanitize_log_value(session_id, 64),
        )
        await dispatcher.send(
            OutboundMessage(
                platform=platform,
                chat_id=chat_id,
                text="⏳ <b>Предыдущее сообщение еще обрабатывается.</b> Пожалуйста, повторите попытку через пару секунд.",
            )
        )
    finally:
        if status_token is not None:
            _pending_status_msg.reset(status_token)


async def process_inbound_core(inbound: InboundMessage) -> None:
    """Единое ядро обработки входящих сообщений изо всех каналов с глобальным перехватом ошибок."""
    try:
        await process_inbound_core_impl(inbound)
    except Exception as exc:
        logger.error(
            "Критический сбой обработки сообщения (%s:%s): %s",
            sanitize_log_value(inbound.platform, 32),
            sanitize_log_value(inbound.platform_user_id, 64),
            sanitize_error_msg(exc),
        )
        try:
            await dispatcher.send(
                OutboundMessage(
                    platform=inbound.platform,
                    chat_id=inbound.chat_id,
                    text="⚠️ <b>Произошла временная ошибка при обработке заказа.</b> Пожалуйста, повторите попытку.",
                )
            )
        except Exception:
            pass
