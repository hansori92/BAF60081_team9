"""본인 확인용 열쇠(토큰).

로그인이 없는 서비스라, 예전에는 요청에 담긴 user_id만 믿었다. 그래서 남의 번호만 알면
그 사람인 척 글을 쓰거나 모임에서 내보낼 수 있었다.

이제 닉네임을 만들 때(POST /users) 서버가 열쇠를 한 번 내주고, 그 사람 브라우저만 이것을 기억한다.
글쓰기·참여·나가기·모임 수정처럼 '누가' 하는지가 중요한 요청은 X-User-Token 머리글로 열쇠를 함께 보낸다.
서버는 열쇠 자체가 아니라 sha256 값만 저장한다 (DB가 새어도 열쇠를 알 수 없게).

열쇠가 생기기 전에 만든 예전 이용자(token_hash가 비어 있음)는 지금처럼 user_id만으로 쓸 수 있다.
발표 전 화면(frontend/)과 이미 합류한 사람이 갑자기 막히지 않게 하려는 것이다.
"""

import hashlib
import secrets

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import User

TOKEN_HEADER = "X-User-Token"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> tuple[str, str]:
    """(이용자에게 줄 열쇠, DB에 넣을 sha256)."""
    token = secrets.token_urlsafe(24)
    return token, hash_token(token)


def token_matches(user: User, token: str | None) -> bool:
    return bool(user.token_hash and token and secrets.compare_digest(hash_token(token), user.token_hash))


def check_user(user: User, token: str | None) -> None:
    """이 요청이 정말 user 본인이 보낸 것인지 확인한다. 예전 이용자(열쇠 없음)는 통과."""
    if user.token_hash is None:
        return
    if not token_matches(user, token):
        raise HTTPException(
            status_code=401,
            detail="본인 확인에 실패했어요. 이 닉네임을 만든 브라우저에서만 쓸 수 있어요.",
        )


def actor_from_token(db: Session, token: str | None) -> User | None:
    """열쇠의 주인. 열쇠가 없거나 맞는 사람이 없으면 None."""
    if not token:
        return None
    return db.query(User).filter(User.token_hash == hash_token(token)).one_or_none()
