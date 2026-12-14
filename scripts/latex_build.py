"""Two-pass pdflatex compiler with strict .log auditing and QA contact-sheet rendering."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import unicodedata

from pypdf import PdfReader, PdfWriter

from scripts.models import (
    DocumentManifest,
    LatexBuildError,
    render_pdf_contact_sheet,
    run_checked,
)

_RESOURCES_DIR = Path(__file__).resolve().parent.parent / "resources"
_UNDEF_REF_RE = re.compile(
    r"LaTeX Warning:\s+Reference\s+`([^']+)'\s+on page\s+\S+\s+undefined"
)
_UNDEF_CITE_RE = re.compile(
    r"LaTeX Warning:\s+Citation\s+`([^']+)'\s+on page\s+\S+\s+undefined"
)
_OVERFULL_HBOX_RE = re.compile(r"Overfull \\hbox \(([0-9]+(?:\.[0-9]+)?)pt too wide\)")
_PAGES_WRITTEN_RE = re.compile(r"Output written on .+?\((\d+)\s+pages?,")
_COMMENT_STRIP_RE = re.compile(r"^((?:[^%\\]|\\.)*)(?:%.*)?$")
_GRAPHICS_INCL_RE = re.compile(
    r"(?:\\begin\{annotatedfig\}(?:\[[^\]]*\])?\{([^}]+)\}|\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\})"
)
_CAPTION_CONTENT_RE = re.compile(r"\\caption\{([^}]*)\}")
_ENGLISH_CAPTION_RE = re.compile(r"^\s*(?:Figure|Table)\s+\d+", re.IGNORECASE)
_SECTION_CMD_RE = re.compile(r"\\(?:sub)?section\*?\{")
_THEOREM_ENV_RE = re.compile(
    r"\\begin\{(?:definition|theorem|lemma|corollary|proposition|example|exercise|remark)\}"
)


@dataclass(frozen=True)
class LatexLogAudit:
    """Structured diagnostic summary parsed from a pdflatex log file."""

    error_count: int
    undefined_refs: tuple[str, ...]
    undefined_cites: tuple[str, ...]
    font_warnings: tuple[str, ...]
    max_overfull_hbox_pt: float
    overfull_lines: tuple[str, ...]
    page_count: int


@dataclass(frozen=True)
class LatexBuildResult:
    """Result artifacts and audit summary from a two-pass LaTeX build."""

    pdf_path: Path
    page_pngs: tuple[Path, ...]
    contact_sheet: Path
    audit: LatexLogAudit


def audit_latex_log(log_text: str) -> LatexLogAudit:
    """Parse pdflatex log output for errors, undefined refs/cites, fonts, and overfull boxes."""
    lines = log_text.splitlines()
    errors = sum(1 for line in lines if line.startswith("!"))
    undef_refs = _UNDEF_REF_RE.findall(log_text)
    undef_cites = _UNDEF_CITE_RE.findall(log_text)
    font_warns = tuple(
        line.strip() for line in lines if line.startswith("LaTeX Font Warning:")
    )

    overfull_vals: list[float] = []
    overfull_lines: list[str] = []
    for line in lines:
        match = _OVERFULL_HBOX_RE.search(line)
        if match:
            overfull_vals.append(float(match.group(1)))
            overfull_lines.append(line.strip())

    page_match = _PAGES_WRITTEN_RE.search(log_text)
    page_count = int(page_match.group(1)) if page_match else 0

    return LatexLogAudit(
        error_count=errors,
        undefined_refs=tuple(undef_refs),
        undefined_cites=tuple(undef_cites),
        font_warnings=font_warns,
        max_overfull_hbox_pt=max(overfull_vals, default=0.0),
        overfull_lines=tuple(overfull_lines),
        page_count=page_count,
    )


def _enforce_audit_policy(
    audit: LatexLogAudit, overfull_threshold_pt: float, strict: bool
) -> None:
    if audit.error_count > 0:
        raise LatexBuildError(f"pdflatex reported {audit.error_count} fatal error(s).")
    if audit.page_count <= 0:
        raise LatexBuildError("pdflatex produced 0 output pages.")
    if not strict:
        return
    if audit.undefined_refs:
        raise LatexBuildError(
            f"Undefined LaTeX references: {', '.join(audit.undefined_refs)}"
        )
    if audit.undefined_cites:
        raise LatexBuildError(
            f"Undefined LaTeX citations: {', '.join(audit.undefined_cites)}"
        )
    if audit.font_warnings:
        raise LatexBuildError(
            f"LaTeX font warnings encountered: {audit.font_warnings[0]}"
        )
    if audit.max_overfull_hbox_pt > overfull_threshold_pt:
        raise LatexBuildError(
            f"Overfull \\hbox {audit.max_overfull_hbox_pt:.2f}pt exceeds "
            f"threshold {overfull_threshold_pt:.2f}pt."
        )


def verify_translation_parity(
    tex_text: str, manifest: DocumentManifest
) -> list[str]:
    """Check source-to-translation completeness, clean encoding, and figure parity."""
    clean_lines: list[str] = []
    for line in tex_text.splitlines():
        match = _COMMENT_STRIP_RE.match(line)
        clean_lines.append(match.group(1) if match else line)
    clean_tex = "\n".join(clean_lines)

    issues: list[str] = []
    if re.search(r"\bTODO:", clean_tex):
        issues.append("Residual TODO: placeholder(s) remaining in LaTeX source.")
    if re.search(r"[\ue000-\uf8ff\ufffd]", clean_tex):
        issues.append("Corrupt replacement or PUA glyph character found in LaTeX source.")

    dollar_only = clean_tex.replace("\\$", "").replace("$$", "")
    if dollar_only.count("$") % 2 != 0:
        issues.append("Unbalanced inline math delimiter '$' in translated LaTeX.")

    for cap in _CAPTION_CONTENT_RE.findall(clean_tex):
        if _ENGLISH_CAPTION_RE.match(cap):
            issues.append(f"English caption prefix leaked into \\caption: {cap!r}")

    fig_hits = _GRAPHICS_INCL_RE.findall(clean_tex)
    unique_assets = {a or b for a, b in fig_hits if (a or b)}
    if len(unique_assets) < len(manifest.figures):
        missing_ids = [
            fig.fig_id for fig in manifest.figures if fig.fig_id not in clean_tex
        ]
        issues.append(
            f"Missing figure inclusion(s) from manifest ({len(unique_assets)}/{len(manifest.figures)}); "
            f"unreferenced IDs: {', '.join(missing_ids)}"
        )

    manifest_sections = sum(
        1
        for pg in manifest.pages
        for sb in pg.semantic_blocks
        if sb.kind in ("SECTION", "SUBSECTION")
    )
    if manifest_sections > 0:
        tex_sections = len(_SECTION_CMD_RE.findall(clean_tex))
        if tex_sections < manifest_sections:
            issues.append(
                f"Section count shortfall: found {tex_sections}, manifest has {manifest_sections}."
            )

    manifest_theorems = sum(
        1
        for pg in manifest.pages
        for sb in pg.semantic_blocks
        if sb.kind == "THEOREM"
    )
    if manifest_theorems > 0:
        tex_theorems = len(_THEOREM_ENV_RE.findall(clean_tex))
        if tex_theorems < manifest_theorems:
            issues.append(
                f"Theorem/definition count shortfall: found {tex_theorems}, manifest has {manifest_theorems}."
            )

    return issues


def build_latex(
    tex_path: Path,
    output_pdf: Path | None = None,
    work_dir: Path | None = None,
    overfull_threshold_pt: float = 10.0,
    strict: bool = True,
    verify_manifest: Path | None = None,
) -> LatexBuildResult:
    """Compile a .tex file twice with pdflatex, verify parity/log, and render QA PNGs."""
    tex_path = Path(tex_path).resolve()
    if not tex_path.is_file():
        raise LatexBuildError(f"TeX source file not found: {tex_path}")

    if verify_manifest is not None:
        manifest_path = Path(verify_manifest).resolve()
        if not manifest_path.is_file():
            raise LatexBuildError(f"Verification manifest not found: {manifest_path}")
        manifest = DocumentManifest.from_json(manifest_path.read_text(encoding="utf-8"))
        parity_issues = verify_translation_parity(
            tex_path.read_text(encoding="utf-8", errors="replace"), manifest
        )
        if parity_issues:
            raise LatexBuildError(
                "Translation parity check failed:\n- " + "\n- ".join(parity_issues)
            )

    build_dir = (
        Path(work_dir).resolve()
        if work_dir is not None
        else (tex_path.parent / "_build").resolve()
    )
    build_dir.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    existing_texinputs = env.get("TEXINPUTS", "")
    # Empty trailing path entry preserves default system texmf search paths.
    tex_search = [str(tex_path.parent), str(_RESOURCES_DIR), existing_texinputs]
    env["TEXINPUTS"] = os.pathsep.join(tex_search)

    cmd = [
        "pdflatex",
        "-interaction=nonstopmode",
        "-halt-on-error",
        f"-output-directory={build_dir}",
        str(tex_path),
    ]
    for _pass_idx in range(2):
        run_checked(cmd, cwd=tex_path.parent, err_cls=LatexBuildError, env=env)

    log_path = build_dir / f"{tex_path.stem}.log"
    compiled_pdf = build_dir / f"{tex_path.stem}.pdf"
    if not log_path.is_file() or not compiled_pdf.is_file():
        raise LatexBuildError(
            f"Expected compiled PDF and log in {build_dir}, but files were missing."
        )

    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    audit = audit_latex_log(log_text)
    _enforce_audit_policy(audit, overfull_threshold_pt, strict)

    final_pdf = Path(output_pdf).resolve() if output_pdf is not None else compiled_pdf
    if final_pdf != compiled_pdf:
        final_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(compiled_pdf, final_pdf)

    contact_sheet = build_dir / "contact_sheet.png"
    page_pngs = render_pdf_contact_sheet(
        final_pdf,
        list(range(1, audit.page_count + 1)),
        contact_sheet,
        dpi=110,
        png_dir=build_dir / "pages",
        err_cls=LatexBuildError,
    )
    return LatexBuildResult(
        pdf_path=final_pdf,
        page_pngs=tuple(page_pngs),
        contact_sheet=contact_sheet,
        audit=audit,
    )


def _slugify_chapter_title(title: str) -> str:
    """Convert a chapter title into a safe ASCII filename slug."""
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    ascii_title = re.sub(r"^\d+\s+", "", ascii_title)
    ascii_title = ascii_title.split(":")[0].strip()
    slug = re.sub(r"[^A-Za-z0-9]+", "_", ascii_title).strip("_")
    return slug[:45] or "Capitulo"


def split_pdf_by_chapters(pdf_path: Path, out_dir: Path) -> list[tuple[Path, int, int]]:
    """Split a compiled PDF into per-chapter PDFs using its top-level outline bookmarks."""
    resolved_pdf = Path(pdf_path).resolve()
    resolved_out = Path(out_dir).resolve()
    resolved_out.mkdir(parents=True, exist_ok=True)

    reader = PdfReader(str(resolved_pdf))
    total_pages = len(reader.pages)
    if total_pages == 0:
        raise LatexBuildError(f"Cannot split empty PDF: {resolved_pdf}")

    top_items: list[tuple[int, str]] = []
    for item in reader.outline:
        if not isinstance(item, list):
            page_num = reader.get_destination_page_number(item) + 1
            top_items.append((page_num, str(item.title)))

    if not top_items:
        single_out = resolved_out / f"00_{_slugify_chapter_title(resolved_pdf.stem)}.pdf"
        shutil.copy2(resolved_pdf, single_out)
        return [(single_out, 1, total_pages)]

    chapter_one_start = next(
        (page_num for page_num, title in top_items if re.match(r"^(?:1\s+|Cap[ií]tulo\s+1\b|Introdu[çc][ãa]o|Introduction)", title.strip(), re.IGNORECASE)),
        top_items[0][0],
    )
    slices: list[tuple[int, str]] = []
    if chapter_one_start > 1:
        slices.append((1, "Pre-textuais"))
    slices.extend((page_num, title) for page_num, title in top_items if page_num >= chapter_one_start)

    outputs: list[tuple[Path, int, int]] = []
    pages_written = 0
    for index, (start_page, title) in enumerate(slices):
        end_page = slices[index + 1][0] - 1 if index + 1 < len(slices) else total_pages
        if end_page < start_page:
            continue
        out_file = resolved_out / f"{index:02d}_{_slugify_chapter_title(title)}.pdf"
        writer = PdfWriter()
        for page_num in range(start_page, end_page + 1):
            writer.add_page(reader.pages[page_num - 1])
        with out_file.open("wb") as handle:
            writer.write(handle)
        pages_written += end_page - start_page + 1
        outputs.append((out_file, start_page, end_page))

    if pages_written != total_pages:
        raise LatexBuildError(f"Chapter split page mismatch: wrote {pages_written} of {total_pages} pages.")
    return outputs


def main() -> None:
    """CLI entrypoint for strict two-pass LaTeX builds."""
    parser = argparse.ArgumentParser(
        description="Compile translated LaTeX twice, audit logs strictly, and render QA sheets."
    )
    parser.add_argument("tex", type=Path, help="Input .tex source file")
    parser.add_argument("-o", "--output", type=Path, default=None, help="Destination PDF path")
    parser.add_argument("--work-dir", type=Path, default=None, help="Build directory")
    parser.add_argument(
        "--overfull-threshold",
        type=float,
        default=10.0,
        help="Maximum allowed Overfull \\hbox in pt when --strict is enabled",
    )
    parser.add_argument(
        "--verify-manifest",
        type=Path,
        default=None,
        help="Optional manifest.json to enforce figure/section/theorem translation parity",
    )
    parser.add_argument(
        "--no-strict",
        action="store_true",
        help="Allow warnings/overfull boxes above threshold",
    )
    args = parser.parse_args()
    result = build_latex(
        args.tex,
        output_pdf=args.output,
        work_dir=args.work_dir,
        overfull_threshold_pt=args.overfull_threshold,
        strict=not args.no_strict,
        verify_manifest=args.verify_manifest,
    )
    print(
        f"Built {result.pdf_path} ({result.audit.page_count} pages, "
        f"max overfull={result.audit.max_overfull_hbox_pt:.2f}pt); "
        f"QA sheet at {result.contact_sheet}."
    )


if __name__ == "__main__":
    main()
