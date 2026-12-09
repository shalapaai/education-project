"""Тексты бота (HTML-разметка Telegram). Всё, что пришло от студента или модели, экранируется."""
from html import escape

from core.analytics import QuestionStats
from core.formative import MAX_ATTEMPTS, AttemptSummary, criteria_deltas
from core.models import Evaluation, Question
from storage import ResolvedReview, ReviewItem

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
    task = ""
    if q.requirements:
        task = ("<b>Что нужно написать в ответе:</b>\n"
                + "\n".join(f"• {escape(r)}" for r in q.requirements) + "\n\n")
    return (
        f"<b>{escape(q.title)}</b>\n\n"
        f"{escape(q.question.strip())}\n\n"
        f"{task}"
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
    sent_to_review: bool = False,
) -> str:
    """Карточка оценки. attempt — номер попытки, previous — итог прошлой (для «было → стало»),
    sent_to_review — ответ ушёл преподавателю на проверку (D3-3)."""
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
            source = f" (из «{escape(hint.source)}»)" if hint.source else ""
            lines.append(f"<i>про {about}{source}:</i>\n"
                         f"<blockquote>{escape(_shorten(hint.text))}</blockquote>")
    if e.llm.hint_question:
        lines.append(f"❓ <i>{escape(e.llm.hint_question)}</i>")

    if sent_to_review:
        lines += ["", ("👩‍🏫 <i>Этот ответ посмотрит преподаватель. Если оценка изменится, "
                      "я пришлю сообщение.</i>")]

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


# --------------------------------------------------------------------------- преподаватель


def render_teacher_menu(pending: int, students: int, by_username_id: int | None = None) -> str:
    lines = [
        "👩‍🏫 <b>Меню преподавателя</b>",
        "",
        f"Студентов отвечало: {students}. Ответов ждут проверки: <b>{pending}</b>.",
    ]
    if by_username_id is not None:  # роль определена по нику — его можно сменить или занять
        lines += ["", (f"ℹ️ Ты узнан по нику. Надёжнее указать в TEACHER_IDS числовой ID: "
                      f"<code>{by_username_id}</code>")]
    return "\n".join(lines)


def render_rubric(q: Question) -> str:
    """Карточка вопроса для преподавателя: всё, по чему система оценивает ответ."""
    names = {c.id: c.name for c in q.concepts}
    lines = [
        f"<b>{escape(q.title)}</b> · {escape(q.topic)} · уровень «{escape(q.bloom_target)}»",
        "",
        escape(q.question.strip()),
        "",
        "<b>Понятия:</b>",
        *(f"• <b>{escape(c.name)}</b> — {escape(c.description)}" for c in q.concepts),
    ]
    if q.relations:
        lines += ["", "<b>Связи:</b>", *(
            f"• {escape(names[r.source])} → <i>{escape(r.label)}</i> → {escape(names[r.target])}"
            for r in q.relations)]
    if q.misconceptions:
        lines += ["", "<b>Типичные заблуждения</b> (тяжесть):", *(
            f"• {escape(m.text)} ({m.severity:.1f})" for m in q.misconceptions)]
    lines += ["", "📘 <b>Эталон</b>",
              f"<blockquote expandable>{escape(q.reference_answer.strip())}</blockquote>"]
    return "\n".join(lines)


def render_stats(questions: dict[str, Question], summary: dict[str, dict[str, float]]) -> str:
    if not summary:
        return "📊 Пока нет ответов студентов."
    lines = ["📊 <b>Сводка по вопросам</b> (только ответы студентов)", ""]
    for qid, q in questions.items():
        if (row := summary.get(qid)) is None:
            lines.append(f"<b>{escape(q.title)}</b>: ответов нет")
            continue
        lines.append(
            f"<b>{escape(q.title)}</b>: студентов {row['students']}, попыток {row['attempts']}, "
            f"средний балл {row['avg_score']:.0f}/100, полных ответов {row['full_share']:.0%}"
        )
    return "\n".join(lines)


# --------------------------------------------------------------------------- проверка (D3-3)


def render_review(q: Question, item: ReviewItem) -> str:
    """Карточка ответа в очереди: ответ, оценка системы и почему она под вопросом."""
    e = item.evaluation
    criteria = ", ".join(
        f"{key} {getattr(e.criteria, key):.2f}" for key, _ in CRITERIA
        if key != "A" or q.requires_application
    )
    lines = [
        f"📋 <b>На проверке: {item.remaining}</b> · #{item.review_id}",
        f"<b>{escape(q.title)}</b> · студент {item.user_key[:6]} · попытка {item.attempt_no}",
        "",
        f"<blockquote expandable>{escape(_shorten(e.answer, 2500))}</blockquote>",
        (f"🤖 Система: <b>оценка {e.grade5}</b>, S = {e.score:.0f}, «{e.verdict}»; "
         f"уверенность {e.llm.confidence:.2f}"),
        f"Критерии: {criteria}" + (f"; штраф −{e.penalty_m:.2f}" if e.penalty_m else ""),
    ]
    if e.c_emb is not None:
        lines.append(f"Полнота: эмбеддинги {e.c_emb:.2f}, модель {e.llm.criteria.C:.2f}")
    for icon, title, status in (("✅", "Раскрыто", "covered"), ("🟡", "Частично", "partial"),
                                ("❌", "Нет", "missing"), ("⛔", "Неверно", "wrong")):
        if items := _concept_list(q, e, status):
            lines.append(f"{icon} {title}: {items}")
    if e.llm.misconceptions:
        lines += [f"⚠️ «{escape(_shorten(m.quote, 150))}» — {escape(m.explanation)}"
                  for m in e.llm.misconceptions]
    if e.llm.note_teacher:
        lines.append(f"📝 {escape(e.llm.note_teacher)}")
    lines += ["", f"⚑ <b>Почему на проверке:</b> {escape(item.reasons)}"]
    text = "\n".join(lines)
    return text if len(text) < 4000 else text[:3990] + "…"


def render_review_done(r: ResolvedReview, q: Question) -> str:
    """Подтверждение преподавателю."""
    what = {"agreed": f"оценка {r.old_grade5} подтверждена",
            "changed": f"оценка {r.old_grade5} → {r.new_grade5}",
            "commented": f"оценка {r.old_grade5} оставлена, отправлен комментарий"}[r.status]
    sent = "студенту отправлено" if r.chat_id else "студенту отправить некуда"
    return f"✅ #{r.review_id} «{escape(q.title)}»: {what}; {sent}."


def render_review_for_student(r: ResolvedReview, q: Question) -> str:
    """Что получает студент после проверки."""
    lines = [f"👩‍🏫 <b>Преподаватель проверил твой ответ</b> на вопрос «{escape(q.title)}»."]
    if r.new_grade5 is not None and r.new_grade5 != r.old_grade5:
        lines.append(f"Оценка изменена: <b>{r.old_grade5} → {r.new_grade5}</b> из 5.")
    else:
        lines.append(f"Оценка {r.old_grade5} из 5 подтверждена.")
    if r.comment:
        lines += ["", f"💬 {escape(r.comment)}"]
    return "\n".join(lines)


def render_question_stats(q: Question, st: QuestionStats) -> str:
    """Подробная сводка по вопросу (D3-4)."""
    trend = st.mean_last_score - st.mean_first_score
    lines = [
        f"📊 <b>{escape(q.title)}</b>",
        f"Студентов: {st.students}, попыток: {st.attempts}.",
        (f"Средний балл: первая попытка <b>{st.mean_first_score:.0f}</b> → последняя "
         f"<b>{st.mean_last_score:.0f}</b> ({trend:+.0f})"),
        "",
        "<b>Критерии</b> (по последней попытке):",
        "<pre>" + escape("\n".join(
            f"{name:<13} {bar(st.mean_criteria[key])} {st.mean_criteria[key]:.2f}"
            for key, name in CRITERIA if key in st.mean_criteria)) + "</pre>",
    ]
    if st.gaps:
        lines += ["", "<b>Чаще всего не раскрыто:</b>"]
        for g in st.gaps[:5]:
            detail = ", ".join(f"{label} {n}" for label, n in (
                ("пропущено", g.missing), ("неверно", g.wrong), ("частично", g.partial)) if n)
            lines.append(f"• {escape(g.name)} — {g.total} из {st.students} ({detail})")
    else:
        lines += ["", "✅ Все понятия раскрыты у всех студентов."]
    if st.misconceptions:
        lines += ["", "<b>Заблуждения</b> (за все попытки):"]
        lines += [f"• {escape(_shorten(m.text, 160))} — у {m.students} из {st.students}"
                  for m in st.misconceptions[:5]]
    return "\n".join(lines)
