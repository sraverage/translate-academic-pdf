"""Deterministic mechanical LaTeX post-processor preventing avoidable LLM repair turns."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

_DOC_PREAMBLE_RE = re.compile(r"\\documentclass(?:\[[^\]]*\])?\{[^}]+\}.*?\\begin\{document\}\s*", re.DOTALL)
_END_DOC_RE = re.compile(r"\s*\\end\{document\}\s*$")
_CAPTION_PREFIX_RE = re.compile(r"(\\caption\{)\s*(?:Figure|Fig\.|Figura|Table|Tabela)\s+\d+(?:\.\d+)?[:.]\s*", re.IGNORECASE)
_CITE_SPACE_RE = re.compile(r"\\cite(\[[^\]]*\])?\{([^}]+)\}")
_RAW_BRACKET_CITE_RE = re.compile(r"\[([A-Za-z0-9,+\s\-˚ı´¨'`’]{2,120})\]")


def autofix_tex_text(tex_text: str, valid_keys: set[str] | None = None) -> str:
    """Apply deterministic cleanups to translated LaTeX chapter fragments."""
    cleaned = tex_text.replace("\r\n", "\n")
    cleaned = _DOC_PREAMBLE_RE.sub("", cleaned)
    cleaned = _END_DOC_RE.sub("\n", cleaned)

    # Strip leaked English/Portuguese figure number prefixes inside \caption{...}.
    cleaned = _CAPTION_PREFIX_RE.sub(r"\1", cleaned)

    # Normalize Unicode typographic quotes and dashes outside math/TeX commands.
    for src_char, dst_str in (
        ("“", "``"),
        ("”", "''"),
        ("‘", "`"),
        ("’", "'"),
        ("—", "---"),
        ("–", "--"),
        ("…", "\\ldots{}"),
    ):
        cleaned = cleaned.replace(src_char, dst_str)

    # Remove spaces inside \cite{A, B+ 95} keys.
    def _clean_cite_group(match: re.Match[str]) -> str:
        opt = match.group(1) or ""
        keys = [re.sub(r"\s+", "", item.strip()) for item in match.group(2).split(",") if item.strip()]
        return f"\\cite{opt}{{{','.join(keys)}}}"

    cleaned = _CITE_SPACE_RE.sub(_clean_cite_group, cleaned)

    # Convert residual raw [Key] citations into \cite{Key} when all tokens are valid bibliography keys.
    if valid_keys:
        def _replace_raw_bracket(match: re.Match[str]) -> str:
            raw_inner = match.group(1)
            tokens = [re.sub(r"\s+", "", tok.strip()).replace("ı", "i") for tok in raw_inner.split(",") if tok.strip()]
            if tokens and all(tok in valid_keys for tok in tokens):
                return f"\\cite{{{','.join(tokens)}}}"
            return match.group(0)

        cleaned = _RAW_BRACKET_CITE_RE.sub(_replace_raw_bracket, cleaned)

    return cleaned


def autofix_file(tex_path: Path, valid_keys_path: Path | None = None) -> bool:
    """Apply deterministic autofixes to a .tex file in place; return True if modified."""
    original = tex_path.read_text(encoding="utf-8", errors="replace")
    valid_keys: set[str] | None = None
    if valid_keys_path is not None and valid_keys_path.is_file():
        valid_keys = set(json.loads(valid_keys_path.read_text(encoding="utf-8")))
    updated = autofix_tex_text(original, valid_keys=valid_keys)
    if updated != original:
        tex_path.write_text(updated, encoding="utf-8")
        return True
    return False


def main() -> None:
    """CLI entrypoint for deterministic LaTeX autofix."""
    parser = argparse.ArgumentParser(description="Apply deterministic LaTeX cleanups to a chapter .tex file.")
    parser.add_argument("tex", type=Path, help="Target .tex file")
    parser.add_argument("--valid-keys", type=Path, default=None, help="Optional valid_cite_keys.json")
    args = parser.parse_args()
    changed = autofix_file(args.tex, valid_keys_path=args.valid_keys)
    print(f"{'Updated' if changed else 'Clean'}: {args.tex}")


if __name__ == "__main__":
    main()
