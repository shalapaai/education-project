"""D1-5, D2-5: бот студента — вёрстка карточки и сценарий через поддельный Telegram."""
import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    EditMessageText,
    SendDocument,
    SendMediaGroup,
    SendMessage,
    SendPhoto,
)
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from conftest import FakeClient

import core.pipeline
from bot import student, teacher
from bot.main import build_dispatcher
from bot.render import bar, render_evaluation
from core.formative import MAX_ATTEMPTS
from core.models import LLMAssessment
from core.questions import load_question
from core.scoring import build_evaluation
from storage import Storage

QUESTION = load_question(Path(__file__).parent / "fixtures" / "questions" / "hash_table.yaml")

LLM_JSON = {
    "concepts": [
        {"id": "hash_fn", "status": "covered"},
        {"id": "collision", "status": "partial"},
        {"id": "worst_case", "status": "wrong"},
    ],
    "criteria": {"C": 0.4, "R": 0.3, "L": 0.5, "D": 0.2, "A": 0},
    "misconceptions": [{"id": "always_o1", "quote": "всегда <O(1)>", "explanation": "нет & да"}],
    "bloom_level": "понимание",
    "feedback_student": "Подумай о коллизиях.",
    "hint_question": "Что если все ключи в одной ячейке?",
    "note_teacher": "Типичная ошибка.",
    "confidence": 0.8,
}


def evaluation():
    return build_evaluation(QUESTION, "ответ", LLMAssessment.model_validate(LLM_JSON))


# ----------------------------------------------------------------- вёрстка


def test_bar() -> None:
    assert bar(0) == "▱▱▱▱▱" and bar(1) == "▰▰▰▰▰" and bar(0.62) == "▰▰▰▱▱"


def test_card_for_student() -> None:
    text = render_evaluation(QUESTION, evaluation())
    assert "Оценка 2 из 5" in text and "ошибочный" in text
    assert "Применение  " in text and "не требуется" in text  # вопрос на понимание
    assert "✅ <b>Раскрыто:</b> хеш-функция" in text
    assert "🟡 <b>Частично:</b> коллизия" in text
    assert "⛔ <b>Изложено неверно:</b> худший случай" in text
    assert "❌ <b>Не раскрыто:</b>" in text and "рехеширование" in text
    assert "всегда &lt;O(1)&gt;" in text and "нет &amp; да" in text  # HTML экранирован
    assert "Для преподавателя" not in text


def test_card_for_teacher() -> None:
    text = render_evaluation(QUESTION, evaluation(), teacher=True)
    assert "Для преподавателя" in text and "Типичная ошибка." in text
    assert "⚑ Нужна проверка: грубое заблуждение" in text


def test_card_fits_telegram_limit() -> None:
    assert len(render_evaluation(QUESTION, evaluation(), teacher=True)) < 4096


# ----------------------------------------------------------------- сценарий


class FakeSession(BaseSession):
    """Вместо Telegram API: запоминает вызовы и отдаёт правдоподобные ответы."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list = []

    async def make_request(self, bot, method, timeout=None):
        self.requests.append(method)
        if isinstance(method, (SendMessage, EditMessageText)):
            chat_id = method.chat_id or 1
            return Message(
                message_id=len(self.requests), date=datetime.now(),
                chat=Chat(id=chat_id, type="private"), text=method.text,
            ).as_(bot)
        if isinstance(method, (SendPhoto, SendDocument)):
            return Message(message_id=len(self.requests), date=datetime.now(),
                           chat=Chat(id=method.chat_id, type="private")).as_(bot)
        if isinstance(method, SendMediaGroup):
            return [Message(message_id=100 + i, date=datetime.now(),
                            chat=Chat(id=method.chat_id, type="private")).as_(bot)
                    for i in range(len(method.media))]
        return True

    async def stream_content(self, *args, **kwargs):  # pragma: no cover
        yield b""

    async def close(self) -> None:
        pass

    def texts(self) -> list[str]:
        return [r.text for r in self.requests if isinstance(r, (SendMessage, EditMessageText))]


def detach_routers(monkeypatch) -> None:
    """Роутеры — модульные синглтоны, aiogram подключает их только к одному диспетчеру."""
    for r in (student.router, teacher.router):
        monkeypatch.setattr(r, "_parent_router", None)


USER = User(id=42, is_bot=False, first_name="Студент", username="student")
CHAT = Chat(id=42, type="private")


def msg_update(n: int, text: str) -> Update:
    return Update(update_id=n, message=Message(
        message_id=n, date=datetime.now(), chat=CHAT, from_user=USER, text=text))


def cb_update(n: int, data: str) -> Update:
    msg = Message(message_id=900, date=datetime.now(), chat=CHAT, text="…")
    return Update(update_id=n, callback_query=CallbackQuery(
        id=str(n), from_user=USER, chat_instance="x", data=data, message=msg))


@pytest.fixture
def setup(monkeypatch):
    fake_llm = FakeClient(json.dumps(LLM_JSON))
    original = core.pipeline.evaluate
    monkeypatch.setattr(
        "bot.student.evaluate",
        lambda q, a, **kw: original(q, a, client=fake_llm, use_embeddings=False, **kw),
    )
    # роутер — модульный синглтон, aiogram даёт подключить его только к одному диспетчеру
    detach_routers(monkeypatch)
    session = FakeSession()
    bot = Bot("42:TEST", session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = build_dispatcher({QUESTION.id: QUESTION}, Storage(":memory:", b"test"))
    return bot, dp, session, fake_llm


def test_full_student_flow(setup) -> None:
    bot, dp, session, fake_llm = setup

    async def scenario():
        await dp.feed_update(bot, msg_update(1, "/start"))
        await dp.feed_update(bot, msg_update(2, "Хеш-таблица всегда работает за O(1)."))  # до выбора
        await dp.feed_update(bot, cb_update(3, f"q:{QUESTION.id}"))
        await dp.feed_update(bot, msg_update(4, "ок"))  # слишком коротко — без запроса к LLM
        await dp.feed_update(bot, msg_update(5, "Хеш-таблица всегда работает за O(1)."))

    asyncio.run(scenario())
    texts = session.texts()
    assert "Выбери вопрос" in texts[0]
    start_kb = next(r for r in session.requests if isinstance(r, SendMessage)).reply_markup
    assert start_kb.inline_keyboard[0][0].callback_data == "q:hash_table"
    assert "Сначала выбери вопрос" in texts[1]  # ответ без выбранного вопроса не оценивается
    assert "Почему поиск в хеш-таблице" in texts[2]
    assert any("слишком короткий" in t for t in texts)
    assert len(fake_llm.calls) == 1  # короткий ответ не стоил запроса
    card = texts[-1]
    assert "Оценка 2 из 5" in card and "Подумай о коллизиях." in card
    assert "Для преподавателя" not in card  # пользователь не преподаватель
    # картинки альбомом, статус «анализирую» удалён, карточка с кнопками — последней
    album = next(r for r in session.requests if isinstance(r, SendMediaGroup))
    assert len(album.media) == 2
    assert any(isinstance(r, DeleteMessage) for r in session.requests)
    last = session.requests[-1]
    assert isinstance(last, SendMessage) and last.text == card
    assert f"Попытка 1 из {MAX_ATTEMPTS}" in card and "Эталонный ответ" not in card  # эталон — не сразу
    retry = last.reply_markup.inline_keyboard[0][0]
    assert retry.callback_data == "retry:hash_table" and f"Попытка 2 из {MAX_ATTEMPTS}" in retry.text
    assert any(isinstance(r, AnswerCallbackQuery) for r in session.requests)


def test_card_without_images_when_drawing_fails(setup, monkeypatch) -> None:
    bot, dp, session, _ = setup

    def broken(q, e, previous=None):
        raise ValueError("не нарисовалось")

    monkeypatch.setattr("bot.student.render_images", broken)

    async def scenario():
        await dp.feed_update(bot, cb_update(1, f"q:{QUESTION.id}"))
        await dp.feed_update(bot, msg_update(2, "Хеш-таблица всегда работает за O(1)."))

    asyncio.run(scenario())
    assert not any(isinstance(r, SendMediaGroup) for r in session.requests)
    last_edit = [r for r in session.requests if isinstance(r, EditMessageText)][-1]
    assert "Оценка 2 из 5" in last_edit.text
    assert last_edit.reply_markup.inline_keyboard[0][0].callback_data == "retry:hash_table"


# ----------------------------------------------------------------- формирующий цикл (D2-6)


def llm_answer(c: float, verdict_hint: str = "") -> str:
    data = {**LLM_JSON, "misconceptions": [], "hint_question": verdict_hint,
            "criteria": {"C": c, "R": c, "L": c, "D": c, "A": 0}}
    return json.dumps(data)


def cycle_setup(monkeypatch, *answers: str, db: Storage | None = None):
    fake_llm = FakeClient(*answers)
    original = core.pipeline.evaluate
    monkeypatch.setattr("bot.student.evaluate",
                        lambda q, a, **kw: original(q, a, client=fake_llm, use_embeddings=False, **kw))
    detach_routers(monkeypatch)
    session = FakeSession()
    bot = Bot("42:TEST", session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    db = db or Storage(":memory:", b"test")
    return bot, build_dispatcher({QUESTION.id: QUESTION}, db), session, fake_llm


def test_attempts_show_progress_then_reference(monkeypatch) -> None:
    levels = [0.2, 0.4, *[round(0.4 + 0.04 * k, 2) for k in range(1, MAX_ATTEMPTS - 1)]]
    bot, dp, session, fake_llm = cycle_setup(
        monkeypatch, llm_answer(levels[0], "Что такое коллизия?"),
        *[llm_answer(c) for c in levels[1:]])
    answer = "Хеш-функция считает индекс ячейки."

    async def scenario():
        await dp.feed_update(bot, cb_update(1, f"q:{QUESTION.id}"))
        await dp.feed_update(bot, msg_update(2, answer))
        for n in range(1, MAX_ATTEMPTS):
            await dp.feed_update(bot, cb_update(10 + 2 * n, "retry:hash_table"))
            await dp.feed_update(bot, msg_update(11 + 2 * n, answer))
        await dp.feed_update(bot, cb_update(99, "retry:hash_table"))  # попыток больше нет

    asyncio.run(scenario())
    texts = session.texts()
    assert len(fake_llm.calls) == MAX_ATTEMPTS
    retry_prompt = next(t for t in texts if f"Попытка 2 из {MAX_ATTEMPTS}." in t)
    assert "Что такое коллизия?" in retry_prompt  # наводящий вопрос прошлой попытки
    cards = [t for t in texts if t.startswith(("🔴", "🟡", "🟢"))]
    assert len(cards) == MAX_ATTEMPTS
    assert "Было → стало" not in cards[0]
    assert "Было → стало: <b>20 → 40</b> (+20)" in cards[1] and "▲+0.20" in cards[1]
    before, after = round(100 * levels[-2]), round(100 * levels[-1])
    assert f"Попытка {MAX_ATTEMPTS} из {MAX_ATTEMPTS}" in cards[-1]
    assert f"{before} → {after}" in cards[-1]
    assert all("Эталонный ответ" not in t for t in texts[:-1])
    assert "Эталонный ответ" in texts[-1] and "Попытки закончились" in texts[-1]
    restart = session.requests[-2].reply_markup.inline_keyboard[0][0]  # под эталоном
    assert restart.callback_data == f"q:{QUESTION.id}"
    alert = session.requests[-1]
    assert isinstance(alert, AnswerCallbackQuery) and "уже пройден" in alert.text
    albums = [r for r in session.requests if isinstance(r, SendMediaGroup)]
    assert len(albums) == MAX_ATTEMPTS


def test_full_answer_ends_cycle_early(monkeypatch) -> None:
    bot, dp, session, _ = cycle_setup(monkeypatch, llm_answer(1.0))

    async def scenario():
        await dp.feed_update(bot, cb_update(1, f"q:{QUESTION.id}"))
        await dp.feed_update(bot, msg_update(2, "Полный и верный ответ про хеш-таблицу."))

    asyncio.run(scenario())
    last = session.texts()[-1]
    assert "Ответ полный" in last and "Эталонный ответ" in last


def test_retry_without_history_asks_to_pick(monkeypatch) -> None:
    bot, dp, session, fake_llm = cycle_setup(monkeypatch)
    asyncio.run(dp.feed_update(bot, cb_update(1, "retry:hash_table")))  # попыток не было
    assert "Выбери вопрос" in session.texts()[-1] and not fake_llm.calls


def test_cycle_survives_bot_restart(monkeypatch, tmp_path) -> None:
    """D3-1: попытка 1 до перезапуска, попытка 2 — после, с «было → стало»."""
    path = tmp_path / "bot.db"
    bot, dp, _, _ = cycle_setup(monkeypatch, llm_answer(0.2, "Что такое коллизия?"),
                                db=Storage(path, b"secret"))

    async def first():
        await dp.feed_update(bot, cb_update(1, f"q:{QUESTION.id}"))
        await dp.feed_update(bot, msg_update(2, "Хеш-функция считает индекс."))

    asyncio.run(first())
    dp["db"].close()

    # «перезапуск»: новый диспетчер, пустая память FSM, та же база
    bot, dp, session, _ = cycle_setup(monkeypatch, llm_answer(0.5), db=Storage(path, b"secret"))

    async def second():
        await dp.feed_update(bot, cb_update(3, "retry:hash_table"))
        await dp.feed_update(bot, msg_update(4, "Хеш-функция считает индекс, бывают коллизии."))

    asyncio.run(second())
    texts = session.texts()
    assert f"Попытка 2 из {MAX_ATTEMPTS}." in texts[0] and "Что такое коллизия?" in texts[0]
    card = next(t for t in texts if t.startswith(("🔴", "🟡", "🟢")))
    assert f"Попытка 2 из {MAX_ATTEMPTS}" in card and "Было → стало: <b>20 → 50</b>" in card
