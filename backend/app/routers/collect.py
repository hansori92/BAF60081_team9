import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from app.collectors import CollectOptions, collect
from app.collectors import kopis_stats
from app.collectors.common import CollectError
from app.config import get_settings
from app.database import get_db
from app.schemas import ImageTextUpload

router = APIRouter(prefix="/collect", tags=["collect"])


def check_token(x_collect_token: str | None):
    """x-collect-token이 Render 환경변수 COLLECT_TOKEN과 같은지 확인하고 설정을 돌려준다."""
    settings = get_settings()
    if not settings.collect_token:
        raise HTTPException(
            status_code=503,
            detail="COLLECT_TOKEN이 설정되지 않아 수집을 막아 두었어요. Render 환경변수에 COLLECT_TOKEN을 넣고 재배포하세요.",
        )
    if not x_collect_token or not hmac.compare_digest(x_collect_token.encode(), settings.collect_token.encode()):
        raise HTTPException(status_code=401, detail="x-collect-token 값이 COLLECT_TOKEN과 달라요.")
    return settings


@router.post(
    "",
    summary="공공 API 행사 수집 (KOPIS 공연 · 한국관광공사 축제·행사 · 한국문화정보원 전시)",
    description=(
        "KOPIS, TourAPI, 한국문화정보원에서 서울·대전 행사를 받아 activities에 저장한다. 같은 행사는 다시 받아도 "
        "새로 만들지 않고 고쳐 쓴다. 인증키는 Render 환경변수(KOPIS_API_KEY, TOUR_API_KEY, CULTURE_API_KEY)에서 읽는다.\n\n"
        "아무나 누르지 못하게 `x-collect-token`에 Render 환경변수 COLLECT_TOKEN 값을 넣어야 실행된다. "
        "처음에는 dry_run=true로 저장 없이 결과만 확인해 보자. 수십 초 걸릴 수 있다."
    ),
)
def run_collect(
    x_collect_token: str | None = Header(default=None, description="Render 환경변수 COLLECT_TOKEN과 같은 값"),
    sources: str = Query("kopis,tour,culture", description="kopis, tour, culture 중 쉼표로 구분"),
    areas: str = Query("서울,대전", description="서울, 대전 중 쉼표로 구분"),
    days: int = Query(30, ge=1, le=60, description="오늘부터 며칠 뒤까지의 행사"),
    kopis_per_genre: int = Query(6, ge=1, le=30, description="KOPIS 장르(9개)마다 지역별 최대 건수"),
    max_span_days: int = Query(90, ge=0, le=730, description="이보다 긴 장기·상설 행사는 제외 (0 = 제한 없음)"),
    culture_max_span_days: int = Query(0, ge=0, le=3650, description="한국문화정보원 전시만 따로: 이보다 긴 전시 제외 (0 = 제한 없음, 상설·장기 전시도 받음)"),
    detail: str = Query(
        "new",
        description="상세 설명 조회. new = 새 행사·30일 넘게 확인 안 한 행사만 (기본), all = 전부 다시, off = 부르지 않음. KOPIS는 원래 상세를 불러서 항상 채운다",
    ),
    dry_run: bool = Query(False, description="true면 저장하지 않고 수집 결과만 보여준다"),
    db: Session = Depends(get_db),
):
    settings = check_token(x_collect_token)
    try:
        opts = CollectOptions(
            sources=sources,
            areas=areas,
            days=days,
            kopis_per_genre=kopis_per_genre,
            max_span_days=max_span_days,
            culture_max_span_days=culture_max_span_days,
            detail=detail,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return collect(
        db,
        opts,
        kopis_key=settings.kopis_api_key,
        tour_key=settings.tour_api_key,
        culture_key=settings.culture_api_key,
        dry_run=dry_run,
    )



@router.post(
    "/kopis-stats",
    summary="KOPIS 공연 통계 수집 (시·도별 · 장르별 · 일별, 전국)",
    description=(
        "KOPIS 통계 API에서 최근 몇 달(이번 달 제외, 기본 3개월)의 시·도별·장르별·일별 공연 통계를 받아 "
        "kopis_stats 테이블에 저장한다. 같은 달을 다시 받으면 그 달 행을 새로 바꾼다. 분석 페이지 지표 A·B·C에 쓴다.\n\n"
        "인증키는 Render 환경변수 KOPIS_API_KEY, 실행은 POST /collect와 같은 x-collect-token이 필요하다. 10~20초 걸린다."
    ),
)
def run_kopis_stats(
    x_collect_token: str | None = Header(default=None, description="Render 환경변수 COLLECT_TOKEN과 같은 값"),
    months: int = Query(3, ge=1, le=12, description="지난달부터 거꾸로 몇 달 (이번 달은 집계 중이라 뺀다)"),
    dry_run: bool = Query(False, description="true면 저장하지 않고 결과만 보여준다"),
    db: Session = Depends(get_db),
):
    settings = check_token(x_collect_token)
    try:
        return kopis_stats.collect(db, settings.kopis_api_key, months=months, dry_run=dry_run)
    except CollectError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/backfill-details")
def run_backfill_details(
    x_collect_token: str | None = Header(None), limit: int = Query(40, ge=1, le=200),
    source: str | None = Query(None, pattern="^(KOPIS|한국관광공사|한국문화정보원)$"),
    dry_run: bool = False, db: Session = Depends(get_db),
):
    from app.ai.backfill import backfill_details
    return backfill_details(db, check_token(x_collect_token), limit, source, dry_run)


@router.post("/read-images")
def run_read_images(
    x_collect_token: str | None = Header(None), limit: int = Query(10, ge=1, le=50),
    dry_run: bool = False, db: Session = Depends(get_db),
):
    from app.ai.backfill import read_images
    check_token(x_collect_token)
    return read_images(db, limit, dry_run)


@router.post("/image-text")
def upload_image_text(body: ImageTextUpload, x_collect_token: str | None = Header(None), db: Session = Depends(get_db)):
    """로컬에서 읽은 소개 이미지 글을 한 번에 최대 100건 저장한다. 저장 뒤 /ai/reindex를 돌려야 검색에 들어간다."""
    from app.ai.backfill import save_image_texts
    check_token(x_collect_token)
    return save_image_texts(db, body.items, body.overwrite, body.dry_run)
