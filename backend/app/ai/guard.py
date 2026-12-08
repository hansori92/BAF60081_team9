"""AI 요청 보호 장치: 사람별·전체 분당 한도, 하루 무료 한도 예산, 요청 전체 마감 시간.

- 분당 한도: 한 사람(IP)이 스크립트로 AI를 계속 불러 무료 한도를 다 쓰는 일을 막는다.
- 하루 예산: 무료 한도(하루 500건) 중 일부(기본 100건)를 발표·운영용으로 남겨 둔다.
  캐시에 있는 질문은 외부 AI를 부르지 않으므로 예산이 바닥나도 답할 수 있다.
- 마감 시간: 질문 한 번이 화면의 기다림 한도(25초)를 넘기지 않게, 단계마다 남은 시간만큼만 기다린다.

서버가 한 대(Render 무료)라 분당 한도는 메모리에 둔다. 하루 예산은 재시작해도 사라지지 않게
ai_logs 표에서 센다.
"""

import contextvars
import hmac
import math
from collections import deque
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import KST, AiLog, now_kst

# Gemini 무료 한도는 미국 태평양 시간 자정(한국 오후 4~5시)에 초기화된다.
PACIFIC = ZoneInfo("America/Los_Angeles")

# 기록 한 줄이 외부 AI(답변 생성)를 몇 번 불렀는지 어림한다.
# /ai/ask는 조건 추출 + 답변 생성으로 2번이다. 캐시 적중은 0번.
CALLS_PER_ENDPOINT = {"/ai/ask": 2, "/ai/parse": 1, "/ai/draft": 1}
# 외부 AI를 부르기 전에 끝난 실패는 세지 않는다.
NO_CALL_ERRORS = ("daily_budget", "not_configured", "rate_limit_local")


# ── 분당 한도 ────────────────────────────────────────────────


class RateLimiter:
    """최근 window초 동안의 요청 시각을 key별로 기억하는 미닫이 창 방식."""

    def __init__(self, clock=monotonic):
        self.clock = clock
        self.hits: dict[str, deque] = {}
        self.lock = Lock()
        self.blocked = 0

    def hit(self, key: str, limit: int, window: float = 60.0) -> float | None:
        """한도 안이면 기록하고 None, 넘으면 몇 초 뒤에 다시 될지 돌려준다."""
        now = self.clock()
        with self.lock:
            queue = self.hits.setdefault(key, deque())
            while queue and now - queue[0] >= window:
                queue.popleft()
            if len(queue) >= limit:
                self.blocked += 1
                return max(0.1, window - (now - queue[0]))
            queue.append(now)
            # 오래된 key가 쌓여 메모리를 먹지 않게 가끔 정리한다.
            if len(self.hits) > 5000:
                for stale in [k for k, q in self.hits.items() if not q or now - q[-1] >= window]:
                    del self.hits[stale]
            return None

    def reset(self) -> None:
        with self.lock:
            self.hits.clear()
            self.blocked = 0


limiter = RateLimiter()


def client_key(request: Request) -> str:
    """요청한 사람을 IP로 구분한다. Vercel·Render를 거치면 진짜 IP는 X-Forwarded-For 맨 앞에 있다."""
    forwarded = request.headers.get("x-forwarded-for", "")
    first = forwarded.split(",")[0].strip()
    if first:
        return first[:64]
    return request.client.host if request.client else "unknown"


def _too_many(message: str, retry_after: float, code: str = "rate_limit") -> HTTPException:
    return HTTPException(
        status_code=429, detail={"code": code, "message": message},
        headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
    )


def check_rate(request: Request) -> None:
    """AI 엔드포인트 의존성. 사람별 한도를 먼저 보고, 그다음 서버 전체 한도를 본다."""
    settings = get_settings()
    wait = limiter.hit(f"ip:{client_key(request)}", settings.ai_rate_per_minute)
    if wait is not None:
        raise _too_many(f"AI 요청을 1분에 {settings.ai_rate_per_minute}번까지 받을 수 있어요. 잠시 뒤 다시 시도해 주세요.", wait)
    wait = limiter.hit("global", settings.ai_global_per_minute)
    if wait is not None:
        raise _too_many("지금 AI 요청이 몰려 있어요. 잠시 뒤 다시 시도해 주세요.", wait)


# ── 하루 예산 ────────────────────────────────────────────────


def quota_window(now: datetime | None = None) -> tuple[datetime, datetime]:
    """지금 쓰고 있는 무료 한도 하루의 시작·끝을 한국 시각(시간대 없는 값)으로 돌려준다."""
    now = now or now_kst()
    aware = now.replace(tzinfo=KST) if now.tzinfo is None else now
    pacific_day = aware.astimezone(PACIFIC).date()
    start = datetime.combine(pacific_day, time.min, PACIFIC)
    end = datetime.combine(pacific_day + timedelta(days=1), time.min, PACIFIC)
    to_kst = lambda value: value.astimezone(KST).replace(tzinfo=None)  # noqa: E731
    return to_kst(start), to_kst(end)


def usage_today(db: Session, now: datetime | None = None) -> dict:
    """오늘(무료 한도 기준) 외부 AI를 몇 번 불렀는지 ai_logs로 어림한다."""
    settings = get_settings()
    start, end = quota_window(now)
    rows = (
        db.query(AiLog.endpoint, func.count(AiLog.id))
        .filter(AiLog.created_at >= start, AiLog.created_at < end)
        .filter(AiLog.cache_hit.is_not(True))
        .filter((AiLog.error_code.is_(None)) | (AiLog.error_code.not_in(NO_CALL_ERRORS)))
        .group_by(AiLog.endpoint)
        .all()
    )
    used = sum(CALLS_PER_ENDPOINT.get(endpoint, 1) * count for endpoint, count in rows)
    public_limit = max(0, settings.ai_daily_budget - settings.ai_daily_reserve)
    current = now or now_kst()
    return {
        "used": used,
        "budget": settings.ai_daily_budget,
        "reserve": settings.ai_daily_reserve,
        "public_limit": public_limit,
        "remaining_public": max(0, public_limit - used),
        "remaining_total": max(0, settings.ai_daily_budget - used),
        "resets_at": end.isoformat(timespec="minutes"),
        "resets_in_s": max(0, round((end - (current.replace(tzinfo=None) if current.tzinfo else current)).total_seconds())),
        "estimated": True,
    }


def has_priority(request: Request) -> bool:
    token = get_settings().ai_priority_token
    given = request.headers.get("x-ai-priority", "")
    return bool(token) and bool(given) and hmac.compare_digest(given.encode(), token.encode())


# 요청 하나 동안만 살아 있는 값들. FastAPI 동기 함수는 작업 스레드에서 돌지만,
# 엔드포인트 안에서 정한 값은 같은 스레드의 하위 호출(llm.call_structured)까지 그대로 보인다.
_BUDGET_CHECK = contextvars.ContextVar("ai_budget_check", default=None)
_DEADLINE = contextvars.ContextVar("ai_deadline", default=None)


@contextmanager
def budget_scope(db: Session, priority: bool):
    """이 안에서 외부 AI를 처음 부르기 직전에 하루 예산을 확인한다 (캐시 적중이면 확인하지 않음)."""

    def check():
        from app.ai.llm import LLMError

        usage = usage_today(db)
        limit = usage["budget"] if priority else usage["public_limit"]
        if usage["used"] >= limit:
            error = LLMError(
                "daily_budget",
                "오늘 쓸 수 있는 AI 사용량을 다 썼어요. 기본 검색 결과로 보여 드릴게요.",
                retry_after=usage["resets_in_s"],
            )
            raise error

    token = _BUDGET_CHECK.set(check)
    try:
        yield
    finally:
        _BUDGET_CHECK.reset(token)


def check_budget() -> None:
    check = _BUDGET_CHECK.get()
    if check is not None:
        check()


# ── 마감 시간 ────────────────────────────────────────────────


@contextmanager
def deadline(seconds: float):
    """지금부터 seconds초 안에 끝내야 한다. 바깥에 더 이른 마감이 있으면 그쪽을 따른다."""
    candidate = monotonic() + max(0.0, seconds)
    outer = _DEADLINE.get()
    token = _DEADLINE.set(candidate if outer is None else min(outer, candidate))
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def time_left() -> float | None:
    """마감까지 남은 초. 마감이 없으면 None."""
    end = _DEADLINE.get()
    return None if end is None else end - monotonic()


def call_timeout(default: float, minimum: float = 1.0) -> float | None:
    """외부 호출 한 번에 줄 수 있는 시간. 남은 시간이 minimum보다 적으면 None(부르지 말 것)."""
    left = time_left()
    if left is None:
        return default
    if left < minimum:
        return None
    return min(default, left)
