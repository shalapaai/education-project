"""Схемы данных ядра (контракт — ROADMAP.md, раздел 5).

- Question и его части — вопрос с рубрикой, читается из data/questions/*.yaml.
- LLMAssessment — сырой ответ языковой модели (JSON), проверяется до использования.
- Evaluation — итог пайплайна: ответ LLM + досчитанные балл, вердикт и флаг проверки.
"""
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

# --------------------------------------------------------------------------- общее

BloomLevel = Literal["запоминание", "понимание", "применение", "анализ", "оценка", "создание"]
BLOOM_ORDER: tuple[str, ...] = (
    "запоминание", "понимание", "применение", "анализ", "оценка", "создание",
)

Unit = Annotated[float, Field(ge=0.0, le=1.0)]  # доля от 0 до 1
Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]  # латинский id: hash_fn, always_o1
NEW_MISCONCEPTION = "new"  # id заблуждения, которого нет в базе вопроса


class _Strict(BaseModel):
    """Лишние поля — ошибка: опечатка в YAML не должна молча теряться."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# --------------------------------------------------------------------------- вопрос


class Concept(_Strict):
    id: Slug
    name: str = Field(min_length=1)
    description: str = ""

    @property
    def text(self) -> str:
        """«Название: описание» — так понятие сравнивается с текстом по смыслу."""
        return f"{self.name}: {self.description}" if self.description else self.name


class Relation(_Strict):
    """Связь между понятиями. В YAML пишется списком: [source, подпись, target]."""

    source: str
    label: str = Field(min_length=1)
    target: str

    @model_validator(mode="before")
    @classmethod
    def _from_list(cls, data: Any) -> Any:
        if isinstance(data, (list, tuple)):
            if len(data) != 3:
                raise ValueError("связь — это список из трёх элементов: [source, подпись, target]")
            return {"source": data[0], "label": data[1], "target": data[2]}
        return data


class Misconception(_Strict):
    id: Slug
    text: str = Field(min_length=1)
    severity: Unit


class Weights(_Strict):
    """Веса формулы S = αC + βR + γL + δD + εA − ζM."""

    alpha: float = Field(default=0.30, ge=0)  # C — полнота
    beta: float = Field(default=0.25, ge=0)  # R — корректность
    gamma: float = Field(default=0.15, ge=0)  # L — логичность
    delta: float = Field(default=0.15, ge=0)  # D — глубина
    epsilon: float = Field(default=0.15, ge=0)  # A — применение
    zeta: float = Field(default=0.20, ge=0)  # M — штраф за заблуждения


class Question(_Strict):
    id: Slug
    title: str = Field(min_length=1, max_length=40)  # короткое название для кнопки в боте
    topic: str = Field(min_length=1)
    question: str = Field(min_length=1)
    # что должно быть в ответе — пункты задания, которые видит студент (и оценщик)
    requirements: list[str] = []
    bloom_target: BloomLevel
    material: str = Field(min_length=1)
    reference_answer: str = Field(min_length=1)
    concepts: list[Concept] = Field(min_length=1)
    relations: list[Relation] = []
    misconceptions: list[Misconception] = []
    weights: Weights = Weights()

    @model_validator(mode="after")
    def _check_references(self) -> "Question":
        ids = [c.id for c in self.concepts]
        if dup := {i for i in ids if ids.count(i) > 1}:
            raise ValueError(f"повторяются id понятий: {sorted(dup)}")
        known = set(ids)
        for n, r in enumerate(self.relations):
            unknown = {r.source, r.target} - known
            if unknown:
                raise ValueError(f"связь #{n} ссылается на неизвестные понятия: {sorted(unknown)}")
        m_ids = [m.id for m in self.misconceptions]
        if dup := {i for i in m_ids if m_ids.count(i) > 1}:
            raise ValueError(f"повторяются id заблуждений: {sorted(dup)}")
        if NEW_MISCONCEPTION in m_ids:
            raise ValueError(f"id «{NEW_MISCONCEPTION}» зарезервирован для новых заблуждений")
        return self

    @property
    def requires_application(self) -> bool:
        """Нужен ли критерий A: вопрос на уровне «применение» или выше."""
        return BLOOM_ORDER.index(self.bloom_target) >= BLOOM_ORDER.index("применение")

    def concept(self, concept_id: str) -> Concept:
        return next(c for c in self.concepts if c.id == concept_id)

    def misconception(self, misconception_id: str) -> Misconception | None:
        return next((m for m in self.misconceptions if m.id == misconception_id), None)


# --------------------------------------------------------------------------- ответ LLM

class _FromLLM(BaseModel):
    """Ответ модели: лишний ключ — не ошибка (на прогоне D4-1 модель добавляла «note»
    в понятия, и это стоило повторного запроса). Ошибка — неверные значения."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


ConceptStatus = Literal["covered", "partial", "missing", "wrong"]
RelationStatus = Literal["correct", "missing", "wrong"]


class ConceptAssessment(_FromLLM):
    id: str
    status: ConceptStatus
    evidence: str = ""  # цитата из ответа студента


class RelationAssessment(_FromLLM):
    index: int = Field(ge=0)  # номер связи в Question.relations
    status: RelationStatus


class Criteria(_FromLLM):
    """Критерии из статьи, каждый от 0 до 1."""

    C: Unit  # полнота
    R: Unit  # корректность
    L: Unit  # логичность
    D: Unit  # глубина
    A: Unit  # применение


class FoundMisconception(_FromLLM):
    id: str  # id из базы вопроса или "new"
    quote: str = Field(min_length=1)  # цитата из ответа студента
    explanation: str = Field(min_length=1)


class LLMAssessment(_Strict):
    """Ответ языковой модели.

    Сверка с вопросом (id понятий, номера связей, id заблуждений) включается, если
    передать вопрос в контексте: LLMAssessment.model_validate(data, context={"question": q}).
    Ошибка сверки — повод повторить запрос к модели.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)  # лишние поля LLM — не беда

    concepts: list[ConceptAssessment]
    relations: list[RelationAssessment] = []
    criteria: Criteria
    misconceptions: list[FoundMisconception] = []
    bloom_level: BloomLevel
    feedback_student: str = Field(min_length=1)
    hint_question: str = ""
    note_teacher: str = ""
    confidence: Unit

    @field_validator("bloom_level", mode="before")
    @classmethod
    def _lower(cls, v: Any) -> Any:
        return v.strip().lower() if isinstance(v, str) else v

    @model_validator(mode="after")
    def _check_against_question(self, info: ValidationInfo) -> "LLMAssessment":
        q: Question | None = (info.context or {}).get("question")
        if q is None:
            return self
        known = {c.id for c in q.concepts}
        if unknown := {c.id for c in self.concepts} - known:
            raise ValueError(f"неизвестные id понятий: {sorted(unknown)}")
        if bad := [r.index for r in self.relations if r.index >= len(q.relations)]:
            raise ValueError(f"нет связей с номерами {bad}, всего связей {len(q.relations)}")
        allowed = {m.id for m in q.misconceptions} | {NEW_MISCONCEPTION}
        if unknown := {m.id for m in self.misconceptions} - allowed:
            raise ValueError(f"неизвестные id заблуждений: {sorted(unknown)}")
        return self

    def concept_status(self, concept_id: str) -> ConceptStatus:
        """Понятие, о котором модель промолчала, считаем пропущенным."""
        return next((c.status for c in self.concepts if c.id == concept_id), "missing")


# --------------------------------------------------------------------------- итог

Verdict = Literal["полный", "частичный", "ошибочный"]


class ConceptMatch(BaseModel):
    """Семантическое сопоставление понятия с ответом по эмбеддингам (D2-2)."""

    concept_id: str
    similarity: float  # max косинусная близость понятия с фрагментами ответа
    evidence: str  # фрагмент ответа, на котором достигнут максимум
    covered: bool  # similarity ≥ порога


class LectureHint(BaseModel):
    """Фрагмент лекции, который стоит перечитать, и понятия, к которым он относится (D2-3)."""

    concept_ids: list[str]
    text: str
    source: str = ""  # имя загруженной лекции (D3-8); пусто — фрагмент из YAML вопроса


class LectureSource(BaseModel):
    """Загруженная преподавателем лекция, уже нарезанная на фрагменты (D3-7, D3-8)."""

    title: str  # имя файла — его видит студент в подсказке «перечитай»
    chunks: list[str]


class Evaluation(BaseModel):
    """Итог оценки одного ответа — то, что видят студент, преподаватель и хранилище."""

    question_id: str
    answer: str
    llm: LLMAssessment
    # Покрытие по эмбеддингам (D2-2) без понятий, которые LLM признала неверными
    c_emb: float | None = Field(default=None, ge=0, le=1)
    concept_matches: list[ConceptMatch] = []  # по каждому понятию: близость и фрагмент
    criteria: Criteria  # итоговые критерии; C — гибрид C_emb и C_llm (D2-4)
    penalty_m: Unit  # M — сумма severity найденных заблуждений, не больше 1
    score: float = Field(ge=0, le=100)  # S в шкале 0–100
    grade5: int = Field(ge=1, le=5)
    verdict: Verdict
    needs_review: bool = False
    review_reasons: list[str] = []
    reread: list[LectureHint] = []  # что перечитать в лекции по пробелам ответа
