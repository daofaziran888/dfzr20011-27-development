"""执行时段解析：把中文/数字写法的时段统一成可比较的起止时间。

船艇缺口回执依赖时段重叠判断，因此这里只处理能被明确解析的写法；
无法解析时返回 None，由调用方要求值守员补充准确时段。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import re

_DATE = r"(\d{4})-(\d{1,2})-(\d{1,2})"
_DATE_RANGE = re.compile(rf"{_DATE}\s*(?:至|到|~|-)\s*{_DATE}")
_DATE_TIME_RANGE = re.compile(
    rf"{_DATE}\s*(?:T)?\s*(\d{{1,2}})(?::(\d{{1,2}}))?\s*(?:时|点)?\s*"
    rf"(?:至|到|~|-)\s*(?:{_DATE}\s*(?:T)?\s*)?(\d{{1,2}})(?::(\d{{1,2}}))?\s*(?:时|点)?"
)
_SINGLE_DATE = re.compile(_DATE)
_CLOCK_RANGE = re.compile(
    r"(\d{1,2})(?::(\d{1,2}))?\s*(?:时|点)?\s*(?:至|到|~|-)\s*"
    r"(\d{1,2})(?::(\d{1,2}))?\s*(?:时|点)?"
)


def _clean(text: object) -> str:
    value = str(text or "").strip()
    value = value.replace("：", ":").replace("－", "-").replace("—", "-").replace("～", "~")
    value = value.replace("　", " ")
    return re.sub(r"\s+", " ", value)


def _make_date(year: str, month: str, day: str) -> date | None:
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def _combine(day: date, hour: str, minute: str | None) -> datetime | None:
    try:
        h = int(hour)
        m = int(minute or 0)
        return datetime.combine(day, time(hour=h, minute=m))
    except ValueError:
        return None


def _finish(start: datetime, end: datetime) -> tuple[datetime, datetime] | None:
    if end <= start:
        end += timedelta(days=1)
    if end <= start:
        return None
    return start, end


def parse_window(text: object, base_date: date | None = None) -> tuple[datetime, datetime] | None:
    """解析执行时段，返回左闭右开的起止时间。"""
    value = _clean(text)
    if not value:
        return None

    match = _DATE_RANGE.fullmatch(value)
    if match:
        first = _make_date(*match.group(1, 2, 3))
        second = _make_date(*match.group(4, 5, 6))
        if first is None or second is None:
            return None
        end_day = second + timedelta(days=1)
        if end_day <= first:
            return None
        return datetime.combine(first, time()), datetime.combine(end_day, time())

    match = _DATE_TIME_RANGE.search(value)
    if match:
        day = _make_date(*match.group(1, 2, 3))
        if day is None:
            return None
        end_day = _make_date(*match.group(6, 7, 8)) if match.group(6) else day
        if end_day is None:
            return None
        start = _combine(day, match.group(4), match.group(5))
        end = _combine(end_day, match.group(9), match.group(10))
        if start is None or end is None:
            return None
        return _finish(start, end)

    day = base_date or date.today()
    match = _SINGLE_DATE.fullmatch(value)
    if match:
        parsed = _make_date(*match.group(1, 2, 3))
        if parsed is None:
            return None
        return datetime.combine(parsed, time()), datetime.combine(parsed + timedelta(days=1), time())

    match = re.fullmatch(rf"{_DATE}\s*(?:T)?\s*(\d{{1,2}})(?::(\d{{1,2}}))?\s*(?:时|点)?", value)
    if match:
        day = _make_date(*match.group(1, 2, 3))
        start = _combine(day, match.group(4), match.group(5)) if day else None
        if start is None:
            return None
        return start, start + timedelta(hours=1)

    clock = _CLOCK_RANGE.fullmatch(value)
    if clock:
        start = _combine(day, clock.group(1), clock.group(2))
        end = _combine(day, clock.group(3), clock.group(4))
        if start is None or end is None:
            return None
        return _finish(start, end)

    return None


def overlaps(
    first: tuple[datetime, datetime] | None,
    second: tuple[datetime, datetime] | None,
) -> bool:
    if not first or not second:
        return False
    a_start, a_end = first
    b_start, b_end = second
    return a_start < b_end and b_start < a_end


def parse_datetime_text(text: object, base_date: date | None = None) -> datetime | None:
    """解析"2026-12-01 15:10"或"15:10"这类单点时间。"""
    value = _clean(text)
    if not value:
        return None
    match = re.fullmatch(rf"{_DATE}\s*(?:T)?\s*(\d{{1,2}})(?::(\d{{1,2}}))?(?::\d{{1,2}})?", value)
    if match:
        day = _make_date(*match.group(1, 2, 3))
        if day is None:
            return None
        return _combine(day, match.group(4), match.group(5))
    match = re.fullmatch(r"(\d{1,2}):(\d{1,2})(?::\d{1,2})?", value)
    if match:
        return _combine(base_date or date.today(), match.group(1), match.group(2))
    return None


def format_window(window: tuple[datetime, datetime] | None) -> str:
    if not window:
        return ""
    start, end = window
    if start.date() == end.date():
        return f"{start:%Y-%m-%d %H:%M}-{end:%H:%M}"
    if start.time() == time() and end.time() == time():
        return f"{start:%Y-%m-%d}至{end - timedelta(days=1):%Y-%m-%d}"
    return f"{start:%Y-%m-%d %H:%M}至{end:%Y-%m-%d %H:%M}"


def iso_window(window: tuple[datetime, datetime] | None) -> tuple[str, str]:
    if not window:
        return "", ""
    return window[0].isoformat(timespec="minutes"), window[1].isoformat(timespec="minutes")
