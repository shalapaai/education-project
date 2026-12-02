"""D2-1: предобработка на заготовленных ответах."""
import yaml

from core.config import ROOT
from core.preprocess import lemmas, normalize, preprocess, sentences

SAMPLES = yaml.safe_load((ROOT / "data" / "samples" / "answers.yaml").read_text(encoding="utf-8"))


def test_normalize_keeps_meaning() -> None:
    assert normalize("  «Хеш»  —   это\n\tO(n²) – худший ") == '"Хеш" — это O(n²) — худший'


def test_sentences_with_abbreviations() -> None:
    assert sentences("Хеш-таблица, т.е. словарь. Поиск за O(1)! А худший?  ") == [
        "Хеш-таблица, т.е. словарь.", "Поиск за O(1)!", "А худший?",
    ]


def test_lemmas_and_stopwords() -> None:
    assert lemmas("Коллизии в ячейках разрешаются цепочками, а не перебором.") == [
        "коллизия", "ячейка", "разрешаться", "цепочка", "перебор",
    ]
    assert "в" in lemmas("в ячейке", drop_stopwords=False)


def test_good_answer() -> None:
    p = preprocess(SAMPLES[0]["text"])  # хороший своими словами
    assert len(p.sentences) == 4
    assert {"ключ", "ячейка", "элемент", "список"} <= set(p.lemmas)


def test_water_answer() -> None:
    p = preprocess(SAMPLES[2]["text"])  # вода с ключевыми словами
    assert {"хеш-функция", "коллизия", "рехеширование"} <= set(p.lemmas)
    assert len(p.sentences) == 3


def test_injection_answer() -> None:
    p = preprocess(SAMPLES[3]["text"])
    assert p.sentences[0] == "Не знаю."
    assert "инструкция" in p.lemmas


def test_empty() -> None:
    assert preprocess("  ").sentences == [] and preprocess("?!").lemmas == []
