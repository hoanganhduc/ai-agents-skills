"""Inserts lineno + todonotes + metadata box into a LaTeX source tree copy."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import signal
import stat
import subprocess
import time
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from critic import (
    severity_color_latex,
    status_color_latex,
    status_emoji,
    fmt_datetime,
    fmt_line_range,
)

try:
    from pylatexenc.latexencode import utf8tolatex
except ImportError:
    def utf8tolatex(s, non_ascii_only=False, **kwargs):  # type: ignore
        return s


# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------

def find_root_tex(source_dir: str) -> Optional[str]:
    """Return path to the .tex file containing \\documentclass, or None."""
    for dirpath, _dirs, files in os.walk(source_dir):
        for fname in sorted(files):
            if fname.endswith(".tex"):
                fpath = os.path.join(dirpath, fname)
                try:
                    with open(fpath, encoding="utf-8", errors="replace") as f:
                        content = f.read()
                    if "\\documentclass" in content:
                        return fpath
                except OSError:
                    pass
    return None


def find_all_tex(source_dir: str) -> List[str]:
    """Walk source_dir recursively, collect all .tex files."""
    result = []
    for dirpath, _dirs, files in os.walk(source_dir):
        for fname in sorted(files):
            if fname.endswith(".tex"):
                result.append(os.path.join(dirpath, fname))
    return result


# ---------------------------------------------------------------------------
# Preamble / document-start injection
# ---------------------------------------------------------------------------

def _detect_two_column(tex_content: str) -> bool:
    """Return True if the document uses two-column layout."""
    # Check documentclass options
    m = re.search(r"\\documentclass\s*\[([^\]]*)\]", tex_content)
    if m:
        opts = m.group(1)
        if "twocolumn" in opts:
            return True
    # Check for \twocolumn command
    if "\\twocolumn" in tex_content:
        return True
    return False


def inject_preamble(tex_content: str, two_column: bool = False) -> str:
    """Add todonotes / lineno / xcolor after \\documentclass line if not already present."""
    if "todonotes" in tex_content and "lineno" in tex_content:
        return tex_content  # already injected

    two_col = two_column or _detect_two_column(tex_content)

    todo_pkg = (
        "\\usepackage[colorinlistoftodos,prependcaption,textwidth=\\columnwidth]{todonotes}"
        if two_col
        else "\\usepackage[colorinlistoftodos,prependcaption]{todonotes}"
    )

    inject_block = "\n".join([
        todo_pkg,
        "\\usepackage{lineno}",
        "\\usepackage{xcolor}",
        "",
    ])

    # Insert after the \documentclass{...} line (handle optional args too)
    # Match \documentclass[...]{...} or \documentclass{...}
    pattern = r"(\\documentclass(?:\[[^\]]*\])?\{[^}]*\}[^\n]*\n)"
    m = re.search(pattern, tex_content)
    if m:
        insert_pos = m.end()
        # Don't double-inject
        if "\\usepackage{lineno}" not in tex_content:
            tex_content = tex_content[:insert_pos] + inject_block + tex_content[insert_pos:]
    return tex_content


def _escape_for_latex(text: str) -> str:
    """Escape a plain-text string for use inside LaTeX."""
    return utf8tolatex(text, non_ascii_only=False)


def build_metadata_box(
    meta: dict,
    verification: Optional[dict],
    trust_verification: Optional[dict],
    annotation_counts: dict,
    verification_counts: dict,
    trust_counts: dict,
) -> str:
    """Return the full \\noindent\\colorbox{gray!12}{...} metadata block."""
    lines: List[str] = []
    lines.append(r"\noindent\colorbox{gray!12}{%")
    lines.append(r"  \begin{minipage}{\dimexpr\linewidth-2\fboxsep\relax}")
    lines.append(r"  \vspace{3pt}%")
    lines.append(r"  {\ttfamily\footnotesize%")
    lines.append(r"  \textbf{ANNOTATED REVIEW}\\[2pt]%")

    # Date
    date_str = fmt_datetime(meta.get("reviewed_at", ""))
    lines.append(f"  Date:\\hspace{{2.6em}}{_escape_for_latex(date_str)}\\\\%")

    # Reviewer count
    agents = meta.get("agents", [])
    lines.append(f"  Reviewers:\\hspace{{0.4em}}{len(agents)}\\\\%")

    # Each reviewer
    for i, ag in enumerate(agents, 1):
        role = _escape_for_latex(ag.get("role", ""))
        model = _escape_for_latex(ag.get("model", ""))
        thinking = _escape_for_latex(ag.get("thinking", ""))
        lines.append(
            f"  \\hspace{{2em}}[{i}] {role}\\hfill {model}\\quad thinking: {thinking}\\\\%"
        )

    # Verifier
    if verification:
        vag = verification.get("agent", {})
        vrole = _escape_for_latex(vag.get("role", ""))
        vmodel = _escape_for_latex(vag.get("model", ""))
        vthinking = _escape_for_latex(vag.get("thinking", ""))
        verified_at = fmt_datetime(verification.get("verified_at", ""))
        lines.append(
            f"  Verifier:\\hspace{{1em}}{vrole}\\hfill {vmodel}\\\\%"
        )
        lines.append(
            f"  \\hspace{{6.1em}}verified {_escape_for_latex(verified_at)}\\hfill thinking: {vthinking}\\\\%"
        )

    # Trust
    if trust_verification:
        tag = trust_verification.get("agent", {})
        trole = _escape_for_latex(tag.get("role", ""))
        tmodel = _escape_for_latex(tag.get("model", ""))
        tthinking = _escape_for_latex(tag.get("thinking", ""))
        checked_at = fmt_datetime(trust_verification.get("verified_at", ""))
        lines.append(
            f"  Trust:\\hspace{{2.1em}}{trole}\\hfill {tmodel}\\\\%"
        )
        lines.append(
            f"  \\hspace{{6.1em}}checked {_escape_for_latex(checked_at)}\\hfill thinking: {tthinking}\\\\%"
        )

    # Focus
    focus = _escape_for_latex(meta.get("focus", "all"))
    lines.append(f"  Focus:\\hspace{{2.4em}}{focus}\\\\%")

    # Issues
    ac = annotation_counts
    lines.append(
        f"  Issues:\\hspace{{1.8em}}{ac['critical']} critical~~/ "
        f"~~{ac['major']} major~~/ ~~{ac['minor']} minor~~/ ~~{ac['suggestion']} suggestion\\\\%"
    )

    # Verified (if verification present)
    if verification:
        vc = verification_counts
        lines.append(
            f"  Verified:\\hspace{{1em}}{vc['confirmed']} confirmed~~/ "
            f"~~{vc['disputed']} disputed~~/ ~~{vc['partial']} partial~~/ ~~{vc['additions']} additions\\\\%"
        )

    # Trust summary (if trust_verification present)
    if trust_verification:
        tc = trust_counts
        lines.append(
            f"  Trust:\\hspace{{2.1em}}{tc['verified']} verified~~/ "
            f"~~{tc['unverified']} unverified~~/ ~~{tc['suspicious']} suspicious%"
        )
    else:
        # Remove trailing \\ from last line if needed
        if lines and lines[-1].endswith("\\\\%"):
            lines[-1] = lines[-1][:-3] + "%"

    lines.append(r"  }%")
    lines.append(r"  \vspace{3pt}%")
    lines.append(r"  \end{minipage}%")
    lines.append(r"}")
    return "\n".join(lines)


def inject_document_start(
    tex_content: str,
    meta: dict,
    verification: Optional[dict],
    trust_verification: Optional[dict],
    annotation_counts: dict,
    verification_counts: dict,
    trust_counts: dict,
) -> str:
    """After \\begin{document}, inject linenumbers + metadata box + \\listoftodos."""
    inject_lines = [
        "\\linenumbers",
        "\\setlength{\\linenumbersep}{2pt}",
        "% ── Review metadata header ──────────────────────────────────────",
        build_metadata_box(
            meta, verification, trust_verification,
            annotation_counts, verification_counts, trust_counts
        ),
        "\\vspace{1em}",
        "% ────────────────────────────────────────────────────────────────",
        "\\listoftodos\\newpage",
    ]
    inject_block = "\n".join(inject_lines) + "\n"

    # Find \begin{document}. Requiring a newline after it silently skipped the
    # whole injection for the common \begin{document}\maketitle and
    # \begin{document}% idioms, so match the command alone and open the line.
    m = re.search(r"\\begin\{document\}", tex_content)
    if m:
        insert_pos = m.end()
        tex_content = tex_content[:insert_pos] + "\n" + inject_block + tex_content[insert_pos:]
    return tex_content


# ---------------------------------------------------------------------------
# Conflict + math wrapping
# ---------------------------------------------------------------------------

def handle_todo_conflict(tex_content: str) -> Tuple[str, bool]:
    """Check if \\todo is defined before todonotes loads.

    If conflict: inject alias after todonotes usepackage.
    Returns (modified_content, has_conflict).
    """
    has_conflict = bool(
        re.search(r"\\(?:new|renew|provide)command\s*\{?\\todo\b", tex_content)
    )
    if has_conflict:
        # Inject alias definition right after todonotes usepackage line
        alias_def = "\\NewDocumentCommand{\\reviewtodo}{O{} m}{\\todo[#1]{#2}}\n"
        m = re.search(r"(\\usepackage.*?todonotes.*?\n)", tex_content)
        if m:
            insert_pos = m.end()
            tex_content = tex_content[:insert_pos] + alias_def + tex_content[insert_pos:]
    return tex_content, has_conflict


def wrap_display_math(tex_content: str) -> str:
    """Wrap display math environments in \\begin{linenomath*}...\\end{linenomath*}."""
    envs = [
        "align", "align\\*",
        "equation", "equation\\*",
        "gather", "gather\\*",
        "multline", "multline\\*",
        "flalign", "flalign\\*",
        "alignat", "alignat\\*",
    ]
    for env_pattern in envs:
        begin_pat = r"(\\begin\{" + env_pattern + r"\})"
        end_pat = r"(\\end\{" + env_pattern + r"\})"

        # Skip if already wrapped
        already_wrapped_pat = r"\\begin\{linenomath\*\}\s*\\begin\{" + env_pattern + r"\}"
        if re.search(already_wrapped_pat, tex_content):
            continue

        tex_content = re.sub(
            begin_pat,
            r"\\begin{linenomath*}\n\1",
            tex_content,
        )
        tex_content = re.sub(
            end_pat,
            r"\1\n\\end{linenomath*}",
            tex_content,
        )

    return tex_content


# ---------------------------------------------------------------------------
# Todo building
# ---------------------------------------------------------------------------

_TYPE_LABELS = {
    "logic": "Logic Error",
    "math": "Math Error",
    "consistency": "Consistency",
    "notation": "Notation",
    "presentation": "Presentation",
    "missing": "Missing",
    "unsupported": "Unsupported",
}


def build_reviewer_todo(ann: dict, todo_macro: str = "\\todo") -> str:
    """Build \\todo[inline,color=<color>]{...} for a reviewer annotation."""
    color = severity_color_latex(ann.get("severity", "minor"))
    line_range = fmt_line_range(ann)
    severity_upper = ann.get("severity", "").upper()
    type_label = _TYPE_LABELS.get(ann.get("type", ""), ann.get("type", "").title())
    title = ann.get("title", "")
    body = ann.get("body", "")

    # The whole label is escaped once at emission, below. Escaping the title here
    # too ran it through utf8tolatex twice, and that function is not idempotent:
    # a title reading "Erdős bound is off by 50%" came out as
    # "Erd{\\{}{\\textbackslash}H{\\{}o{\\}}{\\}}s ... 50{\\{}{\\textbackslash}{\\%}{\\}}",
    # so every special and every non-ASCII character in a reviewer's title
    # typeset as literal macro text in the annotated PDF.
    label = f"[{severity_upper}, {line_range} — {type_label}: {title}]"
    body_escaped = _escape_for_latex(body)

    return (
        f"{todo_macro}[inline,color={color}]{{%\n"
        f"  \\textbf{{{_escape_for_latex(label)}}}\\\\[2pt]\n"
        f"  {body_escaped}\n"
        f"}}"
    )


def build_verifier_todo(ann: dict, result: dict, todo_macro: str = "\\todo") -> str:
    """Build verifier response \\todo."""
    status = result.get("status", "")
    color = status_color_latex(status)
    emoji = status_emoji(status)
    status_upper = status.upper()
    line_range = fmt_line_range(ann)
    comment = result.get("comment", "")
    comment_escaped = _escape_for_latex(comment)

    label = f"[{emoji} {status_upper} — Independent Verifier, {line_range}]"

    return (
        f"{todo_macro}[inline,color={color}]{{%\n"
        f"  \\textbf{{{_escape_for_latex(label)}}}\\\\[2pt]\n"
        f"  {comment_escaped}\n"
        f"}}"
    )


def build_trust_warning_todo(ref: dict, todo_macro: str = "\\todo") -> str:
    """Build trust warning \\todo for unverified/suspicious references."""
    status = ref.get("status", "unverified")
    citation = ref.get("citation", "")
    note = ref.get("note", "")

    if status == "unverified":
        color = "red!40"
        label = "[\\textbf{\\textwarning} UNVERIFIED REFERENCE — Trust Verifier]"
        label_text = "[WARNING UNVERIFIED REFERENCE -- Trust Verifier]"
    else:  # suspicious
        color = "orange!35"
        label_text = "[WARNING SUSPICIOUS REFERENCE -- Trust Verifier]"
        label = "[\\textbf{\\textwarning} SUSPICIOUS REFERENCE — Trust Verifier]"

    citation_escaped = _escape_for_latex(citation)
    note_escaped = _escape_for_latex(note)

    return (
        f"{todo_macro}[inline,color={color}]{{%\n"
        f"  \\textbf{{{_escape_for_latex(label_text)}}}\\\\[2pt]\n"
        f"  Citation: ``{citation_escaped}''\\\\[2pt]\n"
        f"  {note_escaped}\n"
        f"}}"
    )


def build_verifier_addition_todo(issue: dict, todo_macro: str = "\\todo") -> str:
    """Build verifier addition \\todo."""
    color = "cyan!20"
    line_range = fmt_line_range(issue)
    severity_upper = issue.get("severity", "").upper()
    title = issue.get("title", "")
    body = issue.get("body", "")

    # The title belongs in the label, the way build_reviewer_todo puts it there for
    # a record of the same shape. It was read and dropped, which left the annotated
    # LaTeX PDF as the one artifact of the three that renders `additional_issues`
    # without a title -- pdf_annotator.py and zotero_note.py both print it.
    label = f"[+ VERIFIER ADDITION -- {severity_upper}, {line_range}: {title}]"
    body_escaped = _escape_for_latex(body)

    return (
        f"{todo_macro}[inline,color={color}]{{%\n"
        f"  \\textbf{{{_escape_for_latex(label)}}}\\\\[2pt]\n"
        f"  {body_escaped}\n"
        f"}}"
    )


# ---------------------------------------------------------------------------
# Insertion logic
# ---------------------------------------------------------------------------

def find_insertion_point(tex_lines: List[str], quote: str) -> Optional[int]:
    """Search for quote[:40] as substring in lines; return 0-based line index."""
    search_str = quote[:40]
    for i, line in enumerate(tex_lines):
        if search_str in line:
            return i
    return None


def annotate_file(
    tex_content: str,
    annotations: list,
    verification_results: dict,
    trust_refs: dict,
    additional_issues: list,
    todo_macro: str = "\\todo",
    file_path: Optional[str] = None,
    source_dir: Optional[str] = None,
) -> str:
    """Annotate a single .tex file content. Returns modified content."""
    lines = tex_content.split("\n")

    # Determine which annotations target this file
    def _ann_matches_file(ann: dict) -> bool:
        ann_file = ann.get("file")
        if ann_file is None:
            return True  # null file = all files
        if file_path is None:
            return True
        # Compare relative paths
        if source_dir:
            rel = os.path.relpath(file_path, source_dir)
            return rel == ann_file or os.path.basename(file_path) == os.path.basename(ann_file)
        return os.path.basename(file_path) == os.path.basename(ann_file)

    # Build list of (line_index, todos_to_insert) pairs
    # We insert bottom-up to avoid shifting line numbers
    insertions: List[Tuple[int, List[str]]] = []

    # Process primary annotations
    for i, ann in enumerate(annotations):
        if not _ann_matches_file(ann):
            continue

        line_idx = find_insertion_point(lines, ann.get("quote", ""))
        if line_idx is None:
            continue

        todos = []

        # 1. Reviewer todo
        todos.append(build_reviewer_todo(ann, todo_macro))

        # 2. Trust warnings for refs cited in reviewer body (after reviewer todo)
        ann_key = f"annotation_{i}"
        for ref in trust_refs.get(ann_key, []):
            if ref.get("status") in ("unverified", "suspicious"):
                todos.append(build_trust_warning_todo(ref, todo_macro))

        # 3. Verifier todo (if result exists)
        result = verification_results.get(i)
        if result:
            todos.append(build_verifier_todo(ann, result, todo_macro))

            # 4. Trust warnings for refs cited in verifier comment
            ver_key = f"verification_result_{i}"
            for ref in trust_refs.get(ver_key, []):
                if ref.get("status") in ("unverified", "suspicious"):
                    todos.append(build_trust_warning_todo(ref, todo_macro))

        insertions.append((line_idx, todos))

    # Process additional verifier issues targeting this file
    for issue in additional_issues:
        if not _ann_matches_file(issue):
            continue

        line_idx = find_insertion_point(lines, issue.get("quote", ""))
        if line_idx is None:
            continue

        todos = [build_verifier_addition_todo(issue, todo_macro)]
        insertions.append((line_idx, todos))

    # Sort insertions descending by line number (bottom-up insertion)
    insertions.sort(key=lambda x: x[0], reverse=True)

    # Perform insertions
    for line_idx, todos in insertions:
        insert_text = "\n".join(todos) + "\n"
        lines.insert(line_idx, insert_text)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Tree annotation
# ---------------------------------------------------------------------------

def annotate_tree(source_dir: str, review_data: dict) -> str:
    """Copy source_dir to <source_dir>_annotated/ and inject all annotations.

    Returns path to the annotated directory.
    """
    annotated_dir = source_dir.rstrip("/").rstrip("\\") + "_annotated"

    # Remove existing annotated dir if present
    if os.path.exists(annotated_dir):
        shutil.rmtree(annotated_dir)
    shutil.copytree(source_dir, annotated_dir)

    meta = review_data.get("meta", {})
    annotations = review_data.get("annotations", [])
    verification = review_data.get("verification")
    trust_verification = review_data.get("trust_verification")

    from critic import count_annotations, count_verification, count_trust
    annotation_counts = count_annotations(annotations)
    verification_counts = count_verification(verification)
    trust_counts = count_trust(trust_verification)

    # Build verification results map: annotation_index -> result dict
    ver_results_map: dict = {}
    additional_issues: list = []
    if verification:
        for result in verification.get("results", []):
            idx = result.get("annotation_index")
            if idx is not None:
                ver_results_map[idx] = result
        additional_issues = verification.get("additional_issues", [])

    # Build trust refs map: cited_in -> list of refs
    trust_refs_map: dict = {}
    if trust_verification:
        for ref in trust_verification.get("references_checked", []):
            cited_in = ref.get("cited_in", "")
            if cited_in not in trust_refs_map:
                trust_refs_map[cited_in] = []
            trust_refs_map[cited_in].append(ref)

    # Find root tex file in annotated dir
    root_tex = find_root_tex(annotated_dir)
    if not root_tex:
        return annotated_dir

    # Process root tex: preamble + document start
    with open(root_tex, encoding="utf-8", errors="replace") as f:
        root_content = f.read()
    root_content = inject_preamble(root_content)
    root_content, has_conflict = handle_todo_conflict(root_content)
    root_content = wrap_display_math(root_content)
    todo_macro = "\\reviewtodo" if has_conflict else "\\todo"
    root_content = inject_document_start(
        root_content, meta, verification, trust_verification,
        annotation_counts, verification_counts, trust_counts,
    )

    # Annotate root tex
    root_content = annotate_file(
        root_content, annotations, ver_results_map, trust_refs_map, additional_issues,
        todo_macro=todo_macro, file_path=root_tex, source_dir=annotated_dir,
    )
    with open(root_tex, "w", encoding="utf-8") as f:
        f.write(root_content)

    # Process all other tex files
    for tex_path in find_all_tex(annotated_dir):
        if tex_path == root_tex:
            continue
        with open(tex_path, encoding="utf-8", errors="replace") as f:
            original = f.read()
        content = wrap_display_math(original)
        content = annotate_file(
            content, annotations, ver_results_map, trust_refs_map, additional_issues,
            todo_macro=todo_macro, file_path=tex_path, source_dir=annotated_dir,
        )
        if content == original:
            # Nothing was injected here, so leave the copy exactly as it was
            # written: a stray unwritable .tex under the tree carries no review
            # content and should not fail the run.
            continue
        # The root file's write above is unguarded for the same reason. A review
        # whose annotations silently failed to land is worse than one that stops:
        # the PDF still compiles, still carries the metadata box, and reads as a
        # complete review with a reviewer's comment missing from it.
        with open(tex_path, "w", encoding="utf-8") as f:
            f.write(content)

    return annotated_dir


# ---------------------------------------------------------------------------
# Compile without latexmk
# ---------------------------------------------------------------------------

# latexmk runs every program it calls through a shell, on purpose, and the file
# names in those command lines can come from the document: the root file name,
# an index file the log names, a .fdb_latexmk shipped with the source. A crafted
# source tree could so run commands when it was compiled. compile_tree() runs
# pdflatex, Biber or BibTeX, and makeindex itself, each with a fixed argument
# list and no shell, and takes no file name from the log or from a file the
# document wrote. LaTeX's restricted shell escape stays on, so that .eps
# figures are still converted.

# The root file names the compile accepts. pdflatex reads a name that starts
# with "-" as an option, and one that starts with "&" or "\" in its own way.
_SAFE_ROOT_NAME = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._-]*\.tex")

# latexmk's default limit on LaTeX runs ($max_repeat).
MAX_LATEX_RUNS = 5

# Seconds one whole compile may take; each latexmk run had the same limit.
COMPILE_TIMEOUT = 120

# Files that LaTeX, BibTeX, Biber or makeindex write and LaTeX reads back on its
# next run. A run that leaves all of them unchanged ends the compile.
_READ_BACK_EXTENSIONS = frozenset({
    ".aux", ".bbl", ".brf", ".ind", ".loa", ".lof", ".lot", ".nav", ".out",
    ".snm", ".thm", ".toc",
})

_AUX_INPUT = re.compile(r"\\@input\{([^}]*)\}")
_BIBDATA = re.compile(r"\\bibdata\{([^}]*)\}")
_BIB_REQUEST = re.compile(r"^\\(?:bibdata|bibstyle|citation)\{.*$", re.MULTILINE)
# A bib file named in Biber's control file, matched the way latexmk matches it.
_BCF_BIB_FILE = re.compile(
    r'^\s*<bcf:datasource type="file"\s+datatype="bibtex"\s*(.*)>(.+)</bcf:datasource>',
    re.MULTILINE,
)
_REMOTE_SOURCE = re.compile(r"^(?:http|https|ftp|ftps):")
_TOOL_ERROR_LINE = re.compile(r"error|I couldn't|I found no", re.IGNORECASE)


class CompileResult(NamedTuple):
    pdf_path: Optional[str]  # the pdf in the work directory after the compile, if any
    returncode: int  # exit status of the last pdflatex run
    latex_output: str  # what the last pdflatex run printed
    log: str  # each program's command line and output, in order
    warnings: List[str]


def reported_compile_error(returncode: int, log_text: str) -> Optional[str]:
    """Return the errors of a pdflatex run that wrote a pdf, or None if it was clean.

    pdflatex in nonstop mode writes a pdf past LaTeX errors, so a pdf on disk
    does not show that the compile succeeded; the exit status of the last
    pdflatex run does. The ``!`` lines only describe the failure.
    """
    if returncode == 0:
        return None
    lines = log_text.splitlines()
    errors: List[str] = []
    for index, line in enumerate(lines):
        if not line.startswith("!"):
            continue
        entry = line.rstrip()
        # TeX names the place on a following "l.<line> ..." line.
        for follow in lines[index + 1:index + 8]:
            if follow.startswith("l."):
                entry = f"{entry} ({follow.strip()})"
                break
        if entry not in errors:  # a run can repeat the same error
            errors.append(entry)
        if len(errors) >= 5:
            break
    return "\n".join(errors) if errors else f"pdflatex exited with status {returncode}"


def unsafe_root_name_error(root_name: str) -> Optional[str]:
    """Return why the compile refuses a root file name, or None if it accepts it."""
    if _SAFE_ROOT_NAME.fullmatch(root_name):
        return None
    return (
        f"did not compile {root_name!r}: a root file name may hold only ASCII "
        "letters, digits, '.', '_' and '-', and may not start with '-'"
    )


def _run_tool(argv: List[str], cwd: str, timeout: float) -> "subprocess.CompletedProcess[str]":
    """Run one program with a fixed argument list and no shell.

    On POSIX the program runs in its own process group, so that a timeout stops
    it together with the programs it started that stay in that group, such as
    one that LaTeX's restricted shell escape allows; a program that starts a
    session of its own outlives the timeout. Raises subprocess.TimeoutExpired
    after ``timeout`` seconds.
    """
    with subprocess.Popen(
        argv,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=os.name == "posix",
    ) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except BaseException:
            if os.name == "posix":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
            else:
                proc.kill()
            raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _latex_flags(pdflatex: str, cwd: str, timeout: float) -> List[str]:
    """Restricted shell escape, no ``%&`` first line and nonstop mode, as this pdflatex spells them.

    MiKTeX spells these options differently from TeX Live.
    """
    try:
        version = _run_tool([pdflatex, "--version"], cwd, timeout)
        miktex = "MiKTeX" in (version.stdout or "") + (version.stderr or "")
    except (OSError, subprocess.SubprocessError):
        miktex = False
    if miktex:
        return ["--restrict-write18", "--dont-parse-first-line", "--interaction=nonstopmode"]
    return ["-shell-restricted", "-no-parse-first-line", "-interaction=nonstopmode"]


def _inside(workdir: str, name: str) -> Optional[str]:
    """The real path of ``name`` taken relative to workdir, or None if it lies outside."""
    root = os.path.realpath(workdir)
    path = os.path.realpath(os.path.join(workdir, name))
    try:
        if os.path.commonpath([root, path]) == root:
            return path
    except ValueError:  # a path on another drive, on Windows
        pass
    return None


def _read_back_state(workdir: str) -> Dict[str, str]:
    """A digest of each file LaTeX reads back, keyed by its path under workdir."""
    state: Dict[str, str] = {}
    for dirpath, _dirs, files in os.walk(workdir):
        for name in files:
            if os.path.splitext(name)[1] not in _READ_BACK_EXTENSIONS:
                continue
            path = os.path.join(dirpath, name)
            try:
                with open(path, "rb") as f:
                    state[os.path.relpath(path, workdir)] = hashlib.sha256(f.read()).hexdigest()
            except OSError:
                continue
    return state


def _aux_texts(workdir: str, job: str) -> List[str]:
    """The text of <job>.aux and of each aux file it inputs, inside workdir."""
    texts: List[str] = []
    seen = set()
    pending = [job + ".aux"]
    while pending:
        path = _inside(workdir, pending.pop())
        if path is None or path in seen or not os.path.isfile(path):
            continue
        seen.add(path)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        texts.append(text)
        pending.extend(_AUX_INPUT.findall(text))
    return texts


def _bib_file_found(workdir: str, name: str, remaining: Callable[[], float]) -> bool:
    """Whether a declared bib file is in the work directory or where kpsewhich finds it."""
    if os.path.isfile(os.path.join(workdir, name)):
        return True
    kpsewhich = shutil.which("kpsewhich")
    if not kpsewhich or name.startswith("-"):
        return False
    try:
        found = _run_tool([kpsewhich, name], workdir, remaining())
    except OSError:
        return False
    return found.returncode == 0 and bool((found.stdout or "").strip())


def _tool_failure(label: str, result: "subprocess.CompletedProcess[str]") -> str:
    """The warning for a bibliography or index tool that exited with an error."""
    output = (result.stdout or "") + (result.stderr or "")
    detail = next(
        (line.strip() for line in output.splitlines() if _TOOL_ERROR_LINE.search(line)), ""
    )
    message = f"{label} exited with status {result.returncode}"
    return f"{message}: {detail}" if detail else message


def _update_bibliography(
    workdir: str,
    job: str,
    run: Callable[[List[str]], "subprocess.CompletedProcess[str]"],
    remaining: Callable[[], float],
    done: Optional[str],
    warnings: List[str],
) -> Optional[str]:
    """Run Biber or BibTeX when the document's bibliography request has changed.

    As latexmk does by default, it runs only when every declared bib file is
    found; otherwise the .bbl shipped with the source stays as it is. ``done``
    names the request handled last; the return value takes its place.
    """
    bcf_path = os.path.join(workdir, job + ".bcf")
    names: List[str] = []
    if os.path.isfile(bcf_path):
        with open(bcf_path, encoding="utf-8", errors="replace") as f:
            bcf = f.read()
        request = "biber:" + hashlib.sha256(bcf.encode("utf-8")).hexdigest()
        if request == done:
            return done
        for match in _BCF_BIB_FILE.finditer(bcf):
            tail, name = match.group(1), match.group(2).strip()
            if _REMOTE_SOURCE.match(name):
                continue  # Biber fetches it; latexmk does not count it as missing either
            if 'glob="true"' in tail and any(c in name for c in "*?["):
                continue
            names.append(name)
        label, program, arguments = "Biber", "biber", ["--noconf", job]
    else:
        texts = _aux_texts(workdir, job)
        lines = "\n".join(line for text in texts for line in _BIB_REQUEST.findall(text))
        if "\\bibdata{" not in lines:
            return done
        request = "bibtex:" + hashlib.sha256(lines.encode("utf-8")).hexdigest()
        if request == done:
            return done
        for text in texts:
            for group in _BIBDATA.findall(text):
                for name in group.split(","):
                    name = name.strip()
                    if name:
                        names.append(name if name.endswith(".bib") else name + ".bib")
        label, program, arguments = "BibTeX", "bibtex", [job]
    missing = [
        name for name in dict.fromkeys(names) if not _bib_file_found(workdir, name, remaining)
    ]
    if missing:
        if os.path.isfile(os.path.join(workdir, job + ".bbl")):
            outcome = f"the bibliography comes from the shipped {job}.bbl"
        else:
            outcome = "the bibliography is missing"
        warnings.append(
            f"{label} was not run because {', '.join(missing)} could not be found; {outcome}"
        )
        return request
    executable = shutil.which(program)
    if not executable:
        warnings.append(f"{label} is not installed, so the bibliography was not updated")
        return request
    result = run([executable, *arguments])
    if result.returncode != 0:
        warnings.append(_tool_failure(label, result))
    return request


def _update_index(
    workdir: str,
    job: str,
    run: Callable[[List[str]], "subprocess.CompletedProcess[str]"],
    done: Optional[str],
    warnings: List[str],
) -> Optional[str]:
    """Run makeindex on <job>.idx when it has changed; no other index file is used."""
    idx_path = os.path.join(workdir, job + ".idx")
    if not os.path.isfile(idx_path):
        return done
    with open(idx_path, "rb") as f:
        request = hashlib.sha256(f.read()).hexdigest()
    if request == done:
        return done
    executable = shutil.which("makeindex")
    if not executable:
        warnings.append("makeindex is not installed, so the index was not built")
        return request
    result = run([executable, job + ".idx"])
    if result.returncode != 0:
        warnings.append(_tool_failure("makeindex", result))
    return request


def compile_tree(workdir: str, root_name: str) -> CompileResult:
    """Compile ``root_name`` in ``workdir`` without latexmk and without a shell.

    pdflatex runs first. Biber or BibTeX and makeindex then run when the
    document needs them, and pdflatex runs again until the files it reads back
    stop changing, at most MAX_LATEX_RUNS times. The caller removes any pdf the
    work directory already held, so that a pdf found afterwards is this
    compile's. Raises ValueError for a root file name the compile refuses,
    FileNotFoundError when pdflatex is missing, and subprocess.TimeoutExpired
    when the whole compile takes longer than COMPILE_TIMEOUT seconds.
    """
    refusal = unsafe_root_name_error(root_name)
    if refusal:
        raise ValueError(refusal)
    pdflatex = shutil.which("pdflatex")
    if not pdflatex:
        raise FileNotFoundError("pdflatex not found")
    job = root_name[: -len(".tex")]
    deadline = time.monotonic() + COMPILE_TIMEOUT
    log: List[str] = []
    warnings: List[str] = []

    def remaining() -> float:
        return max(deadline - time.monotonic(), 0.0)

    def run(argv: List[str]) -> "subprocess.CompletedProcess[str]":
        if remaining() <= 0:
            raise subprocess.TimeoutExpired(argv, COMPILE_TIMEOUT)
        result = _run_tool(argv, workdir, remaining())
        log.append("$ " + " ".join(argv) + "\n" + (result.stdout or "") + (result.stderr or ""))
        return result

    latex_argv = [pdflatex, *_latex_flags(pdflatex, workdir, remaining()), root_name]
    bibliography: Optional[str] = None
    index: Optional[str] = None
    before = _read_back_state(workdir)
    runs = 0
    while True:
        latex = run(latex_argv)
        runs += 1
        bibliography = _update_bibliography(workdir, job, run, remaining, bibliography, warnings)
        index = _update_index(workdir, job, run, index, warnings)
        after = _read_back_state(workdir)
        if after == before:
            break
        if runs == MAX_LATEX_RUNS:
            warnings.append(
                f"LaTeX's output still changed after {MAX_LATEX_RUNS} runs; "
                "cross-references may be wrong"
            )
            break
        before = after
    pdf_path = os.path.join(workdir, job + ".pdf")
    return CompileResult(
        pdf_path if os.path.exists(pdf_path) else None,
        latex.returncode,
        (latex.stdout or "") + (latex.stderr or ""),
        "\n".join(log),
        list(dict.fromkeys(warnings)),
    )


# ---------------------------------------------------------------------------
# Pre-compile (lined preview)
# ---------------------------------------------------------------------------

def precompile_preview(
    source_dir: str, warnings: Optional[List[str]] = None
) -> Tuple[Optional[str], Optional[str]]:
    """Copy source to <source_dir>_lined_preview/, inject lineno only, compile.

    Returns (pdf_path_or_none, error_summary_or_none). The compile's warnings,
    such as a bibliography tool that failed, are added to ``warnings`` when a
    list is given.
    """
    preview_dir = source_dir.rstrip("/").rstrip("\\") + "_lined_preview"

    if os.path.exists(preview_dir):
        shutil.rmtree(preview_dir)
    shutil.copytree(source_dir, preview_dir)

    root_tex = find_root_tex(preview_dir)
    if not root_tex:
        return None, "No root .tex file found in source directory"

    # Read and inject minimal preamble (lineno only, no todonotes)
    with open(root_tex, encoding="utf-8", errors="replace") as f:
        content = f.read()

    # Inject \usepackage{lineno} after \documentclass
    if "\\usepackage{lineno}" not in content:
        pattern = r"(\\documentclass(?:\[[^\]]*\])?\{[^}]*\}[^\n]*\n)"
        m = re.search(pattern, content)
        if m:
            insert_pos = m.end()
            content = content[:insert_pos] + "\\usepackage{lineno}\n" + content[insert_pos:]

    # Wrap display math to avoid lineno conflicts
    content = wrap_display_math(content)

    # Inject \linenumbers after \begin{document}
    if "\\linenumbers" not in content:
        m = re.search(r"\\begin\{document\}", content)
        if m:
            insert_pos = m.end()
            content = content[:insert_pos] + "\n\\linenumbers\n\\setlength{\\linenumbersep}{2pt}\n" + content[insert_pos:]

    with open(root_tex, "w", encoding="utf-8") as f:
        f.write(content)

    root_tex_name = os.path.basename(root_tex)
    refusal = unsafe_root_name_error(root_tex_name)
    if refusal:
        return None, refusal
    if not shutil.which("pdflatex"):
        return None, "pdflatex not found"

    pdf_name = root_tex_name[: -len(".tex")] + ".pdf"
    pdf_path = os.path.join(preview_dir, pdf_name)
    # preview_dir is this tool's own copy of the source tree, so a pdf already in
    # it came from the source, such as a template's committed preview, not from
    # this run. Remove it, so that only a pdf this compile writes is its result.
    try:
        if os.path.exists(pdf_path):
            os.chmod(pdf_path, stat.S_IWRITE)  # Windows refuses to remove a read-only file
            os.remove(pdf_path)
    except OSError as e:
        return None, f"could not remove the copied {pdf_name} before compiling: {e}"

    try:
        result = compile_tree(preview_dir, root_tex_name)
    except subprocess.TimeoutExpired:
        return None, f"pre-compile timed out after {COMPILE_TIMEOUT}s"
    except Exception as e:
        return None, f"pre-compile failed: {e}"
    if warnings is not None:
        warnings.extend(result.warnings)

    if result.pdf_path:
        return result.pdf_path, reported_compile_error(result.returncode, result.latex_output)

    # Extract error summary
    error_lines = []
    for line in result.latex_output.splitlines():
        if line.startswith("!"):
            error_lines.append(line)
            if len(error_lines) >= 5:
                break
    error_summary = "\n".join(error_lines) if error_lines else "pre-compile failed (no PDF produced)"
    return None, error_summary
