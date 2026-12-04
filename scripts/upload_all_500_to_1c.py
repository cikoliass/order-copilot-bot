import asyncio
import json
import sys
import os
sys.path.insert(0, os.path.abspath("."))
import httpx
from app.services.bitrix_sync import load_base_csv
from scripts._config import get_1c_odata_credentials

ODATA_URL, ODATA_AUTH = get_1c_odata_credentials()
HEADERS = {"Accept": "application/json", "Content-Type": "application/json"}
GUID_BATON_TEMPLATE = "dfbcfd98-e508-11e4-92f1-0050568b35ac"

async def upload_catalog():
    async with httpx.AsyncClient(timeout=30.0) as client:
        # Get template
        r = await client.get(f"{ODATA_URL}Catalog_Номенклатура(guid'{GUID_BATON_TEMPLATE}')", auth=ODATA_AUTH, headers=HEADERS)
        template = {
            k: v for k, v in r.json().items()
            if not k.startswith("odata") and k not in ["Ref_Key", "Code", "Predefined", "PredefinedDataName", "DataVersion"]
        }

        # Get existing items to avoid duplicates
        r_existing = await client.get(f"{ODATA_URL}Catalog_Номенклатура", auth=ODATA_AUTH, headers=HEADERS)
        existing_names = {x.get("Description", "").strip().lower() for x in r_existing.json().get("value", [])}
        print(f"Already in 1C: {len(existing_names)} items")

        items = load_base_csv()
        print(f"Items to check from base.csv: {len(items)}")

        to_create = [it for it in items if it.get("name", "").strip().lower() not in existing_names]
        print(f"Items to upload: {len(to_create)}")

        semaphore = asyncio.Semaphore(8)
        created_count = 0

        async def create_one(it):
            nonlocal created_count
            name = it.get("name", "").strip()
            payload = dict(template)
            payload["Description"] = name[:100]
            payload["НаименованиеПолное"] = name[:250]
            payload["Артикул"] = it.get("sku_id") or f"SKU-{abs(hash(name)) % 1000000:06d}"
            
            async with semaphore:
                try:
                    resp = await client.post(f"{ODATA_URL}Catalog_Номенклатура", auth=ODATA_AUTH, headers=HEADERS, json=payload)
                    if resp.status_code in (200, 201):
                        created_count += 1
                        if created_count % 50 == 0:
                            print(f"Uploaded {created_count}/{len(to_create)}...")
                except Exception as e:
                    pass

        tasks = [create_one(it) for it in to_create]
        await asyncio.gather(*tasks)
        print(f"DONE! Successfully uploaded {created_count} items to 1C Fresh!")

if __name__ == "__main__":
    asyncio.run(upload_catalog())
