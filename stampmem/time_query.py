"""Route well-defined calendar expressions to strict date-first search."""

from datetime import date, timedelta
import re


_MONTHS = dict(zip("一 二 三 四 五 六 七 八 九 十 十一 十二".split(), range(1, 13)))
_DATE = re.compile(
    r"(?<!\d)\d{4}-\d{2}(?:-\d{2})?(?![\d-])"
    r"|前天|两天前"
    r"|(?:(?P<year>\d{4})年)?(?P<month>十[一二]?|[一二三四五六七八九]|\d{1,2})月份"
)


def resolve_period(question, *, reference_day=None, month_year=None):
    """Resolve one unambiguous supported date mention in the host's calendar."""
    matches = list(_DATE.finditer(question))
    if len(matches) != 1:
        return None
    match, = matches
    prefix, suffix = question[:match.start()], question[match.end():]
    if re.search(r"(?:去年|前年|今年|明年|过去|截至)\s*$", prefix) or re.match(
        r"\s*(?:以前|之后|之前|以来|到|至)", suffix
    ):
        return None
    token = match.group()
    if token in ("前天", "两天前"):
        if reference_day is None or (token == "前天" and prefix.endswith("大")):
            return None
        return (date.fromisoformat(reference_day) - timedelta(days=2)).isoformat()
    if match["month"]:
        year = int(match["year"]) if match["year"] else month_year
        if year is None:
            return None
        month = _MONTHS.get(match["month"])
        if month is None:
            month = int(match["month"])
        return date(year, month, 1).isoformat()[:7]
    return date.fromisoformat(token if len(token) == 10 else token + "-01").isoformat()[:len(token)]


def route_search(memory, question, *, date_index, hybrid_search, time_field=None,
                 reference_day=None, month_year=None, top_k=3):
    """Use a confirmed time field and resolved period, or call the host's hybrid search."""
    if time_field is None:
        return hybrid_search(question, top_k=top_k)
    period = resolve_period(question, reference_day=reference_day, month_year=month_year)
    if period is None:
        return hybrid_search(question, top_k=top_k)
    return memory.search(question, top_k=top_k, date_index=date_index, time_field=time_field,
                         period=period)
