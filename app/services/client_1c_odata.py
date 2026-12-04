import asyncio
import datetime
import hashlib
import logging
import re
from typing import Any, Optional
from weakref import WeakKeyDictionary
import httpx
from app.core.config import settings
from app.core.http import get_http_client
from app.core.security import sanitize_error_msg

logger = logging.getLogger(__name__)

HEADERS = {"Accept": "application/json", "Content-Type": "application/json"}


def _get_odata_config() -> tuple[str, tuple[str, str]]:
    odata_url = (settings.ONEC_ODATA_URL or "").strip()
    user = (settings.ONEC_FRESH_USER or settings.ONEC_USER or "").strip()
    password = settings.ONEC_FRESH_PASSWORD or settings.ONEC_PASSWORD or ""
    if not odata_url or not user or not password:
        raise RuntimeError("1C OData credentials or URL are not configured (ONEC_ODATA_URL, ONEC_FRESH_USER, ONEC_FRESH_PASSWORD)")
    if not odata_url.endswith("/"):
        odata_url += "/"
    return odata_url, (user, password)

GUID_PARTNER_ASSOL = "5a4fdcb0-7dde-11df-90de-000b0d4caf68"
GUID_CONTRAGENT_ASSOL = "5a4fdcc0-7dde-11df-90de-000b0d4caf68"
_GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
GUID_ORG_COMPLEX = "51ed67a3-7220-11df-b336-0011955cba6b"
GUID_AGREEMENT_OPT = "9d55367b-7ae0-11df-b33a-0011955cba6b"
GUID_WAREHOUSE_DEFAULT = "3f86a8a6-4a24-11e0-af0f-0015e9b8c48d"
GUID_VAT_20 = "6c3079c7-80c7-11ea-80e1-60a44ccf99dc"
GUID_BATON_TEMPLATE = "dfbcfd98-e508-11e4-92f1-0050568b35ac"

_SKIP_TEMPLATE_FIELDS: frozenset[str] = frozenset({
    "Ref_Key", "Code", "Predefined", "PredefinedDataName", "DataVersion",
})

_nom_cache: dict[str, str] = {}
_template_item: Optional[dict[str, Any]] = None
_cache_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()


def _get_cache_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    return _cache_locks.setdefault(loop, asyncio.Lock())


async def _init_nom_cache(client: httpx.AsyncClient, odata_url: str, auth: tuple[str, str]) -> None:
    """Загружает весь существующий справочник номенклатуры 1С в быстрый кэш в памяти."""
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


async def _ensure_template_item(
    client: httpx.AsyncClient,
    odata_url: str,
    auth: tuple[str, str],
) -> Optional[dict[str, Any]]:
    global _template_item
    if _template_item is not None:
        return _template_item
    async with _get_cache_lock():
        if _template_item is not None:
            return _template_item
        resp = await client.get(
            f"{odata_url}Catalog_Номенклатура(guid'{GUID_BATON_TEMPLATE}')",
            auth=auth,
            headers=HEADERS,
        )
        if resp.status_code == 200:
            data = resp.json()
            _template_item = {
                k: v
                for k, v in data.items()
                if not k.startswith("odata") and k not in _SKIP_TEMPLATE_FIELDS
            }
        return _template_item


async def get_or_create_1c_product(
    client: httpx.AsyncClient,
    name: str,
    odata_url: Optional[str] = None,
    auth: Optional[tuple[str, str]] = None,
) -> str:
    """Возвращает GUID номенклатуры в 1С. Ищет среди существующих товаров, либо создает новый."""
    if not odata_url or not auth:
        odata_url, auth = _get_odata_config()
    await _init_nom_cache(client, odata_url, auth)

    clean_name = name.strip()[:100]
    norm_key = clean_name.lower()

    if norm_key in _nom_cache:
        return _nom_cache[norm_key]

    for existing_name, guid in _nom_cache.items():
        if norm_key in existing_name or existing_name in norm_key:
            _nom_cache[norm_key] = guid
            return guid

    template = await _ensure_template_item(client, odata_url, auth)
    if not template:
        return GUID_BATON_TEMPLATE

    payload = dict(template)
    payload["Description"] = clean_name
    payload["НаименованиеПолное"] = name.strip()[:250]
    sku_digest = int(hashlib.sha256(clean_name.encode("utf-8")).hexdigest()[:8], 16) % 1_000_000
    payload["Артикул"] = f"AUTO-{sku_digest:06d}"

    try:
        res = await client.post(f"{odata_url}Catalog_Номенклатура", auth=auth, headers=HEADERS, json=payload)
        if res.status_code in (200, 201):
            created_guid = res.json().get("Ref_Key")
            if created_guid:
                _nom_cache[norm_key] = created_guid
                logger.info("✅ 1С OData: Создан новый товар '%s' -> %s", clean_name, created_guid)
                return str(created_guid)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Не удалось создать товар в 1С: %s", sanitize_error_msg(exc))

    return GUID_BATON_TEMPLATE


async def create_1c_order_odata(
    items: list[dict[str, Any]],
    client_name: str = "Ассоль",
    delivery_date: Optional[str] = None,
    total_amount: float = 0.0,
    timeout_sec: float = 20.0,
    counterparty_guid: Optional[str] = None,
) -> str:
    """Создает реальный документ «Заказ клиента» в 1С:Fresh через официальный OData REST API."""
    odata_url, auth = _get_odata_config()
    now = datetime.datetime.now()
    now_str = now.strftime("%Y-%m-%dT%H:%M:%S")
    shipment_date_str = (now + datetime.timedelta(days=1)).strftime("%Y-%m-%dT00:00:00")

    client = get_http_client(timeout=timeout_sec)
    goods_rows: list[dict[str, Any]] = []
    for idx, it in enumerate(items, start=1):
        raw_name = str(it.get("name") or "Товар").strip()
        qty = float(it.get("qty", 1.0))
        price = float(it.get("price", 0.0))
        unit = str(it.get("unit", "кг")).strip()
        row_sum = round(qty * price, 2)

        nom_guid = await get_or_create_1c_product(client, raw_name, odata_url=odata_url, auth=auth)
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

    raw_cp = (counterparty_guid or client_name or "").strip()
    is_valid_guid = bool(_GUID_RE.match(raw_cp))
    contragent_key = raw_cp if is_valid_guid else GUID_CONTRAGENT_ASSOL
    partner_key = raw_cp if is_valid_guid else GUID_PARTNER_ASSOL

    payload = {
        "Date": now_str,
        "Партнер_Key": partner_key,
        "Контрагент_Key": contragent_key,
        "Организация_Key": GUID_ORG_COMPLEX,
        "Соглашение_Key": GUID_AGREEMENT_OPT,
        "Склад_Key": GUID_WAREHOUSE_DEFAULT,
        "Статус": "КОбеспечению",
        "Комментарий": f"Заказ Order Co-Pilot (OData API), клиент {client_name}",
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
