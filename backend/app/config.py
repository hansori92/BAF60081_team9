import os
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = ""
    cors_origins: str = (
        "http://localhost:5500,http://127.0.0.1:5500,http://localhost:3000"
    )
    use_memory: bool | None = None
    app_name: str = "같이 갈래? API"

    # 공공 API 수집 (POST /collect, scripts/collect_activities.py)
    kopis_api_key: str = ""
    culture_api_key: str = ""  # 한국문화정보원 전시. 공공데이터포털 키 (TourAPI와 같은 키여도 됨)
    tour_api_key: str = ""  # 공공데이터포털 'Decoding' 키 권장 (Encoding 키도 동작)
    collect_token: str = ""  # 비어 있으면 POST /collect를 막는다

    # AI 설정. 키가 없어도 기존 API는 그대로 쓸 수 있다.
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_reasoning: str = "low"
    llm_fallback_base_url: str = ""
    llm_fallback_api_key: str = ""
    llm_fallback_model: str = ""
    llm_fallback_reasoning: str = "none"
    llm_timeout: float = 20.0
    gemini_api_key: str = ""
    embed_model: str = "gemini-embedding-2"
    embed_dim: int = 768
    # 아래 네 값의 기본값은 실험으로 정한 운영값이다 (docs/ai/EXPERIMENTS.md).
    # Render 환경변수를 빠뜨려도 품질이 조용히 떨어지지 않게 코드 기본값을 운영값에 맞췄다.
    rag_config: str = "C"
    rag_top_k: int = 3
    rag_min_sim: float = 0.65
    prompt_version: str = "v5"
    # 동행 플래너(/ai/ask)가 쓰는 조건 추출 버전. 검색 화면(/ai/parse)은 최신 버전(v4: 기념일 단독 키워드는
    # 취향어로)을 쓰고, 질문 답변은 골든셋으로 다시 재기 전까지 실험으로 검증된 v3를 그대로 쓴다.
    ask_parse_version: str = "v3"

    # 비기능 보호 장치 (docs/ai/NFR.md)
    # 한 사람(IP)이 1분에 부를 수 있는 AI 요청 수, 서버 전체가 1분에 받는 AI 요청 수
    ai_rate_per_minute: int = 10
    ai_global_per_minute: int = 30
    # 답변 생성 무료 한도(하루)와 그중 발표·운영용으로 남겨 둘 몫
    ai_daily_budget: int = 500
    ai_daily_reserve: int = 100
    # 이 값을 x-ai-priority 헤더로 보내면 남겨 둔 몫까지 쓸 수 있다 (비어 있으면 아무도 못 씀)
    ai_priority_token: str = ""
    # 질문 한 번(/ai/ask)에 쓰는 전체 시간 예산과 그중 조건 추출 몫 (초). 화면은 25초에 끊는다.
    ai_request_budget: float = 18.0
    ai_parse_budget: float = 6.0
    # 마지막 수집에서 이만큼(시간) 지나면 '오래된 자료'로 본다
    data_stale_hours: int = 36

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings,
    ):
        def existing_dotenv():
            # 기존 설정의 파일 읽기는 유지하고, AI 설정은 환경변수로만 받는다.
            return {
                key: value for key, value in dotenv_settings().items()
                if key.lower() not in cls.ai_setting_names()
            }

        return init_settings, env_settings, existing_dotenv, file_secret_settings

    @classmethod
    def ai_setting_names(cls) -> set[str]:
        return {
            name for name in cls.model_fields
            if name.startswith(("llm_", "embed_", "rag_"))
            or name in {"gemini_api_key", "prompt_version"}
        }

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def memory_mode(self) -> bool:
        if self.use_memory is not None:
            return self.use_memory
        # DATABASE_URL이 있으면 DB 모드, 없으면 인메모리 시연 모드
        return not bool(self.database_url)


# 실험으로 정한 운영값. 실제 설정이 이와 다르면 시작할 때와 /ai/status, /health/deep에서 알려 준다.
PRODUCTION_AI = {"rag_config": "C", "rag_top_k": 3, "rag_min_sim": 0.65, "prompt_version": "v5"}


def setting_warnings(settings: Settings) -> list[str]:
    """운영에 위험한 설정을 사람이 읽을 수 있는 문장으로 돌려준다. 비밀값은 문장에 넣지 않는다."""
    warnings = []
    for name, expected in PRODUCTION_AI.items():
        actual = getattr(settings, name)
        if actual != expected:
            warnings.append(f"{name.upper()}가 운영값 {expected}이(가) 아니라 {actual}이에요.")
    if settings.llm_base_url and not settings.llm_fallback_model:
        warnings.append("예비 AI 모델(LLM_FALLBACK_*)이 없어 주 모델이 멈추면 AI 기능도 멈춰요.")
    if settings.llm_base_url and not settings.gemini_api_key:
        warnings.append("GEMINI_API_KEY가 없어 질문 답변(임베딩 검색)이 동작하지 않아요.")
    if not settings.memory_mode and not settings.collect_token:
        warnings.append("COLLECT_TOKEN이 없어 매일 수집·색인이 막혀요.")
    if not settings.memory_mode and "*" in settings.cors_origin_list:
        warnings.append("CORS_ORIGINS가 '*'라 아무 사이트에서나 API를 부를 수 있어요.")
    if settings.ai_daily_reserve >= settings.ai_daily_budget:
        warnings.append("AI_DAILY_RESERVE가 AI_DAILY_BUDGET 이상이라 일반 이용자는 AI를 쓸 수 없어요.")
    if settings.ai_request_budget >= 25:
        warnings.append("AI_REQUEST_BUDGET이 화면의 기다림 한도(25초) 이상이라 화면이 먼저 끊겨요.")
    return warnings


@lru_cache
def get_settings() -> Settings:
    # Allow USE_MEMORY=1/0 from environment explicitly
    raw = os.getenv("USE_MEMORY")
    settings = Settings()
    if raw is not None:
        settings.use_memory = raw.strip().lower() in {"1", "true", "yes", "on"}
    return settings
