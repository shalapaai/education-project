"""Сценарий студента: выбрать вопрос → ответить → получить картинки и карточку оценки."""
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
)
from aiogram.utils.chat_action import ChatActionSender
from openai import OpenAIError

from bot.render import render_evaluation, render_question
from core.config import get_settings
from core.llm import AnswerError, LLMError
from core.models import Evaluation, Question
from core.pipeline import evaluate
from core.visual import render_images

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


def after_result_keyboard(question_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔁 Ответить ещё раз", callback_data=f"q:{question_id}"),
        InlineKeyboardButton(text="📚 Другой вопрос", callback_data="menu"),
    ]])


def is_teacher(message_or_query: Message | CallbackQuery) -> bool:
    user = message_or_query.from_user
    return get_settings().is_teacher(user.id, user.username)


@router.message(CommandStart())
async def on_start(message: Message, state: FSMContext, questions: dict[str, Question]) -> None:
    await state.clear()
    role = " Ты вошёл как <b>преподаватель</b>: под оценкой увидишь служебный блок." \
        if is_teacher(message) else ""
    await message.answer(
        "Привет! Я проверяю, насколько хорошо понята тема: задаю вопрос, ты отвечаешь "
        "своими словами, а я разбираю ответ по критериям и подсказываю, что доработать."
        f"{role}\n\nВыбери вопрос:",
        reply_markup=questions_keyboard(questions),
    )


@router.message(Command("questions"))
async def on_questions(message: Message, state: FSMContext, questions: dict[str, Question]) -> None:
    await state.clear()
    await message.answer("Выбери вопрос:", reply_markup=questions_keyboard(questions))


@router.callback_query(F.data == "menu")
async def on_menu(query: CallbackQuery, state: FSMContext, questions: dict[str, Question]) -> None:
    await state.clear()
    await query.message.answer("Выбери вопрос:", reply_markup=questions_keyboard(questions))
    await query.answer()


@router.callback_query(F.data.startswith("q:"))
async def on_pick(query: CallbackQuery, state: FSMContext, questions: dict[str, Question]) -> None:
    if await state.get_state() == Answering.evaluating.state:
        await query.answer("Ещё проверяю предыдущий ответ…")
        return
    q = questions.get(query.data.removeprefix("q:"))
    if q is None:
        await query.answer("Этого вопроса больше нет", show_alert=True)
        return
    await state.set_state(Answering.waiting)
    await state.update_data(question_id=q.id)
    await query.message.answer(render_question(q))
    await query.answer()


@router.message(Answering.evaluating)
async def on_busy(message: Message) -> None:
    await message.answer("⏳ Ещё проверяю предыдущий ответ, подожди немного.")


@router.message(Answering.waiting, F.text)
async def on_answer(
    message: Message, state: FSMContext, bot: Bot, questions: dict[str, Question]
) -> None:
    q = questions[(await state.get_data())["question_id"]]
    await state.set_state(Answering.evaluating)
    status = await message.answer("⏳ Анализирую ответ… обычно это 5–15 секунд.")
    try:
        async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
            e = await evaluate(q, message.text)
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
    await state.set_state(None)  # данные (question_id) сохраняются для «Ответить ещё раз»
    log.info("%s: S=%.1f, %s", q.id, e.score, e.verdict)
    card = render_evaluation(q, e, teacher=is_teacher(message))
    keyboard = after_result_keyboard(q.id)
    if await send_images(message, q, e):
        # картинки выше, карточка с кнопками — последним сообщением
        await status.delete()
        await message.answer(card, reply_markup=keyboard)
    else:
        await status.edit_text(card, reply_markup=keyboard)


async def send_images(message: Message, q: Question, e: Evaluation) -> bool:
    """Радар и граф понятий альбомом. Без картинок карточка всё равно придёт."""
    try:
        radar, graph = await asyncio.to_thread(render_images, q, e)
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
async def on_other(message: Message, questions: dict[str, Question]) -> None:
    await message.answer(
        "Сначала выбери вопрос — потом пришли ответ.", reply_markup=questions_keyboard(questions)
    )
