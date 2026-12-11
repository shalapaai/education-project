"""Сценарий студента: выбрать вопрос → ответить → картинки и карточка оценки.

Формирующий цикл (D2-6): до MAX_ATTEMPTS попыток на вопрос. История попыток — в SQLite
(D3-1), поэтому переживает перезапуск бота. В FSM только question_id и номер цикла.
"""
import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
    User,
)
from aiogram.utils.chat_action import ChatActionSender
from openai import OpenAIError

from bot.render import render_evaluation, render_question, render_reference, render_retry
from core.config import get_settings
from core.formative import MAX_ATTEMPTS, AttemptSummary, is_final
from core.llm import AnswerError, LLMError, model_name
from core.models import Criteria, Evaluation, Question
from core.pipeline import evaluate
from core.visual import render_images
from storage import Storage

log = logging.getLogger(__name__)
router = Router(name="student")


class Answering(StatesGroup):
    waiting = State()  # ждём ответ на выбранный вопрос
    evaluating = State()  # ответ на проверке — новые сообщения не принимаем


def questions_keyboard(questions: dict[str, Question]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=q.title, callback_data=f"q:{q.id}")]
        for q in questions.values()
    ])


def after_result_keyboard(question_id: str, next_attempt: int | None) -> InlineKeyboardMarkup:
    """next_attempt — номер следующей попытки; None — цикл закончен."""
    if next_attempt is None:
        first = InlineKeyboardButton(text="🔁 Начать вопрос заново", callback_data=f"q:{question_id}")
    else:
        first = InlineKeyboardButton(
            text=f"✍️ Попытка {next_attempt} из {MAX_ATTEMPTS}",
            callback_data=f"retry:{question_id}")
    return InlineKeyboardMarkup(inline_keyboard=[[
        first, InlineKeyboardButton(text="📚 Другой вопрос", callback_data="menu"),
    ]])


def is_teacher_user(user: User | None) -> bool:
    return user is not None and get_settings().is_teacher(user.id, user.username)


def is_teacher(message_or_query: Message | CallbackQuery) -> bool:
    return is_teacher_user(message_or_query.from_user)


def user_key(db: Storage, event: Message | CallbackQuery) -> str:
    """Псевдоним пользователя в базе (Telegram ID не хранится)."""
    return db.ensure_user(event.from_user.id, "teacher" if is_teacher(event) else "student")


@router.message(CommandStart())
async def on_start(message: Message, state: FSMContext, open_questions: dict[str, Question]) -> None:
    await state.clear()
    await message.answer(
        "Привет! Я проверяю, насколько хорошо понята тема: задаю вопрос, ты отвечаешь "
        "своими словами, а я разбираю ответ по критериям и подсказываю, что доработать."
        "\n\nВыбери вопрос:",
        reply_markup=questions_keyboard(open_questions),
    )


@router.message(Command("questions"))
async def on_questions(message: Message, state: FSMContext, open_questions: dict[str, Question]) -> None:
    await state.clear()
    await message.answer("Выбери вопрос:", reply_markup=questions_keyboard(open_questions))


@router.callback_query(F.data == "menu")
async def on_menu(query: CallbackQuery, state: FSMContext, open_questions: dict[str, Question]) -> None:
    await state.clear()
    await query.message.answer("Выбери вопрос:", reply_markup=questions_keyboard(open_questions))
    await query.answer()


@router.callback_query(F.data.startswith("q:"))
async def on_pick(
    query: CallbackQuery, state: FSMContext, open_questions: dict[str, Question], db: Storage
) -> None:
    if await state.get_state() == Answering.evaluating.state:
        await query.answer("Ещё проверяю предыдущий ответ…")
        return
    q = open_questions.get(query.data.removeprefix("q:"))
    if q is None:
        await query.answer("Этого вопроса больше нет", show_alert=True)
        return
    await state.set_state(Answering.waiting)
    # новый цикл; строка в базе появится только с первым оценённым ответом
    cycle = db.next_cycle(user_key(db, query), q.id)
    await state.set_data({"question_id": q.id, "cycle": cycle})
    await query.message.answer(render_question(q))
    await query.answer()


@router.callback_query(F.data.startswith("retry:"))
async def on_retry(
    query: CallbackQuery, state: FSMContext, open_questions: dict[str, Question], db: Storage
) -> None:
    if await state.get_state() == Answering.evaluating.state:
        await query.answer("Ещё проверяю предыдущий ответ…")
        return
    q = open_questions.get(query.data.removeprefix("retry:"))
    latest = db.latest_cycle(user_key(db, query), q.id) if q else None
    if q is None or latest is None or not latest[1]:
        await query.message.answer("Не нашёл прошлых попыток. Выбери вопрос:",
                                   reply_markup=questions_keyboard(open_questions))
        await query.answer()
        return
    cycle, history = latest
    if is_final(len(history), history[-1]):
        await query.answer("Этот вопрос уже пройден — начни его заново из меню",
                           show_alert=True)
        return
    await state.set_state(Answering.waiting)
    await state.set_data({"question_id": q.id, "cycle": cycle})
    await query.message.answer(render_retry(q, len(history) + 1, history[-1].llm.hint_question))
    await query.answer()


@router.message(Answering.evaluating)
async def on_busy(message: Message) -> None:
    await message.answer("⏳ Ещё проверяю предыдущий ответ, подожди немного.")


@router.message(Answering.waiting, F.text)
async def on_answer(
    message: Message, state: FSMContext, bot: Bot, questions: dict[str, Question], db: Storage
) -> None:
    data = await state.get_data()
    q = questions.get(data["question_id"])
    if q is None:  # преподаватель убрал вопрос, пока студент писал ответ
        await state.clear()
        await message.answer("Этого вопроса больше нет. Выбери другой — /questions.")
        return
    key = user_key(db, message)
    history = db.cycle_history(key, q.id, data["cycle"])
    if history and is_final(len(history), history[-1]):  # например, ответ пришёл дважды
        await state.set_state(None)
        await message.answer("Этот вопрос уже пройден. Начать заново — /questions.")
        return
    attempt = len(history) + 1
    previous = AttemptSummary.of(history[-1]) if history else None
    await state.set_state(Answering.evaluating)
    status = await message.answer("⏳ Анализирую ответ… обычно это 5–15 секунд.")
    try:
        async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
            e = await evaluate(q, message.text, lectures=db.lecture_sources(q.topic))
    except AnswerError:
        await state.set_state(Answering.waiting)
        await status.edit_text("Ответ слишком короткий — напиши хотя бы пару предложений.")
        return
    except (LLMError, OpenAIError):
        log.exception("Не удалось оценить ответ на %s", q.id)
        await state.set_state(Answering.waiting)
        await status.edit_text(
            "😔 Не получилось проверить ответ — сервис оценки не ответил. "
            "Отправь ответ ещё раз через минуту."
        )
        return
    # Попытка засчитана только сейчас: короткий ответ и сбой модели попытку не тратят
    teacher = is_teacher(message)
    saved = db.save_attempt(key, q.id, data["cycle"], e, model_name("assess"),
                            chat_id=message.chat.id, allow_review=not teacher)
    final = is_final(attempt, e)
    await state.set_state(None)  # question_id и cycle остаются для «Попытка N»
    log.info("%s: попытка %d, S=%.1f, %s%s", q.id, attempt, e.score, e.verdict,
             f", на проверку #{saved.review_id}" if saved.review_id else "")

    card = render_evaluation(q, e, teacher=teacher, attempt=attempt, previous=previous,
                             sent_to_review=saved.review_id is not None)
    keyboard = after_result_keyboard(q.id, None if final else attempt + 1)
    if final:  # эталон отдельным сообщением, кнопки — под ним, в самом низу
        card_keyboard, reference = None, render_reference(q, e, attempt)
    else:
        card_keyboard, reference = keyboard, None
    if await send_images(message, q, e, previous.criteria if previous else None):
        # картинки выше, карточка — после них
        await status.delete()
        await message.answer(card, reply_markup=card_keyboard)
    else:
        await status.edit_text(card, reply_markup=card_keyboard)
    if reference:
        await message.answer(reference, reply_markup=keyboard)


async def send_images(
    message: Message, q: Question, e: Evaluation, previous: Criteria | None = None
) -> bool:
    """Радар (с прошлой попыткой) и граф понятий альбомом. Без них карточка всё равно придёт."""
    try:
        radar, graph = await asyncio.to_thread(render_images, q, e, previous)
        await message.answer_media_group([
            InputMediaPhoto(media=BufferedInputFile(radar, "profile.png")),
            InputMediaPhoto(media=BufferedInputFile(graph, "concepts.png")),
        ])
    except (TelegramAPIError, ValueError, OSError, RuntimeError):
        log.exception("Не удалось отправить картинки к оценке %s", q.id)
        return False
    return True


@router.message(Answering.waiting)
async def on_not_text(message: Message) -> None:
    await message.answer("Пришли ответ текстом, пожалуйста.")


@router.message()
async def on_other(message: Message, open_questions: dict[str, Question]) -> None:
    await message.answer(
        "Сначала выбери вопрос — потом пришли ответ.", reply_markup=questions_keyboard(open_questions)
    )
