import json
import logging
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
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
    next_retry_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)


def _migrate_sqlite_schema(sync_conn: Connection) -> None:
    """Автоматическая миграция для SQLite при наличии старой структуры таблицы orders."""
    if sync_conn.dialect.name != "sqlite":
        return
    result = sync_conn.execute(text("PRAGMA table_info(orders)"))
    existing_columns = {row[1] for row in result.fetchall()}
    if not existing_columns:
        return
    for col_name, col_def in _SQLITE_ORDERS_MIGRATIONS:
        if col_name not in existing_columns:
            sync_conn.execute(text(f"ALTER TABLE orders ADD COLUMN {col_name} {col_def}"))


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


async def update_order_status_by_document_number(target_doc: str, new_status: str) -> Optional[OrderRecord]:
    """Точный поиск заказа по номеру документа 1С и атомарное обновление его статуса."""
    safe_target = escape_like_wildcards(target_doc)
    async with async_session_factory() as session:
        stmt = (
            select(OrderRecord)
            .where(
                (OrderRecord.document_number_1c == target_doc)
                | (OrderRecord.document_number_1c.like(f"{safe_target} / %", escape="\\"))
                | (OrderRecord.document_number_1c.like(f"% / {safe_target}", escape="\\"))
                | (OrderRecord.document_number_1c.like(f"% / {safe_target} / %", escape="\\"))
                | (OrderRecord.document_number_1c.like(f"{safe_target} %", escape="\\"))
                | (OrderRecord.document_number_1c.like(f"% / {safe_target} %", escape="\\"))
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
            cas_stmt = (
                update(OrderOutbox)
                .where(
                    OrderOutbox.id == cand.id,
                    OrderOutbox.status.in_(["PENDING", "FAILED", "PROCESSING"]),
                    OrderOutbox.retry_count < OrderOutbox.max_retries,
                    OrderOutbox.next_retry_at <= now,
                )
                .values(status="PROCESSING", next_retry_at=lease_until, updated_at=now)
                .execution_options(synchronize_session=False)
            )
            upd_res = await session.execute(cas_stmt)
            if upd_res.rowcount == 1:
                claimed.append(cand)
        if claimed:
            await session.commit()
            for cand in claimed:
                session.expunge(cand)
                cand.status = "PROCESSING"
                cand.next_retry_at = lease_until
                cand.updated_at = now
    return claimed


async def renew_outbox_lease(entry_id: int, lease_seconds: int = OUTBOX_LEASE_SECONDS) -> None:
    """Продлевает время аренды (lease) задачи Outbox перед длительной отправкой во внешние системы."""
    now = _utcnow()
    lease_until = datetime.fromtimestamp(now.timestamp() + lease_seconds, tz=timezone.utc)
    async with async_session_factory() as session:
        stmt = (
            update(OrderOutbox)
            .where(OrderOutbox.id == entry_id, OrderOutbox.status == "PROCESSING")
            .values(next_retry_at=lease_until, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        await session.execute(stmt)
        await session.commit()


async def mark_outbox_success(entry_id: int) -> None:
    """Пометка задачи Outbox как успешно выполненной."""
    async with async_session_factory() as session:
        entry = await session.get(OrderOutbox, entry_id)
        if entry:
            entry.status = "SENT"
            entry.updated_at = _utcnow()
            await session.commit()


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
) -> bool:
    """Пометка задачи Outbox как требующей повтора с увеличением задержки и сохранением прогресса."""
    is_exhausted = False
    async with async_session_factory() as session:
        entry = await session.get(OrderOutbox, entry_id)
        if entry:
            entry.retry_count += 1
            entry.last_error = error_message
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
