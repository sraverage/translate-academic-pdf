"""Shared immutable data models, coordinate transforms, and typed errors."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Literal

from PIL import Image, ImageDraw


class PdfPipelineError(RuntimeError):
    """Base error raised when any stage of the translation pipeline fails."""


class PdfInspectionError(PdfPipelineError):
    """Raised when structured PDF inspection or clustering fails."""


class FigureCropError(PdfPipelineError):
    """Raised when cropping or filtering a vector PDF figure fails."""


class RasterMaskError(PdfPipelineError):
    """Raised when cleaning raster callout text violates safety or box invariants."""


class LatexBuildError(PdfPipelineError):
    """Raised when pdflatex compilation or strict log verification fails."""


FigureKind = Literal["VECTOR_CLEAN", "VECTOR_TEXT_OVERLAY", "RASTER_OVERLAY"]
SemanticKind = Literal[
    "TITLE", "SECTION", "SUBSECTION", "THEOREM", "CAPTION", "FOOTNOTE", "LIST_ITEM", "BODY"
]


def run_checked(
    cmd: list[str],
    cwd: Path | None = None,
    err_cls: type[PdfPipelineError] = PdfPipelineError,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute an external CLI command and raise a typed error on non-zero exit."""
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            env=env,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise err_cls(f"Failed to execute {cmd[0]}: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise err_cls(
            f"Command {' '.join(cmd)} failed with exit code {proc.returncode}: {detail}"
        )
    return proc


def top_to_pdf(y_top: float, page_height: float) -> float:
    """Convert top-down coordinate y_top to PDF bottom-up y coordinate."""
    return page_height - y_top


def pdf_to_top(y_pdf: float, page_height: float) -> float:
    """Convert PDF bottom-up y coordinate to top-down y_top coordinate."""
    return page_height - y_pdf


@dataclass(frozen=True)
class BBox:
    """Axis-aligned bounding box enforcing finite coordinates and positive extent."""

    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self) -> None:
        coords = (self.x0, self.y0, self.x1, self.y1)
        if not all(math.isfinite(v) for v in coords):
            raise ValueError(f"Non-finite BBox coordinates: {coords}")
        if self.x1 <= self.x0 or self.y1 <= self.y0:
            raise ValueError(f"Degenerate or inverted BBox: {coords}")

    @property
    def width(self) -> float:
        """Horizontal span of the box."""
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        """Vertical span of the box."""
        return self.y1 - self.y0

    @property
    def area(self) -> float:
        """Area of the bounding box."""
        return self.width * self.height

    @property
    def center(self) -> tuple[float, float]:
        """Midpoint (cx, cy) of the box."""
        return ((self.x0 + self.x1) * 0.5, (self.y0 + self.y1) * 0.5)

    def contains_point(self, x: float, y: float, margin: float = 0.0) -> bool:
        """Return True iff (x, y) lies inside the box expanded by margin."""
        return (
            (self.x0 - margin) <= x <= (self.x1 + margin)
            and (self.y0 - margin) <= y <= (self.y1 + margin)
        )

    def expand(self, pad: float) -> BBox:
        """Return a new box padded by pad on all four sides."""
        return BBox(self.x0 - pad, self.y0 - pad, self.x1 + pad, self.y1 + pad)

    def distance_to(self, other: BBox) -> float:
        """Compute exact Euclidean gap between two axis-aligned boxes (0.0 if overlapping)."""
        dx = max(0.0, other.x0 - self.x1, self.x0 - other.x1)
        dy = max(0.0, other.y0 - self.y1, self.y0 - other.y1)
        return math.hypot(dx, dy)

    def union(self, other: BBox) -> BBox:
        """Return the smallest bounding box enclosing both self and other."""
        return BBox(
            min(self.x0, other.x0),
            min(self.y0, other.y0),
            max(self.x1, other.x1),
            max(self.y1, other.y1),
        )

    def to_pdf_bottom_up(self, page_height: float) -> BBox:
        """Convert a top-left BBox into PDF bottom-up coordinates."""
        return BBox(
            self.x0,
            top_to_pdf(self.y1, page_height),
            self.x1,
            top_to_pdf(self.y0, page_height),
        )

    def to_top_left(self, page_height: float) -> BBox:
        """Convert a PDF bottom-up BBox into top-left coordinates."""
        return BBox(
            self.x0,
            pdf_to_top(self.y1, page_height),
            self.x1,
            pdf_to_top(self.y0, page_height),
        )

    def to_dict(self) -> dict[str, float]:
        """Serialize BBox to a JSON-compatible dictionary."""
        return {"x0": self.x0, "y0": self.y0, "x1": self.x1, "y1": self.y1}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BBox:
        """Deserialize BBox from a dictionary."""
        return cls(
            float(data["x0"]),
            float(data["y0"]),
            float(data["x1"]),
            float(data["y1"]),
        )


def reproject_to_norm(x_pdf: float, y_pdf: float, mediabox: BBox) -> tuple[float, float]:
    """Map PDF bottom-up coordinates into normalized [0, 1]^2 TikZ coordinates."""
    return (
        (x_pdf - mediabox.x0) / mediabox.width,
        (y_pdf - mediabox.y0) / mediabox.height,
    )


def norm_to_pdf(x_norm: float, y_norm: float, mediabox: BBox) -> tuple[float, float]:
    """Inverse transform from normalized [0, 1]^2 TikZ coordinates back to PDF pts."""
    return (
        mediabox.x0 + x_norm * mediabox.width,
        mediabox.y0 + y_norm * mediabox.height,
    )


@dataclass(frozen=True)
class CalloutAnchor:
    """Detected text callout inside a figure with optional normalized TikZ position."""

    text: str
    bbox_top: BBox
    x_norm: float | None = None
    y_norm: float | None = None
    rotation_deg: float = 0.0
    is_prose: bool = True
    w_norm: float | None = None
    latex_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize CalloutAnchor to dictionary."""
        payload: dict[str, Any] = {
            "text": self.text,
            "bbox_top": self.bbox_top.to_dict(),
            "x_norm": self.x_norm,
            "y_norm": self.y_norm,
            "rotation_deg": self.rotation_deg,
            "is_prose": self.is_prose,
        }
        if self.w_norm is not None:
            payload["w_norm"] = self.w_norm
        if self.latex_hint:
            payload["latex_hint"] = self.latex_hint
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CalloutAnchor:
        """Deserialize CalloutAnchor from dictionary."""
        return cls(
            text=str(data["text"]),
            bbox_top=BBox.from_dict(data["bbox_top"]),
            x_norm=float(data["x_norm"]) if data.get("x_norm") is not None else None,
            y_norm=float(data["y_norm"]) if data.get("y_norm") is not None else None,
            rotation_deg=float(data.get("rotation_deg", 0.0)),
            is_prose=bool(data.get("is_prose", True)),
            w_norm=float(data["w_norm"]) if data.get("w_norm") is not None else None,
            latex_hint=str(data.get("latex_hint", "")),
        )


@dataclass(frozen=True)
class FigureSpec:
    """Specification for extracting and annotating a single figure from a PDF page."""

    fig_id: str
    page: int
    kind: FigureKind
    bbox_pdf: BBox
    drop_boxes_top: tuple[BBox, ...] = ()
    drop_patterns: tuple[str, ...] = ()
    raster_index: int | None = None
    caption: str = ""
    callouts: tuple[CalloutAnchor, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize FigureSpec to dictionary."""
        return {
            "fig_id": self.fig_id,
            "page": self.page,
            "kind": self.kind,
            "bbox_pdf": self.bbox_pdf.to_dict(),
            "drop_boxes_top": [b.to_dict() for b in self.drop_boxes_top],
            "drop_patterns": list(self.drop_patterns),
            "raster_index": self.raster_index,
            "caption": self.caption,
            "callouts": [c.to_dict() for c in self.callouts],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FigureSpec:
        """Deserialize FigureSpec from dictionary."""
        return cls(
            fig_id=str(data["fig_id"]),
            page=int(data["page"]),
            kind=data["kind"],
            bbox_pdf=BBox.from_dict(data["bbox_pdf"]),
            drop_boxes_top=tuple(BBox.from_dict(b) for b in data.get("drop_boxes_top", ())),
            drop_patterns=tuple(str(p) for p in data.get("drop_patterns", ())),
            raster_index=int(data["raster_index"]) if data.get("raster_index") is not None else None,
            caption=str(data.get("caption", "")),
            callouts=tuple(CalloutAnchor.from_dict(c) for c in data.get("callouts", ())),
        )


@dataclass(frozen=True)
class CroppedFigureResult:
    """Result of vector figure extraction with final MediaBox and reprojected callouts."""

    fig_id: str
    output_pdf: str
    preview_png: str
    final_mediabox: BBox
    removed_op_count: int
    reprojected_callouts: tuple[CalloutAnchor, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize CroppedFigureResult to dictionary."""
        return {
            "fig_id": self.fig_id,
            "output_pdf": self.output_pdf,
            "preview_png": self.preview_png,
            "final_mediabox": self.final_mediabox.to_dict(),
            "removed_op_count": self.removed_op_count,
            "reprojected_callouts": [c.to_dict() for c in self.reprojected_callouts],
        }


@dataclass(frozen=True)
class RasterBoxSpec:
    """Search window for auto-detecting a drawn rectangular callout box in a raster image."""

    label: str
    search_window: tuple[int, int, int, int]
    inset_px: int = 2
    border_luminance: int = 150
    min_coverage: float = 0.45


@dataclass(frozen=True)
class RasterPolygonSpec:
    """Polygon/rectangle mask for safely erasing isolated text components on white backgrounds."""

    label: str
    points: tuple[tuple[int, int], ...]
    max_bleed_px: int = 2
    ink_luminance: int = 235


@dataclass(frozen=True)
class NormBoxAnchor:
    """Normalized [0, 1]^2 anchor returned after cleaning a raster box or region."""

    label: str
    x_norm: float
    y_norm: float
    w_norm: float
    h_norm: float
    preserved_structural_components: int = 0


@dataclass(frozen=True)
class RasterCleanReport:
    """Output report produced by raster_clean for one image."""

    output_png: str
    qa_png: str
    image_size: tuple[int, int]
    anchors: tuple[NormBoxAnchor, ...]
    erased_components: int
    protected_components: int


@dataclass(frozen=True)
class RasterRegionProposal:
    """Auto-detected callout boxes and isolated text-cluster polygons for a raster image."""

    image_size: tuple[int, int]
    boxes: tuple[RasterBoxSpec, ...]
    polygons: tuple[RasterPolygonSpec, ...]
    proposals_png: str


@dataclass(frozen=True)
class SemanticBlock:
    """Typed document block classified by role, geometry, and normalized LaTeX hint."""

    kind: SemanticKind
    text: str
    latex_hint: str
    bbox_top: BBox
    font_size: float
    is_bold: bool
    env_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize SemanticBlock to dictionary."""
        return {
            "kind": self.kind,
            "text": self.text,
            "latex_hint": self.latex_hint,
            "bbox_top": self.bbox_top.to_dict(),
            "font_size": self.font_size,
            "is_bold": self.is_bold,
            "env_name": self.env_name,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SemanticBlock:
        """Deserialize SemanticBlock from dictionary."""
        return cls(
            kind=data["kind"],
            text=str(data["text"]),
            latex_hint=str(data.get("latex_hint", data["text"])),
            bbox_top=BBox.from_dict(data["bbox_top"]),
            font_size=float(data.get("font_size", 0.0)),
            is_bold=bool(data.get("is_bold", False)),
            env_name=str(data.get("env_name", "")),
        )


@dataclass(frozen=True)
class PageReport:
    """Extracted structured text and geometry metadata for a single PDF page."""

    page: int
    width: float
    height: float
    body_blocks: tuple[str, ...]
    figure_ids: tuple[str, ...]
    fonts: tuple[str, ...]
    semantic_blocks: tuple[SemanticBlock, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize PageReport to dictionary."""
        return {
            "page": self.page,
            "width": self.width,
            "height": self.height,
            "body_blocks": list(self.body_blocks),
            "figure_ids": list(self.figure_ids),
            "fonts": list(self.fonts),
            "semantic_blocks": [sb.to_dict() for sb in self.semantic_blocks],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PageReport:
        """Deserialize PageReport from dictionary."""
        return cls(
            page=int(data["page"]),
            width=float(data["width"]),
            height=float(data["height"]),
            body_blocks=tuple(str(b) for b in data.get("body_blocks", ())),
            figure_ids=tuple(str(f) for f in data.get("figure_ids", ())),
            fonts=tuple(str(f) for f in data.get("fonts", ())),
            semantic_blocks=tuple(
                SemanticBlock.from_dict(s) for s in data.get("semantic_blocks", ())
            ),
        )


@dataclass(frozen=True)
class DocumentManifest:
    """Full inspection manifest produced by pdf_inspect and consumed by extraction stages."""

    source_pdf: str
    page_count: int
    running_chrome: tuple[str, ...]
    figures: tuple[FigureSpec, ...]
    pages: tuple[PageReport, ...]

    def to_json(self) -> str:
        """Serialize manifest to formatted JSON."""
        payload = {
            "source_pdf": self.source_pdf,
            "page_count": self.page_count,
            "running_chrome": list(self.running_chrome),
            "figures": [f.to_dict() for f in self.figures],
            "pages": [p.to_dict() for p in self.pages],
        }
        return json.dumps(payload, indent=2, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str) -> DocumentManifest:
        """Deserialize manifest from JSON string."""
        data = json.loads(raw)
        return cls(
            source_pdf=str(data["source_pdf"]),
            page_count=int(data["page_count"]),
            running_chrome=tuple(str(s) for s in data.get("running_chrome", ())),
            figures=tuple(FigureSpec.from_dict(f) for f in data.get("figures", ())),
            pages=tuple(PageReport.from_dict(p) for p in data.get("pages", ())),
        )


def render_pdf_contact_sheet(
    pdf_path: Path,
    pages: list[int],
    out_path: Path,
    dpi: int = 96,
    png_dir: Path | None = None,
    err_cls: type[PdfPipelineError] = PdfPipelineError,
) -> list[Path]:
    """Render selected PDF pages via pdftoppm and assemble a labeled contact sheet PNG."""
    target_pages = pages if pages else [1]
    thumbs: list[tuple[int, Image.Image]] = []
    kept_pngs: list[Path] = []

    def _render_into(render_dir: Path) -> None:
        render_dir.mkdir(parents=True, exist_ok=True)
        for pnum in target_pages:
            prefix = render_dir / f"page_{pnum:03d}"
            run_checked(
                [
                    "pdftoppm",
                    "-png",
                    "-r",
                    str(dpi),
                    "-f",
                    str(pnum),
                    "-l",
                    str(pnum),
                    str(pdf_path),
                    str(prefix),
                ],
                err_cls=err_cls,
            )
            rendered = sorted(render_dir.glob(f"page_{pnum:03d}-*.png"))
            if not rendered:
                raise err_cls(f"pdftoppm produced no PNG for page {pnum} of {pdf_path}")
            kept_pngs.append(rendered[0])
            with Image.open(rendered[0]) as im:
                thumbs.append((pnum, im.convert("RGB")))

    if png_dir is None:
        with tempfile.TemporaryDirectory() as tmp:
            _render_into(Path(tmp))
        kept_pngs.clear()
    else:
        _render_into(png_dir)

    cell_w, cell_h = thumbs[0][1].size
    cols = 1 if len(thumbs) == 1 else (2 if len(thumbs) <= 4 else 3)
    rows = math.ceil(len(thumbs) / cols)
    pad = 12
    sheet = Image.new(
        "RGB",
        (cols * cell_w + (cols + 1) * pad, rows * cell_h + (rows + 1) * pad),
        (240, 240, 240),
    )
    draw = ImageDraw.Draw(sheet)
    for idx, (pnum, img) in enumerate(thumbs):
        r, c = divmod(idx, cols)
        ox = pad + c * (cell_w + pad)
        oy = pad + r * (cell_h + pad)
        sheet.paste(img, (ox, oy))
        draw.rectangle([ox, oy, ox + 54, oy + 20], fill=(20, 40, 90))
        draw.text((ox + 6, oy + 4), f"P.{pnum}", fill=(255, 255, 255))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)
    return kept_pngs
