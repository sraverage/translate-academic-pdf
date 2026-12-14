"""Tests for translate-academic-pdf pipeline (EBT boundaries and geometric invariants)."""

from __future__ import annotations

import math
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest

from PIL import Image, ImageDraw
from pypdf import PdfReader

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR.parent) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR.parent))

from scripts.models import (  # noqa: E402
    BBox,
    CalloutAnchor,
    FigureCropError,
    FigureSpec,
    DocumentManifest,
    RasterBoxSpec,
    RasterMaskError,
    RasterPolygonSpec,
    pdf_to_top,
    reproject_to_norm,
    norm_to_pdf,
    top_to_pdf,
)


def _write_synthetic_pdf(
    dest: Path,
    page_w: float,
    page_h: float,
    content_stream: str,
) -> Path:
    """Create a minimal valid single-page PDF with Helvetica font and custom stream."""
    stream_bytes = content_stream.encode("latin1")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            f"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_w} {page_h}] "
            f"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ).encode("latin1"),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("latin1")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin1"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin1"))
    out.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("latin1")
    )
    dest.write_bytes(bytes(out))
    return dest


class TestBBoxAndCoordinates(unittest.TestCase):
    """Exact boundary and affine-invariance tests for BBox and coordinate transforms."""

    def test_bbox_rejects_degenerate_and_non_finite_boxes(self) -> None:
        invalid_cases = [
            (10.0, 0.0, 10.0, 5.0),
            (10.0, 0.0, 9.9, 5.0),
            (0.0, 5.0, 10.0, 5.0),
            (0.0, 5.1, 10.0, 5.0),
            (math.nan, 0.0, 10.0, 5.0),
            (0.0, 0.0, math.inf, 5.0),
        ]
        for x0, y0, x1, y1 in invalid_cases:
            with self.subTest(coords=(x0, y0, x1, y1)):
                with self.assertRaises(ValueError):
                    BBox(x0, y0, x1, y1)

    def test_bbox_distance_boundaries(self) -> None:
        a = BBox(0.0, 0.0, 10.0, 10.0)
        touching = BBox(10.0, 0.0, 20.0, 10.0)
        overlapping = BBox(5.0, 5.0, 15.0, 15.0)
        gap_14 = BBox(24.0, 0.0, 30.0, 10.0)
        diag_gap = BBox(13.0, 14.0, 20.0, 20.0)

        self.assertEqual(a.distance_to(touching), 0.0)
        self.assertEqual(a.distance_to(overlapping), 0.0)
        self.assertAlmostEqual(a.distance_to(gap_14), 14.0)
        self.assertAlmostEqual(a.distance_to(diag_gap), 5.0)
        self.assertAlmostEqual(diag_gap.distance_to(a), 5.0)

    def test_contains_point_exact_boundaries(self) -> None:
        box = BBox(10.0, 20.0, 30.0, 40.0)
        self.assertTrue(box.contains_point(10.0, 20.0))
        self.assertTrue(box.contains_point(30.0, 40.0))
        self.assertFalse(box.contains_point(9.99, 20.0))
        self.assertFalse(box.contains_point(30.01, 40.0))
        self.assertTrue(box.contains_point(9.5, 20.0, margin=0.5))
        self.assertFalse(box.contains_point(9.49, 20.0, margin=0.5))

    def test_top_pdf_conversion_is_exact_involution(self) -> None:
        page_h = 666.0
        for y in [0.0, 1.25, 333.0, 665.9, 666.0]:
            converted = top_to_pdf(y, page_h)
            self.assertAlmostEqual(converted, page_h - y)
            self.assertAlmostEqual(pdf_to_top(converted, page_h), y)

        box_top = BBox(50.0, 100.0, 200.0, 250.0)
        box_pdf = box_top.to_pdf_bottom_up(page_h)
        self.assertEqual(box_pdf, BBox(50.0, 416.0, 200.0, 566.0))
        roundtrip = box_pdf.to_top_left(page_h)
        self.assertEqual(roundtrip, box_top)

    def test_norm_reprojection_roundtrip_and_corners(self) -> None:
        mb = BBox(40.0, 120.0, 240.0, 320.0)
        corners = [
            (40.0, 120.0, 0.0, 0.0),
            (240.0, 120.0, 1.0, 0.0),
            (40.0, 320.0, 0.0, 1.0),
            (240.0, 320.0, 1.0, 1.0),
            (140.0, 220.0, 0.5, 0.5),
            (90.0, 270.0, 0.25, 0.75),
        ]
        for x_pdf, y_pdf, exp_xn, exp_yn in corners:
            xn, yn = reproject_to_norm(x_pdf, y_pdf, mb)
            self.assertAlmostEqual(xn, exp_xn)
            self.assertAlmostEqual(yn, exp_yn)
            rx, ry = norm_to_pdf(xn, yn, mb)
            self.assertAlmostEqual(rx, x_pdf)
            self.assertAlmostEqual(ry, y_pdf)

    def test_manifest_json_roundtrip(self) -> None:
        spec = FigureSpec(
            fig_id="fig12_1",
            page=2,
            kind="VECTOR_TEXT_OVERLAY",
            bbox_pdf=BBox(40.0, 240.0, 410.0, 520.0),
            drop_boxes_top=(BBox(320.0, 230.0, 380.0, 270.0),),
            drop_patterns=("uniform",),
            callouts=(
                CalloutAnchor(
                    text="uniform distribution on a,b,c",
                    bbox_top=BBox(325.0, 233.0, 373.0, 265.0),
                    x_norm=0.85,
                    y_norm=0.72,
                    rotation_deg=0.0,
                    is_prose=True,
                ),
            ),
        )
        manifest = DocumentManifest(
            source_pdf="/tmp/example.pdf",
            page_count=17,
            running_chrome=("12 The geometry of hypers, gains and losses",),
            figures=(spec,),
            pages=(),
        )
        raw = manifest.to_json()
        restored = DocumentManifest.from_json(raw)
        self.assertEqual(restored, manifest)


class TestFigureExtract(unittest.TestCase):
    """Tests for coordinate-based PDF stream filtering, non-rotation, and TikZ reprojection."""

    def test_preserves_landscape_orientation_without_autorotate(self) -> None:
        from scripts.figure_extract import extract_vector_figure

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # Wide landscape graphic (320 x 90) inside portrait page (439 x 666)
            stream = (
                "0.8 0.2 0.2 rg\n"
                "60 400 320 90 re f\n"
                "0 0 0 rg\n"
                "BT /F1 10 Tf 1 0 0 1 70 630 Tm (Page Header) Tj ET\n"
            )
            pdf_path = _write_synthetic_pdf(tmp_dir / "wide.pdf", 439.0, 666.0, stream)
            spec = FigureSpec(
                fig_id="fig_wide",
                page=1,
                kind="VECTOR_CLEAN",
                bbox_pdf=BBox(50.0, 390.0, 390.0, 500.0),
            )
            res = extract_vector_figure(pdf_path, spec, tmp_dir / "out")
            cropped_reader = PdfReader(res.output_pdf)
            mb = cropped_reader.pages[0].mediabox
            w = float(mb.right) - float(mb.left)
            h = float(mb.top) - float(mb.bottom)
            self.assertGreater(w, h)
            self.assertAlmostEqual(w, 324.0, delta=4.0)
            self.assertAlmostEqual(h, 94.0, delta=4.0)
            self.assertEqual(cropped_reader.pages[0].get("/Rotate", 0), 0)

    def test_exact_boundary_text_filtering_and_reprojection(self) -> None:
        from scripts.figure_extract import extract_vector_figure

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            page_h = 600.0
            # Graphic box: x in [50, 350], y_pdf in [200, 400]
            # Text A at (100, 300) is strictly inside drop box (y_top=300).
            # Text B at (100, 320) is 1 pt outside drop box (drop box y_pdf in [290, 319]).
            # Header at (100, 570) is outside bbox_pdf and must be removed.
            stream = (
                "0.2 0.6 0.2 rg\n"
                "50 200 300 200 re f\n"
                "0 0 0 rg\n"
                "BT /F1 10 Tf 1 0 0 1 100 300 Tm (DROP_INSIDE) Tj ET\n"
                "BT /F1 10 Tf 1 0 0 1 100 320 Tm (KEEP_OUTSIDE) Tj ET\n"
                "BT /F1 10 Tf 1 0 0 1 100 570 Tm (RUNNING_HEADER) Tj ET\n"
            )
            pdf_path = _write_synthetic_pdf(tmp_dir / "filter.pdf", 400.0, page_h, stream)
            # Drop box in top-left coords matching y_pdf in [290, 319] -> y_top in [281, 310]
            drop_box_top = BBox(90.0, 281.0, 200.0, 310.0)
            anchor = CalloutAnchor(
                text="DROP_INSIDE",
                bbox_top=BBox(100.0, 290.0, 160.0, 300.0),
            )
            spec = FigureSpec(
                fig_id="fig_filter",
                page=1,
                kind="VECTOR_TEXT_OVERLAY",
                bbox_pdf=BBox(45.0, 195.0, 355.0, 405.0),
                drop_boxes_top=(drop_box_top,),
                callouts=(anchor,),
            )
            res = extract_vector_figure(pdf_path, spec, tmp_dir / "out")
            extracted_txt = subprocess.check_output(
                ["pdftotext", res.output_pdf, "-"], text=True
            )
            self.assertNotIn("DROP_INSIDE", extracted_txt)
            self.assertNotIn("RUNNING_HEADER", extracted_txt)
            self.assertIn("KEEP_OUTSIDE", extracted_txt)
            self.assertEqual(res.removed_op_count, 2)

            # Check normalized coordinates lie within [0, 1]^2 and round-trip back to original PDF center
            self.assertEqual(len(res.reprojected_callouts), 1)
            rep = res.reprojected_callouts[0]
            assert rep.x_norm is not None and rep.y_norm is not None
            self.assertGreaterEqual(rep.x_norm, 0.0)
            self.assertLessEqual(rep.x_norm, 1.0)
            self.assertGreaterEqual(rep.y_norm, 0.0)
            self.assertLessEqual(rep.y_norm, 1.0)
            rx, ry = norm_to_pdf(rep.x_norm, rep.y_norm, res.final_mediabox)
            expected_rel_x = anchor.bbox_top.center[0] - 50.0
            expected_rel_y = top_to_pdf(anchor.bbox_top.center[1], page_h) - 200.0
            actual_rel_x = rx - res.final_mediabox.x0 - 2.0
            actual_rel_y = ry - res.final_mediabox.y0 - 2.0
            self.assertAlmostEqual(actual_rel_x, expected_rel_x, delta=1.0)
            self.assertAlmostEqual(actual_rel_y, expected_rel_y, delta=1.0)

    def test_raises_explicit_error_on_invalid_page(self) -> None:
        from scripts.figure_extract import extract_vector_figure

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_path = _write_synthetic_pdf(
                tmp_dir / "onepage.pdf", 200.0, 200.0, "0 0 0 rg 10 10 50 50 re f\n"
            )
            spec = FigureSpec(
                fig_id="bad_page",
                page=2,
                kind="VECTOR_CLEAN",
                bbox_pdf=BBox(0.0, 0.0, 100.0, 100.0),
            )
            with self.assertRaises(FigureCropError):
                extract_vector_figure(pdf_path, spec, tmp_dir / "out")


class TestRasterClean(unittest.TestCase):
    """Tests for auto-box interior wiping and structural-component-safe polygon erase."""

    def test_auto_box_preserves_1px_border_and_returns_exact_norm_center(self) -> None:
        from scripts.raster_clean import clean_raster_image

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            img_path = tmp_dir / "box.png"
            im = Image.new("RGB", (200, 100), (255, 255, 255))
            d = ImageDraw.Draw(im)
            # Draw 1px dark box at x=[40..140], y=[20..70] and dark text inside
            d.rectangle([40, 20, 140, 70], outline=(20, 20, 20), width=1)
            d.rectangle([55, 35, 120, 55], fill=(10, 10, 10))
            im.save(img_path)

            box_spec = RasterBoxSpec(label="box1", search_window=(30, 10, 155, 85), inset_px=2)
            report = clean_raster_image(
                img_path,
                tmp_dir / "cleaned.png",
                boxes=(box_spec,),
                polygons=(),
            )
            out = Image.open(report.output_png).convert("RGB")
            px = out.load()
            assert px is not None
            # All 4 borders remain dark
            self.assertEqual(px[40, 45], (20, 20, 20))
            self.assertEqual(px[140, 45], (20, 20, 20))
            self.assertEqual(px[90, 20], (20, 20, 20))
            self.assertEqual(px[90, 70], (20, 20, 20))
            # Interior text completely wiped white
            self.assertEqual(px[80, 45], (255, 255, 255))

            self.assertEqual(len(report.anchors), 1)
            anchor = report.anchors[0]
            self.assertAlmostEqual(anchor.x_norm, 90.0 / 200.0, delta=0.01)
            self.assertAlmostEqual(anchor.y_norm, 1.0 - 45.0 / 100.0, delta=0.01)

    def test_auto_box_raises_when_no_box_exists(self) -> None:
        from scripts.raster_clean import clean_raster_image

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            img_path = tmp_dir / "blank.png"
            Image.new("RGB", (100, 100), (255, 255, 255)).save(img_path)
            with self.assertRaises(RasterMaskError):
                clean_raster_image(
                    img_path,
                    tmp_dir / "out.png",
                    boxes=(RasterBoxSpec(label="missing", search_window=(10, 10, 90, 90)),),
                    polygons=(),
                )

    def test_safe_text_erase_deletes_inside_text_but_protects_crossing_line(self) -> None:
        from scripts.raster_clean import clean_raster_image

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            img_path = tmp_dir / "struct.png"
            im = Image.new("RGB", (200, 120), (255, 255, 255))
            d = ImageDraw.Draw(im)
            # Isolated text glyphs strictly inside mask [30..90, 30..80]
            d.rectangle([45, 45, 65, 60], fill=(15, 15, 15))
            # Structural vertical rod crossing from y=5 to y=115 at x=80 (inside x=[30..90]!)
            d.line([(80, 5), (80, 115)], fill=(20, 20, 20), width=2)
            im.save(img_path)

            poly = RasterPolygonSpec(
                label="text_region",
                points=((30, 30), (90, 30), (90, 80), (30, 80)),
                max_bleed_px=2,
            )
            report = clean_raster_image(
                img_path,
                tmp_dir / "cleaned.png",
                boxes=(),
                polygons=(poly,),
            )
            out = Image.open(report.output_png).convert("RGB")
            px = out.load()
            assert px is not None
            # Text blob erased
            self.assertEqual(px[55, 52], (255, 255, 255))
            # Crossing structural line completely intact inside the polygon
            self.assertEqual(px[80, 52], (20, 20, 20))
            self.assertEqual(erased := report.erased_components, 1)
            self.assertEqual(report.protected_components, 1)


class TestPdfInspect(unittest.TestCase):
    """Tests for running-chrome detection, graphic clustering, and Chapter 12 inspection."""

    def test_detect_running_chrome_separates_headers_from_unique_titles(self) -> None:
        from scripts.pdf_inspect import detect_running_chrome

        pages_lines = [
            (666.0, [(BBox(60.0, 35.0, 220.0, 45.0), "Chapter 12"), (BBox(370.0, 610.0, 390.0, 620.0), "205")]),
            (666.0, [(BBox(60.0, 35.0, 220.0, 45.0), "12 The geometry"), (BBox(48.0, 610.0, 61.0, 620.0), "206")]),
            (666.0, [(BBox(60.0, 35.0, 220.0, 45.0), "12 The geometry"), (BBox(370.0, 610.0, 390.0, 620.0), "207")]),
            (666.0, [(BBox(60.0, 35.0, 220.0, 45.0), "12 The geometry"), (BBox(48.0, 610.0, 61.0, 620.0), "208")]),
        ]
        chrome = detect_running_chrome(pages_lines)
        self.assertIn("# The geometry", chrome)
        self.assertIn("#", chrome)
        self.assertNotIn("Chapter #", chrome)

    def test_cluster_graphic_bboxes_exact_threshold_boundaries(self) -> None:
        from scripts.pdf_inspect import cluster_graphic_bboxes

        a = BBox(0.0, 0.0, 10.0, 10.0)
        b_exact = BBox(24.0, 0.0, 34.0, 10.0)   # gap == 14.0 -> merges when tau=14.0
        c_chain = BBox(48.0, 0.0, 58.0, 10.0)   # gap to b == 14.0 -> transitive merge
        d_outside = BBox(73.0, 0.0, 83.0, 10.0) # gap to c == 15.0 -> stays separate

        clusters = cluster_graphic_bboxes([a, b_exact, c_chain, d_outside], threshold=14.0)
        self.assertEqual(len(clusters), 2)
        self.assertEqual(clusters[0], BBox(0.0, 0.0, 58.0, 10.0))
        self.assertEqual(clusters[1], d_outside)

    def test_inspect_real_qif_chapter12_detects_all_figure_pages(self) -> None:
        from scripts.pdf_inspect import inspect_pdf

        chap12 = Path("/home/pedro/Downloads/TSoQIF_Chap12-TheGeometryOfHypersGainsAndLosses.pdf")
        if not chap12.exists():
            self.skipTest("QIF Chapter 12 sample PDF not present")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            manifest = inspect_pdf(chap12, tmp_dir)
            self.assertEqual(manifest.page_count, 17)
            fig_pages = {f.page for f in manifest.figures}
            self.assertEqual(fig_pages, {2, 3, 7, 8, 10, 11, 13, 15})
            # Verify all 11 figures (plus subfigures on page 15) are captured cleanly
            self.assertGreaterEqual(len(manifest.figures), 11)
            self.assertTrue((tmp_dir / "manifest.json").exists())
            self.assertTrue((tmp_dir / "contact_sheet.png").exists())
            # Ensure running header was stripped from body blocks on figure pages
            joined_p2 = "\n".join(manifest.pages[1].body_blocks)
            self.assertNotIn("The geometry of hypers", joined_p2)


class TestLatexBuild(unittest.TestCase):
    """Tests for 2-pass pdflatex compilation, strict log audit, and boundary enforcement."""

    def test_compile_clean_document_using_academic_preamble_passes_with_zero_warnings(self) -> None:
        from scripts.latex_build import build_latex

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            fig_tex_pdf = tmp_dir / "mini_fig.tex"
            # Generate a tiny real 1-page PDF figure to embed via \annotatedfig
            fig_tex_pdf.write_text(
                "\\documentclass{standalone}\n\\usepackage{tikz}\n"
                "\\begin{document}\\tikz\\draw[thick,orange] (0,0) rectangle (2,1);\\end{document}\n",
                encoding="utf-8",
            )
            doc_tex = tmp_dir / "translated.tex"
            out_pdf = tmp_dir / "final_pt.pdf"

            # First build tiny vector figure into tmp_dir/mini_fig.pdf
            fig_res = build_latex(fig_tex_pdf, output_pdf=tmp_dir / "mini_fig.pdf", work_dir=tmp_dir / "fig_build", strict=True)
            self.assertEqual(fig_res.audit.page_count, 1)

            doc_tex.write_text(
                "\\documentclass[11pt,a4paper]{article}\n"
                "\\input{preamble_academic.tex}\n"
                "\\renewcommand{\\academicrunningtitle}{12 Teste Acadêmico}\n"
                "\\begin{document}\n"
                "\\section{Fundamentos}\\label{sec:fund}\n"
                "Temos $A \\srefines B$ conforme a Sec.~\\ref{sec:fund} e bold $\\bm{A \\chantype B}$.\\qifqed\n"
                "\\begin{figure}[htbp]\\centering\n"
                "\\begin{annotatedfig}[0.4\\textwidth]{mini_fig.pdf}\n"
                "  \\node at (0.5, 0.5) {Centro};\n"
                "\\end{annotatedfig}\n"
                "\\caption{Figura de teste}\\label{fig:1}\n"
                "\\end{figure}\n"
                "Veja a Fig.~\\ref{fig:1}.\n"
                "\\end{document}\n",
                encoding="utf-8",
            )
            result = build_latex(doc_tex, output_pdf=out_pdf, work_dir=tmp_dir / "doc_build", strict=True)
            self.assertTrue(out_pdf.exists())
            self.assertGreaterEqual(out_pdf.stat().st_size, 1000)
            self.assertEqual(result.audit.page_count, 1)
            self.assertEqual(result.audit.error_count, 0)
            self.assertEqual(result.audit.undefined_refs, ())
            self.assertEqual(result.audit.font_warnings, ())
            self.assertEqual(result.audit.max_overfull_hbox_pt, 0.0)
            self.assertTrue(result.contact_sheet.exists())
            self.assertEqual(len(result.page_pngs), 1)

    def test_strict_audit_rejects_undefined_references(self) -> None:
        from scripts.latex_build import build_latex
        from scripts.models import LatexBuildError

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            tex = tmp_dir / "bad_ref.tex"
            tex.write_text(
                "\\documentclass[11pt,a4paper]{article}\n"
                "\\input{preamble_academic.tex}\n"
                "\\begin{document}\n"
                "Conforme visto na Sec.~\\ref{sec:inexistente}.\n"
                "\\end{document}\n",
                encoding="utf-8",
            )
            with self.assertRaises(LatexBuildError) as ctx:
                build_latex(tex, work_dir=tmp_dir / "build", strict=True)
            self.assertIn("sec:inexistente", str(ctx.exception))

    def test_overfull_hbox_exact_threshold_boundary(self) -> None:
        from scripts.latex_build import audit_latex_log, build_latex
        from scripts.models import LatexBuildError

        sample_log = (
            "Overfull \\hbox (12.345pt too wide) in paragraph at lines 10--12\n"
            "Output written on sample.pdf (1 page, 1234 bytes).\n"
        )
        audit = audit_latex_log(sample_log)
        self.assertEqual(audit.max_overfull_hbox_pt, 12.345)
        self.assertEqual(audit.page_count, 1)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            tex = tmp_dir / "overfull.tex"
            tex.write_text(
                "\\documentclass[11pt,a4paper]{article}\n"
                "\\input{preamble_academic.tex}\n"
                "\\begin{document}\n"
                "\\noindent\\rule{\\dimexpr\\textwidth+10pt\\relax}{1pt}\n"
                "\\end{document}\n",
                encoding="utf-8",
            )
            relaxed = build_latex(tex, work_dir=tmp_dir / "b1", strict=False)
            overfull = relaxed.audit.max_overfull_hbox_pt
            self.assertGreater(overfull, 9.0)
            self.assertLess(overfull, 11.0)

            # Exact EBT boundary: <= threshold passes, < threshold raises
            build_latex(tex, work_dir=tmp_dir / "b2", overfull_threshold_pt=overfull, strict=True)
            with self.assertRaises(LatexBuildError):
                build_latex(
                    tex,
                    work_dir=tmp_dir / "b3",
                    overfull_threshold_pt=overfull - 0.01,
                    strict=True,
                )


class TestSemanticAndMathV2(unittest.TestCase):
    """Tests for V2 2-column XY-cut reading order, semantic blocks, and math recovery."""

    def test_sort_blocks_reading_order_two_column_and_gutter_boundary(self) -> None:
        from scripts.pdf_inspect import sort_blocks_reading_order

        # Page width 600, height 800; center band [252, 348]
        def mk(x0: float, y0: float, x1: float, y1: float, tag: str) -> tuple[BBox, str]:
            return (BBox(x0, y0, x1, y1), tag)

        title = mk(50.0, 40.0, 550.0, 70.0, "TITLE")
        footer = mk(50.0, 740.0, 550.0, 770.0, "FOOTER")

        # Exact boundary: left ends at 295.0, right starts at 305.0 -> gutter == 10.0 >= 10.0 (2 cols)
        items_2col = [
            footer,
            mk(305.0, 100.0, 550.0, 140.0, "R1"),
            mk(50.0, 160.0, 295.0, 200.0, "L2"),
            title,
            mk(305.0, 160.0, 550.0, 200.0, "R2"),
            mk(50.0, 100.0, 295.0, 140.0, "L1"),
        ]
        ordered_2col = [tag for _, tag in sort_blocks_reading_order(items_2col, page_w=600.0, page_h=800.0, bbox_of=lambda it: it[0])]
        self.assertEqual(ordered_2col, ["TITLE", "L1", "L2", "R1", "R2", "FOOTER"])

        # Just below threshold: left ends at 295.5, right starts at 304.5 -> gutter == 9.0 < 10.0 (1 col)
        items_narrow = [
            mk(304.5, 100.0, 550.0, 140.0, "R1"),
            mk(50.0, 160.0, 295.5, 200.0, "L2"),
            title,
            mk(304.5, 160.0, 550.0, 200.0, "R2"),
            mk(50.0, 100.0, 295.5, 140.0, "L1"),
        ]
        ordered_1col = [tag for _, tag in sort_blocks_reading_order(items_narrow, page_w=600.0, page_h=800.0, bbox_of=lambda it: it[0])]
        self.assertEqual(ordered_1col, ["TITLE", "L1", "R1", "L2", "R2"])

    def test_normalize_math_text_and_semantic_block_roundtrip(self) -> None:
        from scripts.models import PageReport, SemanticBlock
        from scripts.pdf_inspect import classify_semantic_block, normalize_math_text

        norm = normalize_math_text("ﬁnite ﬂow: A ⊑◦ B and ∆1 with 100% & #1 \uf8eb \ufffd")
        self.assertEqual(
            norm,
            "finite flow: A \\srefines B and \\Delta1 with 100\\% \\& \\#1 \\qifqed",
        )

        self.assertEqual(
            classify_semantic_block(
                "12.1 Barycentric representation",
                BBox(63.0, 60.0, 340.0, 73.0),
                font_size=12.2,
                body_font_size=8.45,
                is_bold=True,
                is_caption=False,
                page_w=439.0,
                page_h=666.0,
            ),
            ("SECTION", ""),
        )
        self.assertEqual(
            classify_semantic_block(
                "Definition 12.1 (Structural refinement)",
                BBox(63.0, 166.0, 377.0, 200.0),
                font_size=8.45,
                body_font_size=8.45,
                is_bold=True,
                is_caption=False,
                page_w=439.0,
                page_h=666.0,
            ),
            ("THEOREM", "definition"),
        )
        self.assertEqual(
            classify_semantic_block(
                "1 Recall §11.2.1 for details.",
                BBox(63.0, 576.0, 245.0, 584.0),
                font_size=5.07,
                body_font_size=8.45,
                is_bold=False,
                is_caption=False,
                page_w=439.0,
                page_h=666.0,
            ),
            ("FOOTNOTE", ""),
        )

        sb = SemanticBlock(
            kind="SECTION",
            text="12.1 Fundamentos",
            latex_hint="\\section{Fundamentos}",
            bbox_top=BBox(63.0, 60.0, 340.0, 73.0),
            font_size=12.2,
            is_bold=True,
            env_name="",
        )
        manifest = DocumentManifest(
            source_pdf="sample.pdf",
            page_count=1,
            running_chrome=(),
            figures=(),
            pages=(
                PageReport(
                    page=1,
                    width=439.0,
                    height=666.0,
                    body_blocks=("12.1 Fundamentos",),
                    figure_ids=(),
                    fonts=("LM",),
                    semantic_blocks=(sb,),
                ),
            ),
        )
        restored = DocumentManifest.from_json(manifest.to_json())
        self.assertEqual(restored, manifest)


class TestRasterProposalsV2(unittest.TestCase):
    """Tests for V2 automatic box & text-cluster proposal on raster figures."""

    def test_propose_raster_regions_detects_box_and_text_but_skips_long_line(self) -> None:
        from PIL import Image, ImageDraw
        from scripts.raster_clean import clean_raster_image, propose_raster_regions

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src = tmp_dir / "diagram.png"
            prop_img = tmp_dir / "diagram_proposals.png"
            w_img, h_img = 320, 240
            im = Image.new("RGB", (w_img, h_img), (255, 255, 255))
            draw = ImageDraw.Draw(im)

            # 1) Closed callout box [40..170, 20..58] with internal glyphs
            draw.rectangle([40, 20, 170, 58], outline=(10, 10, 10), width=1)
            for cx in range(55, 155, 14):
                draw.rectangle([cx, 32, cx + 6, 46], fill=(20, 20, 20))

            # 2) Isolated freeform text cluster ("HELLO") outside any box, well separated from long line
            for cx in (220, 232, 244, 256, 268):
                draw.rectangle([cx, 170, cx + 7, 186], fill=(20, 20, 20))

            # 3) Long structural diagonal axis (> 0.45 * 240 = 108 px span)
            draw.line([(15, 220), (190, 95)], fill=(0, 0, 0), width=2)
            im.save(src)

            proposal = propose_raster_regions(src, output_proposals_png=prop_img)
            self.assertTrue(prop_img.exists())
            self.assertEqual(proposal.image_size, (w_img, h_img))
            self.assertGreaterEqual(len(proposal.boxes), 1)

            # Proposed auto-box window must work seamlessly in clean_raster_image
            report = clean_raster_image(
                src,
                tmp_dir / "cleaned.png",
                boxes=proposal.boxes,
                polygons=proposal.polygons,
            )
            self.assertGreaterEqual(len(report.anchors), 2)

            # Structural line center (102, 157) must NOT be erased
            cleaned_px = Image.open(tmp_dir / "cleaned.png").load()
            self.assertLess(cleaned_px[102, 157][0], 50)
            # Inside isolated text cluster at x=223, y=178 MUST be erased to white
            self.assertEqual(cleaned_px[223, 178], (255, 255, 255))


class TestPrepareAndScaffoldV2(unittest.TestCase):
    """End-to-end TDD tests for automated LaTeX skeleton generation and 1-command prepare."""

    def test_prepare_real_chapter12_generates_compilable_draft_tex(self) -> None:
        from scripts.latex_build import build_latex
        from scripts.models import DocumentManifest
        from scripts.prepare import run_prepare

        chap12 = Path("/home/pedro/Downloads/TSoQIF_Chap12-TheGeometryOfHypersGainsAndLosses.pdf")
        if not chap12.exists():
            self.skipTest("QIF Chapter 12 sample PDF not present")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            rep = run_prepare(chap12, tmp_dir)

            self.assertTrue(rep.manifest_path.exists())
            self.assertTrue(rep.vectors_json.exists())
            self.assertIsNotNone(rep.raster_spec_json)
            assert rep.raster_spec_json is not None
            self.assertTrue(rep.raster_spec_json.exists())
            self.assertTrue(rep.draft_tex.exists())
            self.assertEqual(rep.vector_count, 10)
            self.assertEqual(rep.raster_count, 3)
            self.assertEqual(rep.figure_count, 13)

            manifest = DocumentManifest.from_json(rep.manifest_path.read_text(encoding="utf-8"))
            draft = rep.draft_tex.read_text(encoding="utf-8")
            self.assertIn("\\input{preamble_academic.tex}", draft)
            self.assertIn("\\begin{definition}", draft)
            for fig in manifest.figures:
                self.assertIn(f"fig:{fig.fig_id}", draft)

            # Raw scaffold itself must compile cleanly with pdflatex (0 fatal errors)
            build_res = build_latex(rep.draft_tex, work_dir=tmp_dir / "build", strict=False)
            self.assertEqual(build_res.audit.error_count, 0)
            self.assertGreaterEqual(build_res.audit.page_count, 8)


class TestParityAuditV2(unittest.TestCase):
    """Tests for deterministic source-to-translation parity verification."""

    def test_verify_translation_parity_rejects_defects_and_passes_complete_doc(self) -> None:
        from scripts.latex_build import build_latex, verify_translation_parity
        from scripts.models import (
            DocumentManifest,
            FigureSpec,
            LatexBuildError,
            PageReport,
            SemanticBlock,
        )

        manifest = DocumentManifest(
            source_pdf="src.pdf",
            page_count=1,
            running_chrome=(),
            figures=(
                FigureSpec(
                    fig_id="p01_fig1",
                    page=1,
                    kind="VECTOR_CLEAN",
                    bbox_pdf=BBox(10.0, 10.0, 100.0, 100.0),
                ),
                FigureSpec(
                    fig_id="p01_fig2",
                    page=1,
                    kind="RASTER_OVERLAY",
                    bbox_pdf=BBox(10.0, 120.0, 100.0, 200.0),
                ),
            ),
            pages=(
                PageReport(
                    page=1,
                    width=439.0,
                    height=666.0,
                    body_blocks=("1.1 Intro", "Definition 1.1 Base"),
                    figure_ids=("p01_fig1", "p01_fig2"),
                    fonts=("LM",),
                    semantic_blocks=(
                        SemanticBlock(
                            kind="SECTION",
                            text="1.1 Intro",
                            latex_hint="1.1 Intro",
                            bbox_top=BBox(20.0, 20.0, 200.0, 35.0),
                            font_size=12.0,
                            is_bold=True,
                        ),
                        SemanticBlock(
                            kind="THEOREM",
                            text="Definition 1.1 Base",
                            latex_hint="Definition 1.1 Base",
                            bbox_top=BBox(20.0, 45.0, 200.0, 65.0),
                            font_size=10.0,
                            is_bold=True,
                            env_name="definition",
                        ),
                    ),
                ),
            ),
        )

        # Clean valid PT-BR LaTeX (comments with TODO must be ignored)
        valid_tex = (
            "\\documentclass[11pt,a4paper]{article}\n"
            "\\input{preamble_academic.tex}\n"
            "\\begin{document}\n"
            "% TODO comment should be ignored\n"
            "\\section{Introdução}\\label{sec:intro}\n"
            "\\begin{definition}Base limpa com $x_1 = 1$.\\end{definition}\n"
            "\\begin{figure}[htbp]\\centering\n"
            "\\begin{annotatedfig}[0.3\\textwidth]{p01_fig1.pdf}\\end{annotatedfig}\n"
            "\\caption{Primeira figura}\\label{fig:p01_fig1}\n"
            "\\end{figure}\n"
            "\\begin{figure}[htbp]\\centering\n"
            "\\begin{annotatedfig}[0.3\\textwidth]{p01_fig2.pdf}\\end{annotatedfig}\n"
            "\\caption{Segunda figura}\\label{fig:p01_fig2}\n"
            "\\end{figure}\n"
            "\\end{document}\n"
        )
        self.assertEqual(verify_translation_parity(valid_tex, manifest), [])

        # Inject defects and assert each is caught explicitly
        missing_fig = valid_tex.replace(
            "\\begin{annotatedfig}[0.3\\textwidth]{p01_fig2.pdf}\\end{annotatedfig}\n", ""
        ).replace("\\label{fig:p01_fig2}", "")
        issues_fig = verify_translation_parity(missing_fig, manifest)
        self.assertTrue(any("p01_fig2" in msg for msg in issues_fig))

        with_todo = valid_tex.replace("Primeira figura", "TODO: translate me")
        self.assertTrue(verify_translation_parity(with_todo, manifest))

        odd_dollar = valid_tex.replace("$x_1 = 1$", "$x_1 = 1")
        self.assertTrue(verify_translation_parity(odd_dollar, manifest))

        pua_char = valid_tex.replace("Base limpa", "Base \ufffd limpa")
        self.assertTrue(verify_translation_parity(pua_char, manifest))

        english_cap = valid_tex.replace("Primeira figura", "Figure 1 First figure")
        self.assertTrue(verify_translation_parity(english_cap, manifest))

        missing_thm = valid_tex.replace("\\begin{definition}Base limpa com $x_1 = 1$.\\end{definition}", "Base")
        self.assertTrue(verify_translation_parity(missing_thm, manifest))

        # Verify end-to-end enforcement via build_latex(..., verify_manifest=...)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            manifest_path = tmp_dir / "manifest.json"
            manifest_path.write_text(manifest.to_json(), encoding="utf-8")

            fig_src = tmp_dir / "fig_src.tex"
            fig_src.write_text(
                "\\documentclass{standalone}\\usepackage{tikz}"
                "\\begin{document}\\tikz\\draw (0,0) circle (0.5);\\end{document}\n",
                encoding="utf-8",
            )
            build_latex(fig_src, output_pdf=tmp_dir / "p01_fig1.pdf", work_dir=tmp_dir / "fb1")
            build_latex(fig_src, output_pdf=tmp_dir / "p01_fig2.pdf", work_dir=tmp_dir / "fb2")

            bad_tex_path = tmp_dir / "bad.tex"
            bad_tex_path.write_text(with_todo, encoding="utf-8")
            with self.assertRaises(LatexBuildError):
                build_latex(
                    bad_tex_path,
                    work_dir=tmp_dir / "b_bad",
                    verify_manifest=manifest_path,
                    strict=True,
                )

            good_tex_path = tmp_dir / "good.tex"
            good_tex_path.write_text(valid_tex, encoding="utf-8")
            good_res = build_latex(
                good_tex_path,
                work_dir=tmp_dir / "b_good",
                verify_manifest=manifest_path,
                strict=True,
            )
            self.assertEqual(good_res.audit.error_count, 0)


class TestSpanMathAndFigureRefinementsV3(unittest.TestCase):
    """Tests for V3 span-level math recovery, dehyphenation, disjoint callouts, and footnote safety."""

    def test_reconstruct_line_spans_recovers_math_fonts_scripts_nicefrac_and_footnotes(self) -> None:
        from lxml import etree as ET
        from scripts.pdf_inspect import _reconstruct_line_spans
        from scripts.tex_scaffold import _sanitize_scaffold_text

        xml_str = (
            '<line bbox="60 100 370 110" dir="1 0" text="distributions D2X and a p⊕b with 1/2 details.3">'
            '<font name="LMRoman10-Regular" size="8.5">'
            '<char x="60" y="108.0" c="d"/><char x="65" y="108.0" c="i"/><char x="70" y="108.0" c="s"/>'
            '<char x="75" y="108.0" c="t"/><char x="80" y="108.0" c=" "/>'
            '</font>'
            '<font name="MSBM10" size="8.5"><char x="85" y="108.0" c="D"/></font>'
            '<font name="LMRoman7-Regular" size="5.9"><char x="92" y="104.8" c="2"/></font>'
            '<font name="LMMathSymbols10-Regular" size="8.5"><char x="97" y="108.0" c="X"/></font>'
            '<font name="LMRoman10-Regular" size="8.5"><char x="105" y="108.0" c=" "/></font>'
            '<font name="LMMathItalic10-Bold" size="8.5"><char x="110" y="108.0" c="a"/></font>'
            '<font name="LMMathItalic7-Regular" size="5.9"><char x="116" y="109.4" c="p"/></font>'
            '<font name="LMMathSymbols10-Regular" size="8.5"><char x="121" y="108.0" c="⊕"/></font>'
            '<font name="LMMathItalic10-Bold" size="8.5"><char x="128" y="108.0" c="b"/></font>'
            '<font name="LMRoman10-Regular" size="8.5"><char x="134" y="108.0" c=" "/></font>'
            '<font name="LMRoman7-Regular" size="5.9"><char x="138" y="106.1" c="1"/></font>'
            '<font name="LMMathItalic10-Regular" size="8.5"><char x="142" y="108.0" c="/"/></font>'
            '<font name="LMRoman7-Regular" size="5.9"><char x="146" y="108.0" c="2"/></font>'
            '<font name="LMRoman10-Regular" size="8.5">'
            '<char x="152" y="108.0" c=" "/><char x="156" y="108.0" c="d"/><char x="161" y="108.0" c="e"/>'
            '<char x="166" y="108.0" c="t"/><char x="171" y="108.0" c="a"/><char x="176" y="108.0" c="i"/>'
            '<char x="181" y="108.0" c="l"/><char x="186" y="108.0" c="s"/><char x="191" y="108.0" c="."/>'
            '</font>'
            '<font name="LMRoman7-Regular" size="5.9"><char x="195" y="104.5" c="3"/></font>'
            '</line>'
        )
        line_el = ET.fromstring(xml_str)
        fonts: set[str] = set()
        _, hint, _, _ = _reconstruct_line_spans(line_el, fonts)
        self.assertIn("\\Dist", hint)
        self.assertIn("^{2}", hint)
        self.assertIn("\\mathcal{X}", hint)
        self.assertIn("\\state{a}", hint)
        self.assertIn("\\pchoice{p}", hint)
        self.assertIn("\\state{b}", hint)
        self.assertIn("\\nicefrac{1}{2}", hint)
        self.assertIn("\\textsuperscript{3}", hint)

        sanitized = _sanitize_scaffold_text(hint)
        self.assertNotIn("textbackslash", sanitized)
        self.assertEqual(sanitized.count("$") % 2, 0)
        self.assertIn("\\textsuperscript{3}", sanitized)

    def test_dehyphenate_join_and_disjoint_line_splitting(self) -> None:
        from scripts.pdf_inspect import _TextLineInfo, _dehyphenate_join, _split_disjoint_lines

        joined = _dehyphenate_join([
            "compelling geometric inter-",
            "pretation of hyper-",
            "distributions and N-",
            "dimensional space.",
        ])
        self.assertEqual(
            joined,
            "compelling geometric interpretation of hyper- distributions and N- dimensional space.",
        )

        # Two horizontally separated callouts on the same row (gap = 87pt > 14pt) must split
        l1 = _TextLineInfo(BBox(77.0, 351.0, 89.0, 354.0), "x1 axis", 0.0, False, 8.0, "x1 axis")
        l2 = _TextLineInfo(BBox(176.0, 351.0, 188.0, 354.0), "x2 axis", 0.0, False, 8.0, "x2 axis")
        split_groups = _split_disjoint_lines([l1, l2])
        self.assertEqual(len(split_groups), 2)
        self.assertEqual(split_groups[0][0].text, "x1 axis")
        self.assertEqual(split_groups[1][0].text, "x2 axis")

    def test_footnote_with_bold_number_and_url_is_not_classified_as_section(self) -> None:
        from scripts.pdf_inspect import classify_semantic_block

        kind, _ = classify_semantic_block(
            "1 The Anísio Teixeira National Institute of Educational Studies: https://www.gov.br/INEP",
            BBox(51.0, 690.0, 286.0, 710.0),
            font_size=8.0,
            body_font_size=9.5,
            is_bold=True,
            is_caption=False,
            page_w=595.0,
            page_h=842.0,
        )
        self.assertEqual(kind, "FOOTNOTE")


if __name__ == "__main__":
    unittest.main()
