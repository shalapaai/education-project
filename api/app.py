"""FastAPI-приложение: те же вопросы и та же оценка, что в боте.

  python -m api            # http://127.0.0.1:8000/docs — Swagger
  uvicorn api.app:app      # то же самое напрямую

Эндпоинты:
- GET  /health                — жив ли сервис, сколько вопросов, есть ли эмбеддинги и лекции;
- GET  /questions             — список вопросов без эталона и рубрики (как видит студент);
- GET  /questions/{id}        — один вопрос;
- POST /evaluate              — оценка ответа: Evaluation целиком (критерии, S, понятия,
                                заблуждения, что перечитать).

Попытки в базу не пишутся — API без пользователей, это демонстрация независимости ядра.
Лекции для RAG берутся из базы бота (если она есть), поэтому оценка совпадает с ботовой.
Каждый вызов /evaluate стоит денег: если задан API_TOKEN, нужен заголовок
`Authorization: Bearer <токен>`; одновременных оценок не больше MAX_CONCURRENT.
"""
import asyncio
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from core.config import get_settings
from core.llm import AnswerError, LLMError
from core.models import BloomLevel, Evaluation, Question
from core.pipeline import evaluate
from core.questions import load_questions
from storage import Storage, load_secret

log = logging.getLogger(__name__)

MAX_CONCURRENT = 4  # одновременных запросов к LLM — защищает бюджет и лимиты DeepSeek
MAX_REQUEST_CHARS = 20_000  # дальше в LLM всё равно уходит только начало ответа


class QuestionView(BaseModel):
    """Вопрос глазами студента: без эталона, рубрики и материала."""

    id: str
    title: str
    topic: str
    question: str
    bloom_target: BloomLevel

    @classmethod
    def of(cls, q: Question) -> "QuestionView":
        return cls(id=q.id, title=q.title, topic=q.topic, question=q.question,
                   bloom_target=q.bloom_target)


class EvaluateRequest(BaseModel):
    question_id: str = Field(examples=["hash_table"])
    answer: str = Field(max_length=MAX_REQUEST_CHARS, examples=[
        ("Хеш-функция переводит ключ в индекс массива, поэтому поиск в среднем O(1). "
        "При коллизиях элементы складываются в цепочку, и в худшем случае поиск — O(n).")])


class Health(BaseModel):
    status: str
    questions: int
    embeddings: bool
    lectures: bool


def _open_storage() -> Storage | None:
    """База бота — только если она уже есть: API не создаёт её сам."""
    settings = get_settings()
    if not settings.database_path.exists():
        return None
    secret = settings.pseudonym_secret.get_secret_value() if settings.pseudonym_secret else None
    return Storage(settings.database_path, load_secret(secret, settings.database_path))


def create_app(
    questions: dict[str, Question] | None = None,
    db: Storage | None = None,
    client: AsyncOpenAI | None = None,
    use_embeddings: bool = True,
    api_token: str | None = None,
) -> FastAPI:
    """Без аргументов всё берётся из настроек, как в боте; тесты передают questions и db."""
    from_settings = questions is None
    state: dict[str, object] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        state["questions"] = load_questions() if from_settings else questions
        state["db"] = _open_storage() if from_settings else db
        if api_token is not None:
            state["token"] = api_token
        else:
            configured = get_settings().api_token
            state["token"] = configured.get_secret_value() if configured else ""
        state["embeddings"] = False
        if use_embeddings:
            try:  # прогрев, как в боте: иначе первый запрос ждал бы загрузку модели
                from core.embeddings import get_model

                await asyncio.to_thread(get_model)
                state["embeddings"] = True
            except Exception:  # noqa: BLE001 — без эмбеддингов оценка идёт только через LLM
                log.warning("Модель эмбеддингов не загрузилась — оценка только через LLM")
        state["semaphore"] = asyncio.Semaphore(MAX_CONCURRENT)
        log.info("API: вопросов %d, лекции из базы: %s", len(state["questions"]),
                 "да" if state["db"] else "нет")
        yield
        if from_settings and state["db"] is not None:
            state["db"].close()

    app = FastAPI(
        title="Формирующее оценивание — API",
        version="0.1.0",
        description="Оценка понимания по ответу студента: критерии C, R, L, D, A, штраф M "
                    "за заблуждения, итог S = αC + βR + γL + δD + εA − ζM. То же ядро "
                    "(core.pipeline.evaluate), что и в Telegram-боте.",
        lifespan=lifespan,
    )
    bearer = HTTPBearer(auto_error=False, description="API_TOKEN из .env, если он задан")

    def check_token(
        creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        token = str(state["token"])
        if not token:
            return
        if creds is None or not secrets.compare_digest(creds.credentials.encode(),
                                                       token.encode()):
            raise HTTPException(401, "Нужен заголовок Authorization: Bearer <API_TOKEN>")

    def question_or_404(question_id: str) -> Question:
        q = state["questions"].get(question_id)
        if q is None:
            raise HTTPException(404, f"Вопрос {question_id!r} не найден")
        return q

    @app.get("/health", response_model=Health, tags=["служебное"])
    async def health() -> Health:
        return Health(status="ok", questions=len(state["questions"]),
                      embeddings=bool(state["embeddings"]), lectures=state["db"] is not None)

    @app.get("/questions", response_model=list[QuestionView], tags=["вопросы"])
    async def list_questions() -> list[QuestionView]:
        return [QuestionView.of(q) for q in state["questions"].values()]

    @app.get("/questions/{question_id}", response_model=QuestionView, tags=["вопросы"],
             responses={404: {"description": "Нет такого вопроса"}})
    async def get_question(question_id: str) -> QuestionView:
        return QuestionView.of(question_or_404(question_id))

    @app.post("/evaluate", response_model=Evaluation, tags=["оценка"],
              dependencies=[Depends(check_token)],
              responses={401: {"description": "Неверный или отсутствующий токен"},
                         404: {"description": "Нет такого вопроса"},
                         422: {"description": "Ответ пустой или слишком короткий"},
                         502: {"description": "Модель не вернула корректную оценку"}})
    async def evaluate_answer(body: EvaluateRequest) -> Evaluation:
        q = question_or_404(body.question_id)
        lectures = state["db"].lecture_sources(q.topic) if state["db"] is not None else ()
        async with state["semaphore"]:
            try:
                return await evaluate(q, body.answer, client=client,
                                      use_embeddings=bool(state["embeddings"]),
                                      lectures=lectures)
            except AnswerError as err:
                raise HTTPException(422, str(err)) from err
            except LLMError as err:
                log.warning("LLM не справилась: %s", err)
                raise HTTPException(502, "Модель не вернула корректную оценку, "
                                         "попробуйте ещё раз") from err

    return app


app = create_app()
