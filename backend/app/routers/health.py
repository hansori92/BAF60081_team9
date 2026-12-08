"""깊은 상태 확인. /health는 서버가 떠 있는지만 보고, /health/deep은 서비스가 제대로 쓸 만한지까지 본다.

- DB에 실제로 질문해 보고(SELECT 1) 걸린 시간을 잰다.
- 마지막 행사 수집이 언제였는지, 자료가 오래되지 않았는지 본다 (매일 수집이 멈춘 걸 알아채기).
- AI 설정·오늘 사용량·위험한 설정을 함께 보여 준다. 비밀값은 내보내지 않는다.

keep-warm 작업이 10분마다 이 주소를 불러 서버와 DB를 함께 깨워 두고, 오래된 자료를 경고한다.
화면(web)은 여기 있는 마지막 수집 시각으로 '행사 정보 기준'을 보여 준다.
"""

from datetime import datetime, time
from time import perf_counter

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import func, or_, text
from sqlalchemy.orm import Session

from app.ai import guard, llm
from app.config import get_settings, setting_warnings
from app.database import get_db
from app.models import Activity, CollectRun, now_kst

router = APIRouter(tags=["health"])


def data_freshness(db: Session, now: datetime | None = None) -> dict:
    """행사 자료가 얼마나 최신인지. 마지막 '실제 저장' 수집과 진행 중 행사 수를 본다."""
    settings = get_settings()
    now = now or now_kst()
    last = (
        db.query(CollectRun)
        .filter(CollectRun.kind == "activities", CollectRun.dry_run.is_(False), CollectRun.finished_at.is_not(None))
        .order_by(CollectRun.finished_at.desc(), CollectRun.id.desc())
        .first()
    )
    end = func.coalesce(Activity.ends_at, Activity.starts_at)
    ongoing_filter = or_(end.is_(None), end >= datetime.combine(now.date(), time.min))
    by_source = dict(
        db.query(Activity.source, func.count(Activity.activity_id)).filter(ongoing_filter).group_by(Activity.source).all()
    )
    age_hours = None
    if last is not None:
        age_hours = round((now - last.finished_at).total_seconds() / 3600, 1)
    return {
        "last_collect_at": last.finished_at.isoformat(timespec="minutes") if last else None,
        "last_collect_ok": last.ok if last else None,
        "last_collect_errors": last.error_count if last else None,
        "age_hours": age_hours,
        "stale_after_hours": settings.data_stale_hours,
        # 수집 기록이 아예 없으면(로컬 시드만 있는 경우) 오래됐는지 판단하지 않는다.
        "stale": age_hours is not None and age_hours > settings.data_stale_hours,
        "activities": db.query(func.count(Activity.activity_id)).scalar() or 0,
        "ongoing": sum(by_source.values()),
        "ongoing_by_source": by_source,
    }


@router.get("/health/deep")
def health_deep(db: Session = Depends(get_db)):
    settings = get_settings()
    started = perf_counter()
    report: dict = {"checked_at": now_kst().isoformat(timespec="seconds")}
    try:
        db.execute(text("SELECT 1"))
        report["db"] = {"ok": True, "latency_ms": round((perf_counter() - started) * 1000, 1)}
    except Exception as exc:  # DB가 끊긴 경우: 원인 종류만 남기고 접속 정보는 내보내지 않는다.
        db.rollback()
        report["db"] = {"ok": False, "error": type(exc).__name__}
        report["status"] = "down"
        report["warnings"] = setting_warnings(settings)
        return JSONResponse(status_code=503, content=report)

    report["data"] = data_freshness(db)
    try:
        usage = guard.usage_today(db)
    except Exception:
        usage = None
        db.rollback()
    report["ai"] = {
        "configured": bool(llm.get_providers()),
        "embed_configured": bool(settings.gemini_api_key),
        "fallback_configured": bool(settings.llm_fallback_model),
        "cache_size": llm.cache_size(),
        "usage_today": usage,
    }
    report["warnings"] = setting_warnings(settings)
    degraded = report["data"]["stale"] or (usage is not None and usage["remaining_public"] == 0)
    report["status"] = "degraded" if degraded else "ok"
    return report
