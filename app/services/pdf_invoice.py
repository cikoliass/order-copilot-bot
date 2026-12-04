import datetime
import logging
from pathlib import Path
from typing import Optional
from fpdf import FPDF
from app.services.schemas import MatchedItem

logger = logging.getLogger(__name__)

_FONT_CANDIDATES: tuple[Path, ...] = (
    Path("C:/Windows/Fonts/arial.ttf"),
    Path("C:/Windows/Fonts/calibri.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
)
_BOLD_FONT_CANDIDATES: tuple[Path, ...] = (
    Path("C:/Windows/Fonts/arialbd.ttf"),
    Path("C:/Windows/Fonts/calibrib.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
)


def _find_font(candidates: tuple[Path, ...]) -> Optional[str]:
    for path in candidates:
        if path.exists():
            return str(path)
    return None


def generate_invoice_pdf(
    items: list[MatchedItem],
    *,
    doc_number: str,
    total_amount: float,
    delivery_date: Optional[str] = None,
    client_label: str = "Клиент HoReCa",
) -> bytes:
    """Генерирует PDF счет-фактуру (накладную) по подтвержденному заказу."""
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    reg_font = _find_font(_FONT_CANDIDATES)
    bold_font = _find_font(_BOLD_FONT_CANDIDATES) or reg_font
    font_family = "BodyFont" if reg_font else "Helvetica"
    if reg_font:
        pdf.add_font(font_family, "", reg_font)
        pdf.add_font(font_family, "B", bold_font)

    now_str = datetime.datetime.now().strftime("%d.%m.%Y %H:%M")
    pdf.set_font(font_family, "B", 15)
    pdf.cell(0, 10, f"СЧЕТ-ФАКТУРА / ЗАКАЗ № {doc_number}", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font(font_family, "", 10)
    pdf.cell(0, 6, f"Дата формирования: {now_str}", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 6, f"Покупатель: {client_label}", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 6, f"Дата доставки: {delivery_date or 'По регламенту'}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)

    # Шапка таблицы
    col_w = (10, 88, 22, 18, 24, 28)
    headers = ("№", "Наименование", "Кол-во", "Ед.", "Цена, ₽", "Сумма, ₽")
    pdf.set_font(font_family, "B", 9)
    pdf.set_fill_color(235, 240, 248)
    for w, title in zip(col_w, headers):
        pdf.cell(w, 8, title, border=1, align="C", fill=True)
    pdf.ln()

    pdf.set_font(font_family, "", 9)
    for idx, it in enumerate(items, start=1):
        name = (it.catalog_name or it.raw_name or "Товар")[:45]
        qty_str = f"{it.final_quantity:g}"
        unit_str = (it.base_unit or "шт")[:8]
        price_str = f"{it.price:,.2f}"
        sum_str = f"{it.total_sum:,.2f}"
        row = (str(idx), name, qty_str, unit_str, price_str, sum_str)
        aligns = ("C", "L", "R", "C", "R", "R")
        for w, val, al in zip(col_w, row, aligns):
            pdf.cell(w, 7, val, border=1, align=al)
        pdf.ln()

    pdf.ln(3)
    pdf.set_font(font_family, "B", 11)
    pdf.cell(0, 8, f"Итого к оплате: {total_amount:,.2f} ₽", align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(font_family, "", 9)
    pdf.cell(0, 6, "Документ сформирован автоматически системой B2B HoReCa Order Co-Pilot.", new_x="LMARGIN", new_y="NEXT")

    return bytes(pdf.output())
