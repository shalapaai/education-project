"""Настройки проекта из переменных окружения и файла .env."""
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    deepseek_api_key: SecretStr
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"  # альтернатива: deepseek-v4-pro

    bot_token: SecretStr | None = None
    # В .env: TEACHER_IDS=123,456 — строкой, а не JSON-списком, так проще заполнять
    teacher_ids_raw: str = Field(default="", validation_alias="TEACHER_IDS")

    @property
    def teacher_ids(self) -> set[int]:
        return {int(x) for x in self.teacher_ids_raw.replace(" ", "").split(",") if x}


@lru_cache
def get_settings() -> Settings:
    return Settings()
