"""Визуализация результата (D2-5): радар-профиль по критериям и граф понятий.

Обе функции возвращают PNG в байтах — бот отправляет их как фото, веб сможет отдать
как картинку. Рисуем через matplotlib.figure.Figure без pyplot: так безопасно
вызывать из потоков (бот рисует в asyncio.to_thread).
"""
import io
import math
import textwrap

from matplotlib.colors import ListedColormap
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import FancyArrowPatch, Patch

from core.models import (
    ConceptStatus,
    Criteria,
    Evaluation,
    LLMAssessment,
    Question,
    RelationStatus,
)
from core.scoring import scored_criteria

CRITERIA_NAMES = {
    "C": "Полнота",
    "R": "Корректность",
    "L": "Логичность",
    "D": "Глубина",
    "A": "Применение",
}

# Цвета статусов понятий: зелёный — раскрыто, жёлтый — частично, красный — пропущено,
# оранжевый — изложено неверно (заблуждение)
CONCEPT_COLORS = {
    "covered": "#7bc67b",
    "partial": "#f5d76e",
    "missing": "#ef8a8a",
    "wrong": "#f5a142",
}
CONCEPT_LABELS = {
    "covered": "раскрыто",
    "partial": "частично",
    "missing": "пропущено",
    "wrong": "неверно",
}
RELATION_STYLES: dict[RelationStatus, tuple[str, str]] = {  # цвет, стиль линии
    "correct": ("#2e7d32", "-"),
    "missing": ("#9e9e9e", "--"),
    "wrong": ("#e65100", "-"),
}
RELATION_LABELS = {"correct": "связь показана", "missing": "связь не показана",
                   "wrong": "связь неверна"}

PROFILE_COLOR = "#1f77b4"
PREVIOUS_COLOR = "#9e9e9e"
DPI = 150


def _png(fig: Figure) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=DPI, bbox_inches="tight", facecolor="white")
    return buf.getvalue()


def radar_png(
    question: Question,
    criteria: Criteria,
    previous: Criteria | None = None,
    title: str = "",
) -> bytes:
    """Радар-профиль ответа. previous — профиль прошлой попытки (для «было → стало»)."""
    keys = scored_criteria(question)  # «применение» — только если требуется, как в S
    angles = [2 * math.pi * i / len(keys) for i in range(len(keys))]
    closed = [*angles, angles[0]]

    fig = Figure(figsize=(5, 5))
    ax = fig.add_subplot(projection="polar")
    ax.set_theta_offset(math.pi / 2)  # первая ось — сверху, дальше по часовой
    ax.set_theta_direction(-1)
    ax.set_ylim(0, 1)
    ax.set_yticks([0.25, 0.5, 0.75, 1.0], labels=["", "0.5", "", "1"], fontsize=8,
                  color="#777777")
    ax.set_xticks(angles, labels=[CRITERIA_NAMES[k] for k in keys], fontsize=11)
    ax.tick_params(axis="x", pad=12)
    for label, angle in zip(ax.get_xticklabels(), angles, strict=True):
        # боковые подписи — от края круга наружу, а не центром на нём
        side = math.cos(math.pi / 2 - angle)
        label.set_horizontalalignment("left" if side > 0.3 else "right" if side < -0.3
                                      else "center")
    ax.spines["polar"].set_color("#cccccc")
    ax.grid(color="#dddddd")

    def outline(c: Criteria, color: str, style: str, label: str, fill: bool) -> None:
        values = [getattr(c, k) for k in keys]
        values.append(values[0])
        ax.plot(closed, values, color=color, linestyle=style, linewidth=2, label=label)
        if fill:
            ax.fill(closed, values, color=color, alpha=0.25)

    if previous is not None:
        outline(previous, PREVIOUS_COLOR, "--", "было", fill=False)
    outline(criteria, PROFILE_COLOR, "-", "стало" if previous else "ответ", fill=True)
    for angle, k in zip(angles, keys, strict=True):
        v = getattr(criteria, k)
        # подпись — вдоль оси: снаружи точки, а у значений около 1 — внутри круга,
        # иначе на боковых осях она наезжает на название критерия
        screen = math.pi / 2 - angle  # с учётом offset и направления по часовой
        width = abs(math.cos(screen))  # на боковых осях подпись шире по направлению сдвига
        shift = -(12 + 10 * width) if v > 0.75 else 10 + 10 * width
        ax.annotate(f"{v:.2f}", (angle, v), textcoords="offset points",
                    xytext=(shift * math.cos(screen), shift * math.sin(screen)),
                    ha="center", va="center", fontsize=9, color=PROFILE_COLOR,
                    fontweight="bold")

    if previous is not None:
        ax.legend(loc="upper right", bbox_to_anchor=(1.15, 1.12), frameon=False)
    if title:
        fig.suptitle(title, fontsize=13, y=1.02)
    return _png(fig)


def _wrap(text: str, width: int = 16) -> str:
    return "\n".join(textwrap.wrap(text, width, break_long_words=False)) or text


def relation_status(llm: LLMAssessment, index: int) -> RelationStatus:
    """Связь, о которой модель промолчала, считаем не показанной."""
    return next((r.status for r in llm.relations if r.index == index), "missing")


def _layout(question: Question) -> dict[str, tuple[float, float]]:
    """Понятия по овалу в порядке рубрики: картинка одинаковая от ответа к ответу,
    и попытки легко сравнивать между собой."""
    n = len(question.concepts)
    return {
        c.id: (1.3 * math.cos(math.pi / 2 - 2 * math.pi * i / n),
               math.sin(math.pi / 2 - 2 * math.pi * i / n))
        for i, c in enumerate(question.concepts)
    }


def concept_graph_png(question: Question, llm: LLMAssessment, title: str = "") -> bytes:
    """Граф понятий рубрики: узлы окрашены по статусу, рёбра — связи из рубрики."""
    pos = _layout(question)
    fig = Figure(figsize=(8, 6.5))
    ax = fig.add_subplot()
    ax.set_axis_off()
    ax.set_xlim(-1.75, 1.75)
    ax.set_ylim(-1.3, 1.3)

    boxes = {}
    for c in question.concepts:
        status = llm.concept_status(c.id)
        text = ax.text(*pos[c.id], _wrap(c.name), fontsize=10, ha="center", va="center",
                       zorder=3, bbox={"boxstyle": "round,pad=0.5",
                                       "fc": CONCEPT_COLORS[status], "ec": "#555555"})
        boxes[c.id] = text.get_bbox_patch()
    fig.draw_without_rendering()  # чтобы рамки узлов получили размеры — по ним режем стрелки

    for i, r in enumerate(question.relations):
        color, style = RELATION_STYLES[relation_status(llm, i)]
        (x1, y1), (x2, y2) = pos[r.source], pos[r.target]
        ax.add_patch(FancyArrowPatch(
            (x1, y1), (x2, y2), patchA=boxes[r.source], patchB=boxes[r.target],
            arrowstyle="-|>", mutation_scale=16, color=color, linestyle=style,
            linewidth=1.8, zorder=2,
        ))
        # подпись чуть ближе к началу стрелки: так подписи пересекающихся связей
        # в центре овала реже накладываются друг на друга
        t = 0.42
        ax.text(x1 + t * (x2 - x1), y1 + t * (y2 - y1), _wrap(r.label, 22), fontsize=8,
                color=color, ha="center", va="center", style="italic", zorder=2.5,
                bbox={"boxstyle": "round,pad=0.15", "fc": "white", "ec": "none",
                      "alpha": 0.9})

    handles = [Patch(fc=CONCEPT_COLORS[s], ec="#555555", label=CONCEPT_LABELS[s])
               for s in CONCEPT_COLORS]
    handles += [Line2D([], [], color=col, linestyle=ls, linewidth=1.8,
                       label=RELATION_LABELS[s]) for s, (col, ls) in RELATION_STYLES.items()]
    fig.legend(handles=handles, loc="lower center", ncol=4, fontsize=9, frameon=False,
               bbox_to_anchor=(0.5, -0.02))
    if title:
        fig.suptitle(title, fontsize=13)
    return _png(fig)


HEATMAP_MAX_ROWS = 40  # больше строк в картинке Telegram уже не читаются


def heatmap_png(
    question: Question,
    matrix: list[tuple[str, dict[str, ConceptStatus]]],
    title: str = "",
) -> bytes:
    """Тепловая карта «студент × понятие» (D3-4): цвет — статус понятия в последней попытке."""
    rows = matrix[:HEATMAP_MAX_ROWS]
    statuses = list(CONCEPT_COLORS)  # covered, partial, missing, wrong
    data = [[statuses.index(r[c.id]) for c in question.concepts] for _, r in rows]

    n_rows, n_cols = len(rows), len(question.concepts)
    fig = Figure(figsize=(1.25 * n_cols + 2, 0.38 * n_rows + 2.6))
    ax = fig.add_subplot()
    ax.imshow(data, cmap=ListedColormap(list(CONCEPT_COLORS.values())), vmin=0,
              vmax=len(statuses) - 1, aspect="auto")
    ax.set_xticks(range(n_cols), labels=[_wrap(c.name, 14) for c in question.concepts],
                  fontsize=8)
    ax.xaxis.tick_top()
    ax.set_yticks(range(n_rows), labels=[label for label, _ in rows], fontsize=8,
                  family="monospace")
    ax.set_xticks([x - 0.5 for x in range(1, n_cols)], minor=True)
    ax.set_yticks([y - 0.5 for y in range(1, n_rows)], minor=True)
    ax.grid(which="minor", color="white", linewidth=2)
    ax.tick_params(which="both", length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)

    handles = [Patch(fc=CONCEPT_COLORS[st], ec="#555555", label=CONCEPT_LABELS[st])
               for st in statuses]
    fig.legend(handles=handles, loc="lower center", ncol=4, fontsize=9, frameon=False)
    if title:
        fig.suptitle(title, fontsize=12)
    fig.subplots_adjust(bottom=0.55 / (0.38 * n_rows + 2.6))
    return _png(fig)


def render_images(
    question: Question, evaluation: Evaluation, previous: Criteria | None = None
) -> list[bytes]:
    """Обе картинки для карточки результата: [радар, граф понятий].

    previous — критерии прошлой попытки: на радаре будет «было → стало»."""
    return [
        radar_png(question, evaluation.criteria, previous=previous,
                  title=f"Профиль ответа: {evaluation.score:.0f}/100"),
        concept_graph_png(question, evaluation.llm, title="Карта понятий"),
    ]
