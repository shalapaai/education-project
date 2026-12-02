"""Предобработка текста (статья, этап 1): нормализация, предложения, лемматизация.

Предложения нужны для семантического сопоставления (D2-2): каждое понятие ищется
в каждом предложении ответа. Леммы — для бейзлайна по ключевым словам (D4-2).
"""
import re
from dataclasses import dataclass
from functools import lru_cache

import pymorphy3
import razdel

# Служебные части речи: предлоги, союзы, частицы, междометия, местоимения-существительные
STOP_POS = {"PREP", "CONJ", "PRCL", "INTJ", "NPRO"}
STOP_LEMMAS = {"быть", "это", "весь", "который", "такой", "так", "тот", "этот", "свой"}
MIN_SENTENCE_CHARS = 3

_QUOTES = str.maketrans({"«": '"', "»": '"', "„": '"', "“": '"', "”": '"', "’": "'", "‘": "'"})
_DASHES = re.compile(r"[‐‑‒–—―]")
_SPACES = re.compile(r"\s+")
_WORD = re.compile(r"[a-zа-яё0-9]", re.IGNORECASE)


@lru_cache(maxsize=1)
def _morph() -> pymorphy3.MorphAnalyzer:
    return pymorphy3.MorphAnalyzer()  # загрузка словарей ~0.5 с — один раз


def normalize(text: str) -> str:
    """Единые кавычки и тире, без лишних пробелов. Регистр и символы вроде O(n²) не трогаем."""
    text = _DASHES.sub("—", text.translate(_QUOTES))
    return _SPACES.sub(" ", text).strip()


def sentences(text: str) -> list[str]:
    return [
        s.text.strip() for s in razdel.sentenize(normalize(text))
        if len(s.text.strip()) >= MIN_SENTENCE_CHARS
    ]


@lru_cache(maxsize=50_000)
def _parse(word: str) -> tuple[str, str | None]:
    p = _morph().parse(word)[0]
    return p.normal_form, p.tag.POS


def lemmas(text: str, drop_stopwords: bool = True) -> list[str]:
    """Леммы значимых слов: «коллизиями» → «коллизия», служебные слова отброшены."""
    result = []
    for token in razdel.tokenize(normalize(text).lower().replace("ё", "е")):
        word = token.text
        if not _WORD.search(word):
            continue  # пунктуация
        lemma, pos = _parse(word)
        if drop_stopwords and (pos in STOP_POS or lemma in STOP_LEMMAS):
            continue
        result.append(lemma)
    return result


@dataclass(frozen=True)
class Preprocessed:
    text: str
    sentences: list[str]
    lemmas: list[str]


def preprocess(text: str) -> Preprocessed:
    clean = normalize(text)
    return Preprocessed(text=clean, sentences=sentences(clean), lemmas=lemmas(clean))
