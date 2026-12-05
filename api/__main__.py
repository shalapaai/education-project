"""python -m api — запуск HTTP API (адрес и порт — API_HOST, API_PORT из .env)."""
import logging

import uvicorn

from core.config import get_settings

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    if settings.api_token is None and settings.api_host not in ("127.0.0.1", "localhost"):
        logging.getLogger("api").warning(
            "API открыт наружу без API_TOKEN: любой может тратить ваш баланс DeepSeek")
    uvicorn.run("api.app:app", host=settings.api_host, port=settings.api_port)
