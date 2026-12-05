import asyncio
import csv
import logging
import math
import re
from pathlib import Path
from typing import Any, Optional
import httpx
from app.core.config import BASE_DIR, settings
from app.core.database import save_products_cache
from app.core.http import get_http_client
from app.core.security import sanitize_error_msg
from app.services.schemas import DEFAULT_STOCK_QUANTITY

logger = logging.getLogger(__name__)

MAX_BITRIX_PAGES = 200

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_PACK_RATE_RE = re.compile(r"1\s*([а-яА-Яa-zA-Z/]+)\s*=\s*(\d+(?:[.,]\d+)?)")
_PRICE_CLEAN_RE = re.compile(r"[^\d,.]")
_UNIT_KG_RE = re.compile(r"\b(?:кг|килограмм|кило)\b")
_UNIT_L_RE = re.compile(r"\b(?:л|литр)\b")

UNIT_MAP: dict[str, str] = {
    "штука": "шт", "шт": "шт", "упаковка": "уп", "уп": "уп",
    "килограмм": "кг", "кг": "кг", "литр": "л", "л": "л",
    "бутылка": "бут", "бут": "бут", "коробка": "кор", "кор": "кор",
    "ящик": "ящ", "ящ": "ящ", "мешок": "меш", "меш": "меш",
    "ведро": "вед", "вед": "вед", "пачка": "пач", "пач": "пач",
    "лоток": "лот", "ячейка": "яч", "блок": "бл", "пласт": "пл", "сетка": "сет",
    "грамм": "г", "г": "г", "гр": "г", "миллилитр": "мл", "мл": "мл",
}

BITRIX_MEASURE_MAP: dict[str, str] = {
    "1": "м",
    "3": "л",
    "5": "г",
    "7": "кг",
    "9": "шт",
    "6": "м",
    "112": "л",
    "163": "г",
    "166": "кг",
    "796": "шт",
}

HORECA_SYNONYMS: dict[str, list[str]] = {
    "томаты": ["помидоры", "помидор", "томат", "томатов", "помидоров"],
    "помидоры": ["томаты", "помидор", "томат", "томатов", "помидоров"],
    "огурцы": ["огурец", "огурцов", "огурчики"],
    "баклажаны": ["синенькие", "баклажан"],
    "картофель": ["картошка", "картоха"],
    "картошка": ["картофель"],
    "лук репчатый": ["лук", "лучок"],
    "шампиньоны": ["грибы"],
    "курица": ["цыпленок", "куриное", "кур"],
    "филе куриное": ["грудка куриная", "филе цыпленка"],
    "масло сливочное": ["сливочное масло"],
    "масло подсолнечное": ["подсолнечное масло", "масло растительное", "растительное масло"],
}


def _parse_description_meta(name: str, desc_html: str, base_unit: str = "шт") -> tuple[list[str], dict[str, float]]:
    """Извлекает синонимы и реальные коэффициенты фасовки из описания товара."""
    text = _HTML_TAG_RE.sub("\n", desc_html or "")
    aliases: list[str] = []
    norm_base = UNIT_MAP.get(base_unit.lower().strip(), base_unit.lower().strip())
    conversions: dict[str, float] = {norm_base: 1.0}

    for line in text.splitlines():
        line_clean = line.strip()
        line_lower = line_clean.lower()
        if line_lower.startswith("синонимы"):
            parts = line_clean.split(":", 1)[-1].split(",")
            aliases.extend(p.strip().lower() for p in parts if p.strip())
        elif line_lower.startswith("фасовка"):
            for unit_raw, val_str in _PACK_RATE_RE.findall(line_clean):
                try:
                    val = float(val_str.replace(",", "."))
                    if val <= 0 or math.isnan(val) or math.isinf(val):
                        continue
                except (ValueError, TypeError):
                    continue
                for sub_u in unit_raw.lower().split("/"):
                    short_u = UNIT_MAP.get(sub_u.strip(), sub_u.strip()[:3])
                    conversions[short_u] = val

    name_lower = name.lower().strip()
    if name_lower not in aliases:
        aliases.append(name_lower)

    # Обогащаем только полными кулинарными синонимами из словаря, не вешая общие овощные синонимы на соусы/консервацию
    _PROCESSED_MARKERS = ("вялен", "маринован", "резан", "собственном соку", "соус", "кетчуп", "сок", "паста")
    is_processed = any(m in name_lower for m in _PROCESSED_MARKERS)
    for term, syns in HORECA_SYNONYMS.items():
        if term in name_lower and not (is_processed and term in ("томаты", "помидоры", "огурцы")):
            for syn in syns:
                if syn not in aliases:
                    aliases.append(syn)

    return aliases, conversions


def load_base_csv(csv_path: str = "base.csv") -> list[dict[str, Any]]:
    """
    Загружает эталонный каталог номенклатуры 1С из файла base.csv (500 позиций).
    Гарантирует, что бот знает всю номенклатуру 1С и не придумывает товары.
    """
    candidates = [
        Path(csv_path),
        Path("base.csv"),
        BASE_DIR / "base.csv",
    ]
    target_path = next((p for p in candidates if p.exists()), None)
    if not target_path:
        logger.warning("Файл номенклатуры 1С base.csv не найден ни по одному из стандартных путей.")
        return []

    raw_lines: Optional[list[str]] = None
    for enc in ("cp1251", "utf-8", "utf-8-sig"):
        try:
            with open(target_path, "r", encoding=enc) as file:
                raw_lines = file.readlines()
            break
        except (UnicodeDecodeError, OSError):
            continue

    if not raw_lines:
        logger.warning("Не удалось прочитать содержимое base.csv.")
        return []

    reader = csv.reader(raw_lines, delimiter=";")
    next(reader, None)

    items: list[dict[str, Any]] = []
    for idx, row in enumerate(reader, 1):
        if len(row) < 3:
            continue
        raw_name = row[0].strip()
        raw_unit = row[1].strip().lower()
        raw_price = row[2].strip()

        base_unit = UNIT_MAP.get(raw_unit, "шт")
        if "кг" in raw_name.lower() and base_unit == "шт":
            base_unit = "кг"

        clean_price = _PRICE_CLEAN_RE.sub("", raw_price).replace(",", ".")
        try:
            price = float(clean_price)
        except ValueError:
            price = 0.0

        aliases, conversions = _parse_description_meta(raw_name, "", base_unit=base_unit)
        sku_code = f"1C-{idx:04d}"

        items.append({
            "sku_id": sku_code,
            "sku": sku_code,
            "name": raw_name,
            "catalog_name": raw_name,
            "price": price,
            "base_unit": base_unit,
            "aliases": aliases,
            "conversion_rates": conversions,
            "unit_conversions": conversions,
            "stock_quantity": DEFAULT_STOCK_QUANTITY,
        })

    logger.info("Успешно загружено %d товаров номенклатуры 1С из %s", len(items), target_path)
    return items


async def _fetch_bitrix_products(bitrix_url: str) -> list[dict[str, Any]]:
    url = f"{bitrix_url.rstrip('/')}/crm.product.list.json"
    payload: dict[str, Any] = {
        "select": ["ID", "NAME", "PRICE", "CURRENCY_ID", "MEASURE", "DESCRIPTION"],
        "filter": {"ACTIVE": "Y"},
    }
    products: list[dict[str, Any]] = []
    client = get_http_client(timeout=settings.BITRIX_TIMEOUT_SEC)

    start = 0
    for _ in range(MAX_BITRIX_PAGES):
        payload["start"] = start
        try:
            resp = await client.post(url, json=payload, timeout=settings.BITRIX_TIMEOUT_SEC)
            if resp.status_code != 200:
                logger.error("Ошибка Битрикс24 при выгрузке каталога: HTTP %d", resp.status_code)
                break
            data = resp.json()
            products.extend(data.get("result", []))
            next_start = data.get("next")
            if next_start is not None and str(next_start).isdigit() and int(next_start) > start:
                start = int(next_start)
            else:
                break
        except (httpx.HTTPError, ValueError) as exc:
            logger.error("Сетевая ошибка при обращении к Битрикс24: %s", sanitize_error_msg(exc))
            break

    return products


_SYNTHETIC_SUFFIX_RE = re.compile(r"#\d+\s*$")
_WEIGHT_CATEGORY_KEYWORDS: tuple[str, ...] = (
    "капуста", "виноград", "картофель", "томат", "помидор", "огурец", "огурцы",
    "морковь", "лук", "яблок", "банан", "перец", "баклажан", "кабачок", "зелень",
    "шампиньон", "гриб", "груш", "апельсин", "лимон", "мандарин", "чеснок",
    "свекл", "мясо", "говядин", "свинин", "куриц", "филе", "лосось", "семга",
    "сёмга", "рыб", "сыр", "мука", "сахар", "крупа", "рис", "гречк", "макарон",
    "фри",
)
_LIQUID_CATEGORY_KEYWORDS: tuple[str, ...] = (
    "масло растительное", "масло подсолнечное", "масло оливковое", "молоко",
    "сливки", "сок", "вода", "кола", "напиток", "сироп", "уксус", "соус",
    "лимонад", "кефир", "ряженка", "морс",
)
_LIQUID_WHOLE_WORD_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(kw) for kw in _LIQUID_CATEGORY_KEYWORDS) + r")(?!\w)",
    re.IGNORECASE,
)
_EXPLICIT_WEIGHT_IN_NAME_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:кг|г|гр|шт)\b", re.IGNORECASE)
_EXPLICIT_LITER_IN_NAME_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:л|мл)\b", re.IGNORECASE)
_SOLID_PROTECTED_RE = re.compile(
    r"(?:в\s+(?:легком\s+|лёгком\s+|винном\s+|собственном\s+)?(?:сиропе|уксусе|соусе|соку)"
    r"|для\s+сока|с/м|свежеморожен|быстрозаморожен|заморожен|сушен|сушён|сгущен|сгущён|в\s+каллетах)",
    re.IGNORECASE,
)
_BASELINE_DEMO_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "sku_id": "BASE-CABBAGE",
        "name": "Капуста белокочанная свежая 1кг",
        "base_unit": "кг",
        "price": 45.0,
        "aliases": ["капуста белокочанная", "капуста"],
        "conversion_rates": {"кг": 1.0, "ящ": 15.0, "сет": 20.0},
    },
    {
        "sku_id": "BASE-FRIES",
        "name": "Картофель фри замороженный 9x9 мм Farm Frites 1кг",
        "base_unit": "кг",
        "price": 260.0,
        "aliases": ["картофель фри", "картошка фри", "фри"],
        "conversion_rates": {"кг": 1.0, "пак": 2.5, "пакет": 2.5, "кор": 10.0},
    },
)


def _enforce_category_unit(name: str, base_unit: str) -> tuple[str, str]:
    """Гарантирует корректную единицу измерения без ложной подмены весовых/консервированных товаров на литры."""
    name_low = name.lower()
    is_protected_solid = bool(_SOLID_PROTECTED_RE.search(name_low))
    has_explicit_weight = bool(_EXPLICIT_WEIGHT_IN_NAME_RE.search(name_low))
    has_explicit_liter = bool(_EXPLICIT_LITER_IN_NAME_RE.search(name_low))
    is_liquid = not is_protected_solid and bool(_LIQUID_WHOLE_WORD_RE.search(name_low))
    is_weight = (not is_liquid or is_protected_solid) and any(kw in name_low for kw in _WEIGHT_CATEGORY_KEYWORDS)

    clean_name = name
    unit = base_unit
    if is_weight and unit == "л" and not has_explicit_liter:
        unit = "кг"
        clean_name = re.sub(r"\b1\s*л\b", "1 кг", clean_name, flags=re.IGNORECASE)
    elif is_liquid and unit == "кг" and not has_explicit_weight and not is_protected_solid:
        if has_explicit_liter or not is_weight:
            unit = "л"
    return clean_name, unit


def generate_demo_catalog() -> list[dict[str, Any]]:
    """Генерирует валидный тестовый прайс-лист HoReCa со строгим соответствием категорий и фасовок."""
    specs: list[tuple[str, str, str, float, dict[str, float]]] = [
        ("Капуста белокочанная свежая", "produce", "кг", 45.0, {"кг": 1.0, "ящ": 15.0}),
        ("Цветная капуста свежая", "produce", "кг", 190.0, {"кг": 1.0, "ящ": 8.0}),
        ("Виноград Кишмиш свежий", "produce", "кг", 290.0, {"кг": 1.0, "ящ": 5.0}),
        ("Картофель фри замороженный 9x9 мм Farm Frites", "produce", "кг", 260.0, {"кг": 1.0, "пак": 2.5, "кор": 10.0}),
        ("Картофель свежий мытый калиброванный", "produce", "кг", 65.0, {"кг": 1.0, "меш": 25.0}),
        ("Томаты свежие розовые", "produce", "кг", 240.0, {"кг": 1.0, "ящ": 5.0}),
        ("Масло оливковое Extra Virgin", "liquid", "л", 1200.0, {"л": 1.0, "бут": 1.0}),
        ("Сливки Petmol 33%", "liquid", "л", 520.0, {"л": 1.0, "уп": 1.0}),
        ("Кола 0.33 стекло", "liquid", "шт", 110.0, {"шт": 1.0, "уп": 24.0}),
    ]
    result: list[dict[str, Any]] = []
    for idx, (title, category, unit, price, rates) in enumerate(specs, 1):
        full_name = f"{title} 1{unit}" if unit in ("кг", "л") else title
        aliases, _ = _parse_description_meta(full_name, "", base_unit=unit)
        result.append({
            "sku_id": f"SEED-{idx:03d}",
            "sku": f"SEED-{idx:03d}",
            "name": full_name,
            "catalog_name": full_name,
            "category": category,
            "price": price,
            "base_unit": unit,
            "aliases": aliases,
            "conversion_rates": dict(rates),
            "unit_conversions": dict(rates),
            "stock_quantity": DEFAULT_STOCK_QUANTITY,
        })
    return result


def _ensure_baseline_items(catalog_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Добавляет обязательные базовые позиции, если они отсутствуют в каталоге."""
    existing_names = {str(it.get("name") or "").lower() for it in catalog_items}
    has_cabbage = any("капуста белокочанная" in n for n in existing_names)
    has_fries = any("картофель фри" in n or "картошка фри" in n for n in existing_names)

    for base in _BASELINE_DEMO_CATALOG:
        if base["sku_id"] == "BASE-CABBAGE" and has_cabbage:
            continue
        if base["sku_id"] == "BASE-FRIES" and has_fries:
            continue
        aliases, parsed_rates = _parse_description_meta(base["name"], "", base_unit=base["base_unit"])
        for al in base["aliases"]:
            if al not in aliases:
                aliases.append(al)
        rates = {**parsed_rates, **base["conversion_rates"]}
        catalog_items.append({
            "sku_id": base["sku_id"],
            "sku": base["sku_id"],
            "bitrix_product_id": 0,
            "name": base["name"],
            "catalog_name": base["name"],
            "price": base["price"],
            "base_unit": base["base_unit"],
            "aliases": aliases,
            "conversion_rates": rates,
            "unit_conversions": rates,
            "stock_quantity": DEFAULT_STOCK_QUANTITY,
        })
    return catalog_items


def _build_bitrix_catalog_items(products_b24: list[dict[str, Any]]) -> list[dict[str, Any]]:
    catalog_items: list[dict[str, Any]] = []
    for product in products_b24:
        b24_id = product.get("ID")
        name = (product.get("NAME") or "Товар").strip()
        raw_price = product.get("PRICE")
        try:
            price = max(0.0, float(raw_price)) if raw_price is not None and str(raw_price).strip() != "" else 0.0
            if math.isnan(price) or math.isinf(price):
                price = 0.0
        except (ValueError, TypeError):
            price = 0.0
        sku_code = f"B24-{b24_id}"

        measure_raw = str(product.get("MEASURE") or "").strip()
        base_unit = BITRIX_MEASURE_MAP.get(measure_raw)
        if not base_unit:
            name_lower = name.lower()
            if _UNIT_KG_RE.search(name_lower):
                base_unit = "кг"
            elif _UNIT_L_RE.search(name_lower):
                base_unit = "л"
            else:
                base_unit = "шт"

        # Безусловно отбрасываем все синтетические тестовые дубли вида '... #370'
        if _SYNTHETIC_SUFFIX_RE.search(name):
            continue
        name, base_unit = _enforce_category_unit(name, base_unit)

        aliases, conversions = _parse_description_meta(name, product.get("DESCRIPTION", ""), base_unit=base_unit)
        catalog_items.append({
            "sku_id": sku_code,
            "sku": sku_code,
            "bitrix_product_id": int(b24_id) if str(b24_id).isdigit() else 0,
            "name": name,
            "catalog_name": name,
            "price": price,
            "base_unit": base_unit,
            "aliases": aliases,
            "conversion_rates": conversions,
            "unit_conversions": conversions,
            "stock_quantity": DEFAULT_STOCK_QUANTITY,
        })
    return _ensure_baseline_items(catalog_items)


async def sync_catalog_from_bitrix() -> list[dict[str, Any]]:
    """
    Параллельно загружает номенклатуру из 1С (OData) и Битрикс24,
    связывает товары с guid_1c и сохраняет локальный кэш в SQLite.
    """
    if settings.APP_ENV == "test":
        return []

    from app.services.client_1c_odata import fetch_1c_catalog_odata, normalize_grams_to_kg

    has_odata = bool((settings.ONEC_ODATA_URL or "").strip())
    bitrix_url = (settings.BITRIX_WEBHOOK_URL or "").strip()
    has_b24 = bool(bitrix_url and "bitrix24" in bitrix_url)

    async def _safe_fetch_1c() -> list[dict[str, Any]]:
        if not has_odata:
            return []
        try:
            return await fetch_1c_catalog_odata()
        except Exception as exc:
            logger.warning("Не удалось загрузить номенклатуру из 1С OData: %s", sanitize_error_msg(exc))
            return []

    async def _safe_fetch_b24() -> list[dict[str, Any]]:
        if not has_b24:
            return []
        return await _fetch_bitrix_products(bitrix_url)

    items_1c, products_b24 = await asyncio.gather(_safe_fetch_1c(), _safe_fetch_b24())

    guid_by_norm_name: dict[str, str] = {}
    for it_1c in items_1c:
        g = str(it_1c.get("sku_id") or "").strip()
        n = str(it_1c.get("name") or "").strip().lower().replace("ё", "е")
        if g and n:
            guid_by_norm_name[n] = g

    if products_b24:
        b24_items = _build_bitrix_catalog_items(products_b24)
        linked_1c = 0
        for it in b24_items:
            u, p, rates = normalize_grams_to_kg(it["name"], it["price"], it["base_unit"], it.get("conversion_rates"))
            it["base_unit"] = u
            it["price"] = p
            it["conversion_rates"] = rates
            it["unit_conversions"] = rates
            norm_n = str(it["name"]).strip().lower().replace("ё", "е")
            if norm_n in guid_by_norm_name:
                it["guid_1c"] = guid_by_norm_name[norm_n]
                linked_1c += 1
        logger.info(
            "Загружено %d товаров из Битрикс24 (связано с 1С GUID: %d)",
            len(b24_items),
            linked_1c,
        )
        await save_products_cache(b24_items)
        return b24_items

    if items_1c:
        for it_1c in items_1c:
            it_1c.setdefault("guid_1c", it_1c.get("sku_id"))
        await save_products_cache(items_1c)
        return items_1c

    logger.warning("Ни 1С OData, ни Битрикс24 не вернули номенклатуру.")
    return []
