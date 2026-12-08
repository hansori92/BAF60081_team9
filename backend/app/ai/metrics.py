"""AI 비기능 지표: ai_logs에 매번 남는 기록으로 속도·성공률·캐시·예비 전환·한도 사용을 계산한다.

목표값(SLO)은 docs/ai/NFR.md와 같다. 바꿀 때는 두 곳을 함께 고친다.
입력 문장(input_text)은 지표에 쓰지 않고 내보내지도 않는다 (개인정보).
"""

import math
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta

from sqlalchemy.orm import Session

from app.ai import guard
from app.models import AiLog, now_kst

USER_ENDPOINTS = ("/ai/ask", "/ai/parse", "/ai/draft")
# 우리 보호 장치가 일부러 막은 요청. 장애가 아니라 의도한 동작이라 성공률 계산에서 뺀다.
PROTECTION_ERRORS = ("daily_budget", "rate_limit_local")

SLO = {
    "ask_p95_ms": 8000,       # 질문 답변(캐시 제외) 95%가 8초 안에 끝난다
    "parse_p95_ms": 3000,     # 조건 추출(캐시 제외) 95%가 3초 안에 끝난다
    "success_rate": 0.95,     # 보호 장치로 막은 요청을 빼고 95% 이상 성공한다
    # 하루 사용량 목표는 일반 이용자 한도(AI_DAILY_BUDGET - AI_DAILY_RESERVE)를 그대로 쓴다.
}

# 질문 답변 응답 시간 분포 구간(초). 마지막 구간은 '12초 넘음'.
LATENCY_BUCKETS_S = (1, 2, 3, 5, 8, 12)


def percentile(values: list[float], q: float) -> float | None:
    """가장 가까운 순위 방식의 백분위수. 값이 없으면 None."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(len(ordered) * q))
    return ordered[rank - 1]


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _summarize(rows: list[AiLog]) -> dict:
    total = len(rows)
    protected = sum(1 for r in rows if r.error_code in PROTECTION_ERRORS)
    counted = total - protected
    ok = sum(1 for r in rows if r.ok)
    live = [r for r in rows if r.ok and not r.cache_hit]
    by_endpoint_latency = defaultdict(list)
    for r in live:
        by_endpoint_latency[r.endpoint].append(r.latency_ms or 0)
    ask_ok = [r for r in rows if r.endpoint == "/ai/ask" and r.ok]
    votes = [r.feedback for r in rows if r.feedback in (1, -1)]
    return {
        "requests": total,
        "ok": ok,
        "protected": protected,
        "success_rate": _rate(ok, counted),
        "cache_hit_rate": _rate(sum(1 for r in rows if r.cache_hit), total),
        "fallback_rate": _rate(sum(1 for r in live if r.fallback_used), len(live)),
        "errors": dict(Counter(r.error_code for r in rows if not r.ok and r.error_code)),
        "latency_ms": {
            endpoint: {
                "count": len(values), "p50": percentile(values, 0.5), "p95": percentile(values, 0.95),
            }
            for endpoint, values in sorted(by_endpoint_latency.items())
        },
        "avg_tokens": {
            "prompt": round(sum(r.prompt_tokens or 0 for r in live) / len(live)) if live else None,
            "completion": round(sum(r.completion_tokens or 0 for r in live) / len(live)) if live else None,
        },
        # 근거 검증을 통과한 답변 비율. 정상적인 '자료에 없어요' 거절도 통과 못 한 것으로 세므로 참고값이다.
        "grounded_rate": _rate(sum(1 for r in ask_ok if r.grounded), len(ask_ok)),
        "feedback": {"up": votes.count(1), "down": votes.count(-1)},
    }


def build_metrics(db: Session, days: int = 7, now: datetime | None = None) -> dict:
    now = now or now_kst()
    first_day = now.date() - timedelta(days=days - 1)
    start = datetime.combine(first_day, time.min)
    rows = (
        db.query(AiLog)
        .filter(AiLog.created_at >= start, AiLog.endpoint.in_(USER_ENDPOINTS))
        .order_by(AiLog.created_at, AiLog.id)
        .limit(50000)
        .all()
    )
    by_day: dict = {first_day + timedelta(days=i): [] for i in range(days)}
    for r in rows:
        by_day.setdefault(r.created_at.date(), []).append(r)

    overall = _summarize(rows)
    usage = guard.usage_today(db, now)

    ask_live = [r.latency_ms or 0 for r in rows if r.endpoint == "/ai/ask" and r.ok and not r.cache_hit]
    histogram = []
    lower = 0
    for upper in (*LATENCY_BUCKETS_S, None):
        if upper is None:
            count = sum(1 for v in ask_live if v >= lower * 1000)
        else:
            count = sum(1 for v in ask_live if lower * 1000 <= v < upper * 1000)
        histogram.append({"from_s": lower, "to_s": upper, "count": count})
        lower = upper if upper is not None else lower

    ask_p95 = overall["latency_ms"].get("/ai/ask", {}).get("p95")
    parse_p95 = overall["latency_ms"].get("/ai/parse", {}).get("p95")
    slo = [
        _slo("질문 답변 p95 (캐시 제외)", ask_p95, SLO["ask_p95_ms"], "ms", lower_is_better=True),
        _slo("조건 추출 p95 (캐시 제외)", parse_p95, SLO["parse_p95_ms"], "ms", lower_is_better=True),
        _slo("AI 요청 성공률 (보호 장치 제외)", overall["success_rate"], SLO["success_rate"], "ratio"),
        _slo("오늘 AI 사용량 (추정)", usage["used"], usage["public_limit"], "calls", lower_is_better=True),
    ]
    return {
        "as_of": now.isoformat(timespec="minutes"),
        "days": days,
        "overall": overall,
        "daily": [
            {"date": day.isoformat(), **_summarize(items)} for day, items in sorted(by_day.items())
        ],
        "ask_latency_histogram": histogram,
        "usage_today": usage,
        "blocked_by_rate_limit_since_start": guard.limiter.blocked,
        "slo": slo,
        "recent_errors": [
            {"at": r.created_at.isoformat(timespec="seconds"), "endpoint": r.endpoint, "code": r.error_code}
            for r in reversed([r for r in rows if not r.ok][-10:])
        ],
    }


def _slo(name: str, value, target, unit: str, *, lower_is_better: bool = False) -> dict:
    met = None
    if value is not None and target is not None:
        met = value <= target if lower_is_better else value >= target
    return {"name": name, "value": value, "target": target, "unit": unit,
            "lower_is_better": lower_is_better, "met": met}
