import hashlib
import logging
import uuid
from pathlib import Path
from typing import Any, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from app.core import database as db
from app.core.concurrency import spawn_background_task
from app.core.config import BASE_DIR, settings
from app.core.dates import resolve_delivery_date
from app.core.redis_client import redis_client
from app.core.tg_webapp_auth import WebAppUser, get_webapp_user, verify_telegram_init_data
from app.services.asr_yandex import MAX_AUDIO_BYTES, transcribe_voice_yandex
from app.services.cart import (
    _bump_draft_revision,
    _sync_items_against_live_catalog,
    merge_items,
    process_inbound_core,
)
from app.services.integrations import integrations_service
from app.services.matcher import catalog_matcher
from app.services.parser_yandex import extract_order_from_text
from app.services.predictor import order_predictor
from app.services.schemas import InboundMessage, MatchStatus, MatchedItem, RawItem, calculate_order_total

logger = logging.getLogger(__name__)
webapp_router = APIRouter(tags=["Telegram Mini App"])

_DIST_DIR = BASE_DIR / "webapp" / "dist"
_DIST_INDEX = _DIST_DIR / "index.html"

_WEBAPP_HTML = """<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no" />
  <title>Order Co-Pilot — Заказ HoReCa</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {
      --bg: var(--tg-theme-bg-color, #0f172a);
      --card: var(--tg-theme-secondary-bg-color, #1e293b);
      --text: var(--tg-theme-text-color, #f8fafc);
      --hint: var(--tg-theme-hint-color, #94a3b8);
      --btn: var(--tg-theme-button-color, #2563eb);
      --btn-text: var(--tg-theme-button-text-color, #ffffff);
      --accent: #22c55e;
    }
    * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
    body { margin: 0; padding: 14px 14px 96px; background: var(--bg); color: var(--text); }
    h1 { font-size: 18px; margin: 0 0 10px; }
    .search-box { width: 100%; padding: 10px 12px; border-radius: 10px; border: 1px solid #334155; background: var(--card); color: var(--text); font-size: 15px; margin-bottom: 12px; }
    .item { background: var(--card); border-radius: 12px; padding: 10px 12px; margin-bottom: 8px; display: flex; justify-content: space-between; align-items: center; gap: 10px; }
    .item-info { flex: 1; min-width: 0; }
    .item-name { font-size: 14px; font-weight: 600; line-height: 1.3; }
    .item-meta { font-size: 12px; color: var(--hint); margin-top: 2px; }
    .qty-ctrl { display: flex; align-items: center; gap: 6px; }
    .qty-btn { width: 30px; height: 30px; border-radius: 8px; border: none; background: var(--btn); color: var(--btn-text); font-size: 17px; font-weight: 700; cursor: pointer; }
    .qty-val { min-width: 24px; text-align: center; font-weight: 600; font-size: 14px; }
    .footer { position: fixed; left: 0; right: 0; bottom: 0; background: var(--card); padding: 10px 14px; border-top: 1px solid #334155; display: flex; flex-direction: column; gap: 8px; }
    .date-inp { width: 100%; padding: 8px 10px; border-radius: 8px; border: 1px solid #334155; background: var(--bg); color: var(--text); font-size: 14px; }
    .submit-btn { width: 100%; padding: 12px; border-radius: 10px; border: none; background: var(--accent); color: #fff; font-size: 15px; font-weight: 700; cursor: pointer; }
    .submit-btn:disabled { opacity: 0.5; cursor: default; }
  </style>
</head>
<body>
  <h1>👨‍🍳 Каталог HoReCa</h1>
  <input id="search" class="search-box" type="search" placeholder="Поиск: томаты, огурцы, картофель..." />
  <div id="list">Загрузка каталога...</div>
  <div class="footer">
    <input id="deliveryDate" class="date-inp" type="text" placeholder="Дата доставки (например: на завтра)" value="на завтра" />
    <button id="submitBtn" class="submit-btn" disabled>Оформить заказ (0 ₽)</button>
  </div>
  <script>
    const tg = window.Telegram && window.Telegram.WebApp;
    if (tg) { tg.ready(); tg.expand(); }
    let items = [];
    const cart = new Map();
    function render() {
      const q = document.getElementById("search").value.trim().toLowerCase();
      const filtered = q ? items.filter(i => i.name.toLowerCase().includes(q)) : items.slice(0, 40);
      const list = document.getElementById("list");
      list.innerHTML = "";
      if (!filtered.length) { list.textContent = "Ничего не найдено"; return; }
      for (const it of filtered.slice(0, 50)) {
        const qty = cart.get(it.sku_id)?.qty || 0;
        const row = document.createElement("div");
        row.className = "item";
        row.innerHTML = `<div class="item-info"><div class="item-name"></div><div class="item-meta"></div></div><div class="qty-ctrl"><button class="qty-btn" data-act="dec">−</button><span class="qty-val">${qty}</span><button class="qty-btn" data-act="inc">+</button></div>`;
        row.querySelector(".item-name").textContent = it.name;
        row.querySelector(".item-meta").textContent = `${it.price} ₽ / ${it.unit}`;
        row.querySelector('[data-act="dec"]').onclick = () => updateQty(it, -1);
        row.querySelector('[data-act="inc"]').onclick = () => updateQty(it, 1);
        list.appendChild(row);
      }
      updateSummary();
    }
    function updateQty(it, delta) {
      const cur = cart.get(it.sku_id)?.qty || 0;
      const next = Math.max(0, cur + delta);
      if (next === 0) cart.delete(it.sku_id);
      else cart.set(it.sku_id, { item: it, qty: next });
      render();
    }
    function updateSummary() {
      let total = 0, count = 0;
      for (const { item, qty } of cart.values()) { total += item.price * qty; count += 1; }
      const btn = document.getElementById("submitBtn");
      btn.disabled = count === 0;
      btn.textContent = count ? `Оформить (${count} поз. на ${total.toFixed(0)} ₽)` : "Выберите товары";
    }
    document.getElementById("search").addEventListener("input", render);
    document.getElementById("submitBtn").onclick = async () => {
      const parts = [];
      for (const { item, qty } of cart.values()) parts.push(`${qty} ${item.unit} ${item.name}`);
      const d = document.getElementById("deliveryDate").value.trim();
      const orderText = (d ? d + ": " : "") + parts.join(", ");
      const initData = tg ? tg.initData : "";
      if (initData) {
        const res = await fetch("/webapp/order", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ init_data: initData, order_text: orderText }) });
        if (res.ok) { tg.close(); return; }
      }
      if (tg && tg.sendData) { tg.sendData(orderText); tg.close(); }
    };
    fetch("/webapp/catalog").then(r => r.json()).then(d => { items = d.items || []; render(); });
  </script>
</body>
</html>
"""


def _serialize_cart(draft: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not draft:
        return {
            "draft_id": None,
            "revision": 0,
            "status": "EMPTY",
            "delivery_date": None,
            "total_amount": 0.0,
            "items": [],
        }
    raw_items = draft.get("matched_items") or []
    items_out: list[dict[str, Any]] = []
    parsed_items: list[MatchedItem] = []
    for idx, raw in enumerate(raw_items):
        it = MatchedItem.model_validate(raw)
        parsed_items.append(it)
        items_out.append({
            "id": str(idx),
            "sku_id": it.sku_id,
            "raw_name": it.raw_name,
            "catalog_name": it.catalog_name,
            "raw_quantity": it.raw_quantity,
            "raw_unit": it.raw_unit,
            "final_quantity": it.final_quantity,
            "base_unit": it.base_unit,
            "price": it.price,
            "total_sum": it.total_sum,
            "status": it.status.value,
            "unit_incompatible": it.unit_incompatible,
            "recalculation_hint": it.recalculation_hint,
            "pack_warning": it.pack_warning,
            "ambiguous_candidates": it.ambiguous_candidates,
            "is_out_of_stock": it.is_out_of_stock,
            "suggested_analog_sku": it.suggested_analog_sku,
            "suggested_analog_name": it.suggested_analog_name,
        })
    total = float(calculate_order_total(parsed_items))
    return {
        "draft_id": draft.get("draft_id"),
        "revision": int(draft.get("revision") or 1),
        "status": draft.get("status", "DRAFT"),
        "delivery_date": draft.get("delivery_date"),
        "total_amount": round(total, 2),
        "items": items_out,
    }


class WebAppOrderPayload(BaseModel):
    init_data: str = Field(..., min_length=1, max_length=8192)
    order_text: str = Field(..., min_length=1, max_length=3000)


class CartItemAddPayload(BaseModel):
    sku_id: str = Field(..., min_length=1, max_length=128)
    quantity: float = Field(default=1.0, gt=0.0, le=50000.0)
    unit: Optional[str] = Field(default=None, max_length=32)


class CartItemPatchPayload(BaseModel):
    quantity: float = Field(..., gt=0.0, le=50000.0)
    unit: Optional[str] = Field(default=None, max_length=32)


class OrderSubmitPayload(BaseModel):
    delivery_date: Optional[str] = Field(default=None, max_length=100)


@webapp_router.get("/webapp", response_class=HTMLResponse)
async def telegram_mini_app() -> Any:
    """Отдает собранный React SPA (webapp/dist/index.html) или встроенный fallback."""
    if _DIST_INDEX.exists():
        return FileResponse(_DIST_INDEX, media_type="text/html")
    return HTMLResponse(content=_WEBAPP_HTML)


class DemoParsePayload(BaseModel):
    text: str = Field(..., min_length=1, max_length=1000)


@webapp_router.post("/api/demo/parse")
async def api_demo_parse(payload: DemoParsePayload) -> dict[str, Any]:
    """Read-only живой парсинг произвольного заказа для локального демо-сайта (127.0.0.1:8765)."""
    extracted = await extract_order_from_text(payload.text.strip())
    if not extracted.items:
        return {"items": [], "total_amount": 0.0, "delivery_date": extracted.delivery_date}
    matched = await catalog_matcher.match_order_async(extracted.items)
    total = round(float(calculate_order_total(matched)), 2)
    return {
        "delivery_date": extracted.delivery_date,
        "total_amount": total,
        "items": [
            {
                "sku_id": it.sku_id,
                "raw_name": it.raw_name,
                "catalog_name": it.catalog_name,
                "final_quantity": it.final_quantity,
                "base_unit": it.base_unit,
                "price": it.price,
                "total_sum": it.total_sum,
                "status": it.status.value,
                "recalculation_hint": it.recalculation_hint,
            }
            for it in matched
        ],
    }


@webapp_router.get("/webapp/catalog")
async def webapp_catalog(q: str = Query(default="", max_length=100)) -> dict[str, Any]:
    """Поиск по каталогу для Telegram Mini App."""
    q_low = q.strip().lower()
    items = []
    for sku in catalog_matcher.catalog:
        if catalog_matcher.get_stock(sku) <= 0:
            continue
        if q_low and q_low not in sku.name.lower():
            continue
        items.append({
            "sku_id": sku.sku_id,
            "name": sku.name,
            "price": sku.price,
            "unit": sku.base_unit,
        })
        if len(items) >= 80:
            break
    return {"items": items}


@webapp_router.post("/webapp/order")
async def webapp_submit_order(payload: WebAppOrderPayload) -> dict[str, str]:
    """Legacy-прием заказа из встроенного fallback Mini App."""
    user_obj = verify_telegram_init_data(payload.init_data, settings.TELEGRAM_BOT_TOKEN)
    if not user_obj or not user_obj.get("id"):
        raise HTTPException(status_code=403, detail="Invalid Telegram Mini App initData")

    uid = str(user_obj["id"])
    inbound = InboundMessage(platform="telegram", platform_user_id=uid, chat_id=uid, text=payload.order_text)
    if (settings.APP_ENV or "").lower().strip() == "test":
        await process_inbound_core(inbound)
    else:
        spawn_background_task(process_inbound_core(inbound))
    return {"status": "ok"}


@webapp_router.get("/api/webapp/me")
async def api_webapp_me(user: WebAppUser = Depends(get_webapp_user)) -> dict[str, Any]:
    """Статус авторизации, название контрагента и ИНН."""
    return user.model_dump(exclude={"counterparty_1c_id"})


@webapp_router.get("/api/webapp/cart")
async def api_webapp_get_cart(user: WebAppUser = Depends(get_webapp_user)) -> dict[str, Any]:
    """Получение текущей корзины пользователя со всеми позициями и статусами."""
    draft = await redis_client.get_order_draft(user.session_id)
    return _serialize_cart(draft)


_MIN_AUDIO_BYTES = 500


@webapp_router.post("/api/webapp/cart/parse")
async def api_webapp_parse_cart(
    request: Request,
    user: WebAppUser = Depends(get_webapp_user),
) -> dict[str, Any]:
    """Прием текста или голосового (multipart/form-data) и добавление в корзину через Co-Pilot."""
    content_type = (request.headers.get("content-type") or "").lower()
    raw_text = ""
    recognized_speech: Optional[str] = None

    if "multipart/form-data" in content_type:
        try:
            form = await request.form()
        except Exception as exc:
            logger.exception("Ошибка разбора multipart/form-data в /api/webapp/cart/parse")
            raise HTTPException(
                status_code=400,
                detail="Не удалось прочитать голосовое сообщение. Попробуйте ещё раз.",
            ) from exc

        raw_text = str(form.get("text") or "").strip()
        voice_file = form.get("voice")
        if voice_file is not None and hasattr(voice_file, "read"):
            voice_bytes = await voice_file.read()
            if len(voice_bytes) > MAX_AUDIO_BYTES:
                raise HTTPException(status_code=413, detail="Аудиофайл слишком большой (максимум 20 МБ)")
            if len(voice_bytes) < _MIN_AUDIO_BYTES:
                raise HTTPException(status_code=400, detail="Запись слишком короткая, попробуйте ещё раз")
            try:
                recognized_speech = await transcribe_voice_yandex(
                    voice_bytes,
                    filename=getattr(voice_file, "filename", None),
                    content_type=getattr(voice_file, "content_type", None),
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except Exception as exc:
                logger.exception("Ошибка транскрибации голосового сообщения в Mini App")
                raise HTTPException(
                    status_code=502,
                    detail="Не удалось распознать голосовое сообщение. Попробуйте ещё раз.",
                ) from exc
            if not recognized_speech and not raw_text:
                raise HTTPException(
                    status_code=400,
                    detail="Не удалось распознать речь. Говорите чуть громче и попробуйте ещё раз.",
                )
            raw_text = recognized_speech or raw_text
    else:
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON")
        raw_text = str((body or {}).get("text") or "").strip()

    if not raw_text:
        raise HTTPException(status_code=400, detail="Empty text or unrecognized voice")
    if len(raw_text) > settings.MAX_TEXT_LENGTH:
        raise HTTPException(status_code=400, detail="Text too long")

    try:
        extracted = await extract_order_from_text(raw_text)
        if not extracted.items:
            raise HTTPException(status_code=422, detail="No order items recognized")

        matched = await catalog_matcher.match_order_async(extracted.items)
        draft = await redis_client.get_order_draft(user.session_id)
        if draft and draft.get("matched_items"):
            existing = [MatchedItem.model_validate(it) for it in draft["matched_items"]]
            merged = merge_items(existing, matched)
            _bump_draft_revision(draft)
        else:
            merged = matched
            draft = {
                "draft_id": str(uuid.uuid4()),
                "revision": 1,
                "status": "DRAFT",
                "creator_user_id": user.telegram_user_id,
            }

        draft["raw_text"] = raw_text
        draft["delivery_date"] = extracted.delivery_date or draft.get("delivery_date")
        draft["recognized_speech"] = recognized_speech or draft.get("recognized_speech")
        draft["matched_items"] = [it.model_dump() for it in merged]
        await redis_client.set_order_draft(user.session_id, draft)
        return _serialize_cart(draft)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Внутренняя ошибка обработки заказа в /api/webapp/cart/parse")
        raise HTTPException(
            status_code=500,
            detail="Не удалось обработать заказ. Попробуйте ещё раз.",
        ) from exc


def _find_item_index(items: list[dict[str, Any]], item_id: str) -> int:
    if item_id.isdigit():
        idx = int(item_id)
        if 0 <= idx < len(items):
            return idx
    for i, it in enumerate(items):
        if str(it.get("sku_id") or "") == item_id:
            return i
    return -1


@webapp_router.post("/api/webapp/cart/add")
async def api_webapp_add_item(
    payload: CartItemAddPayload,
    user: WebAppUser = Depends(get_webapp_user),
) -> dict[str, Any]:
    """Прямое добавление товара из каталога в корзину по sku_id без вызова LLM."""
    sku = catalog_matcher.get_sku_by_id(payload.sku_id)
    if not sku:
        raise HTTPException(status_code=404, detail="SKU not found in catalog")

    matched = await catalog_matcher.match_order_async([
        RawItem(
            raw_name=sku.name,
            quantity=payload.quantity,
            unit=payload.unit or sku.base_unit,
            target_sku_id=sku.sku_id,
        )
    ])
    if not matched:
        raise HTTPException(status_code=422, detail="Failed to add item")

    draft = await redis_client.get_order_draft(user.session_id)
    if draft and draft.get("matched_items"):
        existing = [MatchedItem.model_validate(it) for it in draft["matched_items"]]
        merged = merge_items(existing, matched)
        _bump_draft_revision(draft)
    else:
        merged = matched
        draft = {
            "draft_id": str(uuid.uuid4()),
            "revision": 1,
            "status": "DRAFT",
            "creator_user_id": user.telegram_user_id,
        }

    draft["matched_items"] = [it.model_dump() for it in merged]
    await redis_client.set_order_draft(user.session_id, draft)
    return _serialize_cart(draft)


@webapp_router.patch("/api/webapp/cart/items/{item_id}")
async def api_webapp_update_item(
    item_id: str,
    payload: CartItemPatchPayload,
    user: WebAppUser = Depends(get_webapp_user),
) -> dict[str, Any]:
    """Изменение количества/единицы позиции в корзине."""
    draft = await redis_client.get_order_draft(user.session_id)
    if not draft or not draft.get("matched_items"):
        raise HTTPException(status_code=404, detail="Cart is empty")
    items = draft["matched_items"]
    idx = _find_item_index(items, item_id)
    if idx < 0:
        raise HTTPException(status_code=404, detail="Item not found")

    old = MatchedItem.model_validate(items[idx])
    target_unit = payload.unit or old.raw_unit or old.base_unit
    re_matched = await catalog_matcher.match_order_async([
        RawItem(
            raw_name=old.catalog_name or old.raw_name,
            quantity=payload.quantity,
            unit=target_unit,
            note=old.note,
            target_sku_id=old.sku_id,
        )
    ])
    if not re_matched:
        raise HTTPException(status_code=422, detail="Failed to recalculate item")
    items[idx] = re_matched[0].model_dump()
    draft["matched_items"] = items
    _bump_draft_revision(draft)
    await redis_client.set_order_draft(user.session_id, draft)
    return _serialize_cart(draft)


@webapp_router.delete("/api/webapp/cart/items/{item_id}")
async def api_webapp_delete_item(
    item_id: str,
    user: WebAppUser = Depends(get_webapp_user),
) -> dict[str, Any]:
    """Удаление позиции из корзины."""
    draft = await redis_client.get_order_draft(user.session_id)
    if not draft or not draft.get("matched_items"):
        raise HTTPException(status_code=404, detail="Cart is empty")
    items = draft["matched_items"]
    idx = _find_item_index(items, item_id)
    if idx < 0:
        raise HTTPException(status_code=404, detail="Item not found")
    items.pop(idx)
    if not items:
        await redis_client.clear_order_draft(user.session_id)
        return _serialize_cart(None)
    draft["matched_items"] = items
    _bump_draft_revision(draft)
    await redis_client.set_order_draft(user.session_id, draft)
    return _serialize_cart(draft)


@webapp_router.post("/api/webapp/cart/ideal")
async def api_webapp_ideal_cart(user: WebAppUser = Depends(get_webapp_user)) -> dict[str, Any]:
    """Загрузка «Идеального заказа» в корзину."""
    ideal_items = await order_predictor.predict_ideal_order(user.session_id, top_k=6)
    if not ideal_items:
        raise HTTPException(status_code=404, detail="Order history is empty")
    draft = {
        "draft_id": str(uuid.uuid4()),
        "revision": 1,
        "status": "DRAFT",
        "raw_text": "[ИИ: Идеальный заказ]",
        "delivery_date": "Завтра",
        "matched_items": [it.model_dump() for it in ideal_items],
        "creator_user_id": user.telegram_user_id,
    }
    await redis_client.set_order_draft(user.session_id, draft)
    return _serialize_cart(draft)


@webapp_router.delete("/api/webapp/cart")
async def api_webapp_clear_cart(user: WebAppUser = Depends(get_webapp_user)) -> dict[str, Any]:
    """Полная очистка/отмена корзины."""
    await redis_client.clear_order_draft(user.session_id)
    return _serialize_cart(None)


@webapp_router.post("/api/webapp/orders/submit")
async def api_webapp_submit_order(
    payload: OrderSubmitPayload,
    user: WebAppUser = Depends(get_webapp_user),
) -> dict[str, Any]:
    """Оформление заказа из Mini App (атомарный Outbox + 1С/Битрикс24)."""
    draft = await redis_client.get_order_draft(user.session_id)
    if not draft or not draft.get("matched_items"):
        raise HTTPException(status_code=400, detail="Cart is empty")

    all_items = [MatchedItem.model_validate(it) for it in draft["matched_items"]]
    cart_changed, insufficient = await _sync_items_against_live_catalog(all_items)
    if cart_changed:
        draft["matched_items"] = [it.model_dump() for it in all_items]
        _bump_draft_revision(draft)
        await redis_client.set_order_draft(user.session_id, draft)
        raise HTTPException(status_code=409, detail="Catalog prices or stock updated; please review cart")
    if insufficient:
        raise HTTPException(status_code=400, detail="Insufficient stock for some items")

    valid_items = [
        it for it in all_items
        if it.sku_id
        and it.status != MatchStatus.NOT_FOUND
        and not it.is_out_of_stock
        and not it.quantity_invalid
        and not it.price_missing
    ]
    if not valid_items:
        raise HTTPException(status_code=400, detail="No valid recognized items in cart")

    delivery_date = payload.delivery_date or draft.get("delivery_date")
    total_amount = round(float(calculate_order_total(valid_items)), 2)
    resolved_dt = resolve_delivery_date(delivery_date)
    clean_cp = str(user.counterparty_1c_id or user.session_id).strip()[:128]
    items_1c = [
        {"sku_id": it.sku_id or "SKU-000", "name": it.catalog_name or it.raw_name, "qty": it.final_quantity, "unit": it.base_unit, "price": it.price}
        for it in valid_items
    ]
    fp = f"tma-{user.session_id}:{resolved_dt}:{[(i['sku_id'], i['qty']) for i in items_1c]}"
    idem_key = f"order-{hashlib.sha256(fp.encode()).hexdigest()[:16]}"
    dests: tuple[str, ...] = ("1C", "BITRIX24") if settings.BITRIX_WEBHOOK_URL else ("1C",)

    order_rec, outbox_entries = await db.save_order_with_outbox(
        session_id=user.session_id,
        platform="telegram",
        platform_user_id=user.telegram_user_id,
        raw_text=draft.get("raw_text", ""),
        delivery_date=delivery_date,
        items_data=[it.model_dump() for it in valid_items],
        total_amount=total_amount,
        status="Отправка в учетные системы",
        outbox_payload={
            "session_id": user.session_id,
            "client_id": clean_cp,
            "items": items_1c,
            "delivery_date": resolved_dt,
            "total_amount": total_amount,
            "raw_text": draft.get("raw_text", ""),
            "completed_docs": [],
            "idempotency_key": idem_key,
            "platform": "telegram",
            "chat_id": user.telegram_user_id,
        },
        destinations=dests,
    )

    await redis_client.clear_order_draft(user.session_id)

    async def _bg_dispatch() -> None:
        try:
            res = await integrations_service.send_order(
                session_id=user.session_id,
                valid_items=valid_items,
                delivery_date=delivery_date,
                raw_text=draft.get("raw_text", ""),
                order_id=order_rec.id,
                platform="telegram",
                chat_id=user.telegram_user_id,
                counterparty_1c_id=user.counterparty_1c_id,
                precreated_outbox=outbox_entries,
            )
            await db.update_order_doc_number(order_rec.id, res.document_number, res.state)
        except Exception as exc:
            logger.error("Фоновая выгрузка заказа #%s из Mini App завершилась с ошибкой: %s", order_rec.id, exc)

    if (settings.APP_ENV or "").lower().strip() == "test":
        result = await integrations_service.send_order(
            session_id=user.session_id,
            valid_items=valid_items,
            delivery_date=delivery_date,
            raw_text=draft.get("raw_text", ""),
            order_id=order_rec.id,
            platform="telegram",
            chat_id=user.telegram_user_id,
            counterparty_1c_id=user.counterparty_1c_id,
            precreated_outbox=outbox_entries,
        )
        await db.update_order_doc_number(order_rec.id, result.document_number, result.state)
        return {
            "status": result.status,
            "document_number": result.document_number,
            "state": result.state,
            "is_outbox": result.is_outbox,
            "total_amount": total_amount,
        }

    spawn_background_task(_bg_dispatch())
    return {
        "status": "QUEUED",
        "document_number": f"ORDER-{order_rec.id}",
        "state": "Отправка в учетные системы",
        "is_outbox": True,
        "total_amount": total_amount,
    }


@webapp_router.get("/api/webapp/orders")
async def api_webapp_orders(user: WebAppUser = Depends(get_webapp_user)) -> dict[str, Any]:
    """История заказов клиента из БД/Outbox."""
    orders = await db.get_user_orders_summary(user.session_id, limit=20)
    return {"orders": orders}


@webapp_router.delete("/api/webapp/orders/{order_id}")
async def api_webapp_delete_order(
    order_id: int,
    user: WebAppUser = Depends(get_webapp_user),
) -> dict[str, str]:
    """Удаление заказа клиента из истории и снятие с очереди Outbox."""
    ok = await db.delete_user_order(user.session_id, order_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Order not found")
    return {"status": "ok"}


@webapp_router.post("/api/webapp/orders/{order_id}/repeat")
async def api_webapp_repeat_order(
    order_id: int,
    user: WebAppUser = Depends(get_webapp_user),
) -> dict[str, Any]:
    """Повтор прошлого заказа: загружает его позиции в текущую корзину."""
    import json

    async with db.async_session_factory() as session:
        order = await session.get(db.OrderRecord, order_id)
        if not order or order.session_id != user.session_id:
            raise HTTPException(status_code=404, detail="Order not found")
        try:
            raw_items = json.loads(order.items_json) if order.items_json else []
        except (ValueError, TypeError):
            raw_items = []

    if not raw_items:
        raise HTTPException(status_code=422, detail="Order has no items to repeat")

    matched = [MatchedItem.model_validate(it) for it in raw_items]
    draft = {
        "draft_id": str(uuid.uuid4()),
        "revision": 1,
        "status": "DRAFT",
        "raw_text": order.raw_text or "[Повтор заказа]",
        "delivery_date": order.delivery_date,
        "matched_items": [it.model_dump() for it in matched],
        "creator_user_id": user.telegram_user_id,
    }
    await redis_client.set_order_draft(user.session_id, draft)
    return _serialize_cart(draft)
