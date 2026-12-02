# Формирующее оценивание понимания учебного материала

Прототип интеллектуальной системы, которая оценивает развёрнутые ответы студентов по смыслу:
строит профиль понимания по критериям (полнота, корректность, логичность, глубина, применение),
находит пропущенные понятия и заблуждения и даёт подсказку, что доработать.

Интерфейс — Telegram-бот, языковая модель — DeepSeek API. План работ — в [ROADMAP.md](ROADMAP.md).

## Запуск

```bash
python -m venv .venv && source .venv/bin/activate
pip install torch --index-url https://download.pytorch.org/whl/cpu   # CPU-версия
pip install -e ".[dev,embeddings]"
cp .env.example .env               # заполнить DEEPSEEK_API_KEY, BOT_TOKEN, TEACHER_IDS
python scripts/check_deepseek.py   # проверить доступ к API
python -m bot.main                 # запустить бота
```

## Структура

```
core/      ядро: схемы, оценивание, LLM, эмбеддинги — не зависит от интерфейса
bot/       Telegram-бот (aiogram 3)
data/      вопросы (YAML) и датасет ответов
eval/      метрики, бейзлайны, калибровка
scripts/   служебные скрипты
storage/   SQLite
docs/      демо-сценарий, схемы, графики
```
