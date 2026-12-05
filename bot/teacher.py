"""Меню преподавателя (D3-2).

Роутер подключается раньше студенческого и пропускает только преподавателей
(TEACHER_IDS в .env). Всё, что здесь не обработано, уходит дальше — поэтому
преподаватель может пройти вопросы и как студент.
"""
from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart, Filter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.render import render_rubric, render_stats, render_teacher_menu
from bot.student import questions_keyboard
from core.config import get_settings
from core.models import Question
from storage import Storage

router = Router(name="teacher")

STUDENT_COMMANDS = [
    BotCommand(command="start", description="Начать"),
    BotCommand(command="questions", description="Список вопросов"),
]
TEACHER_COMMANDS = [
    BotCommand(command="start", description="Меню преподавателя"),
    BotCommand(command="review", description="Ответы на проверку"),
    BotCommand(command="stats", description="Сводка по вопросам"),
    BotCommand(command="questions", description="Пройти вопрос как студент"),
]


class IsTeacher(Filter):
    async def __call__(self, event: Message | CallbackQuery) -> bool:
        user = event.from_user
        return user is not None and get_settings().is_teacher(user.id, user.username)


router.message.filter(IsTeacher())
router.callback_query.filter(IsTeacher())


def teacher_keyboard(pending: int) -> InlineKeyboardMarkup:
    button = InlineKeyboardButton
    return InlineKeyboardMarkup(inline_keyboard=[
        [button(text=f"📋 Проверка ответов ({pending})", callback_data="t:review")],
        [button(text="📊 Сводка по вопросам", callback_data="t:stats")],
        [button(text="📚 Вопросы и рубрики", callback_data="t:questions")],
        [button(text="🧑‍🎓 Пройти вопрос как студент", callback_data="menu")],
    ])


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⬅️ Меню преподавателя", callback_data="t:menu"),
    ]])


async def send_menu(message: Message, db: Storage, user_id: int, username: str | None) -> None:
    settings = get_settings()
    by_username = user_id not in settings.teacher_ids  # узнан по нику, а не по ID
    pending = db.pending_reviews_count()
    await message.answer(
        render_teacher_menu(pending, db.students_count(), user_id if by_username else None),
        reply_markup=teacher_keyboard(pending),
    )


@router.message(CommandStart())
async def on_start(message: Message, state: FSMContext, bot: Bot, db: Storage) -> None:
    await state.clear()
    db.ensure_user(message.from_user.id, "teacher")
    # Свой список команд в меню «/» — только в чате преподавателя
    await bot.set_my_commands(TEACHER_COMMANDS,
                              scope=BotCommandScopeChat(chat_id=message.chat.id))
    await send_menu(message, db, message.from_user.id, message.from_user.username)


@router.callback_query(F.data == "t:menu")
async def on_menu(query: CallbackQuery, state: FSMContext, db: Storage) -> None:
    await state.clear()
    await send_menu(query.message, db, query.from_user.id, query.from_user.username)
    await query.answer()


@router.callback_query(F.data == "t:questions")
async def on_questions(query: CallbackQuery, questions: dict[str, Question]) -> None:
    await query.message.answer("Какой вопрос показать?", reply_markup=InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=q.title, callback_data=f"t:q:{q.id}")]
                         for q in questions.values()]
        + back_keyboard().inline_keyboard))
    await query.answer()


@router.callback_query(F.data.startswith("t:q:"))
async def on_rubric(query: CallbackQuery, questions: dict[str, Question]) -> None:
    q = questions.get(query.data.removeprefix("t:q:"))
    if q is None:
        await query.answer("Этого вопроса больше нет", show_alert=True)
        return
    await query.message.answer(render_rubric(q), reply_markup=back_keyboard())
    await query.answer()


async def _stats(message: Message, questions: dict[str, Question], db: Storage) -> None:
    await message.answer(render_stats(questions, db.question_summary()),
                         reply_markup=back_keyboard())


@router.message(Command("stats"))
async def on_stats_command(message: Message, questions: dict[str, Question], db: Storage) -> None:
    await _stats(message, questions, db)


@router.callback_query(F.data == "t:stats")
async def on_stats(query: CallbackQuery, questions: dict[str, Question], db: Storage) -> None:
    await _stats(query.message, questions, db)
    await query.answer()


async def _review(message: Message, db: Storage) -> None:
    # Разбор очереди — D3-3; пока показываем, сколько ответов ждёт
    pending = db.pending_reviews_count()
    text = ("Ответов на проверку нет." if not pending else
            f"Ответов ждут проверки: <b>{pending}</b>. Разбор очереди с кнопками "
            "«Согласен / Изменить балл / Комментарий» появится в следующей версии.")
    await message.answer(text, reply_markup=back_keyboard())


@router.message(Command("review"))
async def on_review_command(message: Message, db: Storage) -> None:
    await _review(message, db)


@router.callback_query(F.data == "t:review")
async def on_review(query: CallbackQuery, db: Storage) -> None:
    await _review(query.message, db)
    await query.answer()


@router.message(Command("questions"))
async def on_questions_as_student(
    message: Message, state: FSMContext, questions: dict[str, Question]
) -> None:
    await state.clear()
    await message.answer("Режим студента. Выбери вопрос (меню преподавателя — /start):",
                         reply_markup=questions_keyboard(questions))
