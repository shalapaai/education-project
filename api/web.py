"""Веб-интерфейс студента (D5-9): страница api/static/ и её запросы под /api/web/.

Правила те же, что в боте (core.formative): до трёх попыток на вопрос, со второй —
«было → стало», наводящий вопрос и что перечитать; эталон — когда цикл закончен.
Попытки пишутся в общую базу, поэтому веб-ответы видит преподаватель в боте
(/stats, /review, /export), а итог проверки студент видит на странице.

Студент анонимный: случайный идентификатор сессии в cookie (HttpOnly, SameSite=Lax);
в базе — только HMAC от него (Storage.web_user_key). Другой браузер — другой студент.
Студенту не отдаём то, что бот показывает только преподавателю: заметку модели,
причины флага, уверенность, полноту по эмбеддингам.
"""
import asyncio
import re
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from api.runtime import Runtime, RuntimeDep
from core.config import get_settings
from core.formative import MAX_ATTEMPTS, criteria_deltas, is_final
from core.models import BloomLevel, Evaluation, Question, Verdict
from core.scoring import scored_criteria
from core.visual import concept_graph_png, radar_png
from storage import AttemptReview, Storage

STATIC = Path(__file__).parent / "static"
COOKIE = "fa_session"
COOKIE_MAX_AGE = 180 * 24 * 3600  # полгода — на весь курс
SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}$")
MAX_ANSWER_CHARS = 20_000

CRITERIA_NAMES = {"C": "Полнота", "R": "Корректность", "L": "Логичность", "D": "Глубина",
                  "A": "Применение"}

router = APIRouter(prefix="/api/web", tags=["веб-интерфейс"])


# --------------------------------------------------------------------------- модели ответа


class Progress(BaseModel):
    attempts: int
    max_attempts: int = MAX_ATTEMPTS
    final: bool
    grade5: int
    score: float


class QuestionCard(BaseModel):
    id: str
    title: str
    topic: str
    question: str
    bloom_target: BloomLevel
    progress: Progress | None  # None — студент ещё не отвечал


class CriterionView(BaseModel):
    key: str
    name: str
    value: float
    delta: float | None = None  # стало − было, со второй попытки


class ConceptView(BaseModel):
    id: str
    name: str
    status: str  # covered | partial | missing | wrong


class MisconceptionView(BaseModel):
    quote: str
    explanation: str


class RereadView(BaseModel):
    about: list[str]  # названия понятий
    source: str  # файл лекции; пусто — материал вопроса
    text: str


class ReviewView(BaseModel):
    status: str  # pending | agreed | changed | commented
    grade5: int | None
    comment: str | None


class AttemptView(BaseModel):
    attempt: int
    answer: str
    score: float
    grade5: int
    verdict: Verdict
    previous_score: float | None
    previous_grade5: int | None
    criteria: list[CriterionView]
    penalty_m: float
    concepts: list[ConceptView]
    misconceptions: list[MisconceptionView]
    feedback: str
    hint_question: str
    reread: list[RereadView]
    review: ReviewView | None  # None — ответ не отправлялся преподавателю
    radar_url: str
    graph_url: str


class CycleState(BaseModel):
    question: QuestionCard
    cycle: int  # цикл, который показан
    next_cycle: int  # номер для «Начать заново»
    max_attempts: int = MAX_ATTEMPTS
    attempts: list[AttemptView]
    final: bool
    reference_answer: str | None  # только когда цикл закончен


class AnswerRequest(BaseModel):
    answer: str = Field(max_length=MAX_ANSWER_CHARS)
    cycle: int = Field(ge=1)


# --------------------------------------------------------------------------- сессия


def _db(rt: Runtime) -> Storage:
    if rt.db is None:
        raise HTTPException(503, "База недоступна — веб-интерфейс не может сохранять попытки")
    return rt.db


def _new_session_id() -> str:
    return secrets.token_urlsafe(24)


def student(
    rt: RuntimeDep,
    response: Response,
    fa_session: Annotated[str | None, Cookie()] = None,
) -> str:
    """user_key студента; новому браузеру — новая сессия в cookie."""
    db = _db(rt)
    if fa_session is None or not SESSION_RE.match(fa_session):
        fa_session = _new_session_id()
        response.set_cookie(COOKIE, fa_session, max_age=COOKIE_MAX_AGE, httponly=True,
                            samesite="lax", path="/")
    return db.ensure_web_user(fa_session)


StudentDep = Annotated[str, Depends(student)]


def existing_student(
    rt: RuntimeDep, fa_session: Annotated[str | None, Cookie()] = None
) -> str:
    """Для картинок: только уже существующая сессия, новую не заводим."""
    if fa_session is None or not SESSION_RE.match(fa_session):
        raise HTTPException(404, "Нет сессии")
    return _db(rt).web_user_key(fa_session)


# --------------------------------------------------------------------------- сборка ответа


def _current_cycle(db: Storage, key: str, q: Question) -> tuple[int, list[Evaluation], bool]:
    """Последний цикл с попытками и закончен ли он; (1, [], False) — ещё не отвечал."""
    latest = db.latest_cycle(key, q.id)
    if latest is None or not latest[1]:
        return db.next_cycle(key, q.id), [], False
    cycle, history = latest
    return cycle, history, is_final(len(history), history[-1])


def _card(q: Question, db: Storage, key: str) -> QuestionCard:
    _, history, final = _current_cycle(db, key, q)
    progress = None
    if history:
        last = history[-1]
        progress = Progress(attempts=len(history), final=final, grade5=last.grade5,
                            score=last.score)
    return QuestionCard(id=q.id, title=q.title, topic=q.topic, question=q.question,
                        bloom_target=q.bloom_target, progress=progress)


def _attempt_view(
    q: Question, cycle: int, n: int, e: Evaluation, previous: Evaluation | None,
    review: AttemptReview | None,
) -> AttemptView:
    deltas = criteria_deltas(q, previous.criteria, e.criteria) if previous else {}
    base = f"/api/web/questions/{q.id}/cycles/{cycle}/attempts/{n}"
    return AttemptView(
        attempt=n, answer=e.answer, score=e.score, grade5=e.grade5, verdict=e.verdict,
        previous_score=previous.score if previous else None,
        previous_grade5=previous.grade5 if previous else None,
        criteria=[CriterionView(key=k, name=CRITERIA_NAMES[k], value=getattr(e.criteria, k),
                                delta=deltas.get(k)) for k in scored_criteria(q)],
        penalty_m=e.penalty_m,
        concepts=[ConceptView(id=c.id, name=c.name, status=e.llm.concept_status(c.id))
                  for c in q.concepts],
        misconceptions=[MisconceptionView(quote=m.quote, explanation=m.explanation)
                        for m in e.llm.misconceptions],
        feedback=e.llm.feedback_student, hint_question=e.llm.hint_question,
        reread=[RereadView(about=[q.concept(cid).name for cid in h.concept_ids],
                           source=h.source, text=h.text) for h in e.reread],
        review=(ReviewView(status=review.status, grade5=review.new_grade5,
                           comment=review.comment) if review else None),
        radar_url=f"{base}/radar.png", graph_url=f"{base}/graph.png",
    )


def _state(q: Question, db: Storage, key: str, cycle: int | None = None) -> CycleState:
    if cycle is None:
        cycle, history, final = _current_cycle(db, key, q)
    else:
        history = db.cycle_history(key, q.id, cycle)
        final = bool(history) and is_final(len(history), history[-1])
    reviews = db.cycle_reviews(key, q.id, cycle)
    attempts = [_attempt_view(q, cycle, i + 1, e, history[i - 1] if i else None,
                              reviews.get(i + 1)) for i, e in enumerate(history)]
    return CycleState(
        question=_card(q, db, key), cycle=cycle, next_cycle=db.next_cycle(key, q.id),
        attempts=attempts, final=final,
        reference_answer=q.reference_answer.strip() if final else None,
    )


# --------------------------------------------------------------------------- эндпоинты


@router.get("/questions", response_model=list[QuestionCard])
async def questions(rt: RuntimeDep, key: StudentDep) -> list[QuestionCard]:
    return [_card(q, rt.db, key) for q in rt.questions.values()]


@router.get("/questions/{question_id}", response_model=CycleState)
async def question_state(question_id: str, rt: RuntimeDep, key: StudentDep) -> CycleState:
    return _state(rt.question(question_id), rt.db, key)


@router.post("/questions/{question_id}/answer", response_model=CycleState,
             responses={409: {"description": "Попытка уже идёт или страница устарела"},
                        422: {"description": "Ответ пустой или слишком короткий"},
                        502: {"description": "Сервис оценки не ответил"}})
async def answer(
    question_id: str, body: AnswerRequest, rt: RuntimeDep, key: StudentDep
) -> CycleState:
    q = rt.question(question_id)
    db = rt.db
    if key in rt.busy:
        raise HTTPException(409, "Ещё проверяю предыдущий ответ — подождите немного")
    rt.busy.add(key)
    try:
        cycle, _, final = _current_cycle(db, key, q)
        if body.cycle == db.next_cycle(key, q.id):  # новый проход вопроса
            cycle = body.cycle
        elif body.cycle != cycle or final:
            raise HTTPException(409, "Этот проход вопроса уже закончен — обновите страницу")
        e = await rt.evaluate(q, body.answer)
        # попытка засчитана только сейчас: короткий ответ и сбой модели её не тратят
        db.save_attempt(key, q.id, cycle, e, get_settings().deepseek_model)
    finally:
        rt.busy.discard(key)
    return _state(q, db, key, cycle)


@router.get("/questions/{question_id}/cycles/{cycle}/attempts/{n}/{kind}.png",
            response_class=Response,
            responses={200: {"content": {"image/png": {}}}, 404: {"description": "Нет попытки"}})
async def attempt_image(
    question_id: str, cycle: int, n: int, kind: str, rt: RuntimeDep,
    key: Annotated[str, Depends(existing_student)],
) -> Response:
    """Радар критериев («было → стало» со второй попытки) или карта понятий."""
    q = rt.question(question_id)
    history = rt.db.cycle_history(key, q.id, cycle)
    if kind not in ("radar", "graph") or not 1 <= n <= len(history):
        raise HTTPException(404, "Нет такой попытки")
    e = history[n - 1]
    if kind == "radar":
        previous = history[n - 2].criteria if n > 1 else None
        png = await asyncio.to_thread(radar_png, q, e.criteria, previous=previous)
    else:
        png = await asyncio.to_thread(concept_graph_png, q, e.llm)
    # попытка не меняется — картинку можно кешировать в браузере
    return Response(png, media_type="image/png",
                    headers={"Cache-Control": "private, max-age=86400"})


# --------------------------------------------------------------------------- статика


def mount_static(app: FastAPI) -> None:
    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
