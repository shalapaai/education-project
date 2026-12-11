"""FastAPI-приложение: те же вопросы и та же оценка, что в боте.

  python -m api            # http://127.0.0.1:8000 — веб-интерфейс, /docs — Swagger
  uvicorn api.app:app      # то же самое напрямую

HTTP API (D5-1), без пользователей — для интеграций:
- GET  /health                — жив ли сервис, сколько вопросов, есть ли эмбеддинги и лекции;
- GET  /questions             — список вопросов без эталона и рубрики (как видит студент);
- GET  /questions/{id}        — один вопрос;
- POST /evaluate              — оценка ответа: Evaluation целиком. Попытки не сохраняются.

Веб-интерфейс (D5-9, D5-11) — api/static/ на «/», запросы под /api/web/:
- api/auth.py — вход студента и преподавателя по логину и паролю, сессия в cookie;
- api/web.py — вопросы курса и самопроверка, попытки в базе бота;
- api/teacher.py — преподаватель добавляет, правит и публикует вопросы курса.

Лекции для RAG берутся из базы бота, поэтому оценка совпадает с ботовой.
Каждая оценка стоит денег: если задан API_TOKEN, /evaluate требует заголовок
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

from api import auth, teacher, web
from api.runtime import Runtime, RuntimeDep
from core.config import get_settings
from core.models import BloomLevel, Evaluation, Question
from core.questions import load_questions
from storage import Storage, load_secret

log = logging.getLogger(__name__)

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


def _open_storage() -> Storage:
    """База бота (создаётся, если её ещё нет: веб сохраняет попытки)."""
    settings = get_settings()
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    secret = settings.pseudonym_secret.get_secret_value() if settings.pseudonym_secret else None
    return Storage(settings.database_path, load_secret(secret, settings.database_path))


def create_app(
    questions: dict[str, Question] | None = None,
    db: Storage | None = None,
    client: AsyncOpenAI | None = None,
    use_embeddings: bool = True,
    api_token: str | None = None,
    teacher_code: str | None = None,
) -> FastAPI:
    """Без аргументов всё берётся из настроек, как в боте; тесты передают questions и db."""
    from_settings = questions is None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if api_token is not None:
            token = api_token
        else:
            configured = get_settings().api_token
            token = configured.get_secret_value() if configured else ""
        if teacher_code is None:
            configured = get_settings().teacher_code if from_settings else None
            code = configured.get_secret_value() if configured else ""
        else:
            code = teacher_code
        rt = Runtime(
            base_questions=load_questions() if from_settings else questions,
            db=_open_storage() if from_settings else db,
            client=client, token=token, teacher_code=code,
        )
        if use_embeddings:
            try:  # прогрев, как в боте: иначе первый запрос ждал бы загрузку модели
                from core.embeddings import get_model

                await asyncio.to_thread(get_model)
                rt.embeddings = True
            except Exception:  # noqa: BLE001 — без эмбеддингов оценка идёт только через LLM
                log.warning("Модель эмбеддингов не загрузилась — оценка только через LLM")
        app.state.rt = rt
        log.info("Вопросов: %d, база: %s", len(rt.questions), "есть" if rt.db else "нет")
        yield
        if from_settings and rt.db is not None:
            rt.db.close()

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
        rt: RuntimeDep,
        creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        if not rt.token:
            return
        if creds is None or not secrets.compare_digest(creds.credentials.encode(),
                                                       rt.token.encode()):
            raise HTTPException(401, "Нужен заголовок Authorization: Bearer <API_TOKEN>")

    @app.get("/health", response_model=Health, tags=["служебное"])
    async def health(rt: RuntimeDep) -> Health:
        return Health(status="ok", questions=len(rt.questions), embeddings=rt.embeddings,
                      lectures=bool(rt.db and rt.db.lectures()))

    @app.get("/questions", response_model=list[QuestionView], tags=["вопросы"])
    async def list_questions(rt: RuntimeDep) -> list[QuestionView]:
        return [QuestionView.of(q) for q in rt.questions.values()]

    @app.get("/questions/{question_id}", response_model=QuestionView, tags=["вопросы"],
             responses={404: {"description": "Нет такого вопроса"}})
    async def get_question(question_id: str, rt: RuntimeDep) -> QuestionView:
        return QuestionView.of(rt.question(question_id))

    @app.post("/evaluate", response_model=Evaluation, tags=["оценка"],
              dependencies=[Depends(check_token)],
              responses={401: {"description": "Неверный или отсутствующий токен"},
                         404: {"description": "Нет такого вопроса"},
                         422: {"description": "Ответ пустой или слишком короткий"},
                         502: {"description": "Модель не вернула корректную оценку"}})
    async def evaluate_answer(body: EvaluateRequest, rt: RuntimeDep) -> Evaluation:
        return await rt.evaluate(rt.question(body.question_id), body.answer)

    app.include_router(auth.router)
    app.include_router(web.router)
    app.include_router(teacher.router)
    web.mount_static(app)
    return app


app = create_app()
