#!/usr/bin/env python3
"""Check Lake's #print axioms output on stdin, or scan the project with --scan.

Adapted from scripts/check_axioms.py of TSTJ-Small-Treewidth by Niranka Banerjee and Duc A. Hoang
(https://github.com/hoanganhduc/TSTJ-Small-Treewidth, commit 9dfc970, Apache-2.0).
"""

import argparse
from collections import Counter
import json
import re
import sys

from check_inventory import DEFAULTS, ROOT, declarations, lean_code, lean_files, library_declarations
from gen_correspondence import marked_names

# Settings of the paper. In every repository, the rest of this file is the same.
# "all_public" adds every public theorem and lemma to the declarations named by the paper.
AUDIT_MODE = "marked"
# Additional theorems that must depend on exactly the three standard axioms.
EXACT_AXIOMS = ()
# Also check the restricted set of commands used by the proof libraries.
STRICT_SCAN = False
# End of the settings.
ALLOWED = {"propext", "Classical.choice", "Quot.sound"}
# Lean breaks the list of axioms over several lines after a long name.
RESULT = re.compile(
    r"'([^\s']+(?:'+[^\s']+)*'*)' (?:depends on axioms: \[([^\]]*)\]|does not depend on any axioms)")
FORBIDDEN = re.compile(r"(?<![\w'])(sorry|sorryAx|admit|axiom|native_decide)(?![\w'])")
# A challenge theorem: a statement, followed by `by sorry` as the whole proof. The statement has
# no `:=`, `=>` or `where`, so no part of a proof can pass for a statement.
PLACEHOLDER = re.compile(
    r"^theorem\s+([\w'.]+)(?:(?!:=|=>|\bwhere\b).)*:= by\s+sorry(?=\s*(?:^\S|\Z))", re.M | re.S)


def comparator():
    """The main theorems and the module that proves them, from comparator.json."""
    config = json.loads((ROOT / "comparator.json").read_text(encoding="utf-8"))
    names = config.get("theorem_names")
    if (config.keys() != {"challenge_module", "solution_module", "theorem_names", "permitted_axioms"}
            or config["challenge_module"] != "Challenge" or not names or len(set(names)) != len(names)
            or sorted(config["permitted_axioms"]) != sorted(ALLOWED)):
        raise SystemExit("comparator.json must name Challenge, the module of the proofs, the main theorems and "
                         "the three standard axioms")
    return names, config["solution_module"]


def challenge_code(code):
    """Check Challenge.lean against comparator.json, and blank its placeholders."""
    names, _ = comparator()
    found = [d for d in declarations(ROOT / "Challenge.lean")]
    if [d.name for d in found] != names or any(d.kind != "theorem" or d.private for d in found):
        raise SystemExit(f"Challenge.lean: expected the public theorems {names} in order, "
                         f"found {[d.name for d in found]}")
    placeholders = [m[1].split(".")[-1] for m in PLACEHOLDER.finditer(code)]
    if placeholders != [name.split(".")[-1] for name in names]:
        raise SystemExit("Challenge.lean: expected a single `by sorry` proof for each theorem, and no `:=`, `=>` or "
                         "`where` in a statement; `fun x ↦ …` and `@f V …` need none of them")
    rest = PLACEHOLDER.sub(lambda m: "\n" * m[0].count("\n"), code)
    for line, text in enumerate(rest.splitlines(), 1):
        text = text.strip()
        if text and not re.fullmatch(r"(?:import|open|namespace|end)\s+[\w.' ]+", text):
            raise SystemExit(f"Challenge.lean:{line}: unexpected command {text}")
    return PLACEHOLDER.sub(lambda match: match[0].removesuffix("sorry"), code)


def scan(all_tokens):
    # An unused axiom would be invisible in every printed dependency list.
    for path in lean_files():
        code = lean_code(path)
        if path != ROOT / "Meta/AxiomsAudit.lean" and re.search(r"#print\s+axioms\b", code):
            raise SystemExit(f"{path.relative_to(ROOT)}: put #print axioms only in Meta/AxiomsAudit.lean")
        if all_tokens and path == ROOT / "Challenge.lean":
            code = challenge_code(code)
        for match in FORBIDDEN.finditer(code):
            if all_tokens or match[0] == "axiom":
                line = code.count("\n", 0, match.start()) + 1
                raise SystemExit(f"{path.relative_to(ROOT)}:{line}: forbidden token {match[0]}")


def check_names(what, names, expected):
    counts = Counter(names)
    duplicates = sorted(name for name, count in counts.items() if count > 1)
    missing = sorted(expected - counts.keys())
    extra = sorted(counts.keys() - expected)
    problems = [f"{kind} {', '.join(group)}" for kind, group in
                [("duplicate", duplicates), ("missing", missing), ("unexpected", extra)] if group]
    if problems:
        raise SystemExit(f"{what}: " + ", ".join(problems))


def audit_targets():
    # Removing both a declaration and its print command must still leave a gap in the paper's marks.
    marked = set(marked_names())
    main, module = comparator()
    if unmarked := sorted(set(main) - marked):
        raise SystemExit(f"paper/: no mark names the main theorems {', '.join(unmarked)}; one that is no result of the "
                         "paper belongs in BEYOND of scripts/gen_correspondence.py")
    declared = library_declarations()
    if unknown := sorted(marked - declared.keys()):
        raise SystemExit(f"names marked in paper/ but not declared in the libraries: {', '.join(unknown)}")
    if other := [name for name in main if declared[name].kind not in {"theorem", "lemma"}]:
        raise SystemExit(f"comparator.json: not a theorem: {', '.join(other)}")
    file = module.replace(".", "/") + ".lean"
    if elsewhere := [name for name in main if declared[name].file != file]:
        raise SystemExit(f"comparator.json: {file} does not itself declare {', '.join(elsewhere)}")
    if AUDIT_MODE == "all_public":
        marked.update(name for name, d in declared.items() if d.kind in {"theorem", "lemma"})
    elif AUDIT_MODE != "marked":
        raise SystemExit(f"Unknown audit mode: {AUDIT_MODE}")
    for name in EXACT_AXIOMS:
        if name not in marked or declared[name].kind not in {"theorem", "lemma"}:
            raise SystemExit(f"EXACT_AXIOMS: not an audited theorem: {name}")
    return sorted((declared[name] for name in marked), key=lambda d: (d.file, d.line))


def write_audit():
    lines = [f"import {name}" for name in DEFAULTS]
    previous = None
    for d in audit_targets():
        if d.file != previous:
            lines.extend(["", f"-- {d.file}"])
            previous = d.file
        lines.append(f"#print axioms {d.name}")
    (ROOT / "Meta/AxiomsAudit.lean").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def listed_names():
    expected = {d.name for d in audit_targets()}
    audit = lean_code(ROOT / "Meta/AxiomsAudit.lean")
    listed = re.findall(r"#print\s+axioms\s+(\S+)", audit)
    check_names("Meta/AxiomsAudit.lean", listed, expected)
    return expected


def check_results(text):
    expected = listed_names()
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    results = [(m[1], {a.strip() for a in m[2].split(",")} if m[2] else set()) for m in RESULT.finditer(text)]
    printed = text.count("depends on axioms:") + text.count("does not depend on any axioms")
    if len(results) != printed:
        raise SystemExit(f"cannot read {printed - len(results)} of the {printed} printed results")
    check_names("Audit results", [name for name, _ in results], expected)
    main, _ = comparator()
    exact = set(main).union(EXACT_AXIOMS)
    for name, axioms in results:
        if not axioms <= ALLOWED or (name in exact and axioms != ALLOWED):
            raise SystemExit(f"{name}: unexpected axiom set {sorted(axioms)}")
    scan(all_tokens=False)
    additional = f"{len(exact) - len(main)} additional exact, " if exact - set(main) else ""
    print(f"Axioms OK: {len(results)}/{len(expected)} unique results, "
          f"{len(main)} main results exact, {additional}{len(results) - len(exact)} subsets.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--scan", action="store_true", help="check source tokens, the challenge and the audit list")
    group.add_argument("--write-audit", action="store_true", help="regenerate Meta/AxiomsAudit.lean")
    args = parser.parse_args()
    if args.write_audit:
        write_audit()
    elif args.scan:
        scan(all_tokens=True)
        if STRICT_SCAN:
            from lean_scan import source_scan
            files = [p.relative_to(ROOT).as_posix() for p in lean_files()
                     if p not in (ROOT / "Challenge.lean", ROOT / "Meta/SiteFacts.lean")]
            result = source_scan(ROOT, files)
            if not result["ok"]:
                problems = {k: v for k, v in result.items() if v and k not in ("files", "syntax_words_in_comments")}
                raise SystemExit(f"Restricted source check failed: {problems}")
        names = listed_names()
        print(f"Source scan OK: {len(names)} audited declarations, no admit, axiom, sorryAx "
              "or native_decide, and no sorry "
              "except the placeholder proofs in Challenge.lean.")
    else:
        check_results(sys.stdin.read())
