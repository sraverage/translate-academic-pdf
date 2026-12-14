"""Full-book 3-pass pdflatex compiler, strict log audit, mandatory chapter PDF splitter, and QA renderer."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import subprocess

from PIL import Image, ImageDraw

from scripts.latex_build import LatexLogAudit, audit_latex_log, split_pdf_by_chapters
from scripts.models import LatexBuildError, run_checked

DEFAULT_OVERFULL_THRESHOLD_PT = 10.0


@dataclass(frozen=True)
class BookBuildResult:
    """Summary of full-book build, chapter PDF splits, and QA sheets."""

    pdf_path: Path
    chapters_dir: Path
    chapter_pdfs: tuple[tuple[Path, int, int], ...]
    audit: LatexLogAudit
    qa_sheets: tuple[Path, ...]


def _render_qa_sheet(pdf_path: Path, page_nums: list[int], out_png: Path, tmp_dir: Path) -> Path:
    """Render selected pages of compiled PDF into a labeled QA contact sheet."""
    tiles: list[Image.Image] = []
    for pnum in page_nums:
        stem = tmp_dir / f"qa_p{pnum:03d}"
        run_checked(
            ["pdftoppm", "-png", "-r", "110", "-f", str(pnum), "-l", str(pnum), "-singlefile", str(pdf_path), str(stem)],
            err_cls=LatexBuildError,
        )
        image = Image.open(f"{stem}.png").convert("RGB")
        image.thumbnail((460, 620))
        draw = ImageDraw.Draw(image)
        draw.rectangle([4, 4, 86, 24], fill=(20, 50, 130))
        draw.text((10, 7), f"p.{pnum}", fill=(255, 255, 255))
        tiles.append(image)

    cols = min(4, max(1, len(tiles)))
    rows = (len(tiles) + cols - 1) // cols
    tile_w = max(tile.width for tile in tiles)
    tile_h = max(tile.height for tile in tiles)
    sheet = Image.new("RGB", (cols * tile_w, rows * tile_h), (235, 235, 235))
    for idx, tile in enumerate(tiles):
        row_i, col_i = divmod(idx, cols)
        sheet.paste(tile, (col_i * tile_w, row_i * tile_h))
    out_png.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_png)
    return out_png


def build_book(
    project_dir: Path,
    output_pdf: Path,
    work_dir: Path | None = None,
    overfull_threshold_pt: float = DEFAULT_OVERFULL_THRESHOLD_PT,
    strict: bool = True,
    render_qa: bool = True,
) -> BookBuildResult:
    """Compile main.tex 3 times, audit log, split into per-chapter PDFs, and render QA sheets."""
    resolved_proj = Path(project_dir).resolve()
    main_tex = resolved_proj / "main.tex"
    if not main_tex.is_file():
        raise LatexBuildError(f"Master LaTeX file not found: {main_tex}")

    resolved_work = Path(work_dir).resolve() if work_dir is not None else resolved_proj
    build_dir = resolved_work / "build"
    build_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        "pdflatex",
        "-interaction=nonstopmode",
        "-halt-on-error",
        f"-output-directory={build_dir}",
        str(main_tex),
    ]
    for _pass in range(3):
        run_checked(cmd, cwd=resolved_proj, err_cls=LatexBuildError)

    log_path = build_dir / "main.log"
    compiled_pdf = build_dir / "main.pdf"
    if not log_path.is_file() or not compiled_pdf.is_file():
        raise LatexBuildError(f"Expected main.pdf and main.log in {build_dir}")

    audit = audit_latex_log(log_path.read_text(encoding="utf-8", errors="replace"))
    if audit.error_count > 0:
        raise LatexBuildError(f"pdflatex reported {audit.error_count} fatal error(s).")
    if strict:
        if audit.undefined_refs:
            raise LatexBuildError(f"Undefined references: {', '.join(audit.undefined_refs[:15])}")
        if audit.undefined_cites:
            raise LatexBuildError(f"Undefined citations: {', '.join(audit.undefined_cites[:15])}")
        if audit.font_warnings:
            raise LatexBuildError(f"Font warnings encountered: {audit.font_warnings[0]}")
        if audit.max_overfull_hbox_pt > overfull_threshold_pt:
            raise LatexBuildError(
                f"Overfull \\hbox {audit.max_overfull_hbox_pt:.2f}pt exceeds threshold {overfull_threshold_pt:.2f}pt."
            )

    final_pdf = Path(output_pdf).resolve()
    final_pdf.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(compiled_pdf, final_pdf)

    # Always generate 1 separate PDF per chapter alongside the full compiled book.
    chapters_out_dir = final_pdf.parent / f"{final_pdf.stem}_capitulos"
    chapter_pdfs = tuple(split_pdf_by_chapters(final_pdf, chapters_out_dir))

    qa_sheets: list[Path] = []
    if render_qa:
        qa_dir = resolved_work / "final_qa"
        qa_dir.mkdir(parents=True, exist_ok=True)
        txt_proc = run_checked(["pdftotext", str(final_pdf), "-"], err_cls=LatexBuildError)
        pages_txt = txt_proc.stdout.split("\f")[:-1]
        total_p = len(pages_txt)

        fig_pages = [
            idx for idx, ptxt in enumerate(pages_txt, start=1)
            if re.search(r"(?m)^Figura\s+\d+(?:\.\d+)?[:.]", ptxt)
        ]
        sample_pages = sorted({p for p in [1, 3, 4, 5, 7, 13, total_p - 1, total_p] if 1 <= p <= total_p})
        if sample_pages:
            qa_sheets.append(_render_qa_sheet(final_pdf, sample_pages[:8], qa_dir / "qa_front_and_refs.png", qa_dir))
        if fig_pages:
            qa_sheets.append(_render_qa_sheet(final_pdf, fig_pages[:12], qa_dir / "qa_figures.png", qa_dir))

    return BookBuildResult(
        pdf_path=final_pdf,
        chapters_dir=chapters_out_dir,
        chapter_pdfs=chapter_pdfs,
        audit=audit,
        qa_sheets=tuple(qa_sheets),
    )


def main() -> None:
    """CLI entrypoint for full-book 3-pass compilation and chapter splitting."""
    parser = argparse.ArgumentParser(description="Compile full book, audit log, and always output per-chapter PDFs.")
    parser.add_argument("--project-dir", required=True, type=Path, help="LaTeX project directory containing main.tex")
    parser.add_argument("--work-dir", type=Path, default=None, help="Workspace directory for build/ and final_qa/")
    parser.add_argument("-o", "--output", required=True, type=Path, help="Destination full book PDF path")
    parser.add_argument("--overfull-threshold", type=float, default=DEFAULT_OVERFULL_THRESHOLD_PT, help="Max allowed Overfull hbox in pt")
    parser.add_argument("--no-strict", action="store_true", help="Allow warnings/overfull boxes above threshold")
    parser.add_argument("--no-qa", action="store_true", help="Skip rendering QA contact sheets")
    args = parser.parse_args()

    res = build_book(
        args.project_dir,
        output_pdf=args.output,
        work_dir=args.work_dir,
        overfull_threshold_pt=args.overfull_threshold,
        strict=not args.no_strict,
        render_qa=not args.no_qa,
    )
    print(
        f"Built {res.pdf_path} + {len(res.chapter_pdfs)} chapter PDFs in {res.chapters_dir} "
        f"(max overfull={res.audit.max_overfull_hbox_pt:.2f}pt)."
    )


if __name__ == "__main__":
    main()
