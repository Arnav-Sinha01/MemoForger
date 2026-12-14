"""
exporters.py: UI-free export engine for MemoForge study packs.

Turns generated flashcards and summaries into JSON, CSV, Anki (.apkg), DOCX, PPTX and PDF.
Shared by the desktop Verification Hub (Tk) and the REST API (api.py), and fully unit-tested
without a display.
"""

from __future__ import annotations

import csv
import json
import logging
import random
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

try:
    import genanki  # type: ignore

    _GENANKI_AVAILABLE = True
except ImportError:  # optional dependency
    genanki = None  # type: ignore
    _GENANKI_AVAILABLE = False

from vlm_pipeline import Flashcard

logger = logging.getLogger(__name__)


def sanitize_llm_text(text: str) -> str:
    """Remove common model-formatting artifacts from visible/exported text."""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""

    candidate = cleaned.strip()
    if candidate.startswith("{") and candidate.endswith("}"):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                for key in ("question", "answer", "summary", "front", "back", "text", "content", "note"):
                    value = parsed.get(key)
                    if isinstance(value, str) and value.strip():
                        cleaned = value.strip()
                        break
            elif isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                first = parsed[0]
                for key in ("question", "answer", "summary", "front", "back", "text", "content", "note"):
                    value = first.get(key)
                    if isinstance(value, str) and value.strip():
                        cleaned = value.strip()
                        break
        except Exception:
            pass

    cleaned = re.sub(r"```(?:json)?|```", " ", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.replace("\\n", " ").replace("\\t", " ")
    cleaned = re.sub(r"^\s*(?:question|answer|summary|q|a)\s*[:\-]\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^\s*(?:json|output)\s*[:\-]\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(
        r"\{?\s*\"?(?:question|answer|summary|flashcards|difficulty|tags|front|back|note|output|json)\"?\s*:\s*\"?[^{}]{0,260}\"?\s*\}?",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\"[A-Za-z_][A-Za-z0-9_\-\s]{0,30}\"?\s*:\s*", "", cleaned)
    cleaned = re.sub(r"\b(?:question|answer|summary|front|back)\b\s*:\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = cleaned.strip("`").strip().strip('"').strip("'").strip()
    cleaned = re.sub(r"^[\[\{]+", "", cleaned)
    cleaned = re.sub(r"[\]\}]+$", "", cleaned)
    cleaned = cleaned.replace("{", " ").replace("}", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def sanitize_tag_text(tag: str) -> str:
    cleaned = sanitize_llm_text(tag).lstrip("#")
    cleaned = re.sub(r"[^\w\s\-]", "", cleaned, flags=re.UNICODE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned[:40]


# ============================================================
# Internal data model
# ============================================================


@dataclass
class CardRecord:
    """
    Mutable wrapper around a Flashcard that tracks edit/delete state.
    The verification grid works entirely with these records, never the
    raw Flashcard objects directly, so mutations never corrupt the source.
    """

    card: Flashcard
    source_file: str
    chunk_index: int
    deleted: bool = False

    # Live-editable copies (diverge from card after user edits)
    question: str = field(init=False)
    answer: str = field(init=False)
    tags: list[str] = field(init=False)
    difficulty: str = field(init=False)

    def __post_init__(self) -> None:
        self.question = sanitize_llm_text(self.card.question)
        self.answer = sanitize_llm_text(self.card.answer)
        self.tags = [sanitize_tag_text(tag) for tag in list(self.card.tags)]
        self.tags = [tag for tag in self.tags if tag]
        self.difficulty = self.card.difficulty or "medium"

    def to_flashcard(self) -> Flashcard:
        """Return a new Flashcard reflecting any edits."""
        return Flashcard(
            question=self.question,
            answer=self.answer,
            difficulty=self.difficulty,
            tags=self.tags,
            source_chunk_index=self.chunk_index,
        )

    @property
    def source_name(self) -> str:
        return Path(self.source_file).name


@dataclass
class SummaryRecord:
    source_file: str
    chunk_index: int
    summary: str

    @property
    def source_name(self) -> str:
        return Path(self.source_file).name


class ExportEngine:
    """Stateless file-export helpers for cards and summaries."""

    @staticmethod
    def _clean_card(card: CardRecord) -> dict[str, object]:
        tags = []
        seen = set()
        for tag in card.tags:
            cleaned_tag = sanitize_tag_text(tag)
            if cleaned_tag and cleaned_tag not in seen:
                seen.add(cleaned_tag)
                tags.append(cleaned_tag)
        difficulty = str(card.difficulty or "medium").strip().lower()
        if difficulty not in {"easy", "medium", "hard"}:
            difficulty = "medium"
        return {
            "question": sanitize_llm_text(card.question),
            "answer": sanitize_llm_text(card.answer),
            "difficulty": difficulty,
            "tags": tags,
            "source_file": card.source_file,
            "source_name": card.source_name,
            "chunk_index": card.chunk_index,
        }

    @staticmethod
    def _clean_summary(summary: SummaryRecord) -> dict[str, object]:
        return {
            "source_file": summary.source_file,
            "source_name": summary.source_name,
            "chunk_index": summary.chunk_index,
            "summary": sanitize_llm_text(summary.summary),
        }

    @staticmethod
    def _build_export_lines(cards: list[CardRecord], summaries: list[SummaryRecord]) -> list[str]:
        cards_clean = [ExportEngine._clean_card(card) for card in cards]
        summaries_clean = [ExportEngine._clean_summary(summary) for summary in summaries]

        lines: list[str] = []
        lines.append("MemoForge Export")
        lines.append(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
        lines.append("")

        if summaries_clean:
            lines.append("Summaries")
            lines.append("=========")
            for idx, summary in enumerate(summaries_clean, start=1):
                lines.append(f"{idx}. {summary['source_name']} (chunk {summary['chunk_index']})")
                lines.extend([part for part in str(summary["summary"]).splitlines() if part.strip()])
                lines.append("")

        if cards_clean:
            lines.append("Flashcards")
            lines.append("==========")
            for idx, card in enumerate(cards_clean, start=1):
                lines.append(f"{idx}. Q: {card['question']}")
                lines.append(f"   A: {card['answer']}")
                lines.append(f"   Difficulty: {card['difficulty']}")
                if card["tags"]:
                    lines.append(f"   Tags: {', '.join(card['tags'])}")
                lines.append(f"   Source: {card['source_name']} (chunk {card['chunk_index']})")
                lines.append("")

        if not cards and not summaries:
            lines.append("No generated content to export.")

        return lines

    @staticmethod
    def export_json(cards: list[CardRecord], summaries: list[SummaryRecord], path: str) -> None:
        cards_clean = [ExportEngine._clean_card(card) for card in cards]
        summaries_clean = [ExportEngine._clean_summary(summary) for summary in summaries]
        sources = sorted(
            {str(r["source_file"]) for r in cards_clean} | {str(s["source_file"]) for s in summaries_clean}
        )
        payload = {
            "memoforge_version": "4",
            "export_sources": sources,
            "total_cards": len(cards_clean),
            "total_summaries": len(summaries_clean),
            "summaries": [
                {
                    "source_file": s["source_file"],
                    "chunk_index": s["chunk_index"],
                    "summary": s["summary"],
                }
                for s in summaries_clean
            ],
            "cards": [
                {
                    "front": r["question"],
                    "back": r["answer"],
                    "difficulty": r["difficulty"],
                    "tags": r["tags"],
                    "source_file": r["source_file"],
                    "chunk_index": r["chunk_index"],
                }
                for r in cards_clean
            ],
        }
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
        logger.info("JSON exported: %d cards, %d summaries -> %s", len(cards_clean), len(summaries_clean), path)

    @staticmethod
    def export_csv(cards: list[CardRecord], summaries: list[SummaryRecord], path: str) -> None:
        _ = summaries
        cards_clean = [ExportEngine._clean_card(card) for card in cards]
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh, delimiter=",", quoting=csv.QUOTE_MINIMAL)
            writer.writerow(["Front", "Back", "Difficulty", "Tags", "Source", "Chunk"])
            for r in cards_clean:
                writer.writerow(
                    [
                        r["question"],
                        r["answer"],
                        r["difficulty"],
                        "; ".join(r["tags"]),
                        r["source_file"],
                        r["chunk_index"],
                    ]
                )
        logger.info("CSV exported: %d cards -> %s", len(cards_clean), path)

    @staticmethod
    def export_anki(cards: list[CardRecord], summaries: list[SummaryRecord], path: str) -> None:
        _ = summaries
        cards_clean = [ExportEngine._clean_card(card) for card in cards]
        if not _GENANKI_AVAILABLE:
            raise ImportError(
                "The 'genanki' library is required for Anki export.\nInstall it with:  pip install genanki"
            )

        model = genanki.Model(
            1_607_392_319,
            "MemoForge Basic",
            fields=[{"name": "Front"}, {"name": "Back"}],
            templates=[
                {
                    "name": "Card 1",
                    "qfmt": "{{Front}}",
                    "afmt": "{{FrontSide}}<hr id='answer'>{{Back}}",
                }
            ],
            css=".card { font-family: 'Trebuchet MS', sans-serif; font-size: 18px; text-align: left; }",
        )

        deck = genanki.Deck(random.randrange(1 << 30, 1 << 31), "MemoForge Export")
        for r in cards_clean:
            deck.add_note(
                genanki.Note(
                    model=model,
                    fields=[str(r["question"]), str(r["answer"])],
                    tags=[str(t).replace(" ", "_") for t in list(r["tags"])],
                )
            )
        genanki.Package(deck).write_to_file(path)
        logger.info("Anki .apkg exported: %d cards -> %s", len(cards_clean), path)

    @staticmethod
    def export_docx(cards: list[CardRecord], summaries: list[SummaryRecord], path: str) -> None:
        cards_clean = [ExportEngine._clean_card(card) for card in cards]
        summaries_clean = [ExportEngine._clean_summary(summary) for summary in summaries]
        try:
            from docx import Document
            from docx.shared import Pt
        except ImportError as exc:
            raise ImportError(
                "python-docx is required for DOCX export.\nInstall it with: pip install python-docx"
            ) from exc

        document = Document()
        document.add_heading("MemoForge Study Notes", level=1)
        meta = document.add_paragraph(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
        if meta.runs:
            meta.runs[0].font.size = Pt(10)
        document.add_paragraph("")

        if summaries_clean:
            document.add_heading("Summaries", level=2)
            for summary in summaries_clean:
                document.add_heading(f"{summary['source_name']} - chunk {summary['chunk_index']}", level=3)
                summary_text = sanitize_llm_text(str(summary["summary"]))
                sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", summary_text) if s.strip()]
                if len(sentences) <= 1:
                    document.add_paragraph(summary_text)
                else:
                    intro = document.add_paragraph("Key points:")
                    if intro.runs:
                        intro.runs[0].bold = True
                    for sentence in sentences:
                        document.add_paragraph(sentence, style="List Bullet")
                document.add_paragraph("")

        if cards_clean:
            document.add_heading("Flashcards", level=2)
            for idx, card in enumerate(cards_clean, start=1):
                document.add_heading(f"Card {idx}", level=3)
                q_para = document.add_paragraph()
                q_para.add_run("Question: ").bold = True
                q_para.add_run(str(card["question"]))

                a_para = document.add_paragraph()
                a_para.add_run("Answer: ").bold = True
                a_para.add_run(str(card["answer"]))

                d_para = document.add_paragraph()
                d_para.add_run("Difficulty: ").bold = True
                d_para.add_run(str(card["difficulty"]).title())
                if card["tags"]:
                    t_para = document.add_paragraph()
                    t_para.add_run("Tags: ").bold = True
                    t_para.add_run(", ".join([f"#{tag}" for tag in list(card["tags"])]))
                s_para = document.add_paragraph()
                s_para.add_run("Source: ").bold = True
                s_para.add_run(f"{card['source_name']} (chunk {card['chunk_index']})")
                document.add_paragraph("")

        if not cards and not summaries:
            document.add_paragraph("No generated content to export.")

        document.save(path)
        logger.info("DOCX exported: %d cards, %d summaries -> %s", len(cards_clean), len(summaries_clean), path)

    @staticmethod
    def export_pptx(cards: list[CardRecord], summaries: list[SummaryRecord], path: str) -> None:
        cards_clean = [ExportEngine._clean_card(card) for card in cards]
        summaries_clean = [ExportEngine._clean_summary(summary) for summary in summaries]
        try:
            from pptx import Presentation
            from pptx.dml.color import RGBColor
            from pptx.enum.text import PP_ALIGN
            from pptx.util import Inches, Pt
        except ImportError as exc:
            raise ImportError(
                "python-pptx is required for PPTX export.\nInstall it with: pip install python-pptx"
            ) from exc

        def _rgb(hex_color: str) -> RGBColor:
            value = hex_color.strip().lstrip("#")
            return RGBColor(int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))

        def _truncate(text: str, max_chars: int) -> str:
            clean = sanitize_llm_text(text)
            if len(clean) <= max_chars:
                return clean
            return clean[: max_chars - 3].rstrip() + "..."

        def _set_slide_bg(slide, hex_color: str) -> None:
            fill = slide.background.fill
            fill.solid()
            fill.fore_color.rgb = _rgb(hex_color)

        def _add_textbox(slide, left: float, top: float, width: float, height: float):
            return slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))

        def _add_section_slide(title: str, subtitle: str) -> None:
            slide = presentation.slides.add_slide(presentation.slide_layouts[6])
            _set_slide_bg(slide, "#F8FAFF")

            ribbon = slide.shapes.add_shape(1, Inches(0), Inches(0), Inches(13.33), Inches(0.7))
            ribbon.fill.solid()
            ribbon.fill.fore_color.rgb = _rgb("#1F4E9E")
            ribbon.line.fill.background()

            box = _add_textbox(slide, 0.6, 0.1, 10.8, 0.45)
            tf = box.text_frame
            tf.clear()
            p = tf.paragraphs[0]
            p.text = title
            p.font.size = Pt(28)
            p.font.bold = True
            p.font.color.rgb = _rgb("#FFFFFF")

            box = _add_textbox(slide, 0.9, 1.2, 11.8, 1.0)
            tf = box.text_frame
            tf.clear()
            p = tf.paragraphs[0]
            p.text = subtitle
            p.font.size = Pt(20)
            p.font.color.rgb = _rgb("#243248")

        presentation = Presentation()
        presentation.slide_width = Inches(13.33)
        presentation.slide_height = Inches(7.5)

        # Title slide
        title_slide = presentation.slides.add_slide(presentation.slide_layouts[0])
        _set_slide_bg(title_slide, "#0F1B2E")
        title_slide.shapes.title.text = "MemoForge Study Deck"
        title_slide.shapes.title.text_frame.paragraphs[0].font.size = Pt(44)
        title_slide.shapes.title.text_frame.paragraphs[0].font.bold = True
        title_slide.shapes.title.text_frame.paragraphs[0].font.color.rgb = _rgb("#FFFFFF")
        if len(title_slide.placeholders) > 1:
            title_slide.placeholders[1].text = (
                f"{len(cards_clean)} flashcards | {len(summaries_clean)} summaries\n"
                f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}"
            )
            para = title_slide.placeholders[1].text_frame.paragraphs[0]
            para.font.size = Pt(19)
            para.font.color.rgb = _rgb("#C9D6EC")

        if summaries_clean:
            _add_section_slide(
                "Summaries",
                "High-level notes generated from your source material.",
            )

        for summary in summaries_clean:
            slide = presentation.slides.add_slide(presentation.slide_layouts[6])
            _set_slide_bg(slide, "#FFFFFF")

            top_bar = slide.shapes.add_shape(1, Inches(0), Inches(0), Inches(13.33), Inches(0.65))
            top_bar.fill.solid()
            top_bar.fill.fore_color.rgb = _rgb("#1F4E9E")
            top_bar.line.fill.background()

            heading = _add_textbox(slide, 0.5, 0.1, 12.3, 0.45)
            tf = heading.text_frame
            tf.clear()
            p = tf.paragraphs[0]
            p.text = f"Summary: {summary['source_name']} (chunk {summary['chunk_index']})"
            p.font.size = Pt(21)
            p.font.bold = True
            p.font.color.rgb = _rgb("#FFFFFF")

            body_shape = slide.shapes.add_shape(1, Inches(0.5), Inches(1.0), Inches(12.3), Inches(5.9))
            body_shape.fill.solid()
            body_shape.fill.fore_color.rgb = _rgb("#F4F7FC")
            body_shape.line.color.rgb = _rgb("#D4DFEF")
            body_shape.line.width = Pt(1.2)

            body_tf = body_shape.text_frame
            body_tf.clear()
            body_tf.word_wrap = True
            summary_text = _truncate(str(summary["summary"]), 1800)
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", summary_text) if s.strip()]
            if not sentences:
                sentences = [summary_text]
            for idx, sentence in enumerate(sentences[:8]):
                para = body_tf.paragraphs[0] if idx == 0 else body_tf.add_paragraph()
                para.text = sentence
                para.level = 0
                para.font.size = Pt(20)
                para.font.color.rgb = _rgb("#243248")
                para.space_after = Pt(8)

        if cards_clean:
            _add_section_slide(
                "Flashcards",
                "Each slide contains one question-answer pair for quick revision.",
            )

        for idx, card in enumerate(cards_clean, start=1):
            slide = presentation.slides.add_slide(presentation.slide_layouts[6])
            _set_slide_bg(slide, "#FFFFFF")

            header = slide.shapes.add_shape(1, Inches(0), Inches(0), Inches(13.33), Inches(0.62))
            header.fill.solid()
            header.fill.fore_color.rgb = _rgb("#123A73")
            header.line.fill.background()

            header_text = _add_textbox(slide, 0.5, 0.08, 12.3, 0.4)
            tf = header_text.text_frame
            tf.clear()
            p = tf.paragraphs[0]
            p.text = f"Flashcard {idx}"
            p.font.bold = True
            p.font.size = Pt(20)
            p.font.color.rgb = _rgb("#FFFFFF")

            question_box = slide.shapes.add_shape(1, Inches(0.6), Inches(0.95), Inches(12.1), Inches(2.35))
            question_box.fill.solid()
            question_box.fill.fore_color.rgb = _rgb("#EAF2FF")
            question_box.line.color.rgb = _rgb("#BFD3F3")
            question_box.line.width = Pt(1.0)

            q_tf = question_box.text_frame
            q_tf.clear()
            q_tf.word_wrap = True
            q_label = q_tf.paragraphs[0]
            q_label.text = "Question"
            q_label.font.bold = True
            q_label.font.size = Pt(17)
            q_label.font.color.rgb = _rgb("#19457D")

            q_text = q_tf.add_paragraph()
            q_text.text = _truncate(str(card["question"]), 340)
            q_text.font.size = Pt(25)
            q_text.font.bold = True
            q_text.font.color.rgb = _rgb("#12233A")
            q_text.space_before = Pt(6)

            answer_box = slide.shapes.add_shape(1, Inches(0.6), Inches(3.55), Inches(12.1), Inches(2.6))
            answer_box.fill.solid()
            answer_box.fill.fore_color.rgb = _rgb("#F6F8FC")
            answer_box.line.color.rgb = _rgb("#D6DEEB")
            answer_box.line.width = Pt(1.0)

            a_tf = answer_box.text_frame
            a_tf.clear()
            a_tf.word_wrap = True
            a_label = a_tf.paragraphs[0]
            a_label.text = "Answer"
            a_label.font.bold = True
            a_label.font.size = Pt(16)
            a_label.font.color.rgb = _rgb("#3C4F6A")

            a_text = a_tf.add_paragraph()
            a_text.text = _truncate(str(card["answer"]), 620)
            a_text.font.size = Pt(18)
            a_text.font.color.rgb = _rgb("#243248")
            a_text.space_before = Pt(5)

            footer = _add_textbox(slide, 0.65, 6.45, 12.0, 0.42)
            f_tf = footer.text_frame
            f_tf.clear()
            tags_text = ", ".join(
                [sanitize_tag_text(str(tag)) for tag in list(card["tags"]) if sanitize_tag_text(str(tag))]
            )
            info = (
                f"Difficulty: {str(card['difficulty']).title()} | Source: {card['source_name']}"
                f"{f' | Tags: {tags_text}' if tags_text else ''}"
            )
            p = f_tf.paragraphs[0]
            p.text = info
            p.font.size = Pt(12)
            p.font.color.rgb = _rgb("#4A5C75")
            p.alignment = PP_ALIGN.LEFT

            if card["tags"]:
                tag_bar = _add_textbox(slide, 0.65, 6.85, 12.0, 0.35)
                t_tf = tag_bar.text_frame
                t_tf.clear()
                p = t_tf.paragraphs[0]
                p.text = "Keywords: " + ", ".join(
                    [f"#{sanitize_tag_text(str(tag))}" for tag in list(card["tags"]) if sanitize_tag_text(str(tag))]
                )
                p.font.size = Pt(11)
                p.font.color.rgb = _rgb("#5E7088")

        presentation.save(path)
        logger.info("PPTX exported: %d cards, %d summaries -> %s", len(cards_clean), len(summaries_clean), path)

    @staticmethod
    def export_pdf(cards: list[CardRecord], summaries: list[SummaryRecord], path: str) -> None:
        try:
            import fitz  # type: ignore
        except ImportError as exc:
            raise ImportError("PyMuPDF is required for PDF export.\nInstall it with: pip install pymupdf") from exc

        import textwrap

        lines = ExportEngine._build_export_lines(cards, summaries)
        doc = fitz.open()
        page = doc.new_page()
        x_margin = 48
        y = 60
        max_y = page.rect.height - 60
        line_height = 14

        for line in lines:
            wrapped_lines = textwrap.wrap(line, width=100) if line else [""]
            for wrapped in wrapped_lines:
                if y > max_y:
                    page = doc.new_page()
                    y = 60
                page.insert_text((x_margin, y), wrapped, fontsize=11, fontname="helv")
                y += line_height

        doc.save(path)
        doc.close()
        logger.info("PDF exported: %d cards, %d summaries -> %s", len(cards), len(summaries), path)


EXPORTERS = {
    "json": (ExportEngine.export_json, "application/json"),
    "csv": (ExportEngine.export_csv, "text/csv"),
    "apkg": (ExportEngine.export_anki, "application/octet-stream"),
    "docx": (ExportEngine.export_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "pptx": (ExportEngine.export_pptx, "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    "pdf": (ExportEngine.export_pdf, "application/pdf"),
}
"""Format name -> (export function, MIME type). Used by the API's export endpoint."""
