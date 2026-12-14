# translate-academic-pdf

Deterministic, low-token pipeline for translating academic PDFs (articles and full multi-chapter books) into publication-grade Brazilian Portuguese (PT-BR) LaTeX PDFs, with automatic figure extraction, deterministic bibliography parsing, strict parity validation, and per-chapter PDF splitting.

## Features

- **Zero-token mechanical pipeline** (`book_plan.py`, `book_prepare.py`, `ref_parser.py`, `book_scaffold.py`, `tex_autofix.py`, `validate_unit.py`, `book_build.py`):
  - Auto-detects `article` vs `book` mode and splits long chapters strictly at `\section` boundaries.
  - Parses LaTeX/OT1 bibliographies (`mutool draw -F stext` XML) into `hyperref`-compatible `references.tex` + `valid_cite_keys.json` with 0 LLM tokens.
  - Generates compact `source_clean.md` per unit (stripping running headers/footers and soft-dehyphenating) and renders page PNGs selectively for figures and dense math pages.
  - Pre-validates and auto-fixes common LaTeX escaping/citation/caption issues (`tex_autofix.py`) before running `pdflatex`.
  - Always compiles the full book (`<nome>_ptbr.pdf`) **and** splits it into per-chapter PDFs (`<nome>_ptbr_capitulos/`).
- **Resumable parallel translation workflow** (`scripts/book_workflow.py`) with isolated error handling and automated repair turns.

## System Prerequisites

- `pdflatex` (with `texlive-lang-portuguese`, `texlive-science`, `texlive-extra-utils` for `pdfcrop`)
- `mutool` (`mupdf-tools`), `gs` (Ghostscript), `pdftoppm`, `pdfimages` (`poppler-utils`)
- Python 3.10+ with `pypdf`, `lxml`, `Pillow`, `numpy`

## Running Tests

```bash
PYTHONPATH=. python3 -m unittest discover -s tests -v
```
