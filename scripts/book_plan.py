"""Automatic document structure planner detecting articles vs books and section-aligned chapter splits."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import subprocess
from typing import Any

from pypdf import PdfReader

from scripts.models import PdfInspectionError, run_checked

BOOK_MIN_PAGES = 35
MAX_PAGES_PER_UNIT = 12
MAX_WORDS_PER_UNIT = 7500
DENSE_MATH_SYMBOL_THRESHOLD = 14

_SECTION_HEAD_RE = re.compile(r"(?m)^\s*(\d+\.\d+(?:\.\d+)?)\s+([A-ZÀ-ÿ][^\n]{2,110})$")
_CHAPTER_HEAD_RE = re.compile(r"(?m)^\s*(?:Chapter\s+(\d+)|(\d+)\s+([A-Z][^\n]{2,90}))\s*$")
_REFERENCES_HEAD_RE = re.compile(r"(?m)^\s*(?:References|Bibliography|Refer[êe]ncias)\s*$")
_FRONT_TITLES = {"acknowledgments", "preface", "contents", "table of contents", "dedication", "foreword", "agradecimentos", "prefacio", "sumario"}
_MATH_DENSITY_RE = re.compile(r"[∑∏∫∂∇∀∃∈∉⊆⊂⊇⊃≤≥≠≈≡×·⊕⊗∧∨¬α-ωΑ-Ω]")


@dataclass(frozen=True)
class PlannedUnit:
    """One translation unit aligned to chapter/section boundaries."""

    unit_id: str
    chapter_number: int
    chapter_title: str
    has_chapter: bool
    pdf_start_page: int
    pdf_end_page: int
    word_count: int
    min_sections: int
    start_section_marker: str
    end_section_marker: str
    boundary_note: str
    dense_math_pages: tuple[int, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize planned unit to a JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class BookPlan:
    """Complete structural plan for translating an academic PDF."""

    source_pdf: str
    mode: str
    total_pages: int
    frontmatter_pages: tuple[int, int] | None
    references_pages: tuple[int, int] | None
    units: tuple[PlannedUnit, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize full book plan to a JSON-compatible dictionary."""
        return {
            "source_pdf": self.source_pdf,
            "mode": self.mode,
            "total_pages": self.total_pages,
            "frontmatter_pages": list(self.frontmatter_pages) if self.frontmatter_pages else None,
            "references_pages": list(self.references_pages) if self.references_pages else None,
            "units": [unit.to_dict() for unit in self.units],
        }


def _extract_page_texts(pdf_path: Path, total_pages: int) -> list[str]:
    """Extract per-page plain text via pdftotext in one pass."""
    proc = run_checked(["pdftotext", str(pdf_path), "-"], err_cls=PdfInspectionError)
    pages = proc.stdout.split("\f")
    if len(pages) > total_pages:
        pages = pages[:total_pages]
    while len(pages) < total_pages:
        pages.append("")
    return pages


def _detect_sections_on_page(page_text: str) -> list[tuple[str, str]]:
    """Return ordered list of (section_number, section_title) on a page."""
    found: list[tuple[str, str]] = []
    for match in _SECTION_HEAD_RE.finditer(page_text):
        sec_num = match.group(1).strip()
        sec_title = match.group(2).strip()
        if "..." in sec_title:
            continue
        found.append((sec_num, sec_title))
    return found


def _is_dense_math_page(page_text: str) -> bool:
    """Return True when a page has enough math glyphs to warrant visual PNG reference."""
    symbol_hits = len(_MATH_DENSITY_RE.findall(page_text))
    return symbol_hits >= DENSE_MATH_SYMBOL_THRESHOLD


def _outline_chapters(reader: PdfReader, total_pages: int) -> tuple[list[tuple[int, str]], int | None]:
    """Extract top-level chapter starts and references start page from PDF outline."""
    top_items: list[tuple[int, str]] = []
    if not reader.outline:
        return [], None
    for item in reader.outline:
        if isinstance(item, list):
            continue
        try:
            page_num = reader.get_destination_page_number(item) + 1
        except (ValueError, TypeError, KeyError):
            continue
        top_items.append((page_num, str(item.title).strip()))

    if not top_items:
        return [], None

    refs_page: int | None = None
    chapters: list[tuple[int, str]] = []
    for page_num, title in top_items:
        lowered = title.lower()
        if any(tok in lowered for tok in ("reference", "bibliography", "referências", "referencias")):
            refs_page = page_num
            continue
        if any(tok in lowered for tok in _FRONT_TITLES):
            continue
        if re.match(r"^(?:index|indice|índice|appendix|apêndice)\b", lowered):
            if refs_page is None:
                refs_page = page_num
            continue
        chapters.append((page_num, title))
    return chapters, refs_page


def _fallback_toc_chapters(page_texts: list[str]) -> tuple[list[tuple[int, str]], int | None]:
    """Fallback chapter & references detection when PDF lacks outline bookmarks."""
    refs_page: int | None = None
    for idx, text in enumerate(page_texts, start=1):
        head_lines = "\n".join(text.splitlines()[:6])
        if _REFERENCES_HEAD_RE.search(head_lines) and idx > max(1, len(page_texts) // 2):
            refs_page = idx
            break

    chapters: list[tuple[int, str]] = []
    seen_nums: set[int] = set()
    limit_page = (refs_page - 1) if refs_page else len(page_texts)
    for idx in range(1, limit_page + 1):
        top_lines = "\n".join(line.strip() for line in page_texts[idx - 1].splitlines()[:5] if line.strip())
        match = _CHAPTER_HEAD_RE.search(top_lines)
        if not match:
            continue
        ch_num = int(match.group(1) or match.group(2))
        if ch_num in seen_nums or ch_num <= 0 or ch_num > 60:
            continue
        if seen_nums and ch_num != max(seen_nums) + 1:
            continue
        seen_nums.add(ch_num)
        title = match.group(3) or f"Chapter {ch_num}"
        chapters.append((idx, title.strip()))
    return chapters, refs_page


def _split_chapter_into_units(chapter_num: int, chapter_title: str, start_page: int, end_page: int, page_texts: list[str]) -> list[PlannedUnit]:
    """Split a single chapter into units <= MAX_PAGES_PER_UNIT aligned on section headings."""
    total_ch_pages = end_page - start_page + 1
    page_words = [len(page_texts[p - 1].split()) for p in range(start_page, end_page + 1)]
    total_words = sum(page_words)

    if total_ch_pages <= MAX_PAGES_PER_UNIT and total_words <= MAX_WORDS_PER_UNIT:
        secs_count = sum(len(_detect_sections_on_page(page_texts[p - 1])) for p in range(start_page, end_page + 1))
        dense_pages = tuple(p for p in range(start_page, end_page + 1) if _is_dense_math_page(page_texts[p - 1]))
        return [
            PlannedUnit(
                unit_id=f"ch{chapter_num:02d}",
                chapter_number=chapter_num,
                chapter_title=chapter_title,
                has_chapter=True,
                pdf_start_page=start_page,
                pdf_end_page=end_page,
                word_count=total_words,
                min_sections=secs_count,
                start_section_marker="",
                end_section_marker="",
                boundary_note=f"Capítulo {chapter_num} completo (pp. {start_page}-{end_page}).",
                dense_math_pages=dense_pages,
            )
        ]

    # Collect candidate split pages that introduce a new numbered section (ch_num.Y).
    section_pages: list[tuple[int, str, str]] = []
    for page_num in range(start_page + 1, end_page + 1):
        for sec_num, sec_title in _detect_sections_on_page(page_texts[page_num - 1]):
            if sec_num.startswith(f"{chapter_num}.") and sec_num.count(".") == 1:
                section_pages.append((page_num, sec_num, sec_title))

    chosen_splits: list[tuple[int, str, str]] = []
    cur_start = start_page
    cur_words = 0
    for page_num in range(start_page, end_page + 1):
        cur_words += len(page_texts[page_num - 1].split())
        if (page_num - cur_start + 1) >= MAX_PAGES_PER_UNIT or cur_words >= MAX_WORDS_PER_UNIT:
            # Find nearest section start near page_num (preferring <= page_num, else next available).
            candidates_before = [sp for sp in section_pages if cur_start + 2 <= sp[0] <= page_num]
            chosen = candidates_before[-1] if candidates_before else next((sp for sp in section_pages if sp[0] > page_num), None)
            if chosen is not None and (not chosen_splits or chosen[0] > chosen_splits[-1][0]):
                chosen_splits.append(chosen)
                cur_start = chosen[0]
                cur_words = sum(len(page_texts[p - 1].split()) for p in range(cur_start, page_num + 1))

    if not chosen_splits:
        mid_page = start_page + total_ch_pages // 2
        chosen_splits = [(mid_page, "", "")]

    boundaries: list[tuple[int, int, str, str]] = []
    prev_start = start_page
    prev_marker = ""
    for split_page, sec_num, sec_title in chosen_splits:
        marker = f"{sec_num} {sec_title}".strip()
        boundaries.append((prev_start, split_page - 1, prev_marker, marker))
        prev_start = split_page
        prev_marker = marker
    boundaries.append((prev_start, end_page, prev_marker, ""))

    units: list[PlannedUnit] = []
    for part_idx, (u_start, u_end, start_m, end_m) in enumerate(boundaries, start=1):
        u_words = sum(len(page_texts[p - 1].split()) for p in range(u_start, u_end + 1))
        secs_count = sum(len(_detect_sections_on_page(page_texts[p - 1])) for p in range(u_start, u_end + 1))
        dense_pages = tuple(p for p in range(u_start, u_end + 1) if _is_dense_math_page(page_texts[p - 1]))
        note_parts = [f"Capítulo {chapter_num} (parte {part_idx}/{len(boundaries)}, pp. {u_start}-{u_end})."]
        if start_m:
            note_parts.append(f"Comece diretamente na seção '{start_m}' (pule linhas anteriores da p.{u_start}).")
        if end_m:
            note_parts.append(f"Termine imediatamente antes da seção '{end_m}' (leia o topo da p.{u_end + 1} se necessário).")
        units.append(
            PlannedUnit(
                unit_id=f"ch{chapter_num:02d}_p{part_idx}",
                chapter_number=chapter_num,
                chapter_title=chapter_title,
                has_chapter=(part_idx == 1),
                pdf_start_page=u_start,
                pdf_end_page=u_end,
                word_count=u_words,
                min_sections=max(1, secs_count),
                start_section_marker=start_m,
                end_section_marker=end_m,
                boundary_note=" ".join(note_parts),
                dense_math_pages=dense_pages,
            )
        )
    return units


def plan_document(pdf_path: Path, work_dir: Path | None = None) -> BookPlan:
    """Analyze PDF structure and emit a section-aligned translation plan."""
    resolved_pdf = Path(pdf_path).resolve()
    reader = PdfReader(str(resolved_pdf))
    total_pages = len(reader.pages)
    page_texts = _extract_page_texts(resolved_pdf, total_pages)

    outline_chapters, refs_page = _outline_chapters(reader, total_pages)
    if not outline_chapters:
        outline_chapters, fallback_refs = _fallback_toc_chapters(page_texts)
        if refs_page is None:
            refs_page = fallback_refs

    is_book = total_pages >= BOOK_MIN_PAGES and len(outline_chapters) >= 2
    if not is_book:
        dense_pages = tuple(p for p in range(1, total_pages + 1) if _is_dense_math_page(page_texts[p - 1]))
        secs_count = sum(len(_detect_sections_on_page(txt)) for txt in page_texts)
        single_unit = PlannedUnit(
            unit_id="doc_full",
            chapter_number=1,
            chapter_title=resolved_pdf.stem,
            has_chapter=False,
            pdf_start_page=1,
            pdf_end_page=total_pages,
            word_count=sum(len(txt.split()) for txt in page_texts),
            min_sections=secs_count,
            start_section_marker="",
            end_section_marker="",
            boundary_note=f"Documento único completo (pp. 1-{total_pages}).",
            dense_math_pages=dense_pages,
        )
        plan = BookPlan(
            source_pdf=str(resolved_pdf),
            mode="article",
            total_pages=total_pages,
            frontmatter_pages=None,
            references_pages=None,
            units=(single_unit,),
        )
    else:
        first_ch_page = outline_chapters[0][0]
        frontmatter_range = (1, first_ch_page - 1) if first_ch_page > 1 else None
        refs_range = (refs_page, total_pages) if refs_page is not None and refs_page <= total_pages else None
        body_end_limit = (refs_page - 1) if refs_page is not None else total_pages

        all_units: list[PlannedUnit] = []
        for idx, (ch_start, ch_title) in enumerate(outline_chapters):
            if ch_start > body_end_limit:
                continue
            ch_end = (outline_chapters[idx + 1][0] - 1) if idx + 1 < len(outline_chapters) else body_end_limit
            ch_end = min(ch_end, body_end_limit)
            ch_num = idx + 1
            num_match = re.match(r"^(\d+)\b", ch_title)
            if num_match:
                ch_num = int(num_match.group(1))
            all_units.extend(_split_chapter_into_units(ch_num, ch_title, ch_start, ch_end, page_texts))

        plan = BookPlan(
            source_pdf=str(resolved_pdf),
            mode="book",
            total_pages=total_pages,
            frontmatter_pages=frontmatter_range,
            references_pages=refs_range,
            units=tuple(all_units),
        )

    if work_dir is not None:
        resolved_work = Path(work_dir).resolve()
        resolved_work.mkdir(parents=True, exist_ok=True)
        (resolved_work / "book_plan.json").write_text(
            json.dumps(plan.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    return plan


def main() -> None:
    """CLI entrypoint for automatic PDF structure planning."""
    parser = argparse.ArgumentParser(description="Plan article or multi-chapter book translation units.")
    parser.add_argument("pdf", type=Path, help="Input PDF path")
    parser.add_argument("--work-dir", required=True, type=Path, help="Workspace directory")
    args = parser.parse_args()
    plan = plan_document(args.pdf, work_dir=args.work_dir)
    print(f"Planned mode={plan.mode} ({plan.total_pages} pp.): {len(plan.units)} unit(s), refs={plan.references_pages}")


if __name__ == "__main__":
    main()
