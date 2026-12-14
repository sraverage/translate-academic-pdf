"""Single-command preparation orchestrator combining inspection, vectors, rasters, and scaffold."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import shutil

from scripts.figure_extract import extract_vector_figure
from scripts.models import (
    CroppedFigureResult,
    PdfPipelineError,
    RasterRegionProposal,
    run_checked,
)
from scripts.pdf_inspect import inspect_pdf
from scripts.raster_clean import build_raster_spec_payload, propose_raster_regions
from scripts.tex_scaffold import generate_tex_scaffold


@dataclass(frozen=True)
class PrepareReport:
    """Output summary from preparing an academic PDF for translation."""

    work_dir: Path
    manifest_path: Path
    vectors_json: Path
    raster_spec_json: Path | None
    draft_tex: Path
    figure_count: int
    vector_count: int
    raster_count: int


def run_prepare(
    pdf_path: Path, work_dir: Path, margin_pt: float = 2.0
) -> PrepareReport:
    """Inspect PDF, extract vectors, propose raster masks, and scaffold draft.tex in one call."""
    pdf_path = Path(pdf_path).resolve()
    work_dir = Path(work_dir).resolve()
    figs_dir = work_dir / "figs"
    figs_dir.mkdir(parents=True, exist_ok=True)

    manifest = inspect_pdf(pdf_path, work_dir)
    manifest_path = work_dir / "manifest.json"

    vectors_by_id: dict[str, CroppedFigureResult] = {}
    for fig in manifest.figures:
        if fig.kind in ("VECTOR_CLEAN", "VECTOR_TEXT_OVERLAY"):
            vectors_by_id[fig.fig_id] = extract_vector_figure(
                pdf_path, fig, figs_dir, margin_pt=margin_pt
            )

    vectors_json = figs_dir / "extracted_vectors.json"
    vectors_json.write_text(
        json.dumps([v.to_dict() for v in vectors_by_id.values()], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    raster_figs = [f for f in manifest.figures if f.kind == "RASTER_OVERLAY"]
    raster_files_by_id: dict[str, tuple[Path, RasterRegionProposal | None]] = {}
    raster_spec_json: Path | None = None

    if raster_figs:
        raw_dir = work_dir / "raw_rasters"
        raw_dir.mkdir(parents=True, exist_ok=True)
        run_checked(
            ["pdfimages", "-png", str(pdf_path), str(raw_dir / "raw")],
            err_cls=PdfPipelineError,
        )
        spec_items: list[tuple[Path, Path, RasterRegionProposal]] = []
        for fig in raster_figs:
            if fig.raster_index is None:
                continue
            raw_candidate = raw_dir / f"raw-{fig.raster_index:03d}.png"
            if not raw_candidate.is_file():
                continue
            dest_png = figs_dir / f"{fig.fig_id}.png"
            shutil.copy2(raw_candidate, dest_png)
            prop_png = figs_dir / f"{fig.fig_id}_proposals.png"
            proposal = propose_raster_regions(dest_png, output_proposals_png=prop_png)
            raster_files_by_id[fig.fig_id] = (dest_png, proposal)
            spec_items.append((raw_candidate, dest_png, proposal))

        if spec_items:
            raster_spec_json = work_dir / "raster_spec.json"
            raster_spec_json.write_text(
                json.dumps(build_raster_spec_payload(spec_items), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

    draft_tex = generate_tex_scaffold(
        manifest=manifest,
        vectors_by_id=vectors_by_id,
        raster_files_by_id=raster_files_by_id,
        out_tex_path=work_dir / "draft.tex",
        graphics_dir=figs_dir,
    )

    return PrepareReport(
        work_dir=work_dir,
        manifest_path=manifest_path,
        vectors_json=vectors_json,
        raster_spec_json=raster_spec_json,
        draft_tex=draft_tex,
        figure_count=len(manifest.figures),
        vector_count=len(vectors_by_id),
        raster_count=len(raster_files_by_id),
    )


def main() -> None:
    """CLI entrypoint for 1-command PDF translation preparation."""
    parser = argparse.ArgumentParser(
        description="Prepare an academic PDF for PT-BR translation in one step."
    )
    parser.add_argument("pdf", type=Path, help="Input PDF path")
    parser.add_argument("--work-dir", required=True, type=Path, help="Workspace directory")
    parser.add_argument("--margin", type=float, default=2.0, help="Crop margin in pt")
    args = parser.parse_args()
    rep = run_prepare(args.pdf, args.work_dir, margin_pt=args.margin)
    print(
        f"Prepared {rep.figure_count} figures ({rep.vector_count} vector, {rep.raster_count} raster) "
        f"and scaffolded {rep.draft_tex}."
    )


if __name__ == "__main__":
    main()
