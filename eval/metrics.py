"""D4-3: метрики «метод × метрика» по экспертной разметке.

  python -m eval.metrics          # после run_eval, baselines и разметки (D3-6)

Разметка — data/dataset/private/labels_<эксперт>.csv (таблица из
`python -m eval.generate labeling`, заполненная человеком): label_id, score_0_10,
misconceptions. Агент разметку не делает (CLAUDE.md).

Что считается:
- цель — оценка эксперта 0–10; если экспертов двое, среднее, а их согласие между
  собой (тот же набор метрик) — верхняя планка: система не может согласоваться с
  экспертом лучше, чем эксперты друг с другом;
- MAE, RMSE — в шкале эксперта: «сырые» (балл системы / 10) и после линейной
  калибровки на кросс-валидации (у keywords/tfidf/embeddings своя шкала, без
  калибровки сравнение нечестно);
- Спирмен — порядок ответов, калибровка не нужна;
- κ Коэна с квадратичными весами — на целых 0–10 после калибровки;
- F1 по заблуждениям — пары (ответ, id заблуждения), «new» совпадает с «new»;
  плюс F1 «есть ли заблуждение вообще».

Результат — eval/results/metrics.csv и таблица в markdown для слайдов и статьи.
"""
import argparse
import csv
import math
import random
from dataclasses import dataclass
from pathlib import Path

from core.config import ROOT
from eval.baselines import BASELINES_CSV, METHODS
from eval.generate import PRIVATE
from eval.run_eval import RESULTS_CSV, RESULTS_DIR

METRICS_CSV = RESULTS_DIR / "metrics.csv"
SCALE = 10  # шкала эксперта 0–10
FOLDS = 5


# --------------------------------------------------------------------------- метрики


def mae(y: list[float], p: list[float]) -> float:
    return sum(abs(a - b) for a, b in zip(y, p, strict=True)) / len(y)


def rmse(y: list[float], p: list[float]) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(y, p, strict=True)) / len(y))


def _ranks(values: list[float]) -> list[float]:
    """Ранги с усреднением для равных значений."""
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def pearson(x: list[float], y: list[float]) -> float:
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y, strict=True))
    sx = math.sqrt(sum((a - mx) ** 2 for a in x))
    sy = math.sqrt(sum((b - my) ** 2 for b in y))
    return sxy / (sx * sy) if sx and sy else float("nan")


def spearman(x: list[float], y: list[float]) -> float:
    return pearson(_ranks(x), _ranks(y))


def quadratic_kappa(a: list[int], b: list[int], categories: int = SCALE + 1) -> float:
    """κ Коэна с квадратичными весами: 1 — полное согласие, 0 — как случайно."""
    n = len(a)
    observed = [[0.0] * categories for _ in range(categories)]
    for i, j in zip(a, b, strict=True):
        observed[i][j] += 1
    hist_a = [sum(row) for row in observed]
    hist_b = [sum(observed[i][j] for i in range(categories)) for j in range(categories)]
    num = den = 0.0
    for i in range(categories):
        for j in range(categories):
            w = (i - j) ** 2 / (categories - 1) ** 2
            num += w * observed[i][j]
            den += w * hist_a[i] * hist_b[j] / n
    return 1 - num / den if den else float("nan")


def to_grade(value: float) -> int:
    return min(SCALE, max(0, round(value)))


def fit_line(x: list[float], y: list[float]) -> tuple[float, float]:
    """Наименьшие квадраты y ≈ a·x + b."""
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sxx = sum((v - mx) ** 2 for v in x)
    a = sum((u - mx) * (v - my) for u, v in zip(x, y, strict=True)) / sxx if sxx else 0.0
    return a, my - a * mx


def cross_calibrate(x: list[float], y: list[float], folds: int = FOLDS,
                    seed: int = 42) -> list[float]:
    """Линейный перевод в шкалу эксперта: каждый ответ предсказан моделью, не видевшей его."""
    idx = list(range(len(x)))
    random.Random(seed).shuffle(idx)
    pred = [0.0] * len(x)
    for f in range(folds):
        test = set(idx[f::folds])
        train = [i for i in idx if i not in test]
        a, b = fit_line([x[i] for i in train], [y[i] for i in train])
        for i in test:
            pred[i] = min(SCALE, max(0.0, a * x[i] + b))
    return pred


def f1(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    precision = tp / (tp + fp) if tp + fp else float("nan")
    recall = tp / (tp + fn) if tp + fn else float("nan")
    score = (2 * precision * recall / (precision + recall)
             if tp and not math.isnan(precision + recall) else 0.0)
    return precision, recall, score


def misconception_f1(expert: list[set[str]], system: list[set[str]]) -> dict[str, float]:
    tp = sum(len(e & s) for e, s in zip(expert, system, strict=True))
    fp = sum(len(s - e) for e, s in zip(expert, system, strict=True))
    fn = sum(len(e - s) for e, s in zip(expert, system, strict=True))
    p, r, f = f1(tp, fp, fn)
    btp = sum(bool(e) and bool(s) for e, s in zip(expert, system, strict=True))
    bfp = sum(not e and bool(s) for e, s in zip(expert, system, strict=True))
    bfn = sum(bool(e) and not s for e, s in zip(expert, system, strict=True))
    return {"precision": p, "recall": r, "f1": f, "f1_any": f1(btp, bfp, bfn)[2]}


@dataclass
class Row:
    method: str
    n: int
    mae_raw: float
    rmse_raw: float
    mae: float
    rmse: float
    spearman: float
    kappa: float


def score_metrics(method: str, target: list[float], pred_0_100: list[float],
                  calibrate: bool = True) -> Row:
    raw = [p / SCALE for p in pred_0_100]  # 0–100 → 0–10
    cal = cross_calibrate(raw, target) if calibrate else raw
    return Row(
        method=method, n=len(target), mae_raw=mae(target, raw), rmse_raw=rmse(target, raw),
        mae=mae(target, cal), rmse=rmse(target, cal), spearman=spearman(raw, target),
        kappa=quadratic_kappa([to_grade(t) for t in target], [to_grade(c) for c in cal]),
    )


# --------------------------------------------------------------------------- данные


def _number(value: str) -> float | None:
    value = (value or "").strip().replace(",", ".")
    return float(value) if value else None


def _ids(value: str) -> set[str]:
    return {x.strip() for x in (value or "").replace(",", ";").split(";") if x.strip()}


def read_labels(path: Path) -> dict[str, dict[str, object]]:
    """label_id → оценка и заблуждения. Разделитель любой: CSV из Google Таблиц или Excel."""
    text = path.read_text(encoding="utf-8-sig")
    dialect = csv.Sniffer().sniff(text.splitlines()[0], delimiters=",;\t")
    result = {}
    for r in csv.DictReader(text.splitlines(), dialect=dialect):
        score = _number(r.get("score_0_10", ""))
        if score is None:  # не размечено — пропускаем
            continue
        if not 0 <= score <= SCALE:
            raise ValueError(f"{path.name}: {r['label_id']}: оценка {score} вне 0–{SCALE}")
        result[r["label_id"]] = {"score": score, "misconceptions": _ids(r.get("misconceptions"))}
    return result


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def expert_means(experts: dict[str, dict[str, dict[str, object]]]) -> dict[str, float]:
    """Средняя оценка экспертов по ответам, размеченным всеми, — цель для метрик."""
    names = sorted(experts)
    common = set.intersection(*(set(experts[n]) for n in names))
    return {i: sum(experts[n][i]["score"] for n in names) / len(names) for i in common}


def compute(
    experts: dict[str, dict[str, dict[str, object]]],
    baselines: list[dict[str, str]],
    results: list[dict[str, str]],
) -> tuple[list[Row], dict[str, dict[str, float]]]:
    """Таблица «метод × метрика» и F1 по заблуждениям."""
    names = sorted(experts)
    means = expert_means(experts)
    rows_by_label = {r["label_id"]: r for r in baselines}
    ids = sorted(set(means) & set(rows_by_label))
    if len(ids) < FOLDS * 2:
        raise ValueError(f"Размечено и оценено системой всего {len(ids)} ответов — мало для "
                         "метрик (нужно хотя бы 10)")
    target = [means[i] for i in ids]

    rows: list[Row] = []
    if len(names) >= 2:  # согласие экспертов — верхняя планка
        a, b = names[0], names[1]
        rows.append(score_metrics(f"эксперт {b} vs {a}", [experts[a][i]["score"] for i in ids],
                                  [10 * experts[b][i]["score"] for i in ids], calibrate=False))
    for m in METHODS:
        rows.append(score_metrics(m, target, [float(rows_by_label[i][m]) for i in ids]))

    system = {r["label_id"]: _ids(r["misconceptions"]) for r in results if r["status"] == "ok"}
    ref = names[0]  # заблуждения сравниваем с первым экспертом
    f1s = {"система (LLM)": misconception_f1(
        [experts[ref][i]["misconceptions"] for i in ids], [system.get(i, set()) for i in ids])}
    if len(names) >= 2:
        f1s[f"эксперт {names[1]}"] = misconception_f1(
            [experts[ref][i]["misconceptions"] for i in ids],
            [experts[names[1]][i]["misconceptions"] for i in ids])
    return rows, f1s


def markdown(rows: list[Row], f1s: dict[str, dict[str, float]]) -> str:
    lines = [
        (f"n = {rows[0].n} ответов; шкала эксперта 0–10. MAE/RMSE «сырые» — балл системы / 10, "
        "без индекса — после линейной калибровки на 5-кратной кросс-валидации."),
        "",
        "| Метод | MAE сырая | MAE | RMSE | Спирмен | κ (квадр.) |",
        "|---|---|---|---|---|---|",
    ]
    lines += [f"| {r.method} | {r.mae_raw:.2f} | {r.mae:.2f} | {r.rmse:.2f} | "
              f"{r.spearman:.2f} | {r.kappa:.2f} |" for r in rows]
    lines += ["", "| Заблуждения | Precision | Recall | F1 | F1 «есть ли» |", "|---|---|---|---|---|"]
    lines += [f"| {k} | {v['precision']:.2f} | {v['recall']:.2f} | {v['f1']:.2f} | "
              f"{v['f1_any']:.2f} |" for k, v in f1s.items()]
    return "\n".join(lines)


def write_metrics(rows: list[Row], path: Path = METRICS_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["method", "n", "mae_raw", "rmse_raw", "mae", "rmse", "spearman",
                         "kappa"])
        writer.writerows([r.method, r.n, f"{r.mae_raw:.4f}", f"{r.rmse_raw:.4f}",
                          f"{r.mae:.4f}", f"{r.rmse:.4f}", f"{r.spearman:.4f}",
                          f"{r.kappa:.4f}"] for r in rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Метрики по экспертной разметке (D4-3)")
    parser.add_argument("labels", nargs="*", type=Path,
                        help="по умолчанию data/dataset/private/labels_*.csv")
    args = parser.parse_args()
    paths = args.labels or sorted(PRIVATE.glob("labels_*.csv"))
    if not paths:
        raise SystemExit("Нет разметки: заполни таблицу из `python -m eval.generate labeling` "
                         "и сохрани как data/dataset/private/labels_<эксперт>.csv (D3-6).")
    for p in (RESULTS_CSV, BASELINES_CSV):
        if not p.exists():
            raise SystemExit(f"Нет {p.relative_to(ROOT)} — запусти eval.run_eval и eval.baselines")
    experts = {p.stem.removeprefix("labels_"): read_labels(p) for p in paths}
    rows, f1s = compute(experts, read_csv(BASELINES_CSV), read_csv(RESULTS_CSV))
    write_metrics(rows)
    print(markdown(rows, f1s))
    print(f"\n→ {METRICS_CSV.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
