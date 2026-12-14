"""Deterministic mutool-XML bibliography extractor producing hyperref-safe references.tex."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import unicodedata
import xml.etree.ElementTree as ET

from scripts.models import PdfInspectionError, run_checked

ACCENT_MAP: dict[str, dict[str, str]] = {
    "¨": {
        "a": '\\"{a}', "e": '\\"{e}', "i": '\\"{\\i}', "ı": '\\"{\\i}',
        "o": '\\"{o}', "u": '\\"{u}', "y": '\\"{y}',
        "A": '\\"{A}', "E": '\\"{E}', "I": '\\"{I}', "O": '\\"{O}', "U": '\\"{U}',
    },
    "´": {
        "a": "\\'{a}", "e": "\\'{e}", "i": "\\'{i}", "ı": "\\'{\\i}",
        "o": "\\'{o}", "u": "\\'{u}", "y": "\\'{y}", "c": "\\'{c}",
        "n": "\\'{n}", "s": "\\'{s}", "z": "\\'{z}", "l": "\\'{l}", "r": "\\'{r}",
        "A": "\\'{A}", "E": "\\'{E}", "I": "\\'{I}", "O": "\\'{O}", "U": "\\'{U}",
        "C": "\\'{C}", "S": "\\'{S}", "Z": "\\'{Z}",
    },
    "`": {
        "a": "\\`{a}", "e": "\\`{e}", "i": "\\`{i}", "ı": "\\`{\\i}",
        "o": "\\`{o}", "u": "\\`{u}",
        "A": "\\`{A}", "E": "\\`{E}", "I": "\\`{I}", "O": "\\`{O}", "U": "\\`{U}",
    },
    "ˆ": {
        "a": "\\^{a}", "e": "\\^{e}", "i": "\\^{i}", "ı": "\\^{\\i}",
        "o": "\\^{o}", "u": "\\^{u}",
        "A": "\\^{A}", "E": "\\^{E}", "I": "\\^{I}", "O": "\\^{O}", "U": "\\^{U}",
    },
    "˜": {
        "a": "\\~{a}", "n": "\\~{n}", "o": "\\~{o}",
        "A": "\\~{A}", "N": "\\~{N}", "O": "\\~{O}",
    },
    "ˇ": {
        "c": "\\v{c}", "s": "\\v{s}", "z": "\\v{z}", "r": "\\v{r}", "e": "\\v{e}",
        "n": "\\v{n}", "d": "\\v{d}", "t": "\\v{t}",
        "C": "\\v{C}", "S": "\\v{S}", "Z": "\\v{Z}", "R": "\\v{R}",
    },
    "˚": {
        "a": "{\\aa}", "A": "{\\AA}", "u": "\\r{u}", "U": "\\r{U}",
    },
    "˝": {
        "o": "\\H{o}", "u": "\\H{u}", "O": "\\H{O}", "U": "\\H{U}",
    },
    "˘": {
        "a": "\\u{a}", "g": "\\u{g}", "u": "\\u{u}",
        "A": "\\u{A}", "G": "\\u{G}",
    },
    "˙": {
        "z": "\\.{z}", "Z": "\\.{Z}", "c": "\\.{c}", "e": "\\.{e}",
    },
    "¯": {
        "a": "\\={a}", "e": "\\={e}", "i": "\\={\\i}", "o": "\\={o}", "u": "\\={u}",
    },
    "¸": {
        "c": "\\c{c}", "C": "\\c{C}", "s": "\\c{s}", "S": "\\c{S}",
    },
}

_CHROME_LINES = {
    "Avi Wigderson",
    "Mathematics and Computation",
    "Draft: August 6, 2019",
    "References",
    "Bibliography",
    "Referências",
}
_KEY_LINE_RE = re.compile(r"^\[([A-Za-z0-9+\-˚ı´¨'`’]{1,18})\]$")
_KEY_PREFIX_RE = re.compile(r"^\[([A-Za-z0-9+\-˚ı´¨'`’]{1,18})\]\s+(.+)$")
_FOOTER_TOP_Y = 700.0
_SUP_DY_THRESHOLD = -1.8
_SUB_DY_THRESHOLD = 1.2


def normalize_ascii_key(raw_key: str) -> str:
    """Convert raw bracket label into an ASCII-safe LaTeX citation key."""
    cleaned = raw_key
    for acc_char in ("˚", "´", "¨", "`", "ˆ", "˜", "ˇ", "˝", "’", "'"):
        cleaned = cleaned.replace(acc_char, "")
    cleaned = cleaned.replace("ı", "i")
    cleaned = unicodedata.normalize("NFKD", cleaned)
    return "".join(char for char in cleaned if not unicodedata.combining(char))


def format_display_key(raw_key: str) -> str:
    """Format optional \\bibitem[...] label preserving original accents and superscript +."""
    protected, acc_tokens = _apply_ot1_accents(raw_key)
    rendered = protected
    for marker, cmd in acc_tokens.items():
        rendered = rendered.replace(marker, cmd)
    rendered = rendered.replace("’", "'")
    if "+" in rendered:
        rendered = rendered.replace("+", "$^+$")
    return rendered


def _apply_ot1_accents(text: str) -> tuple[str, dict[str, str]]:
    """Replace OT1 spacing accent+letter sequences with protected placeholders."""
    tokens: dict[str, str] = {}
    output: list[str] = []
    idx = 0
    single_char_macros = {"ı": "{\\i}", "ß": "{\\ss}", "ł": "{\\l}", "Ł": "{\\L}", "ø": "{\\o}"}
    while idx < len(text):
        current = text[idx]
        if current in ACCENT_MAP and idx + 1 < len(text) and text[idx + 1] in ACCENT_MAP[current]:
            cmd = ACCENT_MAP[current][text[idx + 1]]
            marker = f"\x00ACC{len(tokens)}\x00"
            tokens[marker] = cmd
            output.append(marker)
            idx += 2
            continue
        if current in single_char_macros:
            marker = f"\x00ACC{len(tokens)}\x00"
            tokens[marker] = single_char_macros[current]
            output.append(marker)
            idx += 1
            continue
        output.append(current)
        idx += 1
    return "".join(output), tokens


def _escape_plain_tex(text: str) -> str:
    """Escape plain-text LaTeX metacharacters."""
    escaped = text.replace("\\", "\\textbackslash{}")
    for char, replacement in (
        ("&", "\\&"),
        ("%", "\\%"),
        ("#", "\\#"),
        ("$", "\\$"),
        ("_", "\\_"),
        ("{", "\\{"),
        ("}", "\\}"),
        ("~", "\\textasciitilde{}"),
        ("^", "\\textasciicircum{}"),
    ):
        escaped = escaped.replace(char, replacement)
    return escaped


def _math_symbol_to_latex(char: str) -> str:
    """Convert extracted math Unicode symbol to LaTeX math command."""
    mapping = {
        "σ": "\\sigma", "λ": "\\lambda", "ε": "\\varepsilon", "ϵ": "\\epsilon",
        "π": "\\pi", "ℓ": "\\ell", "∩": "\\cap ", "⊆": "\\subseteq ",
        "×": "\\times ", "·": "\\cdot ", "−": "-", "̸": "\\not",
    }
    return mapping.get(char, char)


def _render_plain_fragment(raw_text: str) -> str:
    """Escape plain prose fragment while preserving OT1 diacritics and typographic quotes."""
    protected, acc_tokens = _apply_ot1_accents(raw_text)
    escaped = _escape_plain_tex(protected)
    for marker, cmd in acc_tokens.items():
        escaped = escaped.replace(marker, cmd)
    return (
        escaped.replace("–", "--")
        .replace("—", "---")
        .replace("“", "``")
        .replace("”", "''")
        .replace("’", "'")
        .replace("‘", "`")
    )


def _render_entry_latex(span_lines: list[list[tuple[str, float, str]]]) -> str:
    """Convert structured font/baseline span lines of one bibliography entry into LaTeX."""
    segments: list[tuple[str, str]] = []
    for line_idx, line_spans in enumerate(span_lines):
        base_ys = [y_pos for font_name, y_pos, txt in line_spans if ("CMR" in font_name or "CMTI" in font_name or "CMTT" in font_name) and txt.strip()]
        y_base = sum(base_ys) / len(base_ys) if base_ys else (line_spans[0][1] if line_spans else 0.0)

        for font_name, y_pos, txt in line_spans:
            if not txt:
                continue
            delta_y = y_pos - y_base
            if "CMTT" in font_name:
                kind = "url"
            elif "MSBM" in font_name:
                kind = "bb"
            elif "CMMI" in font_name or "CMSY" in font_name:
                kind = "math_sup" if delta_y < _SUP_DY_THRESHOLD else ("math_sub" if delta_y > _SUB_DY_THRESHOLD else "math")
            elif font_name.endswith(("7", "5")):
                if txt.strip() == "˜" and delta_y < _SUP_DY_THRESHOLD:
                    kind = "math_tilde"
                elif delta_y < _SUP_DY_THRESHOLD:
                    kind = "sup"
                elif delta_y > _SUB_DY_THRESHOLD:
                    kind = "sub"
                else:
                    kind = "text"
            elif "TI" in font_name:
                kind = "it"
            elif "BX" in font_name:
                kind = "bf"
            else:
                kind = "text"

            if segments and segments[-1][0] == kind:
                prev_kind, prev_txt = segments[-1]
                if prev_txt.endswith("-") and not prev_txt.endswith("--"):
                    if kind == "url":
                        segments[-1] = (prev_kind, prev_txt + txt.lstrip())
                    elif re.search(r"[a-z]{3}-$", prev_txt) and re.match(r"^[a-z]{2,}", txt.lstrip()):
                        segments[-1] = (prev_kind, prev_txt[:-1] + txt.lstrip())
                    else:
                        segments[-1] = (prev_kind, prev_txt + txt.lstrip())
                else:
                    sep = "" if (kind == "url" or prev_txt.endswith(" ") or txt.startswith((" ", ",", ".", ";", ":", ")", "]"))) else " "
                    segments[-1] = (prev_kind, prev_txt + sep + txt.lstrip() if sep else prev_txt + txt)
            else:
                segments.append((kind, txt))
        if line_idx + 1 < len(span_lines) and segments:
            last_kind, last_txt = segments[-1]
            if last_kind != "url" and not last_txt.endswith((" ", "-")):
                segments[-1] = (last_kind, last_txt + " ")

    latex_parts: list[str] = []
    math_buf: list[str] = []

    def _flush_math() -> None:
        if math_buf:
            expr = "".join(math_buf).strip()
            expr = expr.replace("\\not =", "\\neq ").replace("\\not=", "\\neq ")
            expr = re.sub(r"\}\^\{", "", expr)
            expr = re.sub(r"\}_\{", "", expr)
            expr = expr.replace("\\widetilde^{o(n1/3)}", "^{\\widetilde{O}(n^{1/3})}")
            expr = re.sub(r"\\widetilde\^\{([^}]+)\}", r"^{\\widetilde{\1}}", expr)
            latex_parts.append(f"${expr}$")
            math_buf.clear()

    for kind, txt in segments:
        if kind in ("math", "math_sup", "math_sub", "bb", "sup", "sub", "math_tilde"):
            converted = "".join(_math_symbol_to_latex(ch) for ch in txt)
            if kind == "bb":
                math_buf.append(f"\\mathbb{{{converted.strip()}}}")
            elif kind in ("sup", "math_sup"):
                math_buf.append(f"^{{{converted.strip()}}}")
            elif kind in ("sub", "math_sub"):
                math_buf.append(f"_{{{converted.strip()}}}")
            elif kind == "math_tilde":
                math_buf.append("\\widetilde")
            else:
                math_buf.append(converted)
            continue

        if math_buf and kind == "text" and txt.lstrip().startswith(("=", "(", ")")) and len(txt.strip()) <= 6:
            stripped = txt.strip()
            if stripped in ("(", ")", "=", "=VNP."):
                if stripped == "=VNP.":
                    math_buf.append("=\\mathrm{VNP}")
                    _flush_math()
                    latex_parts.append(".")
                    continue
                math_buf.append(stripped)
                continue

        _flush_math()
        if kind == "url":
            clean_url = re.sub(r"\s+", "", txt).rstrip(".")
            trailing_dot = "." if txt.rstrip().endswith(".") else ""
            latex_parts.append(f"\\url{{{clean_url}}}{trailing_dot}")
        elif kind in ("it", "bf"):
            macro = "\\textit" if kind == "it" else "\\textbf"
            inner = _render_plain_fragment(txt).strip()
            if inner:
                lead = " " if txt.startswith(" ") else ""
                trail = " " if txt.endswith(" ") else ""
                latex_parts.append(f"{lead}{macro}{{{inner}}}{trail}")
        else:
            latex_parts.append(_render_plain_fragment(txt))

    _flush_math()
    full_tex = "".join(latex_parts)
    full_tex = re.sub(r"\s*Cited at\s+[0-9xivlcm,\s]+\.?\s*$", "", full_tex)
    full_tex = full_tex.replace("2$^{\\widetilde{O}(n^{1/3})}$", "$2^{\\widetilde{O}(n^{1/3})}$")
    full_tex = re.sub(r"\s{2,}", " ", full_tex).strip()
    return full_tex


def parse_references_from_pdf(pdf_path: Path, start_page: int, end_page: int, out_tex: Path, out_keys_json: Path) -> list[str]:
    """Parse bibliography entries from PDF pages start_page..end_page into references.tex."""
    page_spec = f"{start_page}-{end_page}"
    proc = run_checked(["mutool", "draw", "-F", "stext", "-o", "-", str(pdf_path), page_spec], err_cls=PdfInspectionError)
    root = ET.fromstring(proc.stdout)

    raw_entries: list[tuple[str, list[list[tuple[str, float, str]]]]] = []
    current_key: str | None = None
    current_lines: list[list[tuple[str, float, str]]] = []

    for page_elem in root.findall("page"):
        for blk_elem in page_elem.findall("block"):
            blk_lines: list[list[tuple[str, float, str]]] = []
            blk_texts: list[str] = []
            bbox_parts = [float(val) for val in blk_elem.attrib["bbox"].split()]
            for line_elem in blk_elem.findall("line"):
                spans: list[tuple[str, float, str]] = []
                for font_elem in line_elem.findall("font"):
                    chars = font_elem.findall("char")
                    if not chars:
                        continue
                    y_avg = sum(float(ch.attrib["y"]) for ch in chars) / len(chars)
                    txt = "".join(ch.attrib["c"] for ch in chars)
                    spans.append((font_elem.attrib["name"], y_avg, txt))
                line_txt = "".join(part[2] for part in spans).strip()
                if not line_txt or line_txt in _CHROME_LINES:
                    continue
                if bbox_parts[1] > _FOOTER_TOP_Y and re.fullmatch(r"\d{1,4}", line_txt):
                    continue
                blk_lines.append(spans)
                blk_texts.append(line_txt)

            for line_spans, line_txt in zip(blk_lines, blk_texts):
                key_match = _KEY_LINE_RE.match(line_txt)
                if key_match:
                    if current_key is not None:
                        raw_entries.append((current_key, current_lines))
                    current_key = key_match.group(1)
                    current_lines = []
                    continue
                prefix_match = _KEY_PREFIX_RE.match(line_txt)
                if prefix_match and line_spans and line_spans[0][2].lstrip().startswith("["):
                    if current_key is not None:
                        raw_entries.append((current_key, current_lines))
                    current_key = prefix_match.group(1)
                    rest_spans: list[tuple[str, float, str]] = []
                    skipped_key = False
                    for fname, y_val, stxt in line_spans:
                        if not skipped_key:
                            if "]" in stxt:
                                after = stxt.split("]", 1)[1].lstrip()
                                if after:
                                    rest_spans.append((fname, y_val, after))
                                skipped_key = True
                            continue
                        rest_spans.append((fname, y_val, stxt))
                    current_lines = [rest_spans] if rest_spans else []
                elif current_key is not None:
                    current_lines.append(line_spans)

    if current_key is not None:
        raw_entries.append((current_key, current_lines))

    seen_ascii_keys: set[str] = set()
    valid_keys: list[str] = []
    tex_lines = [
        "% Bibliografia extraída deterministicamente via ref_parser.py",
        "\\phantomsection",
        "\\addcontentsline{toc}{chapter}{Referências}",
        "\\markboth{Referências}{Referências}",
        "",
        "\\begin{thebibliography}{XXXX99}",
    ]

    for raw_key, entry_lines in raw_entries:
        ascii_key = normalize_ascii_key(raw_key)
        display_key = format_display_key(raw_key)
        body = _render_entry_latex(entry_lines)
        if ascii_key in seen_ascii_keys:
            suffix = "thomason" if "Thomason" in body else f"dup{len(seen_ascii_keys)}"
            ascii_key = f"{ascii_key}{suffix}"
        seen_ascii_keys.add(ascii_key)
        valid_keys.append(ascii_key)
        label_prefix = ascii_key if display_key == ascii_key else display_key
        tex_lines.append(f"\\bibitem[{label_prefix}]{{{ascii_key}}} {body}\n")

    tex_lines.append("\\end{thebibliography}")
    out_tex.parent.mkdir(parents=True, exist_ok=True)
    out_keys_json.parent.mkdir(parents=True, exist_ok=True)
    out_tex.write_text("\n".join(tex_lines) + "\n", encoding="utf-8")
    out_keys_json.write_text(json.dumps(valid_keys, indent=2, ensure_ascii=False), encoding="utf-8")
    return valid_keys


def main() -> None:
    """CLI entrypoint for deterministic bibliography extraction."""
    parser = argparse.ArgumentParser(description="Extract PDF bibliography into hyperref-safe references.tex.")
    parser.add_argument("pdf", type=Path, help="Input PDF path")
    parser.add_argument("--pages", required=True, help="1-based page range, e.g. 286-340")
    parser.add_argument("--out-tex", required=True, type=Path, help="Destination references.tex path")
    parser.add_argument("--out-keys", required=True, type=Path, help="Destination valid_cite_keys.json path")
    args = parser.parse_args()
    start_str, end_str = args.pages.split("-", 1)
    keys = parse_references_from_pdf(args.pdf, int(start_str), int(end_str), args.out_tex, args.out_keys)
    print(f"Extracted {len(keys)} bibliography entries to {args.out_tex}")


if __name__ == "__main__":
    main()
