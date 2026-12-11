"""D3-2: роли — у преподавателя своё меню и команды, студенту оно недоступно."""
import asyncio
import io
import json
from datetime import datetime

import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageText,
    SendDocument,
    SendMessage,
    SendPhoto,
    SetMyCommands,
)
from aiogram.types import CallbackQuery, Chat, Document, Message, Update, User
from conftest import FakeClient
from test_bot import LLM_JSON, QUESTION, FakeSession, detach_routers
from test_storage import evaluation

import bot.student
import bot.teacher
import core.pipeline
from bot.main import build_dispatcher
from core.config import Settings
from storage import Storage

TEACHER = User(id=777, is_bot=False, first_name="Преподаватель", username="prof_by_id")
BY_NICK = User(id=888, is_bot=False, first_name="Преподаватель", username="Prof")
STUDENT = User(id=42, is_bot=False, first_name="Студент", username="student")


def msg(n: int, user: User, text: str) -> Update:
    return Update(update_id=n, message=Message(
        message_id=n, date=datetime.now(), chat=Chat(id=user.id, type="private"),
        from_user=user, text=text))


def cb(n: int, user: User, data: str) -> Update:
    m = Message(message_id=900, date=datetime.now(), chat=Chat(id=user.id, type="private"),
                text="…")
    return Update(update_id=n, callback_query=CallbackQuery(
        id=str(n), from_user=user, chat_instance="x", data=data, message=m))


@pytest.fixture
def env(monkeypatch):
    settings = Settings(deepseek_api_key="test", TEACHER_IDS="777, @prof")
    for module in (bot.teacher, bot.student):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    detach_routers(monkeypatch)
    # ответ студента получает флаг: в LLM_JSON грубое заблуждение
    fake_llm = FakeClient(*[json.dumps(LLM_JSON)] * 5)
    original = core.pipeline.evaluate
    monkeypatch.setattr(bot.student, "evaluate",
                        lambda q, a, **kw: original(q, a, client=fake_llm, use_embeddings=False, **kw))
    session = FakeSession()
    tg = Bot("42:TEST", session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    db = Storage(":memory:", b"test")
    dp = build_dispatcher({QUESTION.id: QUESTION}, db)

    def run(*updates: Update) -> list:
        async def go():
            for u in updates:
                await dp.feed_update(tg, u)
        session.requests.clear()
        asyncio.run(go())
        return list(session.requests)

    return run, db


def sent(requests: list) -> list[SendMessage]:
    return [r for r in requests if isinstance(r, SendMessage)]


def test_teacher_and_student_get_different_menus(env) -> None:
    run, _ = env
    teacher = run(msg(1, TEACHER, "/start"))
    commands = next(r for r in teacher if isinstance(r, SetMyCommands))
    assert commands.scope.chat_id == 777  # список команд — только в чате преподавателя
    assert {c.command for c in commands.commands} >= {"review", "stats"}
    menu = sent(teacher)[-1]
    assert "Меню преподавателя" in menu.text and "числовой ID" not in menu.text
    buttons = [b.callback_data for row in menu.reply_markup.inline_keyboard for b in row]
    assert buttons == ["t:review", "t:stats", "t:questions", "t:lectures", "t:export", "menu"]

    student = run(msg(2, STUDENT, "/start"))
    assert not any(isinstance(r, SetMyCommands) for r in student)
    greeting = sent(student)[-1]
    assert "Привет" in greeting.text and "Меню преподавателя" not in greeting.text
    assert greeting.reply_markup.inline_keyboard[0][0].callback_data == "q:hash_table"


def test_teacher_by_nickname_is_told_numeric_id(env) -> None:
    run, _ = env
    menu = sent(run(msg(1, BY_NICK, "/start")))[-1]  # @Prof ≈ @prof
    assert "Меню преподавателя" in menu.text and "<code>888</code>" in menu.text


def test_student_cannot_use_teacher_commands(env) -> None:
    run, _ = env
    for text in ("/review", "/stats"):
        reply = sent(run(msg(1, STUDENT, text)))[-1].text
        assert "проверки" not in reply and "Сводка" not in reply
    assert not sent(run(cb(2, STUDENT, "t:stats")))  # кнопка из чужого меню не сработает


def test_rubric_card(env) -> None:
    run, _ = env
    card = sent(run(cb(1, TEACHER, "t:q:hash_table")))[-1].text
    assert "Понятия:" in card and "хеш-функция" in card
    assert "Типичные заблуждения" in card and "Эталон" in card and len(card) < 4096


def test_stats_and_review_count_only_students(env) -> None:
    run, db = env
    assert "Пока нет ответов" in sent(run(msg(1, TEACHER, "/stats")))[-1].text
    student = db.ensure_user(42, "student")
    db.save_attempt(student, QUESTION.id, 1, evaluation(0.4), "m")
    db.save_attempt(student, QUESTION.id, 1, evaluation(0.6, confidence=0.3), "m")  # на проверку
    teacher = db.ensure_user(777, "teacher")
    db.save_attempt(teacher, QUESTION.id, 1, evaluation(1.0), "m")  # не считается
    stats = sent(run(msg(2, TEACHER, "/stats")))[-1].text
    assert "студентов 1, попыток 2" in stats and "средний балл 50/100" in stats
    menu = sent(run(msg(3, TEACHER, "/start")))[-1]
    assert "Студентов отвечало: 1" in menu.text and "ждут проверки: <b>1</b>" in menu.text
    assert "(1)" in menu.reply_markup.inline_keyboard[0][0].text


def test_teacher_can_take_question_as_student(env) -> None:
    run, _ = env
    reqs = run(cb(1, TEACHER, "menu"), cb(2, TEACHER, f"q:{QUESTION.id}"))
    assert "Почему поиск в хеш-таблице" in sent(reqs)[-1].text  # обработал студенческий роутер


# ----------------------------------------------------------------- /review (D3-3)

ANSWER = "Хеш-таблица всегда находит элемент за O(1)."


def student_answers(run, n: int = 1) -> list:
    return run(cb(n, STUDENT, f"q:{QUESTION.id}"), msg(n + 1, STUDENT, ANSWER))


def cards(requests: list) -> list[str]:
    return [r.text for r in requests if isinstance(r, (SendMessage, EditMessageText))]


def test_changed_grade_with_comment_reaches_student(env) -> None:
    run, db = env
    student_card = cards(student_answers(run))[-1]
    assert "посмотрит преподаватель" in student_card and db.pending_reviews_count() == 1

    review = sent(run(msg(10, TEACHER, "/review")))[-1]
    assert "На проверке: 1" in review.text and "всегда находит элемент" in review.text
    assert "грубое заблуждение" in review.text and "оценка 2" in review.text
    review_id = db.next_review().review_id
    buttons = [b.callback_data for row in review.reply_markup.inline_keyboard for b in row]
    assert f"rv:ok:{review_id}" in buttons and f"rv:grade:{review_id}" in buttons

    reqs = run(cb(11, TEACHER, f"rv:grade:{review_id}"), cb(12, TEACHER, f"rv:g:{review_id}:4"),
               msg(13, TEACHER, "Заблуждение есть, но остальное объяснено верно."))
    to_student = next(r for r in sent(reqs) if r.chat_id == STUDENT.id)
    assert "Оценка изменена: <b>2 → 4</b>" in to_student.text
    assert "остальное объяснено верно" in to_student.text
    texts = [r.text for r in sent(reqs) if r.chat_id == TEACHER.id]
    assert any("оценка 2 → 4" in t and "студенту отправлено" in t for t in texts)
    assert "Очередь пуста" in texts[-1]
    row = db.conn.execute("SELECT status, new_grade5, comment, notify_chat_id "
                          "FROM teacher_reviews").fetchone()
    assert tuple(row) == ("changed", 4, "Заблуждение есть, но остальное объяснено верно.", None)


def test_agree_and_skip(env) -> None:
    run, db = env
    student_answers(run, 1)
    student_answers(run, 3)
    first, second = db.next_review().review_id, db.next_review(1).review_id

    skipped = sent(run(cb(10, TEACHER, f"rv:skip:{first}")))[-1]
    assert f"#{second}" in skipped.text  # пропуск показывает следующий
    reqs = run(cb(11, TEACHER, f"rv:ok:{second}"))
    to_student = next(r for r in sent(reqs) if r.chat_id == STUDENT.id)
    assert "Оценка 2 из 5 подтверждена" in to_student.text
    assert f"#{first}" in sent(reqs)[-1].text  # пропущенный вернулся в очередь
    assert db.pending_reviews_count() == 1


def test_grade_without_comment_and_double_resolve(env) -> None:
    run, db = env
    student_answers(run)
    review_id = db.next_review().review_id
    reqs = run(cb(10, TEACHER, f"rv:g:{review_id}:3"),
               cb(11, TEACHER, f"rv:nocomment:{review_id}:3"))
    to_student = next(r for r in sent(reqs) if r.chat_id == STUDENT.id)
    assert "2 → 3" in to_student.text and "💬" not in to_student.text
    again = sent(run(cb(12, TEACHER, f"rv:ok:{review_id}")))  # кнопка со старой карточки
    assert any("уже проверен" in r.text for r in again)
    assert not any(r.chat_id == STUDENT.id for r in again)


def test_teacher_answers_are_not_queued(env) -> None:
    run, db = env
    reqs = run(cb(1, TEACHER, f"q:{QUESTION.id}"), msg(2, TEACHER, ANSWER))
    assert "посмотрит преподаватель" not in cards(reqs)[-1]
    assert db.pending_reviews_count() == 0


# ----------------------------------------------------------------- /stats (D3-4)


def test_question_stats_with_heatmap(env) -> None:
    run, _ = env
    student_answers(run, 1)
    student_answers(run, 3)  # второй цикл того же студента
    overview = sent(run(msg(10, TEACHER, "/stats")))[-1]
    buttons = [b.callback_data for row in overview.reply_markup.inline_keyboard for b in row]
    assert "t:st:hash_table" in buttons

    reqs = run(cb(11, TEACHER, "t:st:hash_table"))
    photo = next(r for r in reqs if isinstance(r, SendPhoto))
    assert photo.chat_id == TEACHER.id
    text = sent(reqs)[-1].text
    assert "Студентов: 1, попыток: 2." in text and "первая попытка" in text
    assert "Чаще всего не раскрыто" in text and "худший случай" in text
    assert "Заблуждения" in text and "у 1 из 1" in text


def test_question_stats_without_answers(env) -> None:
    run, _ = env
    reqs = run(cb(1, TEACHER, "t:st:hash_table"))
    assert not any(isinstance(r, SendPhoto) for r in reqs)
    alert = reqs[-1]
    assert "ещё нет ответов" in alert.text


# ----------------------------------------------------------------- /export (D3-5)


def csv_rows(doc: SendDocument) -> list[list[str]]:
    raw = doc.document.data
    assert raw.startswith(b"\xef\xbb\xbf")  # BOM — Excel узнает UTF-8
    return [line.split(";") for line in raw.decode("utf-8-sig").strip().split("\r\n")]


def test_export_journal_uses_teacher_grade(env) -> None:
    run, db = env
    assert "нечего выгружать" in sent(run(msg(1, TEACHER, "/export")))[-1].text
    student_answers(run, 2)  # попытка с флагом, система поставила 2
    review_id = db.next_review().review_id
    run(cb(5, TEACHER, f"rv:nocomment:{review_id}:4"))  # преподаватель поставил 4
    teacher_try = run(cb(6, TEACHER, f"q:{QUESTION.id}"), msg(7, TEACHER, ANSWER))
    assert teacher_try  # попытка преподавателя в выгрузку не попадёт

    docs = [r for r in run(cb(8, TEACHER, "t:export")) if isinstance(r, SendDocument)]
    assert [d.document.filename.split("_")[0] for d in docs] == ["journal", "attempts"]
    journal, attempts = csv_rows(docs[0]), csv_rows(docs[1])
    assert journal[0] == ["студент", QUESTION.title]
    student = db.user_key(STUDENT.id)[:6]
    assert journal[1:] == [[student, "4"]]  # итог — оценка преподавателя
    assert attempts[0][0] == "студент" and len(attempts) == 2
    row = dict(zip(attempts[0], attempts[1], strict=True))
    assert row["оценка системы"] == "2" and row["проверка"] == "изменена"
    assert row["итоговая оценка"] == "4" and "," in row["балл системы"]


# ----------------------------------------------------------------- лекции (D3-7, D3-8)


def doc_msg(n: int, user: User, name: str, size: int) -> Update:
    return Update(update_id=n, message=Message(
        message_id=n, date=datetime.now(), chat=Chat(id=user.id, type="private"),
        from_user=user, document=Document(file_id="f", file_unique_id="u", file_name=name,
                                          file_size=size)))


def test_upload_lecture_then_student_sees_quote(env, monkeypatch) -> None:
    from test_lectures import LECTURE

    run, db = env
    data = LECTURE.encode()
    monkeypatch.setattr(Bot, "download", lambda self, doc: _async(io.BytesIO(data)))
    monkeypatch.setattr(bot.teacher, "warm_up", lambda chunks: None)

    reqs = run(doc_msg(1, TEACHER, "lec5.txt", len(data)))
    ask = [r for r in reqs if isinstance(r, EditMessageText)][-1]
    assert "К какой теме" in ask.text and "Хеш-функция отображает" in ask.text
    assert ask.reply_markup.inline_keyboard[0][0].text == QUESTION.topic

    done = sent(run(cb(2, TEACHER, "lt:0")))[-1].text
    assert "сохранена для темы" in done and QUESTION.title in done
    [info] = db.lectures()
    assert info.filename == "lec5.txt" and info.topic == QUESTION.topic and info.chunks >= 4
    assert "lec5.txt" in sent(run(msg(3, TEACHER, "/lectures")))[-1].text

    card = cards(student_answers(run, 10))[-1]  # в LLM_JSON есть пробелы → «перечитай»
    assert "Перечитай в лекции" in card and "(из «lec5.txt»)" in card

    assert "Лекция удалена" in run(cb(20, TEACHER, f"ld:{info.lecture_id}"))[0].text
    assert db.lectures() == []


def test_bad_lecture_and_student_document(env, monkeypatch) -> None:
    run, db = env
    monkeypatch.setattr(Bot, "download", lambda self, doc: _async(io.BytesIO(b"x" * 300)))
    reqs = run(doc_msg(1, TEACHER, "slides.pptx", 300))
    assert "не загружена" in [r for r in reqs if isinstance(r, EditMessageText)][-1].text
    assert "больше 10 МБ" in sent(run(doc_msg(2, TEACHER, "big.pdf", 50 * 1024 * 1024)))[-1].text
    student = sent(run(doc_msg(3, STUDENT, "lec.txt", 300)))
    assert all("К какой теме" not in r.text for r in student)  # студент лекции не грузит
    assert db.lectures() == []
    stale = run(cb(4, TEACHER, "lt:0"))[-1]  # кнопка темы без файла в памяти
    assert "ещё раз" in stale.text


async def _async(value):
    return value


def test_published_web_question_appears_in_bot(env) -> None:
    """D5-11: вопрос, опубликованный преподавателем в вебе, бот видит без перезапуска."""
    run, db = env
    web_q = QUESTION.model_copy(update={"id": "qweb01", "title": "Вопрос из веба"})
    db.add_course_question(web_q, "manual", None)  # черновик — студенту не виден

    def buttons() -> list[str]:
        menu = sent(run(msg(1, STUDENT, "/start")))[-1]
        return [b.callback_data for row in menu.reply_markup.inline_keyboard for b in row]

    assert "q:qweb01" not in buttons()
    db.set_course_question_status("qweb01", "published")
    assert "q:qweb01" in buttons()
    card = sent(run(cb(2, TEACHER, "t:q:qweb01")))[-1].text
    assert "Понятия:" in card  # и преподаватель в боте видит рубрику


def test_group_question_is_not_in_bot_menu(env) -> None:
    """D5-12: в Telegram группа студента неизвестна — в меню только вопросы для всех."""
    run, db = env
    group = db.create_group("ПС-21", None)
    course = db.create_course("Курс группы", "", None, [group.group_id])
    open_course = db.create_course("Открытый курс", "", None, [])
    for qid, course_id in (("qgroup", course), ("qopen", open_course)):
        db.add_course_question(QUESTION.model_copy(update={"id": qid}), "manual", None,
                               course_id, status="published")
    menu = sent(run(msg(1, STUDENT, "/start")))[-1]
    buttons = [b.callback_data for row in menu.reply_markup.inline_keyboard for b in row]
    assert "q:qopen" in buttons and "q:qgroup" not in buttons
    forged = run(cb(2, STUDENT, "q:qgroup"))  # кнопку подделали — вопрос не откроется
    assert any(isinstance(r, AnswerCallbackQuery) and "больше нет" in r.text for r in forged)
    assert "Понятия:" in sent(run(cb(3, TEACHER, "t:q:qgroup")))[-1].text  # статистика — по всем


def test_teacher_can_try_group_question_student_cannot(env) -> None:
    """D5-12: в Telegram группа студента неизвестна — вопрос для группы ему не виден,
    а преподаватель в режиме студента проходит любой опубликованный вопрос."""
    run, db = env
    group = db.create_group("ИВТ-21", None)
    course = db.create_course("Курс группы", "", None, [group.group_id])
    q = QUESTION.model_copy(update={"id": "group_q", "title": "Вопрос группе"})
    db.add_course_question(q, "manual", None, course, status="published")

    def titles(m: SendMessage) -> list[str]:
        return [b.text for row in m.reply_markup.inline_keyboard for b in row]

    assert "Вопрос группе" in titles(sent(run(cb(1, TEACHER, "menu")))[-1])
    picked = sent(run(cb(2, TEACHER, "q:group_q")))
    assert picked and "Вопрос группе" in picked[-1].text

    assert "Вопрос группе" not in titles(sent(run(msg(3, STUDENT, "/start")))[-1])
    answered = run(cb(4, STUDENT, "q:group_q"))
    alert = next(r for r in answered if isinstance(r, AnswerCallbackQuery))
    assert alert.text == "Этого вопроса больше нет" and not sent(answered)
