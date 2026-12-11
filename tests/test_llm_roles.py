"""Две роли модели: оценка ответов и составление вопросов — каждая со своей настройкой."""
import asyncio
import json

import pytest
from conftest import FakeClient
from test_generation import MATERIAL, PLAN, question_json
from test_llm import QUESTION, VALID

from core import llm
from core.config import Settings
from core.generation import generate_questions


def settings(**env) -> Settings:
    return Settings(_env_file=None, deepseek_api_key="main-key", **env)


def test_roles_default_to_deepseek_settings() -> None:
    s = settings(deepseek_model="deepseek-flash")
    for role in ("assess", "generate"):
        cfg = s.llm(role)
        assert (cfg.model, cfg.base_url) == ("deepseek-flash", "https://api.deepseek.com")
        assert cfg.api_key.get_secret_value() == "main-key"
    with pytest.raises(ValueError):
        s.llm("chat")


def test_role_overrides() -> None:
    s = settings(generate_model="big-model", generate_base_url="https://other.example/v1",
                 generate_api_key="other-key")
    assert s.llm("assess").model == "deepseek-flash"
    g = s.llm("generate")
    assert (g.model, g.base_url, g.api_key.get_secret_value()) == \
        ("big-model", "https://other.example/v1", "other-key")


def test_each_task_uses_its_model(monkeypatch) -> None:
    monkeypatch.setattr(llm, "get_settings",
                        lambda: settings(assess_model="judge", generate_model="writer"))
    fake = FakeClient(json.dumps(VALID))
    asyncio.run(llm.assess(QUESTION, "Хеш-функция считает индекс.", client=fake))
    assert [c["model"] for c in fake.calls] == ["judge"]

    fake = FakeClient(PLAN, question_json(), question_json())
    asyncio.run(generate_questions("Стек", MATERIAL, 3, client=fake))
    assert {c["model"] for c in fake.calls} == {"writer"}


def test_roles_share_client_when_endpoint_is_same(monkeypatch) -> None:
    monkeypatch.setattr(llm, "get_settings", lambda: settings(generate_model="writer"))
    assert llm.get_client("assess") is llm.get_client("generate")
    monkeypatch.setattr(llm, "get_settings",
                        lambda: settings(generate_base_url="https://other.example/v1"))
    assert llm.get_client("assess") is not llm.get_client("generate")
