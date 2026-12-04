import asyncio
from sqlalchemy import select
from app.core.database import init_db, OrderRecord, async_session_factory

async def check_orders():
    await init_db()
    async with async_session_factory() as session:
        res = await session.execute(select(OrderRecord).order_by(OrderRecord.id.desc()).limit(5))
        orders = res.scalars().all()
        for o in orders:
            print(f'Order #{o.id}: status={o.status}, 1c_doc={o.document_number_1c}, amount={o.total_amount}, raw={o.raw_text}')

if __name__ == '__main__':
    asyncio.run(check_orders())
