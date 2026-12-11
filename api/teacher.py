"""Вопросы курса от преподавателя в вебе (D5-11).

Преподаватель добавляет вопрос двумя способами:
- вручную — заполняет форму: текст, пункты задания, эталон, материал и рубрику
  (понятия, связи между ними, типичные заблуждения);
- черновиком модели — по своей лекции или по теме (core.generation, как в самопроверке).

Новый вопрос — черновик: студенты его не видят, пока преподаватель не проверит рубрику и
не опубликует вопрос. Так эталоны и рубрики остаются за человеком (правило проекта).
Опубликованный вопрос виден студентам в вебе и в боте рядом с вопросами из YAML.

Когда на вопрос уже отвечали студенты, рубрику менять нельзя: старые попытки оценены по
ней (понятия, номера связей). Вопрос тогда не правится, не снимается и не удаляется —
можно сделать копию и опубликовать её. Вопросы из YAML здесь только для просмотра.
"""
import secrets
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field, ValidationError

from api.auth import TeacherDep
from api.runtime import Runtime, RuntimeDep
from api.web import MAX_TOPIC_CHARS, find_material, generate, read_upload
from core.generation import MAX_QUESTIONS, MIN_QUESTIONS
from core.models import BloomLevel, Question
from storage import CourseQuestionInfo, Storage

router = APIRouter(prefix="/api/web/teacher", tags=["преподаватель"])

Status = Literal["file", "draft", "published"]  # file — вопрос из data/questions/*.yaml

FIELD_NAMES = {
    "title": "Название", "topic": "Тема", "question": "Текст вопроса",
    "requirements": "Что написать в ответе", "bloom_target": "Уровень по Блуму",
    "material": "Материал", "reference_answer": "Эталонный ответ", "concepts": "Понятия",
    "relations": "Связи", "misconceptions": "Заблуждения", "name": "название",
    "description": "описание", "text": "текст", "severity": "тяжесть", "label": "подпись",
    "id": "id",
}


# --------------------------------------------------------------------------- модели


class ConceptInput(BaseModel):
    id: str = Field(max_length=40)  # латиницей; новые понятия нумерует страница: c1, c2…
    name: str = Field(max_length=200)
    description: str = Field(default="", max_length=2000)


class RelationInput(BaseModel):
    source: str
    label: str = Field(max_length=200)
    target: str


class MisconceptionInput(BaseModel):
    id: str = Field(max_length=40)
    text: str = Field(max_length=2000)
    severity: float


class QuestionInput(BaseModel):
    """Вопрос из формы преподавателя — как в YAML, но без id и весов."""

    title: str = Field(max_length=200)
    topic: str = Field(max_length=MAX_TOPIC_CHARS)
    question: str = Field(max_length=5000)
    requirements: list[str] = Field(default=[], max_length=15)
    bloom_target: BloomLevel
    material: str = Field(default="", max_length=60_000)  # пусто — опора на эталон
    reference_answer: str = Field(max_length=10_000)
    concepts: list[ConceptInput] = Field(max_length=15)
    relations: list[RelationInput] = Field(default=[], max_length=30)
    misconceptions: list[MisconceptionInput] = Field(default=[], max_length=15)


class QuestionRow(BaseModel):
    id: str
    title: str
    topic: str
    bloom_target: BloomLevel
    status: Status
    source: str  # file | manual | lecture | wiki | model
    students: int  # сколько студентов отвечали
    attempts: int
    editable: bool  # можно править, снимать с публикации и удалять
    updated_at: str | None


class QuestionDetail(QuestionRow):
    data: Question


# --------------------------------------------------------------------------- помощники


def _rows(rt: Runtime, db: Storage) -> list[QuestionRow]:
    summary = db.question_summary()
    rows = [_row(q, "file", "file", None, summary) for q in rt.base_questions.values()]
    rows += [_row(i.question, i.status, i.source, i.updated_at, summary)
             for i in db.course_questions()]
    return rows


def _row(q: Question, status: str, source: str, updated: str | None,
         summary: dict[str, dict]) -> QuestionRow:
    s = summary.get(q.id, {})
    attempts = int(s.get("attempts", 0))
    return QuestionRow(id=q.id, title=q.title, topic=q.topic, bloom_target=q.bloom_target,
                       status=status, source=source, students=int(s.get("students", 0)),
                       attempts=attempts, editable=status != "file" and attempts == 0,
                       updated_at=updated)


def _detail(rt: Runtime, db: Storage, question_id: str) -> QuestionDetail:
    summary = db.question_summary()
    if (q := rt.base_questions.get(question_id)) is not None:
        return QuestionDetail(**_row(q, "file", "file", None, summary).model_dump(), data=q)
    info = db.course_question(question_id)
    if info is None:
        raise HTTPException(404, "Вопрос не найден")
    return _info_detail(info, summary)


def _info_detail(info: CourseQuestionInfo, summary: dict[str, dict]) -> QuestionDetail:
    row = _row(info.question, info.status, info.source, info.updated_at, summary)
    return QuestionDetail(**row.model_dump(), data=info.question)


def _own(db: Storage, question_id: str, rt: Runtime) -> CourseQuestionInfo:
    """Вопрос преподавателя, который ещё можно менять."""
    if question_id in rt.base_questions:
        raise HTTPException(409, "Вопрос из файла data/questions/ — правьте YAML или сделайте "
                                 "копию")
    info = db.course_question(question_id)
    if info is None:
        raise HTTPException(404, "Вопрос не найден")
    if db.student_attempts(question_id):
        raise HTTPException(409, "На вопрос уже отвечали студенты — рубрику менять нельзя. "
                                 "Сделайте копию и опубликуйте её")
    return info


def _new_id(rt: Runtime, db: Storage) -> str:
    while True:
        qid = f"q{secrets.token_hex(3)}"
        if qid not in rt.base_questions and db.course_question(qid) is None:
            return qid


def _message(err: ValidationError) -> str:
    """Ошибки схемы вопроса — по-русски и с названием поля формы."""
    parts = []
    for e in err.errors():
        where = " → ".join(FIELD_NAMES.get(str(x), str(x + 1) if isinstance(x, int) else str(x))
                           for x in e["loc"])
        kind, ctx = e["type"], e.get("ctx", {})
        text = {
            "string_too_short": "не заполнено",
            "string_too_long": f"не длиннее {ctx.get('max_length')} символов",
            "too_short": "нужен хотя бы один пункт",
            "string_pattern_mismatch": "только латинские буквы, цифры и «_»",
            "less_than_equal": f"не больше {ctx.get('le')}",
            "greater_than_equal": f"не меньше {ctx.get('ge')}",
        }.get(kind, str(e["msg"]).removeprefix("Value error, "))
        parts.append(f"{where}: {text}" if where else text)
    return "; ".join(parts)


def _build(body: QuestionInput, qid: str, old: Question | None = None) -> Question:
    data = body.model_dump()
    data["requirements"] = [r.strip() for r in body.requirements if r.strip()]
    data["material"] = body.material.strip() or body.reference_answer
    data["relations"] = [[r.source, r.label, r.target] for r in body.relations]
    data["id"] = qid
    if old is not None:
        data["weights"] = old.weights.model_dump()
    try:
        return Question.model_validate(data)
    except ValidationError as err:
        raise HTTPException(422, _message(err)) from err


# --------------------------------------------------------------------------- запросы


@router.get("/questions", response_model=list[QuestionRow])
async def list_questions(rt: RuntimeDep, _: TeacherDep) -> list[QuestionRow]:
    """Все вопросы курса: из YAML, опубликованные и черновики."""
    return _rows(rt, rt.storage())


@router.get("/questions/{question_id}", response_model=QuestionDetail)
async def get_question(question_id: str, rt: RuntimeDep, _: TeacherDep) -> QuestionDetail:
    return _detail(rt, rt.storage(), question_id)


@router.post("/questions", response_model=QuestionDetail, status_code=201,
             responses={422: {"description": "Вопрос заполнен не полностью"}})
async def create_question(body: QuestionInput, rt: RuntimeDep, t: TeacherDep) -> QuestionDetail:
    """Новый вопрос — черновик; студенты увидят его после публикации."""
    db = rt.storage()
    q = _build(body, _new_id(rt, db))
    db.add_course_question(q, "manual", t.user_key)
    return _detail(rt, db, q.id)


@router.put("/questions/{question_id}", response_model=QuestionDetail,
            responses={409: {"description": "На вопрос уже отвечали студенты"}})
async def update_question(
    question_id: str, body: QuestionInput, rt: RuntimeDep, _: TeacherDep
) -> QuestionDetail:
    db = rt.storage()
    info = _own(db, question_id, rt)
    db.update_course_question(_build(body, question_id, info.question))
    return _detail(rt, db, question_id)


@router.post("/questions/{question_id}/publish", response_model=QuestionDetail)
async def publish(question_id: str, rt: RuntimeDep, _: TeacherDep) -> QuestionDetail:
    db = rt.storage()
    if question_id in rt.base_questions or not db.set_course_question_status(question_id,
                                                                             "published"):
        raise HTTPException(404, "Вопрос не найден")
    return _detail(rt, db, question_id)


@router.post("/questions/{question_id}/unpublish", response_model=QuestionDetail,
             responses={409: {"description": "На вопрос уже отвечали студенты"}})
async def unpublish(question_id: str, rt: RuntimeDep, _: TeacherDep) -> QuestionDetail:
    db = rt.storage()
    _own(db, question_id, rt)
    db.set_course_question_status(question_id, "draft")
    return _detail(rt, db, question_id)


@router.delete("/questions/{question_id}", status_code=204, response_class=Response,
               responses={409: {"description": "На вопрос уже отвечали студенты"}})
async def delete_question(question_id: str, rt: RuntimeDep, _: TeacherDep) -> Response:
    db = rt.storage()
    _own(db, question_id, rt)
    db.delete_course_question(question_id)
    return Response(status_code=204)


@router.post("/generate", response_model=list[QuestionRow], status_code=201,
             responses={409: {"description": "Предыдущий запрос ещё выполняется"},
                        413: {"description": "Файл больше 10 МБ"},
                        422: {"description": "Нет темы и файла или файл не читается"},
                        502: {"description": "Модель не составила вопросы"}})
async def generate_drafts(
    rt: RuntimeDep,
    t: TeacherDep,
    topic: Annotated[str, Form(max_length=MAX_TOPIC_CHARS)] = "",
    count: Annotated[int, Form(ge=MIN_QUESTIONS, le=MAX_QUESTIONS)] = 3,
    file: Annotated[UploadFile | None, File()] = None,
) -> list[QuestionRow]:
    """Черновики вопросов с рубрикой по лекции преподавателя или по теме.

    Тема становится темой вопросов курса: по ней подмешиваются лекции из бота (/lectures)."""
    db = rt.storage()
    topic = " ".join(topic.split())
    data = await read_upload(file)
    if data is None and len(topic) < 2:
        raise HTTPException(422, "Укажите тему или приложите файл лекции")
    if t.user_key in rt.busy:
        raise HTTPException(409, "Ещё составляю предыдущие вопросы — подождите немного")
    rt.busy.add(t.user_key)
    try:
        found = await find_material(topic, file.filename if data is not None else None, data)
        items = await generate(rt, found, count)
        ids = []
        for q in items:
            qid = _new_id(rt, db)
            db.add_course_question(q.model_copy(update={"id": qid}), found.kind, t.user_key)
            ids.append(qid)
    finally:
        rt.busy.discard(t.user_key)
    return [r for r in _rows(rt, db) if r.id in ids]
