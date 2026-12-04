import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Optional
from sqlalchemy import Boolean, DateTime, Float, Integer, String, Text, select, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.sql import Select
from app.core.config import settings
from app.core.security import escape_like_wildcards, sanitize_error_msg

logger = logging.getLogger(__name__)

OUTBOX_LEASE_SECONDS = 300
DEFAULT_OUTBOX_BACKOFF_SECONDS = 60
MAX_OUTBOX_BACKOFF_EXPONENT = 5
SQLITE_BUSY_TIMEOUT_SECONDS = 30

_SQLITE_ORDERS_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("session_id", "VARCHAR(128) DEFAULT ''"),
    ("platform", "VARCHAR(32) DEFAULT 'telegram'"),
    ("platform_user_id", "VARCHAR(128) DEFAULT ''"),
    ("telegram_user_id", "VARCHAR(64) DEFAULT NULL"),
    ("total_amount", "FLOAT DEFAULT 0.0"),
)

_is_sqlite = "sqlite" in settings.DATABASE_URL
_connect_args: dict[str, Any] = {"timeout": SQLITE_BUSY_TIMEOUT_SECONDS} if _is_sqlite else {}
engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,
    pool_pre_ping=not _is_sqlite,
    connect_args=_connect_args,
)
async_session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class ClientBinding(Base):
    """Справочник авторизованных контрагентов HoReCa (привязка мессенджера к ИНН и карточке 1С)."""
    __tablename__ = "client_bindings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(32), index=True)
    platform_user_id: Mapped[str] = mapped_column(String(128), index=True)
    counterparty_name: Mapped[str] = mapped_column(String(255), default="")
    inn: Mapped[str] = mapped_column(String(12), index=True, default="")
    counterparty_1c_id: Mapped[str] = mapped_column(String(64), default="")
    b24_company_id: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class OrderRecord(Base):
    """Журнал оформленных заказов клиентов во всех каналах."""
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True, default="")
    platform: Mapped[str] = mapped_column(String(32), index=True, default="telegram")
    platform_user_id: Mapped[str] = mapped_column(String(128), index=True, default="")
    telegram_user_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, default=None)
    raw_text: Mapped[str] = mapped_column(Text)
    delivery_date: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    items_json: Mapped[str] = mapped_column(Text)
    total_amount: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(255), default="CONFIRMED")
    document_number_1c: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class OrderOutbox(Base):
    """Транзакционный Outbox для гарантированной доставки заказов в 1С и Битрикс24 при сбоях сети."""
    __tablename__ = "order_outbox"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    destination: Mapped[str] = mapped_column(String(32), default="ALL")
    payload_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="PENDING", index=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, default=10)
    lease_token: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
    next_retry_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)


def _migrate_sqlite_schema(sync_conn: Connection) -> None:
    """Автоматическая миграция для SQLite при наличии старой структуры таблиц."""
    if sync_conn.dialect.name != "sqlite":
        return
    result = sync_conn.execute(text("PRAGMA table_info(orders)"))
    existing_columns = {row[1] for row in result.fetchall()}
    if existing_columns:
        for col_name, col_def in _SQLITE_ORDERS_MIGRATIONS:
            if col_name not in existing_columns:
                sync_conn.execute(text(f"ALTER TABLE orders ADD COLUMN {col_name} {col_def}"))

    outbox_res = sync_conn.execute(text("PRAGMA table_info(order_outbox)"))
    outbox_cols = {row[1] for row in outbox_res.fetchall()}
    if outbox_cols and "lease_token" not in outbox_cols:
        sync_conn.execute(text("ALTER TABLE order_outbox ADD COLUMN lease_token VARCHAR(64) DEFAULT NULL"))


async def init_db() -> None:
    """Инициализация таблиц базы данных и безопасная миграция колонок."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_migrate_sqlite_schema)


async def get_client_binding(platform: str, platform_user_id: str) -> Optional[ClientBinding]:
    """Поиск привязки B2B-контрагента по платформе и ID пользователя."""
    async with async_session_factory() as session:
        stmt = select(ClientBinding).where(
            ClientBinding.platform == platform,
            ClientBinding.platform_user_id == str(platform_user_id),
            ClientBinding.is_active.is_(True),
        )
        result = await session.execute(stmt)
        return result.scalars().first()


async def get_counterparty_user_ids(platform: str, platform_user_id: str) -> set[str]:
    """Возвращает ID всех активных пользователей того же подтвержденного контрагента на платформе."""
    uid = str(platform_user_id).strip()
    if not uid:
        return set()
    async with async_session_factory() as session:
        stmt = select(ClientBinding).where(
            ClientBinding.platform == platform,
            ClientBinding.platform_user_id == uid,
            ClientBinding.is_active.is_(True),
        )
        binding = (await session.execute(stmt)).scalars().first()
        if not binding:
            return set()

        cp_1c = (binding.counterparty_1c_id or "").strip()
        inn = (binding.inn or "").strip()
        b24_id = binding.b24_company_id or 0

        if cp_1c:
            peer_stmt = select(ClientBinding.platform_user_id).where(
                ClientBinding.platform == platform,
                ClientBinding.counterparty_1c_id == cp_1c,
                ClientBinding.is_active.is_(True),
            )
        elif inn:
            peer_stmt = select(ClientBinding.platform_user_id).where(
                ClientBinding.platform == platform,
                ClientBinding.inn == inn,
                ClientBinding.is_active.is_(True),
            )
        elif b24_id > 0:
            peer_stmt = select(ClientBinding.platform_user_id).where(
                ClientBinding.platform == platform,
                ClientBinding.b24_company_id == b24_id,
                ClientBinding.is_active.is_(True),
            )
        else:
            return {uid}

        rows = (await session.execute(peer_stmt)).scalars().all()
        return {str(r) for r in rows if r} | {uid}


async def save_order(
    session_id: str,
    platform: str,
    platform_user_id: str,
    raw_text: str,
    delivery_date: Optional[str],
    items_data: list[dict[str, Any]],
    total_amount: float,
    status: str,
    document_number_1c: Optional[str] = None,
) -> OrderRecord:
    """Сохранение зарегистрированного заказа."""
    async with async_session_factory() as session:
        record = OrderRecord(
            session_id=session_id,
            platform=platform,
            platform_user_id=platform_user_id,
            # Сохраняем telegram_user_id строго для платформы telegram, избегая загрязнения схемы чужими ID
            telegram_user_id=platform_user_id if platform == "telegram" else None,
            raw_text=raw_text or "",
            delivery_date=delivery_date,
            items_json=json.dumps(items_data, ensure_ascii=False),
            total_amount=total_amount,
            status=status,
            document_number_1c=document_number_1c,
        )
        session.add(record)
        await session.commit()
        await session.refresh(record)
        return record


async def save_order_with_outbox(
    session_id: str,
    platform: str,
    platform_user_id: str,
    raw_text: str,
    delivery_date: Optional[str],
    items_data: list[dict[str, Any]],
    total_amount: float,
    status: str,
    outbox_payload: dict[str, Any],
    destinations: tuple[str, ...] = ("1C", "BITRIX24"),
    document_number_1c: Optional[str] = None,
) -> tuple[OrderRecord, list[OrderOutbox]]:
    """Атомарное сохранение заказа и Outbox-задач по каналам доставки в одной транзакции БД."""
    async with async_session_factory() as session:
        record = OrderRecord(
            session_id=session_id,
            platform=platform,
            platform_user_id=platform_user_id,
            telegram_user_id=platform_user_id if platform == "telegram" else None,
            raw_text=raw_text or "",
            delivery_date=delivery_date,
            items_json=json.dumps(items_data, ensure_ascii=False),
            total_amount=total_amount,
            status=status,
            document_number_1c=document_number_1c,
        )
        session.add(record)
        await session.flush()

        payload_copy = dict(outbox_payload)
        payload_copy["order_id"] = record.id
        serialized = json.dumps(payload_copy, ensure_ascii=False)
        now = _utcnow()
        future_retry = datetime.fromtimestamp(now.timestamp() + OUTBOX_LEASE_SECONDS, tz=timezone.utc)

        entries: list[OrderOutbox] = []
        for dest in destinations:
            entry = OrderOutbox(
                order_id=record.id,
                session_id=session_id,
                destination=dest,
                payload_json=serialized,
                status="PROCESSING",
                retry_count=0,
                next_retry_at=future_retry,
            )
            session.add(entry)
            entries.append(entry)

        await session.commit()
        await session.refresh(record)
        for entry in entries:
            await session.refresh(entry)
        return record, entries


async def update_order_status_by_document_number(target_doc: str, new_status: str) -> Optional[OrderRecord]:
    """Точный поиск заказа по номеру документа 1С/Б24 и атомарное обновление его статуса."""
    safe_target = escape_like_wildcards(target_doc)
    async with async_session_factory() as session:
        stmt = (
            select(OrderRecord)
            .where(
                (OrderRecord.document_number_1c == target_doc)
                | (OrderRecord.document_number_1c.like(f"{safe_target} / %", escape="\\"))
                | (OrderRecord.document_number_1c.like(f"% / {safe_target}", escape="\\"))
                | (OrderRecord.document_number_1c.like(f"% / {safe_target} / %", escape="\\"))
            )
            .order_by(OrderRecord.id.desc())
        )
        result = await session.execute(stmt)
        order = result.scalars().first()
        if not order:
            return None
        order.status = new_status
        await session.commit()
        return order


async def create_outbox_entry(
    session_id: str,
    destination: str,
    payload: dict[str, Any],
    order_id: Optional[int] = None,
    last_error: Optional[str] = None,
) -> OrderOutbox:
    """Добавление заказа в транзакционную очередь Outbox при недоступности учетных систем."""
    async with async_session_factory() as session:
        entry = OrderOutbox(
            order_id=order_id,
            session_id=session_id,
            destination=destination,
            payload_json=json.dumps(payload, ensure_ascii=False),
            status="PENDING",
            retry_count=0,
            last_error=last_error,
            next_retry_at=_utcnow(),
        )
        session.add(entry)
        await session.commit()
        await session.refresh(entry)
        return entry


def _pending_outbox_query(now: datetime, limit: int) -> Select[tuple[OrderOutbox]]:
    return (
        select(OrderOutbox)
        .where(
            OrderOutbox.status.in_(["PENDING", "FAILED", "PROCESSING"]),
            OrderOutbox.retry_count < OrderOutbox.max_retries,
            OrderOutbox.next_retry_at <= now,
        )
        .order_by(OrderOutbox.next_retry_at.asc(), OrderOutbox.id.asc())
        .limit(limit)
    )


async def get_pending_outbox_entries(limit: int = 50) -> list[OrderOutbox]:
    """Получение ожидающих отправки задач Outbox, готовых к повтору."""
    now = _utcnow()
    async with async_session_factory() as session:
        result = await session.execute(_pending_outbox_query(now, limit))
        return list(result.scalars().all())


async def claim_outbox_entries(limit: int = 20) -> list[OrderOutbox]:
    """
    Атомарный захват задач Outbox с переводом в статус PROCESSING для исключения дублирования между воркерами.
    Использует условный CAS UPDATE для атомарности в том числе в SQLite.
    Устанавливает таймаут аренды (lease timeout) на 5 минут в next_retry_at на случай сбоя или перезапуска воркера.
    """
    now = _utcnow()
    lease_until = datetime.fromtimestamp(now.timestamp() + OUTBOX_LEASE_SECONDS, tz=timezone.utc)
    claimed: list[OrderOutbox] = []
    async with async_session_factory() as session:
        stmt = _pending_outbox_query(now, limit)
        if not _is_sqlite:
            stmt = stmt.with_for_update(skip_locked=True)
        result = await session.execute(stmt)
        candidates = list(result.scalars().all())
        for cand in candidates:
            lease_tok = str(uuid.uuid4())
            cas_stmt = (
                update(OrderOutbox)
                .where(
                    OrderOutbox.id == cand.id,
                    OrderOutbox.status.in_(["PENDING", "FAILED", "PROCESSING"]),
                    OrderOutbox.retry_count < OrderOutbox.max_retries,
                    OrderOutbox.next_retry_at <= now,
                )
                .values(status="PROCESSING", lease_token=lease_tok, next_retry_at=lease_until, updated_at=now)
                .execution_options(synchronize_session=False)
            )
            upd_res = await session.execute(cas_stmt)
            if upd_res.rowcount == 1:
                cand.lease_token = lease_tok
                claimed.append(cand)
        if claimed:
            await session.commit()
            for cand in claimed:
                tok = cand.lease_token
                session.expunge(cand)
                cand.status = "PROCESSING"
                cand.lease_token = tok
                cand.next_retry_at = lease_until
                cand.updated_at = now
    return claimed


async def renew_outbox_lease(
    entry_id: int,
    lease_seconds: int = OUTBOX_LEASE_SECONDS,
    lease_token: Optional[str] = None,
) -> bool:
    """Продлевает время аренды (lease) задачи Outbox с проверкой lease_token."""
    now = _utcnow()
    lease_until = datetime.fromtimestamp(now.timestamp() + lease_seconds, tz=timezone.utc)
    async with async_session_factory() as session:
        conds = [OrderOutbox.id == entry_id, OrderOutbox.status == "PROCESSING"]
        if lease_token is not None:
            conds.append(OrderOutbox.lease_token == lease_token)
        stmt = (
            update(OrderOutbox)
            .where(*conds)
            .values(next_retry_at=lease_until, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        res = await session.execute(stmt)
        await session.commit()
        return res.rowcount == 1


async def mark_outbox_success(entry_id: int, lease_token: Optional[str] = None) -> bool:
    """Пометка задачи Outbox как успешно выполненной с проверкой lease_token."""
    now = _utcnow()
    async with async_session_factory() as session:
        conds = [OrderOutbox.id == entry_id]
        if lease_token is not None:
            conds.append(OrderOutbox.lease_token == lease_token)
        stmt = (
            update(OrderOutbox)
            .where(*conds)
            .values(status="SENT", lease_token=None, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        res = await session.execute(stmt)
        await session.commit()
        return res.rowcount == 1


async def update_order_doc_number(
    order_id: int,
    document_number_1c: str,
    status: str = "Заказ успешно создан (1С + Битрикс24)",
) -> None:
    """Обновление номера документа и статуса после успешной отправки из Outbox."""
    async with async_session_factory() as session:
        order = await session.get(OrderRecord, order_id)
        if order:
            order.document_number_1c = document_number_1c
            order.status = status
            await session.commit()


async def mark_outbox_failure(
    entry_id: int,
    error_message: str,
    backoff_seconds: int = DEFAULT_OUTBOX_BACKOFF_SECONDS,
    updated_payload: Optional[dict[str, Any]] = None,
    lease_token: Optional[str] = None,
) -> bool:
    """Пометка задачи Outbox как требующей повтора с проверкой lease_token и сохранением прогресса."""
    is_exhausted = False
    async with async_session_factory() as session:
        entry = await session.get(OrderOutbox, entry_id)
        if entry:
            if lease_token is not None and entry.lease_token != lease_token:
                return False
            entry.retry_count += 1
            entry.last_error = error_message
            entry.lease_token = None
            if updated_payload is not None:
                entry.payload_json = json.dumps(updated_payload, ensure_ascii=False)
            if entry.retry_count >= entry.max_retries:
                entry.status = "FAILED"
                is_exhausted = True
            else:
                entry.status = "PENDING"
            now = _utcnow()
            delay = backoff_seconds * (2 ** min(entry.retry_count, MAX_OUTBOX_BACKOFF_EXPONENT))
            entry.next_retry_at = datetime.fromtimestamp(now.timestamp() + delay, tz=timezone.utc)
            entry.updated_at = now
            await session.commit()
    return is_exhausted


async def get_user_order_history(
    session_id: str,
    limit: int = 50,
    allowed_user_ids: Optional[set[str]] = None,
) -> list[list[dict[str, Any]]]:
    """Извлечение товарных составов прошлых заказов пользователя для предиктивного модуля."""
    if allowed_user_ids is not None and not allowed_user_ids:
        return []
    try:
        async with async_session_factory() as session:
            stmt = select(OrderRecord.items_json).where(OrderRecord.session_id == session_id)
            if allowed_user_ids is not None:
                stmt = stmt.where(OrderRecord.platform_user_id.in_(allowed_user_ids))
            stmt = stmt.order_by(OrderRecord.id.desc()).limit(limit)
            result = await session.execute(stmt)
            rows = result.scalars().all()
            history: list[list[dict[str, Any]]] = []
            for raw in rows:
                if not raw:
                    continue
                try:
                    parsed = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    continue
                if isinstance(parsed, list) and parsed:
                    history.append(parsed)
            return history
    except SQLAlchemyError as exc:
        logger.warning("Не удалось прочитать историю заказов: %s", sanitize_error_msg(exc))
        return []


async def get_user_orders_summary(
    session_id: str,
    limit: int = 8,
    allowed_user_ids: Optional[set[str]] = None,
) -> list[dict[str, Any]]:
    """Возвращает последние заказы пользователя для раздела «Мои заказы»."""
    if allowed_user_ids is not None and not allowed_user_ids:
        return []
    try:
        async with async_session_factory() as session:
            stmt = select(OrderRecord).where(OrderRecord.session_id == session_id)
            if allowed_user_ids is not None:
                stmt = stmt.where(OrderRecord.platform_user_id.in_(allowed_user_ids))
            stmt = stmt.order_by(OrderRecord.id.desc()).limit(limit)
            result = await session.execute(stmt)
            rows = result.scalars().all()
            out: list[dict[str, Any]] = []
            for row in rows:
                items_count = 0
                try:
                    parsed = json.loads(row.items_json) if row.items_json else []
                    if isinstance(parsed, list):
                        items_count = len(parsed)
                except (json.JSONDecodeError, TypeError):
                    pass
                out.append({
                    "id": row.id,
                    "doc": row.document_number_1c or f"#{row.id}",
                    "status": row.status or "Новый",
                    "total_amount": float(row.total_amount or 0.0),
                    "delivery_date": row.delivery_date or "По регламенту",
                    "items_count": items_count,
                    "created_at": row.created_at.strftime("%d.%m %H:%M") if row.created_at else "",
                })
            return out
    except SQLAlchemyError as exc:
        logger.warning("Не удалось прочитать список заказов: %s", sanitize_error_msg(exc))
        return []


async def cancel_pending_outbox_by_session(session_id: str) -> bool:
    """Отменяет активные Outbox-задачи по сессии и помечает последний заказ отмененным."""
    try:
        async with async_session_factory() as session:
            stmt = (
                select(OrderOutbox)
                .where(
                    OrderOutbox.session_id == session_id,
                    OrderOutbox.status.in_(["PENDING", "PROCESSING"]),
                )
                .order_by(OrderOutbox.id.desc())
            )
            entries = list((await session.execute(stmt)).scalars().all())
            if not entries:
                return False
            order_ids: set[int] = set()
            for entry in entries:
                entry.status = "CANCELLED"
                entry.lease_token = None
                entry.updated_at = _utcnow()
                if entry.order_id:
                    order_ids.add(entry.order_id)
            for oid in order_ids:
                order = await session.get(OrderRecord, oid)
                if order:
                    order.status = "Отменено пользователем"
            await session.commit()
            return True
    except SQLAlchemyError as exc:
        logger.warning("Не удалось отменить Outbox-заказ: %s", sanitize_error_msg(exc))
        return False


async def delete_user_order(session_id: str, order_id: int) -> bool:
    """Удаляет заказ пользователя из истории и отменяет связанные Outbox-задачи."""
    try:
        async with async_session_factory() as session:
            order = await session.get(OrderRecord, order_id)
            if not order or order.session_id != session_id:
                return False
            stmt = select(OrderOutbox).where(
                OrderOutbox.order_id == order_id,
                OrderOutbox.status.in_(["PENDING", "PROCESSING"]),
            )
            for ob in (await session.execute(stmt)).scalars().all():
                ob.status = "CANCELLED"
                ob.lease_token = None
                ob.updated_at = _utcnow()
            await session.delete(order)
            await session.commit()
            return True
    except SQLAlchemyError as exc:
        logger.warning("Не удалось удалить заказ #%s: %s", order_id, sanitize_error_msg(exc))
        return False
