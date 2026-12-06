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
    rag_config: str = "A"
    rag_top_k: int = 3
    rag_min_sim: float = 0.0
    prompt_version: str = "v3"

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


@lru_cache
def get_settings() -> Settings:
    # Allow USE_MEMORY=1/0 from environment explicitly
    raw = os.getenv("USE_MEMORY")
    settings = Settings()
    if raw is not None:
        settings.use_memory = raw.strip().lower() in {"1", "true", "yes", "on"}
    return settings
