import asyncio
import logging
import math
import re
import time
from decimal import Decimal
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
    round_money,
    round_qty,
    to_decimal,
)
from app.core.database import log_unmatched_term
from app.services.slang_dict import DEFAULT_DISTRIBUTOR_ID, slang_dict

logger = logging.getLogger(__name__)

MIN_MATCH_CONFIDENCE = 0.65
RECOGNIZED_CONFIDENCE_FLOOR = 0.78
AMBIGUITY_MARGIN = 3.0
AMBIGUITY_HIGH_CONF_SCORE = 82.0
FUZZY_EARLY_STOP_SCORE = 98.0
ANALOG_MIN_SCORE = 55.0
ANALOG_FIRST_WORD_BONUS = 10.0
ANALOG_MIN_WORD_LEN = 3
DEFAULT_SYNC_TTL_SECONDS = 3600.0

_NON_WORD_RE = re.compile(r"[^\w]")
_WORD_RE = re.compile(r"\w+")
_CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")
_LATIN_RE = re.compile(r"[a-zA-Z]")

_HOMOGLYPH_LAT_TO_CYR = str.maketrans({
    "a": "а", "c": "с", "e": "е", "h": "н", "k": "к",
    "m": "м", "o": "о", "p": "р", "t": "т", "x": "х",
    "y": "у", "b": "в",
})

_BRAND_TRANSLIT_TO_CYR: dict[str, str] = {
    "cremette": "креметте",
    "bonfesto": "бонфесто",
    "mutti": "мутти",
    "petmol": "петмол",
    "alpro": "альпро",
    "farm": "фарм",
    "frites": "фрайтс",
    "heinz": "хайнц",
    "parmalat": "пармалат",
    "barilla": "барилла",
    "callebaut": "каллебаут",
    "monin": "монин",
    "hochland": "хохланд",
    "president": "президент",
    "philadelphia": "филадельфия",
    "kikkoman": "киккоман",
    "valio": "валио",
    "violife": "виолайф",
    "galbani": "гальбани",
    "lactica": "лактика",
    "alpen": "альпен",
    "gold": "голд",
    "cola": "кола",
    "sprite": "спрайт",
    "fanta": "фанта",
    "horeca": "хорека",
}

_LAT_DIGRAPHS: tuple[tuple[str, str], ...] = (
    ("shch", "щ"), ("sch", "щ"), ("zh", "ж"), ("ch", "ч"), ("sh", "ш"),
    ("yu", "ю"), ("ya", "я"), ("yo", "е"), ("kh", "х"), ("ts", "ц"),
    ("ph", "ф"), ("ck", "к"), ("qu", "кв"),
)
_LAT_CHARS = str.maketrans({
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г",
    "h": "х", "i": "и", "j": "дж", "k": "к", "l": "л", "m": "м", "n": "н",
    "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у",
    "v": "в", "w": "в", "x": "кс", "y": "и", "z": "з",
})

_STOP_WORDS: frozenset[str] = frozenset({
    "в", "во", "на", "с", "со", "к", "по", "из", "от", "для", "без", "под", "и", "или", "не",
})

_RU_SUFFIXES: tuple[str, ...] = (
    "иями", "ями", "ами", "ого", "его", "ому", "ему", "ыми", "ими",
    "ов", "ев", "ей", "ой", "ий", "ый", "ая", "яя", "ое", "ее",
    "ые", "ие", "ам", "ям", "ах", "ях", "ом", "ем", "ую", "юю",
    "а", "я", "о", "е", "ы", "и", "у", "ю", "ь",
)


def _translit_latin_token(tok: str) -> str:
    if tok in _BRAND_TRANSLIT_TO_CYR:
        return _BRAND_TRANSLIT_TO_CYR[tok]
    if _CYRILLIC_RE.search(tok) and _LATIN_RE.search(tok):
        return tok.translate(_HOMOGLYPH_LAT_TO_CYR)
    if _LATIN_RE.fullmatch(tok) and len(tok) >= 3:
        res = tok
        for dg, rep in _LAT_DIGRAPHS:
            res = res.replace(dg, rep)
        return res.translate(_LAT_CHARS)
    return tok


def _stem_ru(tok: str) -> str:
    if len(tok) <= 4 or not _CYRILLIC_RE.search(tok):
        return tok
    for suf in _RU_SUFFIXES:
        if tok.endswith(suf) and len(tok) - len(suf) >= 3:
            return tok[: -len(suf)]
    return tok


def normalize_search_text(text: str) -> str:
    """Нормализация текста: lower, ё->е, фикс латинских гомоглифов и транслит брендов."""
    low = text.lower().strip().replace("ё", "е")
    tokens = _WORD_RE.findall(low)
    if not tokens:
        return low
    norm_tokens = [_translit_latin_token(t) for t in tokens]
    return " ".join(norm_tokens)


def extract_search_tokens(norm_text: str) -> frozenset[str]:
    """Извлекает значимые токены (без стоп-слов) для поиска и скоринга."""
    raw_tokens = _WORD_RE.findall(norm_text)
    filtered = [t for t in raw_tokens if t not in _STOP_WORDS]
    return frozenset(filtered or raw_tokens)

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
    "дес": "дес", "десяток": "дес", "десятка": "дес", "десятков": "дес",
    "пак": "пак", "пакет": "пак", "пакета": "пак", "пакетов": "пак",
    "бат": "бат", "батон": "бат", "батона": "бат", "батонов": "бат",
    "коч": "коч", "кочан": "коч", "кочана": "коч", "кочанов": "коч",
    "полторашка": "полторашка", "полторашки": "полторашка", "полторашек": "полторашка",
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
    q_stem = _stem_ru(q_tok)
    if len(q_stem) >= 3:
        for c_tok in c_tokens:
            if _stem_ru(c_tok) == q_stem:
                return 0.95
    if len(q_tok) < 5:
        return 0.0
    q_pref = q_tok[:4]
    for c_tok in c_tokens:
        if len(c_tok) >= 5 and c_tok.startswith(q_pref) and abs(len(q_tok) - len(c_tok)) <= 3:
            min_ratio = 55.0 if (len(q_tok) >= 6 and len(c_tok) >= 6) else 65.0
            if fuzz.ratio(q_tok, c_tok) >= min_ratio:
                return 0.92
    return 0.0


_PARENS_NOISE_RE = re.compile(r"\([^)]*\)")
_TRAILING_PACK_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:кг|г|гр|л|мл|шт)\b", re.IGNORECASE)


def strip_sku_noise(text: str) -> str:
    """Убирает шумовые хвосты в скобках вроде (РФ)/(Азербайджан) и техническую фасовку (1кг, 2кг) для чистого скоринга."""
    cleaned = _PARENS_NOISE_RE.sub(" ", text)
    cleaned = _TRAILING_PACK_RE.sub(" ", cleaned)
    return " ".join(cleaned.split())


_MODIFIER_STEMS: tuple[str, ...] = (
    "квашен",
    "белокочан",
    "пекинск",
    "краснокочан",
    "цветн",
    "броккол",
    "маринован",
    "солен",
    "копчен",
    "вялен",
    "сушен",
    "свеж",
    "заморожен",
    "фри",
    "нарезк",
    "мыт",
    "молод",
    "слайс",
    "филе",
    "фарш",
    "охлажден",
)
_EXCLUSIVE_MODIFIER_GROUPS: tuple[tuple[str, ...], ...] = (
    ("квашен", "цветн", "пекинск", "белокочан", "краснокочан", "броккол", "маринован", "солен"),
    ("квашен", "маринован", "солен", "копчен", "вялен", "сушен", "свеж", "заморожен"),
)
_MODIFIER_MATCH_BONUS = 15.0
_MODIFIER_MISSING_PENALTY = 12.0
_MODIFIER_CONFLICT_PENALTY = 35.0


def _tokens_have_modifier(tokens: frozenset[str], stem: str) -> bool:
    """Проверяет наличие отличительного слова-модификатора среди токенов."""
    if len(stem) <= 3:
        return any(tok == stem for tok in tokens)
    return any(tok.startswith(stem) for tok in tokens)


def _has_modifier_conflict(q_modifiers: list[str], c_tokens: frozenset[str]) -> bool:
    """Проверяет наличие взаимоисключающего кулинарного модификатора/сорта у кандидата."""
    for mod in q_modifiers:
        if _tokens_have_modifier(c_tokens, mod):
            continue
        for group in _EXCLUSIVE_MODIFIER_GROUPS:
            if mod in group:
                for other in group:
                    if other != mod and _tokens_have_modifier(c_tokens, other):
                        return True
    return False


def _calc_modifier_adjustment(
    q_modifiers: list[str],
    c_tokens: frozenset[str],
) -> float:
    """Повышает приоритет кандидатов с совпадающими модификаторами и жёстко штрафует конфликтующие сорта."""
    if not q_modifiers:
        return 0.0
    adj = 0.0
    for mod in q_modifiers:
        if _tokens_have_modifier(c_tokens, mod):
            adj += _MODIFIER_MATCH_BONUS
        else:
            conflict = False
            for group in _EXCLUSIVE_MODIFIER_GROUPS:
                if mod in group:
                    for other in group:
                        if other != mod and _tokens_have_modifier(c_tokens, other):
                            conflict = True
                            break
                if conflict:
                    break
            adj -= _MODIFIER_CONFLICT_PENALTY if conflict else _MODIFIER_MISSING_PENALTY
    return adj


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
    effective_set_score = (
        score_set * q_coverage
        if q_coverage < 0.90
        else max(score_set * 0.95, 93.0 * q_coverage)
    )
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
        self._token_index: dict[str, set[int]] = {}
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
        sku_idx, exact_idx, ambiguous, fuzzy_entries, token_idx, rates_cache = self._build_indexes(self.catalog)
        self._sku_index = sku_idx
        self._exact_alias_index = exact_idx
        self._ambiguous_aliases = ambiguous
        self._fuzzy_entries = fuzzy_entries
        self._token_index = token_idx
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
        dict[str, set[int]],
        dict[str, dict[str, float]],
    ]:
        sku_index: dict[str, CatalogSKU] = {}
        exact_index: dict[str, CatalogSKU] = {}
        ambiguous: set[str] = set()
        fuzzy_entries: list[tuple[CatalogSKU, tuple[tuple[str, frozenset[str]], ...]]] = []
        token_index: dict[str, set[int]] = {}
        rates_cache: dict[str, dict[str, float]] = {}

        for entry_idx, sku in enumerate(items):
            sku_index[sku.sku_id] = sku
            rates_cache[sku.sku_id] = {normalize_unit(k): float(v) for k, v in sku.conversion_rates.items()}

            norm_name = normalize_search_text(sku.name)
            clean_norm_name = normalize_search_text(strip_sku_noise(sku.name))
            if norm_name in exact_index and exact_index[norm_name].sku_id != sku.sku_id:
                ambiguous.add(norm_name)
            else:
                exact_index[norm_name] = sku

            cand_strings = [norm_name]
            if clean_norm_name and clean_norm_name not in cand_strings:
                cand_strings.append(clean_norm_name)
            for alias in sku.aliases:
                norm_alias = normalize_search_text(alias)
                if not norm_alias:
                    continue
                if norm_alias not in cand_strings:
                    cand_strings.append(norm_alias)
                if norm_alias in exact_index and exact_index[norm_alias].sku_id != sku.sku_id:
                    ambiguous.add(norm_alias)
                else:
                    exact_index[norm_alias] = sku

            token_tuples = tuple((c, extract_search_tokens(c)) for c in cand_strings)
            fuzzy_entries.append((sku, token_tuples))

            for _, c_tokens in token_tuples:
                for tok in c_tokens:
                    token_index.setdefault(tok, set()).add(entry_idx)
                    stem = _stem_ru(tok)
                    if stem != tok:
                        token_index.setdefault(stem, set()).add(entry_idx)
                    if len(tok) >= 4:
                        token_index.setdefault(tok[:4], set()).add(entry_idx)

        for amb in ambiguous:
            exact_index.pop(amb, None)

        return sku_index, exact_index, ambiguous, fuzzy_entries, token_index, rates_cache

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

        sku_idx, exact_idx, ambiguous, fuzzy_entries, token_idx, rates_cache = self._build_indexes(new_catalog)

        # Атомарная замена указателей (thread-safe swap)
        self.catalog = new_catalog
        self._sku_index = sku_idx
        self._exact_alias_index = exact_idx
        self._ambiguous_aliases = ambiguous
        self._fuzzy_entries = fuzzy_entries
        self._token_index = token_idx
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

    def _resolve_best_sku(
        self, query: str, target_sku_id: Optional[str]
    ) -> tuple[Optional[CatalogSKU], float, list[str]]:
        if target_sku_id:
            sku = self._sku_index.get(target_sku_id)
            if sku:
                return sku, 100.0, []

        norm_query = normalize_search_text(query)

        if norm_query in self._ambiguous_aliases:
            amb_cands = [
                s for s in self.catalog
                if normalize_search_text(s.name) == norm_query
                or norm_query in [normalize_search_text(a) for a in s.aliases]
            ]
            if len(amb_cands) >= 2:
                return amb_cands[0], 100.0, [s.name for s in amb_cands[:3]]

        exact = self._exact_alias_index.get(norm_query)
        if exact:
            return exact, 100.0, []

        q_tokens = extract_search_tokens(norm_query)
        q_words_ordered = [t for t in _WORD_RE.findall(norm_query) if t not in _STOP_WORDS]
        q_head = q_words_ordered[0] if q_words_ordered else ""
        q_head_stem = _stem_ru(q_head) if q_head else ""
        q_modifiers = [m for m in _MODIFIER_STEMS if _tokens_have_modifier(q_tokens, m)]
        _proc_words = ("вялен", "маринован", "солен", "резан", "соус", "кетчуп", "сок", "паст", "фри", "заморожен")
        query_wants_processed = any(p in norm_query for p in _proc_words)

        # Быстрый пред-отбор кандидатов через инвертированный токен-индекс (1-2 мс)
        cand_indices: set[int] = set()
        for qt in q_tokens:
            if qt in self._token_index:
                cand_indices.update(self._token_index[qt])
            st = _stem_ru(qt)
            if st in self._token_index:
                cand_indices.update(self._token_index[st])
            if len(qt) >= 4 and qt[:4] in self._token_index:
                cand_indices.update(self._token_index[qt[:4]])

        entries_to_scan = (
            [self._fuzzy_entries[i] for i in cand_indices]
            if cand_indices
            else self._fuzzy_entries
        )

        scored: list[tuple[CatalogSKU, float]] = []

        for entry, cand_tuples in entries_to_scan:
            entry_lower = normalize_search_text(entry.name)
            fresh_bonus = 0.0
            if not query_wants_processed and not q_modifiers:
                if "свеж" in entry_lower:
                    fresh_bonus = 1.5
                elif any(p in entry_lower for p in _proc_words):
                    fresh_bonus = -3.0

            entry_words = [t for t in _WORD_RE.findall(entry_lower) if t not in _STOP_WORDS]
            entry_head = entry_words[0] if entry_words else ""
            head_bonus = 0.0
            if q_head and entry_head:
                if entry_head == q_head or (len(q_head_stem) >= 3 and _stem_ru(entry_head) == q_head_stem):
                    head_bonus = 6.0

            entry_best = 0.0
            entry_full_tokens = extract_search_tokens(entry_lower)
            for cand_lower, c_tokens in cand_tuples:
                base_score = _calc_fuzzy_score_tokens(norm_query, q_tokens, cand_lower, c_tokens)
                mod_adj = _calc_modifier_adjustment(q_modifiers, entry_full_tokens | c_tokens)
                if base_score >= 25.0:
                    score = max(0.0, min(99.5, base_score + fresh_bonus + mod_adj + head_bonus))
                else:
                    score = base_score
                if score > entry_best:
                    entry_best = score

            if entry_best > 0.0:
                scored.append((entry, entry_best))

        if not scored:
            return None, 0.0, []

        scored.sort(key=lambda pair: pair[1], reverse=True)
        best_sku, best_score = scored[0]
        ambiguous_names: list[str] = []
        if len(scored) >= 2 and best_score >= (MIN_MATCH_CONFIDENCE * 100.0):
            second_score = scored[1][1]
            lead = best_score - second_score
            if not (best_score >= AMBIGUITY_HIGH_CONF_SCORE and lead >= AMBIGUITY_MARGIN):
                close = [s.name for s, sc in scored[:3] if (best_score - sc) < AMBIGUITY_MARGIN]
                if len(close) >= 2:
                    ambiguous_names = close

        return best_sku, best_score, ambiguous_names

    @staticmethod
    def _convert_quantity_with_factor(
        raw_qty: float,
        factor: float,
        base_unit: str,
        success_hint: Optional[str],
    ) -> tuple[float, bool, Optional[str]]:
        calc_dec = round_qty(to_decimal(raw_qty) * to_decimal(factor))
        calc_qty = float(calc_dec)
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

        preserved_qty = max(MIN_ORDER_QUANTITY, min(MAX_ORDER_QUANTITY, round(raw_qty, 3)))
        return (
            preserved_qty,
            False,
            f"неизвестная тара «{norm_raw_unit}» (сохранено {preserved_qty:g} {norm_raw_unit}) — уточните вес в {base_unit}",
        )

    def _match_single_sync(
        self,
        raw_item: RawItem,
        *,
        distributor_id: str = DEFAULT_DISTRIBUTOR_ID,
        scope_key: Optional[str] = None,
        stale_slang_terms: Optional[list[str]] = None,
    ) -> MatchedItem:
        raw_name = raw_item.raw_name.strip()
        quantity_invalid = False
        try:
            raw_qty = float(raw_item.quantity)
            if raw_qty <= 0 or math.isnan(raw_qty) or math.isinf(raw_qty):
                quantity_invalid = True
                raw_qty = 0.0
            elif raw_qty > MAX_ORDER_QUANTITY:
                raw_qty = MAX_ORDER_QUANTITY
        except (ValueError, TypeError):
            quantity_invalid = True
            raw_qty = 0.0

        norm_raw_unit = normalize_unit(raw_item.unit)
        note = raw_item.note

        if not self.catalog:
            return MatchedItem(
                raw_name=raw_name,
                raw_quantity=raw_qty,
                raw_unit=norm_raw_unit,
                quantity_invalid=quantity_invalid,
                status=MatchStatus.NOT_FOUND,
                note=note,
            )

        self._ensure_indexes()
        search_query = raw_name.lower().strip()
        effective_target_sku = raw_item.target_sku_id
        slang_note: Optional[str] = None
        if not effective_target_sku:
            slang_hit = slang_dict.lookup(raw_name, distributor_id=distributor_id, scope_key=scope_key)
            if slang_hit:
                canon_term, slang_sku_id = slang_hit
                search_query = canon_term.lower().strip()
                if slang_sku_id and self.get_sku_by_id(slang_sku_id) is None:
                    if stale_slang_terms is not None:
                        stale_slang_terms.append(raw_name)
                    slang_sku_id = None
                effective_target_sku = slang_sku_id
                slang_note = f"«{raw_name}» → «{canon_term}»"

        best_sku, best_score, ambiguous_candidates = self._resolve_best_sku(
            search_query, effective_target_sku
        )
        confidence = round(best_score / 100.0, 2)

        if (not best_sku or confidence < MIN_MATCH_CONFIDENCE) and not effective_target_sku:
            fuzzy_slang = slang_dict.fuzzy_lookup(raw_name, distributor_id=distributor_id, scope_key=scope_key)
            if fuzzy_slang:
                canon_term, slang_sku_id = fuzzy_slang
                if slang_sku_id and self.get_sku_by_id(slang_sku_id) is None:
                    slang_sku_id = None
                f_sku, f_score, f_amb = self._resolve_best_sku(
                    canon_term.lower().strip(), slang_sku_id
                )
                if f_sku and round(f_score / 100.0, 2) >= MIN_MATCH_CONFIDENCE:
                    best_sku, best_score, ambiguous_candidates = f_sku, f_score, f_amb
                    confidence = round(best_score / 100.0, 2)
                    slang_note = f"«{raw_name}» ≈ «{canon_term}» (из словаря сленга)"

        if not best_sku or confidence < MIN_MATCH_CONFIDENCE:
            return MatchedItem(
                raw_name=raw_name,
                raw_quantity=raw_qty,
                raw_unit=norm_raw_unit,
                final_quantity=raw_qty,
                base_unit=norm_raw_unit,
                confidence=confidence,
                quantity_invalid=quantity_invalid,
                status=MatchStatus.NOT_FOUND,
                note=note,
            )

        base_unit = normalize_unit(best_sku.base_unit)
        pack_size = getattr(raw_item, "pack_size", None)
        pack_unit = getattr(raw_item, "pack_unit", None)

        if quantity_invalid:
            final_qty = 0.0
            unit_matched = True
            recalc_hint = "некорректное количество (<= 0), требуется уточнение"
        elif pack_size is not None:
            try:
                ps_float = float(pack_size)
            except (ValueError, TypeError):
                ps_float = -1.0
            if ps_float <= 0 or math.isnan(ps_float) or math.isinf(ps_float):
                quantity_invalid = True
                final_qty = 0.0
                unit_matched = True
                recalc_hint = "некорректный размер фасовки (<= 0), требуется уточнение"
            else:
                norm_pack_unit = normalize_unit(pack_unit) if pack_unit else base_unit
                if norm_pack_unit == base_unit:
                    final_qty, unit_matched, recalc_hint = self._convert_quantity_with_factor(
                        raw_qty,
                        ps_float,
                        base_unit,
                        f"из {raw_qty:g} {norm_raw_unit} × {ps_float:g} {base_unit}",
                    )
                elif (norm_pack_unit, base_unit) in PHYSICAL_CONVERSIONS:
                    phys_factor = PHYSICAL_CONVERSIONS[(norm_pack_unit, base_unit)]
                    combined_factor = float(to_decimal(ps_float) * to_decimal(phys_factor))
                    final_qty, unit_matched, recalc_hint = self._convert_quantity_with_factor(
                        raw_qty,
                        combined_factor,
                        base_unit,
                        f"из {raw_qty:g} {norm_raw_unit} × {ps_float:g} {norm_pack_unit}",
                    )
                else:
                    final_qty = raw_qty
                    unit_matched = False
                    recalc_hint = f"несовместимая единица фасовки «{norm_pack_unit}» для базовой «{base_unit}»"
        else:
            final_qty, unit_matched, recalc_hint = self._convert_unit_quantity(
                best_sku, raw_qty, norm_raw_unit, base_unit
            )

        unit_incompatible = not unit_matched
        price_missing = best_sku.price <= 0
        if price_missing and not recalc_hint:
            recalc_hint = "в прайс-листе отсутствует цена, требуется уточнение"

        if quantity_invalid or price_missing:
            total_sum = 0.0
        else:
            total_sum = float(round_money(to_decimal(final_qty) * to_decimal(best_sku.price)))

        suggested_pack_quantity: Optional[float] = None
        pack_warning: Optional[str] = None
        if settings.CHECK_PACK_MULTIPLES and norm_raw_unit == base_unit and not quantity_invalid:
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
        elif ambiguous_candidates:
            status = MatchStatus.AMBIGUOUS
            recalc_hint = f"Найдено несколько похожих товаров: {', '.join(ambiguous_candidates)}"
        elif quantity_invalid or unit_incompatible or price_missing:
            status = MatchStatus.NEEDS_REVIEW
        elif confidence >= min(settings.CONFIDENCE_THRESHOLD, RECOGNIZED_CONFIDENCE_FLOOR):
            status = MatchStatus.RECOGNIZED
        else:
            status = MatchStatus.NEEDS_REVIEW

        if slang_note and not recalc_hint:
            recalc_hint = slang_note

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
            ambiguous_candidates=ambiguous_candidates,
            unit_incompatible=unit_incompatible,
            quantity_invalid=quantity_invalid,
            price_missing=price_missing,
            is_out_of_stock=is_out_of_stock,
            suggested_analog_sku=suggested_analog_sku,
            suggested_analog_name=suggested_analog_name,
            suggested_analog_price=suggested_analog_price,
            suggested_analog_unit=suggested_analog_unit,
        )

    def match_order_sync(
        self,
        raw_items: list[RawItem],
        *,
        distributor_id: str = DEFAULT_DISTRIBUTOR_ID,
        scope_key: Optional[str] = None,
        stale_slang_terms: Optional[list[str]] = None,
    ) -> list[MatchedItem]:
        """Синхронная обработка списка позиций."""
        return [
            self._match_single_sync(
                item,
                distributor_id=distributor_id,
                scope_key=scope_key,
                stale_slang_terms=stale_slang_terms,
            )
            for item in raw_items
        ]

    async def match_order_async(
        self,
        raw_items: list[RawItem],
        *,
        distributor_id: str = DEFAULT_DISTRIBUTOR_ID,
        scope_key: Optional[str] = None,
    ) -> list[MatchedItem]:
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
        await slang_dict.sync_if_stale()

        stale_terms: list[str] = []
        results = await asyncio.to_thread(
            self.match_order_sync,
            raw_items,
            distributor_id=distributor_id,
            scope_key=scope_key,
            stale_slang_terms=stale_terms,
        )

        # Инвалидируем устаревшие target_sku_id, исчезнувшие после /sync
        for stale_term in stale_terms:
            await slang_dict.invalidate_sku(stale_term, distributor_id=distributor_id, scope_key=scope_key)

        # Самообучение словаря сленга (строго в scope клиента, никогда не в глобальный словарь)
        for idx, res in enumerate(results):
            if (
                not raw_items[idx].target_sku_id
                and (
                    res.status == MatchStatus.NOT_FOUND
                    or (res.status == MatchStatus.NEEDS_REVIEW and res.confidence < RECOGNIZED_CONFIDENCE_FLOOR)
                )
            ):
                learned = await slang_dict.auto_learn_slang(
                    raw_items[idx].raw_name,
                    distributor_id=distributor_id,
                    scope_key=scope_key,
                    persist=False,
                )
                if learned:
                    probe_item = raw_items[idx].model_copy(update={"raw_name": learned})
                    rematched = await asyncio.to_thread(
                        self._match_single_sync,
                        probe_item,
                        distributor_id=distributor_id,
                        scope_key=scope_key,
                    )
                    if rematched.status != MatchStatus.NOT_FOUND:
                        results[idx] = rematched.model_copy(update={"raw_name": raw_items[idx].raw_name})
                        if scope_key:
                            await slang_dict.learn(
                                raw_items[idx].raw_name,
                                learned,
                                distributor_id=distributor_id,
                                scope_key=scope_key,
                                confirm_count=0,
                                is_pinned=False,
                            )

        # Логируем оставшиеся NOT_FOUND фразы в unmatched_terms для аналитики пробелов словаря
        for idx, res in enumerate(results):
            if res.status == MatchStatus.NOT_FOUND and raw_items[idx].raw_name.strip():
                await log_unmatched_term(distributor_id, raw_items[idx].raw_name)

        return results


catalog_matcher = CatalogMatcher()
