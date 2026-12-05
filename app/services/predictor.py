import logging
import math
from collections import defaultdict
from statistics import median
from typing import Any, Optional
from app.core.database import get_user_order_history
from app.services.matcher import catalog_matcher
from app.services.schemas import MAX_ORDER_QUANTITY, CatalogSKU, MatchStatus, MatchedItem, compute_pack_rounding

logger = logging.getLogger(__name__)

DEFAULT_PREDICT_TOP_K = 6
DEFAULT_MISSING_MIN_FREQ = 0.40
DEFAULT_MISSING_TOP_K = 3
PREDICT_HISTORY_LIMIT = 50
SUGGEST_CANDIDATES_POOL = 10


def _extract_item_quantity(item: dict[str, Any]) -> float:
    raw_q = item.get("final_quantity")
    if raw_q is None:
        raw_q = item.get("qty")
    if raw_q is None:
        raw_q = item.get("quantity")
    if raw_q is None:
        return 1.0
    try:
        qty = float(raw_q)
        if qty <= 0 or math.isnan(qty) or math.isinf(qty):
            return 1.0
        return qty
    except (ValueError, TypeError):
        return 1.0


def _aggregate_order_history(history: list[list[dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    sku_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "quantities": [], "last_item": None}
    )
    for order in history:
        seen_skus: set[str] = set()
        for item in order:
            sku = item.get("sku_id") or item.get("sku")
            if not sku:
                continue
            qty = _extract_item_quantity(item)
            entry = sku_stats[sku]
            if sku not in seen_skus:
                entry["count"] += 1
                seen_skus.add(sku)
            entry["quantities"].append(qty)
            if entry["last_item"] is None:
                entry["last_item"] = item
    return sku_stats


class OrderPredictor:
    """
    Интеллектуальный модуль прогнозирования заказов (Частотно-объемный скоринг).
    Формирует «Идеальный заказ» и подсказывает «Забытые товары».
    """

    async def _build_predicted_item(
        self,
        sku: str,
        info: dict[str, Any],
        total_orders: int,
        cat_item: Optional[CatalogSKU],
    ) -> MatchedItem:
        sample = info["last_item"]
        opt_qty = min(MAX_ORDER_QUANTITY, max(1.0, round(median(info["quantities"]), 2)))

        is_out_of_stock = False
        suggested_analog_sku: Optional[str] = None
        suggested_analog_name: Optional[str] = None
        suggested_analog_price: Optional[float] = None
        suggested_analog_unit: Optional[str] = None
        pack_multiple: Optional[float] = None
        suggested_pack_quantity: Optional[float] = None
        pack_warning: Optional[str] = None
        status = MatchStatus.RECOGNIZED

        if cat_item:
            price = cat_item.price
            unit = cat_item.base_unit
            name = cat_item.name
            pack_multiple = cat_item.pack_multiple

            stock = catalog_matcher.get_stock(cat_item)
            if stock <= 0 or cat_item.sku_id in catalog_matcher._stop_list:
                is_out_of_stock = True
                status = MatchStatus.OUT_OF_STOCK
                analog = await catalog_matcher.find_best_analog_async(cat_item, query=name)
                if analog:
                    suggested_analog_sku = analog.sku_id
                    suggested_analog_name = analog.name
                    suggested_analog_price = analog.price
                    suggested_analog_unit = analog.base_unit
            else:
                if opt_qty > stock:
                    opt_qty = stock
                suggested_pack_quantity, pack_warning = compute_pack_rounding(
                    opt_qty, pack_multiple, unit, short_warning=True
                )
        else:
            price = float(sample.get("price") or 0.0)
            unit = sample.get("base_unit") or sample.get("unit") or "шт"
            name = sample.get("catalog_name") or sample.get("name") or "Товар"
            status = MatchStatus.NEEDS_REVIEW

        total = round(opt_qty * price, 2)
        freq_percent = int((info["count"] / total_orders) * 100)

        return MatchedItem(
            raw_name=name,
            raw_quantity=opt_qty,
            raw_unit=unit,
            sku_id=sku,
            catalog_name=name,
            final_quantity=opt_qty,
            base_unit=unit,
            price=price,
            total_sum=total,
            confidence=1.0 if cat_item else 0.5,
            status=status,
            recalculation_hint=f"в {freq_percent}% ваших заказов",
            pack_multiple=pack_multiple,
            suggested_pack_quantity=suggested_pack_quantity,
            pack_warning=pack_warning,
            is_out_of_stock=is_out_of_stock,
            suggested_analog_sku=suggested_analog_sku,
            suggested_analog_name=suggested_analog_name,
            suggested_analog_price=suggested_analog_price,
            suggested_analog_unit=suggested_analog_unit,
        )

    async def predict_ideal_order(
        self,
        session_id: str,
        top_k: int = DEFAULT_PREDICT_TOP_K,
        min_frequency: float = 0.0,
        allowed_user_ids: Optional[set[str]] = None,
    ) -> list[MatchedItem]:
        """Формирует список рекомендуемых товаров на основе частоты и медианных объемов закупок клиента."""
        if allowed_user_ids is not None:
            history = await get_user_order_history(
                session_id, limit=PREDICT_HISTORY_LIMIT, allowed_user_ids=allowed_user_ids
            )
        else:
            history = await get_user_order_history(session_id, limit=PREDICT_HISTORY_LIMIT)
        if not history:
            return []

        total_orders = len(history)
        sku_stats = _aggregate_order_history(history)
        if not sku_stats:
            return []

        filtered_stats = {
            sku: info
            for sku, info in sku_stats.items()
            if (info["count"] / total_orders) >= min_frequency
        }
        if not filtered_stats:
            return []

        ranked = sorted(
            filtered_stats.items(),
            key=lambda kv: (kv[1]["count"] / total_orders, len(kv[1]["quantities"])),
            reverse=True,
        )

        has_catalog = bool(catalog_matcher.catalog)
        result: list[MatchedItem] = []

        for sku, info in ranked:
            if len(result) >= top_k:
                break
            cat_item = catalog_matcher.get_sku_by_id(sku)
            if has_catalog and (not cat_item or cat_item.price <= 0):
                continue
            result.append(await self._build_predicted_item(sku, info, total_orders, cat_item))

        return result

    async def suggest_missing_items(
        self,
        session_id: str,
        current_items: list[MatchedItem],
        min_frequency: float = DEFAULT_MISSING_MIN_FREQ,
        top_k: int = DEFAULT_MISSING_TOP_K,
        allowed_user_ids: Optional[set[str]] = None,
    ) -> list[MatchedItem]:
        """
        Анализирует регулярные закупки пользователя и находит товары с частотой >= min_frequency,
        которые он обычно заказывает, но забыл указать в текущей корзине.
        """
        ideal = await self.predict_ideal_order(
            session_id,
            top_k=SUGGEST_CANDIDATES_POOL,
            min_frequency=min_frequency,
            allowed_user_ids=allowed_user_ids,
        )
        if not ideal:
            return []

        current_skus = {it.sku_id for it in current_items if it.sku_id}
        current_names = {it.raw_name.lower().strip() for it in current_items}

        missing: list[MatchedItem] = []
        for item in ideal:
            if item.is_out_of_stock:
                continue
            if item.sku_id and item.sku_id in current_skus:
                continue
            if item.catalog_name and item.catalog_name.lower().strip() in current_names:
                continue
            missing.append(item)
            if len(missing) >= top_k:
                break

        return missing

    async def detect_volume_anomalies(
        self,
        session_id: str,
        items: list[MatchedItem],
        *,
        multiplier: float = 3.0,
        allowed_user_ids: Optional[set[str]] = None,
    ) -> list[MatchedItem]:
        """Подсвечивает аномалии объёма (например 15 л вместо обычных 1.5 л) по истории ресторана."""
        if not items:
            return items
        if allowed_user_ids is not None:
            history = await get_user_order_history(
                session_id, limit=PREDICT_HISTORY_LIMIT, allowed_user_ids=allowed_user_ids
            )
        else:
            history = await get_user_order_history(session_id, limit=PREDICT_HISTORY_LIMIT)
        if not history:
            return items

        sku_stats = _aggregate_order_history(history)
        for it in items:
            if not it.sku_id or it.status == MatchStatus.OUT_OF_STOCK or it.quantity_invalid:
                continue
            info = sku_stats.get(it.sku_id)
            if not info or len(info["quantities"]) < 2:
                continue
            med = round(float(median(info["quantities"])), 2)
            if med > 0 and it.final_quantity >= med * multiplier:
                it.status = MatchStatus.NEEDS_REVIEW
                it.recalculation_hint = f"Обычно берёте {med:g} {it.base_unit} — точно {it.final_quantity:g} {it.base_unit}?"
                it.suggested_pack_quantity = med
                it.pack_warning = f"Аномальный объём (обычно {med:g} {it.base_unit})"
        return items


order_predictor = OrderPredictor()
