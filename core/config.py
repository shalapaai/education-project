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

    # Эмбеддинги считаются локально: у DeepSeek нет API эмбеддингов
    # rubert-tiny2 (118 МБ, быстрая на CPU); точнее, но тяжелее — intfloat/multilingual-e5-small
    embedding_model: str = "cointegrated/rubert-tiny2"
    embedding_threshold: float | None = None  # None — порог по умолчанию из core.embeddings

    # Хранилище (D3-1). Секрет псевдонимизации Telegram ID; если не задан — создаётся
    # файл <база>.secret рядом с базой
    database_path: Path = ROOT / "data" / "bot.db"
    pseudonym_secret: SecretStr | None = None

    # HTTP API (D5-1). Без токена /evaluate открыт всем, кто достучится до адреса
    api_token: SecretStr | None = None
    api_host: str = "127.0.0.1"  # 0.0.0.0 — слушать снаружи (тогда задай API_TOKEN)
    api_port: int = 8000
    # Веб (D5-11): код приглашения для регистрации преподавателя; без него — только студенты
    teacher_code: SecretStr | None = None

    bot_token: SecretStr | None = None
    # В .env: TEACHER_IDS=123456,@username — числовые ID и/или ники через запятую
    teacher_ids_raw: str = Field(default="", validation_alias="TEACHER_IDS")

    @property
    def _teacher_items(self) -> list[str]:
        return [x for x in self.teacher_ids_raw.replace(" ", "").split(",") if x]

    @property
    def teacher_ids(self) -> set[int]:
        return {int(x) for x in self._teacher_items if x.isdigit()}

    @property
    def teacher_usernames(self) -> set[str]:
        return {x.lstrip("@").lower() for x in self._teacher_items if not x.isdigit()}

    def is_teacher(self, user_id: int, username: str | None) -> bool:
        """Ник может смениться, числовой ID надёжнее — но для прототипа годится и ник."""
        return user_id in self.teacher_ids or (
            username is not None and username.lower() in self.teacher_usernames
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
