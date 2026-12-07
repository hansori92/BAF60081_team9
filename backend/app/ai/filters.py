"""질문 조건으로 검색 가능한 행사 번호를 고른다."""
import calendar
import re
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, or_

from app.activity_filters import filter_query
from app.ai.chunking import value
from app.models import Activity, KST, now_kst


def date_range(preset, today):
    if isinstance(today, datetime):
        today = today.astimezone(KST).date() if today.tzinfo else today.date()
    start = end = today
    dow = (today.weekday()+1) % 7
    if preset == "tomorrow":
        start = end = today + timedelta(days=1)
    elif preset == "weekend":
        start = today if dow in (0, 6) else today + timedelta(days=(6-dow) % 7)
        end = today if dow == 0 else start + timedelta(days=1)
    elif preset == "nextweekend":
        start = today + timedelta(days=12-today.weekday())
        end = start + timedelta(days=1)
    elif preset == "thisweek":
        end = today + timedelta(days=(7-dow) % 7)
    elif preset == "nextweek":
        start = today + timedelta(days=((8-dow) % 7) or 7)
        end = start + timedelta(days=6)
    elif preset == "month":
        end = date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])
    elif preset != "today":
        raise ValueError("알 수 없는 날짜 조건이에요.")
    return datetime.combine(start, time.min), datetime.combine(end, time.max)


def min_cost(activity):
    raw = value(activity, "cost")
    if not raw or raw.strip() == "None":
        raw = value(activity, "description") or ""
    if "무료" in raw:
        return 0
    nums = re.findall(r"(\d{1,3}(?:,\d{3})+|\d{3,})\s*원", raw)
    return min(int(n.replace(",", "")) for n in nums) if nums else None


def allowed_ids(db, conditions, include_ended=False, today: date | None = None, *, trace=None):
    today = today or now_kst().date()
    c = conditions
    fields = (c.city, c.region, c.activity_type, c.date_preset, c.date_from, c.date_to, c.max_cost,
              c.free_only, c.age_months, c.max_runtime)
    if include_ended and all(v is None or v is False for v in fields):
        return None
    if isinstance(today, datetime):
        today = today.astimezone(KST).date() if today.tzinfo else today.date()
    if c.date_from or c.date_to:
        dates = (datetime.combine(date.fromisoformat(c.date_from), time.min) if c.date_from else None,
                 datetime.combine(date.fromisoformat(c.date_to), time.max) if c.date_to else None)
    else:
        dates = date_range(c.date_preset, today) if c.date_preset else (None, None)
    q = filter_query(db.query(Activity), city=c.city, region=c.region, activity_type=c.activity_type,
                     date_from=dates[0], date_to=dates[1], age_months=c.age_months, max_runtime=c.max_runtime)
    if not include_ended:
        last = func.coalesce(Activity.ends_at, Activity.starts_at)
        q = q.filter(or_(last.is_(None), last >= datetime.combine(today, time.min)))
    rows, unknown = [], 0
    for row in q.all():
        if c.free_only or c.max_cost is not None:
            price = min_cost(row)
            if price is None:
                unknown += 1
            elif (c.free_only and price != 0) or (c.max_cost is not None and price > c.max_cost):
                continue
        rows.append(row.activity_id)
    if unknown and trace is not None:
        trace.setdefault("notes", []).append(f"가격 모름 {unknown}건")
        trace["price_unknown"] = unknown
    return rows
