"""Единая точка входа ядра: evaluate(question, answer) -> Evaluation.

Бот и будущий веб вызывают только её. Этапы:
1. LLM-оценка по рубрике (DeepSeek) и, параллельно, семантическое покрытие понятий
   по эмбеддингам (локально, в отдельном потоке — не блокирует бота);
2. интегральная оценка S, вердикт и флаг ручной проверки.
"""
import asyncio
import logging

from openai import AsyncOpenAI

from core.llm import assess
from core.models import ConceptMatch, Evaluation, Question
from core.scoring import build_evaluation

log = logging.getLogger(__name__)


async def _coverage(question: Question, answer: str) -> tuple[float | None, list[ConceptMatch]]:
    """Сбой эмбеддингов не должен ронять оценку: тогда работаем только на LLM."""
    try:
        # Импорт здесь: без torch/numpy бот всё равно работает, просто без эмбеддингов
        from core.embeddings import concept_coverage

        return await asyncio.to_thread(concept_coverage, question, answer)
    except Exception:
        log.exception("Эмбеддинги недоступны, оцениваю без них")
        return None, []


async def evaluate(
    question: Question,
    answer: str,
    client: AsyncOpenAI | None = None,
    use_embeddings: bool = True,
) -> Evaluation:
    """AnswerError — ответ нельзя оценивать; LLMError — модель не справилась."""
    if use_embeddings:
        llm, (c_emb, matches) = await asyncio.gather(
            assess(question, answer, client=client), _coverage(question, answer)
        )
    else:
        llm, c_emb, matches = await assess(question, answer, client=client), None, []
    return build_evaluation(question, answer, llm, c_emb=c_emb, concept_matches=matches)
