"""D5-10: Википедия как открытый источник — без сети (httpx.MockTransport)."""
import asyncio

import httpx
import pytest

from core.open_sources import OpenSourceError, clean_extract, wikipedia

ARTICLE = ("Стек — абстрактный тип данных. " * 30 + "\n\n== Операции ==\nPush и pop.\n\n"
           "== Примечания ==\nСноска 1.")


def client(pages: list[dict], status: int = 200) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["gsroffset"])
        found = pages[offset:offset + 1]
        return httpx.Response(status, json={"query": {"pages": found}} if found else {})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_clean_extract_drops_service_sections() -> None:
    text = clean_extract(ARTICLE)
    assert "Операции\nPush и pop." in text and "Примечания" not in text and "==" not in text


def test_first_long_article_is_enough() -> None:
    long = "Стек — абстрактный тип данных. " * 200
    pages = [{"title": "Стек", "extract": long}, {"title": "Стек вызовов", "extract": ARTICLE}]
    found = asyncio.run(wikipedia("стек", client(pages)))
    assert found.title == "Википедия: «Стек»" and found.links == ["https://ru.wikipedia.org/wiki/Стек"]


def test_stub_skipped_and_short_article_gets_second() -> None:
    pages = [{"title": "Стек (значения)", "extract": "Стек — это:"},
             {"title": "Стек", "extract": ARTICLE},
             {"title": "Очередь", "extract": ARTICLE}]
    found = asyncio.run(wikipedia("стек", client(pages)))
    assert found.links == ["https://ru.wikipedia.org/wiki/Стек", "https://ru.wikipedia.org/wiki/Очередь"]


def test_errors_become_open_source_error() -> None:
    with pytest.raises(OpenSourceError, match="не нашлось"):
        asyncio.run(wikipedia("абракадабра", client([])))
    with pytest.raises(OpenSourceError, match="недоступна"):
        asyncio.run(wikipedia("стек", client([], status=429)))
