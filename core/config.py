"""Настройки проекта из переменных окружения и файла .env."""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent

# Роли модели: assess — оценивает ответы студентов, generate — составляет вопросы с рубрикой
# (самопроверка, черновики преподавателя) и синтетические ответы датасета.
LLMRole = Literal["assess", "generate"]


@dataclass(frozen=True)
class LLMConfig:
    """Куда и с какой моделью идти для одной роли (OpenAI-совместимый API)."""

    model: str
    base_url: str
    api_key: SecretStr


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    deepseek_api_key: SecretStr
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"  # альтернатива: deepseek-v4-pro

    # Отдельные модели для оценки и для составления вопросов. Не задано — DEEPSEEK_*.
    # Свой адрес и ключ — если роль уйдёт к другому провайдеру с OpenAI-совместимым API.
    assess_model: str | None = None
    assess_base_url: str | None = None
    assess_api_key: SecretStr | None = None
    generate_model: str | None = None
    generate_base_url: str | None = None
    generate_api_key: SecretStr | None = None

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

    def llm(self, role: LLMRole) -> LLMConfig:
        """Модель, адрес и ключ для роли; незаданное берётся из DEEPSEEK_*."""
        if role not in ("assess", "generate"):
            raise ValueError(f"неизвестная роль модели: {role}")
        return LLMConfig(
            model=getattr(self, f"{role}_model") or self.deepseek_model,
            base_url=getattr(self, f"{role}_base_url") or self.deepseek_base_url,
            api_key=getattr(self, f"{role}_api_key") or self.deepseek_api_key,
        )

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
