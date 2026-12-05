"""Тексты бота (HTML-разметка Telegram). Всё, что пришло от студента или модели, экранируется."""
from html import escape

from core.models import Evaluation, Question

CRITERIA = (
    ("C", "Полнота"),
    ("R", "Корректность"),
    ("L", "Логичность"),
    ("D", "Глубина"),
    ("A", "Применение"),
)
VERDICT_ICON = {"полный": "🟢", "частичный": "🟡", "ошибочный": "🔴"}


def bar(value: float, width: int = 5) -> str:
    filled = round(value * width)
    return "▰" * filled + "▱" * (width - filled)


def render_question(q: Question) -> str:
    return (
        f"<b>{escape(q.title)}</b>\n\n"
        f"{escape(q.question.strip())}\n\n"
        "<i>Ответь своими словами одним сообщением. Важно объяснить, почему так, "
        "а не только назвать термины.</i>"
    )


def _shorten(text: str, limit: int = 350) -> str:
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def _concept_list(q: Question, e: Evaluation, status: str) -> str:
    return ", ".join(escape(q.concept(c.id).name) for c in q.concepts
                     if e.llm.concept_status(c.id) == status)


def render_evaluation(q: Question, e: Evaluation, teacher: bool = False) -> str:
    lines = [
        (f"{VERDICT_ICON[e.verdict]} <b>Оценка {e.grade5} из 5 — {e.verdict} ответ</b> "
         f"<i>(S = {e.score:.0f}/100)</i>"),
        "",
    ]

    rows = []
    for key, name in CRITERIA:
        if key == "A" and not q.requires_application:
            rows.append(f"{name:<13} — не требуется")
            continue
        v = getattr(e.criteria, key)
        rows.append(f"{name:<13} {bar(v)} {v:.2f}")
    if e.penalty_m:
        rows.append(f"{'Штраф':<13} −{e.penalty_m:.2f} за заблуждения")
    lines += ["<pre>" + escape("\n".join(rows)) + "</pre>", ""]

    for icon, title, status in (
        ("✅", "Раскрыто", "covered"),
        ("🟡", "Частично", "partial"),
        ("❌", "Не раскрыто", "missing"),
        ("⛔", "Изложено неверно", "wrong"),
    ):
        if items := _concept_list(q, e, status):
            lines.append(f"{icon} <b>{title}:</b> {items}")

    if e.llm.misconceptions:
        lines += ["", "⚠️ <b>Заблуждения:</b>"]
        lines += [
            f"• «{escape(m.quote)}» — {escape(m.explanation)}" for m in e.llm.misconceptions
        ]

    lines += ["", f"💬 {escape(e.llm.feedback_student)}"]
    if e.reread:
        lines += ["", "📖 <b>Перечитай в лекции:</b>"]
        for hint in e.reread:
            about = ", ".join(escape(q.concept(cid).name) for cid in hint.concept_ids)
            lines.append(f"<i>про {about}:</i>\n<blockquote>{escape(_shorten(hint.text))}</blockquote>")
    if e.llm.hint_question:
        lines.append(f"❓ <i>{escape(e.llm.hint_question)}</i>")

    if teacher:
        lines += [
            "",
            "👩‍🏫 <b>Для преподавателя</b>",
            (f"Уровень ответа по Блуму: {escape(e.llm.bloom_level)} "
             f"(цель — {escape(q.bloom_target)}); уверенность модели {e.llm.confidence:.2f}"),
        ]
        if e.c_emb is not None:
            lines.append(f"Полнота: по эмбеддингам {e.c_emb:.2f}, по модели "
                         f"{e.llm.criteria.C:.2f} → итог {e.criteria.C:.2f}")
        if e.llm.note_teacher:
            lines.append(escape(e.llm.note_teacher))
        if e.needs_review:
            lines.append("⚑ Нужна проверка: " + escape("; ".join(e.review_reasons)))
    return "\n".join(lines)
