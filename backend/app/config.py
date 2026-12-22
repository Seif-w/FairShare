"""Settings are validated at startup. A typo or missing value stops the app from
booting (old container keeps serving), instead of running misconfigured."""
from functools import lru_cache
from typing import Optional
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FAIRSHARE_", env_file=".env", extra="forbid")
    database_url: str
    secret_key: str = Field(min_length=32)
    access_ttl_min: int = Field(30, ge=1, le=1440)
    refresh_ttl_days: int = Field(14, ge=1, le=90)
    upload_dir: str = "./uploads"
    max_upload_mb: int = Field(10, ge=1, le=100)
    allowed_mime: list[str] = ["image/png", "image/jpeg", "image/webp", "application/pdf", "text/plain"]
    supervisor_invite_code: Optional[str] = None  # set it to stop students self-registering as supervisors
    # No retention setting on purpose: data is kept forever (decided).


@lru_cache
def get_settings() -> Settings:
    return Settings()
