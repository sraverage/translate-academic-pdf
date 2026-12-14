"""Generate book preamble, master main.tex, frontmatter skeleton, and canonical PT-BR glossary."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

RESOURCES_DIR = Path(__file__).resolve().parent.parent / "resources"


def _has_tex_package(package_file: str) -> bool:
    """Check via kpsewhich whether a TeX package/language file is installed."""
    proc = subprocess.run(["kpsewhich", package_file], capture_output=True, encoding="utf-8", errors="replace", check=False)
    return proc.returncode == 0 and bool(proc.stdout.strip())


def build_preamble_book(book_title: str = "Livro Traduzido", book_author: str = "Autor") -> str:
    """Build publication-grade PT-BR LaTeX book preamble adapting to installed TeX packages."""
    babel_opt = "brazilian" if _has_tex_package("brazilian.ldf") else "english"
    stmaryrd_block = (
        "\\usepackage{stmaryrd}\n"
        "\\SetSymbolFont{stmry}{bold}{U}{stmry}{m}{n}\n"
        if _has_tex_package("stmaryrd.sty")
        else ""
    )
    return (
        "% Preâmbulo gerado automaticamente por book_scaffold.py\n"
        "\\usepackage[utf8]{inputenc}\n"
        "\\usepackage[T1]{fontenc}\n"
        f"\\usepackage[{babel_opt}]{{babel}}\n"
        "\\usepackage{lmodern}\n"
        "\\usepackage{microtype}\n"
        "\\usepackage[margin=2.4cm, headheight=15pt]{geometry}\n"
        "\\usepackage{amsmath,amssymb,amsthm,mathtools}\n"
        f"{stmaryrd_block}"
        "\\usepackage{bm}\n"
        "\\usepackage{nicefrac}\n"
        "\\usepackage{graphicx}\n"
        "\\usepackage{tikz}\n"
        "\\usetikzlibrary{arrows.meta,positioning,calc,shapes.geometric}\n"
        "\\usepackage{array}\n"
        "\\usepackage{booktabs}\n"
        "\\usepackage{enumitem}\n"
        "\\usepackage{xcolor}\n"
        "\\usepackage{caption}\n"
        "\\usepackage{subcaption}\n"
        "\\usepackage{placeins}\n"
        "\\usepackage{fancyhdr}\n"
        "\\usepackage{titlesec}\n"
        "\\usepackage[pagebackref=true]{hyperref}\n\n"
        "\\definecolor{linkblue}{RGB}{25, 65, 160}\n"
        "\\hypersetup{\n"
        "    colorlinks=true,\n"
        "    linkcolor=linkblue,\n"
        "    citecolor=linkblue,\n"
        "    urlcolor=linkblue,\n"
        f"    pdftitle={{{book_title}}},\n"
        f"    pdfauthor={{{book_author} (tradução PT-BR)}}\n"
        "}\n\n"
        "\\renewcommand*{\\backref}[1]{}\n"
        "\\renewcommand*{\\backrefalt}[4]{%\n"
        "  \\ifcase #1 \\or (Citado na p.~#2.)\\else (Citado nas pp.~#2.)\\fi}\n\n"
        "\\captionsetup{font={small},labelfont={sf,bf},textfont={rm},justification=centering,singlelinecheck=true}\n"
        "\\captionsetup[subfigure]{font={footnotesize},labelfont={rm},justification=justified,singlelinecheck=false}\n\n"
        "\\pagestyle{fancy}\n"
        "\\fancyhf{}\n"
        f"\\fancyhead[L]{{\\ifodd\\value{{page}}\\else\\small\\sffamily\\textit{{{book_author} --- {book_title}}}\\fi}}\n"
        "\\fancyhead[R]{\\ifodd\\value{page}\\small\\sffamily\\nouppercase{\\rightmark}\\fi}\n"
        "\\fancyfoot[C]{\\small\\thepage}\n"
        "\\renewcommand{\\headrulewidth}{0.4pt}\n"
        "\\renewcommand{\\chaptermark}[1]{\\markboth{\\thechapter\\hspace{0.5em}#1}{}}\n"
        "\\renewcommand{\\sectionmark}[1]{\\markright{\\thesection\\hspace{0.5em}#1}}\n"
        "\\renewcommand{\\bibname}{Referências}\n\n"
        "\\interfootnotelinepenalty=10000\n"
        "\\raggedbottom\n"
        "\\emergencystretch=2.2em\n\n"
        "\\titleformat{\\chapter}[display]{\\normalfont\\huge\\bfseries}{\\chaptername\\ \\thechapter}{12pt}{\\Huge}\n"
        "\\titlespacing*{\\chapter}{0pt}{-20pt}{24pt}\n\n"
        "\\newtheoremstyle{academicplain}{8pt}{8pt}{\\itshape}{}{\\bfseries}{.}{0.5em}{\\thmname{#1}\\thmnumber{ #2}\\thmnote{ (#3)}}\n"
        "\\newtheoremstyle{academicdef}{8pt}{8pt}{\\normalfont}{}{\\bfseries}{.}{0.5em}{\\thmname{#1}\\thmnumber{ #2}\\thmnote{ (#3)}}\n"
        "\\theoremstyle{academicplain}\n"
        "\\newtheorem{theorem}{Teorema}[chapter]\n"
        "\\newtheorem{lemma}[theorem]{Lema}\n"
        "\\newtheorem{corollary}[theorem]{Corolário}\n"
        "\\newtheorem{proposition}[theorem]{Proposição}\n"
        "\\newtheorem{conjecture}[theorem]{Conjectura}\n"
        "\\newtheorem{claim}[theorem]{Afirmação}\n"
        "\\newtheorem{fact}[theorem]{Fato}\n"
        "\\newtheorem{principle}[theorem]{Princípio}\n"
        "\\theoremstyle{academicdef}\n"
        "\\newtheorem{definition}[theorem]{Definição}\n"
        "\\newtheorem{openproblem}[theorem]{Problema em Aberto}\n"
        "\\newtheorem{example}[theorem]{Exemplo}\n"
        "\\newtheorem{remark}[theorem]{Observação}\n"
        "\\newtheorem{exercise}[theorem]{Exercício}\n"
        "\\renewcommand{\\proofname}{Demonstração}\n"
        "\\newcommand{\\qifqed}{\\unskip\\nobreak\\hfil\\penalty50\\hskip1em\\null\\nobreak\\hfil$\\square$\\parfillskip=0pt\\finalhyphendemerits=0\\par}\n\n"
        "\\newcommand{\\Dist}{\\mathbb{D}}\n"
        "\\newcommand{\\state}[1]{\\bm{#1}}\n"
        "\\newcommand{\\pchoice}[1]{\\mathbin{{}_{#1}\\!\\oplus}}\n"
        "\\newcommand{\\srefines}{\\sqsubseteq_\\circ}\n"
        "\\newcommand{\\refines}{\\sqsubseteq}\n"
        "\\newcommand{\\mat}[1]{\\mathsf{#1}}\n"
        "\\newcommand{\\chantype}{\\rightarrowtriangle}\n\n"
        "\\newenvironment{annotatedfig}[2][0.75\\textwidth]{%\n"
        "  \\begin{tikzpicture}[callout/.style={font=\\footnotesize\\sffamily, align=center}]%\n"
        "    \\node[anchor=south west, inner sep=0] (image) at (0,0) {\\includegraphics[width=#1]{#2}};%\n"
        "    \\begin{scope}[x={(image.south east)}, y={(image.north west)}]%\n"
        "}{%\n"
        "    \\end{scope}%\n"
        "  \\end{tikzpicture}%\n"
        "}\n\n"
        "\\DeclareUnicodeCharacter{2013}{--}\n"
        "\\DeclareUnicodeCharacter{2014}{---}\n"
        "\\DeclareUnicodeCharacter{2018}{`}\n"
        "\\DeclareUnicodeCharacter{2019}{'}\n"
        "\\DeclareUnicodeCharacter{201C}{``}\n"
        "\\DeclareUnicodeCharacter{201D}{''}\n"
        "\\DeclareUnicodeCharacter{2026}{\\ldots}\n"
        "\\DeclareUnicodeCharacter{2212}{-}\n"
        "\\DeclareUnicodeCharacter{00D7}{\\ensuremath{\\times}}\n"
        "\\DeclareUnicodeCharacter{2264}{\\ensuremath{\\le}}\n"
        "\\DeclareUnicodeCharacter{2265}{\\ensuremath{\\ge}}\n"
        "\\DeclareUnicodeCharacter{2260}{\\ensuremath{\\neq}}\n"
        "\\DeclareUnicodeCharacter{2208}{\\ensuremath{\\in}}\n"
        "\\DeclareUnicodeCharacter{221E}{\\ensuremath{\\infty}}\n"
    )


def scaffold_book_project(work_dir: Path, project_dir: Path | None = None, book_title: str = "Livro Traduzido", book_author: str = "Autor") -> dict[str, Path]:
    """Write preamble_book.tex, main.tex, frontmatter.tex (if missing), and glossary_base.md."""
    resolved_work = Path(work_dir).resolve()
    resolved_proj = Path(project_dir).resolve() if project_dir is not None else resolved_work
    resolved_proj.mkdir(parents=True, exist_ok=True)
    (resolved_proj / "chapters").mkdir(parents=True, exist_ok=True)
    (resolved_proj / "figs").mkdir(parents=True, exist_ok=True)

    plan_path = resolved_work / "book_plan.json"
    if not plan_path.is_file():
        raise FileNotFoundError(f"Expected book_plan.json in {resolved_work}")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))

    preamble_path = resolved_proj / "preamble_book.tex"
    preamble_path.write_text(build_preamble_book(book_title=book_title, book_author=book_author), encoding="utf-8")

    frontmatter_path = resolved_proj / "frontmatter.tex"
    if not frontmatter_path.is_file():
        frontmatter_path.write_text(
            "% Pré-textuais gerados como base; preencher folha de rosto e agradecimentos conforme o livro.\n"
            "\\thispagestyle{empty}\n"
            "\\vspace*{3cm}\n"
            f"\\begin{{center}}{{\\Huge\\bfseries {book_title}\\par}}\\vspace{{1cm}}{{\\Large {book_author}\\par}}\\end{{center}}\n"
            "\\clearpage\n"
            "\\tableofcontents\n"
            "\\clearpage\n",
            encoding="utf-8",
        )

    main_lines = [
        "\\documentclass[11pt,a4paper,openany]{book}",
        "\\input{preamble_book.tex}",
        "\\graphicspath{{figs/}}",
        "",
        "\\begin{document}",
        "",
        "\\frontmatter",
        "\\input{frontmatter.tex}",
        "",
        "\\mainmatter",
    ]
    for unit in plan["units"]:
        main_lines.append(f"\\input{{chapters/{unit['unit_id']}.tex}}")

    if plan.get("references_pages") and (resolved_proj / "references.tex").is_file() or plan.get("references_pages"):
        main_lines.extend(["", "\\backmatter", "\\input{references.tex}"])
    main_lines.extend(["", "\\end{document}", ""])

    main_path = resolved_proj / "main.tex"
    main_path.write_text("\n".join(main_lines), encoding="utf-8")

    glossary_dst = resolved_proj / "glossary_base.md"
    base_glossary = RESOURCES_DIR / "glossary_qif_ptbr.md"
    if base_glossary.is_file() and not glossary_dst.is_file():
        glossary_dst.write_text(base_glossary.read_text(encoding="utf-8"), encoding="utf-8")

    return {"preamble": preamble_path, "main": main_path, "frontmatter": frontmatter_path, "glossary": glossary_dst}


def main() -> None:
    """CLI entrypoint to scaffold a multi-chapter LaTeX book project."""
    parser = argparse.ArgumentParser(description="Scaffold preamble_book.tex and main.tex from book_plan.json.")
    parser.add_argument("--work-dir", required=True, type=Path, help="Workspace directory containing book_plan.json")
    parser.add_argument("--project-dir", type=Path, default=None, help="Output LaTeX project directory (defaults to --work-dir)")
    parser.add_argument("--title", default="Livro Traduzido", help="Book title for headers/PDF metadata")
    parser.add_argument("--author", default="Autor", help="Book author for headers/PDF metadata")
    args = parser.parse_args()
    out = scaffold_book_project(args.work_dir, project_dir=args.project_dir, book_title=args.title, book_author=args.author)
    print(f"Scaffolded main.tex at {out['main']}")


if __name__ == "__main__":
    main()
