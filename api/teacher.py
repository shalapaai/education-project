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

Курсы и группы (D5-12). Каждый вопрос лежит в курсе преподавателя; чужие курсы и вопросы
не видны и не правятся (для них — 404, как будто их нет). Кому виден вопрос: его группам,
если они выбраны, иначе группам курса, а если и у курса групп нет — всем студентам (такие
вопросы есть и в боте: в Telegram группа студента неизвестна). Адресатов вопроса можно
менять и после ответов студентов — рубрика от этого не меняется.
Группы — общий список: их заводит любой преподаватель, студент выбирает свою.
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
from storage import (
    Account,
    CourseInfo,
    CourseQuestionInfo,
    GroupExists,
    GroupInUse,
    Storage,
)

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

    course_id: int
    group_ids: list[int] = Field(default=[], max_length=50)  # пусто — как у курса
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
    course_id: int | None  # None — общий курс из YAML
    group_ids: list[int]  # кому адресован; пусто — как у курса


class QuestionDetail(QuestionRow):
    data: Question


class Audience(BaseModel):
    group_ids: list[int] = Field(default=[], max_length=50)  # пусто — как у курса


class CourseInput(BaseModel):
    title: str = Field(max_length=120)
    description: str = Field(default="", max_length=2000)
    group_ids: list[int] = Field(default=[], max_length=50)  # пусто — всем студентам


class CourseView(BaseModel):
    id: int
    title: str
    description: str
    group_ids: list[int]
    questions: int
    published: int

    @classmethod
    def of(cls, c: CourseInfo) -> "CourseView":
        return cls(id=c.course_id, title=c.title, description=c.description,
                   group_ids=c.group_ids, questions=c.questions, published=c.published)


class GroupInput(BaseModel):
    name: str = Field(max_length=40)


class GroupView(BaseModel):
    id: int
    name: str
    students: int


class StudentView(BaseModel):
    login: str
    full_name: str
    questions: int  # на сколько вопросов общего курса и ваших курсов отвечал
    attempts: int
    avg_score: float | None
    last_at: str | None


class GroupDetail(GroupView):
    students_list: list[StudentView]


# --------------------------------------------------------------------------- помощники


def _rows(rt: Runtime, db: Storage, t: Account) -> list[QuestionRow]:
    """Общий курс (YAML) и вопросы курсов этого преподавателя."""
    summary = db.question_summary()
    rows = [_row(q, "file", "file", None, summary) for q in rt.base_questions.values()]
    rows += [_info_row(i, summary) for i in db.course_questions(owner_key=t.user_key)]
    return rows


def _row(q: Question, status: str, source: str, updated: str | None,
         summary: dict[str, dict], course_id: int | None = None,
         group_ids: list[int] | None = None) -> QuestionRow:
    s = summary.get(q.id, {})
    attempts = int(s.get("attempts", 0))
    return QuestionRow(id=q.id, title=q.title, topic=q.topic, bloom_target=q.bloom_target,
                       status=status, source=source, students=int(s.get("students", 0)),
                       attempts=attempts, editable=status != "file" and attempts == 0,
                       updated_at=updated, course_id=course_id, group_ids=group_ids or [])


def _info_row(info: CourseQuestionInfo, summary: dict[str, dict]) -> QuestionRow:
    return _row(info.question, info.status, info.source, info.updated_at, summary,
                info.course_id, info.group_ids)


def _detail(rt: Runtime, db: Storage, question_id: str, t: Account) -> QuestionDetail:
    summary = db.question_summary()
    if (q := rt.base_questions.get(question_id)) is not None:
        return QuestionDetail(**_row(q, "file", "file", None, summary).model_dump(), data=q)
    info = _mine(db, question_id, t)
    return QuestionDetail(**_info_row(info, summary).model_dump(), data=info.question)


def _mine(db: Storage, question_id: str, t: Account) -> CourseQuestionInfo:
    """Вопрос из курса этого преподавателя; чужой — 404, как будто его нет."""
    info = db.course_question(question_id)
    if info is None or info.course_id is None or _course(db, info.course_id, t) is None:
        raise HTTPException(404, "Вопрос не найден")
    return info


def _own(db: Storage, question_id: str, rt: Runtime, t: Account) -> CourseQuestionInfo:
    """Вопрос преподавателя, который ещё можно менять."""
    if question_id in rt.base_questions:
        raise HTTPException(409, "Вопрос из файла data/questions/ — правьте YAML или сделайте "
                                 "копию")
    info = _mine(db, question_id, t)
    if db.student_attempts(question_id):
        raise HTTPException(409, "На вопрос уже отвечали студенты — рубрику менять нельзя. "
                                 "Сделайте копию и опубликуйте её")
    return info


def _course(db: Storage, course_id: int, t: Account) -> CourseInfo | None:
    c = db.course(course_id)
    return c if c is not None and c.owner_key == t.user_key else None


def _my_course(db: Storage, course_id: int, t: Account) -> CourseInfo:
    if (c := _course(db, course_id, t)) is None:
        raise HTTPException(404, "Курс не найден")
    return c


def _check_groups(db: Storage, group_ids: list[int]) -> list[int]:
    if db.unknown_groups(group_ids):
        raise HTTPException(422, "Такой группы нет — обновите страницу")
    return list(dict.fromkeys(group_ids))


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
    data = body.model_dump(exclude={"course_id", "group_ids"})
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
async def list_questions(rt: RuntimeDep, t: TeacherDep) -> list[QuestionRow]:
    """Вопросы общего курса из YAML и вопросы ваших курсов: опубликованные и черновики."""
    return _rows(rt, rt.storage(), t)


@router.get("/questions/{question_id}", response_model=QuestionDetail)
async def get_question(question_id: str, rt: RuntimeDep, t: TeacherDep) -> QuestionDetail:
    return _detail(rt, rt.storage(), question_id, t)


@router.post("/questions", response_model=QuestionDetail, status_code=201,
             responses={422: {"description": "Вопрос заполнен не полностью"}})
async def create_question(body: QuestionInput, rt: RuntimeDep, t: TeacherDep) -> QuestionDetail:
    """Новый вопрос — черновик; студенты увидят его после публикации."""
    db = rt.storage()
    course = _my_course(db, body.course_id, t)
    groups = _check_groups(db, body.group_ids)
    q = _build(body, _new_id(rt, db))
    db.add_course_question(q, "manual", t.user_key, course.course_id, group_ids=groups)
    return _detail(rt, db, q.id, t)


@router.put("/questions/{question_id}", response_model=QuestionDetail,
            responses={409: {"description": "На вопрос уже отвечали студенты"}})
async def update_question(
    question_id: str, body: QuestionInput, rt: RuntimeDep, t: TeacherDep
) -> QuestionDetail:
    db = rt.storage()
    info = _own(db, question_id, rt, t)
    course = _my_course(db, body.course_id, t)
    groups = _check_groups(db, body.group_ids)
    db.update_course_question(_build(body, question_id, info.question), course.course_id)
    db.set_question_groups(question_id, groups)
    return _detail(rt, db, question_id, t)


@router.put("/questions/{question_id}/groups", response_model=QuestionDetail,
            responses={409: {"description": "Вопрос из файла курса"}})
async def set_audience(
    question_id: str, body: Audience, rt: RuntimeDep, t: TeacherDep
) -> QuestionDetail:
    """Кому адресован вопрос. Можно и после ответов студентов: рубрика не меняется."""
    db = rt.storage()
    if question_id in rt.base_questions:
        raise HTTPException(409, "Вопросы из data/questions/ видны всем студентам")
    _mine(db, question_id, t)
    db.set_question_groups(question_id, _check_groups(db, body.group_ids))
    return _detail(rt, db, question_id, t)


@router.post("/questions/{question_id}/publish", response_model=QuestionDetail)
async def publish(question_id: str, rt: RuntimeDep, t: TeacherDep) -> QuestionDetail:
    db = rt.storage()
    if question_id in rt.base_questions:
        raise HTTPException(404, "Вопрос не найден")
    _mine(db, question_id, t)
    db.set_course_question_status(question_id, "published")
    return _detail(rt, db, question_id, t)


@router.post("/questions/{question_id}/unpublish", response_model=QuestionDetail,
             responses={409: {"description": "На вопрос уже отвечали студенты"}})
async def unpublish(question_id: str, rt: RuntimeDep, t: TeacherDep) -> QuestionDetail:
    db = rt.storage()
    _own(db, question_id, rt, t)
    db.set_course_question_status(question_id, "draft")
    return _detail(rt, db, question_id, t)


@router.delete("/questions/{question_id}", status_code=204, response_class=Response,
               responses={409: {"description": "На вопрос уже отвечали студенты"}})
async def delete_question(question_id: str, rt: RuntimeDep, t: TeacherDep) -> Response:
    db = rt.storage()
    _own(db, question_id, rt, t)
    db.delete_course_question(question_id)
    return Response(status_code=204)


# --------------------------------------------------------------------------- курсы (D5-12)


def _course_fields(db: Storage, body: CourseInput) -> tuple[str, str, list[int]]:
    title = " ".join(body.title.split())
    if not title:
        raise HTTPException(422, "Укажите название курса")
    return title, body.description.strip(), _check_groups(db, body.group_ids)


@router.get("/courses", response_model=list[CourseView])
async def list_courses(rt: RuntimeDep, t: TeacherDep) -> list[CourseView]:
    """Только ваши курсы: вопросы других преподавателей не смешиваются с вашими."""
    return [CourseView.of(c) for c in rt.storage().courses(owner_key=t.user_key)]


@router.post("/courses", response_model=CourseView, status_code=201)
async def create_course(body: CourseInput, rt: RuntimeDep, t: TeacherDep) -> CourseView:
    db = rt.storage()
    title, description, groups = _course_fields(db, body)
    course_id = db.create_course(title, description, t.user_key, groups)
    return CourseView.of(_my_course(db, course_id, t))


@router.put("/courses/{course_id}", response_model=CourseView)
async def update_course(
    course_id: int, body: CourseInput, rt: RuntimeDep, t: TeacherDep
) -> CourseView:
    db = rt.storage()
    _my_course(db, course_id, t)
    db.update_course(course_id, *_course_fields(db, body))
    return CourseView.of(_my_course(db, course_id, t))


@router.delete("/courses/{course_id}", status_code=204, response_class=Response,
               responses={409: {"description": "В курсе есть вопросы"}})
async def delete_course(course_id: int, rt: RuntimeDep, t: TeacherDep) -> Response:
    db = rt.storage()
    if _my_course(db, course_id, t).questions:
        raise HTTPException(409, "В курсе есть вопросы — сначала удалите их или перенесите "
                                 "в другой курс")
    db.delete_course(course_id)
    return Response(status_code=204)


# --------------------------------------------------------------------------- группы (D5-12)


@router.get("/groups", response_model=list[GroupView])
async def list_groups(rt: RuntimeDep, _: TeacherDep) -> list[GroupView]:
    return [GroupView(id=g.group_id, name=g.name, students=g.students)
            for g in rt.storage().groups()]


@router.post("/groups", response_model=GroupView, status_code=201,
             responses={409: {"description": "Такая группа уже есть"}})
async def create_group(body: GroupInput, rt: RuntimeDep, t: TeacherDep) -> GroupView:
    name = " ".join(body.name.split())
    if not name:
        raise HTTPException(422, "Укажите название группы")
    try:
        g = rt.storage().create_group(name, t.user_key)
    except GroupExists as err:
        raise HTTPException(409, f"Группа «{name}» уже есть") from err
    return GroupView(id=g.group_id, name=g.name, students=0)


@router.get("/groups/{group_id}", response_model=GroupDetail)
async def get_group(group_id: int, rt: RuntimeDep, t: TeacherDep) -> GroupDetail:
    """Студенты группы и их ответы на общий курс и ваши курсы (чужие курсы не в счёт)."""
    db = rt.storage()
    g = db.group(group_id)
    if g is None:
        raise HTTPException(404, "Группа не найдена")
    students = [StudentView(login=s.login, full_name=s.full_name, questions=s.questions,
                            attempts=s.attempts, avg_score=s.avg_score, last_at=s.last_at)
                for s in db.group_students(group_id, t.user_key)]
    return GroupDetail(id=g.group_id, name=g.name, students=g.students, students_list=students)


@router.delete("/groups/{group_id}", status_code=204, response_class=Response,
               responses={409: {"description": "В группе есть студенты или ей адресованы "
                                               "вопросы"}})
async def delete_group(group_id: int, rt: RuntimeDep, _: TeacherDep) -> Response:
    try:
        found = rt.storage().delete_group(group_id)
    except GroupInUse as err:
        raise HTTPException(409, "Группу нельзя удалить: в ней есть студенты или ей адресованы "
                                 "курсы и вопросы") from err
    if not found:
        raise HTTPException(404, "Группа не найдена")
    return Response(status_code=204)


@router.post("/generate", response_model=list[QuestionRow], status_code=201,
             responses={409: {"description": "Предыдущий запрос ещё выполняется"},
                        413: {"description": "Файл больше 10 МБ"},
                        422: {"description": "Нет темы и файла или файл не читается"},
                        502: {"description": "Модель не составила вопросы"}})
async def generate_drafts(
    rt: RuntimeDep,
    t: TeacherDep,
    course_id: Annotated[int, Form()],
    topic: Annotated[str, Form(max_length=MAX_TOPIC_CHARS)] = "",
    count: Annotated[int, Form(ge=MIN_QUESTIONS, le=MAX_QUESTIONS)] = 3,
    file: Annotated[UploadFile | None, File()] = None,
) -> list[QuestionRow]:
    """Черновики вопросов с рубрикой по лекции преподавателя или по теме — в курс course_id
    (адресаты — как у курса). Тема становится темой вопросов: по ней подмешиваются лекции
    из бота (/lectures)."""
    db = rt.storage()
    _my_course(db, course_id, t)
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
            db.add_course_question(q.model_copy(update={"id": qid}), found.kind, t.user_key,
                                   course_id)
            ids.append(qid)
    finally:
        rt.busy.discard(t.user_key)
    return [r for r in _rows(rt, db, t) if r.id in ids]
