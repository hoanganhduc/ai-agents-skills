"""Regressions for the LaTeX annotator's \\todo labels.

Both defects pinned here live in the two functions that render an issue title
into a `\\todo` box, and both were invisible in a bare checkout: the skill's
``requirements.txt`` declares pylatexenc, but ``latex_annotator`` falls back to
an identity ``utf8tolatex`` when it is absent, and that fallback hides the
escaping defect completely.

* ``build_verifier_addition_todo`` read the issue's title and never used it.
  The other two renderers of the same ``additional_issues`` record print it
  (``pdf_annotator.py`` and ``zotero_note.py``), so the annotated LaTeX PDF --
  the skill's primary output -- was the one artifact of the three that showed a
  verifier-added issue with no title.
* ``build_reviewer_todo`` escaped the title, embedded it in the label, then
  escaped the label again. ``utf8tolatex`` is not idempotent, so a title reading
  "Erdős bound is off by 50%" reached the PDF as literal macro text.
"""

from __future__ import annotations

import importlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.test_never_matching_predicates import RUNTIME_SKILLS, load_module


SKILL_DIR = RUNTIME_SKILLS / "annotated-review"


def _load(name: str):
    return load_module(name, SKILL_DIR / f"{name}.py", extra_syspath=SKILL_DIR)


class VerifierAdditionKeepsItsTitleTests(unittest.TestCase):
    """A verifier addition reaches every artifact with its title attached."""

    # ASCII-only, so the assertions hold whether or not pylatexenc is installed.
    TITLE = "Lemma 3.2 assumes a connectivity Theorem 1 never establishes"
    ISSUE = {
        "severity": "major",
        "type": "unsupported",
        "title": TITLE,
        "body": "The induction step needs G-v connected.",
        "quote": "By induction on the number of vertices",
        "line_start": 42,
        "line_end": 44,
    }

    def setUp(self) -> None:
        self.latex = _load("latex_annotator")

    def test_the_todo_box_carries_the_title(self) -> None:
        self.assertIn(self.TITLE, self.latex.build_verifier_addition_todo(self.ISSUE))

    def test_the_marker_and_severity_are_still_there(self) -> None:
        todo = self.latex.build_verifier_addition_todo(self.ISSUE)
        self.assertIn("+ VERIFIER ADDITION", todo)
        self.assertIn("MAJOR", todo)
        self.assertIn(self.ISSUE["body"], todo)

    def test_the_title_survives_into_the_annotated_tex(self) -> None:
        tex = "\n".join([
            r"\documentclass{article}",
            r"\begin{document}",
            r"By induction on the number of vertices, the claim holds.",
            r"\end{document}",
        ])
        out = self.latex.annotate_file(tex, [], {}, {}, [self.ISSUE])
        self.assertIn(self.TITLE, out)

    def test_the_companion_html_renders_the_same_title(self) -> None:
        """The cross-check: two artifacts built from one record must agree."""

        note = _load("zotero_note")
        html = note.build_note_html(
            {
                "meta": {"title": "A paper"},
                "annotations": [],
                "verification": {"results": [], "additional_issues": [self.ISSUE]},
            },
            paper_title="A paper",
        )
        self.assertIn(self.TITLE, html)

    def test_the_pdf_renderer_still_prints_it(self) -> None:
        """pdf_annotator needs PyMuPDF to import, so its contract is read from
        source: it is the third renderer of this record and the reason the LaTeX
        one dropping the title was a disagreement rather than a house style."""

        source = (SKILL_DIR / "pdf_annotator.py").read_text(encoding="utf-8")
        self.assertIn('f"[VERIFIER ADDITION', source)
        self.assertIn('f"{title}\\n\\n{body}"', source)


class ReviewerTodoEscapesExactlyOnceTests(unittest.TestCase):
    """The title is escaped where the label is emitted, and nowhere else."""

    TITLE = "50% of a_b cases"
    ANN = {
        "severity": "major",
        "type": "unsupported",
        "title": TITLE,
        "body": "See section 3.",
        "line_start": 42,
        "line_end": 44,
    }

    def setUp(self) -> None:
        self.latex = _load("latex_annotator")
        # A stand-in with the property that matters: escaping is not idempotent,
        # exactly like pylatexenc's utf8tolatex. Patching it keeps the test
        # honest in a checkout where the declared dependency is not installed,
        # where the module's fallback escaper is the identity and would let a
        # double escape pass unnoticed.
        self.latex.utf8tolatex = self._escape

    @staticmethod
    def _escape(text: str, non_ascii_only: bool = False, **_kwargs) -> str:
        return text.replace("\\", "{\\textbackslash}").replace("%", "{\\%}").replace("_", "{\\_}")

    def test_the_stand_in_is_not_idempotent(self) -> None:
        once = self._escape(self.TITLE)
        self.assertNotEqual(once, self._escape(once))

    def test_the_title_appears_escaped_once(self) -> None:
        todo = self.latex.build_reviewer_todo(self.ANN)
        self.assertIn(self._escape(self.TITLE), todo)

    def test_no_escape_of_an_escape_reaches_the_output(self) -> None:
        todo = self.latex.build_reviewer_todo(self.ANN)
        self.assertNotIn("{\\{\\textbackslash}", todo)
        self.assertNotIn(self._escape(self._escape(self.TITLE)), todo)

    def test_the_verifier_addition_label_is_escaped_once_too(self) -> None:
        todo = self.latex.build_verifier_addition_todo(self.ANN)
        self.assertIn(self._escape(self.TITLE), todo)
        self.assertNotIn(self._escape(self._escape(self.TITLE)), todo)

    def test_the_real_escaper_is_the_one_being_modelled(self) -> None:
        """When the declared dependency is present, pin the property on it."""

        try:
            from pylatexenc.latexencode import utf8tolatex
        except ImportError:  # pragma: no cover - dependency is optional here
            self.skipTest("pylatexenc not installed")
        once = utf8tolatex(self.TITLE, non_ascii_only=False)
        self.assertNotEqual(once, utf8tolatex(once, non_ascii_only=False))


if __name__ == "__main__":
    unittest.main()


class AnnotationsOnIncludedFilesReachThePdfTests(unittest.TestCase):
    r"""A comment the annotator could not write must not pass as a done review.

    The root .tex write is unguarded, so it stops the run. Every other file --
    the \input sections a real manuscript is made of -- went through a write
    wrapped in ``except OSError: pass``. The annotated tree still carried the
    preamble and the metadata box, so the PDF compiled and read as a complete
    review with a reviewer's comment missing from it.
    """

    REVIEW = {
        "meta": {"title": "A Note on Tight Bounds", "reviewer": "R1"},
        "annotations": [{
            "file": "sec1.tex", "quote": "The bound is tight for all",
            "severity": "major", "type": "correctness",
            "title": "Counterexample at n=4",
            "body": "The bound fails for n=4; see the construction below.",
            "line_start": 3, "line_end": 3,
        }],
    }

    def _paper(self, *, read_only_section, stray=False):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        src = base / "paper"
        src.mkdir()
        (src / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\n"
            "\\input{sec1}\n\\end{document}\n", encoding="utf-8")
        (src / "sec1.tex").write_text(
            "\\section{Bounds}\n\nThe bound is tight for all $n \\ge 3$.\n\nMore.\n",
            encoding="utf-8")
        if stray:
            (src / "notes.tex").write_text(
                "\\section{Notes}\n\nPlain text only.\n", encoding="utf-8")
            os.chmod(src / "notes.tex", stat.S_IRUSR | stat.S_IRGRP)
        if read_only_section:
            os.chmod(src / "sec1.tex", stat.S_IRUSR | stat.S_IRGRP)
        return str(src)

    def test_a_writable_section_gets_its_annotation(self):
        out = _load("latex_annotator").annotate_tree(
            self._paper(read_only_section=False), self.REVIEW)
        self.assertIn("Counterexample at n=4",
                      (Path(out) / "sec1.tex").read_text(encoding="utf-8"))

    def test_a_section_that_cannot_be_written_stops_the_run(self):
        with self.assertRaises(OSError):
            _load("latex_annotator").annotate_tree(
                self._paper(read_only_section=True), self.REVIEW)

    def test_an_unwritable_file_with_nothing_to_inject_is_left_alone(self):
        """The fix must not fail a review over a stray read-only .tex."""
        out = _load("latex_annotator").annotate_tree(
            self._paper(read_only_section=False, stray=True), self.REVIEW)
        self.assertIn("Counterexample at n=4",
                      (Path(out) / "sec1.tex").read_text(encoding="utf-8"))


def _stub_pdflatex(base, *, writes_pdf, error=None, returncode=0):
    """Put a stub pdflatex first on PATH: it answers --version, writes the job's
    pdf when told to, prints ``error`` and exits with ``returncode``."""
    bin_dir = base / "bin"
    bin_dir.mkdir()
    implementation = base / "pdflatex_stub.py"
    implementation.write_text(
        "from pathlib import Path\n"
        "import sys\n"
        "if sys.argv[1:] == ['--version']:\n"
        "    print('pdfTeX 3.141592653 (stub)')\n"
        "    sys.exit(0)\n"
        + ("Path(Path(sys.argv[-1]).stem + '.pdf').write_bytes(b'%PDF-1.4')\n" if writes_pdf else "")
        + (f"print({error!r})\n" if error else "")
        + f"sys.exit({returncode})\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        (bin_dir / "pdflatex.cmd").write_text(
            "@echo off\r\nchcp 65001 >nul\r\n"
            f'"{sys.executable}" "{implementation}" %*\r\n'
            "exit /b %ERRORLEVEL%\r\n",
            encoding="utf-8",
        )
    else:
        (bin_dir / "pdflatex").write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{implementation}" "$@"\n', encoding="utf-8"
        )
        os.chmod(bin_dir / "pdflatex", 0o755)
    return bin_dir


def _run_review(bin_dir, *args):
    """Run review.py with ``bin_dir`` first on PATH; return the parsed stdout."""
    env = {**os.environ,
           "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
           "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.run(
        [sys.executable, str(SKILL_DIR / "review.py"), *args],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=300)
    return json.loads(proc.stdout)


def _annotator_for_review():
    """The latex_annotator module that review.py's lazy imports resolve to.

    review.py puts its own directory first on sys.path and imports
    latex_annotator by name inside compile_latex, so a fake has to go on that
    module, not on a copy loaded by path. Load review first.
    """
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        return importlib.import_module("latex_annotator")
    finally:
        sys.dont_write_bytecode = previous


def _which(*missing):
    """A shutil.which that finds every program in /usr/bin except ``missing``."""
    return lambda name: None if name in missing else f"/usr/bin/{name}"


class FakeTex:
    """A stand-in for latex_annotator._run_tool that records each command.

    Keyword arguments map a program name to a function (argv, cwd) that plays
    the program and returns a CompletedProcess; any other program succeeds and
    prints nothing. ``--version`` answers with ``version`` and is not recorded.
    """

    def __init__(self, version="pdfTeX 3.141592653 (TeX Live 2023)", **programs):
        self.version = version
        self.programs = programs
        self.calls = []
        self.timeouts = []

    def __call__(self, argv, cwd, timeout):
        argv = list(argv)
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, self.version + "\n", "")
        self.calls.append(argv)
        self.timeouts.append(timeout)
        play = self.programs.get(Path(argv[0]).stem)
        if play is None:
            return subprocess.CompletedProcess(argv, 0, "", "")
        return play(argv, Path(cwd))

    def runs(self, program):
        return [argv for argv in self.calls if Path(argv[0]).stem == program]


def _latex(writes=None, *, returncode=0, output="", pdf=True):
    """A pdflatex player: writes the given files and the job's pdf, prints ``output``.

    ``writes`` is a dict of file name to text, or a function returning one, which
    is called on each run.
    """
    def play(argv, cwd):
        files = writes() if callable(writes) else (writes or {})
        for name, text in files.items():
            (cwd / name).write_text(text, encoding="utf-8")
        if pdf:
            (cwd / (Path(argv[-1]).stem + ".pdf")).write_bytes(b"%PDF-1.5 this run\n")
        return subprocess.CompletedProcess(argv, returncode, output, "")
    return play


TEX = "\\documentclass{article}\n\\begin{document}\nHi.\n\\end{document}\n"
LATEX_FLAGS = ["-shell-restricted", "-no-parse-first-line", "-interaction=nonstopmode"]


class PrecompileStdoutStaysParseableTests(unittest.TestCase):
    """Success was the one precompile outcome a caller could not parse.

    The error branch prints the envelope alone, so json.loads() works on it.
    The success branch printed the envelope and then the bare path, so
    json.loads() raised "Extra data: line 2" on exactly the runs that worked.
    A stub pdflatex keeps this end-to-end without a LaTeX install.
    """

    def _run(self, succeed):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        src = base / "paper"
        src.mkdir()
        (src / "main.tex").write_text(TEX, encoding="utf-8")
        bin_dir = _stub_pdflatex(
            base, writes_pdf=succeed,
            error=None if succeed else "! LaTeX Error: stub failure",
            returncode=0 if succeed else 1)
        return _run_review(bin_dir, "--precompile-only", "--source", str(src))

    def test_a_successful_precompile_prints_one_json_object(self):
        payload = self._run(succeed=True)      # raised "Extra data: line 2"
        self.assertEqual(payload["status"], "ok")
        self.assertTrue(payload["pdf"].endswith(".pdf"), payload)

    def test_a_failed_precompile_still_prints_one_json_object(self):
        payload = self._run(succeed=False)
        self.assertEqual(payload["status"], "error")


class AutoFixRetryPdfSurvivesALogWriteFailureTests(unittest.TestCase):
    """A pdf the auto-fix retry produced is returned even if the log append fails.

    ``compile_latex`` appended the retry transcript to ``compile.log`` and then
    checked for the pdf, both inside one ``try``. An append that raises --
    ENOSPC, a read-only mount, a quota -- therefore jumped straight over the
    existence check to ``except Exception: pass``, and the function reported the
    original LaTeX error while the repaired pdf sat next to the .tex file. The
    log records the retry; it does not decide it.

    pdflatex is absent on ordinary CI images, so ``shutil.which`` and the
    program runner are faked here; everything else is the real
    ``compile_latex``, and the fake only makes the retry succeed, which is the
    case the defect threw away.
    """

    ENOSPC = 28

    def _fixture(self, tmp: Path) -> None:
        (tmp / "paper.tex").write_text(
            "\\documentclass{article}\\begin{document}x\\end{document}\n",
            encoding="utf-8",
        )

    def _compile(self, tmp: Path, *, retry_emits_pdf: bool, opener):
        review = _load("review")
        runs = {"n": 0}

        def pdflatex(argv, cwd):
            runs["n"] += 1
            if runs["n"] == 2 and retry_emits_pdf:
                (tmp / "paper.pdf").write_bytes(b"%PDF-1.5 fixture\n")
            return subprocess.CompletedProcess(argv, 0, "log text\n", "")

        with mock.patch.object(
            _annotator_for_review(), "_run_tool", FakeTex(pdflatex=pdflatex)
        ), mock.patch.object(review.shutil, "which", _which()), mock.patch.object(
            review, "extract_compile_error", lambda path: "! Undefined control sequence."
        ), mock.patch.object(
            review, "attempt_autofix", lambda *args: "removed a bad macro"
        ), mock.patch.object(
            review, "extract_latex_warnings", lambda text: []
        ), mock.patch.object(review, "open", opener, create=True):
            return review.compile_latex(str(tmp), "paper.tex"), runs["n"]

    def _failing_append(self, tmp: Path):
        real_open = open

        def opener(path, mode="r", *args, **kwargs):
            if "a" in mode and str(path) == str(tmp / "compile.log"):
                raise OSError(self.ENOSPC, "No space left on device")
            return real_open(path, mode, *args, **kwargs)

        return opener

    def test_a_full_disk_on_the_log_does_not_discard_the_retry_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            self._fixture(tmp)

            (pdf, error, warnings), runs = self._compile(
                tmp, retry_emits_pdf=True, opener=self._failing_append(tmp)
            )

            self.assertEqual(runs, 2)
            self.assertTrue((tmp / "paper.pdf").is_file())
            self.assertEqual(pdf, os.path.join(str(tmp), "paper.pdf"))
            self.assertIsNone(error)
            self.assertEqual(warnings, ["Auto-fix applied: removed a bad macro"])

    def test_the_retry_pdf_is_returned_when_the_log_append_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            self._fixture(tmp)

            (pdf, error, _warnings), runs = self._compile(
                tmp, retry_emits_pdf=True, opener=open
            )

            self.assertEqual(runs, 2)
            self.assertEqual(pdf, os.path.join(str(tmp), "paper.pdf"))
            self.assertIsNone(error)
            self.assertIn(
                "AUTO-FIX RETRY",
                (tmp / "compile.log").read_text(encoding="utf-8"),
            )

    def test_a_retry_that_produces_no_pdf_still_reports_the_error(self) -> None:
        # Anchors the two above: the fixture reports a pdf because the retry
        # made one, not because the check was loosened.
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            self._fixture(tmp)

            (pdf, error, warnings), runs = self._compile(
                tmp, retry_emits_pdf=False, opener=self._failing_append(tmp)
            )

            self.assertEqual(runs, 2)
            self.assertIsNone(pdf)
            self.assertEqual(error, "! Undefined control sequence.")
            self.assertEqual(warnings, [])


class AStalePdfIsNotACompileResultTests(unittest.TestCase):
    """A pdf copied from the source tree passed for this run's compile result.

    Both compile paths copy the whole source tree before compiling, so a pdf
    already in it -- the author's manuscript template ships ``main.pdf`` as its
    own preview -- sits in the copy when pdflatex starts. Both then took "the
    pdf exists" as success: a compile that failed before writing a page
    returned the old file with no error, and a pdf written past errors came
    back with no error either. Only a pdf this run wrote counts, and an error is
    reported even when a pdf exists.

    pdflatex is absent on ordinary CI images, so ``shutil.which`` and the
    program runner are faked; the fake writes a pdf only when told to.
    """

    ERROR = "! Undefined control sequence."

    def _compile(self, tmp, *, writes_pdf, returncode, log):
        review = _load("review")
        fake = FakeTex(pdflatex=_latex(returncode=returncode, output=log, pdf=writes_pdf))
        with mock.patch.object(_annotator_for_review(), "_run_tool", fake), \
                mock.patch.object(review.shutil, "which", _which()), \
                mock.patch.object(review, "attempt_autofix", lambda *args: None):
            return review.compile_latex(str(tmp), "paper.tex")

    def _preview(self, src, *, writes_pdf, returncode, log):
        annotator = _load("latex_annotator")
        fake = FakeTex(pdflatex=_latex(returncode=returncode, output=log, pdf=writes_pdf))
        with mock.patch.object(annotator, "_run_tool", fake), \
                mock.patch.object(annotator.shutil, "which", _which()):
            return annotator.precompile_preview(str(src))

    def _source(self, *, stale_pdf):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        src = base / "paper"
        src.mkdir()
        (src / "main.tex").write_text(TEX, encoding="utf-8")
        if stale_pdf:
            (src / "main.pdf").write_bytes(b"%PDF-1.4 template preview\n")
        return src

    def test_a_failed_compile_does_not_return_the_copied_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            (tmp / "paper.tex").write_text(TEX, encoding="utf-8")
            (tmp / "paper.pdf").write_bytes(b"%PDF-1.4 stale copy\n")

            pdf, error, _warnings = self._compile(
                tmp, writes_pdf=False, returncode=1, log=self.ERROR + "\n"
            )

            self.assertIsNone(pdf)
            self.assertIn("Undefined control sequence", error)

    def test_a_pdf_written_past_errors_comes_with_the_error(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            (tmp / "paper.tex").write_text(TEX, encoding="utf-8")

            pdf, error, _warnings = self._compile(
                tmp, writes_pdf=True, returncode=1, log=self.ERROR + "\n"
            )

            self.assertEqual(pdf, os.path.join(str(tmp), "paper.pdf"))
            self.assertIn("Undefined control sequence", error)

    def test_a_clean_rebuild_replaces_the_copied_pdf_and_reports_no_error(self) -> None:
        # Anchors the two above: a clean run still succeeds, with its own pdf.
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            (tmp / "paper.tex").write_text(TEX, encoding="utf-8")
            (tmp / "paper.pdf").write_bytes(b"%PDF-1.4 stale copy\n")

            pdf, error, _warnings = self._compile(
                tmp, writes_pdf=True, returncode=0, log="Output written on paper.pdf\n"
            )

            self.assertEqual(pdf, os.path.join(str(tmp), "paper.pdf"))
            self.assertIsNone(error)
            self.assertEqual((tmp / "paper.pdf").read_bytes(), b"%PDF-1.5 this run\n")

    def test_a_failed_preview_does_not_return_the_copied_pdf(self) -> None:
        src = self._source(stale_pdf=True)

        pdf, error = self._preview(
            src, writes_pdf=False, returncode=1, log=self.ERROR + "\n"
        )

        self.assertIsNone(pdf)
        self.assertIn("Undefined control sequence", error)
        # The author's own file is left alone; only the working copy changes.
        self.assertEqual((src / "main.pdf").read_bytes(), b"%PDF-1.4 template preview\n")

    def test_a_preview_written_past_errors_comes_with_the_error(self) -> None:
        src = self._source(stale_pdf=False)

        pdf, error = self._preview(
            src, writes_pdf=True, returncode=1, log=self.ERROR + "\n"
        )

        self.assertTrue(pdf and pdf.endswith("main.pdf"), pdf)
        self.assertIn("Undefined control sequence", error)

    def test_a_clean_preview_reports_no_error(self) -> None:
        src = self._source(stale_pdf=True)

        pdf, error = self._preview(
            src, writes_pdf=True, returncode=0, log="Output written on main.pdf\n"
        )

        self.assertTrue(pdf and pdf.endswith("main.pdf"), pdf)
        self.assertIsNone(error)


class PrecompileReportsErrorsBesideAPdfTests(unittest.TestCase):
    """The precompile envelope names the error when pdflatex wrote a pdf past it.

    pdflatex in nonstop mode writes a pdf past LaTeX errors. The envelope
    reported such a run as a plain success, so a caller had no sign that the
    preview might be incomplete. A stub pdflatex keeps this end-to-end without
    a LaTeX install: the stub writes the pdf, prints a LaTeX error and fails.
    """

    def test_a_preview_pdf_written_past_errors_comes_with_its_compile_error(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        src = base / "paper"
        src.mkdir()
        (src / "main.tex").write_text(TEX, encoding="utf-8")
        bin_dir = _stub_pdflatex(
            base, writes_pdf=True, error="! LaTeX Error: stub failure", returncode=1)

        payload = _run_review(bin_dir, "--precompile-only", "--source", str(src))

        self.assertEqual(payload["status"], "ok", payload)
        self.assertTrue(payload["pdf"].endswith(".pdf"), payload)
        self.assertIn("stub failure", payload.get("compile_error", ""), payload)


class CompileErrorReportingTests(unittest.TestCase):
    """How a pdflatex run that wrote a pdf is judged and described.

    The exit status of the last pdflatex run decides whether the compile
    failed; it is non-zero when an error remains even if ``-file-line-error``
    leaves no ``!`` line. The ``!`` lines only describe the failure, once each,
    with their place.
    """

    def setUp(self) -> None:
        self.report = _load("latex_annotator").reported_compile_error

    def test_a_zero_exit_is_clean(self) -> None:
        self.assertIsNone(self.report(0, "! Undefined control sequence.\nl.3 \\foo\n"))

    def test_a_failed_exit_without_error_lines_still_reports(self) -> None:
        self.assertEqual(
            self.report(1, "./main.tex:3: Undefined control sequence.\n"),
            "pdflatex exited with status 1",
        )

    def test_an_error_printed_twice_is_reported_once_with_its_place(self) -> None:
        log = (
            "! Undefined control sequence.\nl.3 \\foo\n\n"
            "! Undefined control sequence.\nl.3 \\foo\n"
        )
        self.assertEqual(self.report(1, log), "! Undefined control sequence. (l.3 \\foo)")


class BothCompilePathsAndTheRetryAreJudgedTests(unittest.TestCase):
    """Both compile paths run pdflatex the same way, and the auto-fix retry is judged too.

    The retry is judged like the first run: a pdf written past errors comes
    with its error, and a retry that did not finish is not reported clean.
    """

    def test_both_compile_paths_run_pdflatex_with_fixed_arguments(self) -> None:
        review = _load("review")
        preview_annotator = _load("latex_annotator")
        fake = FakeTex(pdflatex=_latex())
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            (tmp / "paper.tex").write_text(TEX, encoding="utf-8")
            src = tmp / "src"
            src.mkdir()
            (src / "main.tex").write_text(TEX, encoding="utf-8")
            with mock.patch.object(_annotator_for_review(), "_run_tool", fake), \
                    mock.patch.object(preview_annotator, "_run_tool", fake), \
                    mock.patch.object(review.shutil, "which", _which()):
                review.compile_latex(str(tmp), "paper.tex")
                preview_annotator.precompile_preview(str(src))

        self.assertEqual(fake.calls, [
            ["/usr/bin/pdflatex", *LATEX_FLAGS, "paper.tex"],
            ["/usr/bin/pdflatex", *LATEX_FLAGS, "main.tex"],
        ])

    def _retry(self, tmp, second):
        review = _load("review")
        runs = {"n": 0}

        def pdflatex(argv, cwd):
            runs["n"] += 1
            if runs["n"] == 1:
                return subprocess.CompletedProcess(
                    argv, 1, "! LaTeX Error: Option clash for package todonotes.\n", ""
                )
            return second(argv, cwd)

        with mock.patch.object(
            _annotator_for_review(), "_run_tool", FakeTex(pdflatex=pdflatex)
        ), mock.patch.object(review.shutil, "which", _which()), mock.patch.object(
            review, "attempt_autofix", lambda *args: "fixed a clash"
        ):
            return review.compile_latex(str(tmp), "paper.tex"), runs["n"]

    def test_a_retry_pdf_written_past_errors_comes_with_the_error(self) -> None:
        def second(argv, cwd):
            (cwd / "paper.pdf").write_bytes(b"%PDF-1.5 retry\n")
            return subprocess.CompletedProcess(
                argv, 1, "! Undefined control sequence.\nl.2 \\bad\n", ""
            )

        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            (tmp / "paper.tex").write_text(TEX, encoding="utf-8")
            (pdf, error, warnings), runs = self._retry(tmp, second)

        self.assertEqual(runs, 2)
        self.assertTrue(pdf.endswith("paper.pdf"), pdf)
        self.assertEqual(error, "! Undefined control sequence. (l.2 \\bad)")
        self.assertEqual(warnings, ["Auto-fix applied: fixed a clash"])

    def test_a_retry_that_did_not_finish_is_not_reported_clean(self) -> None:
        def second(argv, cwd):
            (cwd / "paper.pdf").write_bytes(b"%PDF-1.5 partly written\n")
            raise subprocess.TimeoutExpired(argv, 120)

        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            (tmp / "paper.tex").write_text(TEX, encoding="utf-8")
            (pdf, error, _warnings), runs = self._retry(tmp, second)

        self.assertEqual(runs, 2)
        self.assertTrue(pdf.endswith("paper.pdf"), pdf)
        self.assertEqual(error, "auto-fix retry did not finish")


class ReviewModeReportsErrorsBesideAPdfTests(unittest.TestCase):
    """Review mode names the compile error when pdflatex wrote the pdf past it.

    The annotated pdf is the skill's primary output, so a pdf written past
    errors must arrive with ``compile_error`` set and a warning, not as a clean
    result. The same stub pdflatex as the precompile test.
    """

    REVIEW = {
        "meta": {
            "reviewed_at": "2026-12-19",
            "focus": "correctness",
            "agents": [{"role": "reviewer", "model": "m", "thinking": "high"}],
        },
        "annotations": [{
            "file": "main.tex", "page": 1, "type": "unsupported", "severity": "major",
            "title": "Unjustified step", "body": "The step is not justified.",
            "quote": "The bound holds for all graphs", "line_start": 3, "line_end": 3,
        }],
    }

    def test_an_annotated_pdf_written_past_errors_comes_with_its_compile_error(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        src = base / "paper"
        src.mkdir()
        (src / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\n"
            "The bound holds for all graphs.\n\\end{document}\n",
            encoding="utf-8")
        review_file = base / "review.json"
        review_file.write_text(json.dumps(self.REVIEW), encoding="utf-8")
        bin_dir = _stub_pdflatex(
            base, writes_pdf=True, error="! LaTeX Error: stub failure", returncode=1)

        payload = _run_review(bin_dir, "--review-file", str(review_file), "--source", str(src))

        self.assertEqual(payload["status"], "ok", payload)
        self.assertTrue(payload["outputs"]["latex_pdf"].endswith(".pdf"), payload)
        self.assertIn("stub failure", payload["compile_error"] or "", payload)
        self.assertTrue(
            any("LaTeX reported errors" in w for w in payload["warnings"]), payload
        )


class CompileWithoutLatexmkTests(unittest.TestCase):
    """compile_tree runs each program itself, with fixed arguments and no shell.

    latexmk ran every program it called through a shell, and file names in
    those command lines came from the document: the root file name, an index
    file the log named, a shipped .fdb_latexmk. A crafted source tree could so
    run commands. These tests play the TeX programs with a fake runner, so they
    need no LaTeX install.
    """

    def setUp(self) -> None:
        self.annotator = _load("latex_annotator")
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        self.work = base
        (base / "main.tex").write_text(TEX, encoding="utf-8")

    def _compile(self, fake, *, missing=(), root="main.tex"):
        with mock.patch.object(self.annotator, "_run_tool", fake), \
                mock.patch.object(self.annotator.shutil, "which", _which(*missing)):
            return self.annotator.compile_tree(str(self.work), root)

    def test_pdflatex_runs_with_restricted_shell_escape_and_no_first_line_options(self):
        fake = FakeTex(pdflatex=_latex())
        result = self._compile(fake)
        self.assertEqual(fake.calls, [["/usr/bin/pdflatex", *LATEX_FLAGS, "main.tex"]])
        self.assertEqual(result.pdf_path, str(self.work / "main.pdf"))
        self.assertEqual(result.returncode, 0)

    def test_miktex_gets_its_own_spelling_of_the_same_options(self):
        fake = FakeTex(version="MiKTeX-pdfTeX 4.19 (MiKTeX 24.4)", pdflatex=_latex())
        self._compile(fake)
        self.assertEqual(fake.calls, [[
            "/usr/bin/pdflatex", "--restrict-write18", "--dont-parse-first-line",
            "--interaction=nonstopmode", "main.tex",
        ]])

    def test_a_root_name_outside_the_safe_set_is_not_compiled(self):
        for name in ("a`date>M`.tex", "my paper.tex", "-x.tex", "b\u00e0i.tex",
                     "$(id).tex", "a;b.tex", "main.tex\n"):
            with self.subTest(name=name):
                self.assertIsNotNone(self.annotator.unsafe_root_name_error(name))
                fake = FakeTex(pdflatex=_latex())
                with self.assertRaises(ValueError):
                    self._compile(fake, root=name)
                self.assertEqual(fake.calls, [])
        for name in ("main.tex", "paper_v2.tex", "a.b-c.tex", "_x.tex"):
            with self.subTest(name=name):
                self.assertIsNone(self.annotator.unsafe_root_name_error(name))

    def test_both_callers_refuse_an_unsafe_root_name_without_running_anything(self):
        review = _load("review")
        name = "a`b`.tex"  # a valid file name on Windows too
        fake = FakeTex(pdflatex=_latex())
        src = self.work / "src"
        src.mkdir()
        (src / name).write_text(TEX, encoding="utf-8")
        with mock.patch.object(_annotator_for_review(), "_run_tool", fake), \
                mock.patch.object(self.annotator, "_run_tool", fake), \
                mock.patch.object(review.shutil, "which", _which()):
            pdf, error, warnings = review.compile_latex(str(self.work), name)
            preview_pdf, preview_error = self.annotator.precompile_preview(str(src))
        self.assertIsNone(pdf)
        self.assertIn("did not compile", error)
        self.assertIsNone(preview_pdf)
        self.assertIn("did not compile", preview_error)
        self.assertEqual(fake.calls, [])

    def test_no_file_name_comes_from_the_log(self):
        # The document writes an index file whose name holds a command and says
        # so in the log, which latexmk turned into a makeindex command line.
        crafted = "x`date`.idx"
        fake = FakeTex(pdflatex=_latex(
            {crafted: ""}, output=f"Writing index file {crafted}\n"))
        self._compile(fake)
        self.assertEqual(fake.runs("makeindex"), [])
        for argv in fake.calls:
            self.assertFalse(any("`" in arg for arg in argv), argv)

    def test_makeindex_runs_on_the_job_index_only(self):
        def makeindex(argv, cwd):
            (cwd / "main.ind").write_text("\\begin{theindex}\\end{theindex}\n", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, "", "")

        fake = FakeTex(
            pdflatex=_latex({"main.idx": "\\indexentry{word}{1}\n", "other.idx": ""}),
            makeindex=makeindex,
        )
        self._compile(fake)
        self.assertEqual(fake.runs("makeindex"), [["/usr/bin/makeindex", "main.idx"]])

    def _aux(self, extra=""):
        return {"main.aux": "\\citation{k}\n\\bibstyle{plain}\n\\bibdata{refs}\n" + extra}

    def test_bibtex_runs_when_every_bib_file_is_found(self):
        (self.work / "refs.bib").write_text("@misc{k, title={T}}\n", encoding="utf-8")
        fake = FakeTex(pdflatex=_latex(self._aux()))
        result = self._compile(fake)
        self.assertEqual(fake.runs("bibtex"), [["/usr/bin/bibtex", "main"]])
        self.assertEqual(result.warnings, [])

    def test_a_missing_bib_file_keeps_the_shipped_bbl(self):
        shipped = "\\begin{thebibliography}{1}\\bibitem{k} T.\\end{thebibliography}\n"
        (self.work / "main.bbl").write_text(shipped, encoding="utf-8")
        fake = FakeTex(pdflatex=_latex(self._aux()))
        result = self._compile(fake, missing=("kpsewhich",))
        self.assertEqual(fake.runs("bibtex"), [])
        self.assertEqual((self.work / "main.bbl").read_text(encoding="utf-8"), shipped)
        self.assertEqual(result.warnings, [
            "BibTeX was not run because refs.bib could not be found; "
            "the bibliography comes from the shipped main.bbl"
        ])

    def test_a_bib_file_that_kpsewhich_finds_counts_as_found(self):
        fake = FakeTex(
            pdflatex=_latex(self._aux()),
            kpsewhich=lambda argv, cwd: subprocess.CompletedProcess(
                argv, 0, "/usr/local/share/texmf/bibtex/bib/refs.bib\n", ""),
        )
        self._compile(fake)
        self.assertEqual(fake.runs("kpsewhich"), [["/usr/bin/kpsewhich", "refs.bib"]])
        self.assertEqual(fake.runs("bibtex"), [["/usr/bin/bibtex", "main"]])

    def test_biber_runs_without_a_config_file_when_there_is_a_bcf(self):
        (self.work / "refs.bib").write_text("@misc{k, title={T}}\n", encoding="utf-8")
        bcf = ('<bcf:controlfile>\n'
               '  <bcf:datasource type="file" datatype="bibtex" glob="false">refs.bib</bcf:datasource>\n'
               '</bcf:controlfile>\n')
        fake = FakeTex(pdflatex=_latex({"main.bcf": bcf}))
        self._compile(fake)
        self.assertEqual(fake.runs("biber"), [["/usr/bin/biber", "--noconf", "main"]])
        self.assertEqual(fake.runs("bibtex"), [])

    def test_a_remote_bib_source_does_not_count_as_missing(self):
        # As in latexmk: Biber fetches it, so it is not a file to look for.
        bcf = ('<bcf:datasource type="file" datatype="bibtex" glob="false">'
               'https://example.org/refs.bib</bcf:datasource>\n')
        fake = FakeTex(pdflatex=_latex({"main.bcf": bcf}))
        self._compile(fake, missing=("kpsewhich",))
        self.assertEqual(fake.runs("biber"), [["/usr/bin/biber", "--noconf", "main"]])

    def test_latex_runs_again_until_the_files_it_reads_back_stop_changing(self):
        versions = iter(["first", "second", "second", "second"])
        fake = FakeTex(pdflatex=_latex(lambda: {"main.aux": next(versions)}))
        result = self._compile(fake)
        self.assertEqual(len(fake.runs("pdflatex")), 3)
        self.assertEqual(result.warnings, [])

    def test_latex_runs_at_most_five_times(self):
        count = iter(range(100))
        fake = FakeTex(pdflatex=_latex(lambda: {"main.aux": str(next(count))}))
        result = self._compile(fake)
        self.assertEqual(len(fake.runs("pdflatex")), self.annotator.MAX_LATEX_RUNS)
        self.assertEqual(self.annotator.MAX_LATEX_RUNS, 5)  # latexmk's $max_repeat
        self.assertEqual(result.warnings, [
            "LaTeX's output still changed after 5 runs; cross-references may be wrong"
        ])

    def test_one_deadline_covers_the_whole_compile(self):
        clock = {"now": 1000.0}
        count = iter(range(100))

        def pdflatex(argv, cwd):
            clock["now"] += 70
            (cwd / "main.aux").write_text(str(next(count)), encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, "", "")

        fake = FakeTex(pdflatex=pdflatex)
        fake_time = mock.Mock(monotonic=lambda: clock["now"])
        with mock.patch.object(self.annotator, "time", fake_time):
            with self.assertRaises(subprocess.TimeoutExpired):
                self._compile(fake)
        # 120 s for the whole compile: 120 left for the first run, 50 for the
        # second, and none for a third.
        self.assertEqual(fake.timeouts, [120.0, 50.0])

    def test_a_tool_that_fails_is_a_warning_beside_the_pdf(self):
        (self.work / "refs.bib").write_text("@misc{k, title={T}}\n", encoding="utf-8")
        fake = FakeTex(
            pdflatex=_latex(self._aux()),
            bibtex=lambda argv, cwd: subprocess.CompletedProcess(
                argv, 2, "I couldn't open style file plain.bst\n", ""),
        )
        result = self._compile(fake)
        self.assertEqual(result.pdf_path, str(self.work / "main.pdf"))
        self.assertIsNone(self.annotator.reported_compile_error(result.returncode, result.latex_output))
        self.assertEqual(result.warnings, [
            "BibTeX exited with status 2: I couldn't open style file plain.bst"
        ])

    def test_the_precompile_envelope_carries_the_compile_warnings(self):
        review = _load("review")
        annotator = _annotator_for_review()

        def preview(source_dir, warnings=None):
            warnings.append("makeindex is not installed, so the index was not built")
            return os.path.join(source_dir, "main.pdf"), None

        out = io.StringIO()
        with mock.patch.object(annotator, "precompile_preview", preview), \
                mock.patch.object(sys, "argv", ["review.py", "--precompile-only", "--source", "src"]), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", io.StringIO()):
            review.main()
        self.assertEqual(json.loads(out.getvalue())["warnings"],
                         ["makeindex is not installed, so the index was not built"])


class RunToolTests(unittest.TestCase):
    """The program runner passes arguments as they are and stops what it started."""

    # Upper bound for a program that should finish at once.
    GENEROUS = 60
    # Time the runner gives a program that starts another and then sleeps.
    STARTUP = 10

    def test_an_argument_with_backquotes_reaches_the_program_unchanged(self):
        runner = _load("latex_annotator")._run_tool
        with tempfile.TemporaryDirectory() as raw:
            argument = "a`date>MARK`b$(date)"
            result = runner(
                [sys.executable, "-c", "import sys; print(sys.argv[1])", argument],
                raw, self.GENEROUS)
            self.assertEqual(result.stdout.strip(), argument)
            self.assertEqual(os.listdir(raw), [])

    @unittest.skipUnless(os.name == "posix", "process groups are POSIX")
    def test_a_timeout_stops_the_program_and_the_programs_it_started(self):
        runner = _load("latex_annotator")._run_tool
        with tempfile.TemporaryDirectory() as raw:
            pid_file = Path(raw) / "grandchild.pid"
            # The child starts a grandchild, waits until the grandchild has
            # written its process id, and sleeps; the timeout must stop both.
            child = (
                "import os, subprocess, sys, time\n"
                "subprocess.Popen([sys.executable, '-c', "
                "'import os, sys, time; "
                "open(sys.argv[1] + \".tmp\", \"w\").write(str(os.getpid())); "
                "os.replace(sys.argv[1] + \".tmp\", sys.argv[1]); time.sleep(600)', sys.argv[1]])\n"
                "while not os.path.exists(sys.argv[1]):\n"
                "    time.sleep(0.05)\n"
                "time.sleep(600)\n"
            )
            try:
                result = runner([sys.executable, "-c", child, str(pid_file)], raw, self.STARTUP)
            except subprocess.TimeoutExpired:
                pass
            else:
                self.fail(f"the child ended before the timeout: {result!r}")
            if not pid_file.exists():
                self.skipTest(f"the grandchild did not start within {self.STARTUP} s")
            pid = int(pid_file.read_text(encoding="utf-8"))
            # A process that has stopped cannot run again, so the first reading of "stopped"
            # decides. A second check would race with the reap of the zombie; a reading of
            # "alive" taken during that reap only costs one more look.
            deadline = time.monotonic() + self.GENEROUS
            while _alive(pid):
                if time.monotonic() >= deadline:
                    self.fail(f"process {pid} survived the timeout")
                time.sleep(0.1)


def _alive(pid):
    """Whether a process runs; a zombie, waiting to be reaped or being reaped, counts as stopped."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            # Z: a zombie; X: dead, while its parent reaps it.
            return f.read().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
    except (FileNotFoundError, ProcessLookupError):
        # Reaped since the kill() above: open() or read() finds no entry (ENOENT) or no task
        # (ESRCH). A system without /proc cannot tell.
        return not os.path.exists("/proc/self/stat")
    except OSError:
        return True


@unittest.skipUnless(os.name == "posix" and shutil.which("pdflatex"), "needs pdflatex on POSIX")
class CraftedSourcesRunNoCommandTests(unittest.TestCase):
    """A crafted source tree runs no command when the real pdflatex compiles it.

    Each source would have created the file MARK through latexmk. They run end
    to end through ``review.py --precompile-only``.
    """

    def _precompile(self, files):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        src = base / "paper"
        src.mkdir()
        for name, text in files.items():
            (src / name).write_text(text, encoding="utf-8")
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.run(
            [sys.executable, str(SKILL_DIR / "review.py"), "--precompile-only", "--source", str(src)],
            capture_output=True, text=True, encoding="utf-8", env=env, timeout=300)
        marks = [p for p in base.rglob("MARK")]
        return json.loads(proc.stdout), marks

    def test_a_latexmkrc_in_the_source_is_not_run(self):
        rc = "system('date > MARK');\n"
        payload, marks = self._precompile({"main.tex": TEX, "latexmkrc": rc, ".latexmkrc": rc})
        self.assertEqual(payload["status"], "ok", payload)
        self.assertEqual(marks, [])

    def test_a_root_file_name_with_a_command_is_not_compiled(self):
        payload, marks = self._precompile({"a`date>MARK`.tex": TEX})
        self.assertEqual(payload["status"], "error", payload)
        self.assertIn("did not compile", payload["error"])
        self.assertEqual(marks, [])

    def test_an_index_file_the_document_names_is_not_run(self):
        tex = ("\\documentclass{article}\n\\begin{document}\nHi.\n"
               "\\newwrite\\w\\immediate\\openout\\w=x`date>MARK`.idx"
               "\\immediate\\write\\w{}\\immediate\\closeout\\w\n"
               "\\typeout{Writing index file x`date>MARK`.idx}\n\\end{document}\n")
        payload, marks = self._precompile({"main.tex": tex})
        self.assertEqual(payload["status"], "ok", payload)
        preview = Path(payload["pdf"]).parent
        # The document did write the file; only its name holds the command.
        self.assertTrue((preview / "x`date>MARK`.idx").exists())
        self.assertEqual(marks, [])

    def test_a_shipped_latexmk_database_is_not_run(self):
        fdb = ('# Fdb version 3\n["makeindex x`date>MARK`.idx"] 0 "x`date>MARK`.idx" '
               '"x`date>MARK`.ind" "x`date>MARK`" 0\n')
        payload, marks = self._precompile({"main.tex": TEX, "main.fdb_latexmk": fdb})
        self.assertEqual(payload["status"], "ok", payload)
        self.assertEqual(marks, [])


@unittest.skipUnless(shutil.which("pdflatex"), "needs pdflatex")
class TheRealCompileBuildsWhatLatexmkBuiltTests(unittest.TestCase):
    """With the real TeX programs: references, bibliographies and an index resolve."""

    BIB = "@article{k, author={A. Author}, title={T}, journal={J}, year={2020}}\n"

    def _compile(self, files):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        for name, text in files.items():
            (base / name).write_text(text, encoding="utf-8")
        result = _load("latex_annotator").compile_tree(str(base), "main.tex")
        return base, result, (base / "main.log").read_text(encoding="utf-8", errors="replace")

    def _assert_resolved(self, result, log):
        self.assertIsNotNone(result.pdf_path)
        self.assertEqual(result.returncode, 0, result.latex_output)
        self.assertNotIn("undefined", log)
        self.assertNotIn("Rerun to get", log)

    def test_cross_references_resolve(self):
        _base, result, log = self._compile({
            "main.tex": "\\documentclass{article}\n\\begin{document}\n"
                        "\\section{A}\\label{s}See Section~\\ref{s}.\n\\end{document}\n"})
        self._assert_resolved(result, log)

    @unittest.skipUnless(shutil.which("bibtex"), "needs bibtex")
    def test_a_bibtex_bibliography_is_built(self):
        base, result, log = self._compile({
            "main.tex": "\\documentclass{article}\n\\begin{document}\nCite \\cite{k}.\n"
                        "\\bibliographystyle{plain}\\bibliography{refs}\n\\end{document}\n",
            "refs.bib": self.BIB})
        self._assert_resolved(result, log)
        self.assertTrue((base / "main.bbl").exists())

    def test_a_shipped_bbl_is_used_when_the_bib_file_is_missing(self):
        bbl = "\\begin{thebibliography}{1}\n\\bibitem{k} A. Author, T, J, 2020.\n\\end{thebibliography}\n"
        base, result, log = self._compile({
            "main.tex": "\\documentclass{article}\n\\begin{document}\nCite \\cite{k}.\n"
                        "\\bibliographystyle{plain}\\bibliography{refs}\n\\end{document}\n",
            "main.bbl": bbl})
        self._assert_resolved(result, log)
        self.assertEqual((base / "main.bbl").read_text(encoding="utf-8"), bbl)

    @unittest.skipUnless(shutil.which("biber") and shutil.which("kpsewhich"), "needs biber")
    def test_a_biblatex_bibliography_is_built_with_biber(self):
        if not subprocess.run(["kpsewhich", "biblatex.sty"], capture_output=True, text=True,
                              encoding="utf-8").stdout.strip():
            self.skipTest("needs biblatex")
        base, result, log = self._compile({
            "main.tex": "\\documentclass{article}\n\\usepackage[backend=biber]{biblatex}\n"
                        "\\addbibresource{refs.bib}\n\\begin{document}\nCite \\cite{k}.\n"
                        "\\printbibliography\n\\end{document}\n",
            "refs.bib": self.BIB})
        self._assert_resolved(result, log)
        self.assertTrue((base / "main.bbl").exists())

    @unittest.skipUnless(shutil.which("makeindex"), "needs makeindex")
    def test_an_index_is_built(self):
        base, result, log = self._compile({
            "main.tex": "\\documentclass{article}\n\\usepackage{makeidx}\n\\makeindex\n"
                        "\\begin{document}\nWord\\index{word}.\n\\printindex\n\\end{document}\n"})
        self._assert_resolved(result, log)
        self.assertIn("word", (base / "main.ind").read_text(encoding="utf-8"))

    def test_a_latex_error_comes_with_the_pdf(self):
        _base, result, _log = self._compile({
            "main.tex": "\\documentclass{article}\n\\begin{document}\nText \\undefinedmacro.\n"
                        "\\end{document}\n"})
        self.assertIsNotNone(result.pdf_path)
        self.assertIn(
            "Undefined control sequence",
            _load("latex_annotator").reported_compile_error(result.returncode, result.latex_output),
        )


class TheRuntimeNeverCallsLatexmkTests(unittest.TestCase):
    """No annotated-review module names latexmk as a program to run."""

    def test_no_module_names_latexmk_as_a_program(self):
        for path in sorted(SKILL_DIR.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(module=path.name):
                self.assertNotIn('"latexmk"', text)
                self.assertNotIn("'latexmk'", text)
