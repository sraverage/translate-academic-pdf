"""Reusable parameterized run_workflow orchestrator for low-token parallel book translation."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

SKILL_DIR = Path("/home/pedro/Repositorios/translate-academic-pdf")
VALIDATOR_MODULE = "scripts.validate_unit"

WORK_DIR = Path(args.get("work_dir", "./work")).resolve()  # type: ignore[name-defined]
PROJECT_DIR = Path(args.get("project_dir", str(WORK_DIR))).resolve()  # type: ignore[name-defined]
CONCURRENCY = int(args.get("concurrency", 3))  # type: ignore[name-defined]

RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "unit_id": {"type": "string"},
        "ok": {"type": "boolean"},
        "summary": {"type": "string"},
    },
    "required": ["unit_id", "ok", "summary"],
}


async def run_validator(unit_id: str) -> tuple[bool, str]:
    """Run validate_unit asynchronously with PYTHONPATH pointing to SKILL_DIR."""
    proc = await asyncio.create_subprocess_exec(
        "python3",
        "-m",
        VALIDATOR_MODULE,
        "--work-dir",
        str(WORK_DIR),
        "--project-dir",
        str(PROJECT_DIR),
        unit_id,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={"PYTHONPATH": str(SKILL_DIR), "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"},
    )
    out_bytes, _ = await proc.communicate()
    return proc.returncode == 0, out_bytes.decode("utf-8", errors="replace")


def build_unit_prompt(unit_cfg: dict[str, object], figs_for_unit: list[dict[str, object]], glossary_path: Path, mode: str) -> str:
    """Build low-token translation prompt pointing only to compact source_clean.md and unit assets."""
    uid = str(unit_cfg["unit_id"])
    has_ch = bool(unit_cfg["has_chapter"])
    ch_num = int(unit_cfg["chapter_number"])
    boundary = str(unit_cfg["boundary_note"])
    dense_pages = unit_cfg.get("dense_math_pages", [])

    unit_work = WORK_DIR / "work_units" / uid
    fig_block = "Nenhuma figura nesta unidade."
    if figs_for_unit:
        fig_lines = [
            f"  - Figura {f['fig_num']} (asset={f['asset'] or 'LATEX_MATH'}, caption_en={f.get('caption', '')!r}): "
            f"callouts={json.dumps([c for c in f.get('callouts', []) if c.get('is_prose')], ensure_ascii=False)}"
            for f in figs_for_unit
        ]
        fig_block = "\n".join(fig_lines)

    png_hint = (
        f"Inspecione PNGs via `read_file` APENAS para as páginas com figuras/matemática densa listadas: {dense_pages} em `{unit_work / 'page_pngs'}`."
        if dense_pages
        else f"Só abra PNGs em `{unit_work / 'page_pngs'}` se alguma figura ou equação estiver ambígua."
    )
    start_rule = (
        f"Inicie com `\\chapter{{Título em PT-BR}}\\label{{ch:{ch_num}}}`."
        if (mode == "book" and has_ch)
        else "NÃO use `\\chapter{...}`; inicie diretamente com `\\section{...}` (sem número manual)."
    )

    return f"""Traduza integralmente a unidade `{uid}` para Português Brasileiro (PT-BR) em LaTeX editorial, salvando exclusivamente em:
  {PROJECT_DIR / 'chapters' / f'{uid}.tex'}

### Arquivos compactos para ler:
1. Glossário: `{glossary_path}`
2. Texto limpo da unidade: `{unit_work / 'source_clean.md'}`
3. Citações da unidade: `{unit_work / 'citations.json'}` (chaves válidas em `{WORK_DIR / 'valid_cite_keys.json'}`)
4. {png_hint}

### Fronteira e Figuras:
- {boundary}
- Figuras:
{fig_block}

### Regras:
1. Traduza 100% do conteúdo (parágrafos, seções, teoremas/definições/provas, listas, notas de rodapé `\\footnote{{...}}` e legendas). Nunca resuma ou omita.
2. Emita apenas o fragmento (sem `\\documentclass`, `\\begin{{document}}`, `\\end{{document}}`). {start_rule}
3. Use `\\cite{{Key}}` com chaves exatas de `valid_cite_keys.json` e ambientes `amsthm` do preâmbulo (`theorem`, `lemma`, `corollary`, `proposition`, `conjecture`, `definition`, `example`, `remark`, `proof`).
4. Inclua todas as figuras listadas (`annotatedfig` para callouts traduzidos ou `\\includegraphics`); nunca escreva `Figura X:` dentro de `\\caption{{...}}`.
5. Ao terminar, valide com `PYTHONPATH={SKILL_DIR} python3 -m {VALIDATOR_MODULE} --work-dir {WORK_DIR} --project-dir {PROJECT_DIR} {uid}` até obter `[PASS] {uid}` e chame `finish`.
"""


async def translate_one_unit(
    unit_cfg: dict[str, object],
    figs_by_unit: dict[str, list[dict[str, object]]],
    glossary_path: Path,
    mode: str,
    sem: asyncio.Semaphore,
) -> dict[str, object]:
    """Translate and validate one unit with up to 2 automated repair turns."""
    uid = str(unit_cfg["unit_id"])
    already_ok, _ = await run_validator(uid)
    if already_ok:
        log(f"[SKIP-PASS] {uid}")
        return {"unit_id": uid, "ok": True, "summary": "Already valid on disk."}

    async with sem:
        try:
            prompt = build_unit_prompt(unit_cfg, figs_by_unit.get(uid, []), glossary_path, mode)
            translator = agent(role=f"Tradutor {uid}", schema=RESULT_SCHEMA, workspace="inherit")
            res = await translator(prompt, RESULT_SCHEMA)

            for attempt in range(1, 3):
                passed, val_out = await run_validator(uid)
                if passed:
                    log(f"[PASS] {uid} (repair {attempt - 1})")
                    return {"unit_id": uid, "ok": True, "summary": res.get("summary", "OK")}
                log(f"[REPAIR {attempt}] {uid}: {val_out.strip()[:260]}")
                res = await translator(
                    f"Corrija os erros abaixo em `{PROJECT_DIR / 'chapters' / f'{uid}.tex'}` e revalide até `[PASS] {uid}`:\n\n{val_out}",
                    RESULT_SCHEMA,
                )

            passed, val_out = await run_validator(uid)
            if passed:
                log(f"[PASS] {uid} (repair 2)")
                return {"unit_id": uid, "ok": True, "summary": res.get("summary", "OK")}
            return {"unit_id": uid, "ok": False, "summary": val_out[:400]}
        except Exception as exc:  # noqa: BLE001 - isolate individual unit failures
            log(f"[ERROR] {uid}: {exc}")
            return {"unit_id": uid, "ok": False, "summary": f"Exception: {exc}"}


phase("Load book_plan.json and figure manifest")
plan = json.loads((WORK_DIR / "book_plan.json").read_text(encoding="utf-8"))
glossary_file = WORK_DIR / "glossary_book.md"
if not glossary_file.is_file():
    glossary_file = WORK_DIR / "glossary_base.md"

figs_manifest_path = PROJECT_DIR / "figs" / "figures_manifest.json"
if not figs_manifest_path.is_file():
    figs_manifest_path = WORK_DIR / "figs" / "figures_manifest.json"
figs_manifest = json.loads(figs_manifest_path.read_text(encoding="utf-8")) if figs_manifest_path.is_file() else []
figs_by_unit: dict[str, list[dict[str, object]]] = {}
for item in figs_manifest:
    figs_by_unit.setdefault(str(item["unit_id"]), []).append(item)

phase(f"Translate {len(plan['units'])} unit(s) (concurrency={CONCURRENCY})")
semaphore = asyncio.Semaphore(CONCURRENCY)
results = await parallel(
    plan["units"],
    lambda cfg: translate_one_unit(cfg, figs_by_unit, glossary_file, str(plan["mode"]), semaphore),
)

passed_units = [r["unit_id"] for r in results if r.get("ok")]
failed_units = [r for r in results if not r.get("ok")]
log(f"Finished: {len(passed_units)}/{len(results)} passed.")
print(json.dumps({"passed": len(passed_units), "total": len(results), "failed": failed_units}, indent=2, ensure_ascii=False))
