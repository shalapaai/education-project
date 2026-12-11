"""Точка входа бота: python -m bot.main"""
import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from bot import student, teacher
from core.config import get_settings
from core.models import Question
from core.questions import load_questions
from storage import Storage, load_secret

log = logging.getLogger(__name__)


def build_dispatcher(questions: dict[str, Question], db: Storage) -> Dispatcher:
    # questions и db попадают в обработчики аргументами («storage» в aiogram занято FSM)
    dp = Dispatcher(questions=questions, db=db)

    @dp.update.outer_middleware()
    async def course_questions(handler, event, data):
        """Вопросы из YAML и опубликованные преподавателями в вебе (D5-11) — свежие на
        каждое обновление: веб и бот — разные процессы, а база общая.

        questions — все (поиск по id, статистика преподавателя); open_questions — меню
        студента: в Telegram группа неизвестна, поэтому только вопросы для всех (D5-12).
        Преподаватель в режиме студента проходит любой вопрос, в том числе адресованный
        группам."""
        data["questions"] = {**questions, **db.published_questions()}
        if student.is_teacher_user(data.get("event_from_user")):
            data["open_questions"] = data["questions"]
        else:
            data["open_questions"] = {**questions, **{i.question.id: i.question
                                                      for i in db.visible_questions(None)}}
        return await handler(event, data)

    dp.include_router(teacher.router)  # раньше студенческого: пропускает только преподавателей
    dp.include_router(student.router)
    return dp


async def main() -> None:
    settings = get_settings()
    if settings.bot_token is None:
        raise SystemExit("BOT_TOKEN не задан в .env — получи токен у @BotFather (задача D0-2)")
    questions = load_questions()
    log.info("Загружено вопросов: %d", len(questions))
    bot = Bot(
        settings.bot_token.get_secret_value(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    # Команды для всех; преподаватель получает свой список при /start (bot/teacher.py)
    await bot.set_my_commands(teacher.STUDENT_COMMANDS)
    try:  # прогрев: иначе первый ответ ждал бы загрузку модели эмбеддингов
        from core.embeddings import get_model

        await asyncio.to_thread(get_model)
    except Exception:  # noqa: BLE001 — без эмбеддингов бот всё равно работает
        log.warning("Модель эмбеддингов не загрузилась — оценка будет только через LLM")
    secret = settings.pseudonym_secret.get_secret_value() if settings.pseudonym_secret else None
    db = Storage(settings.database_path, load_secret(secret, settings.database_path))
    log.info("База: %s, ждут проверки: %d", settings.database_path, db.pending_reviews_count())
    try:
        await build_dispatcher(questions, db).start_polling(bot)
    finally:
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(main())
