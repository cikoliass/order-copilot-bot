import csv
import logging
import math
import re
from pathlib import Path
from typing import Any
import httpx
from app.core.config import BASE_DIR, settings
from app.core.http import get_http_client
from app.core.security import sanitize_error_msg
from app.services.schemas import DEFAULT_STOCK_QUANTITY

logger = logging.getLogger(__name__)

MAX_BITRIX_PAGES = 100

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
    "томаты": ["помидоры", "помидор", "томат"],
    "помидоры": ["томаты", "помидор", "томат"],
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

    # Обогащаем только полными кулинарными синонимами из словаря, не добавляя первое слово названия
    for term, syns in HORECA_SYNONYMS.items():
        if term in name_lower:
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
    return catalog_items


async def sync_catalog_from_bitrix() -> list[dict[str, Any]]:
    """
    Скачивает активные товары из CRM Битрикс24 (crm.product.list),
    объединяет с эталонной номенклатурой 1С (base.csv),
    нормализует номенклатуру и возвращает полный список в RAM.
    """
    if settings.APP_ENV == "test":
        return []

    csv_items = load_base_csv()
    bitrix_url = settings.BITRIX_WEBHOOK_URL
    if not bitrix_url or "bitrix24" not in bitrix_url:
        logger.warning("BITRIX_WEBHOOK_URL не настроен в .env! Использован локальный каталог base.csv.")
        return csv_items

    products_b24 = await _fetch_bitrix_products(bitrix_url)
    if not products_b24:
        logger.warning("В CRM Битрикс24 не найдено активных товаров, используется base.csv.")
        return csv_items

    if csv_items:
        b24_name_map = {
            (p.get("NAME") or "Товар").strip().lower(): p
            for p in products_b24
        }
        for it in csv_items:
            product = b24_name_map.get(it["name"].lower().strip())
            if product:
                b24_id = product.get("ID")
                if str(b24_id).isdigit():
                    it["bitrix_product_id"] = int(b24_id)
                    it["sku_id"] = f"B24-{b24_id}"
                    it["sku"] = f"B24-{b24_id}"
        logger.info("Объединен каталог 1С (%d позиций) с привязками к Битрикс24", len(csv_items))
        return csv_items

    return _build_bitrix_catalog_items(products_b24)
