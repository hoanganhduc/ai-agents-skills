"""paper-companion site: marker rules, positions, regions and page writing, offline."""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
sys.dont_write_bytecode = True
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "canonical/runtime/skills/paper-companion"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, RUNTIME / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


site_lean = load("site_lean")
site_build = load("site_build")


class MarkSourceTests(unittest.TestCase):
    def mark(self, text: str, start: int = 1):
        return site_lean.mark_source(text, "paper.tex", start)

    def test_inline_markers_become_marks_in_place(self):
        out, marks = self.mark("Text before.\n% lax begin A.b\nThe passage.\n% lax end\nText after.\n", start=4)
        self.assertEqual(out.split("\n")[1], "\\CompanionMark{b}{4}%")
        self.assertEqual(out.split("\n")[3], "\\CompanionMark{e}{4}%")
        self.assertEqual([(m.number, m.name, m.begin_line, m.end_line, m.placement) for m in marks],
                         [(4, "A.b", 2, 4, "here")])

    def test_an_end_before_a_blank_line_moves_after_it(self):
        out, marks = self.mark("% lax begin A\n\\[ x \\]\n% lax end\n\nNext.\n")
        lines = out.split("\n")
        self.assertEqual(lines[2], "%")
        self.assertEqual(lines[3], "")
        self.assertEqual(lines[4], "\\CompanionMark{e}{1}%")
        self.assertEqual(marks[0].placement, "after-blank-line")
        # End markers that close nested passages together all move.
        out, marks = self.mark("% lax begin A\n% lax begin B\nText.\n% lax end\n% lax end\n\nNext.\n")
        lines = out.split("\n")
        self.assertEqual(lines[3:8], ["%", "%", "", "\\CompanionMark{e}{2}%", "\\CompanionMark{e}{1}%"])
        self.assertEqual({m.placement for m in marks}, {"after-blank-line"})
        # The end of the file is no blank line.
        out, marks = self.mark("% lax begin A\nText.\n% lax end\n")
        self.assertEqual(out.split("\n")[2], "\\CompanionMark{e}{1}%")
        self.assertEqual(marks[0].placement, "here")

    def test_a_passage_in_a_float_becomes_the_whole_float(self):
        text = ("\\begin{table}[ht]\n\\centering\n% lax begin A\n% lax begin B\n\\begin{tabular}{c}x\\end{tabular}\n"
                "% lax end\n% lax end\n\\caption{C}\n\\end{table}\n")
        out, marks = self.mark(text)
        lines = out.split("\n")
        self.assertEqual(lines[0], "\\begin{table}[ht]\\CompanionMark{b}{1}\\CompanionMark{b}{2}")
        self.assertEqual(lines[8], "\\CompanionMark{e}{2}\\CompanionMark{e}{1}\\end{table}")
        self.assertEqual({m.placement for m in marks}, {"float"})
        self.assertEqual(lines[2:4], ["%", "%"])
        # The placement argument on the next line is kept whole.
        out, _ = self.mark("\\begin{figure}\n[t]\n% lax begin A\nx\n% lax end\n\\end{figure}\n")
        self.assertEqual(out.split("\n")[1], "[t]\\CompanionMark{b}{1}")

    def test_unsupported_places_are_refused(self):
        cases = {
            "\\begin{align*}\n% lax begin A\nx\n% lax end\n\\end{align*}\n": "align*",
            "\\[\n% lax begin A\nx\n% lax end\n\\]\n": "display mathematics",
            "\\begin{verbatim}\n% lax begin A\n% lax end\n\\end{verbatim}\n": "verbatim",
            "\\begin{tabular}{c}\n% lax begin A\nx\n% lax end\n\\end{tabular}\n": "outside a float",
        }
        for text, reason in cases.items():
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, re.escape(reason)):
                self.mark(text)

    def test_a_line_break_with_spacing_opens_no_display(self):
        out, marks = self.mark("a\\\\[2pt]\nb\n% lax begin A\nc\n% lax end\nd\n")
        self.assertEqual(len(marks), 1)

    def test_unbalanced_markers_are_refused(self):
        for text, reason in (("% lax end\n", "without lax begin"), ("% lax begin A\nx\n", "never closed"),
                             ("\\begin{table}\n% lax begin A\n\\end{table}\n% lax end\n", "different floats")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.mark(text)

    def test_the_root_file_comes_first_and_loads_the_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            paper, target = Path(tmp) / "paper", Path(tmp) / "copy"
            paper.mkdir()
            (paper / "a.tex").write_text("% lax begin A.first\nx\n% lax end\n", encoding="utf-8")
            (paper / "main.tex").write_text("\\documentclass{article}\n% lax begin M.root\ny\n% lax end\n",
                                            encoding="utf-8")
            marks = site_lean.copy_paper(paper, target, marked=True, root="main.tex")
            self.assertEqual([(m.number, m.file, m.begin_line) for m in marks], [(1, "main.tex", 2), (2, "a.tex", 1)])
            self.assertTrue((target / "main.tex").read_text(encoding="utf-8").startswith("\\RequirePackage{companionpos}\n"))
            self.assertTrue((target / "companionpos.sty").is_file())
            self.assertEqual((paper / "main.tex").read_text(encoding="utf-8").count("Companion"), 0)


SP = site_lean.SP_PER_BP


def label(number: int, side: str, mode: str, x: float, y: float, page: int, value: int) -> str:
    return (f"\\zref@newlabel{{companion:{number}:{side}:{mode}}}{{\\abspage{{{page}}}\\posx{{{round(x * SP)}}}"
            f"\\companionpage{{{value}}}\\posy{{{round(y * SP)}}}}}")


GEOMETRY = "\\CompanionGeometry{614.295pt}{794.96999pt}{90.3375pt}{90.3375pt}{433.62001pt}{72.27pt}{650.43pt}{0}{0}"


class ReadPositionsTests(unittest.TestCase):
    def test_labels_and_geometry_are_read_in_any_property_order(self):
        marks = [site_lean.Mark(1, "A", "paper.tex", 1, 3)]
        aux = "\n".join([GEOMETRY, label(1, "b", "h", 100.0, 500.0, 2, 2), label(1, "e", "v", 90.0, 400.0, 3, 3)])
        geometry = site_lean.read_positions(aux, marks)
        self.assertEqual(marks[0].begin, {"page": 2, "x": 100.0, "y": 500.0, "mode": "h", "page_value": 2})
        self.assertEqual((marks[0].end["page"], marks[0].end["mode"]), (3, "v"))
        self.assertAlmostEqual(geometry["page_width"], 612.0, places=2)
        self.assertAlmostEqual(geometry["text_top"], 72.0, places=2)
        self.assertFalse(geometry["twoside"])

    def test_two_columns_and_a_missing_package_are_refused(self):
        with self.assertRaisesRegex(ValueError, "two-column"):
            site_lean.read_positions(GEOMETRY[:-3] + "{1}", [])
        with self.assertRaisesRegex(ValueError, "not loaded"):
            site_lean.read_positions("", [])

    def test_two_sided_pages_use_their_own_margin(self):
        geometry = {"twoside": True, "odd_left": 100.0, "even_left": 60.0, "text_width": 400.0}
        self.assertEqual(site_lean.text_edges(geometry, 3), (100.0, 500.0))
        self.assertEqual(site_lean.text_edges(geometry, 4), (60.0, 460.0))


def word(x0: float, baseline: float, x1: float, text: str, size: float = 10.0):
    """A word box as pdftotext gives it, from its baseline (origin at the top left)."""
    return (x0, baseline - 0.8 * size, x1, baseline + 0.25 * size, text)


GEO = {"page_height": 800.0, "text_top": 100.0, "text_height": 600.0, "twoside": False, "odd_left": 100.0,
       "even_left": 100.0, "text_width": 400.0}


class FitRegionsTests(unittest.TestCase):
    words = {1: [word(100, 200, 150, "Before"), word(160, 200, 220, "line."),
                 word(100, 214, 140, "Start"), word(150, 214, 200, "here"), word(300, 214, 350, "more"),
                 word(100, 228, 180, "Middle"), word(100, 242, 130, "End"), word(140, 242, 190, "word."),
                 word(200, 242, 250, "After"), word(290, 760, 300, "1")]}

    def fit(self, begin, end):
        mark = site_lean.Mark(1, "A", "paper.tex", 1, 2, begin=begin, end=end)
        site_lean.fit_regions(mark, GEO, self.words, [800.0])
        return mark

    def test_a_vertical_begin_starts_after_its_line_and_the_folio_stays_out(self):
        mark = self.fit({"page": 1, "x": 100, "y": 800 - 203, "mode": "v", "page_value": 1},
                        {"page": 1, "x": 100, "y": 800 - 790, "mode": "v", "page_value": 1})
        self.assertEqual(mark.words, "Start here more Middle End word. After")
        self.assertEqual(len(mark.regions[0]["rects"]), 1)

    def test_points_inside_lines_cut_the_first_and_last_line(self):
        mark = self.fit({"page": 1, "x": 145.0, "y": 800 - 214, "mode": "h", "page_value": 1},
                        {"page": 1, "x": 195.0, "y": 800 - 242, "mode": "h", "page_value": 1})
        self.assertEqual(mark.words, "here more Middle End word.")
        rects = mark.regions[0]["rects"]
        self.assertEqual(len(rects), 3)
        tops = [800 - (r[1] + r[3]) for r in rects]
        bottoms = [800 - r[1] for r in rects]
        self.assertTrue(all(bottoms[i] <= tops[i + 1] + 1e-6 for i in range(2)), "bands never overlap")
        self.assertGreater(rects[0][0], 140)  # the first band starts at the passage

    def test_a_word_ending_at_the_point_is_not_inside(self):
        mark = self.fit({"page": 1, "x": 140.4, "y": 800 - 214, "mode": "h", "page_value": 1},
                        {"page": 1, "x": 360.0, "y": 800 - 214, "mode": "h", "page_value": 1})
        self.assertEqual(mark.words, "here more")
        self.assertEqual(len(mark.regions[0]["rects"]), 1)


class SiteBuildTests(unittest.TestCase):
    def test_shiki_styles_become_classes(self):
        code = {"a": '<pre class="shiki github-light" style="background-color:#fff" tabindex="0"><code>'
                     '<span class="line"><span style="color:#D73A49">theorem</span></span></code></pre>'}
        out, css = site_build.classed_code(code)
        self.assertNotIn("style=", out["a"])
        self.assertIn('class="shiki github-light sh0"', out["a"])
        self.assertIn('<span class="sh1">theorem</span>', out["a"])
        self.assertIn(".sh1 { color:#D73A49 }", css)

    def test_names_and_docstrings_are_escaped(self):
        self.assertEqual(site_build.page_file("Foo.bar'"), "Foo.bar~27~.html")
        self.assertEqual(site_build.page_file("Kempe.φ"), "Kempe.~3c6~.html")
        self.assertEqual(site_build.inline_doc("**`a<b`** & c"), "<strong><code>a&lt;b</code></strong> &amp; c")

    def test_check_lines_say_what_ran(self):
        self.assertEqual(site_build.check_lines("X", None, {}), ["Not checked individually."])
        lines = site_build.check_lines("T", None, {"T": "pending"})
        self.assertIn("not run", lines[0])
        record = {"run": {"where": "github-actions", "commit": "a" * 40},
                  "theorems": [{"lean_name": "T", "checks": [{"check": "comparator", "result": "accepted"}],
                                "axioms": ["propext"], "review_status": "pending"}]}
        lines = site_build.check_lines("T", record, {"T": "accepted"})
        self.assertEqual(lines[:3], ["Comparator: accepted", "Axioms: propext", "Run on GitHub Actions, commit aaaaaaaaaaaa"])
        self.assertIn("accepted", lines[3])
        self.assertEqual(lines[-1], site_build.MEANING)

    def test_the_written_site_has_no_inline_code_and_links_every_card(self):
        positions = {"pages": 1, "page_sizes": [[612.0, 792.0]], "marks": [
            {"number": 1, "name": "A.thm", "file": "main.tex", "begin_line": 3, "end_line": 5,
             "regions": [{"page": 1, "rects": [[90, 600, 300, 20]]}]},
            {"number": 2, "name": "No.such", "file": "main.tex", "begin_line": 7, "end_line": 9, "regions": []}]}
        infos = {"A.thm": {"name": "A.thm", "kind": "theorem", "signature": "A.thm : True", "doc": "<b>",
                           "module": "A", "path": "A.lean", "start_line": 1, "end_line": 2},
                 "No.such": {"name": "No.such", "kind": "missing"}}
        code = {"sig:A.thm": '<pre class="shiki" style="color:red"><code>theorem A.thm : True</code></pre>'}
        meta = {"title": "T </script>", "repository_url": "https://github.com/o/r", "commit": "b" * 40,
                "built": "2026-12-23 00:00 UTC"}
        with tempfile.TemporaryDirectory() as tmp:
            out, pdfjs = Path(tmp) / "site", Path(tmp) / "pdfjs"
            (pdfjs / "build").mkdir(parents=True)
            for name in ("pdf.min.mjs", "pdf.worker.min.mjs"):
                (pdfjs / "build" / name).write_text("// stub\n", encoding="utf-8")
            (pdfjs / "LICENSE").write_text("Apache-2.0\n", encoding="utf-8")
            pdf = Path(tmp) / "paper.pdf"
            pdf.write_bytes(b"%PDF-1.5\n")
            written = site_build.write_site(out, positions=positions, pdf=pdf, infos=infos, code=code, meta=meta,
                                            verification=None, review={}, pdfjs=pdfjs)
            self.assertIn("lean/decl/A.thm.html", written)
            page = (out / "lean/index.html").read_text(encoding="utf-8")
            island = re.search(r'<script type="application/json" id="companion-data">(.*?)</script>', page, re.S)
            self.assertEqual(json.loads(island.group(1))["marks"][0]["regions"][0]["page"], 1)
            for text in (out / p for p in written if p.endswith(".html")):
                body = text.read_text(encoding="utf-8")
                self.assertNotRegex(body, r"\sstyle=", text.name)
                self.assertNotIn("unsafe-inline", body)
                self.assertNotIn("</script>\" ", body)
            self.assertIn('href="https://github.com/o/r/blob/' + "b" * 40 + '/A.lean#L1-L2"', page)
            self.assertIn('<span class="card-name">No.such</span>', page)
            self.assertIn("&lt;b&gt;", page)
            self.assertNotIn("T </script>", page)


TOOLS = all(shutil.which(tool) for tool in ("pdflatex", "pdftotext", "pdftoppm", "kpsewhich"))


def has_zref() -> bool:
    if not TOOLS:
        return False
    result = subprocess.run(["kpsewhich", "zref-savepos.sty"], capture_output=True, text=True, encoding="utf-8",
                            timeout=60)
    return bool(result.stdout.strip())


FILLER = ("This sentence fills the page so that one marked passage runs over a page break, "
          "which the regions must follow onto the next page. ") * 6
SAMPLE = r"""\documentclass{article}
\usepackage{amsmath,amsthm}
\newtheorem{theorem}{Theorem}
\begin{document}
\section{Introduction}
Some text before the passage.
% lax begin Sample.inline
An inline passage starts here
and ends at this word.
% lax end
Text after the passage, in the same paragraph.

% lax begin Sample.theorem
\begin{theorem}\label{thm:a}
Every number $x$ satisfies
\[ x = x. \]
\end{theorem}
% lax end

% lax begin Sample.outer
Outer passage begins.
% lax begin Sample.inner
Inner passage.
% lax end
Outer passage ends.
% lax end

\begin{table}[ht]
\centering
% lax begin Sample.table
\begin{tabular}{cc} alpha & beta \\ gamma & delta \end{tabular}
% lax end
\caption{A small table.}
\end{table}

% lax begin Sample.long
""" + "\n\n".join([FILLER] * 9) + r"""
% lax end

\section{Closing}
The end.
\end{document}
"""


@unittest.skipUnless(has_zref(), "needs pdflatex, zref, pdftotext and pdftoppm")
class SamplePaperTests(unittest.TestCase):
    def test_marks_change_nothing_and_regions_hold_their_passages(self):
        compile_tree = site_lean.load_compile_tree()
        self.assertIsNotNone(compile_tree, "the annotated-review runtime is part of this repository")
        with tempfile.TemporaryDirectory() as tmp:
            paper = Path(tmp) / "paper"
            paper.mkdir()
            (paper / "main.tex").write_text(SAMPLE, encoding="utf-8")
            result = site_lean.mark_positions(paper, "main.tex", Path(tmp) / "work", compile_tree)
        self.assertEqual(result["differing_pages"], [])
        marks = {m["name"]: m for m in result["marks"]}
        self.assertTrue(all(m["regions"] for m in marks.values()))
        self.assertTrue(marks["Sample.inline"]["words"].startswith("An inline passage"))
        self.assertTrue(marks["Sample.inline"]["words"].endswith("this word."))
        self.assertTrue(marks["Sample.theorem"]["words"].startswith("Theorem 1."))
        self.assertEqual(marks["Sample.inner"]["words"], "Inner passage.")
        self.assertIn("Inner passage.", marks["Sample.outer"]["words"])
        self.assertEqual(marks["Sample.table"]["placement"], "float")
        self.assertIn("alpha", marks["Sample.table"]["words"])
        self.assertIn("A small table.", marks["Sample.table"]["words"])
        self.assertGreaterEqual(len(marks["Sample.long"]["regions"]), 2)
        self.assertNotIn("Closing", marks["Sample.long"]["words"])


if __name__ == "__main__":
    unittest.main()
