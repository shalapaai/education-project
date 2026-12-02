"""Единая точка входа ядра: evaluate(question, answer) -> Evaluation.

Бот и будущий веб вызывают только её. Этапы (эмбеддинги, RAG) добавляются сюда.
"""
from openai import AsyncOpenAI

from core.llm import assess
from core.models import Evaluation, Question
from core.scoring import build_evaluation


async def evaluate(
    question: Question, answer: str, client: AsyncOpenAI | None = None
) -> Evaluation:
    """AnswerError — ответ нельзя оценивать; LLMError — модель не справилась."""
    llm = await assess(question, answer, client=client)
    return build_evaluation(question, answer, llm)
