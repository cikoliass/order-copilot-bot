import math
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import Enum
from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, computed_field

MONEY_QUANT = Decimal("0.01")
QTY_QUANT = Decimal("0.001")


def to_decimal(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    """Безопасное преобразование значения в Decimal без промежуточных ошибок float."""
    if isinstance(value, Decimal):
        return default if (value.is_nan() or value.is_infinite()) else value
    if value is None:
        return default
    try:
        d = Decimal(str(value).strip().replace(",", "."))
        if d.is_nan() or d.is_infinite():
            return default
        return d
    except (InvalidOperation, ValueError, TypeError):
        return default


def round_money(value: Decimal) -> Decimal:
    """Банковское/бухгалтерское округление суммы до копеек (ROUND_HALF_UP)."""
    return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def round_qty(value: Decimal) -> Decimal:
    """Округление количества до 3 знаков после запятой."""
    return value.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

MAX_ORDER_QUANTITY = 50000.0
MIN_ORDER_QUANTITY = 0.001
MAX_CART_ITEMS = 50
DEFAULT_STOCK_QUANTITY = 999.0
PACK_ROUND_TOLERANCE = 1e-5
VK_GROUP_PEER_ID_THRESHOLD = 2_000_000_000

ALLOWED_PLATFORMS: frozenset[str] = frozenset({"telegram", "vk", "whatsapp", "max"})

_PACK_FROM_NAME_RE = re.compile(
    r"(?:упаковка|пачка|коробка|ящик|фасовка)\s*(?:по\s*)?(\d+(?:[.,]\d+)?)\s*(?:шт|кг|л)?",
    re.IGNORECASE,
)


def parse_safe_float(
    value: Any,
    default: float,
    *,
    min_value: Optional[float] = 0.0,
    strictly_positive: bool = False,
) -> float:
    """Безопасный разбор float с защитой от NaN, Infinity и выхода за нижнюю границу."""
    try:
        parsed = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    if math.isnan(parsed) or math.isinf(parsed):
        return 0.0 if (min_value == 0.0 and not strictly_positive) else default
    if strictly_positive and parsed <= 0.0:
        return default
    if min_value is not None and parsed < min_value:
        return min_value
    return parsed


def compute_pack_rounding(
    quantity: float,
    pack_multiple: Optional[float],
    unit: str,
    *,
    short_warning: bool = False,
) -> tuple[Optional[float], Optional[str]]:
    """
    Рассчитывает округление до кратности заводской упаковки и текст предупреждения.
    Возвращает (suggested_pack_quantity, pack_warning).
    """
    if not pack_multiple or pack_multiple <= 0 or pack_multiple == 1.0:
        return None, None

    ratio = quantity / pack_multiple
    if math.isclose(ratio, round(ratio), rel_tol=PACK_ROUND_TOLERANCE, abs_tol=PACK_ROUND_TOLERANCE):
        return None, None

    suggested_qty = float(math.ceil(round(ratio, 6)) * pack_multiple)
    if suggested_qty > MAX_ORDER_QUANTITY:
        suggested_qty = float(math.floor(MAX_ORDER_QUANTITY / pack_multiple) * pack_multiple)

    if not (0 < suggested_qty <= MAX_ORDER_QUANTITY):
        return None, None

    warning = (
        f"Кратность: {pack_multiple:g} {unit}"
        if short_warning
        else (
            f"Отгрузка кратно {pack_multiple:g} {unit} (у вас {quantity:g} {unit}). "
            f"Округлить до {suggested_qty:g} {unit}?"
        )
    )
    return suggested_qty, warning


class MatchStatus(str, Enum):
    RECOGNIZED = "RECOGNIZED"        # 🟢 Сопоставлено с высокой уверенностью (>= 0.85)
    NEEDS_REVIEW = "NEEDS_REVIEW"    # 🟡 Требует внимания оператора / повара (< 0.85)
    AMBIGUOUS = "AMBIGUOUS"          # 🟠 Неоднозначное совпадение (несколько близких кандидатов)
    NOT_FOUND = "NOT_FOUND"          # 🟡 Не найдено в справочнике
    OUT_OF_STOCK = "OUT_OF_STOCK"    # 🔴 Закончился на складе (предложен аналог)


class RawItem(BaseModel):
    """Сырая товарная позиция, извлеченная нейросетью из текста/голоса."""
    model_config = ConfigDict(extra="ignore")

    raw_name: str = Field(..., min_length=1, max_length=255, description="Исходное наименование товара")
    quantity: float = Field(default=1.0, gt=0, le=MAX_ORDER_QUANTITY, description="Количество (строго > 0 и <= 50000)")
    unit: str = Field(default="шт", max_length=32, description="Единица измерения (кг, коробка, мешок, шт)")
    pack_size: Optional[float] = Field(default=None, gt=0, le=MAX_ORDER_QUANTITY, description="Размер одной единицы тары")
    pack_unit: Optional[str] = Field(default=None, max_length=32, description="Единица измерения размера тары")
    note: Optional[str] = Field(default=None, max_length=500, description="Примечание/пожелание к позиции")
    target_sku_id: Optional[str] = Field(default=None, max_length=128, description="Принудительный SKU при пересчете известной позиции")


class ExtractedOrder(BaseModel):
    """Структурированный заказ, извлеченный LLM."""
    model_config = ConfigDict(extra="ignore")

    delivery_date: Optional[str] = Field(default=None, max_length=100, description="Желаемая дата/время доставки")
    items: list[RawItem] = Field(default_factory=list, max_length=MAX_CART_ITEMS, description="Список товарных позиций")


class CatalogSKU(BaseModel):
    """Товарная позиция из каталога номенклатуры."""
    model_config = ConfigDict(extra="ignore")

    sku_id: str = Field(default="SKU-000")
    guid_1c: Optional[str] = Field(default=None, description="GUID номенклатуры в 1С OData")
    name: str = Field(..., description="Официальное наименование в 1С/Битрикс24")
    base_unit: str = Field(default="шт", description="Базовая единица учета (кг, шт, л)")
    price: float = Field(default=0.0, description="Цена за базовую единицу в рублях")
    stock_quantity: float = Field(default=DEFAULT_STOCK_QUANTITY, description="Остаток на складе 1С")
    pack_multiple: Optional[float] = Field(default=None, description="Кратность заводской упаковки/ящика")
    analogs: list[str] = Field(default_factory=list, description="Список sku_id взаимозаменяемых аналогов")
    aliases: list[str] = Field(default_factory=list, description="Синонимы для быстрого матчинга")
    conversion_rates: dict[str, float] = Field(
        default_factory=dict,
        description="Коэффициенты пересчета тары в базовую единицу",
    )

    @classmethod
    def from_raw(cls, data: dict[str, Any]) -> "CatalogSKU":
        sku_id = data.get("sku_id") or data.get("sku") or "SKU-000"
        name = data.get("name") or data.get("catalog_name") or "Товар"
        base_unit = data.get("base_unit") or "шт"

        price = parse_safe_float(data.get("price") or 0.0, 0.0, min_value=0.0)
        raw_stock = data.get("stock_quantity")
        stock_quantity = (
            parse_safe_float(raw_stock, DEFAULT_STOCK_QUANTITY, min_value=0.0)
            if raw_stock is not None
            else DEFAULT_STOCK_QUANTITY
        )

        raw_pack = data.get("pack_multiple")
        pack_multiple: Optional[float] = None
        if raw_pack is not None:
            parsed_pack = parse_safe_float(raw_pack, -1.0, min_value=None, strictly_positive=True)
            if parsed_pack > 0.0:
                pack_multiple = parsed_pack

        if pack_multiple is None and (match_pack := _PACK_FROM_NAME_RE.search(name)):
            parsed_from_name = parse_safe_float(
                match_pack.group(1).replace(",", "."),
                -1.0,
                min_value=None,
                strictly_positive=True,
            )
            if parsed_from_name > 0.0:
                pack_multiple = parsed_from_name

        raw_rates = data.get("conversion_rates") or data.get("unit_conversions") or {}
        safe_rates: dict[str, float] = {}
        if isinstance(raw_rates, dict):
            for key, val in raw_rates.items():
                parsed_rate = parse_safe_float(val, -1.0, min_value=None, strictly_positive=True)
                if parsed_rate > 0.0:
                    safe_rates[str(key).lower().strip()] = parsed_rate

        analogs = data.get("analogs") or []
        aliases = data.get("aliases") or []

        return cls(
            sku_id=str(sku_id),
            guid_1c=(str(data["guid_1c"]).strip() if data.get("guid_1c") else None),
            name=name,
            base_unit=base_unit,
            price=price,
            stock_quantity=stock_quantity,
            pack_multiple=pack_multiple,
            analogs=[str(a) for a in analogs if a],
            aliases=[str(a).lower().strip() for a in aliases if a],
            conversion_rates=safe_rates,
        )


class MatchedItem(BaseModel):
    """Спозиционированный товар с расчетом тары, суммой и индикатором уверенности."""
    model_config = ConfigDict(extra="ignore")

    raw_name: str
    raw_quantity: float
    raw_unit: str
    sku_id: Optional[str] = None
    catalog_name: Optional[str] = None
    final_quantity: float = 1.0
    base_unit: str = "шт"
    price: float = 0.0
    total_sum: float = 0.0
    confidence: float = 0.0
    status: MatchStatus = MatchStatus.NOT_FOUND
    recalculation_hint: Optional[str] = None
    note: Optional[str] = None

    pack_multiple: Optional[float] = None
    suggested_pack_quantity: Optional[float] = None
    pack_warning: Optional[str] = None

    ambiguous_candidates: list[str] = Field(default_factory=list)
    unit_incompatible: bool = False
    quantity_invalid: bool = False
    price_missing: bool = False

    is_out_of_stock: bool = False
    suggested_analog_sku: Optional[str] = None
    suggested_analog_name: Optional[str] = None
    suggested_analog_price: Optional[float] = None
    suggested_analog_unit: Optional[str] = None


def calculate_order_total(items: list[MatchedItem]) -> Decimal:
    """Детерминированный расчёт итоговой суммы заказа на Decimal без ошибок float."""
    total = Decimal("0.00")
    for item in items:
        if item.status == MatchStatus.OUT_OF_STOCK or item.quantity_invalid or item.price_missing:
            continue
        line = round_money(to_decimal(item.total_sum))
        if line > Decimal("0"):
            total += line
    return round_money(total)


class OutboundButton(BaseModel):
    """Универсальная inline-кнопка для отправки в любой мессенджер."""
    text: str
    payload: str = ""
    web_app_url: Optional[str] = None
    style: Optional[str] = None
    icon_custom_emoji_id: Optional[str] = None


class OutboundMessage(BaseModel):
    """Унифицированное исходящее сообщение."""
    platform: str
    chat_id: str
    text: str
    buttons: list[list[OutboundButton]] = Field(default_factory=list)
    parse_mode: str = "HTML"


class InboundMessage(BaseModel):
    """Унифицированное входящее сообщение из любого поддерживаемого мессенджера."""
    platform: str = Field(..., description="Платформа (telegram, vk, whatsapp, max)")
    platform_user_id: str = Field(..., min_length=1, max_length=128)
    chat_id: str = Field(..., min_length=1, max_length=128)
    text: Optional[str] = None
    voice_bytes: Optional[bytes] = None
    voice_url: Optional[str] = None
    voice_file_id: Optional[str] = Field(default=None, max_length=256)
    callback_data: Optional[str] = Field(default=None, max_length=256)
    message_id: Optional[str] = None

    @computed_field
    @property
    def session_id(self) -> str:
        """Глобально уникальный идентификатор сессии клиента с поддержкой групповых чатов."""
        plat = self.platform.lower().strip()
        if plat not in ALLOWED_PLATFORMS:
            plat = "unknown"
        uid = (self.platform_user_id or "").strip().replace(":", "%3A") or "anonymous"
        cid = (self.chat_id or "").strip().replace(":", "%3A")
        is_group = bool(
            cid
            and cid != uid
            and (
                cid.startswith("-")
                or cid.endswith("@g.us")
                or (cid.isdigit() and int(cid) > VK_GROUP_PEER_ID_THRESHOLD)
            )
        )
        if is_group:
            return f"{plat}:group:{cid}"
        return f"{plat}:{uid}"


def extract_chat_id_from_session(session_id: str) -> str:
    """
    Извлекает фактический идентификатор чата (chat_id) из глобального session_id.
    Корректно обрабатывает групповые сессии:
    'telegram:group:-100123456789' -> '-100123456789'
    'whatsapp:group:12036304@g.us' -> '12036304@g.us'
    'vk:123456' -> '123456'
    """
    if not session_id:
        return ""
    parts = session_id.split(":")
    if len(parts) >= 3 and parts[1] == "group":
        return ":".join(parts[2:])
    if len(parts) >= 2:
        return ":".join(parts[1:])
    return session_id


def extract_platform_from_session(session_id: str) -> str:
    """Извлекает платформу мессенджера из session_id (по умолчанию 'telegram')."""
    if not session_id:
        return "telegram"
    return session_id.split(":", 1)[0] if ":" in session_id else "telegram"


class CartIntentResult(BaseModel):
    """Результат ИИ-анализа намерения шеф-повара относительно активной корзины."""
    model_config = ConfigDict(extra="ignore")

    action: Literal[
        "remove", "update", "add", "confirm", "cancel",
        "new_order", "swap_analog", "round_pack", "unknown"
    ] = "unknown"
    target_item: Optional[str] = Field(default=None, max_length=255)
    new_quantity: Optional[float] = Field(default=None, ge=0.0, le=MAX_ORDER_QUANTITY)
    new_unit: Optional[str] = Field(default=None, max_length=32)
    items_to_add: list[Any] = Field(default_factory=list, max_length=MAX_CART_ITEMS)
    delivery_date: Optional[str] = Field(default=None, max_length=100)
