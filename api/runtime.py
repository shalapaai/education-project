"""Общее состояние приложения: вопросы, база, клиент LLM — в app.state.rt."""
import asyncio
import logging
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from openai import AsyncOpenAI, OpenAIError

from core.llm import AnswerError, LLMError
from core.models import Evaluation, Question
from core.pipeline import evaluate
from storage import Storage

log = logging.getLogger(__name__)

MAX_CONCURRENT = 4  # одновременных запросов к LLM — защищает бюджет и лимиты DeepSeek


@dataclass
class Runtime:
    """Всё, что нужно обработчикам: лежит в app.state.rt."""

    questions: dict[str, Question]
    db: Storage | None
    client: AsyncOpenAI | None
    token: str
    embeddings: bool = False
    semaphore: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(MAX_CONCURRENT))
    busy: set[str] = field(default_factory=set)  # студенты веба, чей ответ сейчас оценивается

    def question(self, question_id: str) -> Question:
        q = self.questions.get(question_id)
        if q is None:
            raise HTTPException(404, f"Вопрос {question_id!r} не найден")
        return q

    async def evaluate(self, q: Question, answer: str, course_lectures: bool = True) -> Evaluation:
        """Оценка через ядро; ошибки — в HTTP-коды.

        course_lectures — подмешать лекции преподавателя по теме (вопросы курса); у
        самопроверки материал — только её собственный, чужие лекции не нужны."""
        use = course_lectures and self.db is not None
        lectures = self.db.lecture_sources(q.topic) if use else ()
        async with self.semaphore:
            try:
                return await evaluate(q, answer, client=self.client,
                                      use_embeddings=self.embeddings, lectures=lectures)
            except AnswerError as err:
                raise HTTPException(422, str(err)) from err
            except (LLMError, OpenAIError) as err:
                log.warning("Оценка не удалась: %s", err)
                raise HTTPException(502, "Сервис оценки не ответил, попробуйте ещё раз "
                                         "через минуту") from err


def runtime(request: Request) -> Runtime:
    return request.app.state.rt


RuntimeDep = Annotated[Runtime, Depends(runtime)]

