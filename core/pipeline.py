"""Единая точка входа ядра: evaluate(question, answer) -> Evaluation.

Бот и будущий веб вызывают только её. Этапы:
1. Контекст из лекции для модели (RAG: короткий материал вопроса целиком, из загруженных
   лекций темы — ближайшие фрагменты).
2. LLM-оценка по рубрике (DeepSeek) и, параллельно, семантическое покрытие понятий
   по эмбеддингам (локально, в отдельном потоке — не блокирует бота).
3. Интегральная оценка S, вердикт, флаг ручной проверки.
4. Подсказка «перечитай»: фрагменты лекции по пропущенным и неверным понятиям.
"""
import asyncio
import logging
from collections.abc import Sequence

from openai import AsyncOpenAI

from core.llm import assess
from core.models import ConceptMatch, Evaluation, LectureSource, Question
from core.retrieval import reread_hints, select_context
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
    lectures: Sequence[LectureSource] = (),
) -> Evaluation:
    """AnswerError — ответ нельзя оценивать; LLMError — модель не справилась.

    lectures — загруженные лекции темы вопроса (D3-8); интерфейс берёт их из хранилища."""
    material = await asyncio.to_thread(
        select_context, question, answer, use_embeddings, lectures)
    llm_call = assess(question, answer, client=client, material=material)
    if use_embeddings:
        llm, (c_emb, matches) = await asyncio.gather(llm_call, _coverage(question, answer))
    else:
        llm, c_emb, matches = await llm_call, None, []
    evaluation = build_evaluation(question, answer, llm, c_emb=c_emb, concept_matches=matches)
    try:
        evaluation.reread = await asyncio.to_thread(
            reread_hints, question, llm, use_embeddings, lectures)
    except Exception:
        log.exception("Не удалось подобрать фрагменты лекции")  # подсказка — не главное
    return evaluation
