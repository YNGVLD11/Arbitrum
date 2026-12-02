"""Расчёт контрольных процессуальных сроков.

Модуль не знает о цветах и вёрстке: возвращает числовой ``state`` и готовый
текст. Оформление — задача UI.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from core.logging_setup import get_logger

logger = get_logger(__name__)

MSK = timezone(timedelta(hours=3))

# Рабочие дни считаются без праздников — так было и раньше. Праздники
# вынесены в отдельную функцию, чтобы их можно было дополнить данными.
_FIXED_HOLIDAYS = ((1, 1), (1, 2), (1, 3), (1, 4), (1, 5), (1, 6), (1, 7), (1, 8),
                   (2, 23), (3, 8), (5, 1), (5, 9), (6, 12), (11, 4))


def holidays_for_year(year: int) -> set[date]:
    """Нерабочие праздничные дни РФ (ст. 112 ТК РФ) для указанного года.

    Учитываются только фиксированные даты. Переносы выходных, которые
    ежегодно утверждает Правительство, здесь не моделируются: если
    праздник попадает на субботу или воскресенье, день и так нерабочий,
    а «лишний» день переноса делает расчёт срока лишь немного более
    осторожным. Выдумывать переносы алгоритмически хуже, чем их не
    учитывать: ошибка в большую сторону сдвигает процессуальный срок.
    """
    result: set[date] = set()
    for month, day in _FIXED_HOLIDAYS:
        try:
            result.add(date(year, month, day))
        except ValueError:
            continue
    return result


_HOLIDAY_CACHE: dict[int, set[date]] = {}


def _is_holiday(d: date) -> bool:
    year = d.year
    if year not in _HOLIDAY_CACHE:
        _HOLIDAY_CACHE[year] = holidays_for_year(year)
    return d in _HOLIDAY_CACHE[year]


def parse_date(date_str: str) -> datetime | None:
    """Разбирает дату в форматах DD.MM.YYYY, DD-MM-YYYY и YYYY-MM-DD.

    Раньше ISO-дата разбиралась неверно: «2026-01-05» превращалось в
    26.01.2005, потому что единый шаблон «съедал» первые две цифры года.
    """
    if not date_str or not isinstance(date_str, str):
        return None
    text = date_str.strip()

    iso = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if iso:
        year, month, day = (int(x) for x in iso.groups())
        try:
            return datetime(year, month, day)
        except ValueError:
            logger.warning("Некорректная дата: %r", date_str)
            return None

    m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", text)
    if not m:
        m = re.search(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", text)
    if not m:
        return None

    day, month, year = (int(x) for x in m.groups())
    if year < 100:
        year += 2000
    try:
        return datetime(year, month, day)
    except ValueError:
        logger.warning("Некорректная дата: %r", date_str)
        return None


def add_working_days(start_date: datetime, days: int) -> datetime:
    """Добавляет N рабочих дней, пропуская выходные и праздники РФ."""
    cur = start_date
    added = 0
    guard = 0
    while added < days:
        cur += timedelta(days=1)
        guard += 1
        if guard > 3660:  # защита от бесконечного цикла
            logger.error("Не удалось отсчитать %s рабочих дней от %s", days, start_date)
            break
        if cur.weekday() < 5 and not _is_holiday(cur.date()):
            added += 1
    return cur


def calculate_kommersant_saturday(subm_date: datetime) -> datetime:
    """Дата выхода газеты «Коммерсантъ» для даты подачи заявки.

    - Пн, Вт, Ср до 15:00 МСК -> суббота этой недели.
    - Вторая половина недели или Ср после 15:00 -> суббота следующей недели.
    """
    w = subm_date.weekday()
    if w <= 1:
        days_ahead = 5 - w
    elif w == 2:
        days_ahead = 3 if subm_date.hour < 15 else 10
    else:
        days_ahead = 5 - w + 7
    return subm_date + timedelta(days=days_ahead)


def _plural_days(n: int) -> str:
    n = abs(n) % 100
    if 11 <= n <= 14:
        return "дней"
    n %= 10
    if n == 1:
        return "день"
    if 2 <= n <= 4:
        return "дня"
    return "дней"


def _make_badge(diff: int) -> dict:
    """Статус срока: ``state`` для UI + текст."""
    if diff < 0:
        return {"state": "overdue", "text": f"Просрочено ({abs(diff)} {_plural_days(diff)})"}
    if diff == 0:
        return {"state": "overdue", "text": "Срок сегодня"}
    if diff <= 2:
        return {"state": "soon", "text": f"Осталось {diff} {_plural_days(diff)}"}
    return {"state": "ok", "text": f"Осталось {diff} {_plural_days(diff)}"}


def calculate_deadlines(decision_date_str: str, custom_dates: dict | None = None) -> dict | None:
    """Контрольные сроки процедуры. ``None`` — если дата решения не распознана.

    ``custom_dates`` может содержать ``custom_efrsb_date``,
    ``custom_kommersant_date``, ``custom_inquiries_date``.
    """
    dec_date = parse_date(decision_date_str)
    if not dec_date:
        return None

    custom_dates = custom_dates or {}
    today = datetime.now().date()

    efrsb_deadline = parse_date(custom_dates.get("custom_efrsb_date", "")) or add_working_days(dec_date, 3)
    efrsb_diff = (efrsb_deadline.date() - today).days

    kommersant_deadline = parse_date(custom_dates.get("custom_kommersant_date", "")) or (
        dec_date + timedelta(days=10)
    )
    kom_diff = (kommersant_deadline.date() - today).days

    # Расчётная дата выхода газеты: заявку подают не позже чем за 2 рабочих дня.
    suggested_subm = add_working_days(dec_date, 2)
    gazette_publish_date = calculate_kommersant_saturday(suggested_subm)

    inquiry_deadline = parse_date(custom_dates.get("custom_inquiries_date", "")) or (
        dec_date + timedelta(days=15)
    )
    inq_diff = (inquiry_deadline.date() - today).days

    return {
        "decision_date": dec_date.strftime("%d.%m.%Y"),
        "efrsb": {
            "title": "Публикация в ЕФРСБ",
            "date": efrsb_deadline.strftime("%d.%m.%Y"),
            "badge": _make_badge(efrsb_diff),
            "is_overdue": efrsb_diff < 0,
            "days_left": efrsb_diff,
            "rule": "3 рабочих дня с даты решения суда",
        },
        "kommersant": {
            "title": "Заявка в газету «Коммерсантъ»",
            "date": kommersant_deadline.strftime("%d.%m.%Y"),
            "badge": _make_badge(kom_diff),
            "is_overdue": kom_diff < 0,
            "days_left": kom_diff,
            "rule": "10 календарных дней с даты решения суда",
            "schedule_note": (
                "График выхода: при подаче Пн–Ср до 15:00 МСК публикация выйдет "
                f"в субботу ({gazette_publish_date.strftime('%d.%m.%Y')})"
            ),
        },
        "inquiries_start": {
            "title": "Отправка запросов и уведомлений",
            "date": inquiry_deadline.strftime("%d.%m.%Y"),
            "badge": _make_badge(inq_diff),
            "is_overdue": inq_diff < 0,
            "days_left": inq_diff,
            "rule": "15 календарных дней с даты решения суда",
        },
    }
