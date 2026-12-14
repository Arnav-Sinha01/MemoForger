"""Every supported format is generated on the fly, so no binary fixtures live in the repo."""

from pathlib import Path

import pytest

from ingestion_engine import DocumentIngestor, EmptyDocumentError, IngestionError, UnsupportedFormatError
from tests.conftest import SAMPLE_TEXT


@pytest.fixture
def ingestor():
    return DocumentIngestor(chunk_size=40, overlap=8)


def _all_text(chunks):
    return " ".join(c.text for c in chunks)


def test_txt(tmp_path: Path, ingestor):
    f = tmp_path / "notes.txt"
    f.write_text(SAMPLE_TEXT * 3, encoding="utf-8")
    chunks = ingestor.ingest(f)
    assert len(chunks) >= 2
    assert all(c.total_chunks == len(chunks) for c in chunks)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert "chloroplasts" in _all_text(chunks)


def test_docx(tmp_path: Path, ingestor):
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    doc.add_heading("Photosynthesis", level=1)
    for sentence in SAMPLE_TEXT.split(". "):
        doc.add_paragraph(sentence)
    f = tmp_path / "lecture.docx"
    doc.save(f)
    assert "Calvin cycle" in _all_text(ingestor.ingest(f))


def test_pptx(tmp_path: Path, ingestor):
    pptx = pytest.importorskip("pptx")
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Light reactions"
    slide.placeholders[1].text = SAMPLE_TEXT
    f = tmp_path / "slides.pptx"
    prs.save(f)
    assert "thylakoid" in _all_text(ingestor.ingest(f))


def test_xlsx(tmp_path: Path, ingestor):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Organelles"
    ws.append(["Organelle", "Function"])
    ws.append(["Chloroplast", "Photosynthesis"])
    ws.append(["Mitochondrion", "Cellular respiration"])
    f = tmp_path / "table.xlsx"
    wb.save(f)
    text = _all_text(ingestor.ingest(f))
    assert "Mitochondrion" in text and "Cellular respiration" in text


def test_pdf(tmp_path: Path, ingestor):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    page = doc.new_page()
    y = 72
    for sentence in SAMPLE_TEXT.split(". "):
        page.insert_text((72, y), sentence, fontsize=11)
        y += 18
    f = tmp_path / "notes.pdf"
    doc.save(f)
    doc.close()
    assert "Calvin" in _all_text(ingestor.ingest(f))


def test_unsupported_extension(tmp_path: Path, ingestor):
    f = tmp_path / "image.png"
    f.write_bytes(b"\x89PNG")
    with pytest.raises(UnsupportedFormatError):
        ingestor.ingest(f)


def test_empty_text_file_is_rejected(tmp_path: Path, ingestor):
    f = tmp_path / "empty.txt"
    f.write_text("   \n\n  ", encoding="utf-8")
    with pytest.raises((EmptyDocumentError, IngestionError)):
        ingestor.ingest(f)
