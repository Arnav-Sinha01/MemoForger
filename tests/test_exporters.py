import csv
import json
import zipfile

import pytest

from exporters import EXPORTERS, CardRecord, ExportEngine, SummaryRecord, sanitize_llm_text
from vlm_pipeline import Flashcard


@pytest.fixture
def pack():
    cards = [
        CardRecord(
            card=Flashcard("What is ATP?", "The cell's energy currency.", "easy", ["Biology", "#energy"]),
            source_file="bio/notes.pdf",
            chunk_index=0,
        ),
        CardRecord(
            card=Flashcard('{"question": "Where is the stroma?"}', "```Inside the chloroplast```", "hard"),
            source_file="bio/notes.pdf",
            chunk_index=1,
        ),
    ]
    summaries = [SummaryRecord(source_file="bio/notes.pdf", chunk_index=0, summary="Summary: ATP stores energy.")]
    return cards, summaries


def test_records_sanitize_model_artifacts(pack):
    cards, _ = pack
    assert cards[1].question == "Where is the stroma?"
    assert cards[1].answer == "Inside the chloroplast"
    assert cards[0].tags == ["biology", "energy"]
    assert sanitize_llm_text("Answer: 42") == "42"


def test_json_export(tmp_path, pack):
    out = tmp_path / "p.json"
    ExportEngine.export_json(*pack, str(out))
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["total_cards"] == 2 and data["total_summaries"] == 1
    assert data["cards"][0]["front"] == "What is ATP?"


def test_csv_export(tmp_path, pack):
    out = tmp_path / "p.csv"
    ExportEngine.export_csv(*pack, str(out))
    rows = list(csv.reader(out.open(encoding="utf-8-sig")))
    flat = " ".join(" ".join(r) for r in rows)
    assert "What is ATP?" in flat and "Inside the chloroplast" in flat


def test_anki_export_is_a_valid_package(tmp_path, pack):
    pytest.importorskip("genanki")
    out = tmp_path / "p.apkg"
    ExportEngine.export_anki(*pack, str(out))
    with zipfile.ZipFile(out) as z:
        assert any(name.startswith("collection.anki2") for name in z.namelist())


def test_docx_export(tmp_path, pack):
    docx = pytest.importorskip("docx")
    out = tmp_path / "p.docx"
    ExportEngine.export_docx(*pack, str(out))
    text = "\n".join(p.text for p in docx.Document(str(out)).paragraphs)
    assert "What is ATP?" in text


def test_pptx_export(tmp_path, pack):
    pptx = pytest.importorskip("pptx")
    out = tmp_path / "p.pptx"
    ExportEngine.export_pptx(*pack, str(out))
    prs = pptx.Presentation(str(out))
    text = " ".join(sh.text_frame.text for s in prs.slides for sh in s.shapes if sh.has_text_frame)
    assert "What is ATP?" in text


def test_pdf_export(tmp_path, pack):
    fitz = pytest.importorskip("fitz")
    out = tmp_path / "p.pdf"
    ExportEngine.export_pdf(*pack, str(out))
    with fitz.open(str(out)) as doc:
        assert "What is ATP?" in "".join(page.get_text() for page in doc)


def test_registry_covers_every_format():
    assert set(EXPORTERS) == {"json", "csv", "apkg", "docx", "pptx", "pdf"}
