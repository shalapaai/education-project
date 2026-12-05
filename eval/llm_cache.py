"""Кеш ответов LLM на диске для скриптов валидации (D4).

CachingClient подменяет AsyncOpenAI в core.pipeline.evaluate(): тот же промпт с теми
же параметрами второй раз не отправляется — ответ берётся из eval/cache/llm-requests/.
Ключ — хеш всего запроса (модель, сообщения, температура, формат), поэтому изменённый
промпт или лекция автоматически дают новый запрос. Повторы после невалидного JSON
кешируются так же — прогон воспроизводится один в один.
"""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from openai import AsyncOpenAI

from core.config import ROOT
from core.llm import get_client

CACHE_DIR = ROOT / "eval" / "cache" / "llm-requests"


class CachingClient:
    def __init__(self, client: AsyncOpenAI | None = None, cache_dir: Path = CACHE_DIR,
                 salt: str = "") -> None:
        """salt — чтобы намеренно получить независимые ответы (проверка разброса, D4-5)."""
        self._client = client
        self.cache_dir = cache_dir
        self.salt = salt
        self.hits = 0
        self.misses = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def key(self, kwargs: dict) -> str:
        raw = json.dumps(kwargs, ensure_ascii=False, sort_keys=True) + self.salt
        return hashlib.sha256(raw.encode()).hexdigest()[:32]

    async def _create(self, **kwargs):
        path = self.cache_dir / f"{self.key(kwargs)}.json"
        if path.exists():
            self.hits += 1
            cached = json.loads(path.read_text(encoding="utf-8"))
        else:
            self.misses += 1
            self._client = self._client or get_client()
            resp = await self._client.chat.completions.create(**kwargs)
            cached = {
                "content": resp.choices[0].message.content,
                "finish_reason": resp.choices[0].finish_reason,
                "prompt_tokens": resp.usage.prompt_tokens if resp.usage else None,
                "completion_tokens": resp.usage.completion_tokens if resp.usage else None,
            }
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cached, ensure_ascii=False, indent=1), encoding="utf-8")
        message = SimpleNamespace(content=cached["content"])
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason=cached["finish_reason"])],
            usage=None,
        )
