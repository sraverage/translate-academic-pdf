"""Zero-token parallel book preparation orchestrator producing compact source_clean.md and figures."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter

from scripts.book_plan import BookPlan, plan_document
from scripts.models import PdfInspectionError, render_pdf_contact_sheet, run_checked
from scripts.pdf_inspect import normalize_math_text
from scripts.prepare import run_prepare
from scripts.ref_parser import normalize_ascii_key, parse_references_from_pdf

DEFAULT_MAX_WORKERS = 4
_CITE_BRACKET_RE = re.compile(r"\[([A-Za-z0-9,+\s\-˚ı´¨'`’]{2,140})\]")
_SINGLE_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+\-]{1,15}\d{2}[a-z]?$")


def _clean_page_lines(raw_text: str, running_chrome: set[str]) -> str:
    """Strip running headers/footers, page numbers, and soft-dehyphenate prose lines."""
    lines_out: list[str] = []
    raw_lines = raw_text.splitlines()
    for index, raw_line in enumerate(raw_lines):
        stripped = raw_line.strip()
        if not stripped:
            if lines_out and lines_out[-1] != "":
                lines_out.append("")
            continue
        if stripped in running_chrome:
            continue
        if (index < 3 or index >= len(raw_lines) - 2) and re.fullmatch(r"\d{1,4}", stripped):
            continue
        lines_out.append(stripped)

    joined_paragraphs: list[str] = []
    buffer: list[str] = []
    for line in lines_out:
        if not line:
            if buffer:
                joined_paragraphs.append(" ".join(buffer))
                buffer.clear()
            continue
        if buffer and buffer[-1].endswith("-") and not buffer[-1].endswith("--") and re.match(r"^[a-zà-ÿ]{2,}", line):
            buffer[-1] = buffer[-1][:-1] + line
        else:
            buffer.append(line)
    if buffer:
        joined_paragraphs.append(" ".join(buffer))

    return normalize_math_text("\n\n".join(joined_paragraphs))


def _prepare_single_unit(task_payload: dict[str, Any]) -> dict[str, Any]:
    """Prepare one planned unit: split PDF, extract figures, build compact source_clean.md."""
    pdf_path = Path(task_payload["pdf_path"])
    work_dir = Path(task_payload["work_dir"])
    unit = task_payload["unit"]
    unit_id = str(unit["unit_id"])
    start_page = int(unit["pdf_start_page"])
    end_page = int(unit["pdf_end_page"])
    valid_keys = set(task_payload["valid_keys"])
    all_pngs = bool(task_payload["all_pngs"])

    split_pdf = work_dir / "source_splits" / f"{unit_id}.pdf"
    unit_dir = work_dir / "work_units" / unit_id
    unit_dir.mkdir(parents=True, exist_ok=True)

    prep_status = "ok"
    figure_specs: list[dict[str, Any]] = []
    running_chrome: set[str] = set()
    try:
        report = run_prepare(split_pdf, unit_dir, margin_pt=2.0)
        manifest = json.loads(report.manifest_path.read_text(encoding="utf-8"))
        running_chrome = {str(item) for item in manifest.get("running_chrome", [])}
        figure_specs = list(manifest.get("figures", []))
    except (PdfInspectionError, ValueError, OSError) as exc:
        prep_status = f"prepare_fallback: {exc}"

    proc = run_checked(["pdftotext", "-f", str(start_page), "-l", str(end_page), str(pdf_path), "-"], err_cls=PdfInspectionError)
    raw_pages = proc.stdout.split("\f")[: (end_page - start_page + 1)]

    md_sections: list[str] = [
        f"# Unidade `{unit_id}` (páginas PDF {start_page}--{end_page})",
        f"**Fronteira:** {unit['boundary_note']}",
        "",
    ]
    found_keys: list[str] = []
    seen_keys: set[str] = set()
    word_count = 0
    fig_local_pages = {int(fig["page"]) for fig in figure_specs}
    dense_math_set = {int(p_num) for p_num in unit.get("dense_math_pages", [])}

    for local_idx, raw_page_text in enumerate(raw_pages, start=1):
        global_page = start_page + local_idx - 1
        word_count += len(raw_page_text.split())
        cleaned_page = _clean_page_lines(raw_page_text, running_chrome)
        md_sections.append(f"## Página PDF {global_page}\n\n{cleaned_page}\n")

        for grp in _CITE_BRACKET_RE.findall(raw_page_text):
            for tok in grp.split(","):
                cand = normalize_ascii_key(re.sub(r"\s+", "", tok.strip()))
                if (cand in valid_keys or _SINGLE_KEY_RE.match(cand)) and cand not in seen_keys:
                    seen_keys.add(cand)
                    found_keys.append(cand)

        # Render PNG selectively only for pages with figures or dense math (or all if requested).
        if all_pngs or local_idx in fig_local_pages or global_page in dense_math_set:
            png_dir = unit_dir / "page_pngs"
            png_dir.mkdir(parents=True, exist_ok=True)
            run_checked(
                ["pdftoppm", "-png", "-r", "130", "-f", str(global_page), "-l", str(global_page), "-singlefile", str(pdf_path), str(png_dir / f"page-{global_page:03d}")],
                err_cls=PdfInspectionError,
            )

    (unit_dir / "source_clean.md").write_text("\n".join(md_sections), encoding="utf-8")
    (unit_dir / "citations.json").write_text(
        json.dumps(
            {
                "unit_id": unit_id,
                "pdf_pages": [start_page, end_page],
                "source_word_count": word_count,
                "citations_found": found_keys,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    return {
        "unit_id": unit_id,
        "pages": f"{start_page}-{end_page}",
        "words": word_count,
        "figures": len(figure_specs),
        "cites": len(found_keys),
        "status": prep_status,
        "figure_specs": figure_specs,
    }


def _collect_figures_manifest(work_dir: Path, unit_results: list[dict[str, Any]]) -> Path:
    """Copy extracted figure PDFs/PNGs into work_dir/figs and write figures_manifest.json."""
    figs_dir = work_dir / "figs"
    figs_dir.mkdir(parents=True, exist_ok=True)
    manifest_entries: list[dict[str, Any]] = []
    preview_tiles: list[tuple[str, Path]] = []
    fig_counter = 0

    for res in sorted(unit_results, key=lambda item: str(item["unit_id"])):
        unit_id = str(res["unit_id"])
        unit_figs_dir = work_dir / "work_units" / unit_id / "figs"
        for spec in res["figure_specs"]:
            fig_counter += 1
            fig_id = str(spec["fig_id"])
            raw_pdf = unit_figs_dir / f"{fig_id}_raw.pdf"
            raw_png = unit_figs_dir / f"{fig_id}.png"
            dest_name = ""
            if raw_pdf.is_file():
                dest_name = f"fig{fig_counter:02d}.pdf"
                shutil.copy2(raw_pdf, figs_dir / dest_name)
                preview_png = unit_figs_dir / f"{fig_id}_raw.png"
                if preview_png.is_file():
                    preview_tiles.append((f"fig{fig_counter:02d}", preview_png))
            elif raw_png.is_file():
                dest_name = f"fig{fig_counter:02d}.png"
                shutil.copy2(raw_png, figs_dir / dest_name)
                preview_tiles.append((f"fig{fig_counter:02d}", figs_dir / dest_name))

            manifest_entries.append(
                {
                    "fig_num": fig_counter,
                    "unit_id": unit_id,
                    "orig_fig_id": fig_id,
                    "kind": spec.get("kind", ""),
                    "asset": dest_name,
                    "caption": spec.get("caption", ""),
                    "callouts": spec.get("callouts", []),
                }
            )

    manifest_path = figs_dir / "figures_manifest.json"
    manifest_path.write_text(json.dumps(manifest_entries, indent=2, ensure_ascii=False), encoding="utf-8")

    if preview_tiles:
        tiles: list[Image.Image] = []
        for label, img_path in preview_tiles:
            image = Image.open(img_path).convert("RGB")
            canvas = Image.new("RGB", (440, 320), (255, 255, 255))
            image.thumbnail((420, 275))
            canvas.paste(image, ((440 - image.width) // 2, 34 + (275 - image.height) // 2))
            draw = ImageDraw.Draw(canvas)
            draw.rectangle([0, 0, 440, 26], fill=(30, 50, 120))
            draw.text((10, 6), label, fill=(255, 255, 255))
            tiles.append(canvas)
        cols = 4
        rows = (len(tiles) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * 440, rows * 320), (240, 240, 240))
        for idx, tile in enumerate(tiles):
            row_i, col_i = divmod(idx, cols)
            sheet.paste(tile, (col_i * 440, row_i * 320))
        sheet.save(work_dir / "all_figures_qa.png")

    return manifest_path


def prepare_book(pdf_path: Path, work_dir: Path, max_workers: int = DEFAULT_MAX_WORKERS, all_pngs: bool = False) -> BookPlan:
    """Run full zero-token preparation: plan, references, PDF splits, compact markdown, figures."""
    resolved_pdf = Path(pdf_path).resolve()
    resolved_work = Path(work_dir).resolve()
    resolved_work.mkdir(parents=True, exist_ok=True)

    plan = plan_document(resolved_pdf, work_dir=resolved_work)

    valid_keys: list[str] = []
    if plan.references_pages is not None:
        ref_start, ref_end = plan.references_pages
        valid_keys = parse_references_from_pdf(
            resolved_pdf,
            ref_start,
            ref_end,
            resolved_work / "references.tex",
            resolved_work / "valid_cite_keys.json",
        )
    else:
        (resolved_work / "valid_cite_keys.json").write_text("[]", encoding="utf-8")

    splits_dir = resolved_work / "source_splits"
    splits_dir.mkdir(parents=True, exist_ok=True)
    reader = PdfReader(str(resolved_pdf))
    for unit in plan.units:
        split_out = splits_dir / f"{unit.unit_id}.pdf"
        writer = PdfWriter()
        for page_num in range(unit.pdf_start_page, unit.pdf_end_page + 1):
            writer.add_page(reader.pages[page_num - 1])
        with split_out.open("wb") as handle:
            writer.write(handle)

    tasks = [
        {
            "pdf_path": str(resolved_pdf),
            "work_dir": str(resolved_work),
            "unit": unit.to_dict(),
            "valid_keys": valid_keys,
            "all_pngs": all_pngs,
        }
        for unit in plan.units
    ]
    results: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=max(1, max_workers)) as pool:
        futures = {pool.submit(_prepare_single_unit, payload): payload["unit"]["unit_id"] for payload in tasks}
        for future in as_completed(futures):
            results.append(future.result())

    results.sort(key=lambda item: str(item["unit_id"]))
    _collect_figures_manifest(resolved_work, results)
    summary_clean = [{k: v for k, v in item.items() if k != "figure_specs"} for item in results]
    (resolved_work / "book_prepare_summary.json").write_text(
        json.dumps(summary_clean, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return plan


def main() -> None:
    """CLI entrypoint for zero-token parallel book preparation."""
    parser = argparse.ArgumentParser(description="Prepare a full academic book/document for low-token PT-BR translation.")
    parser.add_argument("pdf", type=Path, help="Input PDF path")
    parser.add_argument("--work-dir", required=True, type=Path, help="Workspace directory")
    parser.add_argument("--workers", type=int, default=DEFAULT_MAX_WORKERS, help="Parallel worker processes")
    parser.add_argument("--all-pngs", action="store_true", help="Render PNGs for all pages instead of figure/dense-math only")
    args = parser.parse_args()
    plan = prepare_book(args.pdf, args.work_dir, max_workers=args.workers, all_pngs=args.all_pngs)
    print(f"Prepared {len(plan.units)} unit(s) in {args.work_dir} (mode={plan.mode}).")


if __name__ == "__main__":
    main()
