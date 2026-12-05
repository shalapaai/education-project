"""Тексты бота (HTML-разметка Telegram). Всё, что пришло от студента или модели, экранируется."""
from html import escape

from core.formative import MAX_ATTEMPTS, AttemptSummary, criteria_deltas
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


def _delta(d: float) -> str:
    if abs(d) < 0.005:
        return "  ="
    return f"{'▲' if d > 0 else '▼'}{d:+.2f}"


def render_evaluation(
    q: Question,
    e: Evaluation,
    teacher: bool = False,
    attempt: int | None = None,
    previous: AttemptSummary | None = None,
) -> str:
    """Карточка оценки. attempt — номер попытки, previous — итог прошлой (для «было → стало»)."""
    header = (f"{VERDICT_ICON[e.verdict]} <b>Оценка {e.grade5} из 5 — {e.verdict} ответ</b> "
              f"<i>(S = {e.score:.0f}/100)</i>")
    lines = [header]
    if attempt is not None:
        lines.append(f"<i>Попытка {attempt} из {MAX_ATTEMPTS}</i>")
    if previous is not None:
        diff = e.score - previous.score
        trend = "📈" if diff > 0 else ("📉" if diff < 0 else "➖")
        lines.append(f"{trend} Было → стало: <b>{previous.score:.0f} → {e.score:.0f}</b> "
                     f"({diff:+.0f}), оценка {previous.grade5} → {e.grade5}")
    lines.append("")

    deltas = criteria_deltas(q, previous.criteria, e.criteria) if previous else {}
    rows = []
    for key, name in CRITERIA:
        if key == "A" and not q.requires_application:
            rows.append(f"{name:<13} — не требуется")
            continue
        v = getattr(e.criteria, key)
        row = f"{name:<13} {bar(v)} {v:.2f}"
        if key in deltas:
            row += f" {_delta(deltas[key])}"
        rows.append(row)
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


def render_retry(q: Question, attempt: int, hint: str = "") -> str:
    """Приглашение к следующей попытке (attempt — её номер)."""
    lines = [
        (f"✍️ <b>Попытка {attempt} из {MAX_ATTEMPTS}.</b> Напиши ответ целиком заново — "
         "с учётом разбора. Оценю его с нуля и покажу, что изменилось."),
        "",
        f"<b>{escape(q.title)}</b>",
        escape(q.question.strip()),
    ]
    if hint:
        lines += ["", f"❓ Подсказка: <i>{escape(hint)}</i>"]
    return "\n".join(lines)


def render_reference(q: Question, e: Evaluation, attempt: int) -> str:
    """Эталон — только когда цикл закончен (D2-6)."""
    if e.verdict == "полный":
        intro = "🎉 Ответ полный! Сравни его с эталоном — может, найдёшь, что сказать короче."
    else:
        intro = (f"Попытки закончились ({attempt} из {MAX_ATTEMPTS}). Вот эталонный ответ — "
                 "сравни со своим и обрати внимание на то, что отмечено выше.")
    return (f"{intro}\n\n📘 <b>Эталонный ответ</b>\n"
            f"<blockquote expandable>{escape(q.reference_answer.strip())}</blockquote>")
