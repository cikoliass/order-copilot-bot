import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Optional
from sqlalchemy import Boolean, DateTime, Float, Integer, String, Text, UniqueConstraint, select, text, update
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


class ProductRecord(Base):
    """Локальный кэш каталога номенклатуры (SKU, цены, единицы, фасовки, синонимы, GUID 1С)."""
    __tablename__ = "products"

    sku_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    b24_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    guid_1c: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(512), index=True)
    base_unit: Mapped[str] = mapped_column(String(32), default="шт")
    price: Mapped[float] = mapped_column(Float, default=0.0)
    stock_quantity: Mapped[float] = mapped_column(Float, default=999.0)
    pack_multiple: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    aliases_json: Mapped[str] = mapped_column(Text, default="[]")
    conversion_rates_json: Mapped[str] = mapped_column(Text, default="{}")
    analogs_json: Mapped[str] = mapped_column(Text, default="[]")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class SlangSynonym(Base):
    """Самообучающийся мульти-тенантный словарь кухонного сленга и синонимов."""
    __tablename__ = "slang_synonyms"
    __table_args__ = (
        UniqueConstraint("distributor_id", "scope_key", "slang_term", name="uq_slang_scope_term"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    distributor_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    scope_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    slang_term: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    canonical_term: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    target_sku_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    confirm_count: Mapped[int] = mapped_column(Integer, default=1)
    is_pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    pending_sku_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    pending_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class UnmatchedTerm(Base):
    """Лог нераспознанных фраз (NOT_FOUND) по дистрибьюторам для аналитики пробелов словаря."""
    __tablename__ = "unmatched_terms"
    __table_args__ = (
        UniqueConstraint("distributor_id", "raw_phrase", name="uq_unmatched_dist_phrase"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    distributor_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True, default="default")
    raw_phrase: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    hit_count: Mapped[int] = mapped_column(Integer, default=1)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


def _migrate_slang_synonyms_sqlite(sync_conn: Connection) -> None:
    """Idempotent-миграция старой таблицы slang_synonyms (PK=scope::term) в мульти-тенантную схему."""
    res = sync_conn.execute(text("PRAGMA table_info(slang_synonyms)"))
    cols = {row[1] for row in res.fetchall()}
    if not cols or "distributor_id" in cols:
        return

    logger.info("🔄 Миграция таблицы slang_synonyms на мульти-тенантную схему...")
    old_rows = sync_conn.execute(
        text("SELECT slang_term, canonical_term, target_sku_id, usage_count, created_at, updated_at FROM slang_synonyms")
    ).fetchall()

    sync_conn.execute(text("DROP TABLE IF EXISTS slang_synonyms_legacy"))
    sync_conn.execute(text("ALTER TABLE slang_synonyms RENAME TO slang_synonyms_legacy"))
    sync_conn.execute(text("DROP INDEX IF EXISTS ix_slang_synonyms_canonical_term"))
    sync_conn.execute(text("DROP INDEX IF EXISTS ix_slang_synonyms_distributor_id"))
    sync_conn.execute(text("DROP INDEX IF EXISTS ix_slang_synonyms_scope_key"))
    sync_conn.execute(text("DROP INDEX IF EXISTS ix_slang_synonyms_slang_term"))
    SlangSynonym.__table__.create(sync_conn)

    for raw_term, canon_term, target_sku_id, usage_count, created_at, updated_at in old_rows:
        raw_s = str(raw_term or "").strip().lower().replace("ё", "е")
        if not raw_s or not canon_term:
            continue
        if "::" in raw_s:
            old_scope, clean_term = raw_s.split("::", 1)
            dist_id: Optional[str] = "default"
            scope_k: Optional[str] = old_scope.strip()[:128] or None
            term_s = clean_term.strip()[:128]
        else:
            dist_id = None
            scope_k = None
            term_s = raw_s[:128]
        if not term_s:
            continue
        sync_conn.execute(
            text(
                "INSERT OR IGNORE INTO slang_synonyms "
                "(distributor_id, scope_key, slang_term, canonical_term, target_sku_id, confirm_count, is_pinned, pending_sku_id, pending_count, created_at, updated_at) "
                "VALUES (:dist_id, :scope_k, :term_s, :canon, :sku, :cnt, 0, NULL, 0, :c_at, :u_at)"
            ),
            {
                "dist_id": dist_id,
                "scope_k": scope_k,
                "term_s": term_s,
                "canon": str(canon_term).strip()[:255],
                "sku": target_sku_id,
                "cnt": int(usage_count or 1),
                "c_at": created_at or _utcnow(),
                "u_at": updated_at or _utcnow(),
            },
        )
    sync_conn.execute(text("DROP TABLE IF EXISTS slang_synonyms_legacy"))
    logger.info("✅ Миграция slang_synonyms завершена: перенесено %d записей.", len(old_rows))


def _migrate_sqlite_schema(sync_conn: Connection) -> None:
    """Автоматическая миграция для SQLite при наличии старой структуры таблиц и включение WAL."""
    if sync_conn.dialect.name != "sqlite":
        return
    sync_conn.execute(text("PRAGMA journal_mode=WAL"))
    sync_conn.execute(text("PRAGMA synchronous=NORMAL"))
    sync_conn.execute(text(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_SECONDS * 1000}"))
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

    _migrate_slang_synonyms_sqlite(sync_conn)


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


async def save_products_cache(items: list[dict[str, Any]]) -> None:
    """Атомарно обновляет локальный SQLite-кэш каталога товаров (таблица products)."""
    if not items:
        return
    try:
        async with async_session_factory() as session:
            await session.execute(text("DELETE FROM products"))
            now = _utcnow()
            seen: set[str] = set()
            records: list[ProductRecord] = []
            for it in items:
                sku_id = str(it.get("sku_id") or it.get("sku") or "").strip()
                if not sku_id or sku_id in seen:
                    continue
                seen.add(sku_id)
                raw_b24 = it.get("bitrix_product_id") or it.get("b24_id")
                b24_id = int(raw_b24) if raw_b24 is not None and str(raw_b24).isdigit() else None
                records.append(
                    ProductRecord(
                        sku_id=sku_id,
                        b24_id=b24_id,
                        guid_1c=(str(it.get("guid_1c")).strip() if it.get("guid_1c") else None),
                        name=str(it.get("name") or it.get("catalog_name") or "Товар")[:512],
                        base_unit=str(it.get("base_unit") or "шт")[:32],
                        price=float(it.get("price") or 0.0),
                        stock_quantity=float(it.get("stock_quantity") if it.get("stock_quantity") is not None else 999.0),
                        pack_multiple=(float(it["pack_multiple"]) if it.get("pack_multiple") is not None else None),
                        aliases_json=json.dumps(it.get("aliases") or [], ensure_ascii=False),
                        conversion_rates_json=json.dumps(
                            it.get("conversion_rates") or it.get("unit_conversions") or {}, ensure_ascii=False
                        ),
                        analogs_json=json.dumps(it.get("analogs") or [], ensure_ascii=False),
                        updated_at=now,
                    )
                )
            session.add_all(records)
            await session.commit()
            logger.info("Кэш каталога в SQLite обновлён: %d товаров.", len(records))
    except SQLAlchemyError as exc:
        logger.warning("Не удалось сохранить кэш каталога в SQLite: %s", sanitize_error_msg(exc))


async def load_products_cache() -> list[dict[str, Any]]:
    """Быстрая загрузка каталога товаров из локальной таблицы products в SQLite."""
    try:
        async with async_session_factory() as session:
            rows = (await session.execute(select(ProductRecord))).scalars().all()
            result: list[dict[str, Any]] = []
            for r in rows:
                try:
                    aliases = json.loads(r.aliases_json) if r.aliases_json else []
                except ValueError:
                    aliases = []
                try:
                    rates = json.loads(r.conversion_rates_json) if r.conversion_rates_json else {}
                except ValueError:
                    rates = {}
                try:
                    analogs = json.loads(r.analogs_json) if r.analogs_json else []
                except ValueError:
                    analogs = []
                result.append({
                    "sku_id": r.sku_id,
                    "sku": r.sku_id,
                    "bitrix_product_id": r.b24_id or 0,
                    "guid_1c": r.guid_1c,
                    "name": r.name,
                    "catalog_name": r.name,
                    "base_unit": r.base_unit,
                    "price": r.price,
                    "stock_quantity": r.stock_quantity,
                    "pack_multiple": r.pack_multiple,
                    "aliases": aliases,
                    "conversion_rates": rates,
                    "unit_conversions": rates,
                    "analogs": analogs,
                })
            return result
    except SQLAlchemyError as exc:
        logger.warning("Не удалось загрузить кэш каталога из SQLite: %s", sanitize_error_msg(exc))
        return []


async def load_slang_synonyms() -> list[dict[str, Any]]:
    """Загружает все синонимы сленга из таблицы slang_synonyms для партиционированного RAM-кэша."""
    try:
        async with async_session_factory() as session:
            rows = (await session.execute(select(SlangSynonym))).scalars().all()
            return [
                {
                    "distributor_id": r.distributor_id,
                    "scope_key": r.scope_key,
                    "slang_term": r.slang_term,
                    "canonical_term": r.canonical_term,
                    "target_sku_id": r.target_sku_id,
                    "confirm_count": int(r.confirm_count or 0),
                    "is_pinned": bool(r.is_pinned),
                    "pending_sku_id": r.pending_sku_id,
                    "pending_count": int(r.pending_count or 0),
                }
                for r in rows
                if r.slang_term and r.canonical_term
            ]
    except SQLAlchemyError as exc:
        logger.warning("Не удалось загрузить словарь сленга из БД: %s", sanitize_error_msg(exc))
        return []


def _slang_scope_filter(distributor_id: Optional[str], scope_key: Optional[str], clean_slang: str):
    dist_cond = (
        SlangSynonym.distributor_id.is_(None)
        if distributor_id is None
        else SlangSynonym.distributor_id == distributor_id
    )
    scope_cond = (
        SlangSynonym.scope_key.is_(None)
        if scope_key is None
        else SlangSynonym.scope_key == scope_key
    )
    return (dist_cond, scope_cond, SlangSynonym.slang_term == clean_slang)


async def upsert_slang_synonym(
    slang_term: str,
    canonical_term: str,
    target_sku_id: Optional[str] = None,
    *,
    distributor_id: Optional[str] = None,
    scope_key: Optional[str] = None,
    confirm_count: int = 1,
    is_pinned: bool = False,
    pending_sku_id: Optional[str] = None,
    pending_count: int = 0,
) -> None:
    """Сохраняет или обновляет мульти-тенантную запись в slang_synonyms."""
    clean_slang = " ".join(slang_term.strip().lower().replace("ё", "е").split())[:128]
    clean_canon = canonical_term.strip()[:255]
    if not clean_slang or not clean_canon or clean_slang == clean_canon.lower().replace("ё", "е"):
        return
    clean_dist = (distributor_id.strip()[:64] or None) if distributor_id else None
    clean_scope = (scope_key.strip()[:128] or None) if scope_key else None
    try:
        async with async_session_factory() as session:
            stmt = select(SlangSynonym).where(*_slang_scope_filter(clean_dist, clean_scope, clean_slang))
            existing = (await session.execute(stmt)).scalars().first()
            if existing:
                existing.canonical_term = clean_canon
                existing.target_sku_id = target_sku_id
                existing.confirm_count = int(confirm_count)
                existing.is_pinned = bool(is_pinned)
                existing.pending_sku_id = pending_sku_id
                existing.pending_count = int(pending_count)
                existing.updated_at = _utcnow()
            else:
                session.add(
                    SlangSynonym(
                        distributor_id=clean_dist,
                        scope_key=clean_scope,
                        slang_term=clean_slang,
                        canonical_term=clean_canon,
                        target_sku_id=target_sku_id,
                        confirm_count=int(confirm_count),
                        is_pinned=bool(is_pinned),
                        pending_sku_id=pending_sku_id,
                        pending_count=int(pending_count),
                    )
                )
            await session.commit()
    except SQLAlchemyError as exc:
        logger.warning("Не удалось сохранить синоним '%s' в БД: %s", clean_slang, sanitize_error_msg(exc))


async def clear_slang_target_sku(
    slang_term: str,
    *,
    distributor_id: Optional[str] = None,
    scope_key: Optional[str] = None,
) -> None:
    """Очищает устаревший target_sku_id у записи синонима, сохраняя canonical_term для текстового поиска."""
    clean_slang = " ".join(slang_term.strip().lower().replace("ё", "е").split())[:128]
    if not clean_slang:
        return
    clean_dist = (distributor_id.strip()[:64] or None) if distributor_id else None
    clean_scope = (scope_key.strip()[:128] or None) if scope_key else None
    try:
        async with async_session_factory() as session:
            stmt = select(SlangSynonym).where(*_slang_scope_filter(clean_dist, clean_scope, clean_slang))
            existing = (await session.execute(stmt)).scalars().first()
            if existing and existing.target_sku_id is not None:
                existing.target_sku_id = None
                existing.updated_at = _utcnow()
                await session.commit()
    except SQLAlchemyError as exc:
        logger.warning("Не удалось очистить устаревший target_sku_id для '%s': %s", clean_slang, sanitize_error_msg(exc))


async def log_unmatched_term(distributor_id: Optional[str], raw_phrase: str) -> None:
    """Атомарно логирует нераспознанную фразу (NOT_FOUND) в таблицу unmatched_terms (hit_count + 1)."""
    clean_phrase = " ".join((raw_phrase or "").strip().lower().replace("ё", "е").split())[:255]
    if not clean_phrase or len(clean_phrase) < 2:
        return
    clean_dist = (distributor_id or "default").strip()[:64] or "default"
    now = _utcnow()
    try:
        async with async_session_factory() as session:
            if _is_sqlite:
                await session.execute(
                    text(
                        "INSERT INTO unmatched_terms (distributor_id, raw_phrase, hit_count, last_seen) "
                        "VALUES (:dist, :phrase, 1, :now) "
                        "ON CONFLICT(distributor_id, raw_phrase) DO UPDATE SET "
                        "hit_count = unmatched_terms.hit_count + 1, last_seen = :now"
                    ),
                    {"dist": clean_dist, "phrase": clean_phrase, "now": now},
                )
            else:
                stmt = select(UnmatchedTerm).where(
                    UnmatchedTerm.distributor_id == clean_dist,
                    UnmatchedTerm.raw_phrase == clean_phrase,
                )
                existing = (await session.execute(stmt)).scalars().first()
                if existing:
                    existing.hit_count = (existing.hit_count or 0) + 1
                    existing.last_seen = now
                else:
                    session.add(
                        UnmatchedTerm(
                            distributor_id=clean_dist,
                            raw_phrase=clean_phrase,
                            hit_count=1,
                            last_seen=now,
                        )
                    )
            await session.commit()
    except SQLAlchemyError as exc:
        logger.warning("Не удалось залогировать нераспознанную фразу '%s': %s", clean_phrase, sanitize_error_msg(exc))
