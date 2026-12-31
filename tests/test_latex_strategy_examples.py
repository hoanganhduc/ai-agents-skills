"""Check the comparisons in the portable LaTeX strategy worksheet."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


WORKSHEET = Path(__file__).resolve().parents[1] / "canonical/templates/latex-writing-strategy.md"


def example_fragments(text: str, example: str) -> dict[str, str]:
    section = text.split(f"## Worked Example — {example}\n", 1)[1]
    section = section.split("\n## ", 1)[0]
    pairs = re.findall(r"^### (Before|After)\n\n```latex\n(.*?)\n```$", section, re.M | re.S)
    if [name for name, _ in pairs] != ["Before", "After"]:
        raise ValueError(f"{example} must contain one Before and one After LaTeX fragment")
    return dict(pairs)


class LatexStrategyExampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        text = WORKSHEET.read_text(encoding="utf-8")
        cls.proof = example_fragments(text, "Proof")
        cls.report = example_fragments(text, "Empirical Report")

    def test_proof_comparison_preserves_hypotheses_and_both_matching_sizes(self) -> None:
        for version, fragment in self.proof.items():
            with self.subTest(version=version):
                self.assertIn("finite simple graph", fragment)
                self.assertIn(r"$uv$ be an edge of $G$", fragment)
                self.assertIn(r"$k\ge 1$", fragment)
                self.assertIn("matching of size $k$", fragment)
                self.assertIn("matching of size $k-1$", fragment)
                self.assertIn(r"$G-\{u,v\}$", fragment)
        self.assertIn("removing $uv$", self.proof["After"])
        self.assertIn("Adding $uv$", self.proof["After"])

    def test_report_comparison_uses_the_same_counts_rates_and_sample_scope(self) -> None:
        for version, fragment in self.report.items():
            with self.subTest(version=version):
                counts = {group: (int(errors), int(cases)) for errors, cases, group in
                          re.findall(r"(\d+) errors in (\d+) cases for ([AB])", fragment)}
                rates = {group: int(rate) for rate, group in
                         re.findall(r"(\d+)\\% for ([AB])", fragment)}
                self.assertEqual(counts, {"A": (2, 50), "B": (3, 100)})
                self.assertEqual(set(rates), set(counts))
                for group, (errors, cases) in counts.items():
                    self.assertEqual(100 * errors, rates[group] * cases)
                self.assertIn("in these samples", fragment)

    @unittest.skipUnless(shutil.which("pdflatex"), "pdflatex unavailable for example build")
    def test_all_four_fragments_compile_in_minimal_articles(self) -> None:
        for example, fragments in (("proof", self.proof), ("report", self.report)):
            for version, fragment in fragments.items():
                with self.subTest(example=example, version=version), tempfile.TemporaryDirectory() as work:
                    root = Path(work)
                    source = "\\documentclass{article}\n\\begin{document}\n" + fragment + "\n\\end{document}\n"
                    (root / "example.tex").write_text(source, encoding="utf-8")
                    run = subprocess.run(
                        ["pdflatex", "-no-shell-escape", "-halt-on-error",
                         "-interaction=nonstopmode", "example.tex"],
                        cwd=root,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        timeout=60,
                    )
                    self.assertEqual(run.returncode, 0, run.stdout.decode(errors="replace")[-2000:])
                    self.assertTrue((root / "example.pdf").read_bytes().startswith(b"%PDF-"))
