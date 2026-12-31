"""Cross-check the source, acceptance criteria, and template for WS-GEN-0014."""

import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INSTRUCTIONS = ROOT / "canonical" / "instructions"
TEMPLATES = ROOT / "canonical" / "templates"


def load_sidecar(stem: str) -> dict:
    return json.loads((INSTRUCTIONS / f"{stem}.json").read_text(encoding="utf-8"))


class LaTeXStrategyContractTests(unittest.TestCase):
    def test_strategy_choice_traces_to_one_general_requirement(self):
        index = load_sidecar("writing-style-settings.index")
        requirements = {row["id"]: row for row in index["requirements"]}
        rule = requirements["WS-GEN-0014"]
        self.assertEqual(rule["severity"], "hard")
        self.assertEqual(rule["markdown_anchor"], "strategy-choice-for-latex-prose")
        self.assertIn(
            "## Strategy Choice for LaTeX Prose",
            (ROOT / index["policy_ref"]).read_text(encoding="utf-8"),
        )
        self.assertEqual(rule["source_ledger_ids"], ["ML-0263"])
        self.assertEqual(rule["test_ids"], ["WS-T-0014"])

        ledger = load_sidecar("writing-style-migration-ledger")
        (source,) = [row for row in ledger["rows"] if row["edge_id"] == "ML-0263"]
        self.assertEqual(source["reviewer_status"], "approved")
        self.assertEqual(source["normative_requirement_ids"], [rule["id"]])
        self.assertIn(index["policy_ref"], source["destination_docs"])
        self.assertIn("canonical/templates/latex-writing-strategy.md", source["destination_docs"])

        matrix = load_sidecar("writing-style-requirements-matrix")
        entry = next(row for row in matrix["requirements"] if row["id"] == rule["id"])
        self.assertEqual(entry["canonical_destination"], index["policy_ref"])
        self.assertEqual(entry["test_ids"], rule["test_ids"])
        self.assertEqual(entry["scope"], rule["scope"])
        self.assertEqual(entry["mechanical_status"], "reviewed-non-mechanical")
        rationale = next(row for row in matrix["non_mechanical_rationales"] if row["id"] == "WSR-0021")
        self.assertEqual(rationale["requirement_id"], entry["id"])
        artifacts = json.loads((ROOT / "manifest/artifacts.yaml").read_text(encoding="utf-8"))
        self.assertCountEqual(
            entry["targets"],
            artifacts["artifacts"]["instruction-doc"]["writing-style-settings"]["supported_agents"],
        )

    def test_acceptance_subjects_resolve_to_the_policy_and_worksheet(self):
        criteria = {
            row["id"]: row for row in load_sidecar("writing-style-acceptance-traceability")["criteria"]
        }
        mapping = {
            (row["subject_type"], row["subject_id"]): row["evidence_ref"]
            for row in load_sidecar("writing-style-traceability-mapping")["rows"]
        }
        for criterion, key, path in (
            ("AC-0054", ("requirement", "WS-GEN-0014"), INSTRUCTIONS / "writing-style-settings.md"),
            ("AC-0055", ("workflow", "latex-writing-strategy"), TEMPLATES / "latex-writing-strategy.md"),
        ):
            with self.subTest(criterion=criterion):
                row = criteria[criterion]
                self.assertEqual((row["subject_type"], row["subject_id"]), key)
                self.assertEqual(ROOT / mapping[key], path)
                self.assertTrue(path.is_file())
        allocated = {
            row["prefix"]: set(row["allocated_ids"])
            for row in load_sidecar("writing-style-id-registry")["namespaces"]
        }
        for prefix, identifiers in {
            "WS-GEN": {"WS-GEN-0014"},
            "ML": {"ML-0263"},
            "AC": {"AC-0054", "AC-0055"},
            "WSR": {"WSR-0021"},
        }.items():
            self.assertLessEqual(identifiers, allocated[prefix])
        self.assertFalse(any("WS-T-0014" in values for values in allocated.values()))

    def test_blank_sheet_keeps_choices_and_permission_independent_of_examples(self):
        text = (TEMPLATES / "latex-writing-strategy.md").read_text(encoding="utf-8")
        headings = re.findall(r"^## (.+)$", text, re.MULTILINE)
        required = [
            "Blank Strategy Sheet", "Writing Style Record", "Optional Iterative Reader Workflow",
            "Worked Example — Proof", "Worked Example — Empirical Report",
        ]
        self.assertEqual([heading for heading in headings if heading in required], required)
        blank = text.split("## Blank Strategy Sheet\n", 1)[1].split("\n## ", 1)[0]
        field_rows = {}
        for cell in re.findall(r"^\|\s*([^|]+?)\s*\|", blank, re.MULTILINE):
            for piece in cell.split(","):
                field_rows[piece.strip().strip("`")] = cell
        self.assertLessEqual(
            {
                "document_ref", "current_revision", "audience", "prior_knowledge", "purpose",
                "writing_strategy", "comparator_ref", "comparator_aspect", "review_choice",
                "section_overrides", "execution_approval_ref",
            },
            set(field_rows),
        )
        independent = ("writing_strategy", "comparator_ref", "review_choice", "execution_approval_ref")
        self.assertEqual(len({field_rows[key] for key in independent}), len(independent))
        for filename in ("draft-claim-ledger.md", "draft-revision-map.md", "writing-review.md"):
            with self.subTest(filename=filename):
                existing = (TEMPLATES / filename).read_text(encoding="utf-8")
                self.assertIn("strategy_record_ref", existing)
                self.assertIn("## Writing Style Record", existing)


if __name__ == "__main__":
    unittest.main()
