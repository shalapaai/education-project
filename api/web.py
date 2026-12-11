"""Веб-интерфейс студента: страница api/static/ и её запросы под /api/web/.

Два раздела:
- Вопросы курса (D5-9) — те же, что в боте. Попытки пишутся в общую базу, поэтому
  веб-ответы видит преподаватель (/stats, /review, /export), а итог проверки студент
  видит на странице.
- Самопроверка (D5-10) — студент сам выбирает тему: прикладывает лекцию или не
  прикладывает ничего (тогда материал — из Википедии, а если она недоступна — из общих
  знаний модели). Модель составляет вопросы с рубрикой по этому материалу
  (core.generation). Это личная тренировка: преподаватель её не видит.

Правила цикла одни (core.formative): до MAX_ATTEMPTS попыток на вопрос, со второй —
«было → стало», наводящий вопрос и что перечитать; эталон — когда цикл закончен.

Пользователь входит по логину и паролю (api/auth.py, D5-11); попытки подписаны его
псевдонимом user_key. Преподаватель тоже может пройти вопрос — его попытки не попадают
в статистику и очередь проверки. Студенту не отдаём то, что бот показывает только преподавателю: заметку модели,
причины флага, уверенность, полноту по эмбеддингам.
"""
import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    FastAPI,
    File,
    Form,
    HTTPException,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from api.auth import AccountDep, UserDep
from api.runtime import Runtime, RuntimeDep
from core.formative import MAX_ATTEMPTS, criteria_deltas, is_final
from core.generation import MAX_QUESTIONS, MIN_QUESTIONS, GenerationError, generate_questions
from core.lectures import MAX_FILE_BYTES, LectureError, extract_text
from core.llm import model_name
from core.models import BloomLevel, Evaluation, Question, Verdict
from core.open_sources import OpenSourceError, wikipedia
from core.scoring import scored_criteria
from core.visual import concept_graph_png, radar_png
from storage import Account, AttemptReview, PracticeSetInfo, Storage

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
MAX_ANSWER_CHARS = 20_000
MAX_SETS_PER_DAY = 20  # наборов самопроверки на студента в день — защита баланса DeepSeek
MAX_TOPIC_CHARS = 120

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


class CourseRef(BaseModel):
    """Курс преподавателя, к которому относится вопрос (D5-12)."""

    id: int
    title: str
    description: str
    teacher: str  # ФИО преподавателя


class QuestionCard(BaseModel):
    id: str
    title: str
    topic: str
    question: str
    requirements: list[str]  # что нужно написать в ответе
    bloom_target: BloomLevel
    progress: Progress | None  # None — студент ещё не отвечал
    course: CourseRef | None = None  # None — общий курс из data/questions/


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
    source: str  # откуда фрагмент; пусто — материал вопроса курса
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


SourceKind = Literal["lecture", "wiki", "model"]


class PracticeSetCard(BaseModel):
    id: int
    topic: str
    source_kind: SourceKind
    source_title: str
    links: list[str]
    created_at: str
    questions: int
    started: int  # на сколько вопросов студент уже отвечал
    done: int  # сколько пройдено до конца


class PracticeSetView(PracticeSetCard):
    items: list[QuestionCard]


# --------------------------------------------------------------------------- база


def _db(rt: Runtime) -> Storage:
    return rt.storage()


# --------------------------------------------------------------------------- где лежат попытки


@dataclass
class CourseStore:
    """Попытки по вопросу курса — общая с ботом таблица attempts."""

    db: Storage
    key: str
    q: Question
    teacher: bool = False  # попытки преподавателя — не на проверку
    course_lectures: bool = field(default=True, init=False)  # RAG по лекциям преподавателя
    source: str = field(default="", init=False)

    @property
    def base(self) -> str:
        return f"/api/web/questions/{self.q.id}"

    def next_cycle(self) -> int:
        return self.db.next_cycle(self.key, self.q.id)

    def history(self, cycle: int) -> list[Evaluation]:
        return self.db.cycle_history(self.key, self.q.id, cycle)

    def reviews(self, cycle: int) -> dict[int, AttemptReview]:
        return self.db.cycle_reviews(self.key, self.q.id, cycle)

    def save(self, cycle: int, e: Evaluation) -> None:
        self.db.save_attempt(self.key, self.q.id, cycle, e, model_name("assess"),
                             allow_review=not self.teacher)


@dataclass
class PracticeStore:
    """Попытки самопроверки — отдельная таблица, преподаватель их не видит."""

    db: Storage
    info: PracticeSetInfo
    idx: int
    q: Question
    course_lectures: bool = field(default=False, init=False)  # только материал набора

    @property
    def base(self) -> str:
        return f"/api/web/practice/{self.info.set_id}/questions/{self.idx}"

    @property
    def source(self) -> str:
        return self.info.source_title

    def next_cycle(self) -> int:
        return self.db.practice_next_cycle(self.info.set_id, self.idx)

    def history(self, cycle: int) -> list[Evaluation]:
        return self.db.practice_history(self.info.set_id, self.idx, cycle)

    def reviews(self, cycle: int) -> dict[int, AttemptReview]:
        return {}

    def save(self, cycle: int, e: Evaluation) -> None:
        self.db.save_practice_attempt(self.info.set_id, self.idx, cycle, e,
                                      model_name("assess"))


Store = CourseStore | PracticeStore


# --------------------------------------------------------------------------- общий цикл попыток


def _current_cycle(store: Store) -> tuple[int, list[Evaluation], bool]:
    """Последний цикл с попытками и закончен ли он; без попыток — новый пустой цикл."""
    cycle = store.next_cycle() - 1
    history = store.history(cycle) if cycle else []
    if not history:
        return store.next_cycle(), [], False
    return cycle, history, is_final(len(history), history[-1])


def _card(store: Store, card_id: str, course: CourseRef | None = None) -> QuestionCard:
    q = store.q
    _, history, final = _current_cycle(store)
    progress = None
    if history:
        last = history[-1]
        progress = Progress(attempts=len(history), final=final, grade5=last.grade5,
                            score=last.score)
    return QuestionCard(id=card_id, title=q.title, topic=q.topic, question=q.question,
                        requirements=q.requirements, bloom_target=q.bloom_target,
                        progress=progress, course=course)


def _attempt_view(
    store: Store, cycle: int, n: int, e: Evaluation, previous: Evaluation | None,
    review: AttemptReview | None,
) -> AttemptView:
    q = store.q
    deltas = criteria_deltas(q, previous.criteria, e.criteria) if previous else {}
    base = f"{store.base}/cycles/{cycle}/attempts/{n}"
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
                           source=h.source or store.source, text=h.text) for h in e.reread],
        review=(ReviewView(status=review.status, grade5=review.new_grade5,
                           comment=review.comment) if review else None),
        radar_url=f"{base}/radar.png", graph_url=f"{base}/graph.png",
    )


def _state(store: Store, card_id: str, cycle: int | None = None) -> CycleState:
    if cycle is None:
        cycle, history, final = _current_cycle(store)
    else:
        history = store.history(cycle)
        final = bool(history) and is_final(len(history), history[-1])
    reviews = store.reviews(cycle)
    attempts = [_attempt_view(store, cycle, i + 1, e, history[i - 1] if i else None,
                              reviews.get(i + 1)) for i, e in enumerate(history)]
    return CycleState(
        question=_card(store, card_id), cycle=cycle, next_cycle=store.next_cycle(),
        attempts=attempts, final=final,
        reference_answer=store.q.reference_answer.strip() if final else None,
    )


async def _answer(rt: Runtime, key: str, store: Store, card_id: str,
                  body: AnswerRequest) -> CycleState:
    if key in rt.busy:
        raise HTTPException(409, "Ещё проверяю предыдущий ответ — подождите немного")
    rt.busy.add(key)
    try:
        cycle, _, final = _current_cycle(store)
        if body.cycle == store.next_cycle():  # новый проход вопроса
            cycle = body.cycle
        elif body.cycle != cycle or final:
            raise HTTPException(409, "Этот проход вопроса уже закончен — обновите страницу")
        e = await rt.evaluate(store.q, body.answer, course_lectures=store.course_lectures)
        # попытка засчитана только сейчас: короткий ответ и сбой модели её не тратят
        store.save(cycle, e)
    finally:
        rt.busy.discard(key)
    return _state(store, card_id, cycle)


async def _image(store: Store, cycle: int, n: int, kind: str) -> Response:
    history = store.history(cycle)
    if kind not in ("radar", "graph") or not 1 <= n <= len(history):
        raise HTTPException(404, "Нет такой попытки")
    e = history[n - 1]
    if kind == "radar":
        previous = history[n - 2].criteria if n > 1 else None
        png = await asyncio.to_thread(radar_png, store.q, e.criteria, previous=previous)
    else:
        png = await asyncio.to_thread(concept_graph_png, store.q, e.llm)
    # попытка не меняется — картинку можно кешировать в браузере
    return Response(png, media_type="image/png",
                    headers={"Cache-Control": "private, max-age=86400"})


IMAGE_RESPONSES = {200: {"content": {"image/png": {}}}, 404: {"description": "Нет попытки"}}
ANSWER_RESPONSES = {409: {"description": "Попытка уже идёт или страница устарела"},
                    422: {"description": "Ответ пустой или слишком короткий"},
                    502: {"description": "Сервис оценки не ответил"}}


# --------------------------------------------------------------------------- вопросы курса


def _course(rt: Runtime, who: Account, question_id: str, q: Question | None = None) -> CourseStore:
    return CourseStore(_db(rt), who.user_key, q or rt.question(question_id, who),
                       teacher=who.role == "teacher")


@router.get("/questions", response_model=list[QuestionCard])
async def questions(rt: RuntimeDep, who: AccountDep) -> list[QuestionCard]:
    """Общий курс (YAML), затем вопросы курсов, которые адресованы пользователю (D5-12)."""
    courses = {c.course_id: CourseRef(id=c.course_id, title=c.title,
                                      description=c.description, teacher=c.owner_name)
               for c in _db(rt).courses()}
    cards = [_card(_course(rt, who, q.id, q), q.id) for q in rt.base_questions.values()]
    cards += [_card(_course(rt, who, i.question.id, i.question), i.question.id,
                    courses.get(i.course_id))
              for i in rt.course_items(who) if i.question.id not in rt.base_questions]
    return cards


@router.get("/questions/{question_id}", response_model=CycleState)
async def question_state(question_id: str, rt: RuntimeDep, who: AccountDep) -> CycleState:
    return _state(_course(rt, who, question_id), question_id)


@router.post("/questions/{question_id}/answer", response_model=CycleState,
             responses=ANSWER_RESPONSES)
async def answer(
    question_id: str, body: AnswerRequest, rt: RuntimeDep, who: AccountDep
) -> CycleState:
    return await _answer(rt, who.user_key, _course(rt, who, question_id), question_id, body)


@router.get("/questions/{question_id}/cycles/{cycle}/attempts/{n}/{kind}.png",
            response_class=Response, responses=IMAGE_RESPONSES)
async def attempt_image(
    question_id: str, cycle: int, n: int, kind: str, rt: RuntimeDep, who: AccountDep,
) -> Response:
    """Радар критериев («было → стало» со второй попытки) или карта понятий."""
    return await _image(_course(rt, who, question_id), cycle, n, kind)


# --------------------------------------------------------------------------- самопроверка


def _practice(rt: Runtime, key: str, set_id: int) -> tuple[PracticeSetInfo, list[Question]]:
    found = _db(rt).practice_set(key, set_id)
    if found is None:
        raise HTTPException(404, "Набор вопросов не найден")
    return found


def _practice_store(rt: Runtime, key: str, set_id: int, idx: int) -> PracticeStore:
    info, items = _practice(rt, key, set_id)
    if not 1 <= idx <= len(items):
        raise HTTPException(404, "Нет такого вопроса в наборе")
    return PracticeStore(rt.db, info, idx, items[idx - 1])


def _set_card(rt: Runtime, info: PracticeSetInfo, items: list[Question],
              with_items: bool = False) -> PracticeSetCard | PracticeSetView:
    cards = [_card(PracticeStore(rt.db, info, i, q), str(i))
             for i, q in enumerate(items, start=1)]
    data = {
        "id": info.set_id, "topic": info.topic, "source_kind": info.source_kind,
        "source_title": info.source_title, "links": info.links, "created_at": info.created_at,
        "questions": len(items), "started": sum(c.progress is not None for c in cards),
        "done": sum(bool(c.progress and c.progress.final) for c in cards),
    }
    return PracticeSetView(**data, items=cards) if with_items else PracticeSetCard(**data)


@router.get("/practice", response_model=list[PracticeSetCard])
async def practice_sets(rt: RuntimeDep, key: UserDep) -> list[PracticeSetCard]:
    db = _db(rt)
    return [_set_card(rt, *db.practice_set(key, info.set_id)) for info in db.practice_sets(key)]


@router.post("/practice", response_model=PracticeSetView, status_code=201,
             responses={409: {"description": "Предыдущий набор ещё составляется"},
                        413: {"description": "Файл больше 10 МБ"},
                        422: {"description": "Нет темы и файла или файл не читается"},
                        429: {"description": "Лимит наборов на сегодня"},
                        502: {"description": "Модель не составила вопросы"}})
async def create_practice(
    rt: RuntimeDep,
    key: UserDep,
    topic: Annotated[str, Form(max_length=MAX_TOPIC_CHARS)] = "",
    count: Annotated[int, Form(ge=MIN_QUESTIONS, le=MAX_QUESTIONS)] = 5,
    file: Annotated[UploadFile | None, File()] = None,
) -> PracticeSetView:
    """Набор вопросов для самопроверки: по лекции студента или по открытым источникам."""
    db = _db(rt)
    topic = " ".join(topic.split())
    data = await read_upload(file)
    if data is None and len(topic) < 2:
        raise HTTPException(422, "Укажите тему или приложите файл лекции")
    if db.practice_sets_today(key) >= MAX_SETS_PER_DAY:
        raise HTTPException(429, "На сегодня наборов достаточно — продолжите завтра")
    if key in rt.busy:
        raise HTTPException(409, "Ещё составляю предыдущий набор — подождите немного")
    rt.busy.add(key)
    try:
        found = await find_material(topic, file.filename if data is not None else None, data)
        items = await generate(rt, found, count)
        set_id = db.create_practice_set(key, found.topic, found.kind, found.title, found.links,
                                        items)
    finally:
        rt.busy.discard(key)
    return _set_card(rt, *db.practice_set(key, set_id), with_items=True)


@dataclass
class Material:
    """Откуда составлять вопросы: лекция, открытые источники или знания модели."""

    topic: str
    kind: SourceKind
    title: str
    text: str | None  # None — материала нет, модель опирается на общие знания
    links: list[str]


async def read_upload(file: UploadFile | None) -> bytes | None:
    """Файл лекции из формы; None — файл не приложен."""
    if file is None or not file.filename:
        return None
    data = await file.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(413, "Файл больше 10 МБ — разделите лекцию на части")
    return data


async def find_material(topic: str, filename: str | None, data: bytes | None) -> Material:
    """Лекция из файла; без файла — Википедия, а если она недоступна — знания модели."""
    if data is not None and filename:
        try:
            text = await asyncio.to_thread(extract_text, filename, data)
        except LectureError as err:
            raise HTTPException(422, str(err)) from err
        topic = topic or Path(filename).stem.replace("_", " ")[:MAX_TOPIC_CHARS]
        return Material(topic, "lecture", f"Лекция «{filename}»", text, [])
    try:
        found = await wikipedia(topic)
        return Material(topic, "wiki", found.title, found.text, found.links)
    except OpenSourceError as err:  # нет сети или статей — общие знания модели
        log.info("Тема «%s»: открытый источник не найден (%s)", topic, err)
        return Material(topic, "model", "Общие знания модели: открытые источники не найдены",
                        None, [])


async def generate(rt: Runtime, m: Material, count: int) -> list[Question]:
    async with rt.semaphore:
        try:
            return await generate_questions(m.topic, m.text, count, client=rt.client)
        except GenerationError as err:
            log.warning("Тема «%s»: вопросы не составлены: %s", m.topic, err)
            raise HTTPException(502, "Не получилось составить вопросы — попробуйте ещё "
                                     "раз через минуту") from err


@router.get("/practice/{set_id}", response_model=PracticeSetView)
async def practice_set(set_id: int, rt: RuntimeDep, key: UserDep) -> PracticeSetView:
    return _set_card(rt, *_practice(rt, key, set_id), with_items=True)


@router.delete("/practice/{set_id}", status_code=204, response_class=Response)
async def delete_practice(set_id: int, rt: RuntimeDep, key: UserDep) -> Response:
    if not _db(rt).delete_practice_set(key, set_id):
        raise HTTPException(404, "Набор вопросов не найден")
    return Response(status_code=204)


@router.get("/practice/{set_id}/questions/{idx}", response_model=CycleState)
async def practice_state(set_id: int, idx: int, rt: RuntimeDep, key: UserDep) -> CycleState:
    return _state(_practice_store(rt, key, set_id, idx), str(idx))


@router.post("/practice/{set_id}/questions/{idx}/answer", response_model=CycleState,
             responses=ANSWER_RESPONSES)
async def practice_answer(
    set_id: int, idx: int, body: AnswerRequest, rt: RuntimeDep, key: UserDep
) -> CycleState:
    return await _answer(rt, key, _practice_store(rt, key, set_id, idx), str(idx), body)


@router.get("/practice/{set_id}/questions/{idx}/cycles/{cycle}/attempts/{n}/{kind}.png",
            response_class=Response, responses=IMAGE_RESPONSES)
async def practice_image(
    set_id: int, idx: int, cycle: int, n: int, kind: str, rt: RuntimeDep,
    key: UserDep,
) -> Response:
    return await _image(_practice_store(rt, key, set_id, idx), cycle, n, kind)


# --------------------------------------------------------------------------- статика


REVALIDATE = {"Cache-Control": "no-cache"}


class RevalidatedStatic(StaticFiles):
    """Статика с «no-cache»: браузер каждый раз сверяет файл по ETag (не изменился — 304).
    Без заголовка он сам решает, сколько хранить копию, и после обновления сайта мог
    часами показывать старые style.css и app.js при новом index.html."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers.update(REVALIDATE)
        return response


def mount_static(app: FastAPI) -> None:
    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers=REVALIDATE)

    app.mount("/static", RevalidatedStatic(directory=STATIC), name="static")
