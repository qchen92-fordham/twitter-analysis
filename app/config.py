from pydantic import ConfigDict
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    model_config = ConfigDict(env_file=".env", env_file_encoding="utf-8")

    # Grok / xAI API
    grok_api_key: str = ""
    grok_base_url: str = "https://api.x.ai/v1"
    grok_model: str = "grok-3-mini"

    # Database — swap to postgresql+asyncpg://... for production
    database_url: str = "sqlite+aiosqlite:///./data/twitter_insights.db"

    # Rate limits
    inbound_rate_limit: int = 100   # requests per second (global)
    grok_rate_limit: int = 10       # Grok API calls per second

    # Processing
    batch_size: int = 20            # tweets per Grok call
    queue_max_size: int = 10_000
    max_retries: int = 3
    retry_base_delay: float = 1.0   # seconds; doubles on each retry

    # App
    app_title: str = "Twitter Insights Platform"
    app_version: str = "1.0.0"
    debug: bool = False


settings = Settings()
