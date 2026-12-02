"""Точка входа бота: python -m bot.main

Пока только /start — для проверки токена (D0-2). Логика студента появится в D1-5.
"""
import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import Message

from core.config import get_settings

dp = Dispatcher()


@dp.message(CommandStart())
async def on_start(message: Message) -> None:
    user = message.from_user
    role = "преподаватель" if get_settings().is_teacher(user.id, user.username) else "студент"
    await message.answer(
        "Привет! Я помогаю проверить понимание темы: задаю вопрос, а ты отвечаешь "
        "своими словами.\n"
        f"Твоя роль: {role}. Вопросы появятся совсем скоро."
    )


@dp.message()
async def on_other(message: Message) -> None:
    """Всё, что не поймали обработчики выше, — чтобы бот не молчал."""
    await message.answer("Пока я понимаю только команду /start — вопросы появятся совсем скоро.")


async def main() -> None:
    settings = get_settings()
    if settings.bot_token is None:
        raise SystemExit("BOT_TOKEN не задан в .env — получи токен у @BotFather (задача D0-2)")
    bot = Bot(settings.bot_token.get_secret_value())
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
