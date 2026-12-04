import asyncio
import logging
from app.core.config import settings
from app.core.database import init_db, save_order
from app.services.integrations import integrations_service
from app.services.matcher import catalog_matcher
from app.services.bitrix_sync import load_base_csv
from app.services.schemas import RawItem

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")

async def main():
    await init_db()
    # Загружаем эталонную номенклатуру
    items = load_base_csv("base.csv")
    catalog_matcher.reload(items)
    
    # Матчим товары
    raw_items = [
        RawItem(raw_name="картофель свежий мытый калиброванный", quantity=5.0, unit="кг"),
        RawItem(raw_name="томаты вяленые", quantity=2.0, unit="кг"),
    ]
    matched = catalog_matcher.match_order_sync(raw_items)
    for m in matched:
        print(f"Matched: {m.catalog_name} | {m.final_quantity} {m.base_unit} @ {m.price} руб")

    valid_items = [m for m in matched if m.status.value == "RECOGNIZED"]
    total_amount = sum(round(m.final_quantity * m.price, 2) for m in valid_items)
    delivery_date = "на завтра"

    print(f"Total Amount: {total_amount} руб")
    print("Отправляем заказ в 1С (Playwright) и Битрикс24...")

    order_rec = await save_order(
        session_id="test_live_session",
        platform="telegram",
        platform_user_id="user_admin",
        raw_text="картофель 5кг, томаты 2кг на завтра",
        delivery_date=delivery_date,
        items_data=[it.model_dump() for it in valid_items],
        total_amount=total_amount,
        status="Отправка в учетные системы",
    )

    result = await integrations_service.send_order(
        session_id="test_live_session",
        valid_items=valid_items,
        delivery_date=delivery_date,
        raw_text="картофель 5кг, томаты 2кг на завтра",
        order_id=order_rec.id,
        platform="telegram",
        chat_id="user_admin",
        counterparty_1c_id="Ассоль",
    )

    print("\n================ РЕЗУЛЬТАТ ОТПРАВКИ ЗАКАЗА ================")
    print(f"Документ: {result.document_number}")
    print(f"Статус: {result.state}")
    print(f"Outbox: {result.is_outbox}")
    print(f"Детали: {result.details}")
    print("===========================================================")

if __name__ == "__main__":
    asyncio.run(main())
