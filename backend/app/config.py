from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    openai_api_key: str
    database_url: str = "postgresql://postgres:postgres@localhost:5432/support"

    chat_model: str = "gpt-4o-mini"
    verifier_model: str = "gpt-4o-mini"
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 1536
    realtime_model: str = "gpt-realtime"
    realtime_voice: str = "alloy"
    transcription_model: str = "gpt-4o-mini-transcribe"

    retrieval_top_k: int = 4
    similarity_threshold: float = 0.45
    verifier_min_confidence: float = 0.6
    strict_grounding: bool = False

    max_agent_steps: int = 6
    llm_timeout_s: float = 30.0
    llm_max_retries: int = 2
    chaos_failure_rate: float = 0.35

    rate_limit_per_minute: int = 20
    daily_cost_cap_usd: float = 5.0
    cors_origins: str = "http://localhost:3000"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
