import asyncio
import datetime
import logging
import re
from typing import Any, Optional
from weakref import WeakKeyDictionary
import httpx
from app.core.config import settings
from app.core.dates import format_1c_shipment_date
from app.core.http import get_http_client
from app.core.security import sanitize_error_msg

logger = logging.getLogger(__name__)

HEADERS = {"Accept": "application/json", "Content-Type": "application/json"}
_GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_IDEMPOTENCY_SAFE_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")

GUID_ORG_COMPLEX = "51ed67a3-7220-11df-b336-0011955cba6b"
GUID_AGREEMENT_OPT = "9d55367b-7ae0-11df-b33a-0011955cba6b"
GUID_WAREHOUSE_DEFAULT = "3f86a8a6-4a24-11e0-af0f-0015e9b8c48d"
GUID_VAT_20 = "6c3079c7-80c7-11ea-80e1-60a44ccf99dc"

_nom_cache: dict[str, str] = {}
_cache_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()


def _get_odata_config() -> tuple[str, tuple[str, str]]:
    odata_url = (settings.ONEC_ODATA_URL or "").strip()
    user = (settings.ONEC_FRESH_USER or settings.ONEC_USER or "").strip()
    password = settings.ONEC_FRESH_PASSWORD or settings.ONEC_PASSWORD or ""
    if not odata_url or not user or not password:
        raise RuntimeError("1C OData credentials or URL are not configured (ONEC_ODATA_URL, ONEC_FRESH_USER, ONEC_FRESH_PASSWORD)")
    if not odata_url.endswith("/"):
        odata_url += "/"
    return odata_url, (user, password)


def _get_cache_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    return _cache_locks.setdefault(loop, asyncio.Lock())


_GRAMS_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:г|гр)\b", re.IGNORECASE)


def normalize_grams_to_kg(
    name: str,
    price: float,
    base_unit: str,
    conversions: Optional[dict[str, float]] = None,
) -> tuple[str, float, dict[str, float]]:
    """Переводит товары с граммовкой в названии (например 350г) в базовую единицу 'кг' и цену за 1 кг."""
    rates = dict(conversions or {})
    unit_low = (base_unit or "шт").strip().lower()
    if unit_low == "г":
        rates["кг"] = 1.0
        rates["г"] = 0.001
        return "кг", round(price * 1000.0, 2), rates

    if unit_low in ("шт", "уп", "упаковка", "пач", "пачка"):
        if m := _GRAMS_RE.search(name):
            grams = float(m.group(1).replace(",", "."))
            if 0 < grams < 50000:
                kg_weight = round(grams / 1000.0, 4)
                price_per_kg = round(price / kg_weight, 2) if price > 0 else 0.0
                rates["кг"] = 1.0
                rates["г"] = 0.001
                rates[unit_low] = kg_weight
                return "кг", price_per_kg, rates

    rates.setdefault(unit_low, 1.0)
    return base_unit, price, rates


async def fetch_1c_catalog_odata(timeout_sec: float = 25.0) -> list[dict[str, Any]]:
    """Загружает номенклатуру исключительно из 1С OData (Catalog_Номенклатура) с пересчетом граммовок в кг."""
    odata_url, auth = _get_odata_config()
    client = get_http_client(timeout=timeout_sec)

    resp = await client.get(
        f"{odata_url}Catalog_Номенклатура",
        params={"$filter": "IsFolder eq false", "$select": "Ref_Key,Description,Артикул", "$top": "1000"},
        auth=auth,
        headers=HEADERS,
        timeout=timeout_sec,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"1C OData Catalog_Номенклатура HTTP {resp.status_code}: {resp.text[:200]}")

    # Пробуем получить последние цены из регистра сведений 1С (если опубликован)
    prices_by_guid: dict[str, float] = {}
    try:
        p_resp = await client.get(
            f"{odata_url}InformationRegister_ЦеныНоменклатуры/SliceLast()",
            params={"$select": "Номенклатура_Key,Цена", "$top": "1000"},
            auth=auth,
            headers=HEADERS,
            timeout=15.0,
        )
        if p_resp.status_code == 200:
            for row in p_resp.json().get("value", []):
                nk = row.get("Номенклатура_Key")
                pr = float(row.get("Цена") or 0.0)
                if nk and pr > 0:
                    prices_by_guid[nk] = pr
    except (httpx.HTTPError, ValueError):
        pass

    items: list[dict[str, Any]] = []
    for row in resp.json().get("value", []):
        guid = (row.get("Ref_Key") or "").strip()
        name = (row.get("Description") or "").strip()
        if not guid or not name:
            continue
        _nom_cache[name.lower()] = guid
        raw_price = prices_by_guid.get(guid, 0.0)
        raw_unit = "кг" if ("кг" in name.lower() or _GRAMS_RE.search(name)) else ("л" if "1л" in name.lower() else "шт")
        base_unit, price_per_unit, convs = normalize_grams_to_kg(name, raw_price, raw_unit)
        items.append({
            "sku_id": guid,
            "sku": guid,
            "name": name,
            "catalog_name": name,
            "price": price_per_unit,
            "base_unit": base_unit,
            "aliases": [name.lower()],
            "conversion_rates": convs,
            "unit_conversions": convs,
            "stock_quantity": 1000.0,
        })

    logger.info("1С OData: Загружено %d позиций номенклатуры (граммовки переведены в кг)", len(items))
    return items


async def _init_nom_cache(client: httpx.AsyncClient, odata_url: str, auth: tuple[str, str]) -> None:
    """Загружает справочник номенклатуры 1С в быстрый кэш в памяти."""
    if _nom_cache:
        return
    async with _get_cache_lock():
        if _nom_cache:
            return
        try:
            resp = await client.get(f"{odata_url}Catalog_Номенклатура", auth=auth, headers=HEADERS, timeout=20.0)
            if resp.status_code == 200:
                for it in resp.json().get("value", []):
                    desc = (it.get("Description") or "").strip().lower()
                    guid = it.get("Ref_Key")
                    if desc and guid:
                        _nom_cache[desc] = guid
                logger.info("1С OData: Загружено %d товаров в кэш номенклатуры", len(_nom_cache))
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Не удалось предзагрузить номенклатуру 1С: %s", sanitize_error_msg(exc))


async def resolve_1c_product_guid(
    client: httpx.AsyncClient,
    name: str,
    sku_id: Optional[str] = None,
    odata_url: Optional[str] = None,
    auth: Optional[tuple[str, str]] = None,
) -> str:
    """Возвращает точный GUID номенклатуры из справочника 1С (без автосоздания и подстановок)."""
    clean_sku = (sku_id or "").strip()
    if _GUID_RE.match(clean_sku):
        return clean_sku
    if clean_sku:
        from app.services.matcher import catalog_matcher

        sku_obj = catalog_matcher.get_sku_by_id(clean_sku)
        if sku_obj and sku_obj.guid_1c and _GUID_RE.match(sku_obj.guid_1c):
            return sku_obj.guid_1c

    if not odata_url or not auth:
        odata_url, auth = _get_odata_config()
    await _init_nom_cache(client, odata_url, auth)

    clean_name = name.strip()[:100]
    norm_key = clean_name.lower()
    if norm_key in _nom_cache:
        return _nom_cache[norm_key]

    raise ValueError(f"Товар '{clean_name}' не найден в справочнике номенклатуры 1С (точное совпадение или GUID)")


async def _find_existing_order_by_idempotency(
    client: httpx.AsyncClient,
    odata_url: str,
    auth: tuple[str, str],
    idempotency_key: str,
) -> Optional[str]:
    """Проверяет отсутствие дубля документа в 1С OData перед повторной отправкой."""
    if not _IDEMPOTENCY_SAFE_RE.match(idempotency_key):
        return None
    marker = f"[idempotency_key={idempotency_key}]"
    try:
        resp = await client.get(
            f"{odata_url}Document_ЗаказКлиента",
            params={"$filter": f"substringof('{marker}', Комментарий)", "$select": "Number", "$top": "1"},
            auth=auth,
            headers=HEADERS,
            timeout=10.0,
        )
        if resp.status_code == 200:
            rows = resp.json().get("value", [])
            if rows and rows[0].get("Number"):
                return str(rows[0]["Number"])
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Не удалось проверить дубль в 1С OData: %s", sanitize_error_msg(exc))
    return None


def _to_1c_odata_shipment_datetime(delivery_date: Optional[str]) -> str:
    dmy = format_1c_shipment_date(delivery_date)
    dt = datetime.datetime.strptime(dmy, "%d.%m.%Y")
    return dt.strftime("%Y-%m-%dT00:00:00")


async def create_1c_order_odata(
    items: list[dict[str, Any]],
    client_name: str = "",
    delivery_date: Optional[str] = None,
    total_amount: float = 0.0,
    timeout_sec: float = 20.0,
    counterparty_guid: Optional[str] = None,
    idempotency_key: Optional[str] = None,
) -> str:
    """Создает реальный документ «Заказ клиента» в 1С:Fresh через официальный OData REST API."""
    if not items:
        raise ValueError("Нельзя создать заказ в 1С OData без товарных позиций")

    raw_cp = (counterparty_guid or client_name or "").strip()
    if not _GUID_RE.match(raw_cp):
        if not settings.REQUIRE_CLIENT_AUTH and _GUID_RE.match((settings.DEFAULT_1C_COUNTERPARTY_GUID or "").strip()):
            raw_cp = settings.DEFAULT_1C_COUNTERPARTY_GUID.strip()
        else:
            raise ValueError("Не задан валидный GUID контрагента 1С (ClientBinding.counterparty_1c_id)")

    odata_url, auth = _get_odata_config()
    now_str = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    shipment_date_str = _to_1c_odata_shipment_datetime(delivery_date)

    client = get_http_client(timeout=timeout_sec)

    if idempotency_key:
        existing_num = await _find_existing_order_by_idempotency(client, odata_url, auth, idempotency_key)
        if existing_num:
            logger.info("1С OData: Обнаружен существующий документ по idempotency_key=%s -> %s", idempotency_key, existing_num)
            return existing_num

    goods_rows: list[dict[str, Any]] = []
    for idx, it in enumerate(items, start=1):
        raw_name = str(it.get("name") or "").strip()
        if not raw_name:
            raise ValueError(f"Строка заказа #{idx} не содержит наименования товара")
        qty = float(it.get("qty", 1.0))
        price = float(it.get("price", 0.0))
        unit = str(it.get("unit", "кг")).strip()
        row_sum = round(qty * price, 2)

        nom_guid = await resolve_1c_product_guid(
            client,
            raw_name,
            sku_id=str(it.get("sku_id") or ""),
            odata_url=odata_url,
            auth=auth,
        )
        goods_rows.append({
            "LineNumber": str(idx),
            "ДатаОтгрузки": shipment_date_str,
            "Номенклатура_Key": nom_guid,
            "Содержание": f"{raw_name} ({qty:g} {unit})",
            "Количество": qty,
            "КоличествоУпаковок": qty,
            "Цена": price,
            "Сумма": row_sum,
            "СуммаСНДС": row_sum,
            "СтавкаНДС_Key": GUID_VAT_20,
            "ВариантОбеспечения": "Отгрузить",
        })

    idem_suffix = f" [idempotency_key={idempotency_key}]" if idempotency_key else ""
    payload = {
        "Date": now_str,
        "Партнер_Key": raw_cp,
        "Контрагент_Key": raw_cp,
        "Организация_Key": GUID_ORG_COMPLEX,
        "Соглашение_Key": GUID_AGREEMENT_OPT,
        "Склад_Key": GUID_WAREHOUSE_DEFAULT,
        "Статус": "КОбеспечению",
        "Комментарий": f"Заказ Order Co-Pilot (OData API), клиент {raw_cp}{idem_suffix}",
        "Товары": goods_rows,
    }

    logger.info("1С OData: Отправка заказа (%d позиций)...", len(goods_rows))
    resp = await client.post(
        f"{odata_url}Document_ЗаказКлиента",
        auth=auth,
        headers=HEADERS,
        json=payload,
        timeout=timeout_sec,
    )

    if resp.status_code not in (200, 201):
        err_msg = resp.text
        try:
            err_data = resp.json()
            err_msg = err_data.get("odata.error", {}).get("message", {}).get("value", resp.text)
        except ValueError:
            pass
        raise RuntimeError(f"1C OData HTTP {resp.status_code}: {err_msg}")

    data = resp.json()
    doc_number = data.get("Number")
    if not doc_number:
        raise RuntimeError("1С OData не вернула номер созданного документа")

    logger.info("✅ 1С OData: Заказ успешно создан! Номер: %s", doc_number)
    return str(doc_number)
