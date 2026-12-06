"""호출 기록 저장 실패가 AI 응답을 막지 않게 한다."""

import logging

from sqlalchemy.orm import Session

from app.models import AiLog

logger = logging.getLogger(__name__)


def record_log(
    db: Session, endpoint: str, input_text: str, version: str, meta: dict,
    *, ok: bool, error_code: str | None = None,
    grounded: bool | None = None, dropped_count: int | None = None,
) -> int | None:
    try:
        log = AiLog(
            endpoint=endpoint, input_text=input_text[:300], prompt_version=version,
            provider=meta.get("provider"), model=meta.get("model"),
            latency_ms=meta.get("latency_ms", 0), prompt_tokens=meta.get("prompt_tokens", 0),
            completion_tokens=meta.get("completion_tokens", 0), ok=ok, error_code=error_code,
            cache_hit=meta.get("cache_hit", False), fallback_used=meta.get("fallback_used", False),
            grounded=grounded, dropped_count=dropped_count,
        )
        db.add(log)
        db.flush()
        log_id = log.id
        db.commit()
        return log_id
    except Exception:  # 기록 저장 문제는 사용자 응답과 분리한다.
        try:
            db.rollback()
        except Exception:
            pass
        logger.warning("AI 호출 기록을 저장하지 못했어요.")
        return None
