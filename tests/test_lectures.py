"""D3-7, D3-8: извлечение текста лекций, хранение, RAG по загруженной лекции."""
import io
from pathlib import Path

import pytest
from docx import Document
from pypdf import PdfWriter

from core.lectures import LectureError, extract_text, normalize_text, pdf_paragraphs
from core.models import LectureSource, LLMAssessment
from core.questions import load_question
from core.retrieval import chunk_material, reread_hints, select_context
from storage import Storage

QUESTION = load_question(Path(__file__).parent / "fixtures" / "questions" / "hash_table.yaml")
LECTURE = (
    "Лекция 5. Хеш-таблицы.\n\n"
    "Хеш-функция отображает ключ в номер ячейки массива. Хорошая хеш-функция распределяет "
    "ключи равномерно.\n\n"
    "Коллизия — ситуация, когда два разных ключа попали в одну ячейку. Коллизии разрешают "
    "методом цепочек: в ячейке хранится связный список.\n\n"
    "Коэффициент заполнения равен отношению числа элементов к числу ячеек. Когда он "
    "превышает порог, таблицу увеличивают вдвое и выполняют рехеширование.\n\n"
    "Отдельно отметим тему сортировок, которая будет на следующей лекции."
)


def text_pdf(text: str) -> bytes:
    """Минимальный PDF с текстовым слоем (латиница: стандартный шрифт без кириллицы)."""
    stream = "BT /F1 10 Tf 40 800 Td 12 TL " + " ".join(
        f"({line}) '" for line in text.split("\n")) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        ("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>"),
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n"
            "%%EOF").encode()
    return out


# ----------------------------------------------------------------- извлечение


def test_txt_utf8_and_cp1251() -> None:
    assert "Коллизия" in extract_text("l.txt", LECTURE.encode("utf-8"))
    assert "Коллизия" in extract_text("l.TXT", LECTURE.encode("cp1251"))


def test_docx_paragraphs_and_tables() -> None:
    doc = Document()
    for p in LECTURE.split("\n\n"):
        doc.add_paragraph(p)
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = "Поиск", "O(1) в среднем"
    buf = io.BytesIO()
    doc.save(buf)
    text = extract_text("lecture.docx", buf.getvalue())
    assert "методом цепочек" in text and "Поиск | O(1) в среднем" in text
    assert len(chunk_material(text)) >= 4


def test_pdf_with_text_layer() -> None:
    lines = [f"Line {i}: a hash function maps a key to a bucket index." for i in range(8)]
    text = extract_text("lecture.pdf", text_pdf("\n".join(lines)))
    assert "hash function maps a key" in text and "Line 7" in text


def test_scanned_pdf_is_explained() -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)  # как скан: страниц есть, текста нет
    buf = io.BytesIO()
    writer.write(buf)
    with pytest.raises(LectureError, match="скан"):
        extract_text("scan.pdf", buf.getvalue())


@pytest.mark.parametrize(("name", "data", "match"), [
    ("old.doc", b"x" * 500, "DOCX"),
    ("bad.docx", b"not a zip" * 50, "повреждён"),
    ("bad.pdf", b"not a pdf" * 50, "PDF"),
    ("short.txt", "Мало текста.".encode(), "почти нет текста"),
])
def test_bad_files(name: str, data: bytes, match: str) -> None:
    with pytest.raises(LectureError, match=match):
        extract_text(name, data)


def test_normalize_joins_pdf_lines() -> None:
    raw = "Хеш-таблица хранит па-\nры ключ —\nзначение.\n\n\nНовый   абзац."
    assert normalize_text(raw) == "Хеш-таблица хранит пары ключ — значение.\n\nНовый абзац."


# ----------------------------------------------------------------- хранение


def test_storage_lectures_by_topic() -> None:
    db = Storage(":memory:", b"s")
    chunks = chunk_material(LECTURE)
    lecture_id = db.add_lecture("Структуры данных", "lec5.pdf", LECTURE, chunks, None)
    db.add_lecture("Алгоритмы", "other.txt", "Текст " * 50, ["Текст"], None)
    [info] = [i for i in db.lectures() if i.lecture_id == lecture_id]
    assert (info.chunks, info.chars) == (len(chunks), len(LECTURE))
    [source] = db.lecture_sources("Структуры данных")
    assert source.title == "lec5.pdf" and source.chunks == chunks
    assert db.delete_lecture(lecture_id) and not db.delete_lecture(lecture_id)
    assert db.lecture_sources("Структуры данных") == []
    assert db.conn.execute("SELECT COUNT(*) FROM lecture_chunks WHERE lecture_id = ?",
                           (lecture_id,)).fetchone()[0] == 0  # фрагменты удалены каскадом


# ----------------------------------------------------------------- RAG (D3-8)

SOURCE = LectureSource(title="lec5.pdf", chunks=chunk_material(LECTURE))


def test_context_keeps_material_and_adds_lecture_quotes() -> None:
    ctx = select_context(QUESTION, "Коллизии разрешают цепочками", use_embeddings=False,
                         lectures=[SOURCE])
    assert ctx.startswith(QUESTION.material.strip())  # конспект вопроса — целиком
    assert "Фрагменты лекции курса:" in ctx and "[lec5.pdf]" in ctx
    assert "методом цепочек" in ctx


def test_reread_quotes_uploaded_lecture() -> None:
    llm = LLMAssessment(
        concepts=[{"id": c.id, "status": "covered"} for c in QUESTION.concepts
                  if c.id != "load_factor"] + [{"id": "load_factor", "status": "missing"}],
        criteria={"C": 0.8, "R": 1, "L": 0.8, "D": 0.8, "A": 0}, bloom_level="понимание",
        feedback_student="…", confidence=0.9,
    )
    [hint] = reread_hints(QUESTION, llm, use_embeddings=False, lectures=[SOURCE])
    assert hint.source == "lec5.pdf" and "Коэффициент заполнения равен" in hint.text
    [plain] = reread_hints(QUESTION, llm, use_embeddings=False)  # без лекции — из YAML
    assert plain.source == ""


def test_pdf_paragraphs_from_layout_lines() -> None:
    lines = [
        "Хеш-таблицы",  # заголовок
        "Хеш-функция за константное время вычисляет по ключу индекс",
        "ячейки массива, поэтому поиск не требует перебора всех элемен-",
        "тов таблицы. Это главное свойство.",  # короткая с точкой — конец абзаца
        "Коллизии неизбежны, потому что ключей больше, чем ячеек, и их",
        "--- конец страницы, абзац продолжается на следующей ---",
        "разрешают цепочками.",
    ]
    text = normalize_text(pdf_paragraphs(lines))
    paragraphs = text.split("\n\n")
    assert paragraphs[0] == "Хеш-таблицы"
    assert "элементов таблицы. Это главное свойство." in paragraphs[1]  # перенос склеен
    assert paragraphs[2].startswith("Коллизии неизбежны") and "цепочками." in paragraphs[2]
