# Запуск бота без своего терминала (D5-2)

Три варианта, от простого к надёжному. Во всех секреты лежат в `.env` в корне проекта
(шаблон — `.env.example`). В образ и в git `.env` не попадает.

## Перед защитой: проверка сети

Сети вузов и площадок иногда режут Telegram или зарубежные API. За день до защиты и на
месте, в той сети, где будет демо:

```bash
python scripts/check_network.py
# в Docker:
docker compose run --rm bot python scripts/check_network.py
```

Скрипт ничего не тратит. Он вызывает `getMe` у Telegram, запрашивает список моделей и
баланс у DeepSeek и загружает модель эмбеддингов из локального кеша. Токены не печатает.

- ✅ у всех трёх: можно запускать.
- ❌ Telegram или DeepSeek: эта сеть не подходит. Раздайте интернет с телефона, а если
  не поможет, показывайте резервное видео (D5-5).
- ❌ эмбеддинги: бот работает, но оценивает только через LLM. Модель лучше скачать
  заранее: она подтягивается при первом запуске бота с интернетом.
- Баланс DeepSeek скрипт показывает. Пополните его заранее с запасом: каждая оценка
  ответа и каждый повтор после невалидного JSON — отдельный платный запрос.

## Вариант 1. Ноутбук на защите

```bash
source .venv/bin/activate
python -m bot.main
```

Это проще всего, но бот живёт, пока открыт терминал и не спит ноутбук. Отключите сон
на время демо.

## Вариант 2. Docker (ноутбук или VPS)

```bash
docker compose up -d --build          # бот в фоне, перезапускается сам
docker compose logs -f bot            # логи
docker compose --profile api up -d    # бот и веб: http://127.0.0.1:8000 (Swagger — /docs)
docker compose down                   # остановить (база остаётся в томе)
```

Что внутри:

- Образ весит около 2.6 ГБ, почти всё занимает torch (CPU-сборка, без CUDA).
- Модель эмбеддингов запечена в образ, поэтому доступ к Hugging Face на месте не нужен.
  Если в `.env` задана другая `EMBEDDING_MODEL`, пересоберите образ:
  `docker compose build --build-arg EMBEDDING_MODEL=<модель>`.
- База `bot.db` и секрет псевдонимов `bot.db.secret` лежат в томе `state`. Они
  переживают пересборку и перезапуск.
- Процесс работает не от root.
- API наружу не торчит: порт открыт только на `127.0.0.1`. Если открываете его
  наружу, задайте `API_TOKEN`.
- Нельзя одновременно запускать бота в Docker и `python -m bot.main` с тем же токеном.
  Telegram отдаёт обновления только одному получателю, второй упадёт с `Conflict`.

### Перенести базу с ноутбука в Docker

Попытки, проверки и загруженные лекции хранятся в `data/bot.db`. Перед копированием
остановите бота, чтобы WAL-журнал слился в базу:

```bash
docker compose create bot
docker compose cp data/bot.db bot:/app/state/bot.db
docker compose cp data/bot.db.secret bot:/app/state/bot.db.secret   # если нет PSEUDONYM_SECRET
docker compose up -d
```

Секрет должен переехать вместе с базой. Без него студенты станут «новыми»: их
псевдонимы не совпадут.

## Вариант 3. VPS без Docker (systemd)

```bash
sudo useradd --system --create-home bot
sudo git clone <репозиторий> /opt/education-project && cd /opt/education-project
sudo python3 -m venv .venv
sudo .venv/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu
sudo .venv/bin/pip install -e ".[embeddings]"
sudo cp .env.example .env && sudo nano .env               # ключи и токен
sudo chown -R bot:bot /opt/education-project
sudo cp deploy/formative-bot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now formative-bot
journalctl -u formative-bot -f
```

Пути и пользователь в юните — `/opt/education-project` и `bot`. Если ставите в другое
место, поправьте юнит.

## Резервная копия

Перед защитой сохраните базу и секрет: `data/bot.db` и `data/bot.db.secret`, или
содержимое тома:
`docker compose cp bot:/app/state ./state-backup`. В базе только псевдонимы, но ответы
студентов там есть, поэтому в публичный репозиторий её не кладите.

## Веб-интерфейс студента

`python -m api` (или профиль `api` в Docker) поднимает страницу на http://127.0.0.1:8000.
Она пишет попытки в ту же базу, что и бот, поэтому их видит преподаватель в боте.

- По умолчанию страница доступна только с этого компьютера. Чтобы студенты в той же
  сети открыли её с телефонов, задайте `API_HOST=0.0.0.0` и откройте адрес
  `http://<IP ноутбука>:8000`. В Docker для этого замените в `docker-compose.yml`
  `127.0.0.1:8000:8000` на `8000:8000`.
- Входа нет: студента определяет cookie браузера. Другой браузер или режим инкогнито —
  новый студент. Каждая оценка тратит баланс DeepSeek, поэтому надолго в интернет
  страницу без защиты не выставляйте.
