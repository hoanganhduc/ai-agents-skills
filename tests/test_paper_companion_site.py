"""paper-companion site: marker rules, positions, regions and page writing, offline."""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
sys.dont_write_bytecode = True
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "canonical/runtime/skills/paper-companion/companion-template/site"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, RUNTIME / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


site_lean = load("site_lean")
site_build = load("site_build")
site_visual = load("site_visual")
site_interactions = load("site_interactions")
BROWSER = next((found for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")
                if (found := shutil.which(name))), None)
NODE_MODULES = os.environ.get("PAPER_COMPANION_NODE_MODULES", "")
if NODE_MODULES and not (Path(NODE_MODULES) / "pdfjs-dist").is_dir():
    NODE_MODULES = ""


def one_page_pdf(text: str) -> bytes:
    """A valid one-page PDF that shows ``text`` in Helvetica, for pdf.js to draw."""
    stream = f"BT /F1 12 Tf 60 700 Td ({text}) Tj ET".encode("latin-1")
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)


def pages_pdf(texts: list[str], size: tuple[int, int] = (612, 792)) -> bytes:
    """A valid PDF with one page per text, in Helvetica; an empty text gives a page without words."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(texts))).encode("ascii")
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % len(texts),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for index, text in enumerate(texts):
        stream = (f"BT /F1 12 Tf 60 {size[1] - 92} Td ({text}) Tj ET" if text else "").encode("latin-1")
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Contents %d 0 R "
                       b"/Resources << /Font << /F1 3 0 R >> >> >>" % (size[0], size[1], 5 + 2 * index))
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)


def stub_pdfjs(folder: Path) -> Path:
    """A stand-in for the npm package pdfjs-dist, for sites that no browser opens."""
    for name, text in {"build/pdf.min.mjs": "// modern\n", "build/pdf.worker.min.mjs": "// modern worker\n",
                       "legacy/build/pdf.min.mjs": "// legacy\n", "legacy/build/pdf.worker.min.mjs": "// legacy worker\n",
                       "LICENSE": "Apache-2.0\n", "package.json": '{"version": "6.5.438"}'}.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    return folder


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
        self.assertEqual(len(mark.regions[0]["rects"]), 3)

    def test_tall_word_boxes_do_not_move_a_wrapped_line_into_the_previous_one(self):
        # The next row starts 2.49 pt below the first baseline. Only the
        # first row should have its left edge cut at x = 170.
        words = {1: [(100, 190.54, 160, 203.49, "Before"), (180, 190.54, 440, 203.49, "Start"),
                     (100, 202.49, 130, 215.44, "but"), (135, 202.49, 190, 215.44, "end.")]}
        mark = site_lean.Mark(1, "A", "paper.tex", 1, 3,
                              begin={"page": 1, "x": 170, "y": 600, "mode": "h", "page_value": 1},
                              end={"page": 1, "x": 100, "y": 585, "mode": "v", "page_value": 1})
        site_lean.fit_regions(mark, GEO, words, [800])
        self.assertEqual(mark.words, "Start but end.")
        first, last = mark.regions[0]["rects"]
        self.assertGreater(first[0], 170)
        self.assertLess(last[0], 101)
        self.assertLess(last[0] + last[2], 191)
        self.assertGreaterEqual(first[1] + 1e-6, last[1] + last[3])
        self.assertTrue(all(w > 0 and h > 0 for x, y, w, h in (first, last)))

    def test_subscript_beside_a_fraction_stays_in_the_upper_row(self):
        # A nearby denominator has its own row. The midpoint between the
        # two row medians would cut off the centre of the subscript X.
        words = {1: [word(110, 200, 120, "F"), word(121, 203, 127, "X", 7),
                     word(130, 200, 140, "="), word(150, 207, 159, "2")]}
        mark = site_lean.Mark(1, "A", "paper.tex", 1, 3,
                              begin={"page": 1, "x": 100, "y": 610, "mode": "v", "page_value": 1},
                              end={"page": 1, "x": 100, "y": 580, "mode": "v", "page_value": 1})
        site_lean.fit_regions(mark, GEO, words, [800])
        first, second = mark.regions[0]["rects"]
        for (x0, top, x1, bottom, text), rect in zip(words[1], [first, first, first, second]):
            x, y, width, height = rect
            self.assertTrue(x < (x0 + x1) / 2 < x + width, text)
            self.assertTrue(y < 800 - (top + bottom) / 2 < y + height, text)
        self.assertGreaterEqual(first[1] + 1e-6, second[1] + second[3])

    def test_a_page_break_excludes_unrelated_footnotes_and_floats(self):
        geometry = {**GEO, "blocks": {1: [(0, 180)], 2: [(490, 700)]}}
        words = {1: [word(100, 650, 200, "Footnote")],
                 2: [word(100, 180, 200, "Figure"), word(100, 350, 200, "Lemma")]}
        mark = site_lean.Mark(1, "A", "paper.tex", 1, 3,
                              begin={"page": 1, "x": 100, "y": 205, "mode": "v", "page_value": 1},
                              end={"page": 2, "x": 100, "y": 440, "mode": "v", "page_value": 2})
        site_lean.fit_regions(mark, geometry, words, [800, 800])
        self.assertEqual(mark.words, "Lemma")
        self.assertEqual([r["page"] for r in mark.regions], [2])

    def test_only_related_marks_may_claim_the_same_printed_word(self):
        regions = [{"page": 1, "rects": [[99, 593, 52, 18]]}]
        outer = site_lean.Mark(1, "A", "paper.tex", 1, 5, regions=regions)
        inner = site_lean.Mark(2, "B", "paper.tex", 2, 4, regions=regions)
        other = site_lean.Mark(3, "C", "paper.tex", 6, 8, regions=regions)
        site_lean.check_regions([outer, inner], self.words, [800])
        with self.assertRaisesRegex(ValueError, "separate passages A and C"):
            site_lean.check_regions([outer, other], self.words, [800])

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
        self.assertEqual(site_build.safe_name("thm:main"), "thm~3a~main")
        self.assertEqual(site_visual.result_dir("lem:a.b-c_1"), "lem~3a~a.b-c_1")
        self.assertEqual([site_build.counted(n, "page") for n in (0, 1, 2)], ["0 pages", "1 page", "2 pages"])
        self.assertEqual(site_build.counted(1, "proof", "proofs"), "1 proof")
        self.assertEqual(site_build.inline_doc("**`a<b`** & c"), "<strong><code>a&lt;b</code></strong> &amp; c")

    def test_check_lines_say_what_ran(self):
        self.assertEqual(site_build.check_lines("T", None),
                         ["Checks: not run (this site was built without a verification record)."])
        # The checks ran at commit b; the site may be built from a later commit with the same Lean content.
        record = {"sources": [{"workflow": "Verify", "run_id": "7", "commit": "b" * 40}],
                  "theorems": [{"lean_name": "T", "checks": [{"check": "lake check", "result": "passed"},
                                                             {"check": "comparator", "result": "accepted"}],
                                "axioms": ["propext"]}]}
        self.assertEqual(site_build.check_lines("T", record), [
            "Lake check: passed", "Comparator: accepted", "Axioms: propext", "Verify run 7, commit bbbbbbbbbbbb",
            site_build.MEANING])
        record["theorems"][0]["axioms"] = []
        self.assertEqual(site_build.check_lines("T", record)[2], "Axioms: none")
        # A marked declaration that is not a main theorem shows its own checks.
        record["declarations"] = [{"lean_name": "D", "checks": [{"check": "lake check", "result": "passed"},
                                                                {"check": "axiom audit", "result": "not run"}]}]
        self.assertEqual(site_build.check_lines("D", record), [
            "Lake check: passed", "Axiom audit: not run", "Verify run 7, commit bbbbbbbbbbbb", site_build.MEANING])
        self.assertEqual(site_build.check_lines("X", record), ["Not checked individually."])
        record["sources"][0]["run_id"] = ""
        self.assertEqual(site_build.check_lines("D", record)[-2], "Verify, commit bbbbbbbbbbbb")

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
            out, pdfjs = Path(tmp) / "site", stub_pdfjs(Path(tmp) / "pdfjs-dist")
            pdf = Path(tmp) / "paper.pdf"
            pdf.write_bytes(b"%PDF-1.5\n")
            written = site_build.write_site(out, positions=positions, pdf=pdf, infos=infos, code=code, meta=meta,
                                            verification=None, pdfjs=pdfjs)
            for name in ("pdf.min.mjs", "pdf.worker.min.mjs"):
                self.assertEqual((out / "assets/pdfjs" / name).read_bytes(),
                                 (pdfjs / "legacy/build" / name).read_bytes(), name)
            self.assertIn("lean/decl/A.thm.html", written)
            page = (out / "lean/index.html").read_text(encoding="utf-8")
            island = re.search(r'<script type="application/json" id="companion-data">(.*?)</script>', page, re.S)
            self.assertEqual(json.loads(island.group(1))["marks"][0]["regions"][0]["page"], 1)
            for text in (out / p for p in written if p.endswith(".html")):
                body = text.read_text(encoding="utf-8")
                self.assertNotRegex(body, r"\sstyle=", text.name)
                self.assertNotIn("unsafe-inline", body)
                self.assertNotIn("</script>\" ", body)
                self.assertNotRegex(body, r"(?i)ai-agents-skills|paper[-_ ]companion", text.name)
            self.assertIn('href="https://github.com/o/r/blob/' + "b" * 40 + '/A.lean#L1-L2"', page)
            self.assertIn('<span class="card-name">No.such</span>', page)
            self.assertIn("&lt;b&gt;", page)
            self.assertNotIn("T </script>", page)
            # GitHub Pages serves the files of a branch as they are only next to a .nojekyll.
            self.assertIn(".nojekyll", written)
            self.assertIn("npm package\n  pdfjs-dist 6.5.438,", (out / "THIRD_PARTY_LICENSES.txt").read_text(encoding="utf-8"))
            home = (out / "index.html").read_text(encoding="utf-8")
            self.assertNotIn("changes.html", home)
            self.assertFalse((out / "changes.html").exists())
            site_build.write_site(Path(tmp) / "second", positions=positions, pdf=pdf, infos=infos, code=code, meta=meta,
                                  verification=None, pdfjs=pdfjs, changes="<h1>What is new</h1>")
            home, changes = ((Path(tmp) / "second" / name).read_text(encoding="utf-8")
                             for name in ("index.html", "changes.html"))
            self.assertIn('<a href="changes.html">Changes in the paper</a>', home)
            self.assertIn("<main>\n<h1>What is new</h1>\n</main>", changes)


VISUAL_MAIN = r"""\documentclass{article}
\usepackage{amsthm}
\newtheorem{theorem}{Theorem}[section]
\newtheorem{lemma}[theorem]{Lemma}
\newtheorem{definition}[theorem]{Definition}
\newcommand{\Zed}{\mathbb{Z}}
\newcommand{\broken}{\mathrm{x
\begin{document}
\section{Results}
% lax begin Paper.main
\begin{theorem}\label{thm:main}
Every $n \in \Zed$ is fine; see \cref{lem:parity}. % a private comment
\end{theorem}
% lax end

\begin{lemma}[Parity Lemma]\label{lem:parity}
Odd and even.
\end{lemma}
% lax begin Paper.inner
\begin{proof}
Count; this uses~\cite{Key}.
\end{proof}
% lax end
\input{more}
\end{document}
"""
VISUAL_MORE = r"""\section{Proof of \cref{thm:main}}
\begin{definition}\label{def:x}
A definition.
\end{definition}
\begin{lemma}
Unlabelled.
\end{lemma}
\begin{proof}[Proof of \cref{thm:main}]
By \cref{lem:parity,def:x}.
\end{proof}
"""
VISUAL_AUX = r"""\newlabel{thm:main}{{1.1}{2}{}{theorem.1.1}{}}
\newlabel{thm:main@cref}{{[theorem][1][1]1.1}{[1][2][]2}}
\newlabel{lem:parity}{{1.2}{2}{Parity Lemma}{theorem.1.2}{}}
\newlabel{lem:parity@cref}{{[lemma][2][1]1.2}{[1][2][]2}}
\newlabel{def:x}{{2.1}{3}{}{theorem.2.1}{}}
\bibcite{Key}{7}
\@writefile{toc}{\contentsline {section}{\numberline {1}Results}{1}{section.1}\protected@file@percent }
\@writefile{toc}{\contentsline {section}{\numberline {2}Proof of \cref  {thm:main}}{3}{section.2}\protected@file@percent }
"""


class CompileProblemTests(unittest.TestCase):
    def test_warnings_that_stop_a_build_and_warnings_that_do_not(self):
        warnings = ["LaTeX's output still changed after 5 runs; the cross-references may be wrong",
                    "BibTeX exited with status 2: I couldn't open database file refs.bib",
                    "BibTeX exited with status 1",
                    "BibTeX exited with status 1: Warning--empty journal in x",
                    "BibTeX exited with status 12",
                    "Biber exited with status 2: ERROR - x",
                    "BibTeX was not run because refs.bib could not be found; the bibliography comes from the shipped main.bbl",
                    "BibTeX was not run because refs.bib could not be found; the bibliography is missing",
                    "makeindex is not installed, so the index was not built"]
        fatal, notes = site_lean.compile_problems(warnings)
        self.assertEqual(notes, [warnings[2], warnings[3], warnings[6]])
        self.assertEqual(fatal, [warnings[0], warnings[1], warnings[4], warnings[5], warnings[7], warnings[8]])


class VisualTests(unittest.TestCase):
    def paper(self, tmp: str) -> Path:
        paper = Path(tmp) / "paper"
        paper.mkdir()
        (paper / "main.tex").write_text(VISUAL_MAIN, encoding="utf-8")
        (paper / "more.tex").write_text(VISUAL_MORE, encoding="utf-8")
        return paper

    def test_results_proofs_sections_and_marks_are_read_from_the_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            found = site_visual.extract(self.paper(tmp), "main.tex")
        items = {item.id: item for item in found["items"]}
        self.assertEqual(list(items), ["thm:main", "lem:parity", "def:x", "lemma-4"])
        self.assertEqual(found["section_titles"], ["Results", "Proof of \\cref{thm:main}"])
        self.assertEqual([items[i].section for i in items], [1, 1, 2, 2])
        self.assertEqual((items["thm:main"].file, items["thm:main"].begin, items["thm:main"].end), ("main.tex", 11, 13))
        self.assertIn("a private comment", items["thm:main"].source)
        self.assertNotIn("private", items["thm:main"].tex)
        self.assertEqual(items["thm:main"].lean_names, ["Paper.main"])
        self.assertEqual(items["lem:parity"].lean_names, [], "a mark inside the proof gives no Lean name")
        self.assertEqual(items["lem:parity"].title_tex, "Parity Lemma")
        self.assertEqual(items["lem:parity"].proof["begin"], 20)
        self.assertEqual(items["thm:main"].proof["file"], "more.tex", "a proof that names its result")
        self.assertIsNone(items["def:x"].proof)
        self.assertEqual(items["thm:main"].refs, ["lem:parity", "def:x"])
        self.assertEqual(found["problems"], [])
        self.assertEqual(found["notes"], ["more.tex:5: a lemma without \\label"])
        self.assertEqual(found["macros"], ["\\newcommand{\\Zed}{\\mathbb{Z}}"])
        # The digest is that of the whole lines, as sed prints them.
        self.assertEqual(items["thm:main"].sha256, site_visual.span_digest(VISUAL_MAIN.split("\n")[10:13]))

    def test_a_theorem_printed_twice_with_restatable_is_one_result(self):
        main = VISUAL_MAIN.replace("\\usepackage{amsthm}\n", "\\usepackage{amsthm,thmtools}\n").replace(
            "\\input{more}\n",
            "% lax begin Paper.again\n\\begin{restatable}[Again]{theorem}{again}\\label{thm:again}\n"
            "Restated $x$.\n\\end{restatable}\n% lax end\n\\begin{restatable}{note}{other}\nNot a result.\n"
            "\\end{restatable}\n\\again*\n\\begin{proof}[Proof of \\cref{thm:again}]\nBy \\cref{lem:parity}.\n"
            "\\end{proof}\n\\input{more}\n")
        with tempfile.TemporaryDirectory() as tmp:
            paper = self.paper(tmp)
            (paper / "main.tex").write_text(main, encoding="utf-8")
            found = site_visual.extract(paper, "main.tex")
        items = {item.id: item for item in found["items"]}
        self.assertEqual(list(items), ["thm:main", "lem:parity", "thm:again", "def:x", "lemma-5"])
        again = items["thm:again"]
        self.assertEqual((again.environment, again.kind, again.title_tex), ("theorem", "Theorem", "Again"))
        self.assertEqual(again.tex, "\\label{thm:again}\nRestated $x$.\n")
        self.assertEqual((again.begin, again.end), (25, 27))
        self.assertEqual(again.lean_names, ["Paper.again"])
        self.assertEqual(again.proof["begin"], 33, "the proof that names the restated theorem")
        self.assertEqual(again.refs, ["lem:parity"])
        self.assertEqual(found["problems"], [])
        # A proof right below the second print needs no title.
        with tempfile.TemporaryDirectory() as tmp:
            paper = self.paper(tmp)
            (paper / "main.tex").write_text(main.replace("[Proof of \\cref{thm:again}]", ""), encoding="utf-8")
            items = {item.id: item for item in site_visual.extract(paper, "main.tex")["items"]}
        self.assertEqual(items["thm:again"].proof["begin"], 33)

    def test_proof_after_labelled_restatement(self):
        body = r"\begin{lemma}\label{lem:a}A \emph{small} result.\end{lemma}"
        repeat = "\\begin{restated}{lem:a}\nA \\emph{small} result.\n\\end{restated}\n"
        proof = "% a comment\n\n\\begin{proof}\nBy \\cref{lem:b}.\n\\end{proof}\n"
        with tempfile.TemporaryDirectory() as tmp:
            paper = Path(tmp)
            def read(extra):
                (paper / "a.tex").write_text("\\newtheorem{lemma}{Lemma}\n\\begin{document}\n" + body +
                                             "\n\\section{Proofs}\n" + extra + "\\end{document}\n", encoding="utf-8")
                return site_visual.extract(paper, "a.tex")
            found = read(repeat + proof)
            self.assertEqual(found["problems"], [])
            item, = found["items"]
            self.assertEqual(item.proof["begin"], 10)
            self.assertEqual(item.refs, ["lem:b"])
            for extra in (repeat.replace("lem:a", "lem:z") + proof, repeat.replace("small", "big") + proof,
                          repeat.replace("{lem:a}", "") + proof, repeat + proof + repeat + proof,
                          repeat + proof + proof.replace("{proof}", "{proof}[Proof of \\cref{lem:a}]", 1),
                          repeat.replace("\\end{restated}", "") + proof):
                with self.subTest(extra=extra):
                    self.assertTrue(read(extra)["problems"])

    def test_theorems_declared_with_thmtools_are_read(self):
        main = VISUAL_MAIN.replace(
            "\\newtheorem{definition}[theorem]{Definition}\n",
            "\\newtheorem{definition}[theorem]{Definition}\n\\declaretheorem[name=Proposition, sibling=theorem]{prop}\n"
            "\\declaretheorem[title={Open Problem}]{problem}\n\\declaretheorem[style=definition]{claim,fact}\n").replace(
            "\\input{more}\n", "\\begin{prop}\\label{prop:a}\nA proposition.\n\\end{prop}\n"
            "\\begin{claim}\\label{cl:b}\nA claim.\n\\end{claim}\n\\input{more}\n")
        with tempfile.TemporaryDirectory() as tmp:
            paper = self.paper(tmp)
            (paper / "main.tex").write_text(main, encoding="utf-8")
            found = site_visual.extract(paper, "main.tex")
        self.assertEqual({k: found["envs"][k] for k in ("prop", "problem", "claim", "fact")},
                         {"prop": "Proposition", "problem": "Open Problem", "claim": "Claim", "fact": "Fact"})
        items = {item.id: item for item in found["items"]}
        self.assertEqual((items["prop:a"].kind, items["cl:b"].kind), ("Proposition", "Claim"))

    def test_theorems_that_the_class_declares_are_read_when_the_author_lists_them(self):
        main = re.sub(r"\\newtheorem.*\n", "", VISUAL_MAIN).replace("\\label{thm:main}", "\\label[theorem]{thm:main}")
        with tempfile.TemporaryDirectory() as tmp:
            paper = self.paper(tmp)
            (paper / "main.tex").write_text(main, encoding="utf-8")
            self.assertEqual(site_visual.extract(paper, "main.tex")["problems"],
                             ["the preamble defines no numbered theorem environment with \\newtheorem"])
            found = site_visual.extract(paper, "main.tex", ("theorem", "lemma", "definition", "claim"))
        self.assertEqual(found["problems"], [])
        self.assertEqual([(item.id, item.kind) for item in found["items"]], [
            ("thm:main", "Theorem"), ("lem:parity", "Lemma"), ("def:x", "Definition"), ("lemma-4", "Lemma")])
        # What the paper itself declares keeps the name that it prints.
        with tempfile.TemporaryDirectory() as tmp:
            paper = self.paper(tmp)
            (paper / "main.tex").write_text(VISUAL_MAIN.replace("{Lemma}", "{Claim}"), encoding="utf-8")
            self.assertEqual(site_visual.extract(paper, "main.tex", ("lemma",))["envs"]["lemma"], "Claim")
            spaced = VISUAL_MAIN.replace("{lemma}[theorem]{Lemma}", " {lemma} [theorem]\n  {Claim}")
            (paper / "main.tex").write_text(spaced, encoding="utf-8")
            self.assertEqual(site_visual.extract(paper, "main.tex", ("lemma",))["envs"]["lemma"], "Claim")

    def test_the_aux_file_shows_results_the_extraction_missed(self):
        with tempfile.TemporaryDirectory() as tmp:
            found = site_visual.extract(self.paper(tmp), "main.tex")
        aux = site_visual.read_aux(VISUAL_AUX)
        self.assertEqual(site_visual.aux_mismatches(found, aux), ([], []))
        extra = ("\\newlabel{thm:ghost}{{3.1}{4}{}{theorem.3.1}{}}\n"
                 "\\newlabel{thm:ghost@cref}{{[theorem][1][3]3.1}{[1][4][]4}}\n"
                 "\\newlabel{alg:x}{{1}{2}{}{mystery.1}{}}\n"
                 "\\newlabel{eq:y}{{5}{2}{}{equation.5}{}}\n")
        problems, notes = site_visual.aux_mismatches(found, site_visual.read_aux(VISUAL_AUX + extra))
        self.assertEqual(problems, ["numbered results in the .aux file that the source extraction did not find: "
                                    "thm:ghost"])
        self.assertEqual(notes, ["labels of kind mystery, which the visual view does not read: alg:x"])
        wrong = VISUAL_AUX.replace("\\newlabel{lem:parity@cref}{{[lemma][2][1]1.2}",
                                   "\\newlabel{lem:parity@cref}{{[equation][2][1]1.2}")
        problems, _ = site_visual.aux_mismatches(found, site_visual.read_aux(wrong))
        self.assertEqual(problems, ["lem:parity is a label of kind equation in the .aux file, not of the lemma "
                                    "it stands in"])

    def test_a_marked_passage_that_fits_no_words_is_reported(self):
        marks = [{"name": "A.t", "file": "main.tex", "begin_line": 3, "end_line": 5, "regions": [{"page": 1}]},
                 {"name": "B.t", "file": "sec.tex", "begin_line": 7, "end_line": 9, "regions": []}]
        self.assertEqual(site_lean.unplaced_marks({"marks": marks}), ["B.t (sec.tex, lines 7-9)"])
        self.assertEqual(site_lean.unplaced_marks({"marks": marks[:1]}), [])

    def test_every_converted_fragment_is_on_its_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            found = site_visual.extract(self.paper(tmp), "main.tex")
            item = next(i for i in found["items"] if i.id == "thm:main")
            done = {f"{item.id}/statement": "<p>Every example <em>works</em>.</p>"}
            meta = {"title": "T", "repository_url": "https://github.com/o/r", "commit": "c" * 40, "built": "now"}
            out = Path(tmp) / "site"
            site_visual.write_pages(out, found=found, aux=site_visual.read_aux(VISUAL_AUX), done=done, failed={},
                                    marks=[], meta=meta, verification=None)
            self.assertEqual(site_visual.fragments_on_pages(out, found, done), [])
            page = out / "visual/r/thm~3a~main/index.html"
            page.write_text(page.read_text(encoding="utf-8").replace("<em>works</em>", "works"), encoding="utf-8")
            self.assertEqual(site_visual.fragments_on_pages(out, found, done),
                             ["thm:main: the page does not show its statement as converted"])

    def test_label_only_references_and_end_of_proof_layout(self):
        aux = {"labels": {"x": ("part", "a", 9), "y": ("eitem", "2", 7), "z": ("lemma", "4", 2)}}
        tex = r"\labelcref{x}, \labelcref{y} and \labelcref{z}.\qedhere"
        self.assertEqual(site_visual.prepare(tex, aux, {}, {}, str, str), "(a), (2) and 4.")
        self.assertEqual(site_visual._refs(tex), ["x", "y", "z"])
        self.assertEqual(site_visual.ref_text("y", aux, {}, {}), "Rule (2)")

    def test_overlapping_marks_prefer_the_comparator_and_link_every_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            found = site_visual.extract(self.paper(tmp), "main.tex")
            item = found["items"][0]
            item.lean_names = ["Paper.extra", "Paper.main"]
            marks = [{"name": name, "number": n, "file": "main.tex", "begin_line": 9, "end_line": 14}
                     for n, name in enumerate(item.lean_names, 1)]
            record = {"theorems": [{"lean_name": "Paper.main", "checks": []}]}
            page = site_visual.item_page(item, found, site_visual.read_aux(VISUAL_AUX), {}, {}, marks,
                                         {"title": "T", "built": "now"}, record)
            self.assertIn('#m2">As printed, with its Lean card', page)
            self.assertIn("lean/index.html#m1", page)
            self.assertNotIn("See it as printed", page.split("<h2>Proof</h2>")[1])

    def test_definition_body_on_card_is_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            paper = self.paper(tmp)
            found = site_visual.extract(paper, "main.tex")
            meta = {"title": "T", "built": "now"}
            out = Path(tmp) / "site"
            site_visual.write_pages(out, found=found, aux=site_visual.read_aux(VISUAL_AUX), done={}, failed={},
                                    marks=[], meta=meta, verification=None)
            name = "Paper.main"
            info = {"kind": "def", "signature": name + " : Prop", "definition_source": "def main : Prop := True"}
            mark = {"number": 1, "name": name, "regions": [], "file": "main.tex", "begin_line": 10, "end_line": 14}
            code = {key + ":" + name: '<pre class="shiki"><code>' + source + '</code></pre>'
                    for key, source in [("sig", "def " + info["signature"]), ("src", info["definition_source"])]}
            card = site_build.card(mark, info, code, meta, None)
            self.assertIn("def main : Prop := True", card)
            target = out / "lean/index.html"
            target.parent.mkdir()
            target.write_text(card, encoding="utf-8")
            args = (out, paper, "main.tex", (), {name: info}, None)
            self.assertEqual(site_visual.pages_against_records(*args), [])
            target.write_text(card.replace(":= True", ":= False"), encoding="utf-8")
            self.assertIn("definition", " ".join(site_visual.pages_against_records(*args)))

    def test_pages_are_read_back_against_the_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            paper = self.paper(tmp)
            found = site_visual.extract(paper, "main.tex")
            meta = {"title": "T", "repository_url": "https://github.com/o/r", "commit": "c" * 40, "built": "now"}
            verification = {"run": {"where": "github-actions", "commit": "d" * 40},
                            "theorems": [{"lean_name": "Paper.main", "checks": [
                                {"check": "build", "result": "passed"},
                                {"check": "comparator", "result": "rejected", "reason": "statement_mismatch"}]}]}
            out = Path(tmp) / "site"
            site_visual.write_pages(out, found=found, aux=site_visual.read_aux(VISUAL_AUX), done={}, failed={},
                                    marks=[], meta=meta, verification=verification)
            info = {"kind": "theorem", "signature": "Paper.main : True"}
            code = {"sig:Paper.main": '<pre class="shiki github-light sh0" tabindex="0"><code>'
                                      '<span class="line">theorem Paper.main : True</span></code></pre>'}
            mark = {"number": 1, "name": "Paper.main", "regions": [{"page": 2}], "file": "main.tex",
                    "begin_line": 10, "end_line": 14}
            (out / "lean").mkdir()
            (out / "lean/index.html").write_text(
                '<ol class="cards">' + site_build.card(mark, info, code, meta, verification) + "</ol>",
                encoding="utf-8")
            records = ({"Paper.main": info}, verification)
            args = (out, paper, "main.tex", (), *records)
            self.assertEqual(site_visual.pages_against_records(*args), [])
            self.assertIn('<span class="badge lean">Lean, check failed</span>',
                          (out / "visual/r/thm~3a~main/index.html").read_text(encoding="utf-8"))
            digest = next(item.sha256 for item in found["items"] if item.id == "def:x")
            for path, old, new in (
                    ("visual/r/def~3a~x/index.html", f"<code>{digest}</code>", f"<code>{'0' * 64}</code>"),
                    ("visual/r/thm~3a~main/index.html", "Lean, check failed", "Lean"),
                    ("visual/r/lem~3a~parity/index.html", "Odd and even.", "Odd and odd."),
                    ("lean/index.html", "Build: passed", "Build: skipped"),
                    ("lean/index.html", "theorem Paper.main : True", "theorem Paper.main : False")):
                page = out / path
                page.write_text(page.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")
            problems = site_visual.pages_against_records(*args)
            # A document class may declare the environments; then they are those that the author lists.
            source = (paper / "main.tex").read_text(encoding="utf-8")
            (paper / "main.tex").write_text(re.sub(r"(?m)^\\newtheorem.*$", "%", source), encoding="utf-8")
            self.assertEqual(site_visual.extract(paper, "main.tex")["items"], [])
            kinds = ("theorem", "lemma", "definition")
            self.assertEqual(site_visual.pages_against_records(out, paper, "main.tex", kinds, *records), problems)
        self.assertEqual(problems, [
            "thm:main: the page shows the badge 'Lean', the records give 'Lean, check failed'",
            "lem:parity: the statement shown as LaTeX differs from the paper",
            "def:x: the sha256 of the quoted statement is not that of the paper",
            "/lean/ card of Paper.main: it does not show the recorded checks",
            "/lean/ card of Paper.main: its statement differs from the facts of the build"])

    def test_a_label_links_to_the_pdf_page_of_its_anchor(self):
        aux = site_visual.read_aux(VISUAL_AUX)
        self.assertEqual((aux["anchors"]["thm:main"], aux["anchors"]["lem:parity"]), ("theorem.1.1", "theorem.1.2"))
        # A title with a command and its argument, as hyperref writes \cite in an optional note.
        cited = site_visual.read_aux("\\newlabel{prop:m}{{2.2}{7}{Bonamy et al.~\\cite {B}}{proposition.2.2}{}}\n"
                                     "\\newlabel{prop:m@cref}{{[proposition][2][2]2.2}{[1][7][]7}}\n"
                                     # amsart writes labels that hold no fields, and a title may escape a brace.
                                     "\\newlabel{tocindent-1}{0pt}\n"
                                     "\\newlabel{eq:set}{{3}{8}{$\\left\\{ a \\right.$}{equation.3}{}}\n")
        self.assertEqual(cited["anchors"], {"prop:m": "proposition.2.2", "eq:set": "equation.3"})
        listing = ('Page  Destination                 Name\n'
                   '   1 [ XYZ   81  761 null      ] "Doc-Start"\n'
                   '   3 [ XYZ   81  667 null      ] "theorem.1.1"\n'
                   '   4 [ XYZ   81  600 null      ] "theorem.1.2"\n')
        done = subprocess.CompletedProcess([], 0, stdout=listing.encode("utf-8"), stderr=b"")
        with mock.patch.object(site_visual.subprocess, "run", return_value=done) as called:
            aux["pdf_pages"] = site_visual.pdf_pages(aux, Path("paper.pdf"), 60)
        self.assertEqual(called.call_args.args[0], ["pdfinfo", "-dests", "paper.pdf"])
        self.assertEqual(aux["pdf_pages"], {"thm:main": 3, "lem:parity": 4})
        self.assertEqual((site_visual.pdf_page(aux, "def:x"), site_visual.pdf_page({}, "thm:main")), (0, 0))
        text = site_visual.prepare("See \\ref{lem:parity}.", aux, {}, {}, lambda label: "", lambda page: f"#p{page}")
        self.assertEqual(text, "See \\href{#p4}{1.2}.")

    def test_numbers_pages_citations_and_sections_come_from_latex_files(self):
        aux = site_visual.read_aux(VISUAL_AUX)
        self.assertEqual(aux["labels"]["thm:main"], ("theorem", "1.1", 2))
        self.assertEqual(aux["labels"]["def:x"], ("theorem", "2.1", 3))
        self.assertEqual(aux["cites"], {"Key": "7"})
        self.assertEqual(aux["sections"], [("1", 1, "Section"), ("2", 3, "Section")])
        # hyperref's anchor of a section after \\appendix, and of one in the environment of the appendix package.
        toc = "\\@writefile{toc}{\\contentsline {section}{\\numberline {%s}Proofs of $x$}{4}{%s}\\protected@file@percent }\n"
        self.assertEqual(site_visual.read_aux(toc % ("A", "appendix.A") + toc % ("B", "appendix.a.B"))["sections"],
                         [("A", 4, "Appendix"), ("B", 4, "Appendix")])
        # elsarticle prints the word as a part of the number; the AMS classes write \\tocsection, also for \\section*.
        self.assertEqual(site_visual.read_aux(toc % ("Appendix ~A", "appendix.A"))["sections"], [("A", 4, "Appendix")])
        elsarticle = ("\\newlabel{lem:a}{{Appendix ~A.1}{5}{}{lemma.A.1}{}}\n"
                      "\\newlabel{lem:b@cref}{{[lemma][2][1]Appendix ~A.2}{[1][5][]5}}\n")
        self.assertEqual({k: v[1] for k, v in site_visual.read_aux(elsarticle)["labels"].items()},
                         {"lem:a": "Appendix A.1", "lem:b": "Appendix A.2"})
        # Without hyperref the line has no anchor, and older versions of LaTeX end it at the page.
        for end in ("{}\\protected@file@percent }", "{}}", "}"):
            bare = "\\@writefile{toc}{\\contentsline {section}{\\numberline {%s}Proofs of $x$}{4}" + end + "\n"
            self.assertEqual(site_visual.read_aux(bare % "1" + bare % "2")["sections"], [("1", 4, "Section"), ("2", 4, "Section")])
        ams = "\\@writefile{toc}{\\contentsline {section}{\\tocsection {%s}{%s}{Proofs of $x$}}{4}{%s}\\protected@file@percent }\n"
        self.assertEqual(site_visual.read_aux(ams % ("", "1", "section.1") + ams % ("", "", "section*.2")
                                              + ams % ("Appendix", "A", "appendix.A"))["sections"],
                         [("1", 4, "Section"), ("A", 4, "Appendix")])
        bbl = "\\refsection{0}\n  \\datalist[entry]{nyt/global//global/global}\n    \\entry{B}{article}{}\n    \\entry{A}{book}{}\n"
        self.assertEqual(site_visual.read_aux("", bbl)["cites"], {"B": "1", "A": "2"})
        with tempfile.TemporaryDirectory() as tmp:
            found = site_visual.extract(self.paper(tmp), "main.tex")
        items = {item.label: item for item in found["items"] if item.label}
        text = site_visual.prepare("See \\cref{lem:parity}, \\ref{def:x} and \\cite[p.~2]{Key,None}.", aux,
                                   found["envs"], items, lambda label: f"../{label}/index.html", lambda page: f"#p{page}")
        self.assertEqual(text, "See \\href{../lem:parity/index.html}{Lemma 1.2}, \\href{../def:x/index.html}{2.1} "
                               "and [7, None, p.~2].")

    def test_styled_letters_become_characters_and_others_fall_back(self):
        out, missing = site_visual.styled_letters(
            '<mi mathvariant="script">C</mi><mi mathvariant="double-struck">R</mi><mi mathvariant="sans-serif">P</mi>'
            '<mi mathvariant="normal">dist</mi>')
        self.assertEqual(out, "<mi>\U0001d49e</mi><mi>\u211d</mi><mi>\U0001d5af</mi><mi mathvariant=\"normal\">dist</mi>")
        self.assertEqual(missing, [])
        self.assertEqual(site_visual.styled_letters('<mi mathvariant="bold-italic">\u03b1</mi>')[1], ["bold-italic '\u03b1'"])

    def test_every_link_of_the_pages_resolves_under_a_subpath(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / "visual/r/a").mkdir(parents=True)
            (site / "visual/r/a/index.html").write_text('<h1 id="top">A</h1>', encoding="utf-8")
            (site / "paper.pdf").write_bytes(b"%PDF")
            repo = "https://github.com/o/r"
            good = ('<a href="r/a/index.html#top">a</a><a href="r/a/">dir</a><a href="../paper.pdf#page=2">pdf</a>'
                    f'<a href="{repo}/blob/{"a" * 40}/X.lean#L1-L2">src</a><a href="https://example.org/x">web</a>'
                    '<a href="#here">self</a><p id="here"></p>')
            (site / "visual/index.html").write_text(good, encoding="utf-8")
            self.assertEqual(site_build.link_problems(site, repo), [])
            bad = ('<a href="r/b/index.html">b</a><a href="r/a/index.html#gone">a</a><a href="/visual/index.html">x</a>'
                   f'<a href="{repo}/blob/main/X.lean">src</a><a href="../../outside.html">out</a>')
            (site / "visual/index.html").write_text(good + bad, encoding="utf-8")
            self.assertEqual(site_build.link_problems(site, repo), [
                "visual/index.html: r/b/index.html does not exist",
                "visual/index.html: r/a/index.html#gone names no id of that page",
                "visual/index.html: /visual/index.html starts at the root of the server, which breaks under a subpath",
                f"visual/index.html: {repo}/blob/main/X.lean names no full commit",
                "visual/index.html: ../../outside.html leaves the site"])

    def test_the_licence_notice_lists_every_published_third_party_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            site, modules = Path(tmp) / "site", Path(tmp) / "deps" / "node_modules"
            for name in ("pdfjs/pdf.min.mjs", "pdfjs/pdf.worker.min.mjs", "pdfjs/LICENSE", "code.css", "site.css",
                         "lean-view.mjs"):
                (site / "assets" / name).parent.mkdir(parents=True, exist_ok=True)
                (site / "assets" / name).write_text("x", encoding="utf-8")
            stub_pdfjs(modules / "pdfjs-dist")
            (modules.parent / "package-lock.json").write_text(
                '{"packages": {"node_modules/pdfjs-dist": {"version": "6.5.438"}}}', encoding="utf-8")
            template = (site_build.ASSETS / site_build.THIRD_PARTY).read_text(encoding="utf-8")

            def problems(version: str, more: str = "") -> list[str]:
                (site / site_build.THIRD_PARTY).write_text(template.replace("{PDFJS_VERSION}", version) + more, encoding="utf-8")
                return site_build.third_party_problems(site, modules)

            self.assertEqual(problems("6.5.438"), [])
            (site / "assets/pdfjs/extra.js").write_text("x", encoding="utf-8")
            self.assertEqual(problems("6.5.0", " assets/gone.js"), [
                "assets/pdfjs/extra.js is published but not listed", "assets/gone.js is listed but not published",
                "the notice gives pdfjs-dist 6.5.0; installed 6.5.438, locked 6.5.438"])
            self.assertIn("the notice gives no pdfjs-dist version", problems("(unknown)"))

    def test_a_card_links_its_source_and_explains_an_ambiguous_name(self):
        mark = {"number": 1, "name": "A.core", "file": "main.tex", "begin_line": 3, "end_line": 5,
                "regions": [{"page": 1, "rects": [[90, 600, 300, 20]]}]}
        meta = {"repository_url": "https://github.com/o/r", "commit": "c" * 40}
        info = {"name": "A.core", "kind": "def", "signature": "A.core : Nat", "module": "A.Core", "path": "A/Core.lean",
                "start_line": 3, "end_line": 4}
        self.assertIn(f'href="https://github.com/o/r/blob/{"c" * 40}/A/Core.lean#L3-L4">Lean source at {"c" * 12}</a>',
                      site_build.card(mark, info, {}, meta, None))
        self.assertNotIn("Lean source", site_build.card(mark, {**info, "path": None}, {}, meta, None))
        ambiguous = site_build.card({**mark, "name": "Foo.Bar"}, {"name": "Foo.Bar", "kind": "ambiguous"}, {}, meta, None)
        self.assertIn("both a Lean module and a declaration", ambiguous)
        self.assertNotIn('href="decl/', ambiguous)

    @unittest.skipUnless(BROWSER and NODE_MODULES, "needs Chromium and PAPER_COMPANION_NODE_MODULES with pdfjs-dist")
    def test_the_lean_view_works_in_a_browser_and_says_where_it_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "paper.pdf"
            pdf.write_bytes(one_page_pdf("Theorem 1. Every example works. Lemma 2. Every lemma holds."))
            positions = {"pages": 1, "page_sizes": [[612.0, 792.0]], "marks": [
                {"number": 1, "name": "A.thm", "file": "main.tex", "begin_line": 3, "end_line": 5,
                 "regions": [{"page": 1, "rects": [[60, 690, 200, 30]]}]},
                {"number": 2, "name": "A.lem", "file": "main.tex", "begin_line": 7, "end_line": 9,
                 "regions": [{"page": 1, "rects": [[300, 690, 200, 30]]}]}]}
            infos = {name: {"name": name, "kind": "theorem", "signature": f"{name} : True", "module": "A",
                            "start_line": 1, "end_line": 2} for name in ("A.thm", "A.lem")}
            meta = {"title": "T", "repository_url": "https://github.com/o/r", "commit": "c" * 40, "built": "now"}
            out = Path(tmp) / "site"
            site_build.write_site(out, positions=positions, pdf=pdf, infos=infos, code={}, meta=meta,
                                  verification=None, pdfjs=Path(NODE_MODULES) / "pdfjs-dist")
            # The visual view is written by site_visual; stubs stand in for its pages here.
            for page in ("visual/index.html", "visual/checks/index.html"):
                (out / page).parent.mkdir(parents=True, exist_ok=True)
                (out / page).write_text("<!DOCTYPE html><title>Visual</title><p>Visual view</p>", encoding="utf-8")
            # Scrolling to a new keyboard focus can move a card under and
            # back out from under a stationary mouse. Replay both events.
            keyboard = site_interactions._keyboard

            def keyboard_with_pointer(page):
                page.evaluate("""document.addEventListener('focusin', event => {
                    if (!event.target.matches('.region:focus-visible')) return;
                    const card = document.getElementById('card-' + event.target.id);
                    card.dispatchEvent(new MouseEvent('mouseenter'));
                    card.dispatchEvent(new MouseEvent('mouseleave'));
                    window.crossedCard = true;
                })""")
                result = keyboard(page)
                self.assertTrue(page.evaluate("window.crossedCard"))
                return result

            # A proxy of the environment must not catch the requests to the local browser and site.
            with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9"}), \
                    mock.patch.object(site_interactions, "_keyboard", keyboard_with_pointer):
                results = {name: (status, detail) for name, status, detail in site_interactions.check(out, BROWSER)}
            self.assertEqual({name for name, (status, _) in results.items() if status != "pass"}, set(), results)
            # A second declaration can cover the first without hiding it
            # from readers. Missing choices must fail the hover check.
            both = {**positions, "marks": [positions["marks"][0], {
                **positions["marks"][1], "regions": [{"page": 1, "rects": [[80, 690, 130, 30]]}]}]}
            index = out / "lean/index.html"
            original = index.read_bytes()
            index.write_text(site_build.lean_index(both, infos, {}, meta, None), encoding="utf-8")
            view = out / "assets/lean-view.mjs"
            script = view.read_bytes()
            try:
                for expected in ("pass", "fail"):
                    results = {name: (status, detail) for name, status, detail in site_interactions.check(out, BROWSER)}
                    self.assertEqual(results["hover"][0], expected, results)
                    view.write_bytes(script.replace(b"if (options.length > 1)", b"if (false)"))
            finally:
                index.write_bytes(original)
                view.write_bytes(script)
            # Every page has an anchor for links #p<n>, also without JavaScript.
            self.assertEqual(site_build.link_problems(out, meta["repository_url"]), [])
            self.assertIn('<li id="p1"><a href="../paper.pdf#page=1">Page 1</a></li>',
                          (out / "lean/index.html").read_text(encoding="utf-8"))
            # An unlabelled region is what the check is there to catch.
            view = out / "assets/lean-view.mjs"
            view.write_text(view.read_text(encoding="utf-8").replace(
                "link.setAttribute('aria-label',", "void ("), encoding="utf-8")
            results = {name: status for name, status, _ in site_interactions.check(out, BROWSER)}
            self.assertEqual(results["accessibility_basics"], "fail")

            def tried(path: str, change) -> set[str]:
                target = out / path
                original = target.read_bytes()
                target.write_bytes(change(original))
                try:
                    return {name for name, status, _ in site_interactions.check(out, BROWSER) if status == "fail"}
                finally:
                    target.write_bytes(original)

            def replace(old: str, new: str):
                def change(data: bytes) -> bytes:
                    self.assertIn(old.encode("utf-8"), data)
                    return data.replace(old.encode("utf-8"), new.encode("utf-8"))
                return change

            wide = {"hover", "pin", "keyboard", "deep_links"}
            for path, change, failing in (
                    ("paper.pdf", lambda data: b"not a PDF", {"drawing"}),
                    ("assets/pdfjs/pdf.worker.min.mjs", lambda data: b"throw new Error('broken worker');", {"drawing"}),
                    ("assets/lean-view.mjs", replace("  let bottom = 0;", "  throw new Error('wide');"), wide),
                    ("assets/site.css", lambda data: data + b"\n#rail { display: none !important; }\n", wide),
                    ("assets/lean-view.mjs", replace("pages[Number(page[1]) - 1].box.scrollIntoView({ block: 'start' });",
                                                     "void 0;"), {"deep_links"})):
                with self.subTest(path=path, failing=failing):
                    self.assertLessEqual(failing, tried(path, change))
            # Slides: a short document cannot bring its last page to the top, and #p3 still shows it.
            slides_pdf = Path(tmp) / "slides.pdf"
            slides_pdf.write_bytes(pages_pdf(["One", "Two", "Three"], size=(455, 256)))
            slides = {"pages": 3, "page_sizes": [[455.0, 256.0]] * 3, "marks": [
                {**positions["marks"][0], "regions": [{"page": 1, "rects": [[60, 150, 200, 30]]}]},
                {**positions["marks"][1], "regions": [{"page": 3, "rects": [[60, 150, 200, 30]]}]}]}
            shown = Path(tmp) / "slides-site"
            site_build.write_site(shown, positions=slides, pdf=slides_pdf, infos=infos, code={}, meta=meta,
                                  verification=None, pdfjs=Path(NODE_MODULES) / "pdfjs-dist")
            for page in ("visual/index.html", "visual/checks/index.html"):
                (shown / page).parent.mkdir(parents=True, exist_ok=True)
                (shown / page).write_text("<!DOCTYPE html><title>Visual</title><p>Visual view</p>", encoding="utf-8")
            results = {name: (status, detail) for name, status, detail in site_interactions.check(shown, BROWSER)}
            self.assertEqual(results["deep_links"][0], "pass", results)

    @unittest.skipUnless(os.name == "posix", "the fake browser is a shell script")
    def test_a_browser_that_never_answers_is_stopped_with_its_whole_process_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            site, fake, pidfile = Path(tmp) / "site", Path(tmp) / "fake-browser", Path(tmp) / "pid"
            (site / "lean").mkdir(parents=True)
            # It writes no DevTools port, and its helper ignores SIGTERM, as a browser's helpers can.
            fake.write_text(f"#!/bin/sh\necho $$ > {pidfile}\n(trap '' TERM; exec sleep 60) &\nexec sleep 60\n",
                            encoding="utf-8")
            fake.chmod(0o755)
            try:
                with mock.patch.object(site_interactions, "WAIT", 1):
                    with self.assertRaises(site_interactions.BrowserUnavailable):
                        site_interactions.check(site, str(fake))
                with self.assertRaises(ProcessLookupError):
                    os.killpg(int(pidfile.read_text(encoding="ascii")), 0)
            finally:
                if pidfile.is_file():
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(int(pidfile.read_text(encoding="ascii")), signal.SIGKILL)
            # A file that cannot be run at all is no browser either.
            bad = Path(tmp) / "bad-browser"
            bad.write_text("#!/nonexistent/interpreter\n", encoding="utf-8")
            bad.chmod(0o755)
            with self.assertRaises(site_interactions.BrowserUnavailable):
                site_interactions.check(site, str(bad))

    def test_a_marked_module_has_a_page_that_links_its_declarations(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdfjs, pdf, out = stub_pdfjs(Path(tmp) / "pdfjs-dist"), Path(tmp) / "paper.pdf", Path(tmp) / "site"
            pdf.write_bytes(one_page_pdf("Theorem 1."))
            positions = {"pages": 1, "page_sizes": [[612.0, 792.0]], "marks": [
                {"number": 1, "name": "A.B", "file": "main.tex", "begin_line": 3, "end_line": 5,
                 "regions": [{"page": 1, "rects": [[60, 690, 200, 30]]}]}]}
            members = [{"name": "A.B.t", "kind": "theorem", "signature": "A.B.t : True", "module": "A.B",
                        "start_line": 1, "end_line": 1}, {"name": "A.B.Odd", "kind": "ambiguous"}]
            meta = {"title": "T", "repository_url": "https://github.com/o/r", "commit": "c" * 40, "built": "now"}
            site_build.write_site(out, positions=positions, pdf=pdf, code={}, meta=meta, verification=None,
                                  infos={"A.B": {"name": "A.B", "kind": "module", "declarations": members}},
                                  pdfjs=pdfjs)
            for page in ("visual/index.html", "visual/checks/index.html"):
                (out / page).parent.mkdir(parents=True, exist_ok=True)
                (out / page).write_text("<!DOCTYPE html><title>Visual</title><p>Visual view</p>", encoding="utf-8")
            self.assertEqual(site_build.link_problems(out, meta["repository_url"]), [])
            module = (out / "lean/decl" / site_build.page_file("A.B")).read_text(encoding="utf-8")
            self.assertIn(f'<a href="{site_build.page_file("A.B.t")}">A.B.t</a> <span class="note">theorem</span>',
                          module)
            self.assertIn('<li>A.B.Odd <span class="note">ambiguous</span></li>', module)

    @unittest.skipUnless(shutil.which("pdftoppm") and shutil.which("pdftotext"), "needs poppler")
    def test_each_comparison_of_pdfs_reads_only_its_own_page_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)

            def pdf(name: str, texts: list[str]) -> Path:
                (work / name).write_bytes(pages_pdf(texts))
                return work / name

            # The author's build and then the reference, in one directory, as preview compares them.
            public = pdf("public.pdf", ["One", "Two", ""])
            self.assertEqual(site_lean.differing_pages(public, pdf("author.pdf", ["One", "Two", ""]), work), [])
            self.assertEqual(site_lean.differing_pages(public, pdf("reference.pdf", ["One", "Two"]), work), [3])
            ten = [f"Page {n}" for n in range(1, 11)]
            public = pdf("public10.pdf", ten)
            self.assertEqual(site_lean.differing_pages(public, pdf("author10.pdf", ten), work), [])
            self.assertEqual(site_lean.differing_pages(public, pdf("reference9.pdf", ten[:9]), work), [10])

    def test_lean_labels_say_what_was_recorded(self):
        record = {"theorems": [{"lean_name": "A", "checks": [{"check": "comparator", "result": "accepted"}]},
                               {"lean_name": "B", "checks": [{"check": "comparator", "result": "rejected"}]}]}
        # Other marked declarations have their own checks; C has no record, and E and F have checks that did not run.
        record["declarations"] = [{"lean_name": "D", "checks": [{"check": "kernel-check", "result": "failed"}]},
                                  {"lean_name": "E", "checks": [{"check": "kernel-check", "result": "not run"}]},
                                  {"lean_name": "F", "checks": []},
                                  {"lean_name": "G", "checks": [{"check": "kernel-check", "result": "passed"}]}]
        for names, label in (([], ""), (["A"], "Lean"), (["A", "G"], "Lean"), (["G"], "Lean"),
                             (["A", "C"], "Lean, partial"), (["A", "E"], "Lean, partial"), (["F"], "Lean, partial"),
                             (["A", "B"], "Lean, check failed"), (["A", "D"], "Lean, check failed"),
                             (["C", "D"], "Lean, check failed")):
            with self.subTest(names=names):
                self.assertEqual(site_visual.lean_label(names, record), label)
                self.assertEqual(site_visual.expected_badge(names, record), label)
        self.assertEqual(site_visual.lean_label(["A"], None), "Lean, partial")
        self.assertEqual(site_visual.expected_badge(["A"], None), "Lean, partial")

    def test_pages_link_every_result_quote_the_source_and_list_fallbacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            found = site_visual.extract(self.paper(tmp), "main.tex")
            aux = site_visual.read_aux(VISUAL_AUX)
            # Pages of the PDF, counted from 1, of the labels' anchors: a title page comes before printed page 2.
            # def:x has no anchor in the PDF.
            aux["pdf_pages"] = {"thm:main": 3, "lem:parity": 3}
            done = {"thm:main/statement": '<p>Every <span class="katex"><math><mi>n</mi></math></span> is fine; see '
                                          '<a href="../lem~3a~parity/index.html">Lemma 1.2</a>.</p>',
                    "section-2/title": '<p>Proof of <a href="../thm~3a~main/index.html">Theorem 1.1</a></p>'}
            failed = {"lem:parity/statement": "pandoc kept LaTeX it does not convert: \\foo"}
            meta = {"title": "T", "repository_url": "https://github.com/o/r", "commit": "c" * 40, "built": "now"}
            marks = [{"number": 4, "file": "main.tex", "begin_line": 9, "end_line": 13}]
            out = Path(tmp) / "site"
            written = site_visual.write_pages(out, found=found, aux=aux, done=done, failed=failed, marks=marks,
                                              meta=meta, verification=None)
            self.assertEqual(len(written), 2 + len(found["items"]))
            self.assertEqual([p for p in written if ":" in p], [], "Windows paths cannot hold ':'")
            pages = {path: (out / path).read_text(encoding="utf-8") for path in written}
        for path, body in pages.items():
            self.assertNotRegex(body, r"\sstyle=", path)
            self.assertNotRegex(body, r"<script(?![^>]*\bsrc=)", path)
            for link in re.findall(r'href="([^"#:]+(?:/[^"#]*)?index\.html)"', body):
                target = (Path("/site") / path).parent / link
                self.assertIn(Path(*Path(str(target.resolve())).parts[2:]).as_posix(), list(pages) + ["index.html",
                              "lean/index.html"], (path, link))
        main = pages["visual/r/thm~3a~main/index.html"]
        self.assertIn("Every <span", main)
        self.assertIn('href="../../../lean/index.html#m4"', main)
        self.assertIn("lines 11–13", main)
        self.assertIn('href="https://github.com/o/r/blob/' + "c" * 40 + '/paper/main.tex#L11-L13"', main)
        self.assertIn(site_visual.span_digest(VISUAL_MAIN.split("\n")[10:13]), main)
        self.assertIn("Lean, partial", main)
        self.assertIn("a private comment", main, "the TeX source is shown as published")
        parity = pages["visual/r/lem~3a~parity/index.html"]
        self.assertIn("could not be shown as HTML", parity)
        self.assertIn('<a href="../../../paper.pdf#page=3">See it as printed on page 2</a>', parity)
        self.assertIn("Results · page 2</p>", parity)
        self.assertIn('<a href="../../../paper.pdf#page=3">PDF page 3</a>', main)
        self.assertNotIn("#page=", pages["visual/r/def~3a~x/index.html"])
        self.assertNotIn("#p", pages["visual/r/def~3a~x/index.html"].split("<main>")[1].split("</main>")[0])
        self.assertIn("lem:parity/statement", pages["visual/checks/index.html"])
        self.assertIn('href="../visual/r/thm~3a~main/index.html"', pages["visual/index.html"])
        self.assertIn('href="r/thm~3a~main/index.html"', pages["visual/index.html"])
        self.assertIn('href="../lem~3a~parity/index.html"', main, "the references of the result")
        self.assertIn("Section 1, Results · page 2</p>", parity)
        appendix = site_visual.item_page(next(i for i in found["items"] if i.id == "def:x"), found, {
            **aux, "sections": [("1", 1, "Section"), ("A", 3, "Appendix")]}, done, failed, marks, meta, None)
        self.assertIn('<p class="facts">Appendix A, Proof of <a href', appendix)
        self.assertIn("The paper has 4 numbered results", pages["visual/checks/index.html"])
        self.assertIn("more.tex, line 5", pages["visual/checks/index.html"])

    def test_a_count_of_one_takes_the_singular(self):
        one = ("\\documentclass{article}\n\\usepackage{amsthm}\n\\newtheorem{theorem}{Theorem}\n\\begin{document}\n"
               "\\section{Only}\n% lax begin A.b\n\\begin{theorem}\\label{thm:one}\nOne.\n\\end{theorem}\n% lax end\n"
               "\\end{document}\n")
        with tempfile.TemporaryDirectory() as tmp:
            paper = Path(tmp) / "paper"
            paper.mkdir()
            (paper / "main.tex").write_text(one, encoding="utf-8")
            found = site_visual.extract(paper, "main.tex")
        meta = {"title": "T", "repository_url": "https://github.com/o/r", "commit": "c" * 40, "built": "now"}
        checks = site_visual.checks_page(found, {}, meta, None)
        self.assertIn("The paper has 1 numbered result: 1 theorem. 0 have a proof right after the statement or a "
                      "proof that names them; 1 has none. 1 has Lean declarations marked in its statement:", checks)
        aux = site_visual.read_aux("\\newlabel{thm:one}{{1.1}{1}{}{theorem.1.1}{}}\n")
        arrows = [("thm:one", "thm:one", "proof")]
        visual = site_visual.map_page(found, aux, {}, meta, None, "<svg></svg>", arrows)
        self.assertIn("1 numbered result in 1 section", visual)
        self.assertIn("The 1 arrow as a list", visual)
        verification = {"sources": [{"workflow": "Verify", "run_id": "9", "commit": "e" * 40}],
                        "theorems": [{"checks": [{"check": "comparator", "result": "accepted"}]}]}
        home = site_build.home_page({"pages": 1, "marks": [{}]}, meta, verification, results=1)
        self.assertIn("1 main theorem. The comparator accepted 1 of 1.", home)
        self.assertIn('href="https://github.com/o/r/actions/runs/9">Verify run 9, commit eeeeeeeeeeee</a>', home)
        verification["sources"][0].update(run_attempt="2", status="failed")
        failed = site_build.home_page({"pages": 1, "marks": [{}]}, meta, verification, results=1)
        self.assertIn('href="https://github.com/o/r/actions/runs/9/attempts/2"', failed)
        self.assertIn('attempt 2</a> · Checks failed', failed)
        home = site_build.home_page({"pages": 1, "marks": [{}]}, meta, {**verification, "sources": []}, results=1)
        self.assertIn("1 main theorem. The comparator accepted 1 of 1.", home)
        self.assertIn("1 statement with its proof", home)
        self.assertIn("1 page, 1 marked passage.", home)

    def test_arrows_come_from_refs_and_the_drawing_links_every_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            found = site_visual.extract(self.paper(tmp), "main.tex")
        arrows = site_visual.uses(found)
        self.assertEqual(arrows, [("lem:parity", "thm:main", "proof"), ("def:x", "thm:main", "proof")])
        source = site_visual.graph_dot(found, site_visual.read_aux(VISUAL_AUX), {}, arrows)
        self.assertIn('"thm:main" [label="Theorem 1.1", URL="r/thm~3a~main/index.html"', source)
        self.assertIn('"lemma-4" [label="Lemma", URL="r/lemma-4/index.html"', source)
        self.assertIn('"lem:parity" -> "thm:main";', source)
        if shutil.which("dot"):
            svg = site_visual.graph_svg(source, shutil.which("dot"))
            self.assertTrue(svg.startswith("<svg"))
            self.assertNotRegex(svg, r"\sstyle=|<script")
            self.assertEqual(len(re.findall(r'xlink:href="r/[^"]+/index.html"', svg)), len(found["items"]))

    def test_formulas_keep_the_text_glued_to_them(self):
        text = 'a <span class="katex"><math><mi>k</mi></math></span>-regular, <span class="katex"><math></math></span> b'
        glued = site_visual.GLUED.sub(lambda m: f'<span class="nobreak">{m.group(0)}</span>' if m.group(1) or m.group(3)
                                      else m.group(0), text)
        self.assertIn('<span class="nobreak"><span class="katex"><math><mi>k</mi></math></span>-regular,</span>', glued)
        self.assertIn(' <span class="katex"><math></math></span> b', glued)

    @unittest.skipUnless(shutil.which("pandoc"), "needs pandoc")
    def test_the_page_of_the_changes_leads_to_the_pdf_and_to_the_files_of_its_commit(self):
        text = ("# Changes in the paper\n\nSee [the paper](paper.pdf#page=3), [the code](../A.lean#L2), "
                "[the source](paper.tex), [arXiv](https://arxiv.org/abs/2610.31263v1) and [below](#now).\n\n"
                "## Now\n\nThe set $$S$$ of [the list](/scripts/list.tsv) has $$ a $$, as `$$S$$` says:\n\n$$x < y$$\n\n"
                "```\nWe have $$b$$ here.\n```\n")
        meta = {"repository_url": "https://github.com/o/r", "commit": "c" * 40}

        def page(meta: dict) -> str:
            with mock.patch.object(site_visual, "render_math", side_effect=lambda fragments, *rest: (fragments, {})):
                return site_visual.changes_html(text, "paper.pdf", meta, shutil.which("pandoc"), Path(), Path(), 60)

        shown, blob = page(meta), f"https://github.com/o/r/blob/{'c' * 40}"
        for link in ('<a href="paper.pdf#page=3">the paper</a>', f'<a href="{blob}/A.lean#L2">the code</a>',
                     f'<a href="{blob}/paper/paper.tex">the source</a>', '<a href="#now">below</a>'):
            self.assertIn(link, shown)
        self.assertRegex(shown, r'<a\s+href="https://arxiv\.org/abs/2610\.31263v1"')
        self.assertIn('id="now"', shown)
        self.assertIn(f'</h1>\n<p class="facts">From <a href="{blob}/paper/CHANGES.md">paper/CHANGES.md</a> in the', shown)
        # GitHub reads $$...$$ inside a sentence as an inline formula.
        self.assertIn('<span class="math inline">\\(S\\)</span>', shown)
        self.assertIn('<span class="math inline">\\(a\\)</span>', shown)
        # In code it reads nothing, and a link that begins with a slash starts at the root of the repository.
        self.assertIn("<code>$$S$$</code>", shown)
        self.assertIn("We have $$b$$ here.", shown)
        self.assertIn(f'<a href="{blob}/scripts/list.tsv">the list</a>', shown)
        self.assertIn('<span class="math display">\\[x &lt; y\\]</span>', shown)
        # Without a published commit, a file of the repository has no address.
        self.assertIn("the code, the source, <a", " ".join(page({}).split()))
        self.assertIn('<p class="facts">From paper/CHANGES.md in the repository of the paper.</p>', page({}))
        with mock.patch.object(site_visual, "render_math", return_value=({}, {"changes": "KaTeX: no"})):
            with self.assertRaisesRegex(ValueError, "KaTeX: no"):
                site_visual.changes_html(text, "paper.pdf", meta, shutil.which("pandoc"), Path(), Path(), 60)

    @unittest.skipUnless(shutil.which("pandoc"), "needs pandoc")
    def test_pandoc_converts_text_and_refuses_what_it_keeps_raw(self):
        out, raw = site_visual.pandoc_html("Let $x \\in \\Zed$ be \\emph{odd}.", ["\\newcommand{\\Zed}{\\mathbb{Z}}"],
                                           shutil.which("pandoc"))
        self.assertEqual(raw, [])
        self.assertIn('<span class="math inline">\\(x \\in \\mathbb{Z}\\)</span>', out)
        self.assertIn("<em>odd</em>", out)
        out, raw = site_visual.pandoc_html("Text \\unknowncommand{x}.", [], shutil.which("pandoc"))
        self.assertIsNone(out)
        self.assertEqual(raw, ["\\unknowncommand{x}"])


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
        compile_tree = load("tex_compile").compile_tree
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
