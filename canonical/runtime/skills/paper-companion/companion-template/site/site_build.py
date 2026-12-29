# SPDX-License-Identifier: GPL-3.0-or-later
"""Write the pages of a companion site from the positions, the Lean facts and the checks.

The inputs are made by site_lean.py (positions of the marked passages and the
PDF), the repository's Verify workflow (the outcomes of the Lean checks, and the
statements, docstrings and source lines that its Meta/SiteFacts.lean reads from
the built library) and site/highlight.mjs (Shiki). This module only writes files;
it runs no tools. The pages never name these tools.

The /lean/ page, its card rail and the passage regions follow the paper view of
the Lax archive (https://laxarchive.org), restated from its specification; no
code, styles or text of Lax are used.
"""

from __future__ import annotations

import html
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ASSETS = HERE / "assets"
THIRD_PARTY = "THIRD_PARTY_LICENSES.txt"
CSP = ("default-src 'self'; script-src 'self'; worker-src 'self'; style-src 'self'; img-src 'self' data:; "
       "object-src 'none'; base-uri 'none'; form-action 'none'")
MEANING = "A machine check does not show that a Lean statement says what the paper says."
CREDITS = (
    'The <a href="LEAN/index.html">Lean view</a> is inspired by the paper view of the '
    '<a href="https://laxarchive.org">Lax archive</a>. The <a href="VISUAL/index.html">visual view</a> follows '
    'the visual-paper method of <a href="https://github.com/amelieloher/math-paper-skills">math-paper-skills</a> '
    '(CC BY 4.0). Pages are drawn with '
    '<a href="https://mozilla.github.io/pdf.js/">pdf.js</a> (Apache-2.0), Lean code is coloured with '
    '<a href="https://shiki.style">Shiki</a> (MIT), formulas are written by '
    '<a href="https://katex.org">KaTeX</a> (MIT) and the map of the results is drawn with '
    '<a href="https://graphviz.org">Graphviz</a> (Eclipse Public License).'
)
VISUAL_CREDIT = (
    'The visual view follows the visual-paper method in <a href="https://github.com/amelieloher/math-paper-skills">'
    'math-paper-skills</a>, skill <code>visual-paper</code>, commit fb1899d. Copyright (c) 2026 Scott Armstrong '
    'and Amélie Loher. Licensed under the <a href="https://creativecommons.org/licenses/by/4.0/">Creative Commons '
    'Attribution 4.0 International License</a>. We restated the method in our own words and changed it: the site '
    'is built from the paper\'s own repository and published only when the author starts it; pages '
    'are static, one per statement; Lean status comes from this repository\'s own verification records. The '
    'design is also inspired by two visual companions, <a href="https://scottnarmstrong.github.io/hcp-visual-paper/">'
    'hcp-visual-paper</a> and <a href="https://amelieloher.github.io/DF-visual-paper/">DF-visual-paper</a>. We '
    'found no licence that grants reuse of those sites\' own code, styles, text or images, and this site uses none '
    'of them. Text is converted from LaTeX with <a href="https://pandoc.org">pandoc</a> when the site is built; '
    'no part of pandoc is shipped with the pages.'
)


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def safe_name(name: str) -> str:
    """A name usable for a file or a directory on every system and in a URL: characters outside A-Z, a-z,
    0-9, '.', '_' and '-' become ~hex~ (Windows paths cannot hold the ':' of a label such as thm:main)."""
    return re.sub(r"[^A-Za-z0-9._-]", lambda m: f"~{ord(m.group()):x}~", name)


def page_file(name: str) -> str:
    """A file name for a Lean name: its ``safe_name`` followed by .html."""
    return safe_name(name) + ".html"


def counted(number: int, singular: str, plural: str | None = None) -> str:
    """A number with the noun that agrees with it: "1 page", "2 pages"."""
    return f"{number} {singular if number == 1 else (plural or singular + 's')}"


def inline_doc(text: str | None) -> str:
    """A docstring as HTML: escaped, with `code` and **bold** kept; nothing else is interpreted."""
    if not text:
        return ""
    out = esc(text.strip())
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    return "<br>".join(out.split("\n\n"))


def classed_code(snippets: dict[str, str]) -> tuple[dict[str, str], str]:
    """Replace Shiki's inline style attributes by classes, so the pages need no inline styles
    and the Content-Security-Policy can refuse them.

    Returns the rewritten snippets and the stylesheet that gives each class its style.
    """
    classes: dict[str, str] = {}

    def rewrite(tag: re.Match) -> str:
        attributes = tag.group(2)
        style = re.search(r'\sstyle="([^"]*)"', attributes)
        if not style:
            return tag.group(0)
        name = classes.setdefault(style.group(1), f"sh{len(classes)}")
        attributes = attributes[:style.start()] + attributes[style.end():]
        existing = re.search(r'\sclass="([^"]*)"', attributes)
        if existing:
            attributes = (attributes[:existing.start()] + f' class="{existing.group(1)} {name}"'
                          + attributes[existing.end():])
        else:
            attributes += f' class="{name}"'
        return f"<{tag.group(1)}{attributes}>"

    out = {key: re.sub(r"<([A-Za-z]+)(\s[^<>]*)>", rewrite, value) for key, value in snippets.items()}
    css = "\n".join(f".{name} {{ {style} }}" for style, name in classes.items())
    return out, css


def source_link(meta: dict, path: str | None, start: int | None, end: int | None) -> str:
    if not (path and meta.get("repository_url") and meta.get("commit")):
        return ""
    lines = f"#L{start}-L{end}" if start and end else ""
    return f'{meta["repository_url"]}/blob/{meta["commit"]}/{path}{lines}'


def source_anchor(meta: dict, info: dict, text: str) -> str:
    """A link to the declaration's source in this repository at the page's commit; empty without either."""
    url = source_link(meta, info.get("path"), info.get("start_line"), info.get("end_line"))
    return f'<a href="{esc(url)}">{esc(text)} at {esc(meta["commit"][:12])}</a>' if url else ""


def ran_by(verification: dict) -> list[str]:
    """The runs whose results the record holds, with the commit each checked. Results are reused across commits of
    the same Lean content, so this commit may differ from the one the site was built from."""
    return [f'{source["workflow"]}{" run " + source["run_id"] if source.get("run_id") else ""}, '
            f'commit {source["commit"][:12]}' for source in verification.get("sources", [])]


def check_lines(name: str, verification: dict | None) -> list[str]:
    """The check results shown for one Lean name, in words that say exactly what ran."""
    if verification is None:
        return ["Checks: not run (this site was built without a verification record)."]
    entry = next((e for e in [*verification.get("theorems", []), *verification.get("declarations", [])]
                  if e["lean_name"] == name), None)
    if entry is None:
        return ["Not checked individually."]
    lines = []
    for check in entry["checks"]:
        reason = f' ({check["reason"]})' if check.get("reason") else ""
        lines.append(f'{check["check"].capitalize()}: {check["result"]}{reason}')
    if "axioms" in entry:
        lines.append("Axioms: " + (", ".join(entry["axioms"]) or "none"))
    if verification.get("reruns"):
        lines.append("Site build: " + ", ".join(f"{r['check']} {r['result']}" for r in verification["reruns"]))
    return [*lines, *ran_by(verification), MEANING]


def frame(title: str, body: str, *, meta: dict, depth: int, current: str, scripts: list[str] = (),
          styles: list[str] = ()) -> str:
    """A whole page: head, navigation, body and the footer with credits and the source link."""
    up = "../" * depth
    nav = [("Home", f"{up}index.html", "home"), ("Visual", f"{up}visual/index.html", "visual"),
           ("Lean", f"{up}lean/index.html", "lean"), ("About", f"{up}about.html", "about")]
    current_mark = ' aria-current="page"'
    links = "".join(f'<a href="{href}"{current_mark if key == current else ""}>{label}</a>'
                    for label, href, key in nav)
    commit = meta.get("commit")
    if meta.get("repository_url") and commit:
        links += f'<a href="{esc(meta["repository_url"])}/tree/{esc(commit)}">Source</a>'
        source = (f'Source: <a href="{esc(meta["repository_url"])}/tree/{esc(commit)}">'
                  f'{esc(meta["repository_url"])} at {esc(commit[:12])}</a>.')
    else:
        source = "Source: this preview was built from a working copy that is not published."
    head_extra = "".join(f'<link rel="stylesheet" href="{up}assets/{s}">' for s in ("site.css", *styles))
    head_extra += "".join(f'<script type="module" src="{up}assets/{s}"></script>' for s in scripts)
    credits = CREDITS.replace("LEAN/", f"{up}lean/").replace("VISUAL/", f"{up}visual/")
    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
        f"<title>{esc(title)}</title>\n{head_extra}\n</head>\n<body>\n"
        f'<nav class="site-nav" aria-label="Site">{links}</nav>\n<main>\n{body}\n</main>\n'
        f'<footer><p>{credits}</p><p>{source} Built {esc(meta["built"])}. '
        f'<a href="{up}about.html">About and licences</a>.</p></footer>\n</body>\n</html>\n'
    )


def card(mark: dict, info: dict, code: dict[str, str], meta: dict, verification: dict | None) -> str:
    number, name = mark["number"], mark["name"]
    pages = sorted({region["page"] for region in mark["regions"]})
    where = f"p. {pages[0]}" if len(pages) == 1 else f"pp. {pages[0]}–{pages[-1]}" if pages else "not located"
    kind = info.get("kind", "missing")
    if kind in ("missing", "ambiguous"):
        head_name = f'<span class="card-name">{esc(name)}</span>'
    else:
        head_name = f'<a class="card-name" href="decl/{esc(page_file(name))}">{esc(name)}</a>'
    body = []
    if kind == "missing":
        body.append("<p>No Lean declaration or module of this name was found in the built library.</p>")
    elif kind == "ambiguous":
        body.append("<p>This name is both a Lean module and a declaration; the mark must name one of them.</p>")
    elif kind == "module":
        decls = info.get("declarations", [])
        noun = "declaration" if len(decls) == 1 else "declarations"
        body.append(f"<p>Lean module with {len(decls)} {noun}:</p><ul class=\"card-decls\">")
        for decl in decls:
            shown = (esc(decl["name"]) if decl["kind"] == "ambiguous" else
                     f'<a href="decl/{esc(page_file(decl["name"]))}">{esc(decl["name"])}</a>')
            body.append(f'<li>{shown} <span class="note">{esc(decl["kind"])}</span></li>')
        body.append("</ul>")
    else:
        if info.get("doc"):
            body.append(f'<p class="card-doc">{inline_doc(info["doc"])}</p>')
        body.append(code.get(f"sig:{name}", ""))
        if kind == "def" and code.get(f"src:{name}"):
            body.append('<details class="definition-source" open><summary>Definition</summary>'
                        + code[f"src:{name}"] + '</details>')
    checks = check_lines(name, verification)
    body.append('<ul class="card-checks">' + "".join(f"<li>{esc(line)}</li>" for line in checks) + "</ul>")
    links = [f'<a href="#m{number}">Link to this passage</a>']
    if pages:
        links.append(f'<a href="../paper.pdf#page={pages[0]}">PDF page {pages[0]}</a>')
    anchor = source_anchor(meta, info, "Lean source")
    if anchor:
        links.append(anchor)
    links.append(f'TeX: {esc(mark["file"])}, lines {mark["begin_line"]}–{mark["end_line"]}')
    body.append('<p class="card-links">' + " · ".join(links) + "</p>")
    return (f'<li class="card kind-{esc(kind)}" id="m{number}" data-mark="{number}">'
            f'<div class="card-head">{head_name}<span class="card-where">{where}</span></div>'
            f'<div class="card-body" id="m{number}-body">{"".join(body)}</div></li>')


def declaration_page(name: str, info: dict, marks: list[dict], code: dict[str, str], meta: dict,
                     verification: dict | None) -> str:
    parts = [f'<p class="kind">Lean {esc(info["kind"])}</p><h1><code>{esc(name)}</code></h1>']
    if info.get("module"):
        parts.append(f'<p class="facts">Module <code>{esc(info["module"])}</code></p>')
    if info.get("doc"):
        parts.append(f"<p>{inline_doc(info['doc'])}</p>")
    parts.append(code.get(f"src:{name}") or code.get(f"sig:{name}", ""))
    if info["kind"] == "module":
        decls = info.get("declarations", [])
        noun = "declaration" if len(decls) == 1 else "declarations"
        items = []
        for decl in decls:
            shown = (esc(decl["name"]) if decl.get("kind") == "ambiguous" else
                     f'<a href="{esc(page_file(decl["name"]))}">{esc(decl["name"])}</a>')
            items.append(f'<li>{shown} <span class="note">{esc(decl.get("kind", ""))}</span></li>')
        parts.append(f"<p>Lean module with {len(decls)} {noun}:</p><ul>{''.join(items)}</ul>")
    anchor = source_anchor(meta, info, "This declaration on GitHub")
    if anchor:
        parts.append(f"<p>{anchor}</p>")
    parts.append("<h2>Checks</h2><ul>" + "".join(f"<li>{esc(line)}</li>"
                                                    for line in check_lines(name, verification)) + "</ul>")
    parts.append("<h2>Marked in the paper</h2>")
    if marks:
        items = []
        for mark in marks:
            pages = sorted({region["page"] for region in mark["regions"]})
            where = f"page {pages[0]}" if pages else "not located"
            items.append(f'<li><a href="../index.html#m{mark["number"]}">Passage {mark["number"]}</a>, {where} '
                         f'({esc(mark["file"])}, lines {mark["begin_line"]}–{mark["end_line"]})</li>')
        parts.append("<ul>" + "".join(items) + "</ul>")
    else:
        parts.append("<p>No passage of the paper is marked with this name.</p>")
    return frame(f"{name} · Lean companion", "\n".join(parts), meta=meta, depth=2, current="lean",
                 styles=["code.css"])


def lean_index(positions: dict, infos: dict, code: dict[str, str], meta: dict, verification: dict | None) -> str:
    marks = positions["marks"]
    data = {
        "pdf": "../paper.pdf",
        "pages": positions["page_sizes"],
        "main": [t["lean_name"] for t in (verification or {}).get("theorems", [])],
        "marks": [{"number": m["number"], "name": m["name"], "regions": m["regions"]} for m in marks],
    }
    island = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    cards = "\n".join(card(m, infos.get(m["name"], {}), code, meta, verification) for m in marks)
    body = (
        f'<p class="kind">Lean companion</p><h1>{esc(meta["title"])}</h1>\n'
        f'<p class="facts">{counted(positions["pages"], "page")} · {counted(len(marks), "marked passage")} · '
        f'<a href="../paper.pdf">PDF</a></p>\n'
        f'<p class="meaning">{esc(MEANING)} Each card says what was checked; '
        f'<a href="../about.html#checked">what the checks mean</a>.</p>\n'
        '<p class="note nojs-only">This page draws the paper with JavaScript. Without it, the list below '
        'gives every marked passage with its page and a link into the PDF.</p>\n'
        '<p class="viewer-status" id="viewer-status" role="status"></p>\n'
        '<div class="viewer" id="viewer" hidden><div class="pages" id="pages"></div>'
        '<ol class="rail" id="rail" aria-label="Lean cards"></ol></div>\n'
        f'<ol class="cards" id="cards" aria-label="Marked passages">\n{cards}\n</ol>\n'
        # A link #p<n> from the visual view opens page n: the script scrolls to the drawn page, and without it
        # this list gives the page with a link into the PDF.
        '<nav class="page-index nojs-only" aria-label="Pages of the paper"><ol>'
        + "".join(f'<li id="p{n}"><a href="../paper.pdf#page={n}">Page {n}</a></li>'
                  for n in range(1, positions["pages"] + 1))
        + "</ol></nav>\n"
        f'<script type="application/json" id="companion-data">{island}</script>'
    )
    return frame(f"Lean companion · {meta['title']}", body, meta=meta, depth=1, current="lean",
                 scripts=["lean-view.mjs"], styles=["code.css"])


def home_page(positions: dict, meta: dict, verification: dict | None, results: int | None = None,
              changes: str = "") -> str:
    theorems = (verification or {}).get("theorems", [])
    accepted = sum(1 for t in theorems if any(c["check"] == "comparator" and c["result"] == "accepted"
                                              for c in t["checks"]))
    run_link = ""
    if verification is None:
        summary = "No verification record was given to this build, so no check result is shown."
    else:
        runs = ran_by(verification)
        summary = f"{counted(len(theorems), 'main theorem')}. The comparator accepted {accepted} of {len(theorems)}."
        if runs:
            source = verification["sources"][0]
            label = runs[0]
            if meta.get("repository_url") and source.get("run_id"):
                url = f'{meta["repository_url"].rstrip("/")}/actions/runs/{source["run_id"]}'
                if source.get("run_attempt"):
                    url += f'/attempts/{source["run_attempt"]}'
                    label += f', attempt {source["run_attempt"]}'
                run_link = f'<a href="{esc(url)}">{esc(label)}</a>'
            else:
                summary += f" {label}."
            if source.get("status"):
                detail = f'Checks {source["status"]}'
                if run_link:
                    run_link += f" · {esc(detail)}"
                else:
                    summary += f" {detail}."
    facts = [esc(meta["authors"])] if meta.get("authors") else []
    if meta.get("arxiv_id"):
        facts.append(f'<a href="https://arxiv.org/abs/{esc(meta["arxiv_id"])}">arXiv:{esc(meta["arxiv_id"])}</a>')
    if meta.get("version"):
        facts.append(f"version {meta['version']} of the paper")
    if run_link:
        facts.append(run_link)
    body = (
        f'<p class="kind">Companion website</p><h1>{esc(meta["title"])}</h1>\n'
        f'<p class="facts">{" · ".join(facts)}</p>\n'
        f'<p>{esc(summary)} {esc(MEANING)} <a href="about.html#checked">What was checked</a>.</p>\n'
        + (f'<ul><li><a href="visual/index.html">The numbered results</a>: {counted(results, "statement")} with '
           f'{"its proof" if results == 1 else "their proofs"}, quoted from the LaTeX source.</li>'
           if results is not None else "<ul>")
        + '<li><a href="lean/index.html">The paper with its Lean cards</a>: '
        f'{counted(positions["pages"], "page")}, {counted(len(positions["marks"]), "marked passage")}.</li>'
        + ('<li><a href="changes.html">Changes in the paper</a>: what changed in each version.</li>' if changes else "")
        + "</ul>"
    )
    return frame(meta["title"], body, meta=meta, depth=0, current="home")


def about_page(meta: dict) -> str:
    body = (
        '<h1>About this site</h1>\n<h2 id="checked">What was checked</h2>\n'
        "<p>Each card lists the checks that the workflow Verify of the repository recorded, with its run and commit. "
        "<em>Lake check</em>: Lean's <code>lake check</code> builds the library in a sandbox, replays its public "
        "declarations and everything they use through the Lean kernel, and allows no axiom other than "
        "<code>propext</code>, <code>Classical.choice</code> and <code>Quot.sound</code>. <em>Axiom audit</em>: Lean "
        "prints the axioms of every marked declaration. <em>Comparator</em>, for a main theorem: "
        "<code>lake comparator</code> finds that the library proves the statement in <code>Challenge.lean</code>, "
        "with the same definitions.</p>\n"
        "<p>Three checks ran again on the sources used to build this site. Each card lists the new outcomes "
        "under <em>Site build</em>. The badges use the original Verify outcomes. "
        "<em>Module inventory</em>: the library, the axiom audit and the statement to check reach every Lean file. "
        "<em>Source scan</em>: the Lean files contain no <code>sorry</code>, "
        "<code>admit</code>, <code>axiom</code> or <code>native_decide</code>, except the placeholder proofs of the "
        "statement to check. <em>Correspondence</em>: the names marked in the paper are declarations of the library, "
        "and the statement to check quotes the paper as it is.</p>\n"
        "<p>A check that did not run says <em>not run</em>; it is never shown as passed. "
        f"{esc(MEANING)} CORRESPONDENCE.md says how the Lean statements of the main results differ from the printed "
        "ones.</p>\n"
        '<p>The visual view lists what it checked on <a href="visual/checks/index.html">its own page</a>.</p>\n'
        "<h2>Credits and licences</h2>\n"
        f"<p>{CREDITS.replace('LEAN/', 'lean/').replace('VISUAL/', 'visual/')}</p>\n"
        f"<p>{VISUAL_CREDIT}</p>\n"
        "<p>The colours of the pages, except the blue accent, its tints and the shadow of the paper's pages, are "
        "values of the light theme of GitHub's "
        '<a href="https://github.com/primer/primitives">Primer</a> (MIT); Lean code is coloured with the '
        "github-light theme of Shiki (MIT).</p>\n"
        "<p><code>NOTICE.md</code> in the repository states the licences of the paper and of the Lean code. The "
        "JavaScript libraries shipped with these pages keep "
        f'their own licences: <a href="{THIRD_PARTY}">{THIRD_PARTY}</a> lists them.</p>'
    )
    return frame(f"About · {meta['title']}", body, meta=meta, depth=0, current="about")


def write_site(out: Path, *, positions: dict, pdf: Path, infos: dict, code: dict[str, str],
               meta: dict, verification: dict | None, pdfjs: Path,
               results: int | None = None, changes: str = "") -> list[str]:
    """Write every page and asset under ``out`` and return the written paths, relative to ``out``. ``changes`` is
    the HTML of paper/CHANGES.md, or empty when the paper has none."""
    code, code_css = classed_code(code)
    written = []

    def put(relative: str, text: str) -> None:
        target = out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        written.append(relative)

    put("index.html", home_page(positions, meta, verification, results, changes))
    put("about.html", about_page(meta))
    if changes:
        put("changes.html", frame(f"Changes in the paper · {meta['title']}", changes, meta=meta, depth=0, current=""))
    version = json.loads((pdfjs / "package.json").read_text(encoding="utf-8"))["version"]
    put(THIRD_PARTY, (ASSETS / THIRD_PARTY).read_text(encoding="utf-8").replace("{PDFJS_VERSION}", version))
    put(".nojekyll", "")  # GitHub Pages then serves the files of a branch as they are
    put("lean/index.html", lean_index(positions, infos, code, meta, verification))
    by_name: dict[str, list[dict]] = {}
    for mark in positions["marks"]:
        by_name.setdefault(mark["name"], []).append(mark)
    pages_for = {name: info for name, info in infos.items() if info.get("kind") not in ("missing", "ambiguous")}
    for info in infos.values():
        for decl in info.get("declarations", []):
            if decl.get("kind") != "ambiguous":
                pages_for.setdefault(decl["name"], decl)
    for name, info in sorted(pages_for.items()):
        put(f"lean/decl/{page_file(name)}", declaration_page(name, info, by_name.get(name, []), code, meta, verification))
    put("assets/site.css", (ASSETS / "site.css").read_text(encoding="utf-8"))
    put("assets/code.css", "/* Colours of Shiki's github-light theme (MIT), moved out of the markup. */\n" + code_css + "\n")
    put("assets/lean-view.mjs", (ASSETS / "lean-view.mjs").read_text(encoding="utf-8"))
    # Both the viewer and its worker need the polyfill for Map.prototype.getOrInsertComputed.
    for name in ("pdf.min.mjs", "pdf.worker.min.mjs"):
        (out / "assets" / "pdfjs").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pdfjs / "legacy" / "build" / name, out / "assets" / "pdfjs" / name)
        written.append(f"assets/pdfjs/{name}")
    shutil.copyfile(pdfjs / "LICENSE", out / "assets" / "pdfjs" / "LICENSE")
    written.append("assets/pdfjs/LICENSE")
    # lean-view.mjs imports ./pdfjs/ next to itself.
    shutil.copyfile(pdf, out / "paper.pdf")
    written.append("paper.pdf")
    return written


LINK = re.compile(r'\b(?:href|src)="([^"]*)"')
ANCHOR = re.compile(r'\b(?:id|name)="([^"]*)"')
URL_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")


def link_problems(site: Path, repository_url: str) -> list[str]:
    """Every link of the written pages that does not resolve: a relative link must reach a file of the site (a
    directory serves its index.html), and its fragment an id of that page; a link from the root of the server
    would break under the subpath where GitHub Pages serves the site; a link to the repository's source must name
    a full commit. Other addresses on the web are not fetched."""
    root = site.resolve()
    anchors: dict[Path, set[str]] = {}
    problems = []
    for page in sorted(site.rglob("*.html")):
        name = page.relative_to(site).as_posix()
        for link in (html.unescape(raw) for raw in LINK.findall(page.read_text(encoding="utf-8"))):
            if URL_SCHEME.match(link) or link.startswith("//"):
                prefix = repository_url.rstrip("/") + "/"
                if repository_url and link.startswith(prefix) and link[len(prefix):].split("/")[0] in ("blob", "tree"):
                    commit = link[len(prefix):].split("/")[1:2]
                    if not commit or not re.fullmatch(r"[0-9a-f]{40}", commit[0]):
                        problems.append(f"{name}: {link} names no full commit")
                continue
            if link.startswith("/"):
                problems.append(f"{name}: {link} starts at the root of the server, which breaks under a subpath")
                continue
            target, _, fragment = link.partition("#")
            path = (page.parent / target.split("?")[0]).resolve() if target else page.resolve()
            if path.is_dir():
                path = path / "index.html"
            if not path.is_relative_to(root):
                problems.append(f"{name}: {link} leaves the site")
            elif not path.is_file():
                problems.append(f"{name}: {link} does not exist")
            elif fragment and path.suffix == ".html":
                if path not in anchors:
                    anchors[path] = set(ANCHOR.findall(path.read_text(encoding="utf-8")))
                if html.unescape(fragment) not in anchors[path]:
                    problems.append(f"{name}: {link} names no id of that page")
    return problems


# Every other file under assets/ comes from a third party.
OWN_ASSETS = {"assets/lean-view.mjs", "assets/site.css"}
NOTICE_PATH = re.compile(r"assets/[A-Za-z0-9_./-]*[A-Za-z0-9_]")


def third_party_problems(site: Path, node_modules: Path) -> list[str]:
    """Where the site's list of third-party files and its files disagree: every third-party file under assets/ must
    be listed and every listed file published, and the pdfjs-dist version it gives must be the installed one and the
    one the lock file next to ``node_modules`` pins."""
    notice = (site / THIRD_PARTY).read_text(encoding="utf-8")
    listed = set(NOTICE_PATH.findall(notice))
    published = {p.relative_to(site).as_posix() for p in (site / "assets").rglob("*") if p.is_file()}
    # The notice may also name one of the site's own assets, for colour values it took from a third party.
    problems = [f"{path} is published but not listed" for path in sorted(published - OWN_ASSETS - listed)]
    problems += [f"{path} is listed but not published" for path in sorted(listed - published)]
    stated = re.search(r"pdfjs-dist (\d+\.\d+\.\d+)", notice)
    try:
        installed = json.loads((node_modules / "pdfjs-dist" / "package.json").read_text(encoding="utf-8"))["version"]
        locked = json.loads((node_modules.parent / "package-lock.json").read_text(encoding="utf-8"))[
            "packages"]["node_modules/pdfjs-dist"]["version"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        return problems + [f"the pdfjs-dist version could not be read: {error}"]
    if stated is None:
        problems.append("the notice gives no pdfjs-dist version")
    elif {stated.group(1), installed, locked} != {stated.group(1)}:
        problems.append(f"the notice gives pdfjs-dist {stated.group(1)}; installed {installed}, locked {locked}")
    return problems


def built_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
