"""Safe raster callout removal with auto-box detection and structural component protection."""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Sequence

import numpy as np
from PIL import Image, ImageDraw

from scripts.models import (
    NormBoxAnchor,
    RasterBoxSpec,
    RasterCleanReport,
    RasterMaskError,
    RasterPolygonSpec,
    RasterRegionProposal,
)

_NEIGHBORS_8 = (
    (-1, -1), (-1, 0), (-1, 1),
    (0, -1),           (0, 1),
    (1, -1),  (1, 0),  (1, 1),
)


@dataclass(frozen=True)
class _InkComponent:
    pixels: list[tuple[int, int]]
    x0: int
    y0: int
    x1: int
    y1: int
    outside_count: int


def _extract_ink_components(
    ink: np.ndarray, seed_mask: np.ndarray | None = None
) -> list[_InkComponent]:
    """Extract 8-connected components seeded in `seed_mask` (or all True pixels in `ink`)."""
    h_img, w_img = ink.shape
    visited = np.zeros_like(ink, dtype=bool)
    mask = (ink & seed_mask) if seed_mask is not None else ink
    seed_ys, seed_xs = np.where(mask)
    components: list[_InkComponent] = []

    for sy, sx in zip(seed_ys.tolist(), seed_xs.tolist()):
        if visited[sy, sx]:
            continue
        queue: deque[tuple[int, int]] = deque([(sy, sx)])
        visited[sy, sx] = True
        pixels: list[tuple[int, int]] = []
        min_x = max_x = sx
        min_y = max_y = sy
        outside = 0

        while queue:
            cy, cx = queue.popleft()
            pixels.append((cy, cx))
            if cx < min_x:
                min_x = cx
            if cx > max_x:
                max_x = cx
            if cy < min_y:
                min_y = cy
            if cy > max_y:
                max_y = cy
            if seed_mask is not None and not seed_mask[cy, cx]:
                outside += 1
            for dy, dx in _NEIGHBORS_8:
                ny, nx = cy + dy, cx + dx
                if 0 <= ny < h_img and 0 <= nx < w_img and not visited[ny, nx] and ink[ny, nx]:
                    visited[ny, nx] = True
                    queue.append((ny, nx))

        components.append(_InkComponent(pixels, min_x, min_y, max_x, max_y, outside))
    return components


def _apply_auto_box(
    arr: np.ndarray,
    qa_draw: ImageDraw.ImageDraw,
    spec: RasterBoxSpec,
) -> NormBoxAnchor:
    """Detect rectangular border inside search_window, whiten interior, return norm anchor."""
    h_img, w_img = arr.shape[:2]
    x0, y0, x1, y1 = spec.search_window
    if not (0 <= x0 < x1 <= w_img and 0 <= y0 < y1 <= h_img):
        raise RasterMaskError(
            f"Search window {spec.search_window} out of image bounds {(w_img, h_img)} for '{spec.label}'"
        )

    sub = arr[y0:y1, x0:x1]
    dark = sub.mean(axis=2) < spec.border_luminance
    row_counts = dark.sum(axis=1)
    hit_rows = np.where(row_counts > (x1 - x0) * spec.min_coverage)[0]
    if len(hit_rows) < 2:
        raise RasterMaskError(f"Could not locate top/bottom borders for auto_box '{spec.label}'")

    top = int(hit_rows[0]) + y0
    bot = int(hit_rows[-1]) + y0
    col_counts = dark[top - y0 : bot - y0 + 1, :].sum(axis=0)
    hit_cols = np.where(col_counts > (bot - top + 1) * spec.min_coverage)[0]
    if len(hit_cols) < 2:
        raise RasterMaskError(f"Could not locate left/right borders for auto_box '{spec.label}'")

    left = int(hit_cols[0]) + x0
    right = int(hit_cols[-1]) + x0
    inset = spec.inset_px
    if (bot - top) <= 2 * inset or (right - left) <= 2 * inset:
        raise RasterMaskError(
            f"Detected box {(left, top, right, bot)} too small for inset={inset} in '{spec.label}'"
        )

    arr[top + inset : bot - inset + 1, left + inset : right - inset + 1] = 255
    qa_draw.rectangle([left, top, right, bot], outline=(0, 180, 0), width=2)

    cx = (left + right) * 0.5
    cy = (top + bot) * 0.5
    return NormBoxAnchor(
        label=spec.label,
        x_norm=cx / w_img,
        y_norm=1.0 - (cy / h_img),
        w_norm=(right - left - 2 * inset) / w_img,
        h_norm=(bot - top - 2 * inset) / h_img,
    )


def _apply_safe_polygon_erase(
    arr: np.ndarray,
    qa_mask_overlay: np.ndarray,
    spec: RasterPolygonSpec,
) -> tuple[NormBoxAnchor, int, int]:
    """Erase ink components contained inside polygon while protecting crossing structural lines."""
    if len(spec.points) < 3:
        raise RasterMaskError(f"Polygon '{spec.label}' requires at least 3 points")

    h_img, w_img = arr.shape[:2]
    xs = [p[0] for p in spec.points]
    ys = [p[1] for p in spec.points]
    px0, px1 = min(xs), max(xs)
    py0, py1 = min(ys), max(ys)
    if px1 <= px0 or py1 <= py0:
        raise RasterMaskError(f"Degenerate polygon bounds for '{spec.label}'")

    poly_img = Image.new("L", (w_img, h_img), 0)
    ImageDraw.Draw(poly_img).polygon(list(spec.points), fill=1)
    poly_full = np.asarray(poly_img, dtype=bool)

    pad = max(24, spec.max_bleed_px * 6)
    wx0 = max(0, px0 - pad)
    wy0 = max(0, py0 - pad)
    wx1 = min(w_img, px1 + pad)
    wy1 = min(h_img, py1 + pad)

    patch_rgb = arr[wy0:wy1, wx0:wx1]
    patch_poly = poly_full[wy0:wy1, wx0:wx1]
    ink = patch_rgb.mean(axis=2) < spec.ink_luminance
    erased_comps = 0
    protected_comps = 0

    for comp in _extract_ink_components(ink, seed_mask=patch_poly):
        if comp.outside_count <= spec.max_bleed_px:
            erased_comps += 1
            for py_local, px_local in comp.pixels:
                gy, gx = wy0 + py_local, wx0 + px_local
                arr[gy, gx] = 255
                qa_mask_overlay[gy, gx] = True
        else:
            protected_comps += 1

    cx_norm = ((px0 + px1) * 0.5) / w_img
    cy_norm = 1.0 - (((py0 + py1) * 0.5) / h_img)
    anchor = NormBoxAnchor(
        label=spec.label,
        x_norm=cx_norm,
        y_norm=cy_norm,
        w_norm=(px1 - px0) / w_img,
        h_norm=(py1 - py0) / h_img,
        preserved_structural_components=protected_comps,
    )
    return anchor, erased_comps, protected_comps


def clean_raster_image(
    src_png: Path,
    dest_png: Path,
    boxes: Sequence[RasterBoxSpec],
    polygons: Sequence[RasterPolygonSpec],
    qa_png: Path | None = None,
) -> RasterCleanReport:
    """Clean callout text from a raster figure using auto_boxes and safe polygon component erase."""
    if not src_png.exists():
        raise RasterMaskError(f"Source image does not exist: {src_png}")

    orig_im = Image.open(src_png).convert("RGB")
    arr = np.array(orig_im, copy=True)
    h_img, w_img = arr.shape[:2]

    dest_png.parent.mkdir(parents=True, exist_ok=True)
    qa_path = qa_png if qa_png is not None else dest_png.with_name(dest_png.stem + "_qa.png")

    qa_base = orig_im.copy()
    qa_draw = ImageDraw.Draw(qa_base)
    qa_mask = np.zeros((h_img, w_img), dtype=bool)

    anchors: list[NormBoxAnchor] = []
    erased_total = 0
    protected_total = 0

    for box in boxes:
        anchors.append(_apply_auto_box(arr, qa_draw, box))

    for poly in polygons:
        anchor, erased_c, protected_c = _apply_safe_polygon_erase(arr, qa_mask, poly)
        anchors.append(anchor)
        erased_total += erased_c
        protected_total += protected_c
        qa_draw.polygon(list(poly.points), outline=(220, 80, 0))

    Image.fromarray(arr).save(dest_png)

    qa_arr = np.array(qa_base, copy=True)
    if qa_mask.any():
        cyan = np.array([0, 210, 230], dtype=np.float32)
        qa_arr[qa_mask] = (
            0.55 * qa_arr[qa_mask].astype(np.float32) + 0.45 * cyan
        ).astype(np.uint8)
    Image.fromarray(qa_arr).save(qa_path)

    return RasterCleanReport(
        output_png=str(dest_png),
        qa_png=str(qa_path),
        image_size=(w_img, h_img),
        anchors=tuple(anchors),
        erased_components=erased_total,
        protected_components=protected_total,
    )


def _group_text_components(
    comps: Sequence[_InkComponent], max_x_gap: int = 16
) -> list[tuple[int, int, int, int, int]]:
    """Group isolated glyph-sized components into horizontal text-block boxes."""
    if not comps:
        return []
    n = len(comps)
    parent = list(range(n))

    def _find(idx: int) -> int:
        while parent[idx] != idx:
            parent[idx] = parent[parent[idx]]
            idx = parent[idx]
        return idx

    for i in range(n):
        a = comps[i]
        ha = a.y1 - a.y0 + 1
        for j in range(i + 1, n):
            b = comps[j]
            hb = b.y1 - b.y0 + 1
            y_ov = min(a.y1, b.y1) - max(a.y0, b.y0) + 1
            x_gap = max(0, b.x0 - a.x1 - 1, a.x0 - b.x1 - 1)
            if y_ov >= 0.35 * min(ha, hb) and x_gap <= max_x_gap:
                ra, rb = _find(i), _find(j)
                if ra != rb:
                    parent[rb] = ra

    grouped: dict[int, list[_InkComponent]] = {}
    for idx, comp in enumerate(comps):
        grouped.setdefault(_find(idx), []).append(comp)

    boxes: list[tuple[int, int, int, int, int]] = []
    for grp in grouped.values():
        x0 = min(c.x0 for c in grp)
        y0 = min(c.y0 for c in grp)
        x1 = max(c.x1 for c in grp)
        y1 = max(c.y1 for c in grp)
        boxes.append((x0, y0, x1, y1, len(grp)))
    return sorted(boxes, key=lambda b: (b[1], b[0]))


def _draw_proposals_overlay(
    orig_im: Image.Image,
    boxes: Sequence[RasterBoxSpec],
    polygons: Sequence[RasterPolygonSpec],
    out_path: Path,
) -> None:
    overlay = orig_im.copy()
    draw = ImageDraw.Draw(overlay)
    w_img, h_img = overlay.size
    for gx in range(100, w_img, 100):
        draw.line([(gx, 0), (gx, h_img)], fill=(210, 210, 210), width=1)
        draw.text((gx + 2, 2), str(gx), fill=(120, 120, 120))
    for gy in range(100, h_img, 100):
        draw.line([(0, gy), (w_img, gy)], fill=(210, 210, 210), width=1)
        draw.text((2, gy + 2), str(gy), fill=(120, 120, 120))
    for idx, bx in enumerate(boxes):
        x0, y0, x1, y1 = bx.search_window
        draw.rectangle([x0, y0, x1, y1], outline=(0, 175, 0), width=2)
        draw.text((x0 + 2, max(0, y0 - 12)), f"B{idx}", fill=(0, 140, 0))
    for idx, poly in enumerate(polygons):
        draw.polygon(list(poly.points), outline=(220, 90, 0), width=2)
        px0, py0 = poly.points[0]
        draw.text((px0 + 2, max(0, py0 - 12)), f"P{idx}", fill=(200, 60, 0))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    overlay.save(out_path)


def propose_raster_regions(
    src_png: Path, output_proposals_png: Path | None = None
) -> RasterRegionProposal:
    """Auto-detect rectangular callout boxes and isolated glyph clusters, filtering long axes."""
    if not src_png.exists():
        raise RasterMaskError(f"Source image does not exist: {src_png}")

    orig_im = Image.open(src_png).convert("RGB")
    arr = np.asarray(orig_im)
    h_img, w_img = arr.shape[:2]
    gray = arr.mean(axis=2)
    border_dark = gray < 150
    ink = gray < 210
    components = _extract_ink_components(ink)

    boxes: list[RasterBoxSpec] = []
    enclosed_ranges: list[tuple[int, int, int, int]] = []
    glyph_candidates: list[_InkComponent] = []
    max_glyph_span = min(42.0, 0.45 * min(w_img, h_img))

    for comp in components:
        cw = comp.x1 - comp.x0 + 1
        ch = comp.y1 - comp.y0 + 1
        if cw >= 24 and ch >= 14 and not (cw > 0.92 * w_img and ch > 0.92 * h_img):
            top_cov = float(border_dark[comp.y0, comp.x0 : comp.x1 + 1].mean())
            bot_cov = float(border_dark[comp.y1, comp.x0 : comp.x1 + 1].mean())
            left_cov = float(border_dark[comp.y0 : comp.y1 + 1, comp.x0].mean())
            right_cov = float(border_dark[comp.y0 : comp.y1 + 1, comp.x1].mean())
            interior_mean = float(gray[comp.y0 + 2 : comp.y1 - 1, comp.x0 + 2 : comp.x1 - 1].mean())
            if min(top_cov, bot_cov, left_cov, right_cov) >= 0.70 and interior_mean > 150.0:
                win = (
                    max(0, comp.x0 - 5),
                    max(0, comp.y0 - 5),
                    min(w_img, comp.x1 + 6),
                    min(h_img, comp.y1 + 6),
                )
                boxes.append(RasterBoxSpec(label=f"box_{len(boxes)}", search_window=win))
                enclosed_ranges.append((comp.x0, comp.y0, comp.x1, comp.y1))
                continue

        if max(cw, ch) > max_glyph_span:
            continue
        if 2 <= ch <= 42 and 1 <= cw <= 42:
            glyph_candidates.append(comp)

    filtered_glyphs = [
        c
        for c in glyph_candidates
        if not any(
            bx0 - 2 <= c.x0 and c.x1 <= bx1 + 2 and by0 - 2 <= c.y0 and c.y1 <= by1 + 2
            for bx0, by0, bx1, by1 in enclosed_ranges
        )
    ]
    polygons: list[RasterPolygonSpec] = []
    for x0, y0, x1, y1, count in _group_text_components(filtered_glyphs):
        if count < 2 or (x1 - x0 + 1) < 12:
            continue
        px0 = max(0, x0 - 4)
        py0 = max(0, y0 - 4)
        px1 = min(w_img - 1, x1 + 4)
        py1 = min(h_img - 1, y1 + 4)
        polygons.append(
            RasterPolygonSpec(
                label=f"text_{len(polygons)}",
                points=((px0, py0), (px1, py0), (px1, py1), (px0, py1)),
            )
        )

    prop_path = (
        output_proposals_png
        if output_proposals_png is not None
        else src_png.with_name(src_png.stem + "_proposals.png")
    )
    _draw_proposals_overlay(orig_im, boxes, polygons, prop_path)
    return RasterRegionProposal(
        image_size=(w_img, h_img),
        boxes=tuple(boxes),
        polygons=tuple(polygons),
        proposals_png=str(prop_path),
    )


def build_raster_spec_payload(
    items: Sequence[tuple[Path, Path, RasterRegionProposal]],
) -> dict[str, Any]:
    """Serialize proposed raster cleaning tasks into ready-to-edit raster_spec JSON."""
    serialized = []
    for src_png, dest_png, prop in items:
        serialized.append(
            {
                "src_png": str(src_png),
                "dest_png": str(dest_png),
                "proposals_png": prop.proposals_png,
                "boxes": [
                    {
                        "label": b.label,
                        "search_window": list(b.search_window),
                        "inset_px": b.inset_px,
                        "border_luminance": b.border_luminance,
                        "min_coverage": b.min_coverage,
                    }
                    for b in prop.boxes
                ],
                "polygons": [
                    {
                        "label": p.label,
                        "points": [list(pt) for pt in p.points],
                        "max_bleed_px": p.max_bleed_px,
                        "ink_luminance": p.ink_luminance,
                    }
                    for p in prop.polygons
                ],
            }
        )
    return {"items": serialized}


def main() -> None:
    """CLI entry point taking a JSON raster cleaning spec."""
    parser = argparse.ArgumentParser(description="Clean callout text on raster figure PNGs.")
    parser.add_argument("--spec", required=True, type=Path)
    args = parser.parse_args()

    payload = json.loads(args.spec.read_text(encoding="utf-8"))
    reports = []
    for item in payload.get("items", []):
        boxes = tuple(
            RasterBoxSpec(
                label=b["label"],
                search_window=(
                    int(b["search_window"][0]),
                    int(b["search_window"][1]),
                    int(b["search_window"][2]),
                    int(b["search_window"][3]),
                ),
                inset_px=int(b.get("inset_px", 2)),
                border_luminance=int(b.get("border_luminance", 150)),
                min_coverage=float(b.get("min_coverage", 0.45)),
            )
            for b in item.get("boxes", [])
        )
        polygons = tuple(
            RasterPolygonSpec(
                label=p["label"],
                points=tuple((int(pt[0]), int(pt[1])) for pt in p["points"]),
                max_bleed_px=int(p.get("max_bleed_px", 2)),
                ink_luminance=int(p.get("ink_luminance", 235)),
            )
            for p in item.get("polygons", [])
        )
        rep = clean_raster_image(
            Path(item["src_png"]),
            Path(item["dest_png"]),
            boxes=boxes,
            polygons=polygons,
        )
        reports.append({
            "output_png": rep.output_png,
            "qa_png": rep.qa_png,
            "image_size": list(rep.image_size),
            "erased_components": rep.erased_components,
            "protected_components": rep.protected_components,
            "anchors": [
                {
                    "label": a.label,
                    "x_norm": a.x_norm,
                    "y_norm": a.y_norm,
                    "w_norm": a.w_norm,
                    "h_norm": a.h_norm,
                    "preserved_structural_components": a.preserved_structural_components,
                }
                for a in rep.anchors
            ],
        })
    print(json.dumps(reports, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
