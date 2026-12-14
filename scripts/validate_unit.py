"""Deterministic LaTeX compilation and parity validator driven by book_plan.json."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

from scripts.tex_autofix import autofix_file

MIN_WORD_PARITY_RATIO = 0.85

_COMMENT_RE = re.compile(r"(?m)(?<!\\)%.*$")
_CITE_RE = re.compile(r"\\cite(?:\[[^\]]*\])?\{([^}]+)\}")
_SEC_RE = re.compile(r"\\(?:sub)*section\*?\{")
_CAP_RE = re.compile(r"\\caption\{([^}]*)\}")
_ENG_CAP_RE = re.compile(r"^\s*(?:Figure|Fig\.|Table)\s+\d+", re.IGNORECASE)
_UNDEF_CITE_RE = re.compile(r"LaTeX Warning:\s+Citation\s+`([^']+)'\s+on page\s+\S+\s+undefined")


def count_prose_words(tex_text: str) -> int:
    """Estimate visible translated word count excluding LaTeX control sequences."""
    stripped = _COMMENT_RE.sub("", tex_text)
    stripped = re.sub(r"\\(?:begin|end)\{[^}]+\}(?:\[[^\]]*\])?", " ", stripped)
    stripped = re.sub(r"\\(?:label|ref|eqref|cite|includegraphics)\*?(?:\[[^\]]*\])?\{[^}]*\}", " ", stripped)
    stripped = re.sub(r"\\[A-Za-z@]+\*?", " ", stripped)
    stripped = re.sub(r"[{}\[\]$\\&_^~]", " ", stripped)
    return len(re.findall(r"[A-Za-zÀ-ÿ0-9]+", stripped))


def validate_unit(work_dir: Path, unit_id: str, project_dir: Path | None = None, compile_tex: bool = True, apply_autofix: bool = True) -> list[str]:
    """Validate syntax, completeness, parity, citations, figures, and pdflatex compilation."""
    resolved_work = Path(work_dir).resolve()
    resolved_proj = Path(project_dir).resolve() if project_dir is not None else resolved_work
    plan = json.loads((resolved_work / "book_plan.json").read_text(encoding="utf-8"))
    unit_meta = next((item for item in plan["units"] if item["unit_id"] == unit_id), None)
    if unit_meta is None:
        return [f"Unit '{unit_id}' not found in book_plan.json"]

    tex_path = resolved_proj / "chapters" / f"{unit_id}.tex"
    if not tex_path.is_file():
        return [f"Missing chapter output file: {tex_path}"]

    valid_keys_path = resolved_work / "valid_cite_keys.json"
    if apply_autofix:
        autofix_file(tex_path, valid_keys_path=valid_keys_path)

    tex_text = tex_path.read_text(encoding="utf-8", errors="replace")
    if not tex_text.strip():
        return [f"Empty file: {tex_path}"]

    issues: list[str] = []
    clean_tex = _COMMENT_RE.sub("", tex_text)
    if "\\documentclass" in clean_tex or "\\begin{document}" in clean_tex or "\\end{document}" in clean_tex:
        issues.append("Unit file must be a body fragment without \\documentclass/\\begin{document}/\\end{document}.")
    if re.search(r"\bTODO:", clean_tex):
        issues.append("Residual TODO: placeholder found.")
    if re.search(r"[\ue000-\uf8ff\ufffd]", clean_tex):
        issues.append("Corrupt PUA or replacement character found.")

    dollars_only = clean_tex.replace("\\$", "").replace("$$", "")
    if dollars_only.count("$") % 2 != 0:
        issues.append("Unbalanced inline math delimiter '$'.")

    for cap_text in _CAP_RE.findall(clean_tex):
        if _ENG_CAP_RE.match(cap_text):
            issues.append(f"English figure prefix leaked into \\caption: {cap_text!r}")

    has_chapter = bool(unit_meta["has_chapter"])
    if plan["mode"] == "book":
        if has_chapter and "\\chapter{" not in clean_tex:
            issues.append(f"Unit {unit_id} must start with \\chapter{{...}}.")
        if not has_chapter and "\\chapter{" in clean_tex:
            issues.append(f"Continuation unit {unit_id} must NOT contain \\chapter{{...}}.")

    sec_count = len(_SEC_RE.findall(clean_tex))
    min_secs = int(unit_meta["min_sections"])
    if sec_count < min_secs:
        issues.append(f"Section/subsection count too low: found {sec_count}, expected at least {min_secs}.")

    figs_manifest_path = resolved_proj / "figs" / "figures_manifest.json"
    if not figs_manifest_path.is_file():
        figs_manifest_path = resolved_work / "figs" / "figures_manifest.json"
    if figs_manifest_path.is_file():
        figs_data = json.loads(figs_manifest_path.read_text(encoding="utf-8"))
        for fig in [item for item in figs_data if item["unit_id"] == unit_id]:
            asset = str(fig.get("asset", ""))
            fig_num = int(fig["fig_num"])
            if asset:
                if asset not in clean_tex and asset.rsplit(".", 1)[0] not in clean_tex:
                    issues.append(f"Missing required figure asset {asset} (Figura {fig_num}).")
            elif f"fig:{fig_num}" not in clean_tex and f"fig{fig_num}" not in clean_tex:
                issues.append(f"Missing pure-LaTeX Figure {fig_num} (\\label{{fig:{fig_num}}}).")

    valid_keys = set(json.loads(valid_keys_path.read_text(encoding="utf-8"))) if valid_keys_path.is_file() else set()
    if valid_keys:
        bad_cites: list[str] = []
        for grp in _CITE_RE.findall(clean_tex):
            for key in grp.split(","):
                cleaned_key = key.strip()
                if cleaned_key and cleaned_key not in valid_keys:
                    bad_cites.append(cleaned_key)
        if bad_cites:
            issues.append(f"Unknown citation key(s) not in references.tex: {', '.join(sorted(set(bad_cites)))}")

    cite_meta_path = resolved_work / "work_units" / unit_id / "citations.json"
    en_words = int(json.loads(cite_meta_path.read_text(encoding="utf-8"))["source_word_count"]) if cite_meta_path.is_file() else int(unit_meta["word_count"])
    pt_words = count_prose_words(clean_tex)
    ratio = pt_words / max(1, en_words)
    if en_words >= 50 and ratio < MIN_WORD_PARITY_RATIO:
        issues.append(f"Word count ratio too low ({pt_words}/{en_words} = {ratio:.2f} < {MIN_WORD_PARITY_RATIO}); likely truncated.")

    if compile_tex:
        build_dir = resolved_work / "work_units" / unit_id / "validate_build"
        build_dir.mkdir(parents=True, exist_ok=True)
        wrapper = build_dir / f"test_{unit_id}.tex"
        ch_num = int(unit_meta["chapter_number"])
        pre_cmd = "" if has_chapter else f"\\setcounter{{chapter}}{{{ch_num}}}\n"
        refs_path = resolved_proj / "references.tex"
        if not refs_path.is_file():
            refs_path = resolved_work / "references.tex"
        refs_incl = f"\\backmatter\n\\input{{{refs_path}}}\n" if refs_path.is_file() else ""
        preamble_path = resolved_proj / "preamble_book.tex"
        figs_dir = resolved_proj / "figs"
        wrapper.write_text(
            "\\documentclass[11pt,a4paper,openany]{book}\n"
            f"\\input{{{preamble_path}}}\n"
            f"\\graphicspath{{{{{figs_dir}/}}}}\n"
            "\\begin{document}\n"
            "\\mainmatter\n"
            f"{pre_cmd}"
            f"\\input{{{tex_path}}}\n"
            f"{refs_incl}"
            "\\end{document}\n",
            encoding="utf-8",
        )
        proc = subprocess.run(
            ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", f"-output-directory={build_dir}", str(wrapper)],
            cwd=str(resolved_proj),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        log_path = build_dir / f"test_{unit_id}.log"
        log_txt = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else proc.stdout
        if proc.returncode != 0:
            err_lines = [ln for ln in log_txt.splitlines() if ln.startswith("!") or "Emergency stop" in ln or "Error" in ln]
            tail = err_lines[:5] if err_lines else log_txt.splitlines()[-15:]
            issues.append("pdflatex compile failed:\n  " + "\n  ".join(tail))
        else:
            if refs_path.is_file():
                undef_cites = sorted(set(_UNDEF_CITE_RE.findall(log_txt)))
                if undef_cites:
                    issues.append(f"pdflatex undefined citations: {', '.join(undef_cites)}")
            font_warns = [ln.strip() for ln in log_txt.splitlines() if ln.startswith("LaTeX Font Warning:")]
            if font_warns:
                issues.append(f"LaTeX font warning: {font_warns[0]}")

    return issues


def main() -> None:
    """CLI entrypoint to validate one or all planned units."""
    parser = argparse.ArgumentParser(description="Validate translated chapter unit(s) against book_plan.json.")
    parser.add_argument("--work-dir", required=True, type=Path, help="Workspace directory containing book_plan.json")
    parser.add_argument("--project-dir", type=Path, default=None, help="LaTeX project directory (defaults to --work-dir)")
    parser.add_argument("unit", help="Unit ID (e.g., ch01) or 'all'")
    parser.add_argument("--no-compile", action="store_true", help="Skip pdflatex build check")
    parser.add_argument("--no-autofix", action="store_true", help="Skip pre-validation tex_autofix")
    args = parser.parse_args()

    plan = json.loads((args.work_dir / "book_plan.json").read_text(encoding="utf-8"))
    targets = [item["unit_id"] for item in plan["units"]] if args.unit == "all" else [args.unit]
    any_fail = False
    for unit_id in targets:
        errs = validate_unit(
            args.work_dir,
            unit_id,
            project_dir=args.project_dir,
            compile_tex=not args.no_compile,
            apply_autofix=not args.no_autofix,
        )
        if errs:
            any_fail = True
            print(f"[FAIL] {unit_id}:")
            for err_msg in errs:
                print(f"  - {err_msg}")
        else:
            print(f"[PASS] {unit_id}")
    sys.exit(1 if any_fail else 0)


if __name__ == "__main__":
    main()
