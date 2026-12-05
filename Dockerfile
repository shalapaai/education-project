# Образ бота и API (D5-2). Сборка: docker compose build
# torch — только CPU-сборка (иначе pip потянет CUDA на гигабайты); модель эмбеддингов
# запекается в образ, чтобы на защите не зависеть от доступа к Hugging Face.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/opt/hf-cache \
    HF_HUB_DISABLE_XET=1

WORKDIR /app

RUN pip install torch --index-url https://download.pytorch.org/whl/cpu

# Сначала только зависимости — слой кешируется, пока не меняется pyproject.toml
COPY pyproject.toml README.md ./
RUN python -c "import tomllib; p = tomllib.load(open('pyproject.toml', 'rb'))['project']; \
extra = p['optional-dependencies']; \
print('\n'.join(p['dependencies'] + extra['embeddings'] + extra['api']))" > /tmp/requirements.txt \
 && pip install -r /tmp/requirements.txt

ARG EMBEDDING_MODEL=cointegrated/rubert-tiny2
RUN python -c "from sentence_transformers import SentenceTransformer; \
SentenceTransformer('${EMBEDDING_MODEL}')"
# После загрузки модели — без сети к Hugging Face
ENV HF_HUB_OFFLINE=1

# Код ставится в режиме -e: core.config.ROOT = /app, вопросы читаются из /app/data/questions
COPY core ./core
COPY bot ./bot
COPY storage ./storage
COPY api ./api
COPY scripts ./scripts
COPY data/questions ./data/questions
RUN pip install --no-deps -e . \
 && useradd --create-home --uid 1000 app \
 && mkdir -p /app/state && chown app:app /app/state

USER app
# База и секрет псевдонимов — в томе, переживают пересборку
ENV DATABASE_PATH=/app/state/bot.db
VOLUME ["/app/state"]

CMD ["python", "-m", "bot.main"]
