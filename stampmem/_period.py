"""Calendar period parsing shared by the library and the standalone MCP."""

from calendar import monthrange
from datetime import date, datetime
import re


_DATE_RE = re.compile(r"^\s*(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?\s*$")


def _parse_date_groups(spec):
    match = _DATE_RE.match(str(spec).strip())
    if not match:
        raise ValueError(f"无法解析时间区间: {spec!r}")
    year = int(match.group(1))
    month = int(match.group(2)) if match.group(2) else None
    day = int(match.group(3)) if match.group(3) else None
    return year, month, day


def _to_date(spec):
    year, month, day = _parse_date_groups(spec)
    if month is None:
        raise ValueError(f"需要具体日期，得到: {spec!r}")
    return date(year, month, day if day is not None else 1)


def parse_period(spec):
    """把 '2026-03' / '2026-03-01' / '2026' / (date, date) 解析成日期区间。"""
    if isinstance(spec, (tuple, list)) and len(spec) == 2:
        start, end = (
            bound.date() if isinstance(bound, datetime)
            else bound if isinstance(bound, date) else _to_date(str(bound))
            for bound in spec
        )
        if start > end:
            raise ValueError("时间区间的开始日期不可晚于结束日期")
        return start, end
    year, month, day = _parse_date_groups(spec)
    if day is not None:
        if month is None:
            raise ValueError(f"给了日却没给月: {spec!r}")
        point = date(year, month, day)
        return point, point
    if month is not None:
        return date(year, month, 1), date(year, month, monthrange(year, month)[1])
    return date(year, 1, 1), date(year, 12, 31)
