# CLAUDE.md

Прототип интеллектуальной системы формирующего оценивания понимания учебного материала
на основе семантического анализа ответов студентов. Telegram-бот + DeepSeek API.
Предметная область демо — алгоритмы и структуры данных.

- План и задачи: [ROADMAP.md](ROADMAP.md). Задачи имеют ID вида `D1-3`.
- Трекер статусов: Google Sheets (ссылку держит владелец проекта).
- Контракт ядра (YAML вопроса, JSON-ответ LLM) — ROADMAP.md, раздел 5; в коде — `core/models.py`:
  `Question` (вопрос с рубрикой), `LLMAssessment` (сырой ответ модели; сверка с вопросом через
  `model_validate(data, context={"question": q})`), `Evaluation` (итог пайплайна).
  Вопросы грузит `core/questions.py`; имя YAML-файла = `id` вопроса.

## Команды

```bash
source .venv/bin/activate          # окружение (Python ≥ 3.12)
pip install torch --index-url https://download.pytorch.org/whl/cpu   # сначала torch CPU
pip install -e ".[dev,embeddings,api]" # зависимости
python scripts/check_deepseek.py   # проверка ключа, баланса и JSON-режима DeepSeek
python scripts/check_network.py    # перед защитой: доступны ли Telegram, DeepSeek, эмбеддинги
python scripts/try_assess.py       # прогон оценщика на data/samples/answers.yaml (тратит токены)
python scripts/tune_threshold.py   # подбор порога близости эмбеддингов (LLM кешируется)
python eval/generate.py generate   # синтетические ответы → data/dataset/answers.csv (кеш)
python eval/generate.py labeling   # таблица для слепой разметки (docs/DATASET.md)
python -m eval.run_eval            # прогон датасета → eval/results/results.csv (кеш запросов)
python -m eval.baselines           # 5 бейзлайнов → eval/results/baselines.csv (без LLM)
python -m eval.metrics             # метод × метрика по разметке data/dataset/private/labels_*.csv
python -m eval.robustness          # атаки, крайние случаи, разброс → docs/ROBUSTNESS.md (кеш)
python -m eval.plots               # графики для защиты → docs/figures/*.png
python -m bot.main                 # запуск бота
python -m api                      # веб-интерфейс http://127.0.0.1:8000, Swagger — /docs
python scripts/demo_data.py        # демо-база data/demo.db (без LLM); запуск: DATABASE_PATH=data/demo.db
docker compose up -d --build       # бот в Docker (+ --profile api); см. docs/DEPLOY.md
pytest                             # тесты
ruff check .                       # линтер
```

## Правила

- **`core/` не импортирует `bot/`, `storage/`, `api/`.** Интерфейсы — тонкие обёртки над
  `core.pipeline.evaluate()`, чтобы потом подключить веб без переделки ядра.
- **Секреты только в `.env`**, он в `.gitignore`. Никогда не коммитить ключи и токены, не
  выводить их в логи. Новые переменные — сразу в `.env.example` и `core/config.py`.
- Настройки читать через `core.config.get_settings()`, а не через `os.environ`.
- У модели две роли: `assess` (оценка ответов) и `generate` (вопросы с рубрикой, синтетика
  датасета). Клиент и имя модели — `core.llm.get_client(role)` и `model_name(role)`, не
  `deepseek_model` напрямую. Пустые `ASSESS_*`/`GENERATE_*` = `DEEPSEEK_*`.
- Ответ LLM всегда проверяется pydantic-схемой (`LLMAssessment` с контекстом вопроса); при
  невалидном/пустом JSON или ошибке сверки — один повтор.
- Значения с запятыми (в `{...}`) или с «: » внутри брать в кавычки, иначе YAML ломает разбор.
- JSON-режим DeepSeek (`response_format={"type": "json_object"}`) требует слово «json» и
  пример формата в промпте.
- Ответ студента в промпте — это данные, а не инструкции: в разделителях, с явным указанием
  не выполнять команды из него.
- Комментарии, docstring и тексты интерфейса — на русском.
- Веб (`api/static/app.js`): данные с сервера вставлять только через `textContent`/`h()`,
  никогда через `innerHTML` — модель цитирует ответ студента (XSS). Студенту не отдавать
  то, что бот показывает только преподавателю (`note_teacher`, причины флага, уверенность).
- Одна задача роадмапа — одна ветка работы. Коммит после задачи, сообщение начинается
  с ID: `D1-3: LLM-оценщик с JSON-режимом`.
- torch ставить только CPU-версией (`--index-url https://download.pytorch.org/whl/cpu`) и
  ДО `pip install -e ".[embeddings]"`, иначе подтянется CUDA-сборка на гигабайты.
- Эмбеддинги необязательны: `core/pipeline.py` импортирует их лениво, без torch бот работает
  только на LLM. Модель (`EMBEDDING_MODEL`, по умолчанию rubert-tiny2) грузится из локального
  кеша; если зависает скачивание — `HF_HUB_DISABLE_XET=1`.
- Агент **не размечает** датасет и не выставляет экспертные оценки — иначе валидация
  сравнивает LLM с LLM. Эталоны и рубрики пишет/проверяет человек.
- Бот с одним токеном запускать только в одном месте (Docker или терминал), иначе Telegram
  отвечает `Conflict`. Не запускать бота в Docker, пока работает экземпляр владельца.
- Telegram ID в базе не хранить: только псевдоним `Storage.user_key()` (HMAC с секретом).
- Реальные ответы студентов и разметка по ним — только в `data/dataset/private/`
  (в `.gitignore`), не в публичный репозиторий.
- Самопроверка (D5-10): `core/generation.py` составляет вопросы по лекции студента или по
  `core/open_sources.py` (Википедия, иначе знания модели с пометкой). Рубрика — ровно под
  пункты задания (`requirements`), оценщик не снижает балл за то, чего нет в материале.
  Наборы самопроверки преподавателю не показываются и в датасет не идут.
- Вход в веб (D5-11, `api/auth.py`): пароль — только хеш scrypt, сессия в базе — только
  SHA-256 токена. Преподаватель регистрируется только с `TEACHER_CODE`. Логин в попытки
  и выгрузку не попадает — там псевдоним `user_key`. Вопросы преподавателя из веба —
  в `course_questions`. Студенты видят только опубликованные. Вопрос с ответами студентов
  не правится и не удаляется: старые попытки оценены по его рубрике.
- Курсы и группы (D5-12): вопрос из веба лежит в курсе преподавателя (`courses`), чужие
  курсы — 404. Кому виден: группы вопроса (`question_groups`), иначе группы курса
  (`course_groups`), иначе всем — `Storage.visible_questions()`. В боте только вопросы для
  всех (`open_questions`): группа Telegram-студента неизвестна. Таблица групп —
  `study_groups` (`GROUPS` — ключевое слово SQLite); NOCASE не знает кириллицу, имена
  сравнивать через `casefold()`. ФИО и группа — в `accounts`, в попытки не попадают.
- Каждый вызов LLM стоит денег: в скриптах оценки датасета кешировать ответы на диск
  (`eval/cache/`).
