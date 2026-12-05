"""Меню преподавателя (D3-2).

Роутер подключается раньше студенческого и пропускает только преподавателей
(TEACHER_IDS в .env). Всё, что здесь не обработано, уходит дальше — поэтому
преподаватель может пройти вопросы и как студент.
"""
import asyncio
import logging
from datetime import datetime
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart, Filter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.render import (
    render_question_stats,
    render_review,
    render_review_done,
    render_review_for_student,
    render_rubric,
    render_stats,
    render_teacher_menu,
)
from bot.student import questions_keyboard
from core.analytics import question_stats
from core.config import get_settings
from core.lectures import MAX_FILE_BYTES, LectureError, extract_text
from core.models import Question
from core.retrieval import chunk_material, warm_up
from core.visual import heatmap_png
from storage import Storage
from storage.export import attempts_csv, journal_csv

log = logging.getLogger(__name__)
router = Router(name="teacher")

STUDENT_COMMANDS = [
    BotCommand(command="start", description="Начать"),
    BotCommand(command="questions", description="Список вопросов"),
]
TEACHER_COMMANDS = [
    BotCommand(command="start", description="Меню преподавателя"),
    BotCommand(command="review", description="Ответы на проверку"),
    BotCommand(command="stats", description="Сводка по вопросам"),
    BotCommand(command="export", description="Оценки в CSV для журнала"),
    BotCommand(command="lectures", description="Загруженные лекции"),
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
        [button(text="📄 Лекции", callback_data="t:lectures")],
        [button(text="📤 Экспорт оценок (CSV)", callback_data="t:export")],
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
    summary = db.question_summary()
    buttons = [[InlineKeyboardButton(text=f"📊 {q.title}", callback_data=f"t:st:{q.id}")]
               for q in questions.values() if q.id in summary]
    await message.answer(
        render_stats(questions, summary)
        + ("\n\nПодробнее — кнопкой: пробелы, заблуждения, карта «студент × понятие»."
           if buttons else ""),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons + back_keyboard().inline_keyboard),
    )


@router.message(Command("stats"))
async def on_stats_command(message: Message, questions: dict[str, Question], db: Storage) -> None:
    await _stats(message, questions, db)


@router.callback_query(F.data == "t:stats")
async def on_stats(query: CallbackQuery, questions: dict[str, Question], db: Storage) -> None:
    await _stats(query.message, questions, db)
    await query.answer()


@router.callback_query(F.data.startswith("t:st:"))
async def on_question_stats(
    query: CallbackQuery, questions: dict[str, Question], db: Storage
) -> None:
    q = questions.get(query.data.removeprefix("t:st:"))
    st = question_stats(q, db.student_histories(q.id)) if q else None
    if st is None:
        await query.answer("По этому вопросу ещё нет ответов студентов", show_alert=True)
        return
    await query.answer()
    try:
        heatmap = await asyncio.to_thread(heatmap_png, q, st.matrix,
                                          f"{q.title}: кто что раскрыл (последняя попытка)")
        await query.message.answer_photo(BufferedInputFile(heatmap, f"{q.id}_heatmap.png"))
    except (TelegramAPIError, ValueError, OSError, RuntimeError):
        log.exception("Не удалось отправить тепловую карту по %s", q.id)
    await query.message.answer(render_question_stats(q, st), reply_markup=InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Ко всем вопросам",
                                               callback_data="t:stats")]]))


async def _export(message: Message, questions: dict[str, Question], db: Storage) -> None:
    titles = {q.id: q.title for q in questions.values()}
    journal = journal_csv(db, titles)
    if journal.count(b"\r\n") <= 1:  # только заголовок
        await message.answer("Пока нечего выгружать — студенты ещё не отвечали.",
                             reply_markup=back_keyboard())
        return
    stamp = datetime.now().strftime("%Y-%m-%d")
    await message.answer_document(
        BufferedInputFile(journal, f"journal_{stamp}.csv"),
        caption="📤 Журнал: итоговая оценка последней попытки по каждому вопросу "
                "(с учётом исправлений). Студенты — под псевдонимами, как в /review.")
    await message.answer_document(
        BufferedInputFile(attempts_csv(db, titles), f"attempts_{stamp}.csv"),
        caption="Все попытки подробно: балл системы, вердикт, итог проверки.",
        reply_markup=back_keyboard())


@router.message(Command("export"))
async def on_export_command(
    message: Message, questions: dict[str, Question], db: Storage
) -> None:
    await _export(message, questions, db)


@router.callback_query(F.data == "t:export")
async def on_export(query: CallbackQuery, questions: dict[str, Question], db: Storage) -> None:
    await query.answer()
    await _export(query.message, questions, db)


# --------------------------------------------------------------------------- лекции (D3-7)


class LectureUpload(StatesGroup):
    topic = State()  # текст извлечён, ждём выбор темы; в данных filename и text


def topics(questions: dict[str, Question]) -> list[str]:
    return sorted({q.topic for q in questions.values()})


async def _lectures(message: Message, db: Storage) -> None:
    items = db.lectures()
    lines = ["📄 <b>Лекции</b>", ""]
    if items:
        lines += [f"• {escape(i.filename)} — тема «{escape(i.topic)}», {i.chars:,} символов, "
                  f"{i.chunks} фрагментов".replace(",", " ") for i in items]
    else:
        lines.append("Пока ничего не загружено — оценка опирается на конспекты из вопросов.")
    lines += ["", ("Чтобы добавить лекцию, отправь в этот чат файл PDF, DOCX или TXT. "
                  "Бот будет опираться на неё при оценке ответов по теме и цитировать её "
                  "в подсказке «перечитай».")]
    buttons = [[InlineKeyboardButton(text=f"🗑 {i.filename[:40]}",
                                     callback_data=f"ld:{i.lecture_id}")] for i in items]
    await message.answer("\n".join(lines), reply_markup=InlineKeyboardMarkup(
        inline_keyboard=buttons + back_keyboard().inline_keyboard))


@router.message(Command("lectures"))
async def on_lectures_command(message: Message, state: FSMContext, db: Storage) -> None:
    await state.clear()
    await _lectures(message, db)


@router.callback_query(F.data == "t:lectures")
async def on_lectures(query: CallbackQuery, state: FSMContext, db: Storage) -> None:
    await state.clear()
    await _lectures(query.message, db)
    await query.answer()


@router.callback_query(F.data.startswith("ld:"))
async def on_lecture_delete(query: CallbackQuery, db: Storage) -> None:
    deleted = db.delete_lecture(int(query.data.removeprefix("ld:")))
    await query.answer("Лекция удалена" if deleted else "Её уже нет")
    await _lectures(query.message, db)


@router.message(F.document)
async def on_document(
    message: Message, state: FSMContext, bot: Bot, questions: dict[str, Question]
) -> None:
    doc = message.document
    name = doc.file_name or "лекция"
    if doc.file_size and doc.file_size > MAX_FILE_BYTES:
        await message.answer(f"Файл больше {MAX_FILE_BYTES // 1024 // 1024} МБ — раздели лекцию.")
        return
    status = await message.answer(f"⏳ Читаю «{escape(name)}»…")
    try:
        data = (await bot.download(doc)).read()
        text = await asyncio.to_thread(extract_text, name, data)
    except LectureError as e:
        await status.edit_text(f"❌ «{escape(name)}» не загружена. {escape(str(e))}")
        return
    except TelegramAPIError:
        log.exception("Не удалось скачать лекцию")
        await status.edit_text("❌ Не получилось скачать файл из Telegram — попробуй ещё раз.")
        return
    await state.set_state(LectureUpload.topic)
    await state.set_data({"filename": name, "text": text})
    buttons = [[InlineKeyboardButton(text=t, callback_data=f"lt:{i}")]
               for i, t in enumerate(topics(questions))]
    buttons.append([InlineKeyboardButton(text="Отмена", callback_data="lt:cancel")])
    await status.edit_text(
        f"📄 «{escape(name)}»: извлечено {len(text):,} символов.".replace(",", " ")
        + f"\n\n<blockquote>{escape(text[:300])}…</blockquote>\nК какой теме относится лекция?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


@router.callback_query(F.data.startswith("lt:"), LectureUpload.topic)
async def on_lecture_topic(
    query: CallbackQuery, state: FSMContext, db: Storage, questions: dict[str, Question]
) -> None:
    data = await state.get_data()
    await state.clear()
    await query.message.edit_reply_markup(reply_markup=None)
    choice = query.data.removeprefix("lt:")
    if choice == "cancel":
        await query.message.answer("Загрузка отменена.")
        await query.answer()
        return
    topic = topics(questions)[int(choice)]
    await query.answer()
    chunks = await asyncio.to_thread(chunk_material, data["text"])
    db.add_lecture(topic, data["filename"], data["text"], chunks,
                   db.ensure_user(query.from_user.id, "teacher"))
    try:  # эмбеддинги фрагментов считаем сейчас, а не на первом ответе студента
        await asyncio.to_thread(warm_up, chunks)
    except Exception:
        log.exception("Не удалось заранее посчитать фрагменты лекции")
    titles = ", ".join(f"«{escape(q.title)}»" for q in questions.values() if q.topic == topic)
    await query.message.answer(
        f"✅ Лекция «{escape(data['filename'])}» сохранена для темы «{escape(topic)}»: "
        f"{len(chunks)} фрагментов.\nТеперь при оценке ответов на вопросы {titles} бот "
        "опирается на неё и цитирует её в подсказке «перечитай».",
        reply_markup=back_keyboard())


@router.callback_query(F.data.startswith("lt:"))
async def on_lecture_topic_stale(query: CallbackQuery) -> None:
    await query.answer("Файл уже не в памяти — отправь его ещё раз", show_alert=True)


class ReviewInput(StatesGroup):
    comment = State()  # ждём комментарий студенту; в данных review_id и grade


def review_keyboard(review_id: int) -> InlineKeyboardMarkup:
    button = InlineKeyboardButton
    return InlineKeyboardMarkup(inline_keyboard=[
        [button(text="✅ Согласен", callback_data=f"rv:ok:{review_id}"),
         button(text="✏️ Изменить оценку", callback_data=f"rv:grade:{review_id}")],
        [button(text="💬 Комментарий", callback_data=f"rv:comment:{review_id}"),
         button(text="⏭ Пропустить", callback_data=f"rv:skip:{review_id}")],
        [button(text="⬅️ Меню преподавателя", callback_data="t:menu")],
    ])


def grade_keyboard(review_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=str(g), callback_data=f"rv:g:{review_id}:{g}")
         for g in range(1, 6)],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"rv:back:{review_id}")],
    ])


async def show_next_review(
    message: Message, db: Storage, questions: dict[str, Question], after_id: int = 0
) -> None:
    item = db.next_review(after_id)
    if item is None and after_id:  # пропустили всё до конца — начинаем сначала
        item = db.next_review()
    if item is None:
        await message.answer("✅ Очередь пуста — все ответы проверены.",
                             reply_markup=back_keyboard())
        return
    q = questions.get(item.question_id)
    if q is None:
        await message.answer(f"Вопрос {item.question_id} больше не загружен — ответ #"
                             f"{item.review_id} пропущен.", reply_markup=review_keyboard(
                                 item.review_id))
        return
    await message.answer(render_review(q, item), reply_markup=review_keyboard(item.review_id))


async def finish_review(
    message: Message, bot: Bot, db: Storage, questions: dict[str, Question],
    reviewer_id: int, review_id: int, grade: int | None, comment: str | None,
) -> None:
    """Закрыть заявку, сообщить студенту, показать следующий ответ."""
    status = "changed" if grade is not None else ("commented" if comment else "agreed")
    resolved = db.resolve_review(review_id, db.ensure_user(reviewer_id, "teacher"), status,
                                 new_grade5=grade, comment=comment)
    if resolved is None:
        await message.answer("Этот ответ уже проверен.")
    else:
        q = questions[resolved.question_id]
        if resolved.chat_id is not None:
            try:
                await bot.send_message(resolved.chat_id, render_review_for_student(resolved, q))
            except TelegramAPIError:  # студент заблокировал бота и т. п.
                log.warning("Не удалось отправить итог проверки #%d студенту", review_id)
        await message.answer(render_review_done(resolved, q))
    await show_next_review(message, db, questions)


@router.message(Command("review"))
async def on_review_command(
    message: Message, state: FSMContext, db: Storage, questions: dict[str, Question]
) -> None:
    await state.clear()
    await show_next_review(message, db, questions)


@router.callback_query(F.data == "t:review")
async def on_review(
    query: CallbackQuery, state: FSMContext, db: Storage, questions: dict[str, Question]
) -> None:
    await state.clear()
    await show_next_review(query.message, db, questions)
    await query.answer()


def _review_id(data: str) -> int:
    return int(data.split(":")[2])


@router.callback_query(F.data.startswith("rv:ok:"))
async def on_agree(
    query: CallbackQuery, state: FSMContext, bot: Bot, db: Storage,
    questions: dict[str, Question],
) -> None:
    await state.clear()
    await query.message.edit_reply_markup(reply_markup=None)
    await finish_review(query.message, bot, db, questions, query.from_user.id,
                        _review_id(query.data), grade=None, comment=None)
    await query.answer()


@router.callback_query(F.data.startswith("rv:skip:"))
async def on_skip(
    query: CallbackQuery, state: FSMContext, db: Storage, questions: dict[str, Question]
) -> None:
    await state.clear()
    await query.message.edit_reply_markup(reply_markup=None)
    await show_next_review(query.message, db, questions, after_id=_review_id(query.data))
    await query.answer()


@router.callback_query(F.data.startswith("rv:grade:"))
async def on_grade_menu(query: CallbackQuery) -> None:
    await query.message.edit_reply_markup(reply_markup=grade_keyboard(_review_id(query.data)))
    await query.answer("Какую оценку поставить?")


@router.callback_query(F.data.startswith("rv:back:"))
async def on_grade_back(query: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await query.message.edit_reply_markup(reply_markup=review_keyboard(_review_id(query.data)))
    await query.answer()


@router.callback_query(F.data.startswith("rv:g:"))
async def on_grade(query: CallbackQuery, state: FSMContext) -> None:
    _, _, review_id, grade = query.data.split(":")
    await state.set_state(ReviewInput.comment)
    await state.set_data({"review_id": int(review_id), "grade": int(grade)})
    await query.message.edit_reply_markup(reply_markup=None)
    await query.message.answer(
        f"Оценка <b>{grade}</b>. Напиши комментарий студенту — почему так — или отправь "
        "без комментария.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text="Без комментария", callback_data=f"rv:nocomment:{review_id}:{grade}")]]),
    )
    await query.answer()


@router.callback_query(F.data.startswith("rv:comment:"))
async def on_comment_menu(query: CallbackQuery, state: FSMContext) -> None:
    review_id = _review_id(query.data)
    await state.set_state(ReviewInput.comment)
    await state.set_data({"review_id": review_id, "grade": None})
    await query.message.edit_reply_markup(reply_markup=None)
    await query.message.answer(
        "Напиши комментарий студенту — оценка останется прежней.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text="⬅️ Отмена", callback_data=f"rv:cancel:{review_id}")]]),
    )
    await query.answer()


@router.callback_query(F.data.startswith("rv:cancel:"))
async def on_comment_cancel(
    query: CallbackQuery, state: FSMContext, db: Storage, questions: dict[str, Question]
) -> None:
    await state.clear()
    await query.message.edit_reply_markup(reply_markup=None)
    await show_next_review(query.message, db, questions)
    await query.answer()


@router.callback_query(F.data.startswith("rv:nocomment:"))
async def on_no_comment(
    query: CallbackQuery, state: FSMContext, bot: Bot, db: Storage,
    questions: dict[str, Question],
) -> None:
    _, _, review_id, grade = query.data.split(":")  # оценка в кнопке: не зависит от FSM
    await state.clear()
    await query.message.edit_reply_markup(reply_markup=None)
    await finish_review(query.message, bot, db, questions, query.from_user.id,
                        int(review_id), grade=int(grade), comment=None)
    await query.answer()


@router.message(ReviewInput.comment, F.text)
async def on_comment(
    message: Message, state: FSMContext, bot: Bot, db: Storage, questions: dict[str, Question]
) -> None:
    data = await state.get_data()
    await state.clear()
    await finish_review(message, bot, db, questions, message.from_user.id,
                        data["review_id"], grade=data["grade"], comment=message.text.strip())


@router.message(Command("questions"))
async def on_questions_as_student(
    message: Message, state: FSMContext, questions: dict[str, Question]
) -> None:
    await state.clear()
    await message.answer("Режим студента. Выбери вопрос (меню преподавателя — /start):",
                         reply_markup=questions_keyboard(questions))
