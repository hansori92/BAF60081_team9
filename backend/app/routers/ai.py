import math
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from app.ai import llm
from app.ai.draft import draft_activity
from app.ai.logs import record_log
from app.ai.parse import parse_text
from app.ai.prompts import get_prompt_version
from app.ai.schemas import AskRequest, DraftRequest, DraftResponse, FeedbackRequest, ParseRequest, ParseResponse
from app.config import get_settings
from app.database import get_db
from app.models import Activity, AiLog

router = APIRouter(prefix="/ai", tags=["AI"])


def _failed(db: Session, endpoint: str, text: str, version: str, error: llm.LLMError):
    record_log(db, endpoint, text, version, error.meta, ok=False, error_code=error.code)
    headers = None
    status_code = 503
    if error.code == "rate_limit":
        status_code = 429
        headers = {"Retry-After": str(math.ceil(error.retry_after) if error.retry_after is not None else 1)}
    raise HTTPException(
        status_code=status_code, detail={"code": error.code, "message": error.message}, headers=headers,
    )


@router.post("/parse", response_model=ParseResponse)
def parse(request: ParseRequest, db: Session = Depends(get_db)):
    version = get_prompt_version("parse")
    try:
        result = parse_text(request.text, version)
    except llm.LLMError as error:
        _failed(db, "/ai/parse", request.text, version, error)
    result.log_id = record_log(
        db, "/ai/parse", request.text, version, result.meta, ok=True,
        dropped_count=sum(" 제거" in fix for fix in result.server_fixes),
    )
    return result


@router.post("/draft", response_model=DraftResponse)
def draft(request: DraftRequest, db: Session = Depends(get_db)):
    version = get_prompt_version("draft")
    text = f"activity_id={request.activity_id}, tone={request.tone}"
    try:
        result = draft_activity(db, request.activity_id, request.tone, version)
    except llm.LLMError as error:
        _failed(db, "/ai/draft", text, version, error)
    result.log_id = record_log(
        db, "/ai/draft", text, version, result.meta, ok=True,
        grounded=not any("행사 정보에 없는 숫자" in warning for warning in result.warnings),
    )
    return result


@router.post("/feedback")
def feedback(request: FeedbackRequest, db: Session = Depends(get_db)):
    log = db.get(AiLog, request.log_id)
    if log is None:
        raise HTTPException(status_code=404, detail="AI 호출 기록을 찾을 수 없습니다.")
    log.feedback = request.score
    log.feedback_reason = request.reason
    db.commit()
    return {"ok": True}


def _provider_status(base_url: str, model: str) -> dict:
    try:
        host = urlsplit(base_url).hostname or ""
    except ValueError:
        host = ""
    return {"model": model, "base_url_host": host}


@router.get("/status")
def status():
    settings = get_settings()
    fallback = None
    if all((settings.llm_fallback_base_url, settings.llm_fallback_api_key, settings.llm_fallback_model)):
        fallback = _provider_status(settings.llm_fallback_base_url, settings.llm_fallback_model)
    return {
        "configured": bool(llm.get_providers()),
        "primary": _provider_status(settings.llm_base_url, settings.llm_model),
        "fallback": fallback, "prompt_version": settings.prompt_version,
        "cache_size": llm.cache_size(),
    }


@router.post("/reindex")
def run_reindex(
    x_collect_token: str | None = Header(None),
    config: str | None = Query(None, pattern="^[A-E]$"), limit: int | None = Query(None, ge=1),
    offset: int = Query(0, ge=0), db: Session = Depends(get_db),
):
    from app.ai.embed import get_embedder
    from app.ai.indexer import reindex
    from app.ai.store import get_store
    from app.routers.collect import check_token
    check_token(x_collect_token)
    # 설정을 안 주면 검색과 같은 운영 설정(RAG_CONFIG)으로 색인한다.
    config = config or get_settings().rag_config
    try:
        result = reindex(db, get_store(), get_embedder(), config, limit, offset=offset)
        # 반복 실행에서 같은 첫 묶음만 읽지 않도록 다음 위치와 남은 수를 알려 준다.
        return dict(result, remaining=max(0, db.query(Activity).count()-offset-result["activities"]))
    except llm.LLMError as error:
        _failed(db, "/ai/reindex", f"config={config}", get_prompt_version("ask"), error)


@router.post("/ask")
def ask_question(request: AskRequest, db: Session = Depends(get_db)):
    from app.ai.ask import ask
    try:
        return ask(db, request.question, request.include_ended)
    except llm.LLMError as error:
        _failed(db, "/ai/ask", request.question, get_prompt_version("ask"), error)
