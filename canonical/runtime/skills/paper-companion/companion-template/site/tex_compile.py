# SPDX-License-Identifier: GPL-3.0-or-later
"""Compile a LaTeX source tree with a bounded sequence of direct tool calls."""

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
