import asyncio
import logging
import math
import re
import time
from typing import Any, Optional
from weakref import WeakKeyDictionary
from rapidfuzz import fuzz
from app.core.config import settings
from app.core.redis_client import redis_client
from app.core.security import sanitize_error_msg
from app.services.schemas import (
    DEFAULT_STOCK_QUANTITY,
    MAX_ORDER_QUANTITY,
    MIN_ORDER_QUANTITY,
    CatalogSKU,
    MatchStatus,
    MatchedItem,
    RawItem,
    compute_pack_rounding,
)

logger = logging.getLogger(__name__)

MIN_MATCH_CONFIDENCE = 0.65
FUZZY_EARLY_STOP_SCORE = 98.0
ANALOG_MIN_SCORE = 55.0
ANALOG_FIRST_WORD_BONUS = 10.0
ANALOG_MIN_WORD_LEN = 3
DEFAULT_SYNC_TTL_SECONDS = 3600.0

_NON_WORD_RE = re.compile(r"[^\w]")
_WORD_RE = re.compile(r"\w+")

# Словарь нормализации тары и единиц измерения
UNIT_ALIASES: dict[str, str] = {
    "кор": "кор", "коробка": "кор", "коробки": "кор", "коробок": "кор", "к": "кор",
    "ящ": "ящ", "ящик": "ящ", "ящика": "ящ", "ящиков": "ящ",
    "меш": "меш", "мешок": "меш", "мешка": "меш", "мешков": "меш",
    "кг": "кг", "килограмм": "кг", "килограмма": "кг", "килограммов": "кг",
    "г": "г", "гр": "г", "грамм": "г", "грамма": "г", "граммов": "г",
    "мл": "мл", "миллилитр": "мл", "миллилитра": "мл", "миллилитров": "мл",
    "шт": "шт", "штука": "шт", "штуки": "шт", "штук": "шт",
    "л": "л", "литр": "л", "литра": "л", "литров": "л",
    "уп": "уп", "упаковка": "уп", "упаковки": "уп", "упаковок": "уп",
    "пач": "пач", "пачка": "пач", "пачки": "пач", "пачек": "пач",
    "вед": "вед", "ведро": "вед", "ведра": "вед", "ведер": "вед",
    "бут": "бут", "бутылка": "бут", "бутылки": "бут", "бутылок": "бут",
    "лот": "лот", "лоток": "лот", "лотка": "лот", "лотков": "лот",
    "сет": "сет", "сетка": "сет", "сетки": "сет", "сеток": "сет",
}

PHYSICAL_CONVERSIONS: dict[tuple[str, str], float] = {
    ("г", "кг"): 0.001,
    ("кг", "г"): 1000.0,
    ("мл", "л"): 0.001,
    ("л", "мл"): 1000.0,
}

_matcher_bg_tasks: set[asyncio.Task[Any]] = set()


def normalize_unit(unit: str) -> str:
    cleaned = _NON_WORD_RE.sub("", unit.lower().strip())
    return UNIT_ALIASES.get(cleaned, cleaned)


def _spawn_matcher_task(coro: Any) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    _matcher_bg_tasks.add(task)
    task.add_done_callback(_matcher_bg_tasks.discard)
    return task


def _token_matches_morph(q_tok: str, c_tokens: frozenset[str]) -> float:
    """Возвращает вес совпадения токена запроса (1.0 для точного, 0.92 для русской словоформы)."""
    if q_tok in c_tokens:
        return 1.0
    if len(q_tok) < 5:
        return 0.0
    q_pref = q_tok[:4]
    for c_tok in c_tokens:
        if len(c_tok) >= 5 and c_tok.startswith(q_pref) and abs(len(q_tok) - len(c_tok)) <= 3:
            if fuzz.ratio(q_tok, c_tok) >= 65.0:
                return 0.92
    return 0.0


def _calc_fuzzy_score_tokens(
    query_lower: str,
    q_tokens: frozenset[str],
    cand_lower: str,
    c_tokens: frozenset[str],
) -> float:
    if not q_tokens or not c_tokens:
        return 0.0

    score_sort = float(fuzz.token_sort_ratio(query_lower, cand_lower))
    score_set = float(fuzz.token_set_ratio(query_lower, cand_lower))

    matched_weight = sum(_token_matches_morph(qt, c_tokens) for qt in q_tokens)
    q_coverage = min(1.0, matched_weight / len(q_tokens))
    effective_set_score = score_set * q_coverage if q_coverage < 1.0 else max(score_set * 0.95, 93.0 * (matched_weight / len(q_tokens)))
    return min(99.0, max(score_sort, effective_set_score))


class CatalogMatcher:
    """
    Потокобезопасный сопоставитель номенклатуры с автоматическим пересчетом тары.
    Все товары хранятся в оперативной памяти и загружаются напрямую из CRM Битрикс24.
    """

    def __init__(self) -> None:
        self.catalog: list[CatalogSKU] = []
        self._indexed_catalog: Optional[list[CatalogSKU]] = None
        self._indexed_len: int = -1
        self._sku_index: dict[str, CatalogSKU] = {}
        self._exact_alias_index: dict[str, CatalogSKU] = {}
        self._ambiguous_aliases: set[str] = set()
        self._fuzzy_entries: list[tuple[CatalogSKU, tuple[tuple[str, frozenset[str]], ...]]] = []
        self._rates_cache: dict[str, dict[str, float]] = {}
        self._stop_list: set[str] = set()
        self._stock_overrides: dict[str, float] = {}
        self._last_sync_time: float = 0.0
        self.SYNC_TTL_SECONDS: float = DEFAULT_SYNC_TTL_SECONDS
        self._last_redis_state_sync: float = 0.0
        self.STOCK_SYNC_TTL_SECONDS: float = 2.5
        self._redis_sync_in_flight: bool = False
        self._sync_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()

    def _ensure_indexes(self) -> None:
        """Синхронизирует внутренние индексы при прямой подмене или изменении self.catalog."""
        if self._indexed_catalog is self.catalog and self._indexed_len == len(self.catalog):
            return
        sku_idx, exact_idx, ambiguous, fuzzy_entries, rates_cache = self._build_indexes(self.catalog)
        self._sku_index = sku_idx
        self._exact_alias_index = exact_idx
        self._ambiguous_aliases = ambiguous
        self._fuzzy_entries = fuzzy_entries
        self._rates_cache = rates_cache
        self._indexed_catalog = self.catalog
        self._indexed_len = len(self.catalog)

    @staticmethod
    def _build_indexes(
        items: list[CatalogSKU],
    ) -> tuple[
        dict[str, CatalogSKU],
        dict[str, CatalogSKU],
        set[str],
        list[tuple[CatalogSKU, tuple[tuple[str, frozenset[str]], ...]]],
        dict[str, dict[str, float]],
    ]:
        sku_index: dict[str, CatalogSKU] = {}
        exact_index: dict[str, CatalogSKU] = {}
        ambiguous: set[str] = set()
        fuzzy_entries: list[tuple[CatalogSKU, tuple[tuple[str, frozenset[str]], ...]]] = []
        rates_cache: dict[str, dict[str, float]] = {}

        for sku in items:
            sku_index[sku.sku_id] = sku
            rates_cache[sku.sku_id] = {normalize_unit(k): float(v) for k, v in sku.conversion_rates.items()}

            norm_name = sku.name.lower().strip()
            if norm_name in exact_index and exact_index[norm_name].sku_id != sku.sku_id:
                ambiguous.add(norm_name)
            else:
                exact_index[norm_name] = sku

            cand_strings = [norm_name]
            for alias in sku.aliases:
                norm_alias = alias.lower().strip()
                if not norm_alias:
                    continue
                cand_strings.append(norm_alias)
                if norm_alias in exact_index and exact_index[norm_alias].sku_id != sku.sku_id:
                    ambiguous.add(norm_alias)
                else:
                    exact_index[norm_alias] = sku

            token_tuples = tuple((c, frozenset(_WORD_RE.findall(c))) for c in cand_strings)
            fuzzy_entries.append((sku, token_tuples))

        for amb in ambiguous:
            exact_index.pop(amb, None)

        return sku_index, exact_index, ambiguous, fuzzy_entries, rates_cache

    def get_sku_by_id(self, sku_id: str) -> Optional[CatalogSKU]:
        """Поиск SKU по идентификатору за O(1)."""
        self._ensure_indexes()
        return self._sku_index.get(sku_id)

    def is_stale(self) -> bool:
        """Проверяет устаревание кэша каталога в RAM для предотвращения рассинхрона цен."""
        if not self.catalog:
            return True
        return (time.time() - self._last_sync_time) > self.SYNC_TTL_SECONDS

    async def restore_state_from_redis(self) -> None:
        """Восстановление стоп-листа и остатков из Redis при рестарте."""
        try:
            persisted_stop = await redis_client.get_stop_list()
            self._stop_list = set(persisted_stop)
            persisted_stocks = await redis_client.get_stock_overrides()
            self._stock_overrides = dict(persisted_stocks)
            self._last_redis_state_sync = time.time()
            logger.info(
                "Восстановлено из Redis: стоп-лист %d шт., остатки %d шт.",
                len(self._stop_list),
                len(self._stock_overrides),
            )
        except Exception as exc:
            logger.warning("Не удалось восстановить состояние стоп-листа из Redis: %s", sanitize_error_msg(exc))

    async def sync_state_from_redis_if_stale(self) -> None:
        """Легкая периодическая синхронизация стоп-листа и остатков из Redis для мультиворкерного режима."""
        if getattr(redis_client, "_use_fallback", False) or getattr(redis_client, "_redis", None) is None:
            return
        now = time.time()
        if (now - self._last_redis_state_sync) <= self.STOCK_SYNC_TTL_SECONDS or self._redis_sync_in_flight:
            return
        self._redis_sync_in_flight = True
        try:
            persisted_stop = await redis_client.get_stop_list()
            persisted_stocks = await redis_client.get_stock_overrides()
            self._stop_list = set(persisted_stop)
            self._stock_overrides = dict(persisted_stocks)
            self._last_redis_state_sync = time.time()
        except Exception as exc:
            logger.warning("Не удалось синхронизировать стоп-лист из Redis: %s", sanitize_error_msg(exc))
        finally:
            self._redis_sync_in_flight = False

    def mark_out_of_stock(self, sku_id: str) -> None:
        """Помещает товар в оперативный стоп-лист (остаток = 0)."""
        clean_id = str(sku_id).strip()
        self._stop_list.add(clean_id)
        self._last_redis_state_sync = time.time()
        try:
            _spawn_matcher_task(redis_client.add_stop_list_item(clean_id))
        except RuntimeError:
            pass

    def mark_in_stock(self, sku_id: str, quantity: float = DEFAULT_STOCK_QUANTITY) -> None:
        """Снимает товар со стоп-листа и обновляет остаток."""
        clean_id = str(sku_id).strip()
        self._stop_list.discard(clean_id)
        self._stock_overrides[clean_id] = quantity
        self._last_redis_state_sync = time.time()
        try:
            _spawn_matcher_task(redis_client.remove_stop_list_item(clean_id))
            _spawn_matcher_task(redis_client.set_stock_override(clean_id, quantity))
        except RuntimeError:
            pass

    def get_stock(self, sku: CatalogSKU) -> float:
        """Возвращает текущий остаток товара с учетом оперативного стоп-листа 1С."""
        if (
            not getattr(redis_client, "_use_fallback", False)
            and getattr(redis_client, "_redis", None) is not None
            and not self._redis_sync_in_flight
            and (time.time() - self._last_redis_state_sync) > self.STOCK_SYNC_TTL_SECONDS
        ):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                _spawn_matcher_task(self.sync_state_from_redis_if_stale())
        if sku.sku_id in self._stop_list:
            return 0.0
        return self._stock_overrides.get(sku.sku_id, sku.stock_quantity)

    def find_best_analog(self, out_of_stock_sku: CatalogSKU, query: str = "") -> Optional[CatalogSKU]:
        """Ищет ближайший доступный на складе аналог (в той же категории/семействе товаров)."""
        self._ensure_indexes()
        for analog_id in out_of_stock_sku.analogs:
            cand = self._sku_index.get(analog_id)
            if cand and self.get_stock(cand) > 0:
                return cand

        search_query = query.lower().strip() or out_of_stock_sku.name.lower()
        words = [w for w in search_query.split() if len(w) >= ANALOG_MIN_WORD_LEN]
        first_word = words[0] if words else None
        target_unit = normalize_unit(out_of_stock_sku.base_unit)

        best_cand: Optional[CatalogSKU] = None
        best_score = 0.0

        for entry in self.catalog:
            if entry.sku_id == out_of_stock_sku.sku_id:
                continue
            if self.get_stock(entry) <= 0:
                continue
            if normalize_unit(entry.base_unit) != target_unit:
                continue

            cand_name = entry.name.lower()
            score = float(
                max(
                    fuzz.token_set_ratio(search_query, cand_name),
                    fuzz.token_sort_ratio(search_query, cand_name),
                )
            )
            if first_word and first_word in cand_name:
                score += ANALOG_FIRST_WORD_BONUS

            if score > best_score:
                best_score = score
                best_cand = entry

        if best_cand and best_score >= ANALOG_MIN_SCORE:
            return best_cand
        return None

    async def find_best_analog_async(self, out_of_stock_sku: CatalogSKU, query: str = "") -> Optional[CatalogSKU]:
        """Неблокирующий поиск аналога в пуле потоков."""
        return await asyncio.to_thread(self.find_best_analog, out_of_stock_sku, query)

    def reload(self, raw_items: Optional[list[dict[str, Any]]] = None) -> None:
        """Потокобезопасная перезагрузка каталога напрямую из списка товаров Битрикс24 (хранение в RAM)."""
        new_catalog: list[CatalogSKU] = []
        if raw_items is not None:
            for it in raw_items:
                if not isinstance(it, dict):
                    continue
                try:
                    new_catalog.append(CatalogSKU.from_raw(it))
                except (ValueError, TypeError) as exc:
                    logger.warning("Пропущен некорректный элемент каталога: %s", exc)

        sku_idx, exact_idx, ambiguous, fuzzy_entries, rates_cache = self._build_indexes(new_catalog)

        # Атомарная замена указателей (thread-safe swap)
        self.catalog = new_catalog
        self._sku_index = sku_idx
        self._exact_alias_index = exact_idx
        self._ambiguous_aliases = ambiguous
        self._fuzzy_entries = fuzzy_entries
        self._rates_cache = rates_cache
        self._indexed_catalog = new_catalog
        self._indexed_len = len(new_catalog)
        self._last_sync_time = time.time()
        logger.info("Каталог номенклатуры в памяти обновлен: %d товаров из Битрикс24", len(self.catalog))

    def _calc_fuzzy_score(self, query: str, cand: str) -> float:
        """Взвешенный скоринг с защитой от ложных совпадений одного слова."""
        q_lower = query.lower()
        c_lower = cand.lower()
        return _calc_fuzzy_score_tokens(
            q_lower,
            frozenset(_WORD_RE.findall(q_lower)),
            c_lower,
            frozenset(_WORD_RE.findall(c_lower)),
        )

    def _resolve_best_sku(self, query: str, target_sku_id: Optional[str]) -> tuple[Optional[CatalogSKU], float]:
        if target_sku_id:
            sku = self._sku_index.get(target_sku_id)
            if sku:
                return sku, 100.0

        exact = self._exact_alias_index.get(query)
        if exact:
            return exact, 100.0

        q_tokens = frozenset(_WORD_RE.findall(query))
        _proc_words = ("вялен", "маринован", "солен", "резан", "соус", "кетчуп", "сок", "паст")
        query_wants_processed = any(p in query for p in _proc_words)
        best_sku: Optional[CatalogSKU] = None
        best_score = 0.0

        for entry, cand_tuples in self._fuzzy_entries:
            entry_lower = entry.name.lower()
            fresh_bonus = 0.0
            if not query_wants_processed:
                if "свеж" in entry_lower:
                    fresh_bonus = 1.5
                elif any(p in entry_lower for p in _proc_words):
                    fresh_bonus = -3.0

            for cand_lower, c_tokens in cand_tuples:
                base_score = _calc_fuzzy_score_tokens(query, q_tokens, cand_lower, c_tokens)
                score = min(99.5, base_score + fresh_bonus) if base_score >= 70.0 else base_score
                if score > best_score:
                    best_score = score
                    best_sku = entry
                    if best_score >= FUZZY_EARLY_STOP_SCORE and fresh_bonus >= 0.0:
                        return best_sku, best_score

        return best_sku, best_score

    @staticmethod
    def _convert_quantity_with_factor(
        raw_qty: float,
        factor: float,
        base_unit: str,
        success_hint: Optional[str],
    ) -> tuple[float, bool, Optional[str]]:
        calc_qty = round(raw_qty * factor, 3)
        if calc_qty > MAX_ORDER_QUANTITY:
            return (
                MAX_ORDER_QUANTITY,
                False,
                f"превышен лимит 50 000 {base_unit} (запрошено {calc_qty:g})",
            )
        return max(MIN_ORDER_QUANTITY, calc_qty), True, success_hint

    def _convert_unit_quantity(
        self,
        sku: CatalogSKU,
        raw_qty: float,
        norm_raw_unit: str,
        base_unit: str,
    ) -> tuple[float, bool, Optional[str]]:
        rates = self._rates_cache.get(sku.sku_id)
        if rates is None:
            rates = {normalize_unit(k): float(v) for k, v in sku.conversion_rates.items()}

        if norm_raw_unit in rates:
            factor = rates[norm_raw_unit]
            if factor <= 0 or math.isnan(factor) or math.isinf(factor):
                return raw_qty, False, f"некорректный коэффициент тары «{norm_raw_unit}»"
            hint = (
                f"из {raw_qty:g} {norm_raw_unit} × {factor:g}"
                if (norm_raw_unit != base_unit or factor != 1.0)
                else None
            )
            return self._convert_quantity_with_factor(raw_qty, factor, base_unit, hint)

        if (norm_raw_unit, base_unit) in PHYSICAL_CONVERSIONS:
            factor = PHYSICAL_CONVERSIONS[(norm_raw_unit, base_unit)]
            calc_qty = round(raw_qty * factor, 3)
            hint = f"из {raw_qty:g} {norm_raw_unit} пересчитано в {max(MIN_ORDER_QUANTITY, calc_qty):g} {base_unit}"
            return self._convert_quantity_with_factor(raw_qty, factor, base_unit, hint)

        if norm_raw_unit == base_unit:
            clamped_qty = max(MIN_ORDER_QUANTITY, min(MAX_ORDER_QUANTITY, round(raw_qty, 3)))
            return clamped_qty, True, None

        return raw_qty, False, f"неизвестная тара «{norm_raw_unit}», требуется уточнение"

    def _match_single_sync(self, raw_item: RawItem) -> MatchedItem:
        raw_name = raw_item.raw_name.strip()
        try:
            raw_qty = float(raw_item.quantity)
            if raw_qty <= 0 or math.isnan(raw_qty) or math.isinf(raw_qty):
                raw_qty = 1.0
            elif raw_qty > MAX_ORDER_QUANTITY:
                raw_qty = MAX_ORDER_QUANTITY
        except (ValueError, TypeError):
            raw_qty = 1.0

        norm_raw_unit = normalize_unit(raw_item.unit)
        note = raw_item.note

        if not self.catalog:
            return MatchedItem(
                raw_name=raw_name,
                raw_quantity=raw_qty,
                raw_unit=norm_raw_unit,
                status=MatchStatus.NOT_FOUND,
                note=note,
            )

        self._ensure_indexes()
        best_sku, best_score = self._resolve_best_sku(raw_name.lower().strip(), raw_item.target_sku_id)
        confidence = round(best_score / 100.0, 2)

        if not best_sku or confidence < MIN_MATCH_CONFIDENCE:
            return MatchedItem(
                raw_name=raw_name,
                raw_quantity=raw_qty,
                raw_unit=norm_raw_unit,
                final_quantity=raw_qty,
                base_unit=norm_raw_unit,
                confidence=confidence,
                status=MatchStatus.NOT_FOUND,
                note=note,
            )

        base_unit = normalize_unit(best_sku.base_unit)
        final_qty, unit_matched, recalc_hint = self._convert_unit_quantity(best_sku, raw_qty, norm_raw_unit, base_unit)
        total_sum = round(final_qty * best_sku.price, 2)

        suggested_pack_quantity: Optional[float] = None
        pack_warning: Optional[str] = None
        if settings.CHECK_PACK_MULTIPLES and norm_raw_unit == base_unit:
            suggested_pack_quantity, pack_warning = compute_pack_rounding(
                final_qty, best_sku.pack_multiple, base_unit
            )

        is_out_of_stock = False
        suggested_analog_sku: Optional[str] = None
        suggested_analog_name: Optional[str] = None
        suggested_analog_price: Optional[float] = None
        suggested_analog_unit: Optional[str] = None

        stock = self.get_stock(best_sku)
        if settings.SUGGEST_OUT_OF_STOCK_ANALOGS and (stock <= 0 or best_sku.sku_id in self._stop_list):
            is_out_of_stock = True
            status = MatchStatus.OUT_OF_STOCK
            analog = self.find_best_analog(best_sku, query=raw_name)
            if analog:
                suggested_analog_sku = analog.sku_id
                suggested_analog_name = analog.name
                suggested_analog_price = analog.price
                suggested_analog_unit = analog.base_unit
        elif confidence >= settings.CONFIDENCE_THRESHOLD and unit_matched and best_sku.price > 0:
            status = MatchStatus.RECOGNIZED
        else:
            status = MatchStatus.NEEDS_REVIEW

        return MatchedItem(
            raw_name=raw_name,
            raw_quantity=raw_qty,
            raw_unit=norm_raw_unit,
            sku_id=best_sku.sku_id,
            catalog_name=best_sku.name,
            final_quantity=final_qty,
            base_unit=base_unit,
            price=best_sku.price,
            total_sum=total_sum,
            confidence=confidence,
            status=status,
            recalculation_hint=recalc_hint,
            note=note,
            pack_multiple=best_sku.pack_multiple,
            suggested_pack_quantity=suggested_pack_quantity,
            pack_warning=pack_warning,
            is_out_of_stock=is_out_of_stock,
            suggested_analog_sku=suggested_analog_sku,
            suggested_analog_name=suggested_analog_name,
            suggested_analog_price=suggested_analog_price,
            suggested_analog_unit=suggested_analog_unit,
        )

    def match_order_sync(self, raw_items: list[RawItem]) -> list[MatchedItem]:
        """Синхронная обработка списка позиций."""
        return [self._match_single_sync(item) for item in raw_items]

    async def match_order_async(self, raw_items: list[RawItem]) -> list[MatchedItem]:
        """
        Асинхронная неблокирующая обработка.
        Вызывает RapidFuzz строго в отдельном системном потоке через asyncio.to_thread().
        Если каталог еще не загружен — подтягивает его напрямую из Битрикс24 на лету.
        """
        if not self.catalog:
            loop = asyncio.get_running_loop()
            lock = self._sync_locks.setdefault(loop, asyncio.Lock())
            async with lock:
                if not self.catalog:
                    from app.services.bitrix_sync import sync_catalog_from_bitrix

                    try:
                        synced = await sync_catalog_from_bitrix()
                        if synced:
                            self.reload(synced)
                    except Exception as exc:
                        logger.error("Ошибка автозагрузки товаров из 1С: %s", sanitize_error_msg(exc))

        await self.sync_state_from_redis_if_stale()
        return await asyncio.to_thread(self.match_order_sync, raw_items)


catalog_matcher = CatalogMatcher()
