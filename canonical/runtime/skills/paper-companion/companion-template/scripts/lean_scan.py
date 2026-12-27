"""Lexical scan of the Lean sources.

The scan is a textual filter, not a Lean parser. It blanks comments and string and character
literals by the rules of Lean 4's lexer (`scan_code`), then looks for keywords that would add an
axiom, define syntax or elaborators, or run or replace code, and checks `#` commands, attributes and
options against allow-lists. Forms that it cannot read safely make it fail. The guarantees of the
project rest on the axiom audit, the comparator and the kernel replay;
the scan only screens for sources that could interfere with them.
"""

import bisect
import re
from pathlib import Path

_NOT_AFTER, _NOT_BEFORE = r"(?<![\w'!?])", r"(?![\w'!?])"
ESCAPES = re.compile(_NOT_AFTER + r"(?:sorryAx|sorry|admit|native_decide|ofReduceBool|ofReduceNat|reduceBool|reduceNat|"
                     r"trustCompiler|implemented_by|unsafe)" + _NOT_BEFORE + r"|\+native\b|\bnative\s*:=\s*true\b")
CUSTOM_AXIOM = re.compile(r"(?m)^\s*(?:@\[[^\]]*\]\s*)?(?:(?:private|protected|noncomputable|unsafe|partial)\s+)*axiom\b")
SYNTAX_WORDS = re.compile(r"(?m)^\s*(?:scoped\s+|local\s+)?(?:macro|macro_rules|syntax|notation|infix[lr]?|prefix|postfix|"
                          r"elab|elab_rules|declare_syntax_cat|initialize|builtin_initialize)\b")
# Keywords searched in the comment-free text; a match counts unless it continues an identifier (see `_keyword_hits`).
AXIOM_KEYWORD = re.compile(r"axiom")
SYNTAX_KEYWORDS = re.compile(r"macro_rules|macro|syntax|notation3|notation|infixl|infixr|infix|prefix|postfix|elab_rules|"
                             r"elab|declare_syntax_cat|builtin_initialize|initialize|simproc|dsimproc|sevalproc|"
                             r"cbv_simproc|binder_predicate|app_delab|app_unexpander|delab")
META_WORDS = re.compile(r"run_cmd|run_elab|run_meta|run_tac|register_[A-Za-z_]+|extern|csimp|partial|opaque|implemented_by|unsafe")
# Allow-lists: everything the sources may use; anything else fails the scan.
HASH_COMMANDS = frozenset({"#print"})
ALLOWED_ATTRIBUTES = frozenset({"simp", "instance", "reducible", "irreducible", "semireducible", "inline", "ext", "refl",
                                "symm", "trans", "norm_cast", "push_cast", "deprecated", "inherit_doc", "nolint"})
ALLOWED_OPTIONS = re.compile(r"linter\.[\w.]+|maxHeartbeats|maxRecDepth|synthInstance\.[\w.]+|autoImplicit|"
                             r"relaxedAutoImplicit|pp\.[\w.]+")
APOSTROPHE_TOKENS = ("]'", "⁻¹'", "Σ'", "×'", "⊕'", "∑'", "∏'")
LITERAL_OPENERS = " \n([{,;:=⟨"


def _letter_like(char: str) -> bool:
    """Lean's `isLetterLike` (Init/Meta/Defs.lean in Lean 4.35): Greek and Coptic letters, the letterlike
    block, mathematical letters, Latin-1 letters and Latin Extended-A."""
    v = ord(char)
    return ((0x3B1 <= v <= 0x3C9 and v != 0x3BB) or (0x391 <= v <= 0x3A9 and v not in (0x3A0, 0x3A3))
            or 0x3CA <= v <= 0x3FB or 0x1F00 <= v <= 0x1FFE or 0x2100 <= v <= 0x214F or 0x1D49C <= v <= 0x1D59F
            or (0xC0 <= v <= 0xFF and v not in (0xD7, 0xF7)) or 0x100 <= v <= 0x17F)


def _id_first(char: str) -> bool:
    """Lean's `isIdFirst`: an identifier starts with an ASCII letter, `_` or a letterlike character."""
    return (char.isascii() and char.isalpha()) or char == "_" or _letter_like(char)


def _id_rest(char: str) -> bool:
    """Lean's `isIdRest`: ASCII letters and digits, `_`, `'`, `!`, `?`, letterlike characters and subscripts."""
    v = ord(char)
    return ((char.isascii() and char.isalnum()) or char in "_'!?" or _letter_like(char)
            or 0x2080 <= v <= 0x2089 or 0x2090 <= v <= 0x209C or 0x1D62 <= v <= 0x1D6A or v == 0x2C7C)


def _identifier_ends(text: str) -> bytearray:
    """`ends[i]` is 1 when the characters just before position `i` end an identifier as Lean's tokenizer reads
    them: the run of identifier characters (`isIdRest`) before `i` contains a character that can start an
    identifier (`isIdFirst`). In `(!b')` the token `!` precedes the identifier `b'`."""
    ends = bytearray(len(text) + 1)
    has_first = False
    for k, char in enumerate(text):
        has_first = (has_first or _id_first(char)) if _id_rest(char) else False
        ends[k + 1] = has_first
    return ends


def _ends_identifier(text: str, i: int) -> bool:
    """Whether the characters just before position `i` end an identifier (see `_identifier_ends`)."""
    j = i
    while j > 0 and _id_rest(text[j - 1]):
        j -= 1
    return any(_id_first(char) for char in text[j:i])


def scan_code(text: str) -> tuple[str, list[str]]:
    """The Lean source with comments, string and character literals and «» identifiers replaced by
    spaces, and the lexical forms that this scanner does not handle safely. Newlines are kept, so
    line numbers do not change. Comments follow Lean 4's `whitespace` and `finishCommentBlock`: a
    plain block comment skips the character after `/-` before it counts nesting; `/--` and `/-!` are
    tokens followed by whitespace and comments, then a body. Identifier characters are Lean's
    (`isIdFirst`, `isIdRest`). An apostrophe after an identifier is a prime; `''` and the tokens in
    `APOSTROPHE_TOKENS` are kept; after whitespace or one of `LITERAL_OPENERS` it must start a
    well-formed character literal. Reported forms, each a failure of the scan: unterminated comments
    and literals, strings that span lines or contain `{` (they may be interpolated), any other
    apostrophe, a comment opener right after other code (inside a token such as `//` Lean reads no
    comment), and «» identifiers (they may spell a keyword or an option name)."""
    out = list(text)
    size = len(text)
    problems: list[str] = []
    newlines = [k for k, char in enumerate(text) if char == "\n"]
    ends = _identifier_ends(text)

    def report(i: int, what: str) -> None:
        if len(problems) < 50:
            problems.append(f"line {bisect.bisect_right(newlines, i - 1) + 1}: {what}")

    def blank(start: int, end: int) -> None:
        for k in range(start, min(end, size)):
            if out[k] != "\n":
                out[k] = " "

    def comment_body(j: int) -> int:
        depth = 1
        while j < size:
            if text.startswith("-/", j):
                depth, j = depth - 1, j + 2
                if depth == 0:
                    return j
            elif text.startswith("/-", j):
                depth, j = depth + 1, j + 2
            else:
                j += 1
        return -1

    def whitespace(j: int) -> int:
        while j < size:
            if text[j] in " \n\r\t":
                j += 1
            elif text.startswith("--", j):
                k = text.find("\n", j)
                j = size if k < 0 else k
            elif text.startswith("/-", j) and j + 2 < size and text[j + 2] not in "-!":
                j = comment_body(j + 3)
                if j < 0:
                    return -1
            else:
                break
        return j

    i = 0
    while i < size:
        char = text[i]
        if (text.startswith("/-", i) or text.startswith("--", i)) and i > 0 and out[i - 1] not in " \n":
            report(i, "comment opener right after other code")
        if text.startswith("/-", i):
            if i + 2 < size and text[i + 2] in "-!":
                j = whitespace(i + 3)
                end = comment_body(j) if j >= 0 else -1
            else:
                end = comment_body(i + 3) if i + 2 < size else -1
            if end < 0:
                report(i, "unterminated comment")
                end = size
            blank(i, end)
            i = end
        elif text.startswith("--", i):
            j = text.find("\n", i)
            j = size if j < 0 else j
            blank(i, j)
            i = j
        elif char == '"':
            j = i + 1
            while j < size and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            if j >= size:
                report(i, "unterminated string")
            elif "{" in text[i:j]:
                report(i, "string containing a brace")
            elif "\n" in text[i:j]:
                report(i, "string spanning lines")
            blank(i, j + 1)
            i = j + 1
        elif char == "r" and not ends[i] and (i == 0 or text[i - 1] != ".") and i + 1 < size and text[i + 1] in '#"':
            j = i + 1
            while j < size and text[j] == "#":
                j += 1
            if j < size and text[j] == '"':
                close = '"' + "#" * (j - i - 1)
                k = text.find(close, j + 1)
                if k < 0:
                    report(i, "unterminated raw string")
                end = size if k < 0 else k + len(close)
                blank(i, end)
                i = end
            else:
                i += 1
        elif char == "'":
            if ends[i]:
                i += 1
            elif i + 1 < size and text[i + 1] == "'":
                i += 2
            elif any(text.endswith(token[:-1], 0, i) for token in APOSTROPHE_TOKENS):
                i += 1
            elif i == 0 or out[i - 1] in " \n" or text[i - 1] in LITERAL_OPENERS:
                if i + 2 < size and text[i + 1] == "\\":
                    kind = text[i + 2]
                    j = i + 3 + (2 if kind == "x" else 4 if kind == "u" else 0)
                else:
                    j = i + 2
                if j < size and text[j] == "'" and "\n" not in text[i:j]:
                    blank(i, j + 1)
                    i = j + 1
                else:
                    report(i, "apostrophe that starts no character literal")
                    i += 1
            else:
                report(i, "apostrophe after a symbol")
                i += 1
        elif char == "«":
            j = text.find("»", i + 1)
            report(i, "«» identifier" + ("" if j >= 0 else ", unterminated"))
            end = size if j < 0 else j + 1
            blank(i, end)
            i = end
        else:
            i += 1
    return "".join(out), problems


def code_only(text: str) -> str:
    """`scan_code` without the list of reported forms."""
    return scan_code(text)[0]


def _match_lines(pattern: re.Pattern, text: str) -> set[int]:
    return {text.count("\n", 0, m.end() - 1) + 1 for m in pattern.finditer(text)}


def _keyword_hits(pattern: re.Pattern, code: str) -> list[str]:
    """Matches of `pattern` in the comment-free text that Lean reads as the keyword itself, not as part of an
    identifier: the match neither continues an identifier or a dotted name nor is continued by one."""
    hits = []
    for m in pattern.finditer(code):
        a, b = m.start(), m.end()
        if _ends_identifier(code, a) or (a > 0 and code[a - 1] == "."):
            continue
        if b < len(code) and _id_rest(code[b]):
            continue
        hits.append(f"line {code.count(chr(10), 0, a) + 1}: {m.group(0)}")
    return hits


def _bracket_contents(code: str, start: int) -> str | None:
    """The text inside the brackets that open at `start`, nested brackets included; `None` if unclosed."""
    depth = 0
    for k in range(start, len(code)):
        if code[k] == "[":
            depth += 1
        elif code[k] == "]":
            depth -= 1
            if depth == 0:
                return code[start + 1:k]
    return None


def _allow_list_problems(code: str) -> list[str]:
    """Uses outside the allow-lists: `#` commands other than `HASH_COMMANDS`, attributes other than
    `ALLOWED_ATTRIBUTES` (in `@[...]` and `attribute [...]`), and options other than `ALLOWED_OPTIONS`."""
    found = []
    for m in re.finditer(r"#[A-Za-z_]+", code):
        if m.group(0) not in HASH_COMMANDS:
            found.append(f"line {code.count(chr(10), 0, m.start()) + 1}: {m.group(0)}")
    opens = [m.end() - 1 for m in re.finditer(r"@\[", code)]
    opens += [m.end() - 1 for m in re.finditer(r"(?<![\w'!?.])attribute\s*\[", code)]
    for start in opens:
        inside = _bracket_contents(code, start)
        entries = [] if inside is None else [e.strip() for e in inside.split(",")]
        for entry in entries if inside is not None else [None]:
            words = (entry or "").lstrip("-").split()
            while words and words[0] in ("local", "scoped"):
                words = words[1:]
            if entry is None or not words or words[0] not in ALLOWED_ATTRIBUTES:
                found.append(f"line {code.count(chr(10), 0, start) + 1}: attribute {entry!r}")
    for m in re.finditer(r"(?<![\w'!?.])set_option(?![\w'!?])\s*(\S*)", code):
        if not ALLOWED_OPTIONS.fullmatch(m.group(1)):
            found.append(f"line {code.count(chr(10), 0, m.start()) + 1}: set_option {m.group(1)}")
    return found


def source_scan(project: Path, files: list[str]) -> dict:
    """Textual filter over candidate sources; it is not a Lean parser. A file fails if its raw text
    contains a proof escape (`ESCAPES`) or a line-initial axiom declaration, or if its text with
    comments and literals removed (`scan_code`) contains the keyword `axiom`, a syntax-defining
    command (`SYNTAX_KEYWORDS`), a command or modifier that runs or replaces code (`META_WORDS`), a
    `#` command, attribute or option outside the allow-lists, or a lexical form that `scan_code`
    reports. Line-initial syntax words that occur only in comments or literals are listed by line, so
    that such a match is visibly cleared."""
    escapes, axioms, syntax, meta, lexical, comment_only, details = [], [], [], [], {}, {}, {}
    for name in files:
        text = (project / name).read_text(encoding="utf-8")
        code, problems = scan_code(text)
        found = {"axiom": _keyword_hits(AXIOM_KEYWORD, code), "syntax": _keyword_hits(SYNTAX_KEYWORDS, code),
                 "meta": _keyword_hits(META_WORDS, code) + _allow_list_problems(code)}
        if ESCAPES.search(text):
            escapes.append(name)
        if CUSTOM_AXIOM.search(text) or found["axiom"]:
            axioms.append(name)
        if found["syntax"]:
            syntax.append(name)
        if found["meta"]:
            meta.append(name)
        if problems:
            lexical[name] = problems[:20]
        hits = {k: v[:20] for k, v in found.items() if v}
        if hits:
            details[name] = hits
        hidden = _match_lines(SYNTAX_WORDS, text) - _match_lines(SYNTAX_WORDS, code)
        if hidden:
            comment_only[name] = sorted(hidden)
    return {"files": files, "escapes": escapes, "custom_axioms": axioms, "defines_syntax": syntax,
            "meta_commands": meta, "lexical_problems": lexical, "matches": details,
            "syntax_words_in_comments": comment_only,
            "ok": not escapes and not axioms and not syntax and not meta and not lexical}
