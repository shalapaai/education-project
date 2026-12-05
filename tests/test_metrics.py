"""D4-3: метрики на известных значениях. Оценки «экспертов» здесь — синтетика теста,
а не разметка датасета (её делает человек)."""
import math
import random

import pytest

from eval import metrics as m


def test_errors() -> None:
    assert m.mae([1, 2, 3], [1, 2, 5]) == pytest.approx(2 / 3)
    assert m.rmse([0, 0], [3, 4]) == pytest.approx(math.sqrt(12.5))


def test_spearman_ranks_and_ties() -> None:
    assert m.spearman([1, 2, 3, 4], [10, 20, 30, 400]) == pytest.approx(1)  # монотонно
    assert m.spearman([1, 2, 3], [3, 2, 1]) == pytest.approx(-1)
    assert m._ranks([5, 1, 5, 3]) == [3.5, 1, 3.5, 2]
    assert m.spearman([1, 2, 2, 3], [1, 2, 3, 4]) == pytest.approx(0.9487, abs=1e-4)


def test_quadratic_kappa() -> None:
    a = [0, 3, 5, 7, 10, 2]
    assert m.quadratic_kappa(a, a) == pytest.approx(1)
    near = m.quadratic_kappa(a, [min(10, x + 1) for x in a])
    far = m.quadratic_kappa(a, [10 - x for x in a])
    assert 0.5 < near < 1 and far < 0  # близкие оценки лучше перевёрнутых
    # вручную: веса (i−j)²/4; наблюдаемое рассогласование 0.5, ожидаемое 1.375 → 1 − 0.5/1.375
    assert m.quadratic_kappa([0, 1, 2, 2], [0, 2, 2, 1], categories=3) == pytest.approx(7 / 11)


def test_calibration_recovers_linear_scale() -> None:
    rnd = random.Random(1)
    x = [rnd.uniform(0, 1) for _ in range(40)]  # «сырая доля» 0–1
    y = [2 + 6 * v for v in x]  # шкала эксперта
    cal = m.cross_calibrate(x, y)
    assert m.mae(y, cal) < 1e-9  # линейная связь восстанавливается точно


def test_misconception_f1() -> None:
    expert = [{"always_o1"}, set(), {"new"}, {"no_collisions", "sorted"}]
    system = [{"always_o1"}, {"sorted"}, {"new"}, {"no_collisions"}]
    res = m.misconception_f1(expert, system)
    assert (res["precision"], res["recall"]) == (pytest.approx(3 / 4), pytest.approx(3 / 4))
    assert res["f1"] == pytest.approx(0.75)
    assert res["f1_any"] == pytest.approx(2 * 0.75 * 1 / 1.75)  # P=3/4, R=1


def _write(path, rows, delimiter=","):
    header = ["label_id", "question_id", "question", "text", "score_0_10", "misconceptions",
              "comment"]
    lines = [delimiter.join(header)] + [
        delimiter.join([lid, "q", "?", "…", score, mis, ""]) for lid, score, mis in rows]
    path.write_text("\n".join(lines), encoding="utf-8")


def test_compute_end_to_end(tmp_path) -> None:
    rnd = random.Random(7)
    ids = [f"id{i:02d}" for i in range(30)]
    truth = {i: rnd.randint(0, 10) for i in ids}
    _write(tmp_path / "labels_a.csv", [(i, str(truth[i]), "always_o1" if truth[i] < 3 else "")
                                       for i in ids])
    _write(tmp_path / "labels_b.csv", [(i, f"{min(10, truth[i] + rnd.choice([0, 1]))},0", "")
                                       for i in ids], delimiter=";")  # Excel: «;» и «7,0»
    experts = {n: m.read_labels(tmp_path / f"labels_{n}.csv") for n in ("a", "b")}
    baselines = [{"label_id": i, "keywords": str(50), "tfidf": str(rnd.uniform(0, 100)),
                  "embeddings": str(30 + 5 * truth[i]), "llm": str(10 * truth[i]),
                  "hybrid": str(10 * truth[i] + 5)} for i in ids]
    results = [{"label_id": i, "status": "ok",
                "misconceptions": "always_o1" if truth[i] < 3 else ""} for i in ids]
    rows, f1s = m.compute(experts, baselines, results)
    by = {r.method: r for r in rows}
    assert rows[0].method == "эксперт b vs a"  # верхняя планка — первой строкой
    assert by["llm"].spearman > 0.9 and by["tfidf"].spearman < by["llm"].spearman
    assert by["embeddings"].mae < by["embeddings"].mae_raw  # калибровка спасает свою шкалу
    assert math.isnan(by["keywords"].spearman)  # константа — корреляции нет
    assert f1s["система (LLM)"]["f1"] == pytest.approx(1)
    table = m.markdown(rows, f1s)
    assert "| hybrid |" in table and "F1" in table


def test_too_few_labels(tmp_path) -> None:
    _write(tmp_path / "labels_a.csv", [("x1", "5", ""), ("x2", "", "")])  # x2 не размечен
    labels = m.read_labels(tmp_path / "labels_a.csv")
    assert list(labels) == ["x1"]
    with pytest.raises(ValueError, match="мало"):
        m.compute({"a": labels}, [{"label_id": "x1", **dict.fromkeys(m.METHODS, "50")}], [])
