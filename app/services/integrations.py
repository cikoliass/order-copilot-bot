import asyncio
import hashlib
import html
import json
import logging
import re
import uuid
from typing import Any, Optional
import httpx
from pydantic import BaseModel
from app.core.config import settings
from app.core.database import (
    claim_outbox_entries,
    create_outbox_entry,
    mark_outbox_failure,
    mark_outbox_success,
    renew_outbox_lease,
    update_order_doc_number,
)
from app.core.dates import resolve_delivery_date
from app.core.http import get_http_client
from app.core.security import sanitize_error_msg as _sanitize_error_msg
from app.services.dispatcher import dispatcher
from app.services.schemas import (
    MatchedItem,
    OutboundMessage,
    extract_chat_id_from_session,
    extract_platform_from_session,
)

logger = logging.getLogger(__name__)

B24_DOC_PREFIX = "Б24-"
B24_PENDING_PREFIX = "Б24-PENDING-"
B24_DISABLED_MARKER = "Б24-DISABLED"
OUTBOX_BATCH_LIMIT = 5
OUTBOX_LEADER_LOCK_TTL_SEC = 300
OUTBOX_FAILED_ORDER_STATUS = "Ошибка выгрузки в 1С/Битрикс24 (требуется ручная обработка)"

_WHITESPACE_CTRL_RE = re.compile(r"[\r\n\t]+")


class IntegrationResult(BaseModel):
    status: str
    document_number: str
    state: str
    is_outbox: bool = False
    details: Optional[str] = None


class BitrixProductRowsError(RuntimeError):
    """Исключение при сбое привязки товаров к уже созданной сделке Битрикс24."""

    def __init__(self, deal_id: int, message: str) -> None:
        super().__init__(message)
        self.deal_id = deal_id


class IntegrationsService:
    """Сервис отправки заказов в 1С и CRM Битрикс24 с транзакционным Outbox-фоллбэком."""

    async def _send_to_1c(
        self,
        client_id: str,
        items: list[dict[str, Any]],
        delivery_date: Optional[str],
        idempotency_key: Optional[str] = None,
    ) -> str:
        """Отправка заказа в боевую 1С: OData REST API -> веб-клиент 1С -> HTTP-сервис 1С."""
        clean_cp = str(client_id or "").strip()
        odata_url = (settings.ONEC_ODATA_URL or "").strip()
        if odata_url:
            from app.services.client_1c_odata import create_1c_order_odata

            try:
                return await create_1c_order_odata(
                    items=items,
                    client_name=clean_cp,
                    delivery_date=delivery_date,
                    counterparty_guid=clean_cp,
                    idempotency_key=idempotency_key,
                )
            except Exception as odata_err:
                if not (getattr(settings, "USE_1C_WEB", False) and (settings.ONEC_WEB_URL or "").strip()) and not (settings.ONEC_URL or "").strip():
                    raise
                logger.warning("1С OData вернул ошибку, переключаюсь на резервный канал 1С: %s", _sanitize_error_msg(odata_err))

        web_url = (settings.ONEC_WEB_URL or "").strip()
        if getattr(settings, "USE_1C_WEB", False) and web_url:
            from app.services.client_1c_web import create_1c_order_web

            return await create_1c_order_web(
                items=items,
                client_name=clean_cp,
                warehouse_name="Склад бытовой техники",
                comment=f"Заказ Co-Pilot: клиент {client_id}, доставка {delivery_date or 'По регламенту'}",
                delivery_date=delivery_date,
                timeout_sec=settings.ONEC_TIMEOUT_SEC,
            )

        target_url = (settings.ONEC_URL or "").strip()
        if not target_url or "mock-1c" in target_url.lower():
            raise RuntimeError("Боевой транспорт 1С не настроен (ONEC_ODATA_URL / ONEC_WEB_URL / ONEC_URL)")

        payload = {
            "client_id": client_id,
            "delivery_date": delivery_date or "Как можно скорее",
            "items": items,
            "idempotency_key": idempotency_key,
        }
        auth = (settings.ONEC_USER, settings.ONEC_PASSWORD) if settings.ONEC_USER and settings.ONEC_PASSWORD else None
        headers = {"X-Idempotency-Key": idempotency_key} if idempotency_key else {}

        client = get_http_client(timeout=settings.ONEC_TIMEOUT_SEC)
        resp = await asyncio.wait_for(
            client.post(target_url, json=payload, auth=auth, headers=headers, timeout=settings.ONEC_TIMEOUT_SEC),
            timeout=settings.ONEC_TIMEOUT_SEC,
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"1C вернула HTTP {resp.status_code}: {resp.text}")

        data = resp.json()
        if not (doc_num := data.get("document_number")):
            raise RuntimeError("1С не вернула номер созданного документа")
        return str(doc_num)

    async def _send_to_bitrix24(
        self,
        client_id: str,
        items: list[dict[str, Any]],
        delivery_date: Optional[str],
        total_amount: float,
        existing_deal_id: Optional[int] = None,
    ) -> str:
        """Отправка заказа в CRM Битрикс24 (Создание сделки crm.deal.add + привязка товаров)."""
        webhook_url = settings.BITRIX_WEBHOOK_URL
        if not webhook_url:
            return B24_DISABLED_MARKER

        lines_text: list[str] = []
        product_rows: list[dict[str, Any]] = []
        for it in items:
            sku = it.get("sku_id", "SKU-000")
            name = it.get("name", "Товар")
            unit = it.get("unit", "шт")
            qty, price = float(it.get("qty", 1.0)), float(it.get("price", 0.0))
            lines_text.append(
                f"• [{html.escape(str(sku))}] <b>{html.escape(str(name))}</b>: "
                f"{qty:g} {html.escape(str(unit))} × {price:g} ₽ = {qty * price:,.2f} ₽"
            )

            row_data: dict[str, Any] = {"PRODUCT_NAME": f"[{sku}] {name}", "PRICE": price, "QUANTITY": qty}
            if str(sku).startswith("B24-") and str(sku).split("-")[-1].isdigit():
                row_data["PRODUCT_ID"] = int(str(sku).split("-")[-1])
            product_rows.append(row_data)

        comments = (
            f"<b>Клиент (ID/Канал):</b> {html.escape(str(client_id))}<br>"
            f"<b>Дата доставки:</b> {html.escape(str(delivery_date or 'Как можно скорее'))}<br><br>"
            f"<b>Состав заказа:</b><br>" + "<br>".join(lines_text)
        )
        deal_payload = {
            "fields": {
                "TITLE": f"Заказ Co-Pilot от {client_id}",
                "OPPORTUNITY": round(total_amount, 2),
                "CURRENCY_ID": "RUB",
                "COMMENTS": comments,
            }
        }

        base_b24 = webhook_url.rstrip("/")
        client = get_http_client(timeout=settings.BITRIX_TIMEOUT_SEC)

        deal_id = existing_deal_id
        if not deal_id:
            deal_resp = await asyncio.wait_for(
                client.post(f"{base_b24}/crm.deal.add.json", json=deal_payload, timeout=settings.BITRIX_TIMEOUT_SEC),
                timeout=settings.BITRIX_TIMEOUT_SEC,
            )
            if deal_resp.status_code not in (200, 201):
                raise RuntimeError(f"Битрикс24 crm.deal.add вернул HTTP {deal_resp.status_code}")
            deal_data = deal_resp.json()
            deal_id = deal_data.get("result")
            if not deal_id:
                raise RuntimeError(f"Ошибка создания сделки Битрикс24: {deal_data.get('error_description') or deal_data}")

        if product_rows:
            rows_url = f"{base_b24}/crm.deal.productrows.set.json"
            try:
                rows_resp = await asyncio.wait_for(
                    client.post(
                        rows_url,
                        json={"id": deal_id, "rows": product_rows},
                        timeout=settings.BITRIX_TIMEOUT_SEC,
                    ),
                    timeout=settings.BITRIX_TIMEOUT_SEC,
                )
                if rows_resp.status_code not in (200, 201) or "error" in rows_resp.json():
                    raise BitrixProductRowsError(int(deal_id), f"Ошибка привязки товаров к сделке Б24-{deal_id}: {rows_resp.text}")
            except BitrixProductRowsError:
                raise
            except (httpx.HTTPError, TimeoutError, ValueError) as exc:
                raise BitrixProductRowsError(int(deal_id), f"Сбой привязки товаров к сделке Б24-{deal_id}: {exc}") from exc

        return f"{B24_DOC_PREFIX}{deal_id}"

    async def _dispatch_destinations(
        self,
        client_id: str,
        items: list[dict[str, Any]],
        delivery_date: Optional[str],
        total_amount: float,
        completed_docs: Optional[list[str]] = None,
        idempotency_key: Optional[str] = None,
        destination_filter: str = "ALL",
    ) -> tuple[list[str], list[str]]:
        docs = list(completed_docs or [])
        errors: list[str] = []
        dest_upper = (destination_filter or "ALL").upper().strip()

        need_1c = dest_upper in ("ALL", "1C") and not any(not str(d).startswith(B24_DOC_PREFIX) for d in docs)
        has_completed_b24 = any(
            str(d).startswith(B24_DOC_PREFIX) and not str(d).startswith(B24_PENDING_PREFIX)
            for d in docs
        )
        need_b24 = dest_upper in ("ALL", "BITRIX24") and not has_completed_b24

        pending_deal_id: Optional[int] = None
        if need_b24:
            for d in list(docs):
                if str(d).startswith(B24_PENDING_PREFIX):
                    raw_id = str(d).replace(B24_PENDING_PREFIX, "").strip()
                    if raw_id.isdigit():
                        pending_deal_id = int(raw_id)
                        docs.remove(d)
                    break

        async def _run_1c() -> tuple[Optional[str], Optional[str]]:
            try:
                return await self._send_to_1c(client_id, items, delivery_date, idempotency_key=idempotency_key), None
            except Exception as exc:
                sanitized_err = _sanitize_error_msg(exc)
                logger.warning("Сбой отправки заказа в 1С: %s", sanitized_err)
                return None, f"1C: {sanitized_err}"

        async def _run_b24() -> tuple[Optional[str], Optional[str]]:
            try:
                doc_b24 = await self._send_to_bitrix24(
                    client_id, items, delivery_date, total_amount, existing_deal_id=pending_deal_id
                )
                return (doc_b24 if doc_b24 != B24_DISABLED_MARKER else None), None
            except BitrixProductRowsError as b24_row_err:
                sanitized_err = _sanitize_error_msg(b24_row_err)
                logger.warning("Сделка Б24-%d создана, но товары не привязаны: %s", b24_row_err.deal_id, sanitized_err)
                return f"{B24_PENDING_PREFIX}{b24_row_err.deal_id}", f"Битрикс24: {sanitized_err}"
            except Exception as exc:
                sanitized_err = _sanitize_error_msg(exc)
                logger.warning("Сбой отправки заказа в Битрикс24: %s", sanitized_err)
                return None, f"Битрикс24: {sanitized_err}"

        tasks = []
        if need_1c:
            tasks.append(_run_1c())
        if need_b24:
            tasks.append(_run_b24())

        if tasks:
            results = await asyncio.gather(*tasks)
            for doc_res, err_res in results:
                if doc_res:
                    docs.append(doc_res)
                if err_res:
                    errors.append(err_res)

        return docs, errors

    async def send_order(
        self,
        session_id: str,
        valid_items: list[MatchedItem],
        delivery_date: Optional[str] = None,
        raw_text: str = "",
        order_id: Optional[int] = None,
        platform: str = "telegram",
        chat_id: str = "",
        counterparty_1c_id: Optional[str] = None,
        precreated_outbox: Optional[list[Any]] = None,
    ) -> IntegrationResult:
        """Единая точка выгрузки подтвержденного заказа с атомарным Outbox-фоллбэком."""
        resolved_date = resolve_delivery_date(delivery_date)
        clean_date = (resolved_date or "Как можно скорее")[:100]
        clean_client_id = _WHITESPACE_CTRL_RE.sub(" ", str(session_id))[:128].strip()
        items_1c = [
            {
                "sku_id": it.sku_id or "SKU-000",
                "name": it.catalog_name or it.raw_name,
                "qty": it.final_quantity,
                "unit": it.base_unit,
                "price": it.price,
            }
            for it in valid_items
        ]
        total_amount = sum(it.total_sum for it in valid_items)
        raw_cp_id = str(counterparty_1c_id).strip() if counterparty_1c_id else ""
        if not raw_cp_id and not settings.REQUIRE_CLIENT_AUTH:
            raw_cp_id = (settings.DEFAULT_1C_COUNTERPARTY_GUID or "").strip()
        client_id = raw_cp_id or clean_client_id

        unique_token = f"order-{order_id}" if order_id is not None else f"sess-{clean_client_id}"
        items_fingerprint = f"{unique_token}:{clean_client_id}:{clean_date}:{[(i['sku_id'], i['qty']) for i in items_1c]}"
        idempotency_key = f"order-{hashlib.sha256(items_fingerprint.encode()).hexdigest()[:16]}"

        doc_numbers, errors = await self._dispatch_destinations(
            client_id, items_1c, clean_date, total_amount, idempotency_key=idempotency_key
        )

        if precreated_outbox:
            err_1c = next((e for e in errors if e.startswith("1C:")), None)
            err_b24 = next((e for e in errors if e.startswith("Битрикс24:")), None)
            base_payload = {
                "session_id": session_id,
                "client_id": client_id,
                "items": items_1c,
                "delivery_date": resolved_date,
                "total_amount": total_amount,
                "raw_text": raw_text,
                "completed_docs": doc_numbers,
                "idempotency_key": idempotency_key,
                "order_id": order_id,
                "platform": platform,
                "chat_id": chat_id,
            }
            first_failed_id: Optional[int] = None
            for ob in precreated_outbox:
                ob_dest = (getattr(ob, "destination", "") or "").upper()
                ob_err = err_1c if ob_dest == "1C" else (err_b24 if ob_dest == "BITRIX24" else ("; ".join(errors) if errors else None))
                if ob_err:
                    first_failed_id = first_failed_id or ob.id
                    await mark_outbox_failure(
                        ob.id,
                        ob_err,
                        backoff_seconds=1,
                        updated_payload=base_payload,
                        lease_token=getattr(ob, "lease_token", None),
                    )
                else:
                    await mark_outbox_success(ob.id, lease_token=getattr(ob, "lease_token", None))

            if doc_numbers and not errors:
                has_b24 = any(str(d).startswith(B24_DOC_PREFIX) for d in doc_numbers)
                state_text = "Заказ успешно создан (1С + Битрикс24)" if has_b24 else "Заказ успешно создан (1С)"
                return IntegrationResult(
                    status="success",
                    document_number=" / ".join(doc_numbers),
                    state=state_text,
                )

            err_summary = "; ".join(errors) if errors else "Неизвестный сбой интеграции"
            display_num = doc_numbers[0] if doc_numbers else f"OUTBOX-{first_failed_id or order_id or 0}"
            return IntegrationResult(
                status="accepted",
                document_number=display_num,
                state="Сохранено в очереди Outbox",
                is_outbox=True,
                details=err_summary,
            )

        if doc_numbers and not errors:
            has_b24 = any(str(d).startswith(B24_DOC_PREFIX) for d in doc_numbers)
            state_text = "Заказ успешно создан (1С + Битрикс24)" if has_b24 else "Заказ успешно создан (1С)"
            return IntegrationResult(
                status="success",
                document_number=" / ".join(doc_numbers),
                state=state_text,
            )

        err_summary = "; ".join(errors) if errors else "Неизвестный сбой интеграции"
        outbox_payload = {
            "session_id": session_id,
            "client_id": client_id,
            "items": items_1c,
            "delivery_date": resolved_date,
            "total_amount": total_amount,
            "raw_text": raw_text,
            "completed_docs": doc_numbers,
            "idempotency_key": idempotency_key,
            "order_id": order_id,
            "platform": platform,
            "chat_id": chat_id,
        }
        dest = "ALL" if not doc_numbers else ("1C" if "1C" in err_summary else "BITRIX24")
        outbox_entry = await create_outbox_entry(
            session_id=session_id,
            destination=dest,
            payload=outbox_payload,
            order_id=order_id,
            last_error=err_summary,
        )

        logger.warning(
            "Заказ сохранен в локальную очередь Outbox (id=%d) из-за сбоя внешних систем: %s",
            outbox_entry.id,
            err_summary,
        )
        display_num = doc_numbers[0] if doc_numbers else f"OUTBOX-{outbox_entry.id}"

        return IntegrationResult(
            status="accepted",
            document_number=display_num,
            state="Сохранено в очереди Outbox",
            is_outbox=True,
            details=err_summary,
        )


integrations_service = IntegrationsService()


async def _mark_order_outbox_failed(entry_id: int, order_id: Optional[int]) -> None:
    if not order_id:
        return
    try:
        await update_order_doc_number(order_id, f"OUTBOX-FAILED-{entry_id}", OUTBOX_FAILED_ORDER_STATUS)
    except Exception as upd_err:
        logger.warning("Не удалось обновить статус FAILED для OrderRecord #%s: %s", order_id, upd_err)


async def _handle_outbox_delivered(
    entry_id: int,
    session_id: str,
    payload: dict[str, Any],
    order_id: Optional[int],
    docs: list[str],
    total_amount: float,
    delivery_date: Optional[str],
    lease_token: Optional[str] = None,
) -> None:
    if not await mark_outbox_success(entry_id, lease_token=lease_token):
        logger.warning("Outbox entry %d: аренда истекла или перехвачена другим воркером", entry_id)
        return
    final_doc_num = " / ".join(docs)
    logger.info("Outbox entry %d успешно отправлен: %s", entry_id, final_doc_num)

    if order_id:
        try:
            await update_order_doc_number(order_id, final_doc_num, "Заказ успешно создан (1С + Битрикс24)")
        except Exception as upd_err:
            logger.warning("Не удалось обновить OrderRecord #%s: %s", order_id, upd_err)

    platform = payload.get("platform") or extract_platform_from_session(session_id)
    chat_id = payload.get("chat_id") or extract_chat_id_from_session(session_id)
    if platform and chat_id:
        try:
            text_notify = (
                f"📦 <b>Заказ из очереди успешно зарегистрирован в 1С!</b>\n\n"
                f"📄 <b>Номер документа:</b> <code>{html.escape(final_doc_num)}</code>\n"
                f"💰 <b>Сумма:</b> {total_amount:,.2f} ₽\n"
                f"📅 <b>Дата доставки:</b> {html.escape(delivery_date or 'По регламенту')}"
            )
            await dispatcher.send(OutboundMessage(platform=platform, chat_id=chat_id, text=text_notify))
        except Exception as notify_err:
            logger.warning("Не удалось отправить клиенту уведомление об Outbox: %s", notify_err)


async def _process_outbox_entry(entry: Any) -> None:
    payload: Optional[dict[str, Any]] = None
    lease_token = getattr(entry, "lease_token", None)
    try:
        payload = json.loads(entry.payload_json)
        client_id = payload.get("client_id", entry.session_id)
        items = payload.get("items", [])
        delivery_date = payload.get("delivery_date")
        total_amount = float(payload.get("total_amount", 0.0))
        completed_docs = payload.get("completed_docs", [])
        idempotency_key = payload.get("idempotency_key")
        order_id = payload.get("order_id") or entry.order_id
        destination_filter = getattr(entry, "destination", "ALL") or "ALL"

        docs, errors = await integrations_service._dispatch_destinations(
            client_id,
            items,
            delivery_date,
            total_amount,
            completed_docs,
            idempotency_key=idempotency_key,
            destination_filter=destination_filter,
        )
        payload["completed_docs"] = docs

        if not errors:
            await _handle_outbox_delivered(
                entry.id,
                entry.session_id,
                payload,
                order_id,
                docs,
                total_amount,
                delivery_date,
                lease_token=lease_token,
            )
        else:
            exhausted = await mark_outbox_failure(
                entry.id, "; ".join(errors), updated_payload=payload, lease_token=lease_token
            )
            if exhausted:
                await _mark_order_outbox_failed(entry.id, order_id)
    except Exception as entry_err:
        safe_entry_err = _sanitize_error_msg(entry_err)
        logger.error("Сбой обработки Outbox entry #%d: %s", entry.id, safe_entry_err)
        try:
            exhausted = await mark_outbox_failure(
                entry.id, f"Ошибка обработки записи: {safe_entry_err}", lease_token=lease_token
            )
            if exhausted:
                order_id = payload.get("order_id") if isinstance(payload, dict) else entry.order_id
                await _mark_order_outbox_failed(entry.id, order_id)
        except Exception as fatal_err:
            logger.critical("Не удалось зафиксировать сбой Outbox #%d: %s", entry.id, _sanitize_error_msg(fatal_err))


async def run_outbox_worker() -> None:
    """Фоновый воркер Outbox Pattern с сохранением completed_docs, защитой от split-brain и уведомлением клиента."""
    logger.info("Outbox воркер успешно запущен с интервалом %d сек.", settings.OUTBOX_POLL_INTERVAL_SEC)
    from app.core.redis_client import redis_client

    while True:
        try:
            await asyncio.sleep(settings.OUTBOX_POLL_INTERVAL_SEC)
            leader_ttl = max(
                OUTBOX_LEADER_LOCK_TTL_SEC,
                int(OUTBOX_BATCH_LIMIT * (settings.ONEC_TIMEOUT_SEC + settings.BITRIX_TIMEOUT_SEC + 30)),
            )
            lock_token = str(uuid.uuid4())
            acquired = await redis_client.acquire_lock(
                "outbox_worker_leader", timeout=leader_ttl, lock_token=lock_token
            )
            if not acquired:
                continue

            try:
                entries = await claim_outbox_entries(limit=OUTBOX_BATCH_LIMIT)
                if not entries:
                    continue

                logger.info("Outbox воркер обрабатывает %d зависших заказов...", len(entries))
                per_entry_lease = max(300, int(settings.ONEC_TIMEOUT_SEC + settings.BITRIX_TIMEOUT_SEC + 60))
                for entry in entries:
                    if not await renew_outbox_lease(
                        entry.id, lease_seconds=per_entry_lease, lease_token=getattr(entry, "lease_token", None)
                    ):
                        continue
                    await _process_outbox_entry(entry)
            finally:
                await redis_client.release_lock("outbox_worker_leader", lock_token=lock_token)
        except asyncio.CancelledError:
            logger.info("Outbox воркер остановлен.")
            break
        except Exception as exc:
            logger.error("Непредвиденная ошибка в Outbox воркере: %s", _sanitize_error_msg(exc))
