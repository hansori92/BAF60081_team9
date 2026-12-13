import math
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.ai import guard, llm
from app.ai.draft import draft_activity
from app.ai.logs import record_log
from app.ai.parse import parse_text
from app.ai.privacy import mask_pii
from app.ai.prompts import get_prompt_version
from app.ai.schemas import AskRequest, DraftRequest, DraftResponse, FeedbackRequest, ParseRequest, ParseResponse, RankRequest
from app.config import get_settings, setting_warnings
from app.database import get_db
from app.models import Activity, AiLog

router = APIRouter(prefix="/ai", tags=["AI"])

# 일반 이용자가 부르는 AI 기능은 모두 분당 한도를 거친다 (guard.check_rate).
_LIMITED = [Depends(guard.check_rate)]


def _failed(db: Session, endpoint: str, text: str, version: str, error: llm.LLMError):
    record_log(db, endpoint, text, version, error.meta, ok=False, error_code=error.code)
    headers = None
    status_code = 503
    if error.code in ("rate_limit", "daily_budget"):
        status_code = 429
        headers = {"Retry-After": str(math.ceil(error.retry_after) if error.retry_after is not None else 1)}
    raise HTTPException(
        status_code=status_code, detail={"code": error.code, "message": error.message}, headers=headers,
    )


@router.post("/parse", response_model=ParseResponse, dependencies=_LIMITED)
def parse(request: ParseRequest, http: Request, db: Session = Depends(get_db)):
    version = get_prompt_version("parse")
    text, masked = mask_pii(request.text)
    try:
        with guard.budget_scope(db, guard.has_priority(http)), guard.deadline(get_settings().ai_request_budget):
            result = parse_text(text, version)
    except llm.LLMError as error:
        _failed(db, "/ai/parse", text, version, error)
    if masked:
        result.server_fixes = [*result.server_fixes, f"개인정보로 보이는 글 {masked}곳을 가리고 처리"]
    result.log_id = record_log(
        db, "/ai/parse", text, version, result.meta, ok=True,
        dropped_count=sum(" 제거" in fix for fix in result.server_fixes),
    )
    return result


@router.post("/draft", response_model=DraftResponse, dependencies=_LIMITED)
def draft(request: DraftRequest, http: Request, db: Session = Depends(get_db)):
    version = get_prompt_version("draft")
    text = f"activity_id={request.activity_id}, tone={request.tone}"
    try:
        with guard.budget_scope(db, guard.has_priority(http)), guard.deadline(get_settings().ai_request_budget):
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
    log.feedback_reason = mask_pii(request.reason)[0] if request.reason else request.reason
    db.commit()
    return {"ok": True}


def _provider_status(base_url: str, model: str) -> dict:
    try:
        host = urlsplit(base_url).hostname or ""
    except ValueError:
        host = ""
    return {"model": model, "base_url_host": host}


@router.get("/status")
def status(db: Session = Depends(get_db)):
    settings = get_settings()
    fallback = None
    if all((settings.llm_fallback_base_url, settings.llm_fallback_api_key, settings.llm_fallback_model)):
        fallback = _provider_status(settings.llm_fallback_base_url, settings.llm_fallback_model)
    try:
        usage = guard.usage_today(db)
    except Exception:  # 상태 확인은 DB 문제로 실패하지 않게 한다.
        usage = None
        db.rollback()
    return {
        "configured": bool(llm.get_providers()),
        "primary": _provider_status(settings.llm_base_url, settings.llm_model),
        "fallback": fallback, "prompt_version": settings.prompt_version,
        "rag": {"config": settings.rag_config, "top_k": settings.rag_top_k, "min_sim": settings.rag_min_sim},
        "cache_size": llm.cache_size(),
        "limits": {
            "per_ip_per_minute": settings.ai_rate_per_minute,
            "global_per_minute": settings.ai_global_per_minute,
            "request_budget_s": settings.ai_request_budget,
            "blocked_since_start": guard.limiter.blocked,
        },
        "usage_today": usage,
        "warnings": setting_warnings(settings),
    }


@router.get("/metrics")
def metrics(days: int = Query(7, ge=1, le=30), db: Session = Depends(get_db)):
    """AI 비기능 지표 (발표자 보기의 '운영 지표' 화면). 입력 문장은 내보내지 않는다."""
    from app.ai.metrics import build_metrics
    return build_metrics(db, days)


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


def _check_rank_rate(request: Request) -> None:
    """의미 순위는 검색마다 따라붙으므로 AI 질문과 다른 칸에서 따로 센다 (검색 횟수를 깎지 않게)."""
    settings = get_settings()
    wait = guard.limiter.hit(f"rank:{guard.client_key(request)}", settings.ai_rate_per_minute)
    if wait is not None:
        raise HTTPException(status_code=429, detail={"code": "rate_limit", "message": "의미 순위 요청이 많아요. 잠시 뒤 다시 시도해 주세요."},
                            headers={"Retry-After": str(max(1, math.ceil(wait)))})


@router.post("/rank", dependencies=[Depends(_check_rank_rate)])
def rank_by_meaning(request: RankRequest):
    """취향어와 의미가 가까운 순서. 실패해도 화면은 기존 순서를 그대로 쓰므로 원인만 알려 준다."""
    from app.ai.rank import rank
    try:
        with guard.deadline(10):
            return rank(request.terms, request.ids)
    except llm.LLMError as error:
        raise HTTPException(status_code=429 if error.code == "rate_limit" else 503,
                            detail={"code": error.code, "message": error.message})
    except Exception:
        raise HTTPException(status_code=503, detail={"code": "upstream", "message": "의미 순위를 계산하지 못했어요. 기존 순서로 보여 줘요."})


@router.post("/ask", dependencies=_LIMITED)
def ask_question(request: AskRequest, http: Request, db: Session = Depends(get_db)):
    from app.ai.ask import ask
    question, masked = mask_pii(request.question)
    try:
        with guard.budget_scope(db, guard.has_priority(http)), guard.deadline(get_settings().ai_request_budget):
            result = ask(db, question, request.include_ended)
    except llm.LLMError as error:
        _failed(db, "/ai/ask", question, get_prompt_version("ask"), error)
    if masked:
        result["trace"]["masked"] = masked
    return result
