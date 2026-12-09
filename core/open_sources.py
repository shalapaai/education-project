"""Открытые источники для самопроверки (D5-10): статьи русской Википедии по теме.

Если студент не приложил лекцию, вопросы составляются по статьям Википедии. Берём
первую статью из поиска (вторую — только если первая короткая), текст без разделов «Примечания», «Литература» и т. п.
В запрос уходит только тема, которую ввёл студент, — никаких данных о нём.
"""
import re
from dataclasses import dataclass, field

import httpx

WIKI_API = "https://ru.wikipedia.org/w/api.php"
WIKI_PAGE = "https://ru.wikipedia.org/wiki/"
# Википедия просит у автоматических клиентов осмысленный User-Agent
USER_AGENT = "formative-assessment-prototype/0.1 (educational project; httpx)"
TIMEOUT = 15
MAX_ARTICLES = 2
MAX_ARTICLE_CHARS = 12_000
MIN_ARTICLE_CHARS = 300  # короче — заглушка или страница значений
ENOUGH_CHARS = 4_000  # первой статьи хватает — вторую (часто о смежной теме) не берём
STOP_SECTIONS = ("См. также", "Примечания", "Литература", "Ссылки", "Источники",
                 "Комментарии", "Сноски")
HEADING = re.compile(r"^=+\s*(.*?)\s*=+\s*$", re.MULTILINE)


class OpenSourceError(RuntimeError):
    """Открытый источник недоступен или ничего не нашёл."""


@dataclass(frozen=True)
class Article:
    title: str
    url: str
    text: str


@dataclass(frozen=True)
class OpenMaterial:
    """Что нашлось по теме: общий текст и ссылки на статьи."""

    title: str
    text: str
    links: list[str] = field(default_factory=list)


def clean_extract(text: str) -> str:
    """Текст статьи без служебных разделов; заголовки «== X ==» — отдельными абзацами."""
    lines = []
    for line in text.splitlines():
        heading = HEADING.match(line)
        if heading:
            name = heading.group(1)
            if any(name.startswith(stop) for stop in STOP_SECTIONS):
                break
            lines += ["", name]
            continue
        lines.append(line)
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if len(cleaned) > MAX_ARTICLE_CHARS:  # режем по абзацу, а не посреди фразы
        cut = cleaned.rfind("\n\n", 0, MAX_ARTICLE_CHARS)
        cleaned = cleaned[: cut if cut > MAX_ARTICLE_CHARS // 2 else MAX_ARTICLE_CHARS]
    return cleaned


async def _article(client: httpx.AsyncClient, topic: str, offset: int) -> Article | None:
    """Статья с номером offset в поиске — поиск и текст одним запросом."""
    response = await client.get(WIKI_API, params={
        "action": "query", "generator": "search", "gsrsearch": topic, "gsrlimit": 1,
        "gsroffset": offset, "prop": "extracts", "explaintext": 1, "redirects": 1,
        "format": "json", "formatversion": 2})
    response.raise_for_status()
    pages = response.json().get("query", {}).get("pages", [])
    if not pages:
        return None
    title = pages[0]["title"]
    text = clean_extract(pages[0].get("extract", ""))
    return Article(title, WIKI_PAGE + title.replace(" ", "_"), text)


async def wikipedia(topic: str, client: httpx.AsyncClient | None = None) -> OpenMaterial:
    """Статьи по теме. OpenSourceError — сеть недоступна или подходящих статей нет."""
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
    articles: list[Article] = []
    try:
        for offset in range(MAX_ARTICLES + 1):  # +1: одна из первых может оказаться заглушкой
            article = await _article(client, topic, offset)
            if article is None:
                break
            if len(article.text) >= MIN_ARTICLE_CHARS:
                articles.append(article)
            if (len(articles) == MAX_ARTICLES
                    or sum(len(a.text) for a in articles) >= ENOUGH_CHARS):
                break
    except (httpx.HTTPError, ValueError, KeyError) as err:
        if not articles:
            raise OpenSourceError(f"Википедия недоступна: {err}") from err
    finally:
        if own:
            await client.aclose()
    if not articles:
        raise OpenSourceError("в Википедии не нашлось статей по теме")
    return OpenMaterial(
        title="Википедия: " + ", ".join(f"«{a.title}»" for a in articles),
        text="\n\n".join(f"{a.title}\n\n{a.text}" for a in articles),
        links=[a.url for a in articles],
    )
