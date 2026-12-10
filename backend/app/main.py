from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings, setting_warnings
from app.database import SessionLocal, init_db
from app.routers import ai, activities, collect, health, live, map as map_router, meetups, stats, users
from app.seed import seed_demo_data


@asynccontextmanager
async def lifespan(_: FastAPI):
    # 운영에 위험한 설정(운영값과 다른 AI 설정, 빠진 예비 모델 등)을 Render 로그에 남긴다.
    for warning in setting_warnings(get_settings()):
        print(f"[설정 경고] {warning}")
    init_db()
    db = SessionLocal()
    try:
        # Supabase/로컬 모두: 테이블이 비어 있을 때만 시연용 시드
        seed_demo_data(db)
    finally:
        db.close()
    yield


settings = get_settings()
app = FastAPI(
    title=settings.app_name,
    description=(
        "같이 갈래? — 공공 문화 데이터(공연·축제·전시) 탐색 + AI 동행 플래너(RAG) + 모임·채팅 API. "
        "AI: Gemini 3.5 Flash-Lite(예비 Groq) · 임베딩 gemini-embedding-2 · 검색 Supabase pgvector. "
        "/ai/* 는 조건 추출·출처 기반 답변·모임 초안이며, 답변은 코드가 출처와 대조해 검증한다. "
        "DB: Supabase(PostgreSQL) · 배포: Render. "
        "금융빅데이터분석실습(BAF60086) 1조 · 선행: 클라우드컴퓨팅실습(BAF60081) 9조"
    ),
    version="1.0.0",
    lifespan=lifespan,
)

# 로컬 시연·Vercel 프리뷰 호스트 대응: 목록 + 와일드카드
_origins = settings.cors_origin_list
if settings.memory_mode and "*" not in _origins:
    _origins = ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins or ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(users.router)
app.include_router(activities.router)
app.include_router(meetups.router)
app.include_router(stats.router)
app.include_router(live.router)
app.include_router(map_router.router)
app.include_router(collect.router)
app.include_router(ai.router)
app.include_router(health.router)


@app.get("/health")
def health():
    return {
        "ok": True,
        "service": settings.app_name,
        "mode": "memory" if settings.memory_mode else "database",
    }


@app.get("/")
def root():
    return {
        "message": "같이 갈래? API",
        "docs": "/docs",
        "health": "/health",
    }
