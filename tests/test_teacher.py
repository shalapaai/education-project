"""D3-2: роли — у преподавателя своё меню и команды, студенту оно недоступно."""
import asyncio
from datetime import datetime

import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.methods import SendMessage, SetMyCommands
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from test_bot import QUESTION, FakeSession, detach_routers
from test_storage import evaluation

import bot.student
import bot.teacher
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
    assert buttons == ["t:review", "t:stats", "t:questions", "menu"]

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
