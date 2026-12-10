from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", populate_by_name=True)

    database_url: str = Field(
        default="", validation_alias=AliasChoices("PM_DATABASE_URL", "SUPABASE_DB_URL")
    )
    password_hash: str = Field(default="", validation_alias="PM_PASSWORD_HASH")
    session_secret: str = Field(default="", validation_alias="PM_SESSION_SECRET")
    domain: str = Field(default="", validation_alias="PM_DOMAIN")
    groq_api_key: str = ""
    google_api_key: str = Field(
        default="", validation_alias=AliasChoices("GOOGLE_API_KEY", "GEMINI_API_KEY")
    )
    groq_max_input_tokens: int = 5500
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = ""
    whatsapp_bridge_url: str = "http://portfolio-agent:3000"
    alert_whatsapp_to: str = ""
    ingest_token: str = ""
    discord_webhook_url: str = ""  # optional: every alert also posted to a private Discord channel
    youtube_api_key: str = ""      # social agent (stage 4)
    git_sha: str = Field(default="dev", validation_alias="PM_GIT_SHA")
    backup_dir: str = "/backups"


@lru_cache
def get_settings() -> Settings:
    return Settings()
