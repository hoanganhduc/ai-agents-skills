#!/usr/bin/env python3
"""Check the import closure of the Lake defaults, the Meta audit and the challenge.

Adapted from scripts/check_inventory.py of TSTJ-Small-Treewidth by Niranka Banerjee and Duc A. Hoang
(https://github.com/hoanganhduc/TSTJ-Small-Treewidth, commit 9dfc970, Apache-2.0).
"""

from dataclasses import dataclass
import os
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[1]
# Settings of the paper. In every repository, the rest of this file is the same.
# The default targets of lakefile.toml: the libraries that hold the proofs.
DEFAULTS = ["{{LEAN_PACKAGE}}"]
# What the challenge may import: its own files, Mathlib, and another pinned dependency only when the
# statements need its definitions.
CHALLENGE_IMPORTS = {"Challenge", "Mathlib"}
# End of the settings.
IMPORT = re.compile(r"(?<![\w.'])import\s+(?:all\s+)?([\w.']+)")
# Comments, then raw strings, strings, character literals and quoted names.
# The first pattern takes both dashes of a doc comment: "/--/" opens one and does not close it.
TOKENS = re.compile(
    r"/--?|--[^\n]*|(?<![\w'])r(#*)\".*?\"\1|\"(?:\\.|[^\"\\])*\""
    r"|(?<![\w'])'(?:\\[^\n][^'\n]*|[^\\'\n])'|«[^»\n]*»", re.S)


def lean_files():
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d not in {".lake", ".git"})
        for name in sorted(files):
            if name.endswith(".lean"):
                yield Path(folder) / name


def blank(text):
    return re.sub(r"[^\n]+", lambda m: " " * len(m[0]), text)


def lean_code(path, docs=None):
    """Blank comments (including nested blocks) and literals, and unquote names. Keep line numbers."""
    source = path.read_text(encoding="utf-8")
    delimiters = re.compile(r"/-|-/")
    parts = []
    pos = 0
    while match := TOKENS.search(source, pos):
        parts.append(source[pos:match.start()])
        pos = match.end()
        depth = int(match[0].startswith("/-"))
        while depth:
            marker = delimiters.search(source, pos)
            if not marker:
                raise SystemExit(f"{path}: unterminated block comment")
            depth += 1 if marker[0] == "/-" else -1
            pos = marker.end()
        name = match[0][1:-1] if re.fullmatch(r"«[\w'!?]+»", match[0]) else ""
        if docs is not None and source.startswith("/--", match.start()):
            docs[pos] = source[match.start() + 3:pos - 2].strip()
        if match[0][0] == "«" and not name:
            name = match[0]  # An unsupported quoted name must not turn into a different name.
        parts.append(name + blank(source[match.start() + len(name):pos]))
    return "".join(parts) + source[pos:]


# Attribute arguments can themselves be keywords, as in [local instance].
ATTR = re.compile(r"(?:@|\battribute\s*)\[(?:[^\[\]]|\[[^\]]*\])*\]")
COMMAND = re.compile(
    r"(?<![\w'.])((?:(?:private|protected|public|noncomputable|nonrec|unsafe|partial|local|scoped)\s+)*)"
    r"(namespace|section|mutual|end|theorem|lemma|def|abbrev|structure|class(?:\s+(?:inductive|abbrev))?|"
    r"inductive|opaque|instance|example)(?![\w'!?])")
IDENT = r"[^\W\d][\w'!?]*"
NAME = re.compile(rf"({IDENT}(?:\.{IDENT})*)(?=\s|[(:{{\[]|\.\{{|$)")


@dataclass(frozen=True)
class Declaration:
    name: str
    kind: str
    file: str
    line: int
    doc: str
    private: bool


def declarations(path, *, allow_anonymous=False):
    """Read named commands, tracking namespace and section boundaries."""
    file = path.relative_to(ROOT).as_posix()
    docs = {}
    code = ATTR.sub(lambda m: blank(m[0]), lean_code(path, docs))
    # Only whitespace, comments and attributes may intervene after a docstring.
    spaces = re.compile(r"\s*")
    before = {spaces.match(code, end).end(): doc for end, doc in docs.items()}
    scopes = []
    for match in COMMAND.finditer(code):
        modifiers, kind = match.groups()
        line = code.count("\n", 0, match.start(2)) + 1
        where = f"{file}:{line}"
        prefix = code[code.rfind("\n", 0, match.start()) + 1:match.start()].strip()
        if kind == "instance" and prefix == "deriving":
            continue  # `deriving instance DecidableEq for T` names nothing itself
        # A prefix such as `open Nat in` or `omit [Fintype V] in` may stand on the same line.
        if prefix and not re.fullmatch(r"(?:open|omit|include|variable|set_option)\s.*\sin", prefix):
            raise SystemExit(f"{where}: cannot read this {kind} command; begin it on a line of its own")
        if kind in {"section", "mutual", "namespace"}:
            scope = ""
            if kind == "namespace":
                name = NAME.match(code, spaces.match(code, match.end()).end())
                if not name:
                    raise SystemExit(f"{where}: cannot read namespace")
                scope = name[1]
            scopes.append(scope)
            continue
        if kind == "end":
            if not scopes:
                raise SystemExit(f"{where}: unmatched end")
            scopes.pop()
            continue
        pos = spaces.match(code, match.end()).end()
        if kind == "instance" and (priority := re.match(r"\(priority\s*:=\s*[^)]+\)\s*", code[pos:])):
            pos += priority.end()
        if kind == "example":
            continue
        name = NAME.match(code, pos)
        if not name or name[1] == "_" or COMMAND.fullmatch(name[1]):
            if kind == "instance" and allow_anonymous:
                continue
            problem = "unnamed instance" if kind == "instance" else f"cannot read {kind} declaration"
            raise SystemExit(f"{where}: {problem}")
        full = name[1]
        if full.startswith("_root_."):
            full = full.removeprefix("_root_.")
        else:
            full = ".".join([s for s in scopes if s] + [full])
        yield Declaration(full, kind, file, line, before.get(match.start(), ""),
                          "private" in modifiers.split())


def library_declarations():
    """The public declarations of the default libraries by full name."""
    found = {}
    for library in DEFAULTS:
        if not (ROOT / f"{library}.lean").is_file():
            raise SystemExit(f"{library}.lean: missing root file of a default library")
        for path in [ROOT / f"{library}.lean", *sorted((ROOT / library).rglob("*.lean"))]:
            for decl in declarations(path, allow_anonymous=True):
                if decl.private:
                    continue
                if decl.name in found:
                    raise SystemExit(f"{decl.file}:{decl.line}: {decl.name} is also in {found[decl.name].file}")
                found[decl.name] = decl
    return found


def closure(roots, modules, libraries):
    seen = set()
    todo = list(roots)
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        if name not in modules:
            raise SystemExit(f"Missing local module: {name}")
        seen.add(name)
        for dep in IMPORT.findall(lean_code(modules[name])):
            if dep in modules or dep.partition(".")[0] in libraries:
                todo.append(dep)
    return seen


def main():
    config = tomllib.loads((ROOT / "lakefile.toml").read_text(encoding="utf-8"))
    if config.get("srcDir", ".") != ".":
        raise SystemExit("lakefile.toml: the inventory requires the project root as srcDir")
    defaults = config.get("defaultTargets")
    if defaults != DEFAULTS:
        raise SystemExit(f"lakefile.toml: defaultTargets must be {DEFAULTS}, found {defaults}")
    libraries = {}
    for lib in config.get("lean_lib", []):
        name = lib.get("name")
        if not name:
            raise SystemExit("lakefile.toml: lean_lib without a name")
        if name in libraries:
            raise SystemExit(f"lakefile.toml: duplicate library {name}")
        if lib.get("srcDir", ".") != "." or lib.get("roots", [name]) != [name]:
            raise SystemExit(f"lakefile.toml: unsupported srcDir or roots for {name}")
        libraries[name] = lib

    modules = {}
    for path in lean_files():
        name = ".".join(path.relative_to(ROOT).with_suffix("").parts)
        if name in modules:
            raise SystemExit(f"Duplicate module path for {name}")
        library = name.partition(".")[0]
        if library not in libraries:
            raise SystemExit(f"lakefile.toml: unregistered library {library} for {path.relative_to(ROOT)}")
        if library == "Challenge":
            for dep in IMPORT.findall(lean_code(path)):
                if dep.partition(".")[0] not in CHALLENGE_IMPORTS:
                    raise SystemExit(f"{path.relative_to(ROOT)}: forbidden import {dep}")
        modules[name] = path

    for name, lib in libraries.items():
        if name in modules:
            if "globs" in lib:
                raise SystemExit(f"lakefile.toml: {name} has a root file and must omit globs")
        elif lib.get("globs") != [f"{name}.+"]:
            raise SystemExit(f'lakefile.toml: {name} needs globs = ["{name}.+"]')

    # Meta has no Meta.lean. CI builds the audit and runs the program for the website explicitly.
    default_modules = closure(defaults, modules, libraries)
    audit_modules = closure(["Meta.AxiomsAudit", "Meta.SiteFacts"], modules, libraries)
    # Imports made only by the audit must never hide holes in lake check coverage.
    seen = default_modules | {m for m in audit_modules if m.startswith("Meta.")}
    # The challenge repeats definitions of the project, so neither side may import the other.
    challenge_modules = closure(["Challenge"], modules, libraries)
    challenge = {m for m in modules if m.partition(".")[0] == "Challenge"}
    if mixed := sorted((challenge_modules - challenge) | (challenge & (default_modules | audit_modules))):
        raise SystemExit("Modules imported across the challenge boundary: " + ", ".join(mixed))
    audit_only = len(seen - default_modules)
    seen |= challenge_modules
    missing = sorted(str(p.relative_to(ROOT)) for n, p in modules.items() if n not in seen)
    if missing:
        raise SystemExit("Unreached Lean files: " + ", ".join(missing))
    print(f"Inventory OK: {len(default_modules)} modules from default targets, "
          f"{audit_only} more from Meta, {len(challenge_modules)} from the challenge, "
          f"{len(modules)} total.")


if __name__ == "__main__":
    main()
