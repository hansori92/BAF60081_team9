import json
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.activity_filters import filter_query
from app.auth import check_user
from app.database import get_db
from app.models import Activity, Like, Meetup, Participant, User, now_kst
from app.schemas import (
    ActivityCreate,
    ActivityDetailOut,
    ActivityDetailText,
    ActivityOut,
    LikeCreate,
    MeetupOut,
)

router = APIRouter(prefix="/activities", tags=["activities"])


def _meetup_outs(db: Session, meetups: list[Meetup]) -> list[MeetupOut]:
    """모임 목록 + 참여자 수. 모임마다 따로 세지 않고 한 번에 센다."""
    counts: dict[int, int] = {}
    if meetups:
        counts = dict(
            db.query(Participant.meetup_id, func.count(Participant.id))
            .filter(Participant.meetup_id.in_([m.meetup_id for m in meetups]))
            .group_by(Participant.meetup_id)
            .all()
        )
    outs = []
    for m in meetups:
        data = MeetupOut.model_validate(m)
        data.participant_count = counts.get(m.meetup_id, 0)
        outs.append(data)
    return outs


@router.get("", response_model=list[ActivityOut])
def list_activities(
    region: str | None = None,
    city: str | None = Query(
        None,
        description="서울 또는 대전. 그 도시의 구만 보여준다. '중구'처럼 두 도시에 다 있는 구는 좌표로 가른다",
    ),
    activity_type: str | None = Query(None, alias="type"),
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    age_months: int | None = Query(
        None, ge=0, le=300,
        description="이 나이(개월)인 사람도 볼 수 있는 행사만. 예: 36이면 '36개월 이상'까지. 관람연령을 모르는 행사는 뺀다",
    ),
    max_runtime: int | None = Query(None, ge=1, le=600, description="러닝타임이 이 분 이하인 행사만 (모르는 행사는 뺀다)"),
    limit: int = Query(1000, ge=1, le=2000, description="최대 몇 건까지 (기본 1000)"),
    offset: int = Query(0, ge=0, description="앞에서 몇 건 건너뛸지"),
    db: Session = Depends(get_db),
):
    q = filter_query(db.query(Activity), region=region, city=city, activity_type=activity_type,
                     date_from=date_from, date_to=date_to, age_months=age_months, max_runtime=max_runtime)
    last_day = func.coalesce(Activity.ends_at, Activity.starts_at)
    # 정렬: 지금 볼 수 있거나 곧 시작하는 것 먼저, 이미 끝난 것은 맨 뒤
    now = now_kst()
    is_over = case((last_day < now, 1), else_=0)
    next_time = case((Activity.starts_at < now, now), else_=Activity.starts_at)
    return q.order_by(
        is_over.asc(),
        next_time.asc().nullslast(),
        Activity.ends_at.asc().nullslast(),
        Activity.activity_id.asc(),
    ).offset(offset).limit(limit).all()


@router.get("/{activity_id}", response_model=ActivityDetailOut)
def get_activity(activity_id: int, db: Session = Depends(get_db)):
    activity = db.get(Activity, activity_id)
    if not activity:
        raise HTTPException(status_code=404, detail="활동을 찾을 수 없습니다.")
    meetups = (
        db.query(Meetup)
        .filter(Meetup.activity_id == activity_id)
        .order_by(Meetup.meet_at.asc().nullslast())
        .all()
    )
    like_count = db.query(Like).filter(Like.activity_id == activity_id).count()
    return ActivityDetailOut(
        activity=ActivityOut.model_validate(activity),
        meetups=_meetup_outs(db, meetups),
        like_count=like_count,
        detail=_detail_text(activity),
    )


def _detail_text(activity: Activity) -> ActivityDetailText | None:
    if not (activity.detail_text or activity.intro_images or activity.detail_checked_at or activity.image_text_at or activity.image_text):
        return None
    try:
        images = json.loads(activity.intro_images) if activity.intro_images else []
    except ValueError:
        images = []
    return ActivityDetailText(
        image_text=activity.image_text,
        image_text_model=activity.image_text_model,
        detail_text=activity.detail_text,
        detail_source=activity.detail_source,
        text_hash=activity.text_hash,
        intro_images=[u for u in images if isinstance(u, str)],
        detail_checked_at=activity.detail_checked_at,
    )


@router.post("", response_model=ActivityOut, status_code=201)
def create_activity(payload: ActivityCreate, db: Session = Depends(get_db)):
    """이용자가 직접 올리는 활동. 러닝만 가능하고, 출처(source)는 항상 'user'로 저장한다."""
    if payload.activity_type != "러닝":
        raise HTTPException(
            status_code=400,
            detail="공연·축제·전시는 공공 API에서 자동으로 수집됩니다. 직접 등록은 '러닝'만 가능합니다.",
        )
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="제목을 입력해 주세요.")
    data = payload.model_dump()
    data["title"] = title
    data["source"] = "user"
    activity = Activity(**data)
    db.add(activity)
    db.commit()
    db.refresh(activity)
    return activity


@router.post("/{activity_id}/likes", status_code=201)
def like_activity(
    activity_id: int,
    payload: LikeCreate,
    db: Session = Depends(get_db),
    x_user_token: str | None = Header(default=None),
):
    activity = db.get(Activity, activity_id)
    if not activity:
        raise HTTPException(status_code=404, detail="활동을 찾을 수 없습니다.")
    # 없는 이용자면 PostgreSQL 외래키 오류(500)가 나므로 먼저 404로 알려 준다
    # (DB를 정리한 뒤 휴대폰에 예전 계정이 남아 있을 때 생길 수 있다)
    liker = db.get(User, payload.user_id)
    if not liker:
        raise HTTPException(status_code=404, detail="이용자를 찾을 수 없습니다.")
    check_user(liker, x_user_token)
    existing = (
        db.query(Like)
        .filter(Like.activity_id == activity_id, Like.user_id == payload.user_id)
        .first()
    )
    if existing:
        return {"ok": True, "already": True}
    db.add(Like(user_id=payload.user_id, activity_id=activity_id))
    db.commit()
    return {"ok": True, "already": False}
