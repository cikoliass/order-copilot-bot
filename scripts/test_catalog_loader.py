import csv
import re
from pathlib import Path
from typing import Any

UNIT_MAP = {
    "килограмм": "кг", "кг": "кг",
    "штука": "шт", "шт": "шт",
    "литр": "л", "л": "л",
    "упаковка": "уп", "уп": "уп",
    "коробка": "кор", "кор": "кор",
    "пачка": "пач", "пач": "пач",
    "грамм": "г", "г": "г", "гр": "г"
}

HORECA_SYNONYMS = {
    "томаты": ["помидоры", "помидор", "томат"],
    "помидоры": ["томаты", "помидор", "томат"],
    "баклажаны": ["синенькие", "баклажан"],
    "картофель": ["картошка", "картоха"],
    "картошка": ["картофель"],
    "лук репчатый": ["лук", "лучок"],
    "шампиньоны": ["грибы"],
    "курица": ["цыпленок", "куриное", "кур"],
    "филе куриное": ["грудка куриная", "филе цыпленка"],
    "масло сливочное": ["сливочное масло"],
    "масло подсолнечное": ["подсолнечное масло", "масло растительное", "растительное масло"],
    "моцарелла": ["сыр моцарелла", "моцарела", "пицца чиз"],
}

def load_base_csv(csv_path: str = "base.csv") -> list[dict[str, Any]]:
    p = Path(csv_path)
    if not p.exists():
        p = Path(r"c:\Users\YA-Baby_ich_ko\Downloads\base.csv")
    if not p.exists():
        return []

    items = []
    # Try cp1251 then utf-8
    raw_content = None
    for enc in ["cp1251", "utf-8", "utf-8-sig"]:
        try:
            with open(p, "r", encoding=enc) as f:
                raw_content = f.readlines()
            break
        except Exception:
            continue

    if not raw_content:
        return []

    reader = csv.reader(raw_content, delimiter=";")
    header = next(reader, None)
    
    for idx, row in enumerate(reader, 1):
        if len(row) < 3:
            continue
        raw_name = row[0].strip()
        raw_unit = row[1].strip().lower()
        raw_price = row[2].strip()

        base_unit = UNIT_MAP.get(raw_unit, "шт")
        if "кг" in raw_name.lower() and base_unit == "шт":
            base_unit = "кг"

        clean_price = re.sub(r"[^\d,.]", "", raw_price).replace(",", ".")
        try:
            price = float(clean_price)
        except ValueError:
            price = 0.0

        aliases = [raw_name.lower().strip()]
        for term, syns in HORECA_SYNONYMS.items():
            if term in raw_name.lower():
                for s in syns:
                    if s not in aliases:
                        aliases.append(s)

        sku_id = f"1C-{idx:04d}"
        items.append({
            "sku_id": sku_id,
            "sku": sku_id,
            "name": raw_name,
            "catalog_name": raw_name,
            "price": price,
            "base_unit": base_unit,
            "stock_quantity": 999.0,
            "aliases": aliases,
            "conversion_rates": {base_unit: 1.0},
            "unit_conversions": {base_unit: 1.0},
        })

    return items

if __name__ == "__main__":
    items = load_base_csv()
    print(f"Loaded {len(items)} items from base.csv")
    for it in items[:5]:
        print(it)
