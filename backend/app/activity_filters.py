"""행사 목록과 AI가 함께 쓰는 검색 조건. 기존 목록의 동작을 유지한다."""
from fastapi import HTTPException
from sqlalchemy import func, or_

from app.collectors.common import AREAS, DAEJEON_LAT_MAX, SEOUL_LAT_MIN
from app.models import Activity


def filter_query(q, *, region=None, city=None, activity_type=None, date_from=None,
                 date_to=None, age_months=None, max_runtime=None):
    if region:
        q = q.filter(Activity.region == region)
    if city:
        if city not in AREAS:
            raise HTTPException(status_code=422, detail=f"city는 {', '.join(AREAS)} 중 하나여야 해요.")
        q = q.filter(Activity.region.in_(AREAS[city]["gu"]))
        # 중구처럼 겹치는 구는 위도로 가르고, 좌표가 없으면 남긴다.
        lat_ok = Activity.lat >= SEOUL_LAT_MIN if city == "서울" else Activity.lat <= DAEJEON_LAT_MAX
        q = q.filter(or_(Activity.lat.is_(None), lat_ok))
    if activity_type:
        q = q.filter(Activity.activity_type == activity_type)
    # 행사 기간이 조회 범위와 하루라도 겹치면 남긴다.
    last_day = func.coalesce(Activity.ends_at, Activity.starts_at)
    if date_from:
        q = q.filter(last_day >= date_from)
    if date_to:
        q = q.filter(Activity.starts_at <= date_to)
    if age_months is not None:
        q = q.filter(Activity.min_age_months.isnot(None), Activity.min_age_months <= age_months)
    if max_runtime is not None:
        q = q.filter(Activity.runtime_min.isnot(None), Activity.runtime_min <= max_runtime)
    return q
