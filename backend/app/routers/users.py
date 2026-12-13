from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth import actor_from_token, check_user, new_token
from app.database import get_db
from app.models import Meetup, Participant, User
from app.schemas import MeetupOut, UserCreate, UserCreatedOut, UserOut, UserUpdate

router = APIRouter(prefix="/users", tags=["users"])


@router.post("", response_model=UserCreatedOut, status_code=201)
def create_user(payload: UserCreate, db: Session = Depends(get_db)):
    """합류. 응답의 token(본인 확인 열쇠)은 이때 한 번만 준다. 브라우저에 저장해 두고
    글쓰기·참여·나가기·수정 요청에 X-User-Token 머리글로 보낸다 (app/auth.py)."""
    taken = db.query(User.user_id).filter(func.lower(User.nickname) == payload.nickname.lower()).first()
    if taken:
        raise HTTPException(status_code=409, detail="이미 사용 중인 닉네임이에요. 다른 닉네임을 써 주세요.")
    token, token_hash = new_token()
    user = User(**payload.model_dump(), token_hash=token_hash)
    db.add(user)
    db.commit()
    db.refresh(user)
    return UserCreatedOut(**UserOut.model_validate(user).model_dump(), token=token)


@router.get("", response_model=list[UserOut])
def list_users(db: Session = Depends(get_db)):
    return db.query(User).order_by(User.user_id.desc()).all()


def _me(db: Session, token: str | None) -> User:
    user = actor_from_token(db, token)
    if not user:
        raise HTTPException(status_code=401, detail="열쇠가 맞지 않아요. 코드를 다시 확인해 주세요.")
    return user


# '/me'는 '/{user_id}'보다 먼저 둔다 (그래야 'me'를 번호로 읽으려다 실패하지 않는다)
@router.get("/me", response_model=UserOut)
def who_am_i(db: Session = Depends(get_db), x_user_token: str | None = Header(default=None)):
    """X-User-Token 열쇠의 주인. 다른 기기로 닉네임을 옮길 때 코드가 맞는지 확인하는 데 쓴다."""
    return _me(db, x_user_token)


@router.get("/me/meetups", response_model=list[MeetupOut])
def my_meetups(db: Session = Depends(get_db), x_user_token: str | None = Header(default=None)):
    """내가 들어간 모임(모임장 포함). 다른 기기에서도 '내 모임' 목록을 채울 수 있게."""
    from app.routers.meetups import _meetup_outs  # 순환 import를 피하려고 여기서 부른다

    user = _me(db, x_user_token)
    rows = (
        db.query(Meetup)
        .join(Participant, Participant.meetup_id == Meetup.meetup_id)
        .filter(Participant.user_id == user.user_id)
        .order_by(Meetup.created_at.desc())
        .limit(50)
        .all()
    )
    return _meetup_outs(db, rows)


@router.get("/{user_id}", response_model=UserOut)
def get_user(user_id: int, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="이용자를 찾을 수 없습니다.")
    return user


@router.patch("/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    payload: UserUpdate,
    db: Session = Depends(get_db),
    x_user_token: str | None = Header(default=None),
):
    """내 정보 수정. 조건이 있는 모임에 참여하려고 연령대·성별을 나중에 채울 때 쓴다.

    같은 user_id를 유지하므로 이미 참여한 모임·메시지는 그대로 남는다. 본인만 고칠 수 있다.
    """
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="이용자를 찾을 수 없습니다.")
    check_user(user, x_user_token)

    updates = payload.model_dump(exclude_unset=True)
    for key, value in updates.items():
        if isinstance(value, str):
            value = value.strip()
            # 빈 값·"선택 안 함"은 입력 안 한 것으로 저장
            if value in ("", "선택 안 함"):
                value = None
        if key == "nickname":
            if value is None:
                raise HTTPException(status_code=400, detail="닉네임을 입력해 주세요.")
            # 합류(POST /users)와 같이, 다른 사람이 쓰는 닉네임으로는 바꿀 수 없다 (대소문자 무시)
            taken = (
                db.query(User.user_id)
                .filter(func.lower(User.nickname) == value.lower(), User.user_id != user_id)
                .first()
            )
            if taken:
                raise HTTPException(status_code=409, detail="이미 사용 중인 닉네임이에요. 다른 닉네임을 써 주세요.")
        setattr(user, key, value)

    db.commit()
    db.refresh(user)
    return user
