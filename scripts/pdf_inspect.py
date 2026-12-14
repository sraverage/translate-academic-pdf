"""Single-pass PDF inspection, chrome removal, and spatial figure detection."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
import math
from pathlib import Path
import re
from statistics import median
from typing import Callable, Sequence, TypeVar

from lxml import etree as ET

from scripts.models import (
    BBox,
    CalloutAnchor,
    DocumentManifest,
    FigureKind,
    FigureSpec,
    PageReport,
    PdfInspectionError,
    SemanticBlock,
    SemanticKind,
    render_pdf_contact_sheet,
    run_checked,
)

T = TypeVar("T")

_CAPTION_RE = re.compile(
    r"^\s*(?:Figure|Fig\.|Table|Tabela|Figura)\s+(\d+(?:\.\d+)?)\b(.*)$",
    re.IGNORECASE,
)
_INLINE_VERB_RE = re.compile(
    r"^\s*(?:shows?|gives?|illustrates?|depicts?|presents?|compares?|"
    r"demonstrates?|contains?|reveals?|mostra|ilustra|exibe|apresenta|"
    r"demonstra)\b"
)
_ALPHA_WORD_RE = re.compile(r"[A-Za-z\u00C0-\u024F]{2,}")
_DIAGRAM_KEYWORDS = {
    "axis",
    "eixo",
    "mass",
    "massa",
    "center",
    "centre",
    "centro",
    "prior",
    "hyper",
    "inner",
    "outer",
    "loss",
    "gain",
    "perda",
    "ganho",
    "vertex",
    "vertices",
    "hull",
    "envelope",
}
_BOLD_FONT_MARKERS = ("bold", "-b", "bx", "bd", "black", "heavy", "demi")
_WHITE_COLORS = {"1", "1 1 1", "0 0 0 0"}
_LIGATURE_MAP = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
}
_UNICODE_SYMBOL_MAP = (
    ("\u2291\u25e6", "\\srefines"),
    ("\u2291\u00b0", "\\srefines"),
    ("\u2291", "\\refines"),
    ("\u0338=", "\\neq"),
    ("=\u0338", "\\neq"),
    ("\u2260", "\\neq"),
    ("\u2032\u2032", "''"),
    ("\u2032", "'"),
    ("\u017b", "\\triangleright"),
    ("\u25b7", "\\triangleright"),
    ("\u25b9", "\\triangleright"),
    ("\u25b6", "\\blacktriangleright"),
    ("\u25bc", "\\blacktriangledown"),
    ("\u22ca\u22c9", "\\bowtie"),
    ("\u22c8", "\\bowtie"),
    ("\u2206", "\\Delta"),
    ("\u0394", "\\Delta"),
    ("\u0393", "\\Gamma"),
    ("\u0398", "\\Theta"),
    ("\u039b", "\\Lambda"),
    ("\u039e", "\\Xi"),
    ("\u03a0", "\\Pi"),
    ("\u03a3", "\\Sigma"),
    ("\u03a6", "\\Phi"),
    ("\u03a8", "\\Psi"),
    ("\u03a9", "\\Omega"),
    ("\u03b1", "\\alpha"),
    ("\u03b2", "\\beta"),
    ("\u03b3", "\\gamma"),
    ("\u03b4", "\\delta"),
    ("\u03b5", "\\varepsilon"),
    ("\u03f5", "\\epsilon"),
    ("\u03b6", "\\zeta"),
    ("\u03b7", "\\eta"),
    ("\u03b8", "\\theta"),
    ("\u03b9", "\\iota"),
    ("\u03ba", "\\kappa"),
    ("\u03bb", "\\lambda"),
    ("\u03bc", "\\mu"),
    ("\u00b5", "\\mu"),
    ("\u03bd", "\\nu"),
    ("\u03be", "\\xi"),
    ("\u03c0", "\\pi"),
    ("\u03c1", "\\rho"),
    ("\u03c3", "\\sigma"),
    ("\u03c4", "\\tau"),
    ("\u03c5", "\\upsilon"),
    ("\u03c6", "\\varphi"),
    ("\u03d5", "\\phi"),
    ("\u03c7", "\\chi"),
    ("\u03c8", "\\psi"),
    ("\u03c9", "\\omega"),
    ("\u2113", "\\ell"),
    ("\u2295", "\\oplus"),
    ("\u2293", "\\sqcap"),
    ("\u2294", "\\sqcup"),
    ("\u2265", "\\ge"),
    ("\u2264", "\\le"),
    ("\u2248", "\\approx"),
    ("\u223c", "\\sim"),
    ("\u2261", "\\equiv"),
    ("\u221d", "\\propto"),
    ("\u00b1", "\\pm"),
    ("\u00d7", "\\times"),
    ("\u00b7", "\\cdot"),
    ("\u2212", "-"),
    ("\u2192", "\\to"),
    ("\u2190", "\\leftarrow"),
    ("\u21d2", "\\Rightarrow"),
    ("\u21d4", "\\Leftrightarrow"),
    ("\u21a6", "\\mapsto"),
    ("\u2208", "\\in"),
    ("\u2209", "\\notin"),
    ("\u2200", "\\forall"),
    ("\u2203", "\\exists"),
    ("\u2205", "\\emptyset"),
    ("\u222a", "\\cup"),
    ("\u2229", "\\cap"),
    ("\u2286", "\\subseteq"),
    ("\u2282", "\\subset"),
    ("\u228a", "\\subsetneq"),
    ("\u2287", "\\supseteq"),
    ("\u2283", "\\supset"),
    ("\u2211", "\\sum"),
    ("\u220f", "\\prod"),
    ("\u222b", "\\int"),
    ("\u2202", "\\partial"),
    ("\u2207", "\\nabla"),
    ("\u2227", "\\land"),
    ("\u2228", "\\lor"),
    ("\u00ac", "\\neg"),
    ("\u221e", "\\infty"),
    ("\u00a7", "\\S"),
    ("\u201c", "``"),
    ("\u201d", "''"),
    ("\u2019", "'"),
    ("\u2018", "`"),
    ("\u2014", "---"),
    ("\u2013", "--"),
)
_QED_END_RE = re.compile(r"(?:\s*[\ufffd\u25a1\u25fb])+$")
_PUA_RE = re.compile(r"[\ue000-\uf8ff\ufffd]")
_ESCAPE_SPECIAL_RE = re.compile(r"(?<!\\)([%&#])")
_THEOREM_RE = re.compile(
    r"^\s*(Definition|Defini[çc][ãa]o|Theorem|Teorema|Lemma|Lema|"
    r"Corollary|Corol[áa]rio|Proposition|Proposi[çc][ãa]o|Example|Exemplo|"
    r"Exercise|Exerc[íi]cio|Remark|Observa[çc][ãa]o)\s+\d+",
    re.IGNORECASE,
)
_THEOREM_ENV_MAP = {
    "definition": "definition",
    "defini": "definition",
    "theorem": "theorem",
    "teorema": "theorem",
    "lemma": "lemma",
    "lema": "lemma",
    "corollary": "corollary",
    "corol": "corollary",
    "proposition": "proposition",
    "proposi": "proposition",
    "example": "example",
    "exemplo": "example",
    "exercise": "exercise",
    "exerc": "exercise",
    "remark": "remark",
    "observa": "remark",
}
_SECTION_NUM_RE = re.compile(
    r"^\s*(?:Chapter|Cap[íi]tulo\s+)?\d+(?:\.\d+)*\s+[A-Za-z\u00C0-\u024F]"
)
_SUBSECTION_NUM_RE = re.compile(r"^\s*\d+\.\d+\.\d+\s+")
_LIST_ITEM_RE = re.compile(r"^\s*(?:\d+\.|[•●\-–]|\([a-z0-9]+\))\s+")
_FOOTNOTE_START_RE = re.compile(r"^\s*\d{1,2}\s+[A-Z\u00C0-\u024F]")
_COMPOUND_HYPHEN_PREFIXES = {
    "hyper",
    "sub",
    "non",
    "semi",
    "multi",
    "post",
    "pre",
    "re",
    "co",
    "bi",
    "tri",
    "one",
    "two",
    "three",
    "four",
    "self",
    "well",
    "ill",
    "quasi",
    "cross",
    "counter",
    "over",
    "under",
    "meta",
    "micro",
    "macro",
    "k",
    "n",
    "w",
    "x",
    "y",
    "z",
}


@dataclass(frozen=True)
class _TracePrimitive:
    bbox: BBox
    is_raster: bool
    raster_w: int
    raster_h: int
    is_ortho_hairline: bool


@dataclass(frozen=True)
class _TextLineInfo:
    bbox: BBox
    text: str
    rotation_deg: float
    is_bold_start: bool
    font_size: float
    latex_hint: str = ""


@dataclass(frozen=True)
class _TextBlockInfo:
    bbox: BBox
    text: str
    lines: tuple[_TextLineInfo, ...]
    rotation_deg: float
    is_caption: bool
    is_bold_start: bool
    font_size: float
    latex_hint: str = ""


class _UnionFind:
    """Disjoint-set structure with path halving and union by rank."""

    def __init__(self, size: int) -> None:
        """Initialize `size` singleton sets."""
        self._parent = list(range(size))
        self._rank = [0] * size

    def find(self, idx: int) -> int:
        """Return representative root for element `idx`."""
        while self._parent[idx] != idx:
            self._parent[idx] = self._parent[self._parent[idx]]
            idx = self._parent[idx]
        return idx

    def union(self, a: int, b: int) -> None:
        """Merge the sets containing `a` and `b`."""
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if self._rank[ra] < self._rank[rb]:
            ra, rb = rb, ra
        self._parent[rb] = ra
        if self._rank[ra] == self._rank[rb]:
            self._rank[ra] += 1


def _normalize_chrome_text(text: str) -> str:
    collapsed = " ".join(text.strip().split())
    return re.sub(r"\d+", "#", collapsed)


def _in_chrome_band(
    bbox: BBox, page_height: float, top_frac: float, bot_frac: float
) -> bool:
    cy = bbox.center[1]
    return cy <= top_frac * page_height or cy >= bot_frac * page_height


def detect_running_chrome(
    pages_lines: Sequence[tuple[float, Sequence[tuple[BBox, str]]]],
    top_frac: float = 0.10,
    bot_frac: float = 0.88,
) -> set[str]:
    """Identify normalized running headers/footers repeated across pages or echoing body sections."""
    if len(pages_lines) < 2:
        return set()
    chrome_hits: dict[str, set[int]] = defaultdict(set)
    body_hits: dict[str, set[int]] = defaultdict(set)
    for page_idx, (page_height, lines) in enumerate(pages_lines):
        for bbox, raw_text in lines:
            if not raw_text.strip():
                continue
            norm = _normalize_chrome_text(raw_text)
            if _in_chrome_band(bbox, page_height, top_frac, bot_frac):
                chrome_hits[norm].add(page_idx)
            else:
                body_hits[norm].add(page_idx)

    threshold = max(2, math.floor(0.4 * len(pages_lines)))
    result: set[str] = set()
    for norm, hits in chrome_hits.items():
        if len(hits) >= threshold:
            result.add(norm)
        elif len(pages_lines) > 4 and len(hits) >= 2:
            result.add(norm)
        elif norm in body_hits:
            # A header in the top/bottom chrome band that echoes a body section heading is running chrome.
            result.add(norm)
    return result


def cluster_graphic_bboxes(
    boxes: Sequence[BBox], threshold: float = 14.0
) -> list[BBox]:
    """Merge boxes whose mutual edge distance is at most `threshold` using Union-Find."""
    if not boxes:
        return []
    dsu = _UnionFind(len(boxes))
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if boxes[i].distance_to(boxes[j]) <= threshold:
                dsu.union(i, j)

    grouped: dict[int, BBox] = {}
    for i, box in enumerate(boxes):
        root = dsu.find(i)
        grouped[root] = box if root not in grouped else grouped[root].union(box)
    return sorted(grouped.values(), key=lambda b: (b.y0, b.x0, b.y1, b.x1))


def is_prose_callout(text: str) -> bool:
    """Return True when figure-internal text contains prose or diagram terminology."""
    words = _ALPHA_WORD_RE.findall(text)
    if not words:
        return False
    lowered = {w.lower() for w in words}
    if lowered & _DIAGRAM_KEYWORDS:
        return True
    if len(words) >= 2:
        return True
    return len(words[0]) >= 5


def _parse_bbox_attr(raw: str) -> BBox:
    parts = [float(v) for v in raw.split()]
    if len(parts) != 4:
        raise PdfInspectionError(f"Expected 4 bbox coordinates, got {raw!r}")
    return BBox(parts[0], parts[1], parts[2], parts[3])


def _parse_transform_attr(raw: str) -> tuple[float, float, float, float, float, float]:
    vals = [float(v) for v in raw.split()]
    if len(vals) != 6:
        raise PdfInspectionError(f"Expected 6 transform values, got {raw!r}")
    return (vals[0], vals[1], vals[2], vals[3], vals[4], vals[5])


def _transform_points(
    points: Sequence[tuple[float, float]], raw_transform: str
) -> BBox | None:
    a, b, c, d, e, f = _parse_transform_attr(raw_transform)
    xs = [a * x + c * y + e for x, y in points]
    ys = [b * x + d * y + f for x, y in points]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    if (x1 - x0) < 1e-6 and (y1 - y0) < 1e-6:
        return None
    # Give 1-D axis-aligned hairline segments nominal 0.5pt width so BBox invariants hold.
    if (x1 - x0) < 1e-6:
        x0 -= 0.25
        x1 += 0.25
    if (y1 - y0) < 1e-6:
        y0 -= 0.25
        y1 += 0.25
    return BBox(x0, y0, x1, y1)


def _line_rotation_deg(dir_attr: str) -> float:
    parts = [float(v) for v in dir_attr.split()]
    if len(parts) != 2:
        return 0.0
    dx, dy = parts
    # TopLeft stext stores Y-down direction, so counter-clockwise angle negates dy.
    deg = math.degrees(math.atan2(-dy, dx))
    return 0.0 if abs(deg) < 0.5 else round(deg, 2)


def _is_caption_line(text: str, is_bold_start: bool) -> bool:
    match = _CAPTION_RE.match(text)
    if not match:
        return False
    if is_bold_start:
        return True
    return _INLINE_VERB_RE.match(match.group(2)) is None


def normalize_math_text(text: str) -> str:
    """Recover ligatures, academic Unicode/QIF operators, QED markers, and safe TeX escapes."""
    out = text
    for lig, rep in _LIGATURE_MAP.items():
        out = out.replace(lig, rep)
    out = re.sub(r"[\ue000-\uf8ff]", "", out)
    out = _QED_END_RE.sub(" \\\\qifqed", out)
    out = out.replace("\ufffd", "")
    out = _ESCAPE_SPECIAL_RE.sub(r"\\\1", out)
    for src, dst in _UNICODE_SYMBOL_MAP:
        if dst.startswith("\\") and dst[1:].isalpha():
            out = re.sub(re.escape(src) + r"(?=[A-Za-z])", lambda _, d=dst: f"{d} ", out)
        out = out.replace(src, dst)
    return re.sub(r"[ \t]+", " ", out).strip()


def classify_semantic_block(
    text: str,
    bbox_top: BBox,
    font_size: float,
    body_font_size: float,
    is_bold: bool,
    is_caption: bool,
    page_w: float,
    page_h: float,
) -> tuple[SemanticKind, str]:
    """Classify a text block semantically and infer theorem/environment names."""
    del page_w
    if is_caption:
        return ("CAPTION", "")
    stripped = text.strip()
    if bbox_top.y0 >= 0.65 * page_h and body_font_size > 0.0 and font_size > 0.0:
        if font_size <= 0.88 * body_font_size:
            return ("FOOTNOTE", "")
        if _FOOTNOTE_START_RE.match(stripped) and (
            font_size <= 0.96 * body_font_size
            or "http://" in stripped
            or "https://" in stripped
            or len(stripped) > 110
        ):
            return ("FOOTNOTE", "")

    thm_match = _THEOREM_RE.match(stripped)
    if thm_match:
        prefix = thm_match.group(1).lower()
        for key, env_name in _THEOREM_ENV_MAP.items():
            if prefix.startswith(key):
                return ("THEOREM", env_name)

    if body_font_size > 0.0 and font_size >= 1.65 * body_font_size and is_bold:
        return ("TITLE", "")

    is_large_heading = body_font_size > 0.0 and font_size >= 1.20 * body_font_size
    is_valid_sec_num = (
        bool(_SECTION_NUM_RE.match(stripped))
        and (body_font_size <= 0.0 or font_size >= 0.96 * body_font_size)
        and len(stripped) <= 115
        and "http://" not in stripped
        and "https://" not in stripped
        and ". " not in stripped
    )
    if (
        is_bold
        and bbox_top.center[1] > 0.075 * page_h
        and (is_large_heading or is_valid_sec_num)
    ):
        if _SUBSECTION_NUM_RE.match(stripped):
            return ("SUBSECTION", "")
        return ("SECTION", "")

    if _LIST_ITEM_RE.match(stripped):
        return ("LIST_ITEM", "")
    return ("BODY", "")


def sort_blocks_reading_order(
    items: Sequence[T],
    page_w: float,
    page_h: float,
    bbox_of: Callable[[T], BBox],
    min_gutter: float = 10.0,
) -> list[T]:
    """Order blocks naturally, splitting dual columns via XY-cut when a gutter >= min_gutter exists."""
    del page_h  # reserved for future header/footer band tuning
    if len(items) <= 1:
        return list(items)

    wide: list[T] = []
    narrow: list[T] = []
    for it in items:
        if bbox_of(it).width >= 0.58 * page_w:
            wide.append(it)
        else:
            narrow.append(it)

    mid_x = 0.5 * page_w
    left = [it for it in narrow if bbox_of(it).center[0] < mid_x]
    right = [it for it in narrow if bbox_of(it).center[0] >= mid_x]
    if len(left) >= 2 and len(right) >= 2:
        max_left_x1 = max(bbox_of(it).x1 for it in left)
        min_right_x0 = min(bbox_of(it).x0 for it in right)
        gutter = min_right_x0 - max_left_x1
        if gutter >= min_gutter:
            split_x = 0.5 * (max_left_x1 + min_right_x0)
            spanning = sorted(wide, key=lambda it: (bbox_of(it).y0, bbox_of(it).x0))
            col_items = [it for it in narrow]
            ordered: list[T] = []
            used_col: set[int] = set()

            def _emit_band(max_cy: float | None) -> None:
                band_left: list[T] = []
                band_right: list[T] = []
                for idx, cit in enumerate(col_items):
                    if idx in used_col:
                        continue
                    cb = bbox_of(cit)
                    if max_cy is None or cb.center[1] <= max_cy:
                        used_col.add(idx)
                        if cb.center[0] < split_x:
                            band_left.append(cit)
                        else:
                            band_right.append(cit)
                band_left.sort(key=lambda it: (bbox_of(it).y0, bbox_of(it).x0))
                band_right.sort(key=lambda it: (bbox_of(it).y0, bbox_of(it).x0))
                ordered.extend(band_left)
                ordered.extend(band_right)

            for sp in spanning:
                _emit_band(bbox_of(sp).center[1])
                ordered.append(sp)
            _emit_band(None)
            return ordered

    return sorted(items, key=lambda it: (bbox_of(it).y0, bbox_of(it).x0))


@dataclass(frozen=True)
class _SpanRun:
    fname: str
    fsize: float
    y_pos: float
    text: str


def _extract_line_runs(line_el: ET._Element) -> list[_SpanRun]:
    runs: list[_SpanRun] = []
    for font_el in line_el.xpath("./font"):
        fname = font_el.attrib.get("name", "")
        fsize = float(font_el.attrib.get("size", "0") or 0.0)
        chars = font_el.xpath("./char")
        if not chars:
            continue
        buf: list[str] = []
        buf_ys: list[float] = []
        cur_y: float | None = None
        for ch_el in chars:
            c = ch_el.attrib.get("c", "")
            if not c:
                continue
            y_val = float(ch_el.attrib.get("y", "0") or 0.0)
            if c.strip() and cur_y is not None and abs(y_val - cur_y) > 0.65:
                runs.append(_SpanRun(fname, fsize, float(median(buf_ys)), "".join(buf)))
                buf = []
                buf_ys = []
            buf.append(c)
            if c.strip():
                buf_ys.append(y_val)
                cur_y = y_val
        if buf:
            y_med = float(median(buf_ys)) if buf_ys else (cur_y or 0.0)
            runs.append(_SpanRun(fname, fsize, y_med, "".join(buf)))
    return runs


def _format_font_span(text: str, fname: str) -> str:
    fl = fname.lower()
    out = text
    if "stmary" in fl:
        out = out.replace("\ufffd", " \\chantype ")
    elif "wasy" in fl:
        out = out.replace("\ufffd", " \\qifqed")
    elif "cmsy" in fl:
        out = out.replace("7!", " \\mapsto ")
    elif "mathb" in fl:
        out = out.replace("\u017b", " \\triangleright ")
    elif "cmex" in fl or "mathextension" in fl:
        out = re.sub(r"[\ue000-\uf8ff]", "", out)

    if "msbm" in fl:
        out = re.sub(
            r"[A-Z]",
            lambda m: "\\Dist " if m.group(0) == "D" else f"\\mathbb{{{m.group(0)}}}",
            out,
        )
    elif "cmsy" in fl or "mathsymbols" in fl:
        out = re.sub(r"[A-Z]", lambda m: f"\\mathcal{{{m.group(0)}}}", out)
    elif ("mathitalic" in fl or "cmmi" in fl) and ("bol" in fl or "mib" in fl):
        out = re.sub(r"[A-Za-z]", lambda m: f"\\state{{{m.group(0)}}}", out)
    elif ("italic" in fl or "-it" in fl or ",it" in fl) and not (
        "math" in fl or "cmmi" in fl
    ):
        stripped = out.strip()
        if re.search(r"[A-Za-z\u00C0-\u024F]{2,}", stripped) and not any(
            ch in stripped for ch in ("\\", "{", "}", "$")
        ):
            lead = " " if out[:1].isspace() else ""
            trail = " " if out[-1:].isspace() else ""
            out = f"{lead}\\textit{{{stripped}}}{trail}"
    return out


def _reconstruct_line_spans(
    line_el: ET._Element, fonts_set: set[str]
) -> tuple[str, str, bool, float]:
    """Reconstruct raw text and font/baseline-aware LaTeX hint from a mutool stext `<line>`."""
    raw_attr = line_el.attrib.get("text", "").strip()
    line_fonts = line_el.xpath("./font")
    first_bold = False
    max_body_size = 0.0
    for idx, font_el in enumerate(line_fonts):
        fname = font_el.attrib.get("name", "")
        fsize = float(font_el.attrib.get("size", "0") or 0.0)
        if fsize > max_body_size:
            max_body_size = fsize
        if fname:
            fonts_set.add(fname)
            if idx == 0 and any(mark in fname.lower() for mark in _BOLD_FONT_MARKERS):
                first_bold = True

    runs = _extract_line_runs(line_el)
    if not runs:
        return raw_attr, normalize_math_text(raw_attr), first_bold, max_body_size

    non_empty = [r for r in runs if r.text.strip()]
    if not non_empty:
        return raw_attr, normalize_math_text(raw_attr), first_bold, max_body_size

    base_size = max(r.fsize for r in non_empty)
    main_runs = [r for r in non_empty if r.fsize >= 0.85 * base_size]
    base_y = float(median([r.y_pos for r in main_runs])) if main_runs else non_empty[0].y_pos

    def _role(r: _SpanRun) -> str:
        if base_size <= 0.0 or r.fsize > 0.83 * base_size:
            return "BASE"
        dy = r.y_pos - base_y
        if dy >= 0.07 * base_size:
            return "SUB"
        if dy <= -0.09 * base_size:
            return "SUP"
        return "SMALL"

    pieces: list[str] = []
    idx = 0
    n_runs = len(runs)
    while idx < n_runs:
        cur = runs[idx]
        role = _role(cur)
        cur_strip = cur.text.strip()

        # Lookahead 1: raised numerator + '/' + small denominator -> \nicefrac{num}{den}
        if (
            role == "SUP"
            and cur_strip.isdigit()
            and idx + 2 < n_runs
            and runs[idx + 1].text.strip() == "/"
            and _role(runs[idx + 2]) in ("SMALL", "BASE", "SUB")
            and runs[idx + 2].fsize <= 0.85 * base_size
        ):
            m_den = re.match(r"^\s*(\d+)(.*)$", runs[idx + 2].text)
            if m_den:
                lead = " " if cur.text[:1].isspace() else ""
                den_digits, rest = m_den.group(1), m_den.group(2)
                pieces.append(f"{lead}\\nicefrac{{{cur_strip}}}{{{den_digits}}}")
                if rest:
                    pieces.append(_format_font_span(rest, runs[idx + 2].fname))
                idx += 3
                continue

        # Lookahead 2: subscript p followed by \oplus -> \pchoice{p}
        if (
            role == "SUB"
            and cur_strip
            and idx + 1 < n_runs
            and runs[idx + 1].text.lstrip().startswith("\u2295")
        ):
            pieces.append(f" \\pchoice{{{_format_font_span(cur_strip, cur.fname).strip()}}} ")
            rem = runs[idx + 1].text.lstrip()[1:]
            if rem:
                pieces.append(_format_font_span(rem, runs[idx + 1].fname))
            idx += 2
            continue

        # Lookahead 3: \sqsubseteq followed by small/superscript circle -> \srefines
        if (
            cur_strip.endswith("\u2291")
            and idx + 1 < n_runs
            and runs[idx + 1].text.lstrip().startswith(("\u25e6", "\u00b0"))
        ):
            prefix = cur.text[: cur.text.rfind("\u2291")]
            if prefix:
                pieces.append(_format_font_span(prefix, cur.fname))
            pieces.append(" \\srefines ")
            rem = runs[idx + 1].text.lstrip()[1:]
            if rem:
                pieces.append(_format_font_span(rem, runs[idx + 1].fname))
            idx += 2
            continue

        if role == "SUB" and cur_strip:
            # Merge consecutive SUB runs (e.g. '1', ',', '2' -> '_{1,2}')
            sub_parts = [_format_font_span(cur_strip, cur.fname).strip()]
            j = idx + 1
            while j < n_runs and _role(runs[j]) == "SUB" and runs[j].text.strip():
                sub_parts.append(_format_font_span(runs[j].text.strip(), runs[j].fname).strip())
                j += 1
            trail = " " if runs[j - 1].text[-1:].isspace() else ""
            pieces.append(f"_{{{''.join(sub_parts)}}}{trail}")
            idx = j
            continue

        if role == "SUP" and cur_strip:
            sup_parts = [_format_font_span(cur_strip, cur.fname).strip()]
            j = idx + 1
            while j < n_runs and _role(runs[j]) == "SUP" and runs[j].text.strip():
                sup_parts.append(_format_font_span(runs[j].text.strip(), runs[j].fname).strip())
                j += 1
            joined_sup = "".join(sup_parts)
            trail = " " if runs[j - 1].text[-1:].isspace() else ""
            if all(ch in ("'", "\u2032") for ch in joined_sup):
                primes = "'" * len(joined_sup)
                pieces.append(f"{primes}{trail}")
                idx = j
                continue
            prev_txt = "".join(pieces).rstrip()
            prev_raw_font = runs[idx - 1].fname.lower() if idx > 0 else ""
            prev_is_math_font = any(
                k in prev_raw_font for k in ("math", "cmmi", "cmsy", "msbm", "stmary")
            )
            if (
                joined_sup.isdigit()
                and idx > 0
                and not prev_is_math_font
                and bool(re.search(r"[a-zA-Z\u00C0-\u024F.,;:!”'’)\]]$", prev_txt))
                and not prev_txt.endswith(("\\Dist", "\\Delta", "\\pi", "\\rho", "\\delta"))
            ):
                pieces.append(f"\\textsuperscript{{{joined_sup}}}{trail}")
            else:
                pieces.append(f"^{{{joined_sup}}}{trail}")
            idx = j
            continue

        pieces.append(_format_font_span(cur.text, cur.fname))
        idx += 1

    raw_joined = raw_attr if raw_attr else "".join(r.text for r in runs).strip()
    hint = normalize_math_text("".join(pieces))
    return raw_joined, hint, first_bold, base_size


def _dehyphenate_join(parts: Sequence[str]) -> str:
    """Join lines while removing soft end-of-line word hyphenation."""
    if not parts:
        return ""
    acc = parts[0].strip()
    for nxt_raw in parts[1:]:
        nxt = nxt_raw.strip()
        if not nxt:
            continue
        if acc.endswith("-") and not acc.endswith(("--", "---", " -")):
            m_prev = re.search(r"([A-Za-z\u00C0-\u024F]+)-$", acc)
            m_next = re.match(r"^([a-z\u00e0-\u00ff]{2,})\b", nxt)
            if m_prev and m_next:
                prefix = m_prev.group(1)
                next_word = m_next.group(1)
                if (
                    len(prefix) >= 2
                    and prefix.lower() not in _COMPOUND_HYPHEN_PREFIXES
                    and next_word not in ("and", "or", "to", "fold", "dimensional", "space", "plane", "axis", "axes", "based", "indexed", "like", "summing", "inner", "inners", "polytope", "polytopes", "join", "meet", "instances")
                ):
                    acc = acc[:-1] + nxt
                    continue
        acc = f"{acc} {nxt}"
    while True:
        merged = re.sub(
            r"\\textit\{([^{}]*)\}\s+\\textit\{([^{}]*)\}",
            r"\\textit{\1 \2}",
            acc,
        )
        if merged == acc:
            break
        acc = merged
    return acc


def _split_disjoint_lines(
    lines: Sequence[_TextLineInfo],
) -> list[tuple[_TextLineInfo, ...]]:
    """Split a mutool `<block>` when it merges horizontally or vertically disjoint line groups."""
    if len(lines) <= 1:
        return [tuple(lines)]
    n = len(lines)
    dsu = _UnionFind(n)
    for i in range(n):
        a = lines[i].bbox
        for j in range(i + 1, n):
            b = lines[j].bbox
            dx = max(0.0, b.x0 - a.x1, a.x0 - b.x1)
            dy = max(0.0, b.y0 - a.y1, a.y0 - b.y1)
            y_ov = min(a.y1, b.y1) - max(a.y0, b.y0)
            min_h = max(1.0, min(a.height, b.height))
            max_h = max(6.0, a.height, b.height)
            if y_ov >= 0.50 * min_h:
                # Same horizontal line: merge only if small horizontal gap (e.g. "(a)" + text)
                if dx <= 14.0:
                    dsu.union(i, j)
            elif dy <= 1.45 * max_h and dx <= 16.0:
                dsu.union(i, j)

    groups: dict[int, list[_TextLineInfo]] = defaultdict(list)
    for idx, li in enumerate(lines):
        groups[dsu.find(idx)].append(li)

    result: list[tuple[_TextLineInfo, ...]] = []
    for grp in groups.values():
        ordered_grp = tuple(
            sorted(grp, key=lambda li: (round(li.bbox.center[1] / 3.5), li.bbox.x0))
        )
        result.append(ordered_grp)
    result.sort(key=lambda g: (g[0].bbox.y0, g[0].bbox.x0))
    return result


def _parse_stext_page(
    page_el: ET._Element,
) -> tuple[float, float, list[_TextBlockInfo], tuple[str, ...]]:
    page_w = float(page_el.attrib["width"])
    page_h = float(page_el.attrib["height"])
    blocks: list[_TextBlockInfo] = []
    fonts: set[str] = set()

    for block_el in page_el.xpath("./block"):
        line_infos: list[_TextLineInfo] = []
        for line_el in block_el.xpath("./line"):
            text, hint, first_bold, base_size = _reconstruct_line_spans(line_el, fonts)
            if not text:
                continue
            line_bbox = _parse_bbox_attr(line_el.attrib["bbox"])
            rot = _line_rotation_deg(line_el.attrib.get("dir", "1 0"))
            line_infos.append(
                _TextLineInfo(line_bbox, text, rot, first_bold, base_size, hint)
            )

        if not line_infos:
            continue
        for sub_lines in _split_disjoint_lines(line_infos):
            sub_bbox = sub_lines[0].bbox
            for li in sub_lines[1:]:
                sub_bbox = sub_bbox.union(li.bbox)
            joined = _dehyphenate_join([li.text for li in sub_lines])
            joined_hint = _dehyphenate_join([li.latex_hint or li.text for li in sub_lines])
            first = sub_lines[0]
            is_cap = _is_caption_line(joined, first.is_bold_start)
            max_fsize = max((li.font_size for li in sub_lines), default=first.font_size)
            blocks.append(
                _TextBlockInfo(
                    bbox=sub_bbox,
                    text=joined,
                    lines=sub_lines,
                    rotation_deg=first.rotation_deg,
                    is_caption=is_cap,
                    is_bold_start=first.is_bold_start,
                    font_size=max_fsize,
                    latex_hint=joined_hint,
                )
            )
    return page_w, page_h, blocks, tuple(sorted(fonts))


def _extract_path_points(path_el: ET._Element) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for child in path_el:
        if child.tag in ("moveto", "lineto"):
            pts.append((float(child.attrib["x"]), float(child.attrib["y"])))
        elif child.tag == "curveto":
            for k in ("1", "2", "3"):
                pts.append(
                    (float(child.attrib[f"x{k}"]), float(child.attrib[f"y{k}"]))
                )
    return pts


def _is_orthogonal_hairline(path_el: ET._Element, bbox: BBox) -> bool:
    if path_el.tag != "stroke_path":
        return False
    if any(ch.tag == "curveto" for ch in path_el):
        return False
    return bbox.width < 1.0 or bbox.height < 1.0


def _parse_trace_primitives(
    trace_page_el: ET._Element, page_w: float, page_h: float
) -> list[_TracePrimitive]:
    primitives: list[_TracePrimitive] = []
    for el in trace_page_el.iter():
        if el.tag == "fill_image":
            bx = _transform_points(
                [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)],
                el.attrib["transform"],
            )
            if bx is None:
                continue
            rw = int(float(el.attrib.get("width", "0")))
            rh = int(float(el.attrib.get("height", "0")))
            primitives.append(_TracePrimitive(bx, True, rw, rh, False))
        elif el.tag in ("fill_path", "stroke_path"):
            pts = _extract_path_points(el)
            if not pts:
                continue
            bx = _transform_points(pts, el.attrib["transform"])
            if bx is None:
                continue
            if bx.width > 0.90 * page_w and bx.height > 0.90 * page_h:
                continue
            if bx.height < 2.0 and (bx.y1 <= 0.10 * page_h or bx.y0 >= 0.88 * page_h):
                continue
            if bx.width < 2.0 and bx.y1 >= 0.88 * page_h:
                continue
            if el.tag == "fill_path" and el.attrib.get("color", "") in _WHITE_COLORS:
                continue
            primitives.append(
                _TracePrimitive(bx, False, 0, 0, _is_orthogonal_hairline(el, bx))
            )
    return primitives


def _parse_pdfimages_output(stdout: str) -> dict[int, list[tuple[int, int, int]]]:
    """Return mapping `page -> [(index, width_px, height_px), ...]` for image objects."""
    by_page: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) < 5 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        if parts[2] != "image":
            continue
        page_num = int(parts[0])
        img_idx = int(parts[1])
        width_px = int(parts[3])
        height_px = int(parts[4])
        by_page[page_num].append((img_idx, width_px, height_px))
    return by_page


def _nearest_caption_below(
    cluster_bbox: BBox, captions: Sequence[_TextBlockInfo]
) -> str:
    best_dist = float("inf")
    best_text = ""
    for cap in captions:
        gap = cap.bbox.y0 - cluster_bbox.y1
        if -8.0 <= gap <= 220.0 and gap < best_dist:
            best_dist = gap
            best_text = cap.text
    return best_text


def _build_figure_spec(
    page_num: int,
    fig_idx_on_page: int,
    page_w: float,
    page_h: float,
    cluster_bbox: BBox,
    cluster_prims: Sequence[_TracePrimitive],
    page_blocks: Sequence[_TextBlockInfo],
    captions: Sequence[_TextBlockInfo],
    running_chrome: set[str],
    page_images: list[tuple[int, int, int]],
) -> tuple[FigureSpec | None, set[int]]:
    if min(cluster_bbox.width, cluster_bbox.height) < 12.0:
        return None, set()
    caption = _nearest_caption_below(cluster_bbox, captions)
    if cluster_bbox.width < 42.0 and cluster_bbox.height < 42.0 and not caption:
        return None, set()
    if all(p.is_ortho_hairline for p in cluster_prims) and not caption:
        return None, set()

    expanded = cluster_bbox
    absorbed_indices: set[int] = set()
    callouts: list[CalloutAnchor] = []
    drop_boxes_top: list[BBox] = []

    changed = True
    while changed:
        changed = False
        for blk_idx, blk in enumerate(page_blocks):
            if blk_idx in absorbed_indices or blk.is_caption:
                continue
            if _in_chrome_band(blk.bbox, page_h, 0.085, 0.88):
                continue
            # Only absorb diagram labels/short callouts/side matrices, never body paragraphs or headings.
            if blk.bbox.width >= 0.60 * page_w:
                continue
            if _LIST_ITEM_RE.match(blk.text) or _THEOREM_RE.match(blk.text):
                continue
            if blk.is_bold_start and _SECTION_NUM_RE.match(blk.text):
                continue
            if blk.bbox.distance_to(expanded) <= 14.0:
                expanded = expanded.union(blk.bbox)
                absorbed_indices.add(blk_idx)
                changed = True

    for blk_idx in sorted(absorbed_indices):
        blk = page_blocks[blk_idx]
        if is_prose_callout(blk.text):
            callouts.append(
                CalloutAnchor(
                    text=blk.text,
                    bbox_top=blk.bbox,
                    rotation_deg=blk.rotation_deg,
                    is_prose=True,
                    latex_hint=blk.latex_hint,
                )
            )
            for li in blk.lines:
                drop_boxes_top.append(li.bbox.expand(1.0))

    large_rasters = [
        p
        for p in cluster_prims
        if p.is_raster and max(p.raster_w, p.raster_h) >= 120
    ]
    vector_prims = [p for p in cluster_prims if not p.is_raster]
    raster_area = sum(p.bbox.area for p in large_rasters)
    raster_dominant = (
        bool(large_rasters)
        and expanded.area > 0.0
        and (raster_area / expanded.area) >= 0.70
        and len(vector_prims) <= 4
    )

    raster_index: int | None = None
    if large_rasters and page_images:
        target = large_rasters[0]
        for list_pos, (idx, w_px, h_px) in enumerate(page_images):
            if w_px == target.raster_w and h_px == target.raster_h:
                raster_index = idx
                page_images.pop(list_pos)
                break
        if raster_index is None:
            raster_index = page_images[0][0]

    kind: FigureKind
    if raster_dominant and not callouts:
        kind = "RASTER_OVERLAY"
    elif callouts:
        kind = "VECTOR_TEXT_OVERLAY"
    else:
        kind = "VECTOR_CLEAN"

    fig_id = f"p{page_num:02d}_fig{fig_idx_on_page}"
    spec = FigureSpec(
        fig_id=fig_id,
        page=page_num,
        kind=kind,
        bbox_pdf=expanded.to_pdf_bottom_up(page_h),
        drop_boxes_top=tuple(drop_boxes_top),
        raster_index=raster_index,
        caption=caption,
        callouts=tuple(callouts),
    )
    return spec, absorbed_indices


def inspect_pdf(pdf_path: Path, out_dir: Path) -> DocumentManifest:
    """Inspect a PDF in a single pass, emit `manifest.json` + `contact_sheet.png`."""
    pdf_path = Path(pdf_path)
    out_dir = Path(out_dir)
    if not pdf_path.is_file():
        raise PdfInspectionError(f"PDF file not found: {pdf_path}")
    out_dir.mkdir(parents=True, exist_ok=True)

    stext_res = run_checked(
        ["mutool", "draw", "-F", "stext", "-o", "-", str(pdf_path)],
        err_cls=PdfInspectionError,
    )
    trace_res = run_checked(
        ["mutool", "trace", str(pdf_path)],
        err_cls=PdfInspectionError,
    )
    img_res = run_checked(
        ["pdfimages", "-list", str(pdf_path)],
        err_cls=PdfInspectionError,
    )

    try:
        stext_root = ET.fromstring(stext_res.stdout.encode("utf-8"))
        trace_root = ET.fromstring(trace_res.stdout.encode("utf-8"))
    except ET.XMLSyntaxError as exc:
        raise PdfInspectionError(f"Malformed mutool XML output: {exc}") from exc

    stext_pages = stext_root.xpath("./page")
    trace_pages = trace_root.xpath("./page")
    if not stext_pages or len(stext_pages) != len(trace_pages):
        raise PdfInspectionError(
            f"Invalid page count from mutool (stext={len(stext_pages)}, trace={len(trace_pages)})"
        )

    parsed_pages = [_parse_stext_page(sp) for sp in stext_pages]
    chrome_input = [
        (ph, [(li.bbox, li.text) for blk in blks for li in blk.lines])
        for _, ph, blks, _ in parsed_pages
    ]
    running_chrome = detect_running_chrome(chrome_input)
    images_by_page = _parse_pdfimages_output(img_res.stdout)

    doc_font_sizes = [
        blk.font_size
        for _, _, blks, _ in parsed_pages
        for blk in blks
        if blk.font_size > 0.0
    ]
    body_font_size = float(median(doc_font_sizes)) if doc_font_sizes else 10.0

    figures: list[FigureSpec] = []
    page_reports: list[PageReport] = []

    for page_num, ((pw, ph, blocks, fonts), tp) in enumerate(
        zip(parsed_pages, trace_pages), start=1
    ):
        raw_primitives = _parse_trace_primitives(tp, pw, ph)
        primitives = [
            prim
            for prim in raw_primitives
            if not (
                prim.bbox.height <= 3.0
                and prim.bbox.width >= 0.55 * pw
                and (prim.bbox.y1 <= 0.12 * ph or prim.bbox.y0 >= 0.88 * ph)
            )
        ]
        clusters = cluster_graphic_bboxes([p.bbox for p in primitives], threshold=14.0)
        captions = [blk for blk in blocks if blk.is_caption]
        page_imgs = list(images_by_page.get(page_num, []))

        page_fig_ids: list[str] = []
        absorbed_all: set[int] = set()
        fig_counter = 0

        for cl in clusters:
            cl_prims = [p for p in primitives if cl.contains_point(*p.bbox.center, margin=1.0)]
            spec, absorbed = _build_figure_spec(
                page_num=page_num,
                fig_idx_on_page=fig_counter + 1,
                page_w=pw,
                page_h=ph,
                cluster_bbox=cl,
                cluster_prims=cl_prims,
                page_blocks=blocks,
                captions=captions,
                running_chrome=running_chrome,
                page_images=page_imgs,
            )
            if spec is not None:
                fig_counter += 1
                figures.append(spec)
                page_fig_ids.append(spec.fig_id)
                absorbed_all.update(absorbed)

        remaining: list[tuple[_TextBlockInfo, str, str]] = []
        for idx, blk in enumerate(blocks):
            if idx in absorbed_all:
                continue
            kept_lines = [
                li
                for li in blk.lines
                if not (
                    _in_chrome_band(li.bbox, ph, 0.085, 0.88)
                    and (body_font_size <= 0.0 or li.font_size <= 1.15 * body_font_size)
                    and _normalize_chrome_text(li.text) in running_chrome
                )
            ]
            if kept_lines:
                raw_joined = _dehyphenate_join([li.text for li in kept_lines])
                hint_joined = _dehyphenate_join(
                    [li.latex_hint or normalize_math_text(li.text) for li in kept_lines]
                )
                remaining.append((blk, raw_joined, hint_joined))

        ordered = sort_blocks_reading_order(
            remaining, pw, ph, bbox_of=lambda triple: triple[0].bbox
        )
        body_blocks: list[str] = []
        semantic_blocks: list[SemanticBlock] = []
        for blk, raw_txt, hint_txt in ordered:
            body_blocks.append(raw_txt)
            kind, env_name = classify_semantic_block(
                raw_txt,
                blk.bbox,
                blk.font_size,
                body_font_size,
                blk.is_bold_start,
                blk.is_caption,
                pw,
                ph,
            )
            semantic_blocks.append(
                SemanticBlock(
                    kind=kind,
                    text=raw_txt,
                    latex_hint=hint_txt,
                    bbox_top=blk.bbox,
                    font_size=blk.font_size,
                    is_bold=blk.is_bold_start,
                    env_name=env_name,
                )
            )

        page_reports.append(
            PageReport(
                page=page_num,
                width=pw,
                height=ph,
                body_blocks=tuple(body_blocks),
                figure_ids=tuple(page_fig_ids),
                fonts=fonts,
                semantic_blocks=tuple(semantic_blocks),
            )
        )

    manifest = DocumentManifest(
        source_pdf=str(pdf_path),
        page_count=len(page_reports),
        running_chrome=tuple(sorted(running_chrome)),
        figures=tuple(figures),
        pages=tuple(page_reports),
    )
    (out_dir / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")

    fig_pages = sorted({f.page for f in figures})
    render_pdf_contact_sheet(
        pdf_path,
        fig_pages,
        out_dir / "contact_sheet.png",
        dpi=96,
        err_cls=PdfInspectionError,
    )
    return manifest


def main() -> None:
    """CLI entrypoint for single-pass PDF inspection."""
    parser = argparse.ArgumentParser(
        description="Inspect an academic PDF and emit manifest.json + contact_sheet.png."
    )
    parser.add_argument("pdf", type=Path, help="Input PDF path")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("."),
        help="Directory for manifest.json and contact_sheet.png",
    )
    args = parser.parse_args()
    manifest = inspect_pdf(args.pdf, args.out_dir)
    print(
        f"Inspected {manifest.page_count} pages; detected {len(manifest.figures)} figures "
        f"on pages {sorted({f.page for f in manifest.figures})}."
    )


if __name__ == "__main__":
    main()
