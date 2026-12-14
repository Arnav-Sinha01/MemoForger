"""
verification_hub.py
===================
MemoForge — Module 4: Verification & Export Hub
-------------------------------------------------
Responsibility: Present the structured output from Module 2 (VLMPipeline) in an
interactive review window. The user can browse, filter, inline-edit, and delete
flashcards before exporting them in multiple formats.

This module has ZERO knowledge of the pipeline or ingestion layers.
It accepts a List[GenerationResult] and returns nothing — all side-effects
(file saves, clipboard writes) are confined to this module's export helpers.

Design Language: "Academic Brutalism" (identical to Module 3)
--------------------------------------------------------------
All _Theme constants are redeclared here verbatim so Module 4 can be
developed / tested independently.  If the palette ever changes, update
_Theme in app_frame.py AND here (a single grep + replace operation).

Layout (annotated wireframe)
-----------------------------
┌──────────────────────────────────────────────────────────────────┐
│  ░ MEMOFORGE — VERIFICATION & EXPORT HUB            [✕ CLOSE]   │  ← TitleBar
├─────────────────────────────────────────────────────────────────-┤
│  STATS BANNER:  13 cards  ·  2 sources  ·  1 chunk failed        │
├────────────────────┬────────────────────────────────────────────-┤
│                    │                                              │
│  FILTER PANEL      │  FLASHCARD GRID (scrollable, 2-col)         │
│  ─────────────     │  ┌─────────────────┐  ┌──────────────────┐  │
│  SOURCES           │  │ [EASY]          │  │ [HARD]           │  │
│  ☑ doc.pdf  (8)    │  │ Q: ...          │  │ Q: ...           │  │
│  ☑ notes.txt (5)   │  │ A: ...          │  │ A: ...           │  │
│                    │  │ ○bio ○cell      │  │ ○physics ○force  │  │
│  DIFFICULTY        │  │ [EDIT]    [✕]   │  │ [EDIT]    [✕]    │  │
│  ☑ easy   (3)      │  └─────────────────┘  └──────────────────┘  │
│  ☑ medium (7)      │                                              │
│  ☑ hard   (3)      │  (failed results shown as collapsed banners) │
│                    │                                              │
│  TAGS              │                                              │
│  ☑ biology         │                                              │
│  ☑ cell-theory     │                                              │
│                    │                                              │
├────────────────────┴────────────────────────────────────────────-┤
│  [FORMAT ▼] [⬇ CONFIRM & SAVE]          13 cards · 0 deleted    │  ← ExportBar
└──────────────────────────────────────────────────────────────────┘

Export Formats (via _ExportEngine)
------------------------------------
  DOCX (.docx), PDF (.pdf), and PowerPoint (.pptx)
  Anki Deck (.apkg), CSV (.csv), and JSON (.json)

Integration Point (called by Module 5)
---------------------------------------
    from verification_hub import VerificationHub

    hub = VerificationHub(parent=app, results=generation_results)
    hub.grab_set()   # modal
    hub.wait_window()

Dependencies
------------
    pip install customtkinter genanki
"""

from __future__ import annotations

import logging
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from exporters import CardRecord as _CardRecord  # UI-free export engine, shared with the REST API
from exporters import ExportEngine as _ExportEngine
from exporters import SummaryRecord as _SummaryRecord
from exporters import sanitize_llm_text as _sanitize_llm_text
from exporters import sanitize_tag_text as _sanitize_tag_text

# ---------------------------------------------------------------------------
# genanki — graceful degradation if the library is not installed.
# The rest of the module (CSV / JSON export, UI) works without it.
# Only Anki export raises ImportError at runtime if genanki is missing.
# ---------------------------------------------------------------------------
try:
    import genanki  # type: ignore

    _GENANKI_AVAILABLE = True
except ImportError:
    genanki = None  # type: ignore
    _GENANKI_AVAILABLE = False

logger = logging.getLogger(__name__)


# ============================================================
# Graceful import of Module 2 data structures
# ============================================================

try:
    from vlm_pipeline import Flashcard, GenerationResult  # type: ignore
except ImportError:
    # Stub types so Module 4 can be run / tested standalone.
    from dataclasses import dataclass as _dc
    from dataclasses import field as _f

    @_dc
    class Flashcard:  # type: ignore[no-redef]
        question: str
        answer: str
        difficulty: str = "medium"
        tags: list[str] = _f(default_factory=list)
        source_chunk_index: int = -1

        def to_dict(self) -> dict:
            return {
                "question": self.question,
                "answer": self.answer,
                "difficulty": self.difficulty,
                "tags": self.tags,
                "source_chunk_index": self.source_chunk_index,
            }

    @_dc
    class GenerationResult:  # type: ignore[no-redef]
        chunk_index: int
        source_file: str
        flashcards: list[Flashcard] = _f(default_factory=list)
        summary: str = ""
        was_vision_chunk: bool = False
        error: str | None = None
        latency_seconds: float = 0.0

        @property
        def succeeded(self) -> bool:
            return self.error is None

    logger.warning("vlm_pipeline not found — running Module 4 with stub types.")


# ============================================================
# Design tokens (mirror of app_frame._Theme)
# ============================================================


class _Theme:
    # Colour palette (dark mode)
    BG_ROOT = "#0d1117"
    BG_PANEL = "#161b22"
    BG_CARD = "#21262d"
    BG_DROPZONE = "#0d1117"
    BG_DROPZONE_HV = "#1f2428"
    BG_EDIT = "#0d1117"  # card edit-mode tint

    ACCENT = "#2f81f7"
    ACCENT_HOVER = "#58a6ff"
    ACCENT_PRESS = "#1f6feb"

    TEXT_PRIMARY = "#e6edf3"
    TEXT_SECONDARY = "#8b949e"
    TEXT_MONO = "#f0f6fc"

    SUCCESS = "#2ea043"
    ERROR = "#f85149"
    WARNING = "#d29922"

    BORDER = "#30363d"
    BORDER_FOCUS = "#58a6ff"

    # Typography
    FONT_DISPLAY = ("Segoe UI", 24, "bold")
    FONT_HEADING = ("Segoe UI", 12, "bold")
    FONT_SUBHEAD = ("Segoe UI", 12, "bold")
    FONT_BODY = ("Segoe UI", 12)
    FONT_SMALL = ("Segoe UI", 11)
    FONT_MONO = ("Consolas", 11)
    FONT_BTN = ("Segoe UI", 13, "bold")
    FONT_CARD_Q = ("Segoe UI", 13, "bold")
    FONT_CARD_A = ("Segoe UI", 12)

    # Geometry
    CORNER_RADIUS = 8
    PAD_OUTER = 24
    PAD_INNER = 16
    PAD_SMALL = 8
    BTN_HEIGHT = 44
    FILTER_W = 220
    CARD_W = 320
    CARD_GAP = 12

    # Difficulty colours
    DIFF_COLORS = {
        "easy": "#2ea043",
        "medium": "#d29922",
        "hard": "#f85149",
    }


# ============================================================
# Export format registry
# ============================================================
# Each entry is a dict describing one export format.  Adding a new
# format only requires adding an entry here and a matching method in
# _ExportEngine — the UI (dropdown, dialog) auto-derives from this list.

_EXPORT_FORMATS: list[dict] = [
    {
        "label": "DOCX (.docx)",
        "ext": ".docx",
        "filetypes": [
            ("Word Document", "*.docx"),
            ("All files", "*.*"),
        ],
    },
    {
        "label": "PDF (.pdf)",
        "ext": ".pdf",
        "filetypes": [
            ("PDF Document", "*.pdf"),
            ("All files", "*.*"),
        ],
    },
    {
        "label": "PowerPoint (.pptx)",
        "ext": ".pptx",
        "filetypes": [
            ("PowerPoint", "*.pptx"),
            ("All files", "*.*"),
        ],
    },
    {
        "label": "Anki Deck (.apkg)",  # shown in the CTkOptionMenu
        "ext": ".apkg",  # default extension for filedialog
        "filetypes": [  # filter list for filedialog
            ("Anki Package", "*.apkg"),
            ("All files", "*.*"),
        ],
    },
    {
        "label": "CSV (.csv)",
        "ext": ".csv",
        "filetypes": [
            ("CSV file", "*.csv"),
            ("All files", "*.*"),
        ],
    },
    {
        "label": "JSON (.json)",
        "ext": ".json",
        "filetypes": [
            ("JSON file", "*.json"),
            ("All files", "*.*"),
        ],
    },
]

# Convenience structures derived from the registry above
_FORMAT_BY_LABEL: dict[str, dict] = {f["label"]: f for f in _EXPORT_FORMATS}
_FORMAT_LABELS: list[str] = [f["label"] for f in _EXPORT_FORMATS]


# ============================================================
# Stats banner
# ============================================================


class _StatsBanner(ctk.CTkFrame):
    """
    Full-width strip at the top of the hub showing aggregate numbers.
    Refreshed by VerificationHub whenever the card set changes.
    """

    def __init__(self, parent, **kwargs) -> None:
        super().__init__(
            parent,
            fg_color=_Theme.BG_PANEL,
            corner_radius=0,
            **kwargs,
        )
        self._build()

    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=1)

        sep = ctk.CTkFrame(self, fg_color=_Theme.BORDER, height=1, corner_radius=0)
        sep.grid(row=0, column=0, sticky="ew")

        inner = ctk.CTkFrame(self, fg_color="transparent")
        inner.grid(row=1, column=0, sticky="ew", padx=_Theme.PAD_OUTER, pady=(_Theme.PAD_SMALL, _Theme.PAD_SMALL))
        inner.grid_columnconfigure(0, weight=1)

        self._stat_label = ctk.CTkLabel(
            inner,
            text="",
            font=_Theme.FONT_MONO,
            text_color=_Theme.TEXT_SECONDARY,
            anchor="w",
        )
        self._stat_label.grid(row=0, column=0, sticky="w")

        sep2 = ctk.CTkFrame(self, fg_color=_Theme.BORDER, height=1, corner_radius=0)
        sep2.grid(row=2, column=0, sticky="ew")

    def refresh(
        self,
        total: int,
        visible: int,
        deleted: int,
        sources: int,
        failed_chunks: int,
        total_latency: float,
    ) -> None:
        parts = [
            f"{total} card(s) generated",
            f"{visible} visible",
            f"{deleted} deleted",
            f"{sources} source(s)",
        ]
        if failed_chunks:
            parts.append(f"{failed_chunks} chunk(s) failed")
        if total_latency > 0:
            parts.append(f"{total_latency:.1f}s inference")
        self._stat_label.configure(text=" | ".join(parts))


# ============================================================
# Filter sidebar
# ============================================================


class _FilterPanel(ctk.CTkScrollableFrame):
    """
    Left-hand sidebar with checkbox groups for source file, difficulty,
    and tag filtering.  Calls on_filter_change() on every toggle.
    """

    _DIFFICULTIES = ("easy", "medium", "hard")

    def __init__(
        self,
        parent,
        on_filter_change: Callable[[], None],
        **kwargs,
    ) -> None:
        super().__init__(
            parent,
            fg_color=_Theme.BG_PANEL,
            corner_radius=0,
            width=_Theme.FILTER_W,
            scrollbar_button_color=_Theme.BORDER,
            scrollbar_button_hover_color=_Theme.ACCENT,
            **kwargs,
        )

        self._on_change = on_filter_change
        self._source_vars: dict[str, tk.BooleanVar] = {}
        self._diff_vars: dict[str, tk.BooleanVar] = {}
        self._tag_vars: dict[str, tk.BooleanVar] = {}
        self._source_counts: dict[str, int] = {}
        self._diff_counts: dict[str, int] = {}
        self._tag_counts: dict[str, int] = {}

    def populate(self, records: list[_CardRecord]) -> None:
        """(Re)build checkboxes from the full record list."""
        self._source_counts = {}
        self._diff_counts = {d: 0 for d in self._DIFFICULTIES}
        self._tag_counts = {}

        for r in records:
            self._source_counts[r.source_name] = self._source_counts.get(r.source_name, 0) + 1
            diff = r.difficulty.lower()
            if diff in self._diff_counts:
                self._diff_counts[diff] += 1
            for tag in r.tags:
                self._tag_counts[tag] = self._tag_counts.get(tag, 0) + 1

        for w in self.winfo_children():
            w.destroy()

        row = 0
        row = self._section("SOURCES", row)
        row = self._checkbox_group(self._source_counts, self._source_vars, row)
        row = self._section("DIFFICULTY", row)
        row = self._checkbox_group(
            {d: self._diff_counts[d] for d in self._DIFFICULTIES if self._diff_counts[d]},
            self._diff_vars,
            row,
            color_map=_Theme.DIFF_COLORS,
        )
        if self._tag_counts:
            row = self._section("TAGS", row)
            row = self._checkbox_group(self._tag_counts, self._tag_vars, row)

    @property
    def active_sources(self) -> set[str]:
        return {k for k, v in self._source_vars.items() if v.get()}

    @property
    def active_difficulties(self) -> set[str]:
        return {k for k, v in self._diff_vars.items() if v.get()}

    @property
    def active_tags(self) -> set[str]:
        return {k for k, v in self._tag_vars.items() if v.get()}

    def select_all(self) -> None:
        for v in (*self._source_vars.values(), *self._diff_vars.values(), *self._tag_vars.values()):
            v.set(True)
        self._on_change()

    def _section(self, label: str, row: int) -> int:
        if row > 0:
            sp = ctk.CTkFrame(self, fg_color="transparent", height=8, corner_radius=0)
            sp.grid(row=row, column=0, sticky="ew")
            row += 1

        hdr = ctk.CTkLabel(
            self,
            text=label,
            font=_Theme.FONT_HEADING,
            text_color=_Theme.ACCENT,
            anchor="w",
        )
        hdr.grid(row=row, column=0, sticky="ew", padx=(_Theme.PAD_INNER, 0), pady=(4, 2))
        row += 1

        sep = ctk.CTkFrame(self, fg_color=_Theme.BORDER, height=1, corner_radius=0)
        sep.grid(row=row, column=0, sticky="ew", padx=_Theme.PAD_INNER)
        row += 1
        return row

    def _checkbox_group(
        self,
        counts: dict[str, int],
        var_store: dict[str, tk.BooleanVar],
        row: int,
        color_map: dict[str, str] | None = None,
    ) -> int:
        existing_keys = set(var_store.keys())
        for old in existing_keys - set(counts.keys()):
            del var_store[old]

        for key in counts:
            if key not in var_store:
                var_store[key] = tk.BooleanVar(value=True)

            text_color = _Theme.TEXT_PRIMARY
            if color_map and key in color_map:
                text_color = color_map[key]

            cb = ctk.CTkCheckBox(
                self,
                text=f"{key}  ({counts[key]})",
                variable=var_store[key],
                font=_Theme.FONT_BODY,
                text_color=text_color,
                fg_color=_Theme.ACCENT,
                hover_color=_Theme.ACCENT_HOVER,
                checkmark_color=_Theme.BG_ROOT,
                border_color=_Theme.BORDER,
                corner_radius=2,
                command=self._on_change,
            )
            cb.grid(row=row, column=0, sticky="w", padx=(_Theme.PAD_INNER, _Theme.PAD_SMALL), pady=2)
            row += 1
        return row


# ============================================================
# Individual flashcard widget
# ============================================================


class _CardWidget(ctk.CTkFrame):
    """
    Renders one _CardRecord as a card tile with VIEW and EDIT states.
    Calls on_change() after any save or delete.
    """

    _DIFF_ORDER = ["easy", "medium", "hard"]

    def __init__(
        self,
        parent,
        record: _CardRecord,
        on_change: Callable[[], None],
        **kwargs,
    ) -> None:
        super().__init__(
            parent,
            fg_color=_Theme.BG_CARD,
            corner_radius=_Theme.CORNER_RADIUS,
            border_width=1,
            border_color=_Theme.BORDER,
            **kwargs,
        )
        self._record = record
        self._on_change = on_change
        self._editing = False
        self.grid_columnconfigure(0, weight=1)
        self._build_view()

    # ── View mode ─────────────────────────────────────────────────────

    def _build_view(self) -> None:
        self._clear()

        diff = self._record.difficulty.lower()
        badge_col = _Theme.DIFF_COLORS.get(diff, _Theme.WARNING)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 4))
        header.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            header,
            text=diff.upper(),
            font=("Courier New", 9, "bold"),
            text_color=_Theme.BG_ROOT,
            fg_color=badge_col,
            corner_radius=2,
            width=48,
            height=18,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            header,
            text=self._record.source_name,
            font=_Theme.FONT_SMALL,
            text_color=_Theme.TEXT_SECONDARY,
            anchor="e",
        ).grid(row=0, column=1, sticky="e")

        ctk.CTkFrame(self, fg_color=_Theme.BORDER, height=1, corner_radius=0).grid(
            row=1, column=0, sticky="ew", padx=10
        )

        ctk.CTkLabel(
            self,
            text="Q",
            font=("Courier New", 10, "bold"),
            text_color=_Theme.ACCENT,
            anchor="w",
        ).grid(row=2, column=0, sticky="w", padx=(10, 0), pady=(8, 0))

        ctk.CTkLabel(
            self,
            text=self._wrap(self._record.question, 42),
            font=_Theme.FONT_CARD_Q,
            text_color=_Theme.TEXT_PRIMARY,
            anchor="w",
            justify="left",
            wraplength=_Theme.CARD_W - 30,
        ).grid(row=3, column=0, sticky="ew", padx=10, pady=(2, 4))

        ctk.CTkLabel(
            self,
            text="A",
            font=("Courier New", 10, "bold"),
            text_color=_Theme.TEXT_SECONDARY,
            anchor="w",
        ).grid(row=4, column=0, sticky="w", padx=(10, 0))

        ctk.CTkLabel(
            self,
            text=self._wrap(self._record.answer, 46),
            font=_Theme.FONT_CARD_A,
            text_color=_Theme.TEXT_MONO,
            anchor="w",
            justify="left",
            wraplength=_Theme.CARD_W - 30,
        ).grid(row=5, column=0, sticky="ew", padx=10, pady=(2, 8))

        if self._record.tags:
            tag_frame = ctk.CTkFrame(self, fg_color="transparent")
            tag_frame.grid(row=6, column=0, sticky="ew", padx=10, pady=(0, 6))
            for i, tag in enumerate(self._record.tags[:6]):
                ctk.CTkLabel(
                    tag_frame,
                    text=f"#{tag}",
                    font=_Theme.FONT_SMALL,
                    text_color=_Theme.TEXT_SECONDARY,
                    fg_color=_Theme.BG_DROPZONE,
                    corner_radius=2,
                    padx=5,
                    pady=2,
                ).grid(row=0, column=i, padx=(0, 4), sticky="w")

        ctk.CTkFrame(self, fg_color=_Theme.BORDER, height=1, corner_radius=0).grid(
            row=7, column=0, sticky="ew", padx=10
        )

        action_row = ctk.CTkFrame(self, fg_color="transparent")
        action_row.grid(row=8, column=0, sticky="ew", padx=8, pady=(6, 8))
        action_row.grid_columnconfigure(0, weight=1)

        ctk.CTkButton(
            action_row,
            text="EDIT",
            font=("Courier New", 10, "bold"),
            width=60,
            height=26,
            corner_radius=_Theme.CORNER_RADIUS,
            fg_color="transparent",
            hover_color=_Theme.BG_DROPZONE_HV,
            text_color=_Theme.ACCENT,
            border_width=1,
            border_color=_Theme.BORDER,
            command=self._enter_edit,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            action_row,
            text="X",
            font=("Trebuchet MS", 11, "bold"),
            width=28,
            height=26,
            corner_radius=_Theme.CORNER_RADIUS,
            fg_color="transparent",
            hover_color=_Theme.ERROR,
            text_color=_Theme.TEXT_SECONDARY,
            border_width=0,
            command=self._delete,
        ).grid(row=0, column=1, sticky="e")

    # ── Edit mode ─────────────────────────────────────────────────────

    def _build_edit(self) -> None:
        self._clear()
        self.configure(border_color=_Theme.ACCENT, fg_color=_Theme.BG_EDIT)

        ctk.CTkLabel(
            self,
            text="EDITING CARD",
            font=_Theme.FONT_MONO,
            text_color=_Theme.ACCENT,
            anchor="center",
        ).grid(row=0, column=0, sticky="ew", pady=(10, 6))

        ctk.CTkLabel(
            self,
            text="QUESTION",
            font=("Courier New", 9, "bold"),
            text_color=_Theme.TEXT_SECONDARY,
            anchor="w",
        ).grid(row=1, column=0, sticky="w", padx=10)

        self._q_box = ctk.CTkTextbox(
            self,
            height=80,
            font=_Theme.FONT_CARD_Q,
            fg_color=_Theme.BG_PANEL,
            text_color=_Theme.TEXT_PRIMARY,
            border_color=_Theme.BORDER_FOCUS,
            border_width=1,
            corner_radius=_Theme.CORNER_RADIUS,
            wrap="word",
        )
        self._q_box.grid(row=2, column=0, sticky="ew", padx=10, pady=(2, 8))
        self._q_box.insert("1.0", self._record.question)

        ctk.CTkLabel(
            self,
            text="ANSWER",
            font=("Courier New", 9, "bold"),
            text_color=_Theme.TEXT_SECONDARY,
            anchor="w",
        ).grid(row=3, column=0, sticky="w", padx=10)

        self._a_box = ctk.CTkTextbox(
            self,
            height=100,
            font=_Theme.FONT_CARD_A,
            fg_color=_Theme.BG_PANEL,
            text_color=_Theme.TEXT_PRIMARY,
            border_color=_Theme.BORDER_FOCUS,
            border_width=1,
            corner_radius=_Theme.CORNER_RADIUS,
            wrap="word",
        )
        self._a_box.grid(row=4, column=0, sticky="ew", padx=10, pady=(2, 8))
        self._a_box.insert("1.0", self._record.answer)

        ctk.CTkLabel(
            self,
            text="DIFFICULTY",
            font=("Courier New", 9, "bold"),
            text_color=_Theme.TEXT_SECONDARY,
            anchor="w",
        ).grid(row=5, column=0, sticky="w", padx=10)

        self._diff_var = tk.StringVar(value=self._record.difficulty)
        ctk.CTkOptionMenu(
            self,
            values=self._DIFF_ORDER,
            variable=self._diff_var,
            font=_Theme.FONT_BODY,
            fg_color=_Theme.BG_PANEL,
            button_color=_Theme.BG_CARD,
            button_hover_color=_Theme.BG_DROPZONE_HV,
            text_color=_Theme.TEXT_PRIMARY,
            dropdown_fg_color=_Theme.BG_PANEL,
            dropdown_text_color=_Theme.TEXT_PRIMARY,
            dropdown_hover_color=_Theme.BG_DROPZONE_HV,
            corner_radius=_Theme.CORNER_RADIUS,
            height=30,
            width=120,
        ).grid(row=6, column=0, sticky="w", padx=10, pady=(2, 8))

        ctk.CTkLabel(
            self,
            text="TAGS  (comma-separated)",
            font=("Courier New", 9, "bold"),
            text_color=_Theme.TEXT_SECONDARY,
            anchor="w",
        ).grid(row=7, column=0, sticky="w", padx=10)

        self._tags_entry = ctk.CTkEntry(
            self,
            placeholder_text="e.g.  biology, cell-theory",
            font=_Theme.FONT_SMALL,
            fg_color=_Theme.BG_PANEL,
            text_color=_Theme.TEXT_PRIMARY,
            border_color=_Theme.BORDER,
            border_width=1,
            corner_radius=_Theme.CORNER_RADIUS,
            height=28,
        )
        self._tags_entry.grid(row=8, column=0, sticky="ew", padx=10, pady=(2, 10))
        self._tags_entry.insert(0, ", ".join(self._record.tags))

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.grid(row=9, column=0, sticky="ew", padx=8, pady=(0, 10))
        btn_row.grid_columnconfigure(0, weight=1)

        ctk.CTkButton(
            btn_row,
            text="SAVE",
            font=("Courier New", 10, "bold"),
            width=70,
            height=28,
            corner_radius=_Theme.CORNER_RADIUS,
            fg_color=_Theme.ACCENT,
            hover_color=_Theme.ACCENT_HOVER,
            text_color=_Theme.BG_ROOT,
            command=self._save_edit,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            btn_row,
            text="CANCEL",
            font=("Courier New", 10, "bold"),
            width=70,
            height=28,
            corner_radius=_Theme.CORNER_RADIUS,
            fg_color="transparent",
            hover_color=_Theme.BG_DROPZONE_HV,
            text_color=_Theme.TEXT_SECONDARY,
            border_width=1,
            border_color=_Theme.BORDER,
            command=self._cancel_edit,
        ).grid(row=0, column=1, padx=(6, 0), sticky="w")

    # ── State transitions ─────────────────────────────────────────────

    def _enter_edit(self) -> None:
        self._editing = True
        self._build_edit()

    def _save_edit(self) -> None:
        q = _sanitize_llm_text(self._q_box.get("1.0", "end"))
        a = _sanitize_llm_text(self._a_box.get("1.0", "end"))
        t = [_sanitize_tag_text(t) for t in self._tags_entry.get().split(",") if t.strip()]
        t = [tag for tag in t if tag]
        d = self._diff_var.get()

        if not q or not a:
            self.configure(border_color=_Theme.ERROR)
            self.after(800, lambda: self.configure(border_color=_Theme.ACCENT))
            return

        self._record.question = q
        self._record.answer = a
        self._record.tags = t
        self._record.difficulty = d
        self._editing = False
        self.configure(border_color=_Theme.BORDER, fg_color=_Theme.BG_CARD)
        self._build_view()
        self._on_change()

    def _cancel_edit(self) -> None:
        self._editing = False
        self.configure(border_color=_Theme.BORDER, fg_color=_Theme.BG_CARD)
        self._build_view()

    def _delete(self) -> None:
        self._record.deleted = True
        self.grid_remove()
        self._on_change()

    # ── Utility ───────────────────────────────────────────────────────

    def _clear(self) -> None:
        for w in self.winfo_children():
            w.destroy()

    @staticmethod
    def _wrap(text: str, limit: int) -> str:
        return text if len(text) <= limit * 3 else text[: limit * 3] + "..."


# ============================================================
# Failed-chunk banner
# ============================================================


class _FailureBanner(ctk.CTkFrame):
    """Compact error notice for each failed GenerationResult."""

    def __init__(self, parent, result: "GenerationResult", **kwargs) -> None:
        super().__init__(
            parent,
            fg_color="#2a1a18",
            corner_radius=_Theme.CORNER_RADIUS,
            border_width=1,
            border_color=_Theme.ERROR,
            **kwargs,
        )
        src = Path(result.source_file).name
        err = result.error or "Unknown error"
        ctk.CTkLabel(
            self,
            text=f"Chunk {result.chunk_index} of '{src}' failed - {err}",
            font=_Theme.FONT_MONO,
            text_color=_Theme.ERROR,
            anchor="w",
            justify="left",
            wraplength=760,
        ).pack(padx=12, pady=8, anchor="w")


# ============================================================
# Flashcard grid
# ============================================================


class _FlashcardGrid(ctk.CTkScrollableFrame):
    """Scrollable 2-column card grid with failure banners above."""

    def __init__(self, parent, on_change: Callable[[], None], **kwargs) -> None:
        super().__init__(
            parent,
            fg_color=_Theme.BG_ROOT,
            corner_radius=0,
            scrollbar_button_color=_Theme.BORDER,
            scrollbar_button_hover_color=_Theme.ACCENT,
            **kwargs,
        )
        self._on_change = on_change
        self._records: list[_CardRecord] = []
        self._failed: list["GenerationResult"] = []
        self._card_widgets: dict[int, _CardWidget] = {}
        self._visible_keys: set[int] = set()
        self._content_row_offset = 0
        self._failed_widgets_built = False
        self._empty_label: ctk.CTkLabel | None = None
        self.grid_columnconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)

    def set_data(self, records: list[_CardRecord], failed: list["GenerationResult"]) -> None:
        self._records = records
        self._failed = failed
        self._ensure_static_widgets()
        self._ensure_card_widgets()

    def _ensure_static_widgets(self) -> None:
        if self._failed_widgets_built:
            return

        current_row = 0
        if self._failed:
            ctk.CTkLabel(
                self,
                text="FAILED CHUNKS",
                font=_Theme.FONT_HEADING,
                text_color=_Theme.ERROR,
                anchor="w",
            ).grid(
                row=current_row,
                column=0,
                columnspan=2,
                sticky="ew",
                padx=_Theme.PAD_INNER,
                pady=(12, 4),
            )
            current_row += 1

            for result in self._failed:
                _FailureBanner(self, result).grid(
                    row=current_row,
                    column=0,
                    columnspan=2,
                    sticky="ew",
                    padx=_Theme.PAD_INNER,
                    pady=(0, _Theme.PAD_SMALL),
                )
                current_row += 1

            ctk.CTkFrame(self, fg_color=_Theme.BORDER, height=1, corner_radius=0).grid(
                row=current_row,
                column=0,
                columnspan=2,
                sticky="ew",
                padx=_Theme.PAD_INNER,
                pady=(4, 12),
            )
            current_row += 1

        self._content_row_offset = current_row
        self._empty_label = ctk.CTkLabel(
            self,
            text="No cards match the active filters.",
            font=_Theme.FONT_MONO,
            text_color=_Theme.TEXT_SECONDARY,
            anchor="center",
        )
        self._failed_widgets_built = True

    def _ensure_card_widgets(self) -> None:
        valid_keys = {id(record) for record in self._records}
        for key in list(self._card_widgets.keys()):
            if key not in valid_keys:
                self._card_widgets[key].destroy()
                del self._card_widgets[key]

        for record in self._records:
            key = id(record)
            if key not in self._card_widgets:
                self._card_widgets[key] = _CardWidget(self, record=record, on_change=self._on_change)

    def render(
        self,
        active_sources: set[str],
        active_difficulties: set[str],
        active_tags: set[str],
    ) -> int:
        """Render filtered cards. Returns visible card count."""
        self._ensure_static_widgets()
        self._ensure_card_widgets()

        visible_records = [
            r
            for r in self._records
            if not r.deleted
            and r.source_name in active_sources
            and r.difficulty.lower() in active_difficulties
            and (not active_tags or bool(set(r.tags) & active_tags))
        ]
        visible_keys = {id(record) for record in visible_records}

        for key in self._visible_keys - visible_keys:
            widget = self._card_widgets.get(key)
            if widget is not None:
                widget.grid_remove()
        self._visible_keys = visible_keys

        if not visible_records:
            if self._empty_label is not None:
                self._empty_label.grid(
                    row=self._content_row_offset,
                    column=0,
                    columnspan=2,
                    padx=_Theme.PAD_OUTER,
                    pady=60,
                    sticky="ew",
                )
            return 0
        if self._empty_label is not None:
            self._empty_label.grid_remove()

        for index, record in enumerate(visible_records):
            col = index % 2
            row = self._content_row_offset + (index // 2)
            card = self._card_widgets[id(record)]
            card.grid(
                row=row,
                column=col,
                sticky="new",
                padx=(
                    _Theme.PAD_INNER if col == 0 else _Theme.CARD_GAP // 2,
                    _Theme.CARD_GAP // 2 if col == 0 else _Theme.PAD_INNER,
                ),
                pady=(0, _Theme.CARD_GAP),
            )

        return len(visible_records)


# ============================================================
# Export bar  ← UPDATED: format dropdown + unified confirm button
# ============================================================


class _ExportBar(ctk.CTkFrame):
    """
    Bottom action strip.

    Contains:
      • A CTkOptionMenu for selecting the export format
        (DOCX / PDF / PPTX / Anki / CSV / JSON — sourced from _FORMAT_LABELS)
      • A "Confirm & Save" button that fires on_confirm()
      • A live card-count label
    """

    def __init__(self, parent, on_confirm: Callable[[], None], **kwargs) -> None:
        super().__init__(parent, fg_color=_Theme.BG_PANEL, corner_radius=0, **kwargs)
        self._on_confirm = on_confirm
        self.grid_columnconfigure(2, weight=1)  # count label expands to fill
        self._build()

    def _build(self) -> None:
        # Top separator
        ctk.CTkFrame(self, fg_color=_Theme.BORDER, height=1, corner_radius=0).grid(
            row=0, column=0, columnspan=4, sticky="ew"
        )

        # "FORMAT" label above the dropdown
        ctk.CTkLabel(
            self,
            text="FORMAT",
            font=("Courier New", 9, "bold"),
            text_color=_Theme.TEXT_SECONDARY,
            anchor="w",
        ).grid(row=1, column=0, padx=(_Theme.PAD_OUTER, 4), pady=(4, 0), sticky="sw")

        # ── Format selector ───────────────────────────────────────────────────
        # The CTkOptionMenu reads _FORMAT_LABELS (derived from _EXPORT_FORMATS).
        # We store the selection in _format_var and read it in _confirm().
        self._format_var = tk.StringVar(value=_FORMAT_LABELS[0])

        self._format_menu = ctk.CTkOptionMenu(
            self,
            values=_FORMAT_LABELS,
            variable=self._format_var,
            font=("Courier New", 11, "bold"),
            fg_color=_Theme.BG_CARD,
            button_color=_Theme.BG_DROPZONE,
            button_hover_color=_Theme.BG_DROPZONE_HV,
            text_color=_Theme.TEXT_PRIMARY,
            dropdown_fg_color=_Theme.BG_PANEL,
            dropdown_text_color=_Theme.TEXT_PRIMARY,
            dropdown_hover_color=_Theme.BG_DROPZONE_HV,
            corner_radius=_Theme.CORNER_RADIUS,
            height=_Theme.BTN_HEIGHT,
            width=190,
            # No command — we read the var at confirm time, not on change.
        )
        self._format_menu.grid(row=2, column=0, padx=(_Theme.PAD_OUTER, 8), pady=(2, 12), sticky="w")

        # ── Confirm & Save button ─────────────────────────────────────────────
        # A single button whose action is determined by the format dropdown.
        # Its label is temporarily changed to "⚠ Error Saving" on failure.
        self._confirm_btn = ctk.CTkButton(
            self,
            text="CONFIRM & SAVE",
            font=("Courier New", 13, "bold"),
            height=_Theme.BTN_HEIGHT,
            corner_radius=_Theme.CORNER_RADIUS,
            fg_color=_Theme.ACCENT,
            hover_color=_Theme.ACCENT_HOVER,
            text_color=_Theme.BG_ROOT,
            width=190,
            command=self._on_confirm,
        )
        self._confirm_btn.grid(row=2, column=1, padx=(0, _Theme.PAD_INNER), pady=(2, 12), sticky="w")

        # ── Card count label ──────────────────────────────────────────────────
        self._count_lbl = ctk.CTkLabel(
            self,
            text="",
            font=_Theme.FONT_MONO,
            text_color=_Theme.TEXT_SECONDARY,
            anchor="e",
        )
        self._count_lbl.grid(row=2, column=2, sticky="e", padx=(_Theme.PAD_INNER, _Theme.PAD_OUTER))

    # ── Public helpers called by VerificationHub ──────────────────────────────

    @property
    def selected_format(self) -> str:
        """Return the currently selected format label string."""
        return self._format_var.get()

    def set_count(self, visible: int, total: int, deleted: int) -> None:
        self._count_lbl.configure(text=f"{visible} showing | {deleted} deleted | {total} total")

    def set_btn_text(self, text: str) -> None:
        """Temporarily change the confirm button label (e.g. on error)."""
        self._confirm_btn.configure(text=text)

    def reset_btn(self) -> None:
        """Restore the default confirm button label."""
        self._confirm_btn.configure(text="CONFIRM & SAVE")


# ============================================================
# Main Verification Hub window
# ============================================================


class VerificationHub(ctk.CTkToplevel):
    """
    Module 4 entry point.

    Instantiate after the pipeline completes and call grab_set() to make
    it modal:

        hub = VerificationHub(parent=app, results=results)
        hub.grab_set()
        hub.wait_window()

    Parameters
    ----------
    parent : ctk.CTk | ctk.CTkToplevel
        Parent window (the MemoForge main frame).
    results : List[GenerationResult]
        Output from VLMPipeline.run().
    on_close : Callable[[], None] | None
        Optional callback invoked when the window closes.
    """

    _WIN_W = 1160
    _WIN_H = 780
    _MIN_W = 900
    _MIN_H = 600

    def __init__(
        self,
        parent,
        results: list["GenerationResult"],
        on_close: Callable[[], None] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(parent, **kwargs)

        self._results = results
        self._on_close = on_close
        self._records: list[_CardRecord] = []
        self._summaries: list[_SummaryRecord] = []
        self._failed: list["GenerationResult"] = []
        self._refresh_job: str | None = None
        self._total_latency = sum(getattr(r, "latency_seconds", 0.0) for r in results)
        self._ingest_results(results)

        self._configure_window()
        self._build()
        self._populate_filter()
        self._refresh()

        self.protocol("WM_DELETE_WINDOW", self._close)

    # ── Setup ─────────────────────────────────────────────────────────

    def _ingest_results(self, results: list["GenerationResult"]) -> None:
        for result in results:
            if not result.succeeded:
                self._failed.append(result)
                continue
            if result.summary and result.summary.strip():
                self._summaries.append(
                    _SummaryRecord(
                        source_file=result.source_file,
                        chunk_index=result.chunk_index,
                        summary=_sanitize_llm_text(result.summary),
                    )
                )
            for card in result.flashcards:
                self._records.append(
                    _CardRecord(
                        card=card,
                        source_file=result.source_file,
                        chunk_index=result.chunk_index,
                    )
                )

    def _configure_window(self) -> None:
        self.title("MemoForge - Verification & Export Hub")
        self.geometry(f"{self._WIN_W}x{self._WIN_H}")
        self.minsize(self._MIN_W, self._MIN_H)
        self.configure(fg_color=_Theme.BG_ROOT)
        self.resizable(True, True)
        self._center_on_parent()

    def _center_on_parent(self) -> None:
        self.update_idletasks()
        try:
            px = self.master.winfo_x()
            py = self.master.winfo_y()
            pw = self.master.winfo_width()
            ph = self.master.winfo_height()
            x = px + (pw - self._WIN_W) // 2
            y = py + (ph - self._WIN_H) // 2
        except Exception:
            sw = self.winfo_screenwidth()
            sh = self.winfo_screenheight()
            x = (sw - self._WIN_W) // 2
            y = (sh - self._WIN_H) // 2
        self.geometry(f"{self._WIN_W}x{self._WIN_H}+{max(0, x)}+{max(0, y)}")

    # ── Layout build ───────────────────────────────────────────────────

    def _build(self) -> None:
        self.grid_rowconfigure(2, weight=1)
        self.grid_columnconfigure(1, weight=1)

        self._build_title_bar()

        self._stats = _StatsBanner(self)
        self._stats.grid(row=1, column=0, columnspan=2, sticky="ew")

        self._filter = _FilterPanel(self, on_filter_change=self._schedule_refresh)
        self._filter.grid(row=2, column=0, sticky="nsew")

        # Vertical divider between filter sidebar and card grid
        ctk.CTkFrame(self, fg_color=_Theme.BORDER, width=1, corner_radius=0).grid(row=2, column=0, sticky="nse")

        self._grid = _FlashcardGrid(self, on_change=self._schedule_refresh)
        self._grid.grid(row=2, column=1, sticky="nsew")
        self._grid.set_data(self._records, self._failed)

        # Export bar: passes our _confirm handler so the bar's button fires it
        self._export_bar = _ExportBar(self, on_confirm=self._confirm)
        self._export_bar.grid(row=3, column=0, columnspan=2, sticky="ew")

    def _build_title_bar(self) -> None:
        bar = ctk.CTkFrame(self, fg_color=_Theme.BG_PANEL, corner_radius=0, height=52)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew")
        bar.grid_columnconfigure(1, weight=1)
        bar.grid_propagate(False)

        ctk.CTkLabel(
            bar,
            text="MF",
            font=("Courier New", 18, "bold"),
            text_color=_Theme.ACCENT,
        ).grid(row=0, column=0, padx=(_Theme.PAD_OUTER, 6), pady=10, sticky="w")

        ctk.CTkLabel(
            bar,
            text="VERIFICATION & EXPORT HUB",
            font=_Theme.FONT_DISPLAY,
            text_color=_Theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=1, sticky="w", pady=10)

        ctk.CTkButton(
            bar,
            text="SELECT ALL",
            font=("Courier New", 10, "bold"),
            width=100,
            height=28,
            corner_radius=_Theme.CORNER_RADIUS,
            fg_color="transparent",
            hover_color=_Theme.BG_DROPZONE_HV,
            text_color=_Theme.TEXT_SECONDARY,
            border_width=1,
            border_color=_Theme.BORDER,
            command=lambda: self._filter.select_all(),
        ).grid(row=0, column=2, padx=8, pady=10)

        ctk.CTkButton(
            bar,
            text="CLOSE",
            font=("Courier New", 10, "bold"),
            width=90,
            height=28,
            corner_radius=_Theme.CORNER_RADIUS,
            fg_color="transparent",
            hover_color=_Theme.ERROR,
            text_color=_Theme.TEXT_SECONDARY,
            border_width=1,
            border_color=_Theme.BORDER,
            command=self._close,
        ).grid(row=0, column=3, padx=(_Theme.PAD_SMALL, _Theme.PAD_OUTER), pady=10)

        ctk.CTkFrame(bar, fg_color=_Theme.BORDER, height=1, corner_radius=0).grid(
            row=1, column=0, columnspan=4, sticky="ew"
        )

    # ── Data & filter helpers ──────────────────────────────────────────

    def _populate_filter(self) -> None:
        self._filter.populate(self._records)

    def _schedule_refresh(self) -> None:
        if self._refresh_job is not None:
            try:
                self.after_cancel(self._refresh_job)
            except Exception:
                pass
            self._refresh_job = None
        self._refresh_job = self.after(33, self._refresh)

    def _refresh(self) -> None:
        """Recompute filter state and re-render the grid + stats banner."""
        self._refresh_job = None
        active_src = self._filter.active_sources
        active_diff = self._filter.active_difficulties
        active_tags = self._filter.active_tags

        visible = self._grid.render(active_src, active_diff, active_tags)

        total = len(self._records)
        deleted = sum(1 for r in self._records if r.deleted)
        sources = len({r.source_name for r in self._records if not r.deleted})
        failed = len(self._failed)
        self._stats.refresh(
            total=total,
            visible=visible,
            deleted=deleted,
            sources=sources,
            failed_chunks=failed,
            total_latency=self._total_latency,
        )
        self._export_bar.set_count(visible, total, deleted)

    # ── Confirm & export  ← THE FULLY IMPLEMENTED METHOD ──────────────

    def _active_cards(self) -> list[_CardRecord]:
        """Return all non-deleted records regardless of the current filter."""
        return [r for r in self._records if not r.deleted]

    def _active_summaries(self) -> list[_SummaryRecord]:
        return list(self._summaries)

    def _confirm(self) -> None:
        """
        Unified export entry point — triggered by the "Confirm & Save" button.

        Flow
        ----
        1. Guard: abort with a warning if there is no generated content to export.
        2. Resolve the chosen format from the export bar's dropdown
           (reads _ExportBar.selected_format → looks up _FORMAT_BY_LABEL).
        3. Open a native asksaveasfilename dialog.
           • defaultextension and filetypes are dynamically derived from
             the selected format dict — a single source of truth.
        4. Dispatch to the appropriate _ExportEngine static method via a
           label → function lookup dict (extensible without if/elif chains).
        5. On success: show a non-blocking toast, then close the window
           after a short delay so the user can read the toast.
        6. On failure: flash "⚠ Error Saving" on the button for 2.5 s,
           then show a messagebox with the specific error. The window
           stays open so the user can retry or pick a different path.
        """

        # ── 1. Guard: nothing to export ───────────────────────────────────────
        cards = self._active_cards()
        summaries = self._active_summaries()
        if not cards and not summaries:
            messagebox.showwarning(
                "Export - No Content",
                "There is no generated summary or flashcard content to export.",
                parent=self,
            )
            return

        # ── 2. Resolve the chosen format ──────────────────────────────────────
        # selected_format is a label string such as "Anki Deck (.apkg)".
        # _FORMAT_BY_LABEL maps it to the full format dict (ext + filetypes).
        fmt_label = self._export_bar.selected_format
        fmt = _FORMAT_BY_LABEL.get(fmt_label)

        if fmt is None:
            # Should never happen: the menu values come from _FORMAT_LABELS.
            messagebox.showerror(
                "Export Error",
                f"Unknown format selected: '{fmt_label}'",
                parent=self,
            )
            return

        # ── 3. Open the save-file dialog ──────────────────────────────────────
        # Both defaultextension and filetypes are driven by the format dict,
        # so the dialog always presents the correct filter for the chosen format.
        path = filedialog.asksaveasfilename(
            parent=self,
            title=f"Export - {fmt_label}",
            defaultextension=fmt["ext"],
            filetypes=fmt["filetypes"],
            initialfile=f"memoforge_export{fmt['ext']}",
        )

        # User cancelled the dialog — leave the window open, do nothing.
        if not path:
            return

        # ── 4. Dispatch to the correct exporter ───────────────────────────────
        # Lookup dict: format label → _ExportEngine static method.
        # Adding a new format = add an entry here + a method in _ExportEngine.
        dispatch: dict[str, Callable[[list[_CardRecord], list[_SummaryRecord], str], None]] = {
            "DOCX (.docx)": _ExportEngine.export_docx,
            "PDF (.pdf)": _ExportEngine.export_pdf,
            "PowerPoint (.pptx)": _ExportEngine.export_pptx,
            "Anki Deck (.apkg)": _ExportEngine.export_anki,
            "CSV (.csv)": _ExportEngine.export_csv,
            "JSON (.json)": _ExportEngine.export_json,
        }

        export_fn = dispatch.get(fmt_label)
        if export_fn is None:
            messagebox.showerror(
                "Export Error",
                f"No exporter is implemented for '{fmt_label}'.",
                parent=self,
            )
            return

        # ── 5/6. Execute — handle success and failure ─────────────────────────
        try:
            if fmt_label in {"Anki Deck (.apkg)", "CSV (.csv)"} and not cards:
                messagebox.showwarning(
                    "Export - No Flashcards",
                    f"'{fmt_label}' requires flashcards, but this run only has summaries.",
                    parent=self,
                )
                return

            export_fn(cards, summaries, path)

            # ── Success ───────────────────────────────────────────────────────
            # Show a transient toast, then close the hub after a short delay.
            self._show_success(f"{fmt_label} saved - {len(cards)} card(s) - {len(summaries)} summary item(s)\n{path}")
            # 1.2 s delay lets the user read the toast before the window closes.
            self.after(1200, self._close)

        except ImportError as exc:
            # genanki not installed — give an actionable pip install message.
            logger.error("Export ImportError: %s", exc)
            self._flash_error_btn()
            messagebox.showerror("Missing Dependency", str(exc), parent=self)

        except OSError as exc:
            # Filesystem error: bad path, no permissions, disk full, etc.
            logger.error("Export OSError: %s", exc)
            self._flash_error_btn()
            messagebox.showerror(
                "Export Failed",
                f"Could not write file:\n{exc}",
                parent=self,
            )

        except Exception as exc:
            # Catch-all: unexpected failures (e.g. malformed card data, genanki bug).
            logger.exception("Unexpected export error: %s", exc)
            self._flash_error_btn()
            messagebox.showerror(
                "Unexpected Export Error",
                f"An unexpected error occurred:\n{type(exc).__name__}: {exc}\n\nCheck the application log for details.",
                parent=self,
            )

    def _flash_error_btn(self) -> None:
        """
        Briefly relabel the Confirm & Save button to signal failure.
        Restores the original label after 2.5 seconds.

        This gives immediate, in-window visual feedback without closing
        the hub — the user can retry or change the save path.
        """
        self._export_bar.set_btn_text("ERROR SAVING")
        self.after(2500, self._export_bar.reset_btn)

    # ── Utility ───────────────────────────────────────────────────────

    def _show_success(self, message: str) -> None:
        """Non-blocking success toast rendered as a temporary overlay window."""
        toast = ctk.CTkToplevel(self)
        toast.overrideredirect(True)  # no title bar or window decorations
        toast.configure(fg_color=_Theme.BG_CARD)

        ctk.CTkLabel(
            toast,
            text=f"Saved: {message}",
            font=_Theme.FONT_MONO,
            text_color=_Theme.SUCCESS,
            fg_color=_Theme.BG_CARD,
            padx=20,
            pady=14,
            corner_radius=_Theme.CORNER_RADIUS,
        ).pack()

        # Anchor the toast near the bottom-left of the hub window
        self.update_idletasks()
        x = self.winfo_x() + 40
        y = self.winfo_y() + self.winfo_height() - 120
        toast.geometry(f"+{x}+{y}")

        # Auto-destroy after 2.8 s
        toast.after(2800, toast.destroy)

    def _close(self) -> None:
        if self._refresh_job is not None:
            try:
                self.after_cancel(self._refresh_job)
            except Exception:
                pass
            self._refresh_job = None
        if self._on_close:
            try:
                self._on_close()
            except Exception:
                pass
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()


# ============================================================
# Convenience launcher (for standalone testing)
# ============================================================


def open_verification_hub(
    parent,
    results: list["GenerationResult"],
    on_close: Callable[[], None] | None = None,
    modal: bool = True,
) -> VerificationHub:
    """
    Convenience wrapper for Module 5 integration.

    Usage:
        from verification_hub import open_verification_hub

        hub = open_verification_hub(
            parent   = self,
            results  = pipeline_results,
            on_close = lambda: self.set_generating_state(False),
            modal    = True,
        )
    """
    hub = VerificationHub(parent=parent, results=results, on_close=on_close)
    if modal:
        hub.grab_set()
    return hub


# ============================================================
# Standalone demo entry point
# ============================================================


def _make_demo_results() -> list["GenerationResult"]:
    """Synthetic data for smoke-testing without the ML stack."""

    topics = [
        (
            "What is mitosis?",
            "Mitosis is the process of cell division resulting in two identical daughter cells.",
            "easy",
            ["biology", "cell-theory"],
        ),
        (
            "Define osmosis.",
            "Osmosis is the movement of water molecules through a semipermeable membrane from an area of low solute concentration to high.",
            "medium",
            ["biology", "chemistry"],
        ),
        (
            "What is Newton's Second Law?",
            "F = ma. The net force on an object equals its mass times its acceleration.",
            "easy",
            ["physics", "mechanics"],
        ),
        (
            "Explain the central dogma of molecular biology.",
            "DNA is transcribed to RNA, which is translated into protein.",
            "medium",
            ["biology", "genetics"],
        ),
        (
            "What is the Heisenberg Uncertainty Principle?",
            "It is impossible to simultaneously know both the exact position and momentum of a particle.",
            "hard",
            ["physics", "quantum-mechanics"],
        ),
        (
            "Define entropy.",
            "Entropy is a measure of disorder or randomness in a thermodynamic system.",
            "medium",
            ["physics", "thermodynamics"],
        ),
        (
            "What is photosynthesis?",
            "The process by which plants convert light energy into chemical energy stored as glucose.",
            "easy",
            ["biology", "botany"],
        ),
        (
            "Explain covalent bonding.",
            "A covalent bond is a chemical bond involving the sharing of electron pairs between atoms.",
            "medium",
            ["chemistry"],
        ),
        (
            "What is the law of conservation of mass?",
            "Matter cannot be created or destroyed; the total mass of reactants equals total mass of products.",
            "easy",
            ["chemistry", "physics"],
        ),
        (
            "Define a derivative in calculus.",
            "The derivative measures the rate of change of a function with respect to a variable.",
            "hard",
            ["mathematics", "calculus"],
        ),
    ]

    r1_cards = [Flashcard(q, a, d, t, i) for i, (q, a, d, t) in enumerate(topics[:7])]
    r2_cards = [Flashcard(q, a, d, t, i) for i, (q, a, d, t) in enumerate(topics[7:])]

    return [
        GenerationResult(
            chunk_index=0,
            source_file="/home/user/Documents/biology_notes.pdf",
            flashcards=r1_cards,
            summary="Overview of cell biology fundamentals.",
            was_vision_chunk=False,
            error=None,
            latency_seconds=4.31,
        ),
        GenerationResult(
            chunk_index=1,
            source_file="/home/user/Documents/physics_lecture.pdf",
            flashcards=r2_cards,
            summary="Introduction to Newtonian mechanics and thermodynamics.",
            was_vision_chunk=True,
            error=None,
            latency_seconds=5.87,
        ),
        # Intentionally failed chunk — exercises the failure banner
        GenerationResult(
            chunk_index=2,
            source_file="/home/user/Documents/scanned_handout.pdf",
            flashcards=[],
            summary="",
            was_vision_chunk=True,
            error="VLM output parse failure: JSON schema mismatch after retry.",
            latency_seconds=2.10,
        ),
    ]


if __name__ == "__main__":
    import sys

    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
        stream=sys.stdout,
    )

    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("dark-blue")

    root = ctk.CTk()
    root.title("MemoForge - Dev Shell (Module 4 test)")
    root.geometry("900x500")
    root.configure(fg_color=_Theme.BG_ROOT)

    demo_results = _make_demo_results()

    ctk.CTkLabel(
        root,
        text="Module 4 standalone demo.\nClick the button to open the Verification & Export Hub.",
        font=("Trebuchet MS", 13),
        text_color="#9a9585",
    ).pack(expand=True)

    ctk.CTkButton(
        root,
        text="OPEN VERIFICATION HUB",
        font=("Courier New", 13, "bold"),
        fg_color=_Theme.ACCENT,
        hover_color=_Theme.ACCENT_HOVER,
        text_color=_Theme.BG_ROOT,
        height=44,
        command=lambda: open_verification_hub(
            root,
            demo_results,
            on_close=lambda: logger.info("Hub closed."),
        ),
    ).pack(pady=20)

    root.mainloop()
