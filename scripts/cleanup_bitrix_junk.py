"""
Одноразовый скрипт для деактивации синтетических #1..#1000 товаров в Битрикс24.
По умолчанию запускается в режиме --dry-run (ничего не меняет).
Для реальной деактивации запустите:
    venv\\Scripts\\python.exe scripts/cleanup_bitrix_junk.py --apply
"""
import argparse
import asyncio
import os
import re
import sys

sys.path.insert(0, os.path.abspath("."))

import httpx
from app.core.config import settings
from app.services.bitrix_sync import _fetch_bitrix_products

_SYNTHETIC_RE = re.compile(r"#\d+\s*$")


async def main(apply: bool) -> None:
    b24_url = (settings.BITRIX_WEBHOOK_URL or "").strip().rstrip("/")
    if not b24_url:
        print("BITRIX_WEBHOOK_URL не задан в .env")
        return

    products = await _fetch_bitrix_products(b24_url)
    junk = [p for p in products if _SYNTHETIC_RE.search(str(p.get("NAME") or ""))]
    print(f"Всего активных товаров в Битрикс24: {len(products)}")
    print(f"Найдено синтетических #NNN товаров: {len(junk)}")
    if not junk:
        return

    if not apply:
        print("Режим --dry-run: первые 10 кандидатов на деактивацию:")
        for p in junk[:10]:
            print(f"  ID={p.get('ID')} | NAME={p.get('NAME')!r}")
        print("\nДля деактивации запустите с флагом --apply")
        return

    sem = asyncio.Semaphore(5)
    updated = 0
    async with httpx.AsyncClient(timeout=15.0) as client:
        async def _deactivate(prod: dict) -> None:
            nonlocal updated
            pid = prod.get("ID")
            async with sem:
                resp = await client.post(
                    f"{b24_url}/crm.product.update.json",
                    json={"id": pid, "fields": {"ACTIVE": "N"}},
                )
                if resp.status_code == 200 and resp.json().get("result"):
                    updated += 1
                    if updated % 50 == 0:
                        print(f"Деактивировано {updated}/{len(junk)}...")

        await asyncio.gather(*(_deactivate(p) for p in junk))

    print(f"Готово! Деактивировано {updated}/{len(junk)} синтетических товаров в Битрикс24.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Реально деактивировать #NNN товары в Битрикс24")
    args = parser.parse_args()
    asyncio.run(main(apply=args.apply))
