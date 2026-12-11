"""D0-4: проверка доступа к DeepSeek API.

Запуск: python scripts/check_deepseek.py
Показывает доступные модели, баланс и делает по одному запросу в JSON-режиме для каждой
роли модели: оценка ответов (ASSESS_*) и составление вопросов (GENERATE_*). Пока роли не
заданы отдельно, обе — это DEEPSEEK_MODEL, и запрос один.
"""
import json
import sys
import time

import httpx
from openai import AuthenticationError, OpenAI

from core.config import get_settings

ROLES = {"assess": "оценка ответов", "generate": "составление вопросов"}
ENV = {"assess": "ASSESS_MODEL", "generate": "GENERATE_MODEL"}


def check_role(role: str, checked: dict[tuple[str, str], bool]) -> bool:
    cfg = get_settings().llm(role)
    print(f"\n— {ROLES[role]}: модель {cfg.model}, {cfg.base_url}")
    if (cfg.base_url, cfg.model) in checked:
        print("  та же модель, что выше — уже проверена")
        return checked[(cfg.base_url, cfg.model)]
    client = OpenAI(api_key=cfg.api_key.get_secret_value(), base_url=cfg.base_url, timeout=60)
    try:
        models = [m.id for m in client.models.list().data]
    except AuthenticationError:
        print("❌ Ключ не принят (401). Проверь DEEPSEEK_API_KEY (или ключ роли) в .env")
        checked[(cfg.base_url, cfg.model)] = False
        return False
    print("  Модели:", ", ".join(models))
    if cfg.model not in models:
        print(f"⚠️  Модели {cfg.model!r} нет в списке — поправь DEEPSEEK_MODEL или "
              f"{ENV[role]} в .env")

    t0 = time.perf_counter()
    resp = client.chat.completions.create(
        model=cfg.model,
        messages=[
            {"role": "system", "content": "Отвечай только валидным json."},
            {
                "role": "user",
                "content": 'Верни json вида {"status": "ok", "capital": "<столица Франции>"}',
            },
        ],
        response_format={"type": "json_object"},
        temperature=0,
        max_tokens=100,
    )
    dt = time.perf_counter() - t0
    content = resp.choices[0].message.content or ""
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        print("❌ Ответ не JSON:", repr(content))
        checked[(cfg.base_url, cfg.model)] = False
        return False
    u = resp.usage
    print(f"✅ JSON-режим работает за {dt:.1f} с: {data}")
    print(f"  Токены: вход {u.prompt_tokens}, выход {u.completion_tokens}")
    checked[(cfg.base_url, cfg.model)] = True
    return True


def main() -> int:
    s = get_settings()
    try:
        r = httpx.get(
            f"{s.deepseek_base_url}/user/balance",
            headers={"Authorization": f"Bearer {s.deepseek_api_key.get_secret_value()}"},
            timeout=20,
        )
        for b in r.json().get("balance_infos", []):
            print(f"Баланс DeepSeek: {b['total_balance']} {b['currency']}")
    except (httpx.HTTPError, ValueError, KeyError) as e:  # баланс справочно, не роняем
        print("Баланс получить не удалось:", e)

    checked: dict[tuple[str, str], bool] = {}
    results = [check_role(role, checked) for role in ROLES]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
