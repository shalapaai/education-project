"""D0-4: проверка доступа к DeepSeek API.

Запуск: python scripts/check_deepseek.py
Показывает доступные модели, баланс и делает один запрос в JSON-режиме.
"""
import json
import sys
import time

import httpx
from openai import AuthenticationError, OpenAI

from core.config import get_settings


def main() -> int:
    s = get_settings()
    key = s.deepseek_api_key.get_secret_value()
    client = OpenAI(api_key=key, base_url=s.deepseek_base_url, timeout=60)

    try:
        models = [m.id for m in client.models.list().data]
    except AuthenticationError:
        print("❌ Ключ не принят (401). Проверь DEEPSEEK_API_KEY в .env")
        return 1
    print("Модели:", ", ".join(models))
    if s.deepseek_model not in models:
        print(f"⚠️  Модели {s.deepseek_model!r} нет в списке — поправь DEEPSEEK_MODEL в .env")

    try:
        r = httpx.get(
            f"{s.deepseek_base_url}/user/balance",
            headers={"Authorization": f"Bearer {key}"},
            timeout=20,
        )
        for b in r.json().get("balance_infos", []):
            print(f"Баланс: {b['total_balance']} {b['currency']}")
    except (httpx.HTTPError, ValueError, KeyError) as e:  # баланс справочно, не роняем
        print("Баланс получить не удалось:", e)

    t0 = time.perf_counter()
    resp = client.chat.completions.create(
        model=s.deepseek_model,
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
        return 1
    u = resp.usage
    print(f"✅ JSON-режим работает за {dt:.1f} с: {data}")
    print(f"Токены: вход {u.prompt_tokens}, выход {u.completion_tokens}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
