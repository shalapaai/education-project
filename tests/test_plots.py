"""D4-6: графики для защиты — данные и PNG без LLM и без настоящей разметки."""
import pytest

from eval import plots
from eval.baselines import METHODS
from eval.metrics import Row

PNG = b"\x89PNG"


def _baseline(label: str, kind: str, value: float) -> dict[str, str]:
    return {"label_id": label, "kind": kind, **{m: str(value) for m in METHODS}}


def test_kind_means_orders_kinds_and_skips_students() -> None:
    rows = [_baseline("a", "off_topic", 10), _baseline("b", "full", 80),
            _baseline("c", "full", 100), _baseline("d", "student", 50)]
    means = plots.kind_means(rows)
    assert list(means) == ["full", "off_topic"]  # порядок от лучшего ответа к худшему
    assert means["full"]["hybrid"] == 90
    assert plots.methods_by_kind_png(rows).startswith(PNG)
    with pytest.raises(ValueError):
        plots.methods_by_kind_png([_baseline("d", "student", 50)])


def test_scatter_points_use_expert_mean_and_source() -> None:
    experts = {"a": {"x": {"score": 6.0}, "y": {"score": 2.0}},
               "b": {"x": {"score": 8.0}}}  # y размечен одним экспертом — не входит
    baselines = [_baseline("x", "student", 65), _baseline("y", "full", 20)]
    results = [{"label_id": "x", "source": "student"}, {"label_id": "y", "source": "synthetic"}]
    assert plots.scatter_points(experts, baselines, results) == [(7.0, 6.5, "student")]
    points = [(7.0, 6.5, "student"), (2.0, 1.0, "synthetic"), (9.0, 9.5, "synthetic")]
    assert plots.expert_vs_system_png(points).startswith(PNG)


def test_metrics_png_with_and_without_expert_row() -> None:
    rows = [Row(m, 20, 2, 2.5, 1.5, 2.0, 0.6, 0.5) for m in METHODS]
    assert plots.metrics_png(rows).startswith(PNG)
    expert = Row("эксперт b vs a", 20, 0.8, 1.0, 0.8, 1.0, 0.9, 0.85)
    assert plots.metrics_png([expert, *rows]).startswith(PNG)
    with pytest.raises(ValueError):
        plots.metrics_png([expert])
