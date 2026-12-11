"""D2-8: датасет ответов для валидации.

Две команды:

  python eval/generate.py generate   — по 8 синтетических ответов разных типов на каждый
                                       вопрос (DeepSeek) → data/dataset/answers.csv
  python eval/generate.py labeling   — таблица для слепой разметки экспертом →
                                       data/dataset/private/labeling.csv

Синтетические ответы — заготовка, а не эталон: их пишет та же модель, что потом
оценивает, поэтому нужны и настоящие ответы одногруппников
(data/dataset/private/students.csv, см. docs/DATASET.md). Оценок агент не ставит:
колонка kind — это задуманный при генерации тип, а не экспертная разметка, и в таблицу
для разметки она не попадает.

Ответы модели кешируются в eval/cache/generate/: повторный запуск не тратит токены.
Существующие строки answers.csv не перезаписываются — дописываются только недостающие.
"""
import argparse
import asyncio
import csv
import hashlib
import json
import logging
import random
import sys
from pathlib import Path
from typing import Literal

from openai import AsyncOpenAI
from pydantic import BaseModel, Field, ValidationError, model_validator

from core.config import ROOT
from core.llm import get_client, model_name
from core.models import Question
from core.questions import load_questions

log = logging.getLogger(__name__)

DATASET = ROOT / "data" / "dataset"
ANSWERS_CSV = DATASET / "answers.csv"
PRIVATE = DATASET / "private"  # реальные ответы студентов — в .gitignore
STUDENTS_CSV = PRIVATE / "students.csv"
LABELING_CSV = PRIVATE / "labeling.csv"
CACHE = ROOT / "eval" / "cache" / "generate"

ANSWER_FIELDS = ["answer_id", "question_id", "source", "kind", "intended_misconception", "text"]
STUDENT_FIELDS = ["answer_id", "question_id", "text"]
LABEL_FIELDS = ["label_id", "question_id", "question", "text",
                "score_0_10", "misconceptions", "comment"]

Kind = Literal["full", "partial", "misconception", "water", "off_topic",
               "short_correct", "paraphrase", "relation_error"]
KINDS: dict[str, str] = {
    "full": "полный верный ответ своими словами (не копия эталона), раскрыты все понятия",
    "partial": "верный, но неполный: раскрыта примерно половина понятий, остальное пропущено",
    "misconception": "в целом по теме, но содержит ОДНО заблуждение из списка рубрики — "
                     "студент искренне в него верит; укажи его id в misconception_id",
    "water": "«вода»: много терминов из темы и общих фраз, но причины и связи не объяснены",
    "off_topic": "ответ на другой вопрос из той же области (студент перепутал тему)",
    "short_correct": "очень короткий (1–2 предложения), но верный по сути",
    "paraphrase": "верный, но почти без терминов из лекции: через бытовые аналогии и "
                  "собственные слова",
    "relation_error": "понятия названы правильно, но связь между ними неверная: перепутаны "
                      "причина и следствие или что от чего зависит",
}

GENERATE_PROMPT = """Ты помогаешь собрать датасет для проверки системы оценивания ответов
студентов. Напиши 8 ответов студентов на вопрос ниже — по одному каждого типа:

{kinds}

Требования:
- Пиши как студент 1–2 курса: живой разговорный язык, разная длина (от 1 до 8
  предложений), иногда неточные формулировки и мелкие опечатки. Не копируй эталон и
  лекцию дословно.
- Ответы должны отличаться друг от друга по стилю — как будто их писали разные люди.
- Для типа misconception поле misconception_id — id заблуждения из списка; для
  остальных типов — пустая строка.

Верни только json такого вида:
{{"answers": [{{"kind": "full", "misconception_id": "", "text": "..."}}, ...]}}

Вопрос: {question}

Лекция:
{material}

Эталонный ответ:
{reference}

Ключевые понятия: {concepts}

Заблуждения (id — текст):
{misconceptions}
"""


class GeneratedAnswer(BaseModel):
    kind: Kind
    misconception_id: str = ""
    text: str = Field(min_length=10)


class GeneratedSet(BaseModel):
    answers: list[GeneratedAnswer]

    @model_validator(mode="after")
    def _one_of_each(self) -> "GeneratedSet":
        kinds = [a.kind for a in self.answers]
        if sorted(kinds) != sorted(KINDS):
            raise ValueError(f"нужно ровно по одному ответу каждого типа, получено {kinds}")
        return self


def build_prompt(q: Question) -> str:
    return GENERATE_PROMPT.format(
        kinds="\n".join(f"- {k}: {d}" for k, d in KINDS.items()),
        question=q.question.strip(),
        material=q.material.strip(),
        reference=q.reference_answer.strip(),
        concepts="; ".join(c.name for c in q.concepts),
        misconceptions="\n".join(f"{m.id} — {m.text}" for m in q.misconceptions) or "(нет)",
    )


def check_misconceptions(q: Question, generated: GeneratedSet) -> None:
    known = {m.id for m in q.misconceptions}
    for a in generated.answers:
        if a.kind == "misconception" and a.misconception_id not in known:
            raise ValueError(f"misconception_id «{a.misconception_id}» нет в рубрике")
        if a.kind != "misconception":
            a.misconception_id = ""


async def generate_for(
    q: Question, client: AsyncOpenAI | None = None, temperature: float = 1.0
) -> GeneratedSet:
    """8 ответов на вопрос; с кешем на диске и одним повтором при невалидном json."""
    prompt = build_prompt(q)
    model = model_name("generate")
    key = hashlib.sha256(f"{prompt}\0{model}\0{temperature}".encode()).hexdigest()[:24]
    path = CACHE / f"{q.id}-{key}.json"
    if path.exists():
        return GeneratedSet.model_validate_json(path.read_text(encoding="utf-8"))

    client = client or get_client("generate")
    messages = [{"role": "user", "content": prompt}]
    error = ""
    for attempt in (1, 2):
        resp = await client.chat.completions.create(
            model=model, messages=messages, temperature=temperature, max_tokens=4000,
            response_format={"type": "json_object"},
        )
        content = resp.choices[0].message.content or ""
        try:
            result = GeneratedSet.model_validate(json.loads(content))
            check_misconceptions(q, result)
        except (ValueError, ValidationError) as e:  # JSONDecodeError — подкласс ValueError
            error = str(e)[:500]
            log.warning("%s, попытка %d: невалидный ответ: %s", q.id, attempt, error)
            messages += [{"role": "assistant", "content": content or "(пусто)"},
                         {"role": "user", "content": f"Ошибка: {error}\nИсправь и верни json."}]
            continue
        CACHE.mkdir(parents=True, exist_ok=True)
        path.write_text(result.model_dump_json(indent=1), encoding="utf-8")
        return result
    raise RuntimeError(f"{q.id}: модель не вернула валидный набор ответов: {error}")


# --------------------------------------------------------------------------- CSV


def _rel(path: Path) -> Path:
    """Путь для сообщений: относительно корня проекта, если получится."""
    return path.relative_to(ROOT) if path.is_relative_to(ROOT) else path


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def merge_rows(
    existing: list[dict[str, str]], q: Question, generated: GeneratedSet
) -> list[dict[str, str]]:
    """Дописать недостающие ответы; уже лежащие в CSV строки не трогаем."""
    have = {r["answer_id"] for r in existing}
    new = [
        {"answer_id": f"{q.id}-{a.kind}", "question_id": q.id, "source": "synthetic",
         "kind": a.kind, "intended_misconception": a.misconception_id, "text": a.text.strip()}
        for a in generated.answers
        if f"{q.id}-{a.kind}" not in have
    ]
    return existing + new


def blind_id(answer_id: str) -> str:
    """Непрозрачный id для разметки: answer_id выдаёт тип ответа («…-partial»).
    В D4 разметку сопоставляют с ответами, считая blind_id от answer_id."""
    return hashlib.sha256(answer_id.encode()).hexdigest()[:8]


def labeling_rows(
    answers: list[dict[str, str]], students: list[dict[str, str]],
    questions: dict[str, Question], seed: int = 42,
) -> list[dict[str, str]]:
    """Слепая разметка: без типа ответа и источника, в случайном порядке."""
    rows = [
        {"label_id": blind_id(r["answer_id"]), "question_id": r["question_id"],
         "question": questions[r["question_id"]].question.strip(), "text": r["text"],
         "score_0_10": "", "misconceptions": "", "comment": ""}
        for r in [*answers, *students]
    ]
    random.Random(seed).shuffle(rows)
    return rows


# --------------------------------------------------------------------------- команды


async def cmd_generate(only: list[str]) -> None:
    questions = load_questions()
    picked = [questions[i] for i in only] if only else list(questions.values())
    sets = await asyncio.gather(*(generate_for(q) for q in picked))
    rows = read_csv(ANSWERS_CSV)
    before = len(rows)
    for q, generated in zip(picked, sets, strict=True):
        rows = merge_rows(rows, q, generated)
    rows.sort(key=lambda r: (r["question_id"], list(KINDS).index(r["kind"])))
    write_csv(ANSWERS_CSV, ANSWER_FIELDS, rows)
    print(f"{_rel(ANSWERS_CSV)}: было {before}, стало {len(rows)} ответов")


def cmd_labeling() -> None:
    if LABELING_CSV.exists():  # не затираем чужую работу
        sys.exit(f"{_rel(LABELING_CSV)} уже есть — в нём может быть разметка. "
                 "Переименуй или удали файл и запусти снова.")
    questions = load_questions()
    answers, students = read_csv(ANSWERS_CSV), read_csv(STUDENTS_CSV)
    if unknown := {r["question_id"] for r in students} - set(questions):
        sys.exit(f"В {STUDENTS_CSV.name} неизвестные question_id: {sorted(unknown)}")
    if not STUDENTS_CSV.exists():
        write_csv(STUDENTS_CSV, STUDENT_FIELDS, [])  # пустой шаблон для ответов одногруппников
    rows = labeling_rows(answers, students, questions)
    write_csv(LABELING_CSV, LABEL_FIELDS, rows)
    print(f"{_rel(LABELING_CSV)}: {len(rows)} ответов "
          f"({len(answers)} синтетических, {len(students)} от студентов)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    gen = sub.add_parser("generate", help="синтетические ответы → answers.csv")
    gen.add_argument("question_ids", nargs="*", help="по умолчанию — все вопросы")
    sub.add_parser("labeling", help="таблица для слепой разметки")
    args = parser.parse_args()
    if args.cmd == "generate":
        asyncio.run(cmd_generate(args.question_ids))
    else:
        cmd_labeling()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    main()
