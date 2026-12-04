import re
from datetime import datetime, timedelta
from typing import Optional

WEEKDAYS_RU: dict[str, int] = {
    "понедельник": 0,
    "вторник": 1,
    "сред": 2,
    "четверг": 3,
    "пятниц": 4,
    "суббот": 5,
    "воскресень": 6,
}

_FIXED_DATE_SUFFIX_RE = re.compile(r"\(\d{2}\.\d{2}\.\d{4}\)")
_DMY_DATE_RE = re.compile(r"\b(\d{2})[./-](\d{2})[./-](\d{4})\b")
_YMD_DATE_RE = re.compile(r"\b(\d{4})[./-](\d{2})[./-](\d{2})\b")
_DM_SHORT_DATE_RE = re.compile(r"\b(\d{1,2})[./-](\d{1,2})\b")


def next_weekday_date(lower_text: str, now: datetime) -> Optional[datetime]:
    """Вычисляет ближайшую будущую дату указанного дня недели."""
    for weekday_prefix, weekday_idx in WEEKDAYS_RU.items():
        if weekday_prefix in lower_text:
            days_ahead = (weekday_idx - now.weekday()) % 7 or 7
            return now + timedelta(days=days_ahead)
    return None


def resolve_delivery_date(raw_date: Optional[str]) -> str:
    """Преобразует относительные даты («на завтра», «сегодня») в фиксированную дату с днем недели."""
    if not raw_date:
        return "Как можно скорее"

    if _FIXED_DATE_SUFFIX_RE.search(raw_date):
        return raw_date

    lower = raw_date.lower().strip()
    now = datetime.now()

    if "завтра" in lower:
        target = now + timedelta(days=1)
        return f"{raw_date} ({target.strftime('%d.%m.%Y')})"
    if "сегодня" in lower:
        return f"{raw_date} ({now.strftime('%d.%m.%Y')})"

    target = next_weekday_date(lower, now)
    if target is not None:
        return f"{raw_date} ({target.strftime('%d.%m.%Y')})"

    return raw_date


def format_1c_shipment_date(delivery_date: Optional[str]) -> str:
    """
    Преобразует строку даты доставки из чата/парсера в формат DD.MM.YYYY для 1С.
    По умолчанию (или при относительных датах 'на завтра') возвращает следующий рабочий день.
    """
    now = datetime.now()
    if not delivery_date:
        return (now + timedelta(days=1)).strftime("%d.%m.%Y")

    if match := _DMY_DATE_RE.search(delivery_date):
        return f"{match.group(1)}.{match.group(2)}.{match.group(3)}"

    if match := _YMD_DATE_RE.search(delivery_date):
        return f"{match.group(3)}.{match.group(2)}.{match.group(1)}"

    if match := _DM_SHORT_DATE_RE.search(delivery_date):
        day, month = int(match.group(1)), int(match.group(2))
        return f"{day:02d}.{month:02d}.{now.year}"

    lower = delivery_date.lower()
    if "сегодня" in lower:
        return now.strftime("%d.%m.%Y")
    if "послезавтра" in lower:
        return (now + timedelta(days=2)).strftime("%d.%m.%Y")
    if "завтра" in lower:
        return (now + timedelta(days=1)).strftime("%d.%m.%Y")

    target = next_weekday_date(lower, now)
    if target is not None:
        return target.strftime("%d.%m.%Y")

    return (now + timedelta(days=1)).strftime("%d.%m.%Y")
