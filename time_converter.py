"""Convert explicit PST/PDT schedule ranges to JST."""
import re
from datetime import date, datetime, timedelta, timezone

MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DATE = rf"{MONTH}\.?\s+\d{{1,2}}(?:,?\s+\d{{4}})?"
TIME = r"\d{1,2}:\d{2}\s*[AP]M"
RANGE = re.compile(rf"(?P<d1>{DATE})\s*,?\s*(?P<t1>{TIME})\s*(?:–|—|-|to)\s*(?:(?P<d2>{DATE})\s*,?\s*)?(?P<t2>{TIME})\s*\(?\s*(?P<tz>PST|PDT)\s*\)?", re.I)
TITLE_RANGE = re.compile(rf"(?P<d1>{MONTH}\.?\s+\d{{1,2}})\s*[–—-]\s*(?P<d2>{MONTH}\.?\s+\d{{1,2}})", re.I)


def _date(value, year):
    m = re.fullmatch(rf"(?P<month>{MONTH})\.?\s+(?P<day>\d{{1,2}})(?:,?\s+(?P<year>\d{{4}}))?", value.strip(), re.I)
    if not m:
        raise ValueError(value)
    return date(int(m.group("year") or year), MONTHS[m.group("month")[:3].lower()], int(m.group("day")))


def _time(value):
    return datetime.strptime(value.upper().replace(" ", ""), "%I:%M%p").time()


def _year(reference_date):
    try:
        return date.fromisoformat(str(reference_date)[:10]).year
    except (TypeError, ValueError):
        return datetime.now(timezone.utc).year


def _ranges(text, reference_date=None):
    year = _year(reference_date)
    for m in RANGE.finditer(text or ""):
        d1 = _date(m.group("d1"), year)
        d2 = _date(m.group("d2"), year) if m.group("d2") else d1
        start = datetime.combine(d1, _time(m.group("t1")))
        end = datetime.combine(d2, _time(m.group("t2")))
        if not m.group("d2") and end <= start:
            end += timedelta(days=1)
        offset = -8 if m.group("tz").upper() == "PST" else -7
        source_tz = timezone(timedelta(hours=offset))
        jst = timezone(timedelta(hours=9))
        yield m, d1, d2, start.replace(tzinfo=source_tz).astimezone(jst), end.replace(tzinfo=source_tz).astimezone(jst)


def _date_label(value):
    return f"{value.strftime('%b')}. {value.day}"


def _time_label(value):
    return value.strftime("%I:%M %p").lstrip("0")


def convert_pacific_times_to_jst(text, reference_date=None):
    """Convert only ranges explicitly labelled PST or PDT; leave ambiguous times alone."""
    result = text or ""
    for m, _, _, start, end in reversed(list(_ranges(result, reference_date))):
        replacement = f"{_date_label(start)} {_time_label(start)} – {_date_label(end)} {_time_label(end)} (JST)"
        result = result[:m.start()] + replacement + result[m.end():]
    return result


def convert_title_dates_to_jst(title, body, reference_date=None):
    """Update a title's date span when it exactly matches the schedule's source dates."""
    ranges = list(_ranges(body, reference_date))
    m = TITLE_RANGE.search(title or "")
    if not ranges or not m:
        return title
    _, source_start, source_end, jst_start, jst_end = ranges[0]
    try:
        if _date(m.group("d1"), _year(reference_date)) != source_start:
            return title
        if _date(m.group("d2"), _year(reference_date)) != source_end:
            return title
    except ValueError:
        return title
    a, b = _date_label(jst_start), _date_label(jst_end)
    replacement = a if a == b else f"{a}–{b}"
    return (title or "")[:m.start()] + replacement + (title or "")[m.end():]
