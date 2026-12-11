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
from storage import Account, CourseQuestionInfo, Storage

log = logging.getLogger(__name__)

MAX_CONCURRENT = 4  # одновременных запросов к LLM — защищает бюджет и лимиты DeepSeek


@dataclass
class Runtime:
    """Всё, что нужно обработчикам: лежит в app.state.rt."""

    base_questions: dict[str, Question]  # из data/questions/*.yaml
    db: Storage | None
    client: AsyncOpenAI | None
    token: str
    teacher_code: str = ""  # код приглашения преподавателя (D5-11); пусто — регистрации нет
    embeddings: bool = False
    semaphore: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(MAX_CONCURRENT))
    busy: set[str] = field(default_factory=set)  # пользователи веба, чей запрос сейчас идёт
    failed_logins: dict[str, list[float]] = field(default_factory=dict)  # логин → время ошибок

    def course_items(self, who: Account | None) -> list[CourseQuestionInfo]:
        """Опубликованные вопросы преподавателей, которые видит пользователь (D5-12).

        Студент — адресованные его группе и открытые всем; преподаватель — свои
        опубликованные (чужие курсы ему не показываем); без входа — только открытые всем."""
        if self.db is None:
            return []
        if who is not None and who.role == "teacher":
            return self.db.course_questions(owner_key=who.user_key, status="published")
        return self.db.visible_questions(who.group_id if who else None)

    def questions_for(self, who: Account | None) -> dict[str, Question]:
        """Вопросы из YAML (общий курс, видны всем) и вопросы курсов, доступные who."""
        return {**self.base_questions,
                **{i.question.id: i.question for i in self.course_items(who)}}

    @property
    def questions(self) -> dict[str, Question]:
        """Открытые всем: публичный API /questions и /evaluate."""
        return self.questions_for(None)

    def storage(self) -> Storage:
        """База для веба: без неё нельзя ни войти, ни сохранить попытку."""
        if self.db is None:
            raise HTTPException(503, "База недоступна — веб-интерфейс не может сохранять попытки")
        return self.db

    def question(self, question_id: str, who: Account | None = None) -> Question:
        """Вопрос, доступный who; чужой группе — 404, как будто его нет."""
        q = self.base_questions.get(question_id) or self.questions_for(who).get(question_id)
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

