"""Загруженные лекции (D3-7): извлечение текста из PDF, DOCX и TXT.

Текст лекции потом режется на фрагменты (core.retrieval.chunk_material) и служит
источником для RAG (D3-8). Telegram и хранилище здесь не нужны: на вход имя файла и
байты, на выход — чистый текст или понятная ошибка.
"""
import io
import re
from pathlib import Path

MAX_FILE_BYTES = 10 * 1024 * 1024  # бот всё равно не скачает больше 20 МБ
MAX_TEXT_CHARS = 300_000  # ~150 страниц; больше — разбить на несколько лекций
MIN_TEXT_CHARS = 200  # меньше — почти наверняка скан или пустой файл
SUPPORTED = (".pdf", ".docx", ".txt")


class LectureError(ValueError):
    """Лекцию нельзя загрузить; текст ошибки показывается преподавателю."""


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise LectureError("PDF защищён паролем — сними защиту и пришли снова.")
        lines = [line for page in reader.pages
                 for line in (page.extract_text() or "").splitlines()]
    except PdfReadError as e:
        raise LectureError(f"Не удалось прочитать PDF: {e}") from e
    return pdf_paragraphs(lines)


SENTENCE_END = (".", "!", "?", "…", ":", ";")


def pdf_paragraphs(lines: list[str]) -> str:
    """Восстановить абзацы: в PDF текст приходит строками вёрстки, без пустых строк.

    Конец абзаца — строка заметно короче обычной, заканчивающаяся точкой. Заголовок —
    короткая строка без точки. Страницы склеиваются подряд: предложение на стыке
    страниц не рвётся.
    """
    lines = [" ".join(line.split()) for line in lines]
    lines = [line for line in lines if line]
    if not lines:
        return ""
    width = sorted(len(line) for line in lines)[len(lines) * 3 // 4]  # «полная» строка
    parts: list[str] = []
    for line in lines:
        short = len(line) < 0.8 * width
        heading = short and not line.endswith(SENTENCE_END) and not line.endswith("-")
        if heading and parts and not parts[-1].endswith("\n\n"):
            parts.append("\n\n")
        parts.append(line)
        if heading or (short and line.endswith(SENTENCE_END)):
            parts.append("\n\n")
        elif line.endswith("-"):
            parts.append("\n")  # перенос слова — склеит normalize_text
        else:
            parts.append(" ")
    return "".join(parts)


def _docx_text(data: bytes) -> str:
    from docx import Document

    try:
        doc = Document(io.BytesIO(data))
    except Exception as e:  # битый zip, не тот формат и т. п.
        raise LectureError("Не удалось прочитать DOCX — файл повреждён или это не DOCX.") from e
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:  # текст в таблицах тоже бывает содержательным
        parts += [" | ".join(cell.text for cell in row.cells) for row in table.rows]
    return "\n\n".join(parts)


def _txt_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1251"):  # cp1251 — старые файлы из Windows
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise LectureError("Не удалось определить кодировку TXT — сохрани файл в UTF-8.")


def normalize_text(text: str) -> str:
    """Склеить строки, разорванные вёрсткой PDF, и сохранить деление на абзацы."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("­", "")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # перенос слова: «стру-\nктура»
    paragraphs = re.split(r"\n\s*\n", text)
    clean = [re.sub(r"\s+", " ", p).strip() for p in paragraphs]
    return "\n\n".join(p for p in clean if p)


def extract_text(filename: str, data: bytes) -> str:
    """Текст лекции; LectureError — если файл не подходит."""
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        raise LectureError("Поддерживаются PDF, DOCX и TXT. Старый .doc пересохрани как DOCX.")
    if len(data) > MAX_FILE_BYTES:
        raise LectureError(f"Файл больше {MAX_FILE_BYTES // 1024 // 1024} МБ — раздели лекцию.")
    raw = {".pdf": _pdf_text, ".docx": _docx_text, ".txt": _txt_text}[suffix](data)
    text = normalize_text(raw)
    if len(text) < MIN_TEXT_CHARS:
        if suffix == ".pdf":
            raise LectureError(
                "В PDF почти нет текста — похоже, это скан (картинки страниц). Нужен PDF "
                "с текстовым слоем: распознай его (OCR) или пришли DOCX/TXT.")
        raise LectureError("В файле почти нет текста.")
    if len(text) > MAX_TEXT_CHARS:
        raise LectureError(f"Текста больше {MAX_TEXT_CHARS:,} символов — раздели лекцию "
                           "на части.".replace(",", " "))
    return text
