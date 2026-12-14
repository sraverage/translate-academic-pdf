"""Deterministic LaTeX skeleton generator producing compile-ready draft.tex files."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Mapping

from scripts.models import (
    BBox,
    CroppedFigureResult,
    DocumentManifest,
    FigureSpec,
    RasterRegionProposal,
    SemanticBlock,
)

_TEXT_CMD_RE = re.compile(r"\\(?:textit|textbf|textsuperscript)\{[^{}]*\}")
_MATH_TOKEN_RE = re.compile(
    r"(?:"
    r"\\nicefrac\{[^{}]*\}\{[^{}]*\}"
    r"|\\pchoice\{[^{}]*\}"
    r"|\\(?:mathcal|mathbb|state|bm|mat)\{[^{}]*\}"
    r"|\\(?:Dist|srefines|refines|chantype|triangleright|blacktriangleright|blacktriangledown|"
    r"bowtie|Delta|Gamma|Theta|Lambda|Xi|Pi|Sigma|Phi|Psi|Omega|"
    r"alpha|beta|gamma|delta|varepsilon|epsilon|zeta|eta|theta|iota|kappa|lambda|mu|nu|xi|"
    r"pi|rho|sigma|tau|upsilon|varphi|phi|chi|psi|omega|ell|"
    r"oplus|sqcap|sqcup|ge|le|neq|approx|sim|equiv|propto|pm|times|cdot|"
    r"to|leftarrow|Rightarrow|Leftrightarrow|mapsto|in|notin|forall|exists|emptyset|"
    r"cup|cap|subseteq|subset|subsetneq|supseteq|supset|sum|prod|int|partial|nabla|"
    r"land|lor|neg|infty)(?![A-Za-z])"
    r"|[A-Za-z0-9](?:[ \t]*_\{[^{}]*\}|[ \t]*\^\{[^{}]*\})+"
    r"|(?<!\\)(?:_\{[^{}]*\}|\^\{[^{}]*\})+"
    r")(?:[ \t]*'+|[ \t]*_\{[^{}]*\}|[ \t]*\^\{[^{}]*\})*"
)
_LATEX_SAFE_ESCAPES = {
    "\\%": "\x00PCT\x00",
    "\\&": "\x00AMP\x00",
    "\\#": "\x00HASH\x00",
    "\\S": "\x00SEC\x00",
    "\\qifqed": "\x00QED\x00",
}
_THM_HEAD_RE = re.compile(
    r"^\s*(?:Definition|Defini[çc][ãa]o|Theorem|Teorema|Lemma|Lema|"
    r"Corollary|Corol[áa]rio|Proposition|Proposi[çc][ãa]o|Example|Exemplo|"
    r"Exercise|Exerc[íi]cio|Remark|Observa[çc][ãa]o)\s+\d+(?:\.\d+)*\s*(?:\(([^)]+)\))?\s*(.*)$",
    re.IGNORECASE,
)
_EXTRA_UNICODE_POST = {
    "\u2022": " ",
    "\u25cf": " ",
    "\u00a9": "(c)",
    "\u00b5": "$\\mu$",
    "\u211d": "$\\mathbb{R}$",
    "\u2115": "$\\mathbb{N}$",
    "\u2124": "$\\mathbb{Z}$",
    "\u017b": " ",
}


def _sanitize_scaffold_text(text: str, allow_qed: bool = True) -> str:
    """Escape raw TeX hazards and wrap extracted math commands so draft.tex compiles safely."""
    out = text
    saved_text_cmds: list[str] = []
    saved_math: list[str] = []

    def _stash_text_cmd(match: re.Match[str]) -> str:
        idx = len(saved_text_cmds)
        saved_text_cmds.append(match.group(0))
        return f"\x00T{idx}\x00"

    def _stash_math(match: re.Match[str]) -> str:
        idx = len(saved_math)
        saved_math.append(f"${match.group(0)}$")
        return f"\x00M{idx}\x00"

    out = _TEXT_CMD_RE.sub(_stash_text_cmd, out)
    out = _MATH_TOKEN_RE.sub(_stash_math, out)
    for tok, marker in _LATEX_SAFE_ESCAPES.items():
        out = out.replace(tok, marker)

    out = out.replace("\\", "\\textbackslash{}")
    for ch, esc in (
        ("{", "\\{"),
        ("}", "\\}"),
        ("$", "\\$"),
        ("_", "\\_"),
        ("^", "\\textasciicircum{}"),
        ("~", "\\textasciitilde{}"),
        ("%", "\\%"),
        ("&", "\\&"),
        ("#", "\\#"),
    ):
        out = out.replace(ch, esc)

    for k, rep in _EXTRA_UNICODE_POST.items():
        out = out.replace(k, rep)

    # Drop any residual non-Latin1 glyphs unsupported by [utf8]{inputenc} in pdflatex.
    out = "".join(
        ch if ord(ch) <= 255 or ch == "\x00" else " " for ch in out
    )

    for tok, marker in _LATEX_SAFE_ESCAPES.items():
        if tok == "\\qifqed" and not allow_qed:
            out = out.replace(marker, "")
        else:
            out = out.replace(marker, tok)
    for idx, wrapped in enumerate(saved_math):
        out = out.replace(f"\x00M{idx}\x00", wrapped)
    for idx, tcmd in enumerate(saved_text_cmds):
        out = out.replace(f"\x00T{idx}\x00", tcmd)
    # Coalesce directly adjacent stashed math tokens ($A$$B$ -> $A B$) while keeping even '$' count.
    out = re.sub(r"\$\$", " ", out)
    return re.sub(r"[ \t]+", " ", out).strip()


def _render_figure_block(
    fig: FigureSpec,
    vectors_by_id: Mapping[str, CroppedFigureResult],
    raster_files_by_id: Mapping[str, tuple[Path, RasterRegionProposal | None]],
) -> list[str]:
    lines: list[str] = [
        f"% Figura {fig.fig_id} (página {fig.page}, tipo={fig.kind})",
        "\\begin{figure}[htbp]",
        "\\centering",
    ]
    nodes: list[str] = []
    asset_name: str | None = None

    if fig.fig_id in vectors_by_id:
        vec = vectors_by_id[fig.fig_id]
        asset_name = Path(vec.output_pdf).name
        for co in vec.reprojected_callouts:
            if co.x_norm is None or co.y_norm is None:
                continue
            opts = ["callout"]
            if abs(co.rotation_deg) >= 0.5:
                opts.append(f"rotate={co.rotation_deg:.1f}")
            if co.w_norm is not None and (len(co.text) > 26 or co.w_norm >= 0.24):
                tw_cm = max(2.2, min(6.5, co.w_norm * 10.5))
                opts.append(f"text width={tw_cm:.1f}cm")
            opt_str = ", ".join(opts)
            safe_txt = _sanitize_scaffold_text(co.latex_hint or co.text, allow_qed=False)
            nodes.append(
                f"  \\node[{opt_str}] at ({co.x_norm:.3f}, {co.y_norm:.3f}) {{TODO: {safe_txt}}};"
            )
    elif fig.fig_id in raster_files_by_id:
        r_path, prop = raster_files_by_id[fig.fig_id]
        asset_name = r_path.name
        if prop is not None:
            w_px, h_px = prop.image_size
            for bx in prop.boxes:
                x0, y0, x1, y1 = bx.search_window
                xn = ((x0 + x1) * 0.5) / w_px
                yn = 1.0 - (((y0 + y1) * 0.5) / h_px)
                safe_lbl = _sanitize_scaffold_text(bx.label, allow_qed=False)
                nodes.append(
                    f"  \\node[callout, fill=white, inner sep=1pt] at ({xn:.3f}, {yn:.3f}) {{TODO: {safe_lbl}}};"
                )
            for poly in prop.polygons:
                xs = [pt[0] for pt in poly.points]
                ys = [pt[1] for pt in poly.points]
                xn = ((min(xs) + max(xs)) * 0.5) / w_px
                yn = 1.0 - (((min(ys) + max(ys)) * 0.5) / h_px)
                safe_lbl = _sanitize_scaffold_text(poly.label, allow_qed=False)
                nodes.append(
                    f"  \\node[callout] at ({xn:.3f}, {yn:.3f}) {{TODO: {safe_lbl}}};"
                )

    if asset_name is not None:
        lines.append(f"\\begin{{annotatedfig}}[0.68\\textwidth]{{{asset_name}}}")
        lines.extend(nodes)
        lines.append("\\end{annotatedfig}")

    cap_raw = fig.caption if fig.caption else fig.fig_id
    safe_cap = _sanitize_scaffold_text(cap_raw, allow_qed=False)
    lines.append(f"\\caption{{TODO: {safe_cap}}}\\label{{fig:{fig.fig_id}}}")
    lines.append("\\end{figure}")
    return lines


def generate_tex_scaffold(
    manifest: DocumentManifest,
    vectors_by_id: Mapping[str, CroppedFigureResult],
    raster_files_by_id: Mapping[str, tuple[Path, RasterRegionProposal | None]],
    out_tex_path: Path,
    graphics_dir: Path | None = None,
) -> Path:
    """Emit a compile-ready PT-BR LaTeX draft skeleton wired with all extracted figures."""
    out_tex_path = Path(out_tex_path)
    out_tex_path.parent.mkdir(parents=True, exist_ok=True)

    title_candidates = [
        sb.text
        for pg in manifest.pages
        for sb in pg.semantic_blocks
        if sb.kind in ("TITLE", "SECTION")
    ]
    running_title = _sanitize_scaffold_text(
        title_candidates[0] if title_candidates else Path(manifest.source_pdf).stem,
        allow_qed=False,
    )[:55]

    lines: list[str] = [
        "\\documentclass[11pt,a4paper]{article}",
        "\\input{preamble_academic.tex}",
        f"\\renewcommand{{\\academicrunningtitle}}{{{running_title}}}",
    ]
    if graphics_dir is not None:
        gpath = str(Path(graphics_dir).resolve()).rstrip("/") + "/"
        lines.append(f"\\graphicspath{{{{{gpath}}}}}")
    lines.extend(["", "\\begin{document}", "\\thispagestyle{plain}", ""])

    figs_by_page: dict[int, list[FigureSpec]] = {}
    for fig in manifest.figures:
        figs_by_page.setdefault(fig.page, []).append(fig)

    block_counter = 0
    for pg in manifest.pages:
        lines.append(f"% --- Página {pg.page} ---")
        page_figs = list(figs_by_page.get(pg.page, ()))
        emitted_figs: set[str] = set()
        in_itemize = False

        def _close_itemize() -> None:
            nonlocal in_itemize
            if in_itemize:
                lines.append("\\end{itemize}")
                in_itemize = False

        blocks: tuple[SemanticBlock, ...] = pg.semantic_blocks
        if not blocks and pg.body_blocks:
            from scripts.pdf_inspect import normalize_math_text

            blocks = tuple(
                SemanticBlock(
                    kind="BODY",
                    text=txt,
                    latex_hint=normalize_math_text(txt),
                    bbox_top=BBox(0.0, 0.0, 1.0, 1.0),
                    font_size=10.0,
                    is_bold=False,
                )
                for txt in pg.body_blocks
            )

        for sb in blocks:
            block_counter += 1
            if sb.kind == "LIST_ITEM":
                if not in_itemize:
                    lines.append("\\begin{itemize}")
                    in_itemize = True
                item_body = re.sub(r"^\s*(?:\d+\.|[•●\-–]|\([a-z0-9]+\))\s+", "", sb.latex_hint)
                lines.append(f"  \\item {_sanitize_scaffold_text(item_body)}")
                continue

            _close_itemize()
            if sb.kind == "TITLE":
                safe = _sanitize_scaffold_text(sb.latex_hint, allow_qed=False)
                lines.append(f"\\begin{{flushleft}}{{\\sffamily\\bfseries\\huge {safe}}}\\end{{flushleft}}\\vspace{{0.8em}}")
            elif sb.kind == "SECTION":
                safe = _sanitize_scaffold_text(sb.latex_hint, allow_qed=False)
                lines.append(f"\\FloatBarrier\n\\section{{{safe}}}\\label{{sec:b{block_counter}}}")
            elif sb.kind == "SUBSECTION":
                safe = _sanitize_scaffold_text(sb.latex_hint, allow_qed=False)
                lines.append(f"\\subsection{{{safe}}}\\label{{sec:b{block_counter}}}")
            elif sb.kind == "THEOREM":
                env = sb.env_name or "definition"
                match = _THM_HEAD_RE.match(sb.latex_hint)
                opt_title = match.group(1) if match and match.group(1) else ""
                body_part = match.group(2) if match else sb.latex_hint
                clean_opt = _sanitize_scaffold_text(opt_title, allow_qed=False).replace("[", "(").replace("]", ")")
                opt = f"[{{{clean_opt}}}]" if clean_opt else ""
                lines.append(f"\\begin{{{env}}}{opt}")
                if body_part.strip():
                    lines.append(_sanitize_scaffold_text(body_part))
                lines.append(f"\\end{{{env}}}")
            elif sb.kind == "FOOTNOTE":
                safe = _sanitize_scaffold_text(sb.latex_hint, allow_qed=False)
                if safe:
                    lines.append(f"% Nota de rodapé original: \\footnote{{{safe}}}")
            elif sb.kind == "CAPTION":
                # Emit paired figure right after its caption marker when possible.
                matched_fig = next(
                    (
                        f
                        for f in page_figs
                        if f.fig_id not in emitted_figs and f.caption and f.caption[:20] in sb.text
                    ),
                    None,
                )
                if matched_fig is not None:
                    emitted_figs.add(matched_fig.fig_id)
                    lines.extend(_render_figure_block(matched_fig, vectors_by_id, raster_files_by_id))
            else:
                safe = _sanitize_scaffold_text(sb.latex_hint)
                if safe:
                    lines.append(safe)
                    lines.append("")

        _close_itemize()
        for fig in page_figs:
            if fig.fig_id not in emitted_figs:
                emitted_figs.add(fig.fig_id)
                lines.extend(_render_figure_block(fig, vectors_by_id, raster_files_by_id))
        if len(page_figs) >= 2:
            lines.append("\\FloatBarrier")
        lines.append("")

    lines.append("\\end{document}")
    out_tex_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_tex_path
