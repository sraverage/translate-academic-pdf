"""Unit tests for zero-token book automation modules and chapter PDF splitting."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from pypdf import PdfReader, PdfWriter

from scripts.book_plan import _split_chapter_into_units, plan_document
from scripts.book_scaffold import scaffold_book_project
from scripts.latex_build import split_pdf_by_chapters
from scripts.ref_parser import _render_entry_latex, normalize_ascii_key
from scripts.tex_autofix import autofix_tex_text
from scripts.validate_unit import validate_unit


def _make_blank_pdf(path: Path, num_pages: int, with_outline: bool = False) -> None:
    """Create a minimal synthetic multi-page PDF with optional chapter bookmarks."""
    writer = PdfWriter()
    for _idx in range(num_pages):
        writer.add_blank_page(width=595.0, height=842.0)
    if with_outline and num_pages >= 6:
        writer.add_outline_item("1 Introducao", 1)
        writer.add_outline_item("2 Metodos", 3)
        writer.add_outline_item("Referências", 5)
    with path.open("wb") as handle:
        writer.write(handle)


class TestBookAutomation(unittest.TestCase):
    """Tests for book_plan, ref_parser, tex_autofix, book_scaffold, validate_unit, and split_pdf_by_chapters."""

    def test_split_chapter_aligns_on_section_boundaries(self) -> None:
        """Long chapters must split cleanly on section headings without losing pages."""
        page_texts = [
            "3 Main Chapter\n3.1 Intro\n" + ("word " * 800),
            "3.2 Details\n" + ("word " * 800),
            "3.3 More\n" + ("word " * 800),
            "3.4 Wrapup\n" + ("word " * 800),
        ]
        # Build synthetic 14-page text list so MAX_PAGES_PER_UNIT=12 triggers split.
        long_pages = [page_texts[i % len(page_texts)] if i in (0, 6, 10) else ("text " * 50) for i in range(14)]
        units = _split_chapter_into_units(3, "Main Chapter", 1, 14, long_pages)
        self.assertGreaterEqual(len(units), 2)
        self.assertEqual(units[0].pdf_start_page, 1)
        self.assertEqual(units[-1].pdf_end_page, 14)
        self.assertTrue(units[0].has_chapter)
        self.assertFalse(units[1].has_chapter)

    def test_ref_parser_ot1_accents_and_cited_at_stripping(self) -> None:
        """OT1 spacing accents, Cited at suffixes, and duplicate keys normalize cleanly."""
        self.assertEqual(normalize_ascii_key("H˚as99"), "Has99")
        self.assertEqual(normalize_ascii_key("Arı09"), "Ari09")
        spans = [
            [("CMR10", 100.0, "G¨odel and Chv´atal. "), ("CMTI10", 100.0, "Journal"), ("CMR10", 100.0, ", 2019. Cited at 12, xiii")],
        ]
        rendered = _render_entry_latex(spans)
        self.assertIn('G\\"{o}del', rendered)
        self.assertIn("Chv\\'{a}tal", rendered)
        self.assertIn("\\textit{Journal}", rendered)
        self.assertNotIn("Cited at", rendered)

    def test_tex_autofix_cleans_wrappers_captions_and_cites(self) -> None:
        """tex_autofix strips document wrappers, English caption prefixes, and normalizes citations."""
        raw = (
            "\\documentclass{article}\\begin{document}\n"
            "Veja [AB09] e \\cite{BCE+ 95}.\n"
            "\\begin{figure}\\caption{Figure 3. Um grafo.}\n"
            "\\end{figure}\n"
            "\\end{document}\n"
        )
        fixed = autofix_tex_text(raw, valid_keys={"AB09", "BCE+95"})
        self.assertNotIn("\\documentclass", fixed)
        self.assertNotIn("\\end{document}", fixed)
        self.assertIn("\\cite{AB09}", fixed)
        self.assertIn("\\cite{BCE+95}", fixed)
        self.assertIn("\\caption{Um grafo.}", fixed)

    def test_scaffold_and_validate_unit_happy_path(self) -> None:
        """Scaffolded unit passes validate_unit including standalone pdflatex compile."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            (work / "book_plan.json").write_text(
                json.dumps(
                    {
                        "source_pdf": "dummy.pdf",
                        "mode": "book",
                        "total_pages": 4,
                        "frontmatter_pages": None,
                        "references_pages": None,
                        "units": [
                            {
                                "unit_id": "ch01",
                                "chapter_number": 1,
                                "chapter_title": "Intro",
                                "has_chapter": True,
                                "pdf_start_page": 1,
                                "pdf_end_page": 4,
                                "word_count": 10,
                                "min_sections": 1,
                                "start_section_marker": "",
                                "end_section_marker": "",
                                "boundary_note": "Full ch01",
                                "dense_math_pages": [],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (work / "valid_cite_keys.json").write_text("[]", encoding="utf-8")
            scaffold_book_project(work, book_title="Teste", book_author="Autor")
            (work / "chapters" / "ch01.tex").write_text(
                "\\chapter{Introdução}\\label{ch:1}\n\\section{Motivação}\\label{sec:1.1}\nTexto traduzido completo.\n",
                encoding="utf-8",
            )
            issues = validate_unit(work, "ch01", compile_tex=True)
            self.assertEqual(issues, [])

    def test_split_pdf_by_chapters_preserves_all_pages(self) -> None:
        """split_pdf_by_chapters slices outline chapters cleanly with exact page conservation."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src_pdf = tmp_dir / "book.pdf"
            _make_blank_pdf(src_pdf, 7, with_outline=True)
            out_dir = tmp_dir / "splits"
            results = split_pdf_by_chapters(src_pdf, out_dir)
            self.assertEqual(len(results), 4)
            total_split_pages = sum(len(PdfReader(str(p)).pages) for p, _, _ in results)
            self.assertEqual(total_split_pages, 7)

    def test_plan_document_detects_article_mode_for_short_pdf(self) -> None:
        """Short PDFs (<35 pages) are classified as single-unit article mode."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            short_pdf = tmp_dir / "paper.pdf"
            _make_blank_pdf(short_pdf, 4, with_outline=False)
            plan = plan_document(short_pdf, work_dir=tmp_dir / "work")
            self.assertEqual(plan.mode, "article")
            self.assertEqual(len(plan.units), 1)


if __name__ == "__main__":
    unittest.main()
