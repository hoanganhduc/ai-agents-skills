# SPDX-License-Identifier: GPL-3.0-or-later
"""The /visual/ part of a companion site.

This view shows a map of the paper's numbered results by section, one
page per result with its statement and proof quoted from the LaTeX source, and a
page that says what was checked. Statements and proofs are never retyped: they
are read from the filtered TeX (the public text of the paper) at build time.

- ``extract`` finds each numbered result, its proof and the sha256 of their source
  lines, with the Lean names of the marked passages that overlap the statement.
- Numbers and pages come only from LaTeX's .aux file; citation numbers from the
  .aux (BibTeX) or the order of biblatex's .bbl.
- The paper's own one-line macro definitions serve pandoc (text) and KaTeX
  (formulas, written as MathML). A fragment that does not convert is shown as its LaTeX source and
  listed on the checks page. Only the statement has a known page anchor.

The method follows the visual-paper skill of math-paper-skills
(https://github.com/amelieloher/math-paper-skills, commit fb1899d; Scott
Armstrong and Amélie Loher; CC BY 4.0), restated in our own words. No code,
styles or text of the visual-paper sites are used.
"""

from __future__ import annotations

import hashlib
import html
import json
import posixpath
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import site_build
import site_lean

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*")
INPUT = re.compile(r"\\(?:input|include)\s*\{([^{}]+)\}")
NEWTHEOREM = re.compile(r"\\newtheorem\s*\{(\w+)\}\s*(?:\[\w+\]\s*)?\{([^{}]+)\}")
# thmtools: \declaretheorem[options]{name} or {name,name}; the printed name is name=..., title=... or heading=..., or
# the capitalised name.
DECLARETHEOREM = re.compile(r"\\declaretheorem\s*(?:\[((?:[^\[\]{}]|\{[^{}]*\})*)\])?\s*\{([\w\s,]+)\}")
DECLARED_NAME = re.compile(r"(?:^|,)\s*(?:name|title|heading)\s*=\s*(?:\{([^{}]*)\}|([^,]*))")
MACRO_LINE = re.compile(r"^\s*\\(?:newcommand|renewcommand|providecommand|DeclareMathOperator\*?)\b")
OPTIONAL = r"\s*(?:\[((?:[^\[\]{}]|\{[^{}]*\})*)\])?"
# thmtools' restatable prints a theorem once where it stands and again wherever \macro* is used.
RESTATABLE = re.compile(r"\\begin\{restatable\}" + OPTIONAL + r"\s*\{(\w+)\}\s*\{(\w+)\}")
RESTATED = re.compile(r"\\begin\{restated\}\s*\{([^{}]+)\}")
SECTION = re.compile(r"\\section\s*(?:\[[^\]]*\])?\s*\{")
LABEL = re.compile(r"\\label\s*(?:\[[^\]]*\]\s*)?\{([^{}]+)\}")
REF = re.compile(r"\\(cref|Cref|ref|eqref|autoref|labelcref)\*?\s*\{([^{}]+)\}")
CITE = re.compile(r"\\(?:cite|parencite|textcite)\s*(?:\[([^\]]*)\])?\s*\{([^{}]+)\}")
CREF_LABEL = re.compile(r"\\newlabel\{([^{}@]+)@cref\}\{\{\[([^\]]*)\]\[[^\]]*\]\[[^\]]*\]([^{}]*)\}\{\[[^\]]*\]\[(\d+)\]")
PLAIN_LABEL = re.compile(r"\\newlabel\{([^{}@]+)\}\{\{([^{}]*)\}\{(\d+)\}(?:\{[^{}]*\}\{([A-Za-z*]+)\.)?")
# The 4th field of hyperref's \newlabel is the label's anchor in the PDF; `pdfinfo -dests` gives the page of
# each anchor, counted from 1, which links into the PDF and the viewer use. The 2nd field is the page number as
# printed (\thepage), which only the text shows.
LABEL_START = re.compile(r"\\newlabel\{([^{}@]+)\}\{")
DESTINATION = re.compile(r'^\s*(\d+)\s+\[[^\]]*\]\s+"(.*)"\s*$', re.M)
BIBCITE = re.compile(r"\\bibcite\{([^{}]+)\}\{([^{}]+)\}")
BBL_ENTRY = re.compile(r"^\s*\\entry\{([^{}]+)\}", re.M)
# The anchor of hyperref says whether a section stands in the appendix; without hyperref the line ends there. elsarticle
# puts the word into its number, and the AMS classes write \tocsection {word}{number} in the place of \numberline {number}.
TOC = re.compile(r"\\contentsline \{section\}\{(?:\\numberline \{(?:Appendix\s*~?)?([^{}]*)\}|"
                 r"\\tocsection \{[^{}]*\}\{([^{}]+)\}).*?\}\{(\d+)\}"
                 r"(?:\{(section|appendix)\.|(?:\{\})?(?:\\protected@file@percent ?)?\}[ \t]*$)", re.M)
MATH_SPAN = re.compile(r'<span class="math (inline|display)">\\[\(\[](.*?)\\[\)\]]</span>', re.S)
# An inline formula with the text glued to it, such as "$k$-regular" or "$h$,", so that no line breaks there.
GLUED = re.compile(r'([^\s<>]*)(<span class="katex">(?:(?!</span>).)*?</span>)([^\s<>]*)', re.S)
MATH_TOKEN = re.compile(r'<(mi|mn|mo|mtext|ms)([^<>]*?)\smathvariant="([^"]+)"([^<>]*)>([^<>]*)</\1>')
KIND_NAMES = {"section": "Section", "subsection": "Section", "table": "Table", "figure": "Figure", "appendix": "Appendix"}
# First code point of A, a and 0 in each style of the Mathematical Alphanumeric Symbols block. Browsers
# that follow MathML Core draw only mathvariant="normal", so styled letters are written as these
# characters; a styled character outside this table makes its fragment fall back to LaTeX source.
STYLED = {
    "bold": (0x1D400, 0x1D41A, 0x1D7CE), "italic": (0x1D434, 0x1D44E, None),
    "bold-italic": (0x1D468, 0x1D482, None), "script": (0x1D49C, 0x1D4B6, None),
    "bold-script": (0x1D4D0, 0x1D4EA, None), "fraktur": (0x1D504, 0x1D51E, None),
    "double-struck": (0x1D538, 0x1D552, 0x1D7D8), "bold-fraktur": (0x1D56C, 0x1D586, None),
    "sans-serif": (0x1D5A0, 0x1D5BA, 0x1D7E2), "bold-sans-serif": (0x1D5D4, 0x1D5EE, 0x1D7EC),
    "sans-serif-italic": (0x1D608, 0x1D622, None), "sans-serif-bold-italic": (0x1D63C, 0x1D656, None),
    "monospace": (0x1D670, 0x1D68A, 0x1D7F6),
}
# Letters that Unicode placed in Letterlike Symbols instead of the block above.
STYLED_HOLES = {
    ("italic", "h"): "\u210e", ("script", "B"): "\u212c", ("script", "E"): "\u2130", ("script", "F"): "\u2131",
    ("script", "H"): "\u210b", ("script", "I"): "\u2110", ("script", "L"): "\u2112", ("script", "M"): "\u2133",
    ("script", "R"): "\u211b", ("script", "e"): "\u212f", ("script", "g"): "\u210a", ("script", "o"): "\u2134",
    ("fraktur", "C"): "\u212d", ("fraktur", "H"): "\u210c", ("fraktur", "I"): "\u2111", ("fraktur", "R"): "\u211c",
    ("fraktur", "Z"): "\u2128", ("double-struck", "C"): "\u2102", ("double-struck", "H"): "\u210d",
    ("double-struck", "N"): "\u2115", ("double-struck", "P"): "\u2119", ("double-struck", "Q"): "\u211a",
    ("double-struck", "R"): "\u211d", ("double-struck", "Z"): "\u2124",
}


@dataclass
class Item:
    id: str
    environment: str
    kind: str  # the printed name, such as Lemma
    title_tex: str
    label: str
    file: str
    begin: int
    end: int
    sha256: str
    tex: str
    source: str  # the whole source lines, as published
    section: int  # ordinal of the enclosing \section, 0 before the first one
    lean_names: list = field(default_factory=list)
    refs: list = field(default_factory=list)
    proof: dict | None = None  # file, begin, end, sha256, tex, source


def ordered_lines(paper: Path, root: str) -> list[tuple[str, int, str]]:
    """The document's lines in reading order, as (file, line number, text), following \\input."""
    out: list[tuple[str, int, str]] = []

    def visit(rel: str, depth: int) -> None:
        if depth > 20:
            raise ValueError(f"\\input nests too deep at {rel}")
        for number, line in enumerate((paper / rel).read_text(encoding="utf-8").split("\n"), start=1):
            out.append((rel, number, line))
            for match in INPUT.finditer(site_lean.code_part(line)):
                name = match.group(1).strip()
                target = name if name.endswith(".tex") else name + ".tex"
                if (paper / target).is_file():
                    visit(target, depth + 1)

    visit(root, 0)
    return out


def span_digest(lines: list[str]) -> str:
    """The sha256 of whole source lines, each ended by a newline (what ``sed -n 'a,bp'`` prints)."""
    return hashlib.sha256("".join(line + "\n" for line in lines).encode("utf-8")).hexdigest()


def _close(lines, start: int, env: str) -> int:
    """Index of the line that closes the environment opened on line ``start``."""
    depth = 0
    opening, closing = re.compile(r"\\begin\{" + re.escape(env) + r"\}"), re.compile(r"\\end\{" + re.escape(env) + r"\}")
    for i in range(start, len(lines)):
        code = site_lean.code_part(lines[i][2])
        depth += len(opening.findall(code)) - len(closing.findall(code))
        if depth <= 0:
            return i
    raise ValueError(f"{lines[start][0]}:{lines[start][1]}: \\begin{{{env}}} is never closed")


def _span(lines, first: int, last: int, env: str, opening: re.Pattern | None = None) -> dict:
    """File, lines, digest and source of an environment, with its optional argument and its body.

    ``opening`` matches the environment's opening up to its body, with the optional argument as group 1;
    by default ``\\begin{env}`` followed by the optional argument.
    """
    if lines[first][0] != lines[last][0]:
        raise ValueError(f"{lines[first][0]}:{lines[first][1]}: \\begin{{{env}}} ends in another file")
    raw = [lines[i][2] for i in range(first, last + 1)]
    code = "\n".join(site_lean.code_part(line) for line in raw)
    opening = (opening or re.compile(r"\\begin\{" + re.escape(env) + r"\}" + OPTIONAL)).search(code)
    closing = code.rfind("\\end{" + env + "}")
    return {"file": lines[first][0], "begin": lines[first][1], "end": lines[last][1],
            "title": opening.group(1) or "", "tex": code[opening.end():closing],
            "sha256": span_digest(raw), "source": "\n".join(raw)}


def _braced(text: str, start: int) -> str | None:
    """The contents of the brace group that opens at ``text[start]``."""
    depth, j = 0, start
    while j < len(text):
        if text[j] == "\\":
            j += 2
            continue
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1:j]
        j += 1
    return None


def _marks(paper: Path, files: set[str]) -> list[tuple[str, str, int, int]]:
    """Every marked passage as (Lean name, file, line of the begin marker, line of the end marker)."""
    found = []
    for rel in sorted(files):
        stack = []
        for number, line in enumerate((paper / rel).read_text(encoding="utf-8").split("\n"), start=1):
            match = site_lean.MARKER.match(line)
            if match and match.group("name"):
                stack.append((match.group("name"), number))
            elif match and stack:
                name, begin = stack.pop()
                found.append((name, rel, begin, number))
    return found


def _refs(*texts: str) -> list[str]:
    refs: list[str] = []
    for text in texts:
        for match in REF.finditer(text):
            for target in (t.strip() for t in match.group(2).split(",")):
                if target and target not in refs:
                    refs.append(target)
    return refs


def extract(paper: Path, root: str, kinds: tuple[str, ...] = ()) -> dict:
    """The numbered results of the paper, their proofs and sections, the macro table and the problems.

    ``paper`` is the filtered copy: line numbers and digests refer to the public text. ``kinds`` are the numbered
    environments that the author lists; where the preamble declares one of them not at all, the document class or a
    .sty file does, and its printed name is taken to be its own, with a capital. A theorem that
    thmtools' ``restatable`` prints twice is the environment it names, where it stands; the second print,
    ``\\macro*``, is not another result.
    """
    lines = ordered_lines(paper, root)
    start = next((i for i, l in enumerate(lines) if "\\begin{document}" in site_lean.code_part(l[2])), None)
    if start is None:
        raise ValueError(f"{root} has no \\begin{{document}}")
    preamble = [l[2] for l in lines[:start]]
    preamble_code = "\n".join(site_lean.code_part(l) for l in preamble)
    envs = {m.group(1): m.group(2).strip() for m in NEWTHEOREM.finditer(preamble_code)}
    for m in DECLARETHEOREM.finditer(preamble_code):
        named = DECLARED_NAME.search(m.group(1) or "")
        for env in (e.strip() for e in m.group(2).split(",")):
            if env:
                envs.setdefault(env, ((named.group(1) or named.group(2) or "").strip() if named else "")
                                or env[:1].upper() + env[1:])
    for env in kinds:
        envs.setdefault(env, env[:1].upper() + env[1:])
    macros = [l.strip() for l in preamble if MACRO_LINE.match(site_lean.code_part(l))
              and site_lean.code_part(l).count("{") == site_lean.code_part(l).count("}")]
    problems: list[str] = []  # make the build fail
    notes: list[str] = []  # are listed on the checks page
    if not envs:
        problems.append("the preamble defines no numbered theorem environment with \\newtheorem")
    begin = re.compile(r"\\begin\{(" + "|".join(map(re.escape, sorted(envs))) + r")\}") if envs else None
    proof_begin = re.compile(r"\\begin\{proof\}" + OPTIONAL)
    proofs = []  # (line index, optional argument) of every proof
    for i in range(start, len(lines)):
        match = proof_begin.search(site_lean.code_part(lines[i][2]))
        if match:
            proofs.append((i, match.group(1) or ""))
    items: list[Item] = []
    again: dict[str, Item] = {}  # by the \macro that prints it a second time
    repetitions: dict[int, Item] = {}  # by the line where a labelled restatement ends
    section_titles: list[str] = []
    i = start
    while i < len(lines):
        code = site_lean.code_part(lines[i][2])
        repeat = RESTATED.search(code)
        if not repeat and r"\begin{restated}" in code:
            problems.append(f"{lines[i][0]}:{lines[i][1]}: a restatement needs the original label")
        if repeat:
            where = f"{lines[i][0]}:{lines[i][1]}"
            try:
                last = _close(lines, i, "restated")
                body = _span(lines, i, last, "restated", RESTATED)["tex"]
            except ValueError as error:
                problems.append(str(error))
                i += 1
                continue
            original = next((it for it in items if it.label == repeat[1]), None)
            if not original:
                problems.append(f"{where}: unknown earlier statement {repeat[1]}")
            elif LABEL.sub("", body).split() != LABEL.sub("", original.tex).split():
                problems.append(f"{where}: restatement differs from {repeat[1]}")
            else:
                repetitions[last] = original
            i = last + 1
            continue
        for match in SECTION.finditer(code):
            following = "\n".join([code] + [site_lean.code_part(l[2]) for l in lines[i + 1:i + 6]])
            section_titles.append((_braced(following, match.end() - 1) or "").strip())
        match = begin.search(code) if begin else None
        restated = None if match or not envs else RESTATABLE.search(code)
        if restated and restated.group(2) not in envs:
            restated = None
        if not match and not restated:
            i += 1
            continue
        env = match.group(1) if match else restated.group(2)
        outer = env if match else "restatable"
        try:
            last = _close(lines, i, outer)
            statement = _span(lines, i, last, outer, None if match else RESTATABLE)
        except ValueError as error:
            problems.append(str(error))
            i += 1
            continue
        label = LABEL.search(statement["tex"])
        label = label.group(1) if label else ""
        if label and not ID.fullmatch(label):
            notes.append(f"{statement['file']}:{statement['begin']}: label {label} has characters outside "
                            "A-Z, a-z, 0-9, '_', '.', ':' and '-'")
        item = Item(id=label if ID.fullmatch(label) else f"{env}-{len(items) + 1}", environment=env,
                    kind=envs[env], title_tex=statement["title"], label=label, file=statement["file"],
                    begin=statement["begin"], end=statement["end"], sha256=statement["sha256"],
                    tex=statement["tex"], source=statement["source"], section=len(section_titles))
        items.append(item)
        if restated:
            again[restated.group(3)] = item
        i = last + 1
    by_label = {item.label: item for item in items if item.label}
    for index, argument in proofs:
        named = [t for t in _refs(argument) if t in by_label]
        before = index - 1
        while before >= start and not site_lean.code_part(lines[before][2]).strip():
            before -= 1
        if before in repetitions:
            owner = repetitions[before]
            if named and named[0] != owner.label:
                problems.append(f"{lines[index][0]}:{lines[index][1]}: conflicting proof of {owner.label}")
                continue
        elif named:
            owner = by_label[named[0]]
        else:
            second = re.fullmatch(r"\s*\\(\w+)\*?\s*", site_lean.code_part(lines[before][2]))
            owner = again.get(second[1]) if second else next(
                (it for it in items if it.file == lines[before][0] and it.end == lines[before][1]), None)
        if owner is None:
            continue
        if owner.proof is not None:
            if owner in repetitions.values():
                problems.append(f"{lines[index][0]}:{lines[index][1]}: duplicate proof of {owner.label}")
            continue
        try:
            owner.proof = _span(lines, index, _close(lines, index, "proof"), "proof")
        except ValueError as error:
            problems.append(str(error))
    marks = _marks(paper, {l[0] for l in lines})
    for item in items:
        item.lean_names = sorted({name for name, rel, b, e in marks if rel == item.file and b <= item.end and e >= item.begin})
        item.refs = [t for t in _refs(item.tex, (item.proof or {}).get("tex", "")) if t != item.label]
    seen: set[str] = set()
    for item in items:
        if not item.label:
            notes.append(f"{item.file}:{item.begin}: a {item.environment} without \\label")
        elif item.label in seen:
            problems.append(f"{item.file}:{item.begin}: label {item.label} is used twice")
        seen.add(item.label)
    return {"items": items, "envs": envs, "macros": macros, "section_titles": section_titles, "problems": problems,
            "notes": notes}


def read_aux(aux: str, bbl: str = "") -> dict:
    """Labels (kind, number, page), citation numbers and the numbered sections, from LaTeX's files."""
    labels: dict[str, tuple[str, str, int]] = {}
    for m in PLAIN_LABEL.finditer(aux):
        labels[m.group(1)] = ((m.group(4) or "").lower(), re.sub(r"\s*~", " ", m.group(2)), int(m.group(3)))
    for m in CREF_LABEL.finditer(aux):
        labels[m.group(1)] = (m.group(2), re.sub(r"\s*~", " ", m.group(3)), int(m.group(4)))
    cites = {m.group(1): m.group(2) for m in BIBCITE.finditer(aux)}
    if not cites and bbl:
        first = bbl.split("\\datalist", 2)
        cites = {key: str(n) for n, key in enumerate(BBL_ENTRY.findall(first[1] if len(first) > 1 else bbl), start=1)}
    sections = [(m.group(1) or m.group(2), int(m.group(3)), (m.group(4) or "section").capitalize())
                for m in TOC.finditer(aux)]
    return {"labels": labels, "cites": cites, "sections": sections, "anchors": label_anchors(aux)}


def label_anchors(aux: str) -> dict[str, str]:
    """The anchor of each label, the 4th field of its \\newlabel. The fields are brace groups, read with their
    nested braces: the 3rd, the title, may hold a command with an argument, such as \\cite {x}."""
    anchors = {}
    for match in LABEL_START.finditer(aux):
        j, fields = match.end(), []
        while len(fields) < 4 and aux.startswith("{", j):
            body = _braced(aux, j)
            if body is None:
                break
            fields.append(body)
            j += len(body) + 2
        if len(fields) == 4 and fields[3]:
            anchors[match.group(1)] = fields[3]
    return anchors


def pdf_pages(aux: dict, pdf: Path, timeout: int) -> dict[str, int]:
    """The page of ``pdf`` each label's anchor is on, read with `pdfinfo -dests`; a label without one has none."""
    out = subprocess.run(["pdfinfo", "-dests", str(pdf)], check=True, capture_output=True, timeout=timeout)
    pages = {name: int(page) for page, name in DESTINATION.findall(out.stdout.decode("utf-8", "replace"))}
    return {label: pages[anchor] for label, anchor in aux["anchors"].items() if anchor in pages}


def pdf_page(aux: dict, label: str) -> int:
    """The page of the PDF, counted from 1, that a label points to; 0 when it has no anchor there."""
    return aux.get("pdf_pages", {}).get(label, 0)


# Kinds of labels that are not numbered results: hyperref anchor types and cleveref types, in lower case.
NOT_RESULTS = {"equation", "ams", "align", "gather", "multline", "section", "subsection", "subsubsection",
               "paragraph", "subparagraph", "chapter", "part", "appendix", "figure", "table", "subfigure",
               "subtable", "footnote", "hfootnote", "mpfootnote", "enumi", "enumii", "enumiii", "enumiv", "item",
               "page", "line", "lstnumber", "lstlisting", "listing", "algorithm", "algocf", "cite", "doc", "",
               "subequation", "subequations", "eitem", "step", "ovstep"}


def aux_mismatches(found: dict, aux: dict) -> tuple[list[str], list[str]]:
    """What the .aux file says that the extraction from the source did not find; (problems, notes).

    Problems: a label of a numbered result in the .aux that no extracted result holds, and an extracted
    result whose label is, by the .aux, the label of another kind (the first \\label in the statement then
    belongs to, say, an equation). Notes: labels of kinds the extraction does not read."""
    envs = {env.lower() for env in found["envs"]}
    extracted = {item.label: item for item in found["items"] if item.label}
    problems, unknown = [], {}
    for item in extracted.values():
        kind = aux["labels"].get(item.label, ("", "", 0))[0]
        if kind and kind not in envs:
            problems.append(f"{item.label} is a label of kind {kind} in the .aux file, not of the "
                            f"{item.environment} it stands in")
    missing = sorted(label for label, (kind, _, _) in aux["labels"].items()
                     if kind in envs and label not in extracted and not label.endswith("@cref"))
    if missing:
        problems.append("numbered results in the .aux file that the source extraction did not find: "
                        + ", ".join(missing))
    for label, (kind, _, _) in aux["labels"].items():
        if kind not in envs and kind not in NOT_RESULTS and label not in extracted:
            unknown.setdefault(kind, []).append(label)
    notes = [f"labels of kind {kind}, which the visual view does not read: {', '.join(sorted(labels)[:5])}"
             for kind, labels in sorted(unknown.items())]
    return problems, notes


def ref_text(target: str, aux: dict, envs: dict[str, str], items: dict[str, Item]) -> str:
    kind, number, _ = aux["labels"].get(target, ("", "?", 0))
    if kind == "equation":
        return f"({number})"
    if kind == "eitem":
        return f"Rule ({number})"
    if kind == "ovstep":
        return f"Step {number}"
    name = items[target].kind if target in items else envs.get(kind) or KIND_NAMES.get(kind, kind.capitalize())
    return f"{name} {number}".strip()


def prepare(tex: str, aux: dict, envs: dict[str, str], items: dict[str, Item], item_href, page_href) -> str:
    """The fragment with comments and labels removed and references and citations printed as in the PDF.

    ``item_href(label)`` and ``page_href(page)`` give the link targets.
    """
    tex = "\n".join(site_lean.code_part(line) for line in tex.split("\n"))
    tex = LABEL.sub("", tex)
    # This command only moves the proof-end symbol in the printed article.
    tex = re.sub(r"\\qedhere(?![A-Za-z@])", "", tex)

    def ref(m: re.Match) -> str:
        parts = []
        for target in (t.strip() for t in m.group(2).split(",") if t.strip()):
            kind, number, _ = aux["labels"].get(target, ("", "?", 0))
            page = pdf_page(aux, target)
            if m.group(1) == "labelcref":
                text = f"({number})" if kind in {"part", "eitem", "equation"} else number
            elif m.group(1) == "ref":
                text = number
            elif m.group(1) == "eqref":
                text = f"({number})"
            else:
                text = ref_text(target, aux, envs, items)
            href = item_href(target) if target in items else (page_href(page) if page else "")
            parts.append(f"\\href{{{href}}}{{{text}}}" if href else text)
        return ", ".join(parts[:-1]) + (" and " if len(parts) > 1 else "") + parts[-1] if parts else ""

    def cite(m: re.Match) -> str:
        numbers = [aux["cites"].get(k.strip(), k.strip()) for k in m.group(2).split(",")]
        return "[" + ", ".join(numbers) + (f", {m.group(1)}" if m.group(1) else "") + "]"

    return CITE.sub(cite, REF.sub(ref, tex))


def pandoc_html(tex: str, macros: list[str], pandoc: str) -> tuple[str | None, list[str]]:
    """HTML of a fragment with its formulas left as TeX, or None and the commands pandoc kept raw."""
    source = "\n".join(macros) + "\n" + tex
    ast = subprocess.run([pandoc, "-f", "latex+raw_tex", "-t", "json"], input=source, capture_output=True,
                         text=True, encoding="utf-8", timeout=120)
    if ast.returncode != 0:
        return None, [ast.stderr.strip()[:300]]
    raw: list[str] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            if node.get("t") in ("RawInline", "RawBlock"):
                raw.append(node["c"][1])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(json.loads(ast.stdout).get("blocks", []))
    if raw:
        return None, raw
    out = subprocess.run([pandoc, "-f", "json", "-t", "html", "--mathjax", "--wrap=none"], input=ast.stdout,
                         capture_output=True, text=True, encoding="utf-8", timeout=120)
    if out.returncode != 0:
        return None, [out.stderr.strip()[:300]]
    return out.stdout, []


def _styled(char: str, variant: str) -> str | None:
    if (variant, char) in STYLED_HOLES:
        return STYLED_HOLES[(variant, char)]
    starts = STYLED.get(variant)
    if starts is None or not char.isascii():
        return None
    for first, base in (("A", starts[0]), ("a", starts[1]), ("0", starts[2])):
        if base is not None and 0 <= ord(char) - ord(first) < (10 if first == "0" else 26):
            return chr(base + ord(char) - ord(first))
    return None


def styled_letters(mathml: str) -> tuple[str, list[str]]:
    """Write styled letters as styled characters; the (variant, character) pairs that have none."""
    missing: list[str] = []

    def fix(m: re.Match) -> str:
        tag, before, variant, after, text = m.groups()
        if variant == "normal":
            return m.group(0)
        out = []
        for char in html.unescape(text):
            styled = _styled(char, variant)
            if styled is None:
                missing.append(f"{variant} {char!r}")
                return m.group(0)
            out.append(styled)
        return f"<{tag}{before}{after}>{html.escape(''.join(out), quote=False)}</{tag}>"

    return MATH_TOKEN.sub(fix, mathml), missing


def render_math(fragments: dict[str, str], node_modules: Path, work: Path, timeout: int) -> tuple[dict[str, str], dict[str, str]]:
    """Replace the formulas of every fragment by KaTeX MathML; a fragment with a failing formula is set apart."""
    node = shutil.which("node")
    if node is None:
        raise ValueError("node is not on PATH; KaTeX needs Node.js")
    formulas = {}
    for key, value in fragments.items():
        for index, m in enumerate(MATH_SPAN.finditer(value)):
            formulas[f"{key}#{index}"] = {"tex": html.unescape(m.group(2)), "display": m.group(1) == "display"}
    source, target = work / "katex-in.json", work / "katex-out.json"
    source.write_text(json.dumps(formulas), encoding="utf-8")
    result = subprocess.run([node, str(site_build.ASSETS / "katex.mjs"), str(node_modules), str(source), str(target)],
                            capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    if result.returncode != 0:
        raise ValueError(f"katex.mjs failed: {result.stderr[-1500:]}")
    rendered = json.loads(target.read_text(encoding="utf-8"))
    out, failed = {}, {}
    for key, value in fragments.items():
        count = len(MATH_SPAN.findall(value))
        errors = [rendered[f"{key}#{i}"]["error"] for i in range(count) if "error" in rendered[f"{key}#{i}"]]
        if errors:
            failed[key] = f"KaTeX: {errors[0]}"
            continue
        counter = iter(range(count))
        text, missing = styled_letters(MATH_SPAN.sub(lambda m: rendered[f"{key}#{next(counter)}"]["html"], value))
        left = re.search(r'mathvariant="(?!normal")([^"]+)"', text)
        if missing or left:
            failed[key] = "no styled character for " + ", ".join(sorted(set(missing)) or [left.group(1)])
            continue
        out[key] = GLUED.sub(lambda m: f'<span class="nobreak">{m.group(0)}</span>' if m.group(1) or m.group(3)
                             else m.group(0), text)
    return out, failed


def lean_label(names: list[str], verification: dict | None) -> str:
    """The badge of a result: Lean, Lean, partial or Lean, check failed; empty without Lean names."""
    if not names:
        return ""
    entries = {entry["lean_name"]: entry for kind in ("declarations", "theorems")
               for entry in (verification or {}).get(kind, [])}
    checks = [entries.get(name, {}).get("checks", []) for name in names]
    if any(c["result"] in ("failed", "rejected") for part in checks for c in part):
        return "Lean, check failed"
    complete = all(part and all(c["result"] in ("passed", "accepted") for c in part) for part in checks)
    return "Lean" if complete else "Lean, partial"


def uses(found: dict) -> list[tuple[str, str, str]]:
    """Arrows from \\ref commands as (used result, using result, "proof" or "statement"); they are not checked."""
    by_label = {item.label: item for item in found["items"] if item.label}
    arrows: list[tuple[str, str, str]] = []
    for item in found["items"]:
        for kind, text in (("proof", (item.proof or {}).get("tex", "")), ("statement", item.tex)):
            for target in _refs(text):
                used = by_label.get(target)
                if used is None or used is item or any(a[:2] == (used.id, item.id) for a in arrows):
                    continue
                arrows.append((used.id, item.id, kind))
    return arrows


def _dot_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _plain(fragment: str | None, fallback: str) -> str:
    if not fragment:
        return fallback
    fragment = re.sub(r"<annotation\b.*?</annotation>", "", fragment, flags=re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", fragment)).split())


def graph_dot(found: dict, aux: dict, done: dict[str, str], arrows: list[tuple[str, str, str]]) -> str:
    """The Graphviz source of the map: one box per result and the arrows of ``uses``. Sections are not drawn as
    frames, which crossed many arrows; the list of results below the drawing keeps them."""
    # Kinds, never check results, set the colours; the values are those of the site's stylesheet.
    colours = {"theorem": "#1f2328", "corollary": "#1f2328", "definition": "#0b5cad"}
    lines = ["digraph results {",
             # Left to right keeps the drawing about as wide as a screen; the spacing is chosen by eye.
             '  graph [rankdir=LR, nodesep=0.12, ranksep=0.3];',
             '  node [shape=box, style=rounded, fontname="sans-serif", fontsize=11, height=0.3, color="#59636e"];',
             '  edge [color="#59636e", arrowsize=0.6];']
    for item in found["items"]:
        number = aux["labels"].get(item.label, ("", "", 0))[1] if item.label else ""
        name = f"{item.kind} {number}".strip()
        title = _plain(done.get(f"{item.id}/title"), item.title_tex)
        colour = colours.get(item.environment, "#59636e")
        url = f"r/{result_dir(item.id)}/index.html"
        lines.append(f"  {_dot_string(item.id)} [label={_dot_string(name)}, URL={_dot_string(url)}, "
                     f"tooltip={_dot_string(f'{name} ({title})' if title else name)}, color={_dot_string(colour)}];")
    for used, user, kind in arrows:
        style = " [style=dashed]" if kind == "statement" else ""
        lines.append(f"  {_dot_string(used)} -> {_dot_string(user)}{style};")
    lines.append("}")
    return "\n".join(lines) + "\n"


def graph_svg(source: str, dot: str, timeout: int = 120) -> str:
    """The SVG that Graphviz draws, without its XML prologue, to be placed inside the page."""
    result = subprocess.run([dot, "-Tsvg"], input=source, capture_output=True, text=True, encoding="utf-8",
                            timeout=timeout)
    if result.returncode != 0:
        raise ValueError(f"dot failed: {result.stderr[-800:]}")
    svg = result.stdout[result.stdout.index("<svg"):]
    if re.search(r"\sstyle=|<script|<foreignObject", svg):
        raise ValueError("the drawing has inline styles, scripts or foreign objects")
    return re.sub(r"<!--.*?-->\s*", "", svg, flags=re.S).strip()


# Pages. Paths: visual/index.html (map), visual/r/<result_dir(id)>/index.html (a result),
# visual/checks/index.html.


def result_dir(item_id: str) -> str:
    """The directory of a result's page under visual/r/: its id written as site_build.safe_name writes the
    names of the Lean pages, because Windows paths cannot hold the ':' of labels such as thm:main."""
    return site_build.safe_name(item_id)


def convert(found: dict, aux: dict, macros: list[str], pandoc: str, node_modules: Path, work: Path,
            timeout: int) -> tuple[dict[str, str], dict[str, str]]:
    """HTML of every title, statement, proof and section title, keyed ``<id>/<part>``; the failures."""
    items = {item.label: item for item in found["items"] if item.label}
    pieces: dict[str, str] = {}
    for item in found["items"]:
        if item.title_tex:
            pieces[f"{item.id}/title"] = item.title_tex
        pieces[f"{item.id}/statement"] = item.tex
        if item.proof:
            pieces[f"{item.id}/proof"] = item.proof["tex"]
    for n, title in enumerate(found["section_titles"], start=1):
        pieces[f"section-{n}/title"] = title
    converted, failed = {}, {}
    for key, tex in pieces.items():
        # Links are written from a result page (visual/r/<id>/); the map rewrites them for its depth.
        prepared = prepare(tex, aux, found["envs"], items,
                           lambda label: f"../{result_dir(items[label].id)}/index.html",
                           lambda page: f"../../../paper.pdf#page={page}")
        out, raw = pandoc_html(prepared, macros, pandoc)
        if out is None:
            failed[key] = "pandoc kept LaTeX it does not convert: " + ", ".join(raw[:3])
        else:
            converted[key] = out
    done, math_failed = render_math(converted, node_modules, work, timeout)
    failed.update(math_failed)
    return done, failed


def changes_html(text: str, pdf_name: str, meta: dict, pandoc: str, node_modules: Path, work: Path, timeout: int) -> str:
    """paper/CHANGES.md as HTML for its page, which says under the heading where the text comes from. Its links are
    relative to paper/: one to the PDF ``pdf_name`` leads to the PDF of the site, any other to the file in the
    repository at the commit of the pages, or nowhere without one."""
    # GitHub reads $$...$$ inside a line as a formula of the sentence, pandoc as a display. Code stays as it is.
    text = re.sub(r"(?ms)^(```|~~~).*?^\1[ \t]*$|(`+)(?!`).*?(?<!`)\2(?!`)|^[ \t]*\$\$[^$\n]+\$\$[ \t]*$|\$\$([^$\n]+)\$\$",
                  lambda m: f"${m[3].strip()}$" if m[3] else m[0], text)
    made = subprocess.run([pandoc, "-f", "gfm+tex_math_dollars", "-t", "html", "--mathjax", "--wrap=none"],
                          input=text, capture_output=True, text=True, encoding="utf-8", timeout=120)
    if made.returncode != 0:
        raise ValueError(f"pandoc failed: {made.stderr.strip()[:300]}")
    done, failed = render_math({"changes": made.stdout}, node_modules, work, timeout)
    if failed:
        raise ValueError(failed["changes"])

    def link(m: re.Match) -> str:
        target, _, fragment = html.unescape(m.group(1)).partition("#")
        if not target or site_build.URL_SCHEME.match(target):
            return m.group(0)
        # On GitHub a link that begins with a slash starts at the root of the repository.
        path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join("paper", target))
        url = "paper.pdf" if path == f"paper/{pdf_name}" else site_build.source_link(meta, path, None, None)
        return (f'<a href="{site_build.esc(url + ("#" + fragment if fragment else ""))}"{m.group(2)}>{m.group(3)}</a>'
                if url else m.group(3))

    page = re.sub(r'<a href="([^"]*)"([^>]*)>(.*?)</a>', link, done["changes"], flags=re.S)
    url = site_build.source_link(meta, "paper/CHANGES.md", None, None)
    origin = f'<a href="{site_build.esc(url)}">paper/CHANGES.md</a>' if url else "paper/CHANGES.md"
    return page.replace("</h1>", f'</h1>\n<p class="facts">From {origin} in the repository of the paper.</p>', 1)


def _inline(fragment: str) -> str:
    """A one-paragraph fragment without its <p> wrapper, for headings and lists."""
    match = re.fullmatch(r"\s*<p>(.*)</p>\s*", fragment, re.S)
    return match.group(1) if match and "<p>" not in match.group(1) else fragment


def fragments_on_pages(site: Path, found: dict, done: dict[str, str]) -> list[str]:
    """Read every result page back and list each converted fragment that it does not show as converted: the
    statement and the proof byte for byte, the titles of the result and its section as they are set inline."""
    problems = []
    for item in found["items"]:
        path = site / "visual" / "r" / result_dir(item.id) / "index.html"
        page = path.read_text(encoding="utf-8") if path.is_file() else ""
        if not page:
            problems.append(f"{item.id}: no page")
            continue
        for part in ("statement", "proof"):
            fragment = done.get(f"{item.id}/{part}")
            if fragment is not None and fragment not in page:
                problems.append(f"{item.id}: the page does not show its {part} as converted")
        titles = [("title", done.get(f"{item.id}/title"))]
        if item.section:
            titles.append(("section title", done.get(f"section-{item.section}/title")))
        for part, fragment in titles:
            if fragment is not None and _inline(fragment) not in page:
                problems.append(f"{item.id}: the page does not show its {part} as converted")
    return problems


def _relink(fragment: str, up: str) -> str:
    """Rewrite the links of a fragment written for a result page to a page ``up`` below the site root."""
    fragment = fragment.replace('href="../../../', f'href="{up}')
    return re.sub(r'href="\.\./([^"/]+)/index\.html"', lambda m: f'href="{up}visual/r/{m.group(1)}/index.html"', fragment)


def _fallback(item_part: str, tex: str, reason: str, printed: int, pdf: int, up: str) -> str:
    where = f' <a href="{up}paper.pdf#page={pdf}">See it as printed on page {printed}</a>.' if pdf else ""
    why = f" ({site_build.esc(reason)})" if reason else ""
    return (f'<div class="fallback"><p class="note">This {item_part} could not be shown as HTML{why}; '
            f'its LaTeX source follows.{where}</p>'
            f"<pre><code>{site_build.esc(tex.strip())}</code></pre></div>")


def _source_details(span: dict, meta: dict, what: str) -> str:
    path = f"paper/{span['file']}"
    url = site_build.source_link(meta, path, span["begin"], span["end"])
    at = f' at commit <a href="{site_build.esc(url)}">{site_build.esc(meta["commit"][:12])}</a>' if url else ""
    return (f'<details class="tex-source"><summary>TeX source of the {what}</summary>'
            f'<p class="facts">{site_build.esc(path)}, lines {span["begin"]}–{span["end"]}{at}. '
            f'sha256 of these lines: <code>{span["sha256"]}</code></p>'
            f"<pre><code>{site_build.esc(span['source'])}</code></pre></details>")


def _heading(item: Item, aux: dict, done: dict[str, str]) -> str:
    number = aux["labels"].get(item.label, ("", "", 0))[1] if item.label else ""
    name = site_build.esc(f"{item.kind} {number}".strip())
    if not item.title_tex:
        return name
    title = done.get(f"{item.id}/title")
    title = _inline(title) if title else site_build.esc(item.title_tex)
    return f'{name} <span class="result-title">({title})</span>'


def _marks_for(item: Item, marks: list[dict], verification: dict | None) -> list[dict]:
    """Prefer a comparator theorem, preserving source order within each group."""
    main = {t["lean_name"] for t in (verification or {}).get("theorems", [])}
    matching = [m for m in marks if m["file"] == item.file and m["begin_line"] <= item.end
                and m["end_line"] >= item.begin]
    return sorted(matching, key=lambda m: m.get("name") not in main)


def map_page(found: dict, aux: dict, done: dict[str, str], meta: dict, verification: dict | None,
             svg: str = "", arrows: list[tuple[str, str, str]] = ()) -> str:
    up = "../"
    groups: dict[int, list[Item]] = {}
    for item in found["items"]:
        groups.setdefault(item.section, []).append(item)
    parts = [f'<p class="kind">Visual companion</p><h1>{site_build.esc(meta["title"])}</h1>',
             f'<p class="facts">{site_build.counted(len(found["items"]), "numbered result")} in '
             f'{site_build.counted(len(found["section_titles"]), "section")} · '
             '<a href="checks/index.html">What was checked</a></p>',
             '<p class="meaning">Statements and proofs on these pages are quoted from the LaTeX source of the '
             'paper; nothing is retyped.</p>']
    if svg:
        names = {}
        for item in found["items"]:
            number = aux["labels"].get(item.label, ("", "", 0))[1] if item.label else ""
            names[item.id] = f"{item.kind} {number}".strip()
        listed = "".join(f'<li><a href="r/{result_dir(u)}/index.html">{site_build.esc(names[u])}</a> → '
                         f'<a href="r/{result_dir(v)}/index.html">{site_build.esc(names[v])}</a> '
                         f'<span class="note">({"proof" if k == "proof" else "statement"})</span></li>'
                         for u, v, k in arrows)
        parts.append('<figure class="graph"><figcaption>An arrow from A to B means that the proof of B (solid line) '
                     'or its statement (dashed line) refers to A with <code>\\ref</code>. The arrows are taken from '
                     'the source and are not checked: a reference is not always a use.</figcaption>'
                     f'<div class="graph-scroll">{svg}</div>'
                     f'<details><summary>The {site_build.counted(len(arrows), "arrow")} as a list</summary>'
                     f'<ul>{listed}</ul></details>'
                     '</figure>')
    for ordinal in sorted(groups):
        if ordinal == 0:
            heading = "Before the first section"
        else:
            number = aux["sections"][ordinal - 1][0] if ordinal - 1 < len(aux["sections"]) else ""
            title = done.get(f"section-{ordinal}/title")
            title = _relink(_inline(title), up) if title else site_build.esc(found["section_titles"][ordinal - 1])
            heading = f"{site_build.esc(number)} {title}".strip()
        boxes = []
        for item in groups[ordinal]:
            badge = lean_label(item.lean_names, verification)
            badge_html = f' <span class="badge lean">{site_build.esc(badge)}</span>' if badge else ""
            heading_html = re.sub(r"<a\b[^>]*>(.*?)</a>", r"\1", _heading(item, aux, done))
            boxes.append(f'<li><a class="result env-{site_build.esc(item.environment)}" '
                         f'href="r/{result_dir(item.id)}/index.html">{heading_html}{badge_html}</a></li>')
        parts.append(f'<section class="map-section"><h2>{heading}</h2><ol class="map">{"".join(boxes)}</ol></section>')
    return site_build.frame(f"Visual companion · {meta['title']}", "\n".join(parts), meta=meta, depth=1,
                            current="visual")


def item_page(item: Item, found: dict, aux: dict, done: dict[str, str], failed: dict[str, str], marks: list[dict],
              meta: dict, verification: dict | None) -> str:
    up = "../../../"
    items = {i.label: i for i in found["items"] if i.label}
    page = aux["labels"].get(item.label, ("", "", 0))[2] if item.label else 0
    pdf = pdf_page(aux, item.label) if item.label else 0
    badge = lean_label(item.lean_names, verification)
    badges = f'<span class="badge">{site_build.esc(item.kind)}</span>'
    if badge:
        badges += f' <span class="badge lean">{site_build.esc(badge)}</span>'
    section = ""
    if item.section:
        number, _, word = aux["sections"][item.section - 1] if item.section - 1 < len(aux["sections"]) else ("", 0, "Section")
        title = done.get(f"section-{item.section}/title")
        title = _inline(title) if title else site_build.esc(found["section_titles"][item.section - 1])
        section = f"{word} {site_build.esc(number)}, {title}"
    facts = [section] if section else []
    if page:
        facts.append(f"page {page}")
    parts = [f'<p class="badges">{badges}</p>', f"<h1>{_heading(item, aux, done)}</h1>",
             f'<p class="facts">{" · ".join(facts)}</p>']
    statement = done.get(f"{item.id}/statement")
    parts.append('<div class="statement">' + (statement if statement is not None else
                 _fallback("statement", item.tex, failed.get(f"{item.id}/statement", ""), page, pdf, up)) + "</div>")
    links = []
    matching = _marks_for(item, marks, verification)
    if matching:
        links.append(f'<a href="{up}lean/index.html#m{matching[0]["number"]}">As printed, with its Lean card</a>')
    elif pdf:
        links.append(f'<a href="{up}lean/index.html#p{pdf}">As printed</a>')
    if pdf:
        links.append(f'<a href="{up}paper.pdf#page={pdf}">PDF page {pdf}</a>')
    if links:
        parts.append(f'<p class="actions">{" · ".join(links)}</p>')
    parts.append(_source_details({"file": item.file, "begin": item.begin, "end": item.end, "sha256": item.sha256,
                                  "source": item.source}, meta, "statement"))
    parts.append("<h2>Lean</h2>")
    if item.lean_names:
        cards = []
        for name in item.lean_names:
            lines = "".join(f"<li>{site_build.esc(line)}</li>" for line in site_build.check_lines(name, verification))
            jumps = [f'<a href="{up}lean/index.html#m{m["number"]}">Passage {m["number"]}</a>'
                     for m in matching if m.get("name") == name]
            cards.append(f'<li class="lean-card"><a class="card-name" href="{up}lean/decl/'
                         f'{site_build.esc(site_build.page_file(name))}">{site_build.esc(name)}</a>'
                         f'<ul class="card-checks">{lines}</ul>' + " · ".join(jumps) + '</li>')
        parts.append('<p class="note">Lean declarations marked in this statement.</p>'
                     f'<ul class="lean-cards">{"".join(cards)}</ul>')
    else:
        parts.append('<p class="note">No Lean declaration is marked in this statement.</p>')
    parts.append("<h2>Proof</h2>")
    if item.proof:
        proof = done.get(f"{item.id}/proof")
        parts.append('<div class="proof">' + (proof if proof is not None else
                     _fallback("proof", item.proof["tex"], failed.get(f"{item.id}/proof", ""), 0, 0, up))
                     + "</div>")
        parts.append(_source_details(item.proof, meta, "proof"))
    else:
        parts.append('<p class="note">No proof environment follows this statement in the paper.</p>')
    parts.append("<h2>References</h2>")
    if item.refs:
        entries = []
        for target in item.refs:
            text = site_build.esc(ref_text(target, aux, found["envs"], items))
            if target in items:
                entries.append(f'<li><a href="../{result_dir(items[target].id)}/index.html">{text}</a></li>')
            else:
                ref_page, ref_pdf = aux["labels"].get(target, ("", "", 0))[2], pdf_page(aux, target)
                entries.append(f'<li><a href="{up}paper.pdf#page={ref_pdf}">{text}</a>, page {ref_page}</li>'
                               if ref_pdf else f"<li>{text}, page {ref_page}</li>" if ref_page
                               else f"<li>{text} (not found in the .aux file)</li>")
        parts.append('<p class="note">Taken from the <code>\\ref</code> commands of the statement and proof; '
                     f'not checked.</p><ul>{"".join(entries)}</ul>')
    else:
        parts.append('<p class="note">The statement and proof contain no <code>\\ref</code> command.</p>')
    title = re.sub(r"<[^>]+>", "", re.sub(r"<annotation\b.*?</annotation>", "", _heading(item, aux, done), flags=re.S))
    return site_build.frame(f"{html.unescape(title)} · {meta['title']}", "\n".join(parts), meta=meta, depth=3,
                            current="visual")


def _agree(count: int, one: str, many: str) -> str:
    """The words that agree with a count: ``one`` for 1, ``many`` otherwise."""
    return one if count == 1 else many


def _plural(word: str, count: int) -> str:
    if count == 1:
        return word
    return word[:-1] + "ies" if word.endswith("y") and word[-2:-1] not in "aeiou" else word + "s"


def checks_page(found: dict, failed: dict[str, str], meta: dict, verification: dict | None) -> str:
    """Summarise the checks using the numbers in the paper and the results of Verify."""
    items = found["items"]
    kinds: dict[str, int] = {}
    for item in items:
        kinds[item.kind] = kinds.get(item.kind, 0) + 1
    by_kind = ", ".join(f"{count} {_plural(kind.lower(), count)}" for kind, count in kinds.items())
    with_proof = sum(1 for item in items if item.proof)
    labels: dict[str, int] = {}
    for item in items:
        badge = lean_label(item.lean_names, verification)
        if badge:
            labels[badge] = labels.get(badge, 0) + 1
    badge_text = ", ".join(f"{labels.get(b, 0)} labelled “{b}”" for b in ("Lean", "Lean, partial", "Lean, check failed"))
    without, marked = len(items) - with_proof, sum(labels.values())
    proof_phrase = _agree(with_proof, "has a proof right after the statement or a proof that names it",
                          "have a proof right after the statement or a proof that names them")
    marked_phrase = _agree(marked, "has Lean declarations marked in its statement",
                           "have Lean declarations marked in their statement")
    commit = meta.get("commit")
    source = (f"its LaTeX source at commit {site_build.esc(commit)}" if commit
              else "the LaTeX source of a working copy that is not published")
    unconverted = "".join(f"<li>{site_build.esc(key)}: {site_build.esc(reason)}</li>" for key, reason in sorted(failed.items()))
    unlabelled = [f"{i.file}, line {i.begin}" for i in items if not i.label]
    parts = [
        '<p class="kind">Visual companion</p><h1>What was checked</h1>',
        "<h2>What these pages show</h2>",
        f"<p>These pages quote the statements and proofs of the paper from {source}. Nothing is "
        "retyped: each passage is read from the source when the site is built, and its page shows the file, the "
        "lines and the sha256 of those lines.</p>",
        f"<p>The paper has {site_build.counted(len(items), 'numbered result')}: {site_build.esc(by_kind)}. "
        f"{with_proof} {proof_phrase}; {without} {_agree(without, 'has', 'have')} none. "
        f"{marked} {marked_phrase}: {badge_text}.</p>",
        "<h2>Checks made when this site was built</h2><ul>",
        "<li>Every quoted statement and proof was read back from its page and compared with the source: the same "
        "lines, with the same sha256.</li>",
        "<li>Numbers and pages were read from the <code>.aux</code> file of this build of the paper; none was "
        "counted by the site.</li>",
        "<li>Passages that could not be shown as HTML appear as LaTeX source. Only statements with a known "
        f"PDF destination have a page link. Affected passages: {('<ul>' + unconverted + '</ul>') if unconverted else 'none.'}</li>",
        f"<li>Numbered results without a <code>\\label</code>: {site_build.esc('; '.join(unlabelled)) or 'none'}.</li>",
        "</ul>",
        "<h2>What these pages do not show</h2><ul>",
        "<li>They do not check that the paper is correct.</li>",
        "<li>The references listed on each page are taken from the <code>\\ref</code> commands of the source and "
        "are not checked.</li>",
        "<li>They do not explain the statements and proofs.</li>",
        "<li>A Lean label sums up the recorded checks of the declarations marked in the statement. “Lean” means "
        "that all of them passed; “Lean, partial” means that a check did not run or is missing; "
        f"“Lean, check failed” means that a check failed or the comparator rejected the proof. {site_build.esc(site_build.MEANING)}</li>",
        "<li>The program that builds the site compares these pages with the records of the checks; it cannot show "
        "that a check really took place.</li>",
        "</ul>",
    ]
    return site_build.frame(f"What was checked · {meta['title']}", "\n".join(parts), meta=meta, depth=2,
                            current="visual")


def write_pages(out: Path, *, found: dict, aux: dict, done: dict[str, str], failed: dict[str, str],
                marks: list[dict], meta: dict, verification: dict | None, svg: str = "",
                arrows: list[tuple[str, str, str]] = ()) -> list[str]:
    """Write the pages of /visual/ under ``out`` and return their paths, relative to ``out``."""
    written = []

    def put(relative: str, text: str) -> None:
        target = out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        written.append(relative)

    put("visual/index.html", map_page(found, aux, done, meta, verification, svg, arrows))
    for item in found["items"]:
        put(f"visual/r/{result_dir(item.id)}/index.html",
            item_page(item, found, aux, done, failed, marks, meta, verification))
    put("visual/checks/index.html", checks_page(found, failed, meta, verification))
    return written


# Reading the written pages back. This check compares what the pages show with the paper and the results of Verify,
# so that a page that differs from them, by a fault of the builder or by a later change of the files, fails the build.
SOURCE_BLOCK = re.compile(r'<details class="tex-source"><summary>TeX source of the (statement|proof)</summary>'
                          r'<p class="facts">paper/([^<]+?), lines (\d+)–(\d+).*?sha256 of these lines: '
                          r'<code>([0-9a-f]{64})</code></p><pre><code>(.*?)</code></pre></details>', re.S)
RESULT_LINK = re.compile(r'<a class="result env-[^"]*" href="r/([^"/]+)/index\.html">(.*?)</a>', re.S)
LEAN_BADGE = re.compile(r'<span class="badge lean">([^<]*)</span>')
RESULT_CARD = re.compile(r'<li class="lean-card"><a class="card-name"[^>]*>([^<]*)</a>'
                         r'<ul class="card-checks">(.*?)</ul>', re.S)
CARD_NAME = re.compile(r'<(?:a|span) class="card-name"[^>]*>([^<]*)</(?:a|span)>')
CARD_CHECKS = re.compile(r'<ul class="card-checks">(.*?)</ul>', re.S)
CARD_CODE = re.compile(r'<pre class="shiki[^"]*"[^>]*><code>(.*?)</code></pre>', re.S)
LIST_ITEM = re.compile(r"<li>(.*?)</li>", re.S)
FALLBACK = re.compile(r'<div class="fallback"><p class="note">This (statement|proof) could not be shown as HTML'
                      r'.*?</p><pre><code>(.*?)</code></pre></div>', re.S)
TAG = re.compile(r"<[^>]+>")


def expected_badge(names: list[str], verification: dict | None) -> str:
    """The badge the checks page defines for a result with these Lean names, derived from the records:
    "Lean, check failed" when a check failed or the comparator rejected the proof; "Lean" when every recorded
    check passed; "Lean, partial" otherwise; empty without names."""
    if not names:
        return ""
    theorems = {t["lean_name"]: t for t in (verification or {}).get("theorems", [])}
    others = {d["lean_name"]: d for d in (verification or {}).get("declarations", [])}
    records = [theorems.get(name) or others.get(name) or {} for name in names]
    results = {c["result"] for record in records for c in record.get("checks", [])}
    if results & {"failed", "rejected"}:
        return "Lean, check failed"
    if all(record.get("checks") for record in records) and results <= {"passed", "accepted"}:
        return "Lean"
    return "Lean, partial"


def _shown(fragment: str) -> str:
    return html.unescape(TAG.sub("", fragment))


def _fact(facts: dict, name: str) -> dict | None:
    if name in facts:
        return facts[name]
    for info in facts.values():
        for declaration in info.get("declarations", []) if info.get("kind") == "module" else []:
            if declaration.get("name") == name:
                return declaration
    return None


def pages_against_records(site: Path, public: Path, root: str, kinds: tuple[str, ...], facts: dict,
                          verification: dict | None) -> list[str]:
    """Read the written pages back and list where they differ from the records: the badge of every result on
    the map and on its page; every quoted TeX passage, in its source block or shown as LaTeX because it could
    not be shown as HTML, against the filtered paper in ``public`` (top-level file ``root``, numbered environments
    ``kinds`` as for ``extract``), and its sha256; the
    check results of every Lean card against verification.json; the statement on every card of /lean/ against
    the facts of the build. A passage shown as HTML is checked through its quoted source only. An empty list means
    that the pages agree with the records."""
    problems: list[str] = []
    boxes = {m.group(1): (LEAN_BADGE.search(m.group(2)) or [None, ""])[1]
             for m in RESULT_LINK.finditer((site / "visual" / "index.html").read_text(encoding="utf-8"))}
    for item in extract(public, root, kinds)["items"]:
        rid, directory = item.id, result_dir(item.id)
        page_path = site / "visual" / "r" / directory / "index.html"
        if not page_path.is_file():
            problems.append(f"{rid}: no page")
            continue
        page = page_path.read_text(encoding="utf-8")
        expected = expected_badge(item.lean_names, verification)
        shown = LEAN_BADGE.search(page)
        if (shown.group(1) if shown else "") != expected:
            problems.append(f"{rid}: the page shows the badge {shown.group(1) if shown else 'none'!r}, "
                            f"the records give {expected or 'none'!r}")
        if directory not in boxes:
            problems.append(f"{rid}: not on the map")
        elif boxes[directory] != expected:
            problems.append(f"{rid}: the map shows the badge {boxes[directory] or 'none'!r}, "
                            f"the records give {expected or 'none'!r}")
        quoted = {m.group(1): m for m in SOURCE_BLOCK.finditer(page)}
        for part, digest in (("statement", item.sha256), *([("proof", item.proof["sha256"])] if item.proof else [])):
            block = quoted.get(part)
            if block is None:
                problems.append(f"{rid}: the {part} is not quoted")
                continue
            file, first, last = block.group(2), int(block.group(3)), int(block.group(4))
            path = public / file
            lines = path.read_text(encoding="utf-8").split("\n")[first - 1:last] if path.is_file() else []
            if html.unescape(block.group(6)) != "\n".join(lines):
                problems.append(f"{rid}: the quoted {part} differs from paper/{file}, lines {first}–{last}")
            if block.group(5) != span_digest(lines) or span_digest(lines) != digest:
                problems.append(f"{rid}: the sha256 of the quoted {part} is not that of the paper")
        for shown_tex in FALLBACK.finditer(page):
            part = shown_tex.group(1)
            tex = item.tex if part == "statement" else (item.proof or {}).get("tex", "")
            if html.unescape(shown_tex.group(2)) != tex.strip():
                problems.append(f"{rid}: the {part} shown as LaTeX differs from the paper")
        for card in RESULT_CARD.finditer(page):
            name = html.unescape(card.group(1))
            if [_shown(li) for li in LIST_ITEM.findall(card.group(2))] != site_build.check_lines(
                    name, verification):
                problems.append(f"{rid}: the card of {name} does not show the recorded checks")
    lean_page = site / "lean" / "index.html"
    for chunk in lean_page.read_text(encoding="utf-8").split('<li class="card ')[1:] if lean_page.is_file() else []:
        named = CARD_NAME.search(chunk)
        name = html.unescape(named.group(1)) if named else "?"
        checks = CARD_CHECKS.search(chunk)
        if checks is None or [_shown(li) for li in LIST_ITEM.findall(checks.group(1))] != site_build.check_lines(
                name, verification):
            problems.append(f"/lean/ card of {name}: it does not show the recorded checks")
        info = _fact(facts, name)
        if info is None or info.get("kind") in ("module", "missing", "ambiguous", None):
            continue
        keyword = info["kind"] if info["kind"] in ("theorem", "def", "axiom", "opaque", "inductive") else ""
        code = CARD_CODE.search(chunk)
        if code is None or " ".join(_shown(code.group(1)).split()) != " ".join(
                f"{keyword} {info.get('signature', '')}".split()):
            problems.append(f"/lean/ card of {name}: its statement differs from the facts of the build")
        if info.get("definition_source") is not None:
            snippets = CARD_CODE.findall(chunk)
            if len(snippets) != 2 or _shown(snippets[1]).split() != info["definition_source"].split():
                problems.append(f"/lean/ card of {name}: its definition differs from the source")
    return problems
