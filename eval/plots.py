"""D4-6: графики для защиты → docs/figures/*.png.

  python -m eval.plots   (после eval.run_eval и eval.baselines; два графика — после разметки)

- methods_by_kind.png — средний балл каждого метода по задуманному типу ответа
  (синтетика). Не метрика: показывает, где методы ошибаются (пересказ, «вода»);
  строится без разметки;
- expert_vs_system.png — точечная диаграмма «средняя оценка экспертов vs система»;
- metrics_by_method.png — MAE, RMSE, Спирмен, κ по методам; согласие экспертов между
  собой — пунктир (верхняя планка).

Последние два требуют разметки D3-6 (data/dataset/private/labels_*.csv). На графиках нет
текстов ответов и идентификаторов — только пары чисел.
Цвета — светлая тема слайдов; оранжевый для студентов дополнен формой маркера.
"""
import io
from collections import defaultdict

from matplotlib.colors import LinearSegmentedColormap
from matplotlib.figure import Figure

from core.config import ROOT
from eval.baselines import BASELINES_CSV, METHODS
from eval.generate import PRIVATE
from eval.metrics import (
    SCALE,
    Row,
    compute,
    expert_means,
    mae,
    read_csv,
    read_labels,
    spearman,
)
from eval.run_eval import RESULTS_CSV

FIGURES = ROOT / "docs" / "figures"
DPI = 200

INK = "#191919"
INK_2 = "#666666"
GRID = "#e7e7e7"
AXIS = "#c2c2c2"
MUTED = "#9c9c9c"  # методы-бейзлайны рядом с выделенной системой
SERIES = {"synthetic": ("#257de0", "o", "синтетика"), "student": ("#f47230", "^", "студенты")}
SEQUENTIAL = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]

METHOD_TITLES = {
    "keywords": "Ключевые слова",
    "tfidf": "TF-IDF",
    "embeddings": "Эмбеддинги",
    "llm": "Только LLM",
    "hybrid": "Система (гибрид)",
}
# от лучшего ответа к худшему — так видно, где метод нарушает порядок
KIND_TITLES = {
    "full": "полный",
    "paraphrase": "пересказ своими словами",
    "short_correct": "краткий верный",
    "partial": "частичный",
    "water": "«вода» с терминами",
    "relation_error": "ошибка в связи",
    "misconception": "с заблуждением",
    "off_topic": "не по теме",
}


def _png(fig: Figure) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=DPI, bbox_inches="tight", facecolor="white")
    return buf.getvalue()


def _style(ax) -> None:
    """Сдержанные оси: без рамки сверху и справа, тонкая сетка."""
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(AXIS)
    ax.tick_params(colors=INK_2, labelsize=9, length=0)
    ax.grid(color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def _title(fig: Figure, title: str, subtitle: str = "") -> None:
    fig.suptitle(title, x=0.01, ha="left", fontsize=13, color=INK, fontweight="bold")
    if subtitle:
        fig.text(0.01, 0.935, subtitle, ha="left", va="top", fontsize=9, color=INK_2)


# --------------------------------------------------------------------------- тепловая карта


def kind_means(rows: list[dict[str, str]]) -> dict[str, dict[str, float]]:
    """Средний балл метода по типу ответа; только синтетика с известным типом."""
    groups: dict[str, list[dict[str, str]]] = defaultdict(list)
    for r in rows:
        if r.get("kind") in KIND_TITLES:
            groups[r["kind"]].append(r)
    return {kind: {m: sum(float(r[m]) for r in g) / len(g) for m in METHODS}
            for kind in KIND_TITLES if (g := groups.get(kind))}


def methods_by_kind_png(rows: list[dict[str, str]]) -> bytes:
    means = kind_means(rows)
    if not means:
        raise ValueError("В baselines.csv нет синтетических ответов с типом")
    kinds = list(means)
    values = [[means[k][m] for m in METHODS] for k in kinds]
    fig = Figure(figsize=(8.2, 0.48 * len(kinds) + 1.9))
    ax = fig.add_subplot()
    cmap = LinearSegmentedColormap.from_list("seq", SEQUENTIAL)
    ax.imshow(values, cmap=cmap, vmin=0, vmax=100, aspect="auto")
    for i, row in enumerate(values):
        for j, v in enumerate(row):
            ax.text(j, i, f"{v:.0f}", ha="center", va="center", fontsize=10,
                    color="white" if v >= 50 else INK)
    ax.set_xticks(range(len(METHODS)), labels=[METHOD_TITLES[m] for m in METHODS],
                  fontsize=9, color=INK)
    ax.xaxis.tick_top()
    ax.set_yticks(range(len(kinds)), labels=[KIND_TITLES[k] for k in kinds], fontsize=9,
                  color=INK)
    ax.tick_params(which="both", length=0)
    ax.set_xticks([x - 0.5 for x in range(1, len(METHODS))], minor=True)
    ax.set_yticks([y - 0.5 for y in range(1, len(kinds))], minor=True)
    ax.grid(which="minor", color="white", linewidth=2)  # зазор между ячейками
    for side in ax.spines.values():
        side.set_visible(False)
    n = sum(len([r for r in rows if r.get("kind") == k]) for k in kinds)
    _title(fig, "Средний балл методов по типу ответа",
           f"Синтетические ответы, n = {n}, шкала 0–100. Ключевые слова, TF-IDF и "
           "эмбеддинги — сырые доли и косинусы, без калибровки.")
    fig.subplots_adjust(top=0.82 if len(kinds) > 4 else 0.72)
    return _png(fig)


# --------------------------------------------------------------------------- эксперт vs система


def scatter_points(
    experts: dict[str, dict[str, dict[str, object]]],
    baselines: list[dict[str, str]],
    results: list[dict[str, str]],
) -> list[tuple[float, float, str]]:
    """(средняя оценка экспертов 0–10, балл системы 0–10, источник) по ответу."""
    means = expert_means(experts)
    source = {r["label_id"]: r.get("source") or "synthetic" for r in results}
    return [(means[r["label_id"]], float(r["hybrid"]) / SCALE,
             "student" if source.get(r["label_id"]) == "student" else "synthetic")
            for r in baselines if r["label_id"] in means]


def expert_vs_system_png(points: list[tuple[float, float, str]]) -> bytes:
    if len(points) < 2:
        raise ValueError("Мало точек для диаграммы")
    fig = Figure(figsize=(6.2, 6.4))
    ax = fig.add_subplot()
    _style(ax)
    ax.plot([0, SCALE], [0, SCALE], color=INK_2, linewidth=1.2, linestyle="--", zorder=1,
            label="система = эксперт")
    sources = [s for s in SERIES if any(p[2] == s for p in points)]
    for s in sources:
        color, marker, label = SERIES[s]
        xs = [p[0] for p in points if p[2] == s]
        ys = [p[1] for p in points if p[2] == s]
        ax.scatter(xs, ys, s=46, color=color, marker=marker, edgecolors="white",
                   linewidths=1.2, label=f"{label} ({len(xs)})", zorder=3)
    ax.legend(loc="upper left", frameon=False, fontsize=9, labelcolor=INK_2)
    ax.set_xlim(-0.3, SCALE + 0.3)
    ax.set_ylim(-0.3, SCALE + 0.3)
    ax.set_aspect("equal")
    ax.set_xlabel("Средняя оценка экспертов (0–10)", fontsize=10, color=INK_2)
    ax.set_ylabel("Оценка системы S / 10", fontsize=10, color=INK_2)
    x, y = [p[0] for p in points], [p[1] for p in points]
    _title(fig, "Оценка экспертов и оценка системы",
           f"n = {len(points)}, Спирмен ρ = {spearman(y, x):.2f}, MAE = {mae(x, y):.2f} "
           "балла (без калибровки)")
    fig.subplots_adjust(top=0.88)
    return _png(fig)


# --------------------------------------------------------------------------- метрики


PANELS = (  # поле Row, заголовок, «больше — лучше»
    ("mae", "MAE, баллы 0–10 (меньше — лучше)", False),
    ("rmse", "RMSE, баллы 0–10 (меньше — лучше)", False),
    ("spearman", "Спирмен ρ (больше — лучше)", True),
    ("kappa", "κ Коэна, квадратичная (больше — лучше)", True),
)


def metrics_png(rows: list[Row]) -> bytes:
    experts = [r for r in rows if r.method.startswith("эксперт")]
    methods = [r for r in rows if r.method in METHODS]
    if not methods:
        raise ValueError("Нет строк методов")
    fig = Figure(figsize=(10, 6.2))
    axes = fig.subplots(2, 2, sharey=True)
    labels = [METHOD_TITLES[r.method] for r in methods]
    for ax, (field, title, _higher) in zip(axes.flat, PANELS, strict=True):
        _style(ax)
        ax.grid(axis="y", visible=False)
        values = [getattr(r, field) for r in methods]
        colors = ["#257de0" if r.method == "hybrid" else MUTED for r in methods]
        ys = range(len(methods))
        ax.barh(ys, values, height=0.56, color=colors, edgecolor="white", linewidth=2)
        top = max([*values, *(getattr(e, field) for e in experts), 0.01])
        for y, v in zip(ys, values, strict=True):  # белая подложка — поверх пунктира
            ax.text(max(v, 0) + top * 0.02, y, f"{v:.2f}", va="center", fontsize=9, color=INK,
                    zorder=4, bbox={"facecolor": "white", "edgecolor": "none", "pad": 1})
        if experts:
            ref = getattr(experts[0], field)
            ax.axvline(ref, color=INK_2, linestyle="--", linewidth=1.2, zorder=3)
            ax.text(ref, -0.75, f"эксперты: {ref:.2f}", fontsize=8, color=INK_2,
                    ha="center", va="center", zorder=4,
                    bbox={"facecolor": "white", "edgecolor": "none", "pad": 1})
        ax.set_xlim(min(0, *values) * 1.1, top * 1.22)
        ax.set_title(title, loc="left", fontsize=10, color=INK)
        ax.set_yticks(list(ys), labels=labels, fontsize=9, color=INK)
    axes.flat[0].set_ylim(len(methods) - 0.5, -1.05)  # сверху вниз + место подписи экспертов
    n = methods[0].n
    _title(fig, "Методы оценки против экспертов",
           f"n = {n} размеченных ответов. MAE и RMSE — после линейной калибровки на 5-кратной "
           "кросс-валидации. Пунктир — согласие двух экспертов.")
    fig.subplots_adjust(top=0.84, hspace=0.42, wspace=0.12)
    return _png(fig)


# --------------------------------------------------------------------------- запуск


def main() -> None:
    if not BASELINES_CSV.exists():
        raise SystemExit("Нет baselines.csv — запусти python -m eval.run_eval и eval.baselines")
    FIGURES.mkdir(parents=True, exist_ok=True)
    baselines = read_csv(BASELINES_CSV)
    written = {"methods_by_kind.png": methods_by_kind_png(baselines)}
    paths = sorted(PRIVATE.glob("labels_*.csv"))
    if paths:
        experts = {p.stem.removeprefix("labels_"): read_labels(p) for p in paths}
        results = read_csv(RESULTS_CSV)
        rows, _ = compute(experts, baselines, results)
        written["expert_vs_system.png"] = expert_vs_system_png(
            scatter_points(experts, baselines, results))
        written["metrics_by_method.png"] = metrics_png(rows)
    for name, data in written.items():
        (FIGURES / name).write_bytes(data)
        print(f"→ {(FIGURES / name).relative_to(ROOT)}")
    if not paths:
        print("Разметки нет (data/dataset/private/labels_*.csv) — «эксперт vs система» и "
              "метрики построятся после D3-6.")


if __name__ == "__main__":
    main()
