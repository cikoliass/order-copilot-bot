import json
import logging
import re
from dataclasses import dataclass
from typing import Optional
import httpx
from rapidfuzz import fuzz
from app.core.config import settings
from app.core.database import (
    clear_slang_target_sku,
    load_slang_synonyms,
    upsert_slang_synonym,
)
from app.core.http import get_http_client
from app.core.redis_client import redis_client
from app.core.security import sanitize_error_msg

logger = logging.getLogger(__name__)

_WORD_RE = re.compile(r"\w+")
_SLANG_LLM_TIMEOUT_SEC = 8.0
_SLANG_VERSION_REDIS_KEY = "slang_dict:version"
DEFAULT_DISTRIBUTOR_ID = "default"


@dataclass
class SlangEntry:
    canonical_term: str
    target_sku_id: Optional[str] = None
    confirm_count: int = 1
    is_pinned: bool = False
    pending_sku_id: Optional[str] = None
    pending_count: int = 0

DEFAULT_HORECA_SLANG: dict[str, str] = {
    # Напитки и бар
    "газява": "газировка",
    "газик": "газировка",
    "минералка": "вода минеральная",
    "б/г": "вода без газа",
    "с/г": "вода газированная",
    "сиропчик": "сироп",
    "апельсинка": "сок апельсиновый",
    "энергетик": "напиток энергетический",
    "альпрошка": "напиток растительный alpro",
    "кокоска": "молоко кокосовое",
    "миндалька": "молоко миндальное",
    "овсянка молоко": "молоко овсяное",
    # Молочка и сыры
    "креметта": "сыр творожный cremette",
    "креметте": "сыр творожный cremette",
    "творожка": "сыр творожный",
    "моца": "сыр моцарелла",
    "моцик": "сыр моцарелла",
    "моцарелка": "сыр моцарелла",
    "пармик": "сыр пармезан",
    "пармезанчик": "сыр пармезан",
    "чедер": "сыр чеддер",
    "дорблю": "сыр с голубой плесенью",
    "фила": "сыр сливочный филадельфия",
    "сливочки": "сливки 33%",
    "сгуха": "молоко сгущенное",
    "варенка": "молоко сгущенное вареное",
    "сливочное": "масло сливочное",
    "маслице": "масло сливочное",
    "сметанка": "сметана",
    "творожок": "творог",
    "кефирчик": "кефир",
    # Овощи, фрукты и зелень
    "картоха": "картофель",
    "картошка": "картофель",
    "картофан": "картофель",
    "фришка": "картофель фри",
    "синенькие": "баклажаны",
    "помидорки": "томаты",
    "томатики": "томаты",
    "черрики": "томаты черри",
    "чери": "томаты черри",
    "огурчики": "огурцы",
    "корнишоны": "огурцы маринованные",
    "лучок": "лук репчатый",
    "репка": "лук репчатый",
    "петруха": "петрушка",
    "укропчик": "укроп",
    "рукола": "салат руккола",
    "айсберг": "салат айсберг",
    "романо": "салат романо",
    "морковка": "морковь",
    "морква": "морковь",
    "свеколка": "свекла",
    "буряк": "свекла",
    "капустка": "капуста белокочанная",
    "пекинка": "капуста пекинская",
    "цветнуха": "капуста цветная",
    "шампики": "шампиньоны",
    "шампиньончики": "шампиньоны",
    "грибочки": "шампиньоны",
    "болгарский": "перец сладкий",
    "перчик": "перец сладкий",
    "чесночок": "чеснок",
    "авокадик": "авокадо",
    "лимончик": "лимоны",
    "лаймик": "лайм",
    "яблочки": "яблоки",
    "бананчики": "бананы",
    "апельсинки": "апельсины",
    "виноградик": "виноград",
    "клубничка": "клубника",
    "вишенка": "вишня",
    # Мясо, птица, рыба
    "кура": "курица",
    "курочка": "курица",
    "цыпа": "курица",
    "грудка": "филе куриное",
    "филешка": "филе куриное",
    "бедрышки": "бедро куриное",
    "крылышки": "крыло куриное",
    "говяжка": "говядина",
    "свинка": "свинина",
    "бекончик": "бекон",
    "ветчинка": "ветчина",
    "пеперони": "колбаса пепперони",
    "лососик": "лосось филе",
    "креветосы": "креветки тигровые",
    "кальмарчик": "кальмар",
    "унаги": "угорь жареный",
    # Бакалея и соусы
    "майзик": "майонез",
    "мазик": "майонез",
    "маенез": "майонез",
    "кетчупчик": "кетчуп",
    "соевый": "соус соевый",
    "ббк": "соус барбекю",
    "bbq": "соус барбекю",
    "сирача": "соус шрирача",
    "оливка": "масло оливковое",
    "оливковое": "масло оливковое",
    "подсолнечное": "масло подсолнечное",
    "растительное": "масло подсолнечное",
    "фритюр": "масло фритюрное",
    "фритюрное": "масло фритюрное",
    "сахарок": "сахар-песок",
    "мучка": "мука пшеничная",
    "макарохи": "макароны",
    "рисок": "рис",
    "греча": "гречка",
    "булки": "булочки для бургеров",
    "лавашик": "лаваш",
    "нори": "водоросли нори",
    "яички": "яйцо куриное",
    "панировка": "сухари панировочные",
    "панко": "сухари панировочные",
    "каллеты": "шоколад молочный",
}

_SLANG_RESOLVE_PROMPT = """Ты — эксперт по кухонному и ресторанному сленгу HoReCa.
Пользователь написал разговорное/сленговое название продукта или напитка, которого нет в прайсе под таким словом.
Переведи это слово в стандартное литературное название продукта питания на русском языке (1–3 слова, именительный падеж).
Примеры:
- "газява" -> "газировка"
- "картоха" -> "картофель"
- "синенькие" -> "баклажаны"
- "майзик" -> "майонез"
- "мазик" -> "майонез"
- "сгуха" -> "молоко сгущенное"
- "кура" -> "курица"

Верни СТРОГО JSON без markdown: {"canonical": "стандартное название"} или {"canonical": null}, если слово не является продуктом питания/напитком или его смысл невозможно однозначно определить."""


_PHONETIC_MAP = str.maketrans({
    "ё": "е", "о": "а", "я": "а", "ю": "у", "ы": "и", "е": "и",
    "г": "к", "б": "п", "в": "ф", "д": "т", "ж": "ш", "з": "с",
})
_RU_END_RE = re.compile(r"(?:ый|ий|ой|ая|яя|ое|ее|ые|ие|ов|ев|ей|ам|ям|ом|ем|ую|юю|а|я|у|ю|ы|и|о|е|ь)$")


def _norm_key(text: str) -> str:
    return " ".join(text.strip().lower().replace("ё", "е").split())


def _ru_phonetic(text: str) -> str:
    """Фонетическая нормализация русской речи для исправления ослышек ASR (козявый <-> газява)."""
    norm = _norm_key(text)
    tokens = _WORD_RE.findall(norm)
    out: list[str] = []
    for tok in tokens:
        base = _RU_END_RE.sub("", tok) if len(tok) >= 5 else tok
        out.append(base.translate(_PHONETIC_MAP))
    return " ".join(out)


class SlangDictionary:
    """
    Мульти-тенантный самообучающийся серверный словарь кухонного сленга и синонимов.
    Хранит 3 изолированных уровня в RAM:
      1. _client_slang[(distributor_id, scope_key)] — конкретный ресторан/контрагент
      2. _tenant_slang[distributor_id] — общий словарь дистрибьютора
      3. _global_slang — общий отраслевой словарь HoReCa (без target_sku_id)
    Синхронизирует версию кэша между воркерами через Redis (slang_dict:version).
    """

    def __init__(self) -> None:
        self._global_slang: dict[str, SlangEntry] = {}
        self._tenant_slang: dict[str, dict[str, SlangEntry]] = {}
        self._client_slang: dict[tuple[str, str], dict[str, SlangEntry]] = {}
        self._loaded_from_db: bool = False
        self._local_version: int = 0

    def _put_entry(
        self,
        slang_term: str,
        entry: SlangEntry,
        *,
        distributor_id: Optional[str] = None,
        scope_key: Optional[str] = None,
    ) -> None:
        key = _norm_key(slang_term)
        if not key:
            return
        dist = (distributor_id or "").strip() or None
        scope = (scope_key or "").strip() or None
        if dist and scope:
            self._client_slang.setdefault((dist, scope), {})[key] = entry
        elif dist:
            self._tenant_slang.setdefault(dist, {})[key] = entry
        else:
            # Глобальный уровень никогда не хранит target_sku_id
            entry.target_sku_id = None
            self._global_slang[key] = entry

    def _get_entry(
        self,
        slang_term: str,
        *,
        distributor_id: Optional[str] = None,
        scope_key: Optional[str] = None,
    ) -> Optional[SlangEntry]:
        key = _norm_key(slang_term)
        if not key:
            return None
        dist = (distributor_id or "").strip() or None
        scope = (scope_key or "").strip() or None
        if dist and scope:
            return self._client_slang.get((dist, scope), {}).get(key)
        if dist:
            return self._tenant_slang.get(dist, {}).get(key)
        return self._global_slang.get(key)

    async def _get_remote_version(self) -> Optional[int]:
        try:
            client = await redis_client.get_client()
            if client is not None:
                val = await client.get(_SLANG_VERSION_REDIS_KEY)
                if val is not None:
                    return int(val)
        except Exception:
            pass
        return None

    async def _bump_version(self) -> None:
        self._local_version += 1
        try:
            client = await redis_client.get_client()
            if client is not None:
                new_ver = await client.incr(_SLANG_VERSION_REDIS_KEY)
                self._local_version = int(new_ver)
        except Exception:
            pass

    async def sync_if_stale(self) -> None:
        """Сверяет локальную версию кэша с Redis slang_dict:version и при расхождении перечитывает БД."""
        remote_ver = await self._get_remote_version()
        if remote_ver is not None and remote_ver != self._local_version:
            await self.load_from_db(seed_if_empty=False)
            self._local_version = remote_ver

    async def load_from_db(self, *, seed_if_empty: bool = True) -> int:
        """Загружает все уровни словаря из SQLite в партиционированный RAM-кэш."""
        rows = await load_slang_synonyms()
        if not rows and seed_if_empty and (settings.APP_ENV or "").lower().strip() != "test":
            for slang, canon in DEFAULT_HORECA_SLANG.items():
                await upsert_slang_synonym(slang, canon, distributor_id=None, scope_key=None)
            rows = await load_slang_synonyms()
            logger.info("🌱 Серверный словарь сленга был пуст — предзаполнено %d HoReCa-синонимов.", len(rows))

        self._global_slang.clear()
        self._tenant_slang.clear()
        self._client_slang.clear()

        for row in rows:
            entry = SlangEntry(
                canonical_term=row["canonical_term"],
                target_sku_id=row.get("target_sku_id"),
                confirm_count=int(row.get("confirm_count") or 1),
                is_pinned=bool(row.get("is_pinned")),
                pending_sku_id=row.get("pending_sku_id"),
                pending_count=int(row.get("pending_count") or 0),
            )
            self._put_entry(
                row["slang_term"],
                entry,
                distributor_id=row.get("distributor_id"),
                scope_key=row.get("scope_key"),
            )

        self._loaded_from_db = True
        remote_ver = await self._get_remote_version()
        if remote_ver is not None:
            self._local_version = remote_ver
        if rows:
            logger.info(
                "📖 Загружен словарь сленга: %d глобальных, %d дистрибьюторов, %d клиентов.",
                len(self._global_slang),
                len(self._tenant_slang),
                len(self._client_slang),
            )
        return len(rows)

    def lookup(
        self,
        raw_name: str,
        *,
        distributor_id: Optional[str] = DEFAULT_DISTRIBUTOR_ID,
        scope_key: Optional[str] = None,
    ) -> Optional[tuple[str, Optional[str]]]:
        """
        Строгий 4-уровневый точный поиск:
          1. Клиент: _client_slang[(distributor_id, scope_key)]
          2. Дистрибьютор: _tenant_slang[distributor_id]
          3. Глобальный: _global_slang (только canonical_term, target_sku_id всегда None)
          4. Пословная замена токенов в том же приоритете (Клиент -> Дистрибьютор -> Глобальный)
        """
        key = _norm_key(raw_name)
        if not key:
            return None

        dist = (distributor_id or "").strip() or None
        scope = (scope_key or "").strip() or None
        client_map = self._client_slang.get((dist, scope), {}) if (dist and scope) else {}
        tenant_map = self._tenant_slang.get(dist, {}) if dist else {}

        # Уровень 1: Клиент/ресторан
        if key in client_map:
            e = client_map[key]
            return e.canonical_term, e.target_sku_id

        # Уровень 2: Дистрибьютор
        if key in tenant_map:
            e = tenant_map[key]
            return e.canonical_term, e.target_sku_id

        # Уровень 3: Глобальный HoReCa (строго без target_sku_id)
        if key in self._global_slang:
            return self._global_slang[key].canonical_term, None

        # Уровень 4: Пословная замена токенов (Клиент -> Дистрибьютор -> Глобальный)
        tokens = _WORD_RE.findall(key)
        if len(tokens) > 1:
            changed = False
            replaced_tokens: list[str] = []
            for tok in tokens:
                if tok in client_map:
                    replaced_tokens.append(client_map[tok].canonical_term)
                    changed = True
                elif tok in tenant_map:
                    replaced_tokens.append(tenant_map[tok].canonical_term)
                    changed = True
                elif tok in self._global_slang:
                    replaced_tokens.append(self._global_slang[tok].canonical_term)
                    changed = True
                else:
                    replaced_tokens.append(tok)
            if changed:
                return " ".join(replaced_tokens), None

        return None

    def fuzzy_lookup(
        self,
        raw_name: str,
        *,
        min_score: float = 74.0,
        distributor_id: Optional[str] = DEFAULT_DISTRIBUTOR_ID,
        scope_key: Optional[str] = None,
    ) -> Optional[tuple[str, Optional[str]]]:
        """
        Уровень 5: нечёткий и фонетический поиск ИСКЛЮЧИТЕЛЬНО по срезам текущего
        (distributor_id, scope_key), distributor_id и _global_slang (чужие дистрибьюторы не сканируются).
        """
        key = _norm_key(raw_name)
        if not key or len(key) < 4:
            return None

        dist = (distributor_id or "").strip() or None
        scope = (scope_key or "").strip() or None
        q_phon = _ru_phonetic(key)

        slices: list[tuple[dict[str, SlangEntry], float, bool]] = []
        if dist and scope and (dist, scope) in self._client_slang:
            slices.append((self._client_slang[(dist, scope)], 5.0, False))
        if dist and dist in self._tenant_slang:
            slices.append((self._tenant_slang[dist], 3.0, False))
        if self._global_slang:
            slices.append((self._global_slang, 0.0, True))

        best_val: Optional[tuple[str, Optional[str]]] = None
        best_score = 0.0

        for mapping, bonus, is_global in slices:
            for slang_key, entry in mapping.items():
                if len(slang_key) < 4:
                    continue
                s_raw = float(fuzz.ratio(key, slang_key))
                s_phon = float(fuzz.ratio(q_phon, _ru_phonetic(slang_key))) if q_phon else 0.0
                score = max(s_raw, s_phon) + bonus
                if score > best_score:
                    best_score = score
                    best_val = (entry.canonical_term, None if is_global else entry.target_sku_id)

        if best_val and best_score >= min_score:
            return best_val
        return None

    async def learn(
        self,
        slang_term: str,
        canonical_term: str,
        target_sku_id: Optional[str] = None,
        *,
        distributor_id: Optional[str] = DEFAULT_DISTRIBUTOR_ID,
        scope_key: Optional[str] = None,
        confirm_count: int = 1,
        is_pinned: bool = False,
    ) -> None:
        """Запоминает пару сленг -> каноническое название на указанном уровне изоляции."""
        key = _norm_key(slang_term)
        canon = canonical_term.strip()
        if not key or not canon or key == _norm_key(canon):
            return
        dist = (distributor_id or "").strip() or None
        scope = (scope_key or "").strip() or None
        eff_sku = None if dist is None else target_sku_id
        entry = SlangEntry(
            canonical_term=canon,
            target_sku_id=eff_sku,
            confirm_count=int(confirm_count),
            is_pinned=bool(is_pinned),
            pending_sku_id=None,
            pending_count=0,
        )
        self._put_entry(key, entry, distributor_id=dist, scope_key=scope)
        await upsert_slang_synonym(
            key,
            canon,
            target_sku_id=eff_sku,
            distributor_id=dist,
            scope_key=scope,
            confirm_count=entry.confirm_count,
            is_pinned=entry.is_pinned,
            pending_sku_id=None,
            pending_count=0,
        )
        await self._bump_version()
        logger.info("🧠 Словарь сленга выучил (%s/%s): «%s» → «%s»", dist or "global", scope or "-", key, canon)

    async def record_pick(
        self,
        slang_term: str,
        canonical_term: str,
        chosen_sku_id: str,
        *,
        distributor_id: str = DEFAULT_DISTRIBUTOR_ID,
        scope_key: str,
    ) -> bool:
        """
        Запоминает выбор пользователя по кнопке copilot:pick с защитой от случайного мисклика:
        - Нет записи -> создаёт (confirm_count=1, is_pinned=False).
        - Совпадает target_sku_id -> confirm_count += 1, сброс pending.
        - Другой target_sku_id:
            * если is_pinned=False и confirm_count <= 1 -> перезапись сразу.
            * если is_pinned=True или confirm_count >= 2 -> копит pending_sku_id (перезапись при pending_count >= 2).
        Возвращает True, если основной target_sku_id был установлен/обновлён, False если ушёл в pending.
        """
        key = _norm_key(slang_term)
        canon = canonical_term.strip()
        if not key or not canon or key == _norm_key(canon):
            return False

        existing = self._get_entry(key, distributor_id=distributor_id, scope_key=scope_key)
        promoted = True

        if existing is None:
            entry = SlangEntry(
                canonical_term=canon,
                target_sku_id=chosen_sku_id,
                confirm_count=1,
                is_pinned=False,
                pending_sku_id=None,
                pending_count=0,
            )
        elif existing.target_sku_id == chosen_sku_id:
            entry = SlangEntry(
                canonical_term=canon,
                target_sku_id=chosen_sku_id,
                confirm_count=existing.confirm_count + 1,
                is_pinned=existing.is_pinned,
                pending_sku_id=None,
                pending_count=0,
            )
        elif not existing.is_pinned and existing.confirm_count <= 1:
            entry = SlangEntry(
                canonical_term=canon,
                target_sku_id=chosen_sku_id,
                confirm_count=1,
                is_pinned=False,
                pending_sku_id=None,
                pending_count=0,
            )
        else:
            new_pending_count = (existing.pending_count + 1) if existing.pending_sku_id == chosen_sku_id else 1
            if new_pending_count >= 2:
                entry = SlangEntry(
                    canonical_term=canon,
                    target_sku_id=chosen_sku_id,
                    confirm_count=2,
                    is_pinned=False,
                    pending_sku_id=None,
                    pending_count=0,
                )
            else:
                promoted = False
                entry = SlangEntry(
                    canonical_term=existing.canonical_term,
                    target_sku_id=existing.target_sku_id,
                    confirm_count=existing.confirm_count,
                    is_pinned=existing.is_pinned,
                    pending_sku_id=chosen_sku_id,
                    pending_count=new_pending_count,
                )

        self._put_entry(key, entry, distributor_id=distributor_id, scope_key=scope_key)
        await upsert_slang_synonym(
            key,
            entry.canonical_term,
            target_sku_id=entry.target_sku_id,
            distributor_id=distributor_id,
            scope_key=scope_key,
            confirm_count=entry.confirm_count,
            is_pinned=entry.is_pinned,
            pending_sku_id=entry.pending_sku_id,
            pending_count=entry.pending_count,
        )
        await self._bump_version()
        return promoted

    async def invalidate_sku(
        self,
        slang_term: str,
        *,
        distributor_id: Optional[str] = DEFAULT_DISTRIBUTOR_ID,
        scope_key: Optional[str] = None,
    ) -> None:
        """Очищает устаревший target_sku_id в RAM и БД, оставляя canonical_term для текстового поиска."""
        key = _norm_key(slang_term)
        if not key:
            return
        dist = (distributor_id or "").strip() or None
        scope = (scope_key or "").strip() or None

        changed = False
        if dist and scope:
            entry = self._client_slang.get((dist, scope), {}).get(key)
            if entry and entry.target_sku_id is not None:
                entry.target_sku_id = None
                await clear_slang_target_sku(key, distributor_id=dist, scope_key=scope)
                changed = True
        if not changed and dist:
            entry = self._tenant_slang.get(dist, {}).get(key)
            if entry and entry.target_sku_id is not None:
                entry.target_sku_id = None
                await clear_slang_target_sku(key, distributor_id=dist, scope_key=None)
                changed = True
        if changed:
            await self._bump_version()

    async def resolve_unknown_with_llm(self, slang_term: str) -> Optional[str]:
        """Обращается к YandexGPT для расшифровки незнакомого кухонного сленга."""
        if (settings.APP_ENV or "").lower().strip() == "test":
            return None
        api_key = (settings.YANDEX_API_KEY or "").strip()
        folder_id = (settings.YANDEX_FOLDER_ID or "").strip()
        if not api_key or not folder_id:
            return None

        clean = _norm_key(slang_term)
        if not clean or len(clean) < 3 or len(clean) > 64:
            return None

        payload = {
            "modelUri": f"gpt://{folder_id}/{settings.YANDEX_GPT_MODEL}",
            "completionOptions": {"stream": False, "temperature": 0.0, "maxTokens": 60},
            "messages": [
                {"role": "system", "text": _SLANG_RESOLVE_PROMPT},
                {"role": "user", "text": clean},
            ],
        }
        headers = {
            "Authorization": f"Api-Key {api_key}",
            "x-folder-id": folder_id,
            "Content-Type": "application/json",
        }
        try:
            client = get_http_client(timeout=_SLANG_LLM_TIMEOUT_SEC)
            resp = await client.post(
                settings.YANDEX_GPT_URL,
                headers=headers,
                json=payload,
                timeout=_SLANG_LLM_TIMEOUT_SEC,
            )
            if resp.status_code != 200:
                return None
            text = (
                resp.json()
                .get("result", {})
                .get("alternatives", [{}])[0]
                .get("message", {})
                .get("text", "")
                .strip()
            )
            if text.startswith("```"):
                text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
                text = re.sub(r"```$", "", text).strip()
            data = json.loads(text)
            canon = data.get("canonical")
            if isinstance(canon, str):
                canon_clean = canon.strip()
                if canon_clean and _norm_key(canon_clean) != clean:
                    return canon_clean
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            logger.debug("Не удалось расшифровать сленг '%s' через LLM: %s", clean, sanitize_error_msg(exc))
        return None

    async def auto_learn_slang(
        self,
        raw_name: str,
        *,
        distributor_id: str = DEFAULT_DISTRIBUTOR_ID,
        scope_key: Optional[str] = None,
        persist: bool = False,
    ) -> Optional[str]:
        """
        Расшифровывает незнакомый сленг через LLM.
        НИКОГДА не пишет в глобальный словарь (distributor_id=None).
        При persist=True сохраняет строго на уровень (distributor_id, scope_key) с confirm_count=0, is_pinned=False.
        """
        existing = self.lookup(raw_name, distributor_id=distributor_id, scope_key=scope_key)
        if existing:
            return existing[0]
        resolved = await self.resolve_unknown_with_llm(raw_name)
        if resolved and persist and distributor_id and scope_key:
            await self.learn(
                raw_name,
                resolved,
                distributor_id=distributor_id,
                scope_key=scope_key,
                confirm_count=0,
                is_pinned=False,
            )
        return resolved


slang_dict = SlangDictionary()
