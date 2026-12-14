"""Coordinate-aware PDF vector figure filtering, cropping, and TikZ reprojection."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
import re
import tempfile
from typing import Any

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream, RectangleObject

from scripts.models import (
    BBox,
    CalloutAnchor,
    CroppedFigureResult,
    DocumentManifest,
    FigureCropError,
    FigureSpec,
    reproject_to_norm,
    run_checked,
    top_to_pdf,
)

Affine = tuple[float, float, float, float, float, float]
IDENTITY_AFFINE: Affine = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_TEXT_SHOW_OPS = {b"Tj", b"TJ", b"'", b'"'}
_HIRES_BBOX_RE = re.compile(
    r"%%HiResBoundingBox:\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)"
)


def _as_affine(operands: list[Any]) -> Affine:
    """Build a 6-tuple Affine matrix directly from PDF numeric operands."""
    return (
        float(operands[0]),
        float(operands[1]),
        float(operands[2]),
        float(operands[3]),
        float(operands[4]),
        float(operands[5]),
    )


def _mul_affine(m1: Affine, m2: Affine) -> Affine:
    """Multiply two 2D PDF row-vector affine matrices: M1 * M2."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


def _extract_text_from_operands(operands: list[Any], op: bytes) -> str:
    """Extract concatenated string payload from a PDF text-showing operator."""
    if op == b'"' and len(operands) >= 3:
        return str(operands[2])
    if op in (b"Tj", b"'") and operands:
        return str(operands[0])
    if op == b"TJ" and operands and isinstance(operands[0], list):
        return "".join(str(item) for item in operands[0] if isinstance(item, str))
    return ""


def _filter_content_stream(
    cs: ContentStream,
    keep_bbox_pdf: BBox,
    drop_boxes_pdf: tuple[BBox, ...],
    drop_patterns: tuple[re.Pattern[str], ...],
) -> tuple[ContentStream, int]:
    """Strip text-showing ops outside keep_bbox_pdf or matching drop boxes/patterns."""
    ctm_stack: list[Affine] = []
    ctm: Affine = IDENTITY_AFFINE
    t_m: Affine = IDENTITY_AFFINE
    t_lm: Affine = IDENTITY_AFFINE
    t_l = 0.0
    in_text = False
    removed = 0
    new_ops: list[tuple[list[Any], bytes]] = []

    for operands, op in cs.operations:
        if op == b"q":
            ctm_stack.append(ctm)
        elif op == b"Q":
            if ctm_stack:
                ctm = ctm_stack.pop()
        elif op == b"cm" and len(operands) >= 6:
            ctm = _mul_affine(_as_affine(operands), ctm)
        elif op == b"BT":
            in_text = True
            t_m = IDENTITY_AFFINE
            t_lm = IDENTITY_AFFINE
            t_l = 0.0
        elif op == b"ET":
            in_text = False
        elif in_text and op == b"Tm" and len(operands) >= 6:
            t_m = t_lm = _as_affine(operands)
        elif in_text and op == b"TL" and operands:
            t_l = float(operands[0])
        elif in_text and op in (b"Td", b"TD") and len(operands) >= 2:
            tx, ty = float(operands[0]), float(operands[1])
            if op == b"TD":
                t_l = -ty
            t_lm = _mul_affine((1.0, 0.0, 0.0, 1.0, tx, ty), t_lm)
            t_m = t_lm
        elif in_text and op == b"T*":
            t_lm = _mul_affine((1.0, 0.0, 0.0, 1.0, 0.0, -t_l), t_lm)
            t_m = t_lm
        elif op in _TEXT_SHOW_OPS:
            if op in (b"'", b'"'):
                t_lm = _mul_affine((1.0, 0.0, 0.0, 1.0, 0.0, -t_l), t_lm)
                t_m = t_lm
            rendered = _mul_affine(t_m, ctm)
            x_pdf, y_pdf = rendered[4], rendered[5]
            txt = _extract_text_from_operands(operands, op)
            outside = not keep_bbox_pdf.contains_point(x_pdf, y_pdf, margin=2.0)
            in_drop_box = any(b.contains_point(x_pdf, y_pdf, margin=0.0) for b in drop_boxes_pdf)
            matches_pat = any(p.search(txt) for p in drop_patterns) if txt else False
            if outside or in_drop_box or matches_pat:
                removed += 1
                if op in (b"'", b'"'):
                    new_ops.append(([], b"T*"))
                continue
        new_ops.append((operands, op))

    cs.operations = new_ops
    return cs, removed


def _measure_gs_bbox(pdf_path: Path) -> BBox:
    """Measure the tight ink bounding box of a single-page PDF via Ghostscript."""
    proc = run_checked(
        ["gs", "-q", "-dNOPAUSE", "-dBATCH", "-sDEVICE=bbox", str(pdf_path)],
        err_cls=FigureCropError,
    )
    matches = _HIRES_BBOX_RE.findall(proc.stderr or "")
    if not matches:
        raise FigureCropError(f"Ghostscript bbox returned no bounding box for {pdf_path}")
    x0, y0, x1, y1 = (float(v) for v in matches[-1])
    if x1 <= x0 or y1 <= y0:
        raise FigureCropError(
            f"Empty tight bounding box from Ghostscript for {pdf_path}: {(x0, y0, x1, y1)}"
        )
    return BBox(x0, y0, x1, y1)


def _read_mediabox(pdf_path: Path) -> BBox:
    """Read page 0 MediaBox from a PDF file."""
    reader = PdfReader(str(pdf_path))
    if not reader.pages:
        raise FigureCropError(f"No pages in cropped PDF {pdf_path}")
    mb = reader.pages[0].mediabox
    return BBox(float(mb.left), float(mb.bottom), float(mb.right), float(mb.top))


def extract_vector_figure(
    pdf_path: Path,
    spec: FigureSpec,
    out_dir: Path,
    margin_pt: float = 2.0,
    preview_dpi: int = 180,
) -> CroppedFigureResult:
    """Extract, filter prose callouts, crop without auto-rotate, and reproject TikZ coords."""
    reader = PdfReader(str(pdf_path))
    if spec.page < 1 or spec.page > len(reader.pages):
        raise FigureCropError(
            f"Page {spec.page} out of range 1..{len(reader.pages)} for figure {spec.fig_id}"
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    writer = PdfWriter()
    writer.add_page(reader.pages[spec.page - 1])
    page = writer.pages[0]

    orig_mb = page.mediabox
    orig_page_h = float(orig_mb.top) - float(orig_mb.bottom)
    effective_drop_top = (
        spec.drop_boxes_top
        if spec.drop_boxes_top
        else tuple(c.bbox_top.expand(1.0) for c in spec.callouts if c.is_prose)
    )
    drop_boxes_pdf = tuple(b.to_pdf_bottom_up(orig_page_h) for b in effective_drop_top)
    expanded_patterns: list[str] = list(spec.drop_patterns)
    for raw_pat in spec.drop_patterns:
        if " " in raw_pat:
            for word_tok in raw_pat.split():
                if len(word_tok) >= 3 and word_tok not in expanded_patterns:
                    expanded_patterns.append(word_tok)
    compiled_patterns = tuple(re.compile(p) for p in expanded_patterns)

    contents = page.get_contents()
    removed_count = 0
    if contents is not None:
        cs = ContentStream(contents, reader)
        filtered_cs, removed_count = _filter_content_stream(
            cs, spec.bbox_pdf, drop_boxes_pdf, compiled_patterns
        )
        page.replace_contents(filtered_cs)

    rect = RectangleObject([spec.bbox_pdf.x0, spec.bbox_pdf.y0, spec.bbox_pdf.x1, spec.bbox_pdf.y1])
    page.mediabox = rect
    page.cropbox = rect
    page.trimbox = rect

    final_pdf = out_dir / f"{spec.fig_id}_raw.pdf"
    preview_stem = out_dir / f"{spec.fig_id}_raw"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        unclipped_pdf = tmp_dir / "unclipped.pdf"
        clipped_pdf = tmp_dir / "clipped.pdf"
        with unclipped_pdf.open("wb") as fh:
            writer.write(fh)

        # -dAutoRotatePages=/None prevents gs from rotating landscape figures by 90 deg
        run_checked(
            [
                "gs",
                "-q",
                "-dNOPAUSE",
                "-dBATCH",
                "-dAutoRotatePages=/None",
                "-sDEVICE=pdfwrite",
                "-dUseCropBox",
                f"-sOutputFile={clipped_pdf}",
                str(unclipped_pdf),
            ],
            err_cls=FigureCropError,
        )
        clipped_mb = _read_mediabox(clipped_pdf)
        tight_clipped = _measure_gs_bbox(clipped_pdf)

        run_checked(
            ["pdfcrop", "--hires", "--margins", str(margin_pt), str(clipped_pdf), str(final_pdf)],
            err_cls=FigureCropError,
        )

    final_mb = _read_mediabox(final_pdf)
    run_checked(
        [
            "pdftoppm",
            "-png",
            "-r",
            str(preview_dpi),
            "-singlefile",
            str(final_pdf),
            str(preview_stem),
        ],
        err_cls=FigureCropError,
    )

    # Map tight_clipped back to original page coordinates so callouts project directly into [0,1]^2
    offset_x = spec.bbox_pdf.x0 - clipped_mb.x0
    offset_y = spec.bbox_pdf.y0 - clipped_mb.y0
    effective_orig = BBox(
        tight_clipped.x0 + offset_x - margin_pt,
        tight_clipped.y0 + offset_y - margin_pt,
        tight_clipped.x1 + offset_x + margin_pt,
        tight_clipped.y1 + offset_y + margin_pt,
    )

    reprojected: list[CalloutAnchor] = []
    for anchor in spec.callouts:
        cx_top, cy_top = anchor.bbox_top.center
        cy_pdf = top_to_pdf(cy_top, orig_page_h)
        xn, yn = reproject_to_norm(cx_top, cy_pdf, effective_orig)
        wn = round(anchor.bbox_top.width / effective_orig.width, 4) if effective_orig.width > 0 else None
        reprojected.append(replace(anchor, x_norm=xn, y_norm=yn, w_norm=wn))

    return CroppedFigureResult(
        fig_id=spec.fig_id,
        output_pdf=str(final_pdf),
        preview_png=str(preview_stem) + ".png",
        final_mediabox=final_mb,
        removed_op_count=removed_count,
        reprojected_callouts=tuple(reprojected),
    )


def main() -> None:
    """CLI entry point to extract all vector figures listed in a manifest.json."""
    parser = argparse.ArgumentParser(description="Extract and reproject vector PDF figures.")
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--margin", type=float, default=2.0)
    args = parser.parse_args()

    manifest = DocumentManifest.from_json(args.manifest.read_text(encoding="utf-8"))
    src_pdf = Path(manifest.source_pdf)
    results = []
    for fig in manifest.figures:
        if fig.kind in ("VECTOR_CLEAN", "VECTOR_TEXT_OVERLAY"):
            res = extract_vector_figure(src_pdf, fig, args.out, margin_pt=args.margin)
            results.append(res.to_dict())

    import json

    summary_path = args.out / "extracted_vectors.json"
    summary_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Extracted {len(results)} vector figures -> {summary_path}")


if __name__ == "__main__":
    main()
