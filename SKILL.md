---
name: translate-academic-pdf
description: Deterministic pipeline for translating academic PDFs (articles and full multi-chapter books, including text, equations, theorems, references, and vector/raster figures) into high-precision PT-BR LaTeX PDFs—always outputting both the full compiled PDF and per-chapter PDFs.
---

# Academic PDF Translation Pipeline

**Repository (Source of Truth):** `/home/pedro/Repositorios/translate-academic-pdf` (`https://github.com/sraverage/translate-academic-pdf`).
Before starting any translation task, sync with remote if available:

```bash
git -C /home/pedro/Repositorios/translate-academic-pdf pull --ff-only 2>/dev/null || true
```

Run commands with `PYTHONPATH="$SKILL_DIR"` (where `SKILL_DIR=/home/pedro/Repositorios/translate-academic-pdf`).

---

## Mandatory Output Rule for Books / Multi-Chapter PDFs

Whenever translating a multi-chapter book/document, you MUST ALWAYS deliver **both**:
1. The complete compiled book PDF: `<nome>_ptbr.pdf`
2. A directory of individual per-chapter PDFs (frontmatter + Chapters 1..N + References): `<nome>_ptbr_capitulos/`

`scripts.book_build` generates both automatically in a single command.

---

## Path A — Full Book / Long Document Low-Token Pipeline (`>= 35` pages or multi-chapter)

Everything mechanical runs in Python with **0 LLM tokens** before translation starts:

1. **Zero-token preparation** (`book_plan` + `ref_parser` + PDF splits + compact `source_clean.md` + selective `dense_math`/figure PNGs + `all_figures_qa.png`):

```bash
PYTHONPATH="$SKILL_DIR" python3 -m scripts.book_prepare input.pdf --work-dir ./work
PYTHONPATH="$SKILL_DIR" python3 -m scripts.book_scaffold --work-dir ./work --title "Título" --author "Autor"
```

2. **Inspect extracted figures (`./work/all_figures_qa.png`)** via `read_file` before translating. (If any `RASTER_OVERLAY` figures have baked text, clean them with `scripts.raster_clean`.)
3. **1-call domain glossary (`./work/glossary_book.md`)**: read only the TOC + first unit's `source_clean.md` to extend `./work/glossary_base.md` with book-specific terms.
4. **Parallel translation (`run_workflow`)** using `$SKILL_DIR/scripts/book_workflow.py` (`Args={"work_dir": "./work", "concurrency": 3}`):
   - Each agent reads ONLY `source_clean.md` + `glossary_book.md` + unit figures + selective `dense_math` PNGs.
   - `tex_autofix` + `validate_unit` run automatically after each unit, with up to 2 targeted repair turns and automatic skip on already-passing units.
5. **Translate frontmatter (`./work/frontmatter.tex`)** and run the **3-pass build + mandatory per-chapter PDF split + visual QA**:

```bash
PYTHONPATH="$SKILL_DIR" python3 -m scripts.book_build \
  --project-dir ./work \
  --work-dir ./work \
  -o ./livro_ptbr.pdf
```

Inspect `./work/final_qa/qa_front_and_refs.png` and `./work/final_qa/qa_figures.png` via `read_file` before delivering.

---

## Path B — Single Article Fast Path (`< 35` pages)

1. Prepare in 1 command:

```bash
PYTHONPATH="$SKILL_DIR" python3 -m scripts.prepare input.pdf --work-dir ./work
```

2. Clean any `RASTER_OVERLAY` figures if needed (`scripts.raster_clean --spec ./work/raster_spec.json`).
3. Translate `./work/draft.tex` into `./work/translated.tex` following `./resources/glossary_qif_ptbr.md`.
4. Compile twice with strict parity & log audit:

```bash
PYTHONPATH="$SKILL_DIR" python3 -m scripts.latex_build \
  ./work/translated.tex \
  -o ./translated_final.pdf \
  --work-dir ./work/build \
  --verify-manifest ./work/manifest.json \
  --overfull-threshold 10.0
```
