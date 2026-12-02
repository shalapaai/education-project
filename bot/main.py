"""Точка входа бота: python -m bot.main"""
import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from bot import student
from core.config import get_settings
from core.models import Question
from core.questions import load_questions

log = logging.getLogger(__name__)


def build_dispatcher(questions: dict[str, Question]) -> Dispatcher:
    dp = Dispatcher(questions=questions)  # questions попадает в обработчики аргументом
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
    await bot.set_my_commands([
        BotCommand(command="start", description="Начать"),
        BotCommand(command="questions", description="Список вопросов"),
    ])
    try:  # прогрев: иначе первый ответ ждал бы загрузку модели эмбеддингов
        from core.embeddings import get_model

        await asyncio.to_thread(get_model)
    except Exception:  # noqa: BLE001 — без эмбеддингов бот всё равно работает
        log.warning("Модель эмбеддингов не загрузилась — оценка будет только через LLM")
    await build_dispatcher(questions).start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(main())
