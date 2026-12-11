"""D5-2: проверка перед защитой — доступны ли Telegram и DeepSeek из этой сети.

Запуск: python scripts/check_network.py      (в Docker: docker compose run --rm bot python
                                              scripts/check_network.py)
Ничего не тратит: только getMe у Telegram и список моделей и баланс у DeepSeek.
Токены и ключи не печатаются. Код выхода 0 — всё доступно.
"""
import os
import sys
import time

import httpx

from core.config import get_settings

TIMEOUT = 15


def _check(name: str, func) -> bool:
    t0 = time.perf_counter()
    try:
        detail = func()
    except httpx.ConnectError as e:
        print(f"❌ {name}: нет соединения ({e}). Сеть блокирует адрес — нужен VPN или "
              "другая сеть (раздать интернет с телефона)")
        return False
    except httpx.TimeoutException:
        print(f"❌ {name}: нет ответа за {TIMEOUT} с — сеть режет или очень медленная")
        return False
    except RuntimeError as e:
        print(f"❌ {name}: {e}")
        return False
    print(f"✅ {name}: {detail} ({(time.perf_counter() - t0) * 1000:.0f} мс)")
    return True


def telegram() -> str:
    token = get_settings().bot_token
    if token is None:
        raise RuntimeError("BOT_TOKEN не задан в .env")
    r = httpx.get(f"https://api.telegram.org/bot{token.get_secret_value()}/getMe",
                  timeout=TIMEOUT)
    if r.status_code == 401:
        raise RuntimeError("токен не принят (401) — проверь BOT_TOKEN")
    r.raise_for_status()
    return f"бот @{r.json()['result']['username']}"


def deepseek() -> str:
    """Ключ, модели обеих ролей (оценка и составление вопросов) и баланс."""
    s = get_settings()
    listed: dict[tuple[str, str], list[str]] = {}  # (адрес, ключ) → модели
    for role in ("assess", "generate"):
        cfg = s.llm(role)
        endpoint = (cfg.base_url, cfg.api_key.get_secret_value())
        if endpoint not in listed:
            headers = {"Authorization": f"Bearer {endpoint[1]}"}
            r = httpx.get(f"{cfg.base_url}/models", headers=headers, timeout=TIMEOUT)
            if r.status_code == 401:
                raise RuntimeError(f"ключ для {cfg.base_url} не принят (401) — проверь "
                                   "DEEPSEEK_API_KEY или ключ роли")
            r.raise_for_status()
            listed[endpoint] = [m["id"] for m in r.json().get("data", [])]
        if cfg.model not in listed[endpoint]:
            raise RuntimeError(f"модели {cfg.model!r} ({role}) нет среди {listed[endpoint]}")
    headers = {"Authorization": f"Bearer {s.deepseek_api_key.get_secret_value()}"}
    balance = httpx.get(f"{s.deepseek_base_url}/user/balance", headers=headers,
                        timeout=TIMEOUT).json()
    infos = balance.get("balance_infos") or [{}]
    if not balance.get("is_available", True):
        raise RuntimeError("баланс исчерпан — пополни счёт DeepSeek")
    assess, generate = s.llm("assess").model, s.llm("generate").model
    models = (f"модель {assess}" if assess == generate
              else f"оценка — {assess}, вопросы — {generate}")
    return (f"{models}, баланс "
            f"{infos[0].get('total_balance', '?')} {infos[0].get('currency', '')}")


def wikipedia() -> str:
    """Самопроверка без лекции берёт материал из Википедии (D5-10); без неё — знания модели."""
    from core.open_sources import USER_AGENT, WIKI_API
    r = httpx.get(WIKI_API, params={"action": "query", "meta": "siteinfo", "format": "json"},
                  headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
    r.raise_for_status()
    return "доступна"


def embeddings() -> str:
    """Модель эмбеддингов должна быть в локальном кеше — на защите не скачивать."""
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    try:
        from core.embeddings import get_model
    except ImportError as e:
        raise RuntimeError("не установлены (бот будет оценивать только через LLM)") from e
    try:
        get_model()
    except Exception as e:
        raise RuntimeError(f"модели {get_settings().embedding_model} нет в кеше "
                           "(бот будет оценивать только через LLM); скачай заранее") from e
    return f"{get_settings().embedding_model} загружена из кеша"


def main() -> int:
    results = [_check("Telegram", telegram), _check("DeepSeek", deepseek),
               _check("Эмбеддинги", embeddings),
               _check("Википедия", wikipedia)]
    critical = results[:2]
    print()
    if all(critical):
        print("Можно запускать бота." + ("" if results[2] else
                                          " Эмбеддинги недоступны — оценка будет без них.")
              + ("" if results[3] else " Википедия недоступна — самопроверка без лекции "
                 "пойдёт по знаниям модели."))
        return 0
    print("Бот на этой сети работать не будет — см. ❌ выше. Резервный план: видео (D5-5).")
    return 1


if __name__ == "__main__":
    sys.exit(main())
