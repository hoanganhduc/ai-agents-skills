"""Optional field index for a single-file article with labelled statements.

A Prop structure has one named proposition on each field line. Its proof assigns
each field a named theorem. Keep the label, paper lines and description in each
Markdown row. The generator reconstructs the other columns from the Lean files.
"""

from dataclasses import dataclass, field
import hashlib
import re

from check_inventory import ROOT, Declaration, lean_code

PAPER = "paper/paper.tex"
BEGIN = "<!-- field index: begin -->"
END = "<!-- field index: end -->"
HEADER = "| Paper | paper.tex | Lean statement | Proof | Description |"
RULE = "|---|---|---|---|---|"
NO_LINES = "Facts without a passage in the paper"
SECTIONS = {"section": 1, "subsection": 2, "subsubsection": 3}
ROW_KINDS = {"part", "equation", "figure", *SECTIONS}  # and the theorem-like environments
ABBREVIATIONS = {"Theorem": ("Thm.",), "Lemma": ("Lem.",), "Proposition": ("Prop.",), "Remark": ("Rem.",),
                 "Example": ("Ex.",), "Equation": ("Eq.", "Eqs."), "Figure": ("Fig.",), "Section": ("Sec.", "Secs.")}


def fail(message):
    raise SystemExit(message)


# The paper.

@dataclass
class Label:
    name: str
    kind: str          # the cleveref type: section, lemma, equation, figure, part, ...
    number: str        # as LaTeX prints it: 6.1.1, 4.1, 9, a
    start: int
    end: int
    title: str = ""    # Lemma, Theorem, ... for a theorem-like environment
    parent: str = ""   # for a list item: the label of the statement that contains the list


@dataclass
class Paper:
    lines: list
    labels: dict
    headings: list                                   # (line, level, number or None, label or "")
    extents: dict = field(default_factory=dict)      # statement label -> lines of its restatements and proofs
    sha256: str = ""

    def printed(self, name):
        """The number of a label as the index prints it, such as Lemma 4.1, Lemma 2.1(a), Equation (9) or
        Section 6.1; None for a label that the index cannot name."""
        label = self.labels[name]
        if label.kind == "part":
            parent = self.printed(label.parent) if label.parent in self.labels else None
            return f"{parent}({label.number})" if parent else None
        if label.kind == "equation":
            return f"Equation ({label.number})"
        if label.kind == "figure":
            return f"Figure {label.number}"
        if label.kind in SECTIONS:
            return f"Section {label.number}"
        return f"{label.title} {label.number}" if label.title else None

    def section_span(self, name):
        """The lines of a section: from its heading to the line before the next heading of the same or a higher level."""
        label = self.labels[name]
        level = SECTIONS[label.kind]
        end = len(self.lines)
        for line, other, _, _ in self.headings:
            if line > label.start and other <= level:
                end = line - 1
                break
        return label.start, end

    def section_at(self, line):
        """The innermost labelled section or subsection (not subsubsection) that contains a line, as a
        heading tuple: the subsection if it has a label, otherwise its section; None outside them."""
        chain = []
        for heading in self.headings:
            if heading[0] > line:
                break
            if heading[1] <= 2:
                chain = [h for h in chain if h[1] < heading[1]] + [heading]
        if not chain or chain[0][2] is None:
            return None
        labelled = [h for h in chain if h[3] and h[2] is not None]
        return labelled[-1] if labelled else None


def line_at(text, pos):
    return text.count("\n", 0, pos) + 1


def theorem_counters(preamble):
    """The theorem-like environments: name -> (title, counter, counter whose step resets it), aliases resolved."""
    aliases = dict(re.findall(r"\\newaliascnt\s*\{([^{}]+)\}\s*\{([^{}]+)\}", preamble))
    found = {}
    for m in re.finditer(r"\\newtheorem\s*\{([^{}]+)\}\s*(?:\[([^\]]+)\]\s*)?\{([^{}]*)\}\s*(?:\[([^\]]+)\])?", preamble):
        name, shared, title, within = m.groups()
        found[name] = (title, shared or name, within)
    resets = {name: within for name, (_, _, within) in found.items() if within}
    environments = {}
    for name, (title, counter, _) in found.items():
        visited = set()
        while counter in aliases:
            if counter in visited:
                fail(f"{PAPER}: cycle in the aliases of {name}")
            visited.add(counter)
            counter = aliases[counter]
        environments[name] = (title, counter, resets.get(counter))
    return environments


def item_style(option, where):
    """The style of the counter of an enumerate list, from its optional argument as the enumerate package reads it."""
    token = re.search(r"[aAiI1]", option or "1")
    if option and not token:
        fail(f"{where}: unsupported enumerate label {option!r}")
    return token[0]


def roman(value):
    digits = ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"),
              (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"))
    text = ""
    for amount, letters in digits:
        while value >= amount:
            text, value = text + letters, value - amount
    return text


def item_number(value, style):
    if style == "1":
        return str(value)
    if style in "aA":
        letters = ""
        while value:
            value, rest = divmod(value - 1, 26)
            letters = chr(ord("a") + rest) + letters
        return letters if style == "a" else letters.upper()
    return roman(value) if style == "i" else roman(value).upper()


TOKEN = re.compile(
    r"\\(?P<heading>section|subsection|subsubsection)(?P<star>\*?)\s*[\[{]"
    r"|\\begin\s*\{(?P<begin>[^{}]+)\}(?:\s*\[(?P<option>[^\]]*)\])?(?:\s*\{(?P<argument>[^{}]*)\})?"
    r"|\\end\s*\{(?P<end>[^{}]+)\}"
    r"|\\label\s*(?:\[(?P<kind>[^\]]*)\])?\s*\{(?P<label>[^{}]+)\}"
    r"|\\refstepcounter\s*\{(?P<counter>[^{}]+)\}"
    r"|\\(?P<command>caption|item|appendix|numberwithin|counterwithin|setcounter|addtocounter|tag|nonumber|notag)\b"
    r"(?P<bracket>\s*\[)?")
# Environments and commands whose numbering or content the scan does not follow.
UNSUPPORTED = {"align", "gather", "multline", "eqnarray", "flalign", "alignat", "table", "subequations",
               "verbatim", "comment", "lstlisting", "minted"}
UNSUPPORTED_COMMANDS = {"appendix", "numberwithin", "counterwithin", "setcounter", "addtocounter", "tag", "nonumber",
                        "notag"}


def read_paper():
    """Labels, printed numbers and lines of paper/paper.tex. The scan follows the LaTeX rules that the paper
    uses: theorem-like environments share counters as declared in the preamble, equations and figures are
    numbered through the document, an item of an enumerate list is numbered in the style of the list's optional
    argument (\\item[...] steps no counter), and a label refers to the innermost environment that has stepped a
    counter, as LaTeX's \\@currentlabel does."""
    raw_bytes = (ROOT / PAPER).read_bytes()
    raw = raw_bytes.decode("utf-8")
    lines = raw.splitlines()
    # Remove comments but keep every line break; escaped characters, \% among them, stay as they are.
    tex = re.sub(r"\\.|%[^\n]*", lambda m: "" if m[0].startswith("%") else m[0], raw)
    if re.search(r"\\iffalse\b", tex):
        fail(f"{PAPER}: unsupported \\iffalse")
    document = re.search(r"\\begin\s*\{document\}", tex)
    finish = re.search(r"\\end\s*\{document\}", tex)
    if not document or not finish:
        fail(f"{PAPER}: missing begin{{document}} or end{{document}}")
    environments = theorem_counters(tex[:document.start()])
    counters = {"section": 0, "subsection": 0, "subsubsection": 0, "equation": 0, "figure": 0}
    labels, headings, extents = {}, [], {}
    # Frames of open environments: [name, first line, current target, data]. A target is the
    # (kind, number, first line, title) of the counter that the environment stepped last.
    frames = [["document", 1, None, {}]]
    pending = None   # the label of the last statement, or "restated:" and a label, whose proof may follow
    proof = None     # [pending, first line] of the proof being read

    def close_item(frame, line):
        """Set the last line of the labels of the current item of a list, whose next item starts at `line`."""
        for name in frame[3].get("item_labels", []):
            labels[name].end = max(labels[name].start, line - 1)
        frame[3]["item_labels"] = []

    for m in TOKEN.finditer(tex, document.end(), finish.start()):
        line = line_at(tex, m.start())
        where = f"{PAPER}:{line}"
        if m["heading"]:
            level = SECTIONS[m["heading"]]
            pending = None
            if m["star"]:
                headings.append((line, level, None, ""))
                continue
            names = list(SECTIONS)
            counters[names[level - 1]] += 1
            for deeper in names[level:]:
                counters[deeper] = 0
            for _, counter, within in environments.values():
                if within == "section" and level == 1:
                    counters[counter] = 0
            number = ".".join(str(counters[n]) for n in names[:level])
            headings.append((line, level, number, ""))
            frames[0][2] = (m["heading"], number, line, "")
        elif m["begin"]:
            name = m["begin"]
            frame = [name, line, None, {}]
            if name in UNSUPPORTED:
                fail(f"{where}: unsupported environment {name}")
            if name in environments:
                title, counter, within = environments[name]
                counters[counter] = counters.get(counter, 0) + 1
                for _, inner, reset in environments.values():
                    if reset == counter:
                        counters[inner] = 0
                if within == "section":
                    number = f"{counters['section']}.{counters[counter]}"
                elif within:
                    fail(f"{where}: unsupported counter reset of {name} by {within}")
                else:
                    number = str(counters[counter])
                frame[2] = (name, number, line, title)
                pending = None
            elif name == "equation":
                counters["equation"] += 1
                frame[2] = ("equation", str(counters["equation"]), line, "")
            elif name == "enumerate":
                frame[3].update(style=item_style(m["option"], where), count=0,
                                nested=any(f[0] == "enumerate" for f in frames))
            elif name == "restated":
                frame[3]["restates"] = m["argument"]
            elif name == "proof" and pending and proof is None:
                proof = [pending, line]
            frames.append(frame)
        elif m["end"]:
            name = m["end"]
            if len(frames) == 1 or frames[-1][0] != name:
                fail(f"{where}: end of {name} does not close {frames[-1][0]}")
            frame = frames.pop()
            if name == "enumerate":
                close_item(frame, line + 1)
            for label in frame[3].get("labels", []):
                labels[label].end = line
            if name in environments:
                own = frame[3].get("labels", [])
                for part in frame[3].get("parts", []):
                    labels[part].parent = own[0] if own else ""
                pending = own[0] if own else None
            elif name == "restated":
                target = frame[3]["restates"]
                extents.setdefault(target, []).append((frame[1], line))
                pending = f"restated:{target}"
            elif name == "proof" and proof and not any(f[0] == "proof" for f in frames):
                target = proof[0].removeprefix("restated:")
                extents.setdefault(target, []).append((proof[1], line))
                proof = pending = None
        elif m["label"]:
            name = m["label"]
            if name in labels:
                fail(f"{where}: duplicate label {name}")
            depth = next((k for k in range(len(frames) - 1, -1, -1) if frames[k][2]), None)
            if depth is None:
                fail(f"{where}: label {name} refers to no counter")
            frame = frames[depth]
            kind, number, start, title = frame[2]
            if frame[0] == "enumerate":
                if frame[3]["nested"]:
                    fail(f"{where}: label {name} in a nested list is not supported")
                kind = m["kind"] or "enumi"
                frame[3].setdefault("item_labels", []).append(name)
                outer = next((f for f in reversed(frames[:depth]) if f[0] in environments), None)
                if outer is not None:
                    outer[3].setdefault("parts", []).append(name)
            elif m["kind"]:
                inside_list = any(f[0] == "enumerate" for f in frames)
                fail(f"{where}: label {name} " + ("follows an \\item[...] before any numbered item of its list, "
                                                  "which is not supported" if inside_list else
                                                  "has an optional argument outside a list"))
            labels[name] = Label(name, kind, number, start, start, title)
            if frame[0] not in ("document", "enumerate"):
                frame[3].setdefault("labels", []).append(name)
            if frame[0] == "document" and kind in SECTIONS:
                headings[-1] = headings[-1][:3] + (name,)
        elif m["counter"]:
            counter = m["counter"]
            counters[counter] = counters.get(counter, 0) + 1
            frames[-1][2] = (counter, str(counters[counter]), line, "")
        else:
            command = m["command"]
            if command in UNSUPPORTED_COMMANDS:
                fail(f"{where}: unsupported command \\{command}")
            if command == "caption":
                figure = next((f for f in reversed(frames) if f[0] == "figure"), None)
                if figure is None:
                    fail(f"{where}: caption outside a figure")
                # A label after the caption refers to the figure; its lines are those of the environment.
                counters["figure"] += 1
                figure[2] = ("figure", str(counters["figure"]), figure[1], "")
            elif command == "item" and frames[-1][0] == "enumerate":
                frame = frames[-1]
                close_item(frame, line)
                if not m["bracket"]:
                    frame[3]["count"] += 1
                    frame[2] = ("enumi", item_number(frame[3]["count"], frame[3]["style"]), line, "")
    if len(frames) != 1:
        fail(f"{PAPER}: unclosed environment {frames[-1][0]} from line {frames[-1][1]}")
    return Paper(lines, labels, headings, extents, hashlib.sha256(raw_bytes).hexdigest())



@dataclass(frozen=True)
class Field:
    structure: str
    name: str
    statement: Declaration
    proof: Declaration


def body_lines(code, header, file, pattern):
    """The (line number, groups) of the lines of a declaration body: the lines after `header` up to the next line
    that starts with a token. Blank lines are skipped; any other line must match `pattern`."""
    m = re.search(rf"^{header}[ \t]*\n", code, re.M)
    if not m:
        fail(f"{file}: missing `{header}`")
    entries = []
    for i, line in enumerate(code[m.end():].split("\n"), line_at(code, m.end())):
        if line[:1].strip():
            break
        if not line.strip():
            continue
        parsed = re.fullmatch(pattern, line.strip())
        if not parsed:
            fail(f"{file}:{i}: cannot read {line.strip()!r} in `{header}`")
        entries.append((i, parsed.groups()))
    return entries


def read_fields(declared_names, groups, prefix):
    """The fields of the listed structures, each with its proposition and the theorem that proves it."""
    fields = []
    for file, structure, theorem in groups:
        code = lean_code(ROOT / file)
        if not all(re.fullmatch(r"[\w']+", x) for x in (structure, theorem)):
            fail(f"{file}: invalid structure or theorem name")
        types = body_lines(code, rf"structure {structure} : Prop where", file, r"(\w+)\s*:\s*([\w.']+)")
        terms = body_lines(code, rf"theorem {theorem} : {structure} where", file, r"(\w+)\s*:=\s*([\w.']+)")
        declared, assigned = dict(g for _, g in types), dict(g for _, g in terms)
        if not types or len(declared) != len(types) or len(assigned) != len(terms) or set(declared) != set(assigned):
            fail(f"{file}: the fields of {theorem} are not those of {structure}")
        for line, (name, _) in types:
            where = f"{file}:{line}: field {name}"
            statement, proof = (declared_names.get(n) or declared_names.get(prefix + n)
                                for n in (declared[name], assigned[name]))
            if not statement or not proof:
                fail(f"{where}: unknown proposition or proof")
            if statement.kind not in ("def", "abbrev") or not statement.doc:
                fail(f"{statement.file}:{statement.line}: {statement.name} is not a definition with a docstring")
            if proof.kind not in ("theorem", "lemma"):
                fail(f"{proof.file}:{proof.line}: {proof.name} is not a theorem")
            fields.append(Field(structure, name, statement, proof))
    names = [f.statement.name for f in fields]
    if len(set(names)) != len(names):
        fail("Two fields have the same proposition")
    return fields



@dataclass
class Row:
    label: str
    ranges: list
    description: str
    where: str


def cells(line, where):
    parts = re.split(r"(?<!\\)\|", line)
    if len(parts) != 7 or parts[0].strip() or parts[-1].strip():
        fail(f"{where}: a row needs exactly five cells; write | inside a cell as \\|")
    return [p.strip() for p in parts[1:-1]]


def read_ranges(cell, paper, where):
    if cell == "—":
        return []
    ranges = []
    for item in cell.split(", "):
        m = re.fullmatch(r"\[(\d+)(?:-(\d+))?\]\(paper/paper\.tex#L\d+(?:-L\d+)?\)", item)
        if not m:
            fail(f"{where}: malformed line link {item!r}")
        a, b = int(m[1]), int(m[2] or m[1])
        if (m[2] and a >= b) or not 1 <= a <= b <= len(paper.lines):
            fail(f"{where}: invalid lines {item!r}")
        if (a, b) in ranges:
            fail(f"{where}: lines {item!r} appear twice")
        ranges.append((a, b))
    return ranges



def read_rows(text, paper, prefix):
    rows = {}
    for i, line in enumerate(text.splitlines(), 1):
        where = f"field index, line {i}"
        if not line.strip() or line.startswith("### ") or line in (HEADER, RULE):
            continue
        label, ranges, statement, _, description = cells(line, where)
        key = re.fullmatch(r".+ \(`([^`]+)`\)", label)
        name = re.fullmatch(r"\[`([^`]+)`\]\([^)]+\)", statement)
        if not key or not name or not description:
            fail(f"{where}: malformed field row")
        full = prefix + name[1]
        if full in rows:
            fail(f"{where}: duplicate field {full}")
        rows[full] = Row(key[1], read_ranges(ranges, paper, where), description, where)
    return rows


# Numbers in a docstring that are not lines of paper.tex: function numbers of the program, possibly in a list, a range
# or with the function that a call reaches, and lines of Lean files.
NOT_LINES = re.compile(r"(?i:\bfunctions?)\s+\d+(?:\s*(?:,|[-–]|,?\s*(?:and|or|to))\s*\d+)*"
                       r"(?:\s+calls\s+(?:(?i:function)\s+)?\d+)?"
                       r"|\b(?:[A-Z]\w*\.lean)(?::|\s+)\d+|\bline\s+\d+\s+of\s+\S+\.lean")
CITED_LINES = re.compile(r"(?<![\w.])(\d{3,4})(?:\s*[-–]\s*(\d{3,4}))?(?!\d)")


def inside(span, outer):
    return outer[0] <= span[0] and span[1] <= outer[1]


def overlaps(a, b):
    return a[0] <= b[1] and b[0] <= a[1]


def lines_text(a, b):
    return str(a) if a == b else f"{a}-{b}"


def label_spans(paper, name):
    """The lines of a label: its section; or its statement, then its restatements and proofs; or a list item, such as a
    part or a step; or the lines of an equation or a figure."""
    label = paper.labels[name]
    if label.kind in SECTIONS:
        return [paper.section_span(name)]
    return [(label.start, label.end)] + (paper.extents.get(name, []) if label.title else [])


def latex_names(doc, paper):
    """The labels of paper.tex whose LaTeX names a docstring contains."""
    return [name for name in paper.labels if re.search(rf"(?<![\w:-]){re.escape(name)}(?![\w-])", doc)]


def doc_spans(doc, paper):
    """The lines that a docstring cites: its numbers of three or four digits and ranges of them (apart from
    function numbers and lines of Lean files), and the lines of the labels whose LaTeX names it contains."""
    text = NOT_LINES.sub(" ", doc)
    spans = [(int(a), int(b or a)) for a, b in CITED_LINES.findall(text)]
    for name in latex_names(doc, paper):
        spans += label_spans(paper, name)
    return spans


def forms(paper, name):
    """The ways in which a docstring may write the printed number of a label that is not a part, such as Lemma 4.4,
    Lem. 4.4 or Eq. (6)."""
    printed = paper.printed(name) if paper.labels[name].kind != "part" else None
    if printed is None:
        return []
    word, _, number = printed.partition(" ")
    return [printed] + [f"{short} {number}" for short in ABBREVIATIONS.get(word, ())]


PART = r"\(([a-z0-9]{1,4})\)"
PART_WORD = r"(?i:part|outcome|property|item|case)"


def mention(paper, name):
    """A pattern for a mention of a label: its LaTeX name or one of its printed forms."""
    alternatives = [rf"(?<![\w:-]){re.escape(name)}(?![\w-])"]
    alternatives += [rf"(?<!\w){re.escape(form)}(?!\d)(?!\.\d)" for form in forms(paper, name)]
    return "(?:" + "|".join(alternatives) + ")"


def part_mentions(doc, paper, name):
    """The mentions of a part of the statement `name`, as (span, part): Lemma 2.1(a), Lemma 2.1 (a) (lem:parts),
    Lemma 2.1, part (a), Lemma 2.1 (lem:parts), part (a), lem:parts, outcome (a) and part (a) of Lemma 2.1.
    The words part, outcome, property, item and case are read alike."""
    statement = mention(paper, name)
    pattern = (rf"{PART_WORD}\s*{PART}\s+of\s+{statement}"
               rf"|{statement}(?:\s*{PART}(?:\s*\([^()]*\))?|(?:\s*\([^()]*\))?\s*,?\s*{PART_WORD}\s*{PART})")
    return [(m.span(), m[1] or m[2] or m[3]) for m in re.finditer(pattern, doc)]


def names_label(doc, paper, name):
    """Whether a docstring names a label, by its LaTeX name or by its printed number. A part is named by its LaTeX
    name or by a mention of the part of its statement; a mention of a labelled part does not name the statement."""
    label = paper.labels[name]
    if label.kind == "part":
        if name in latex_names(doc, paper):
            return True
        return label.parent in paper.labels and any(part == label.number
                                                    for _, part in part_mentions(doc, paper, label.parent))
    if not forms(paper, name) and name not in latex_names(doc, paper):
        return False
    labelled = {l.number for l in paper.labels.values() if l.kind == "part" and l.parent == name}
    text = doc
    for (a, b), part in part_mentions(doc, paper, name):
        if part in labelled:
            text = text[:a] + " " * (b - a) + text[b:]
    return re.search(mention(paper, name), text) is not None


# A reference to a numbered statement, equation, figure or section, singular or plural, such as Lemmas 4.4 and 4.5,
# equation (4), Sect. 5 or Lemma~4.4.
STATEMENT_WORD = re.compile(r"(?i:\b(?:theorem|lemma|proposition|remark|example|equation|figure|section|thm|lem|prop|"
                            r"rem|ex|eq|fig|sec|sect)s?\b\.?)[\s~]*\(?\d+(?:\.\d+)*\)?")


def check_row(full, row, field_, paper, unlocated):
    where = f"{row.where}: {full}"
    label = paper.labels.get(row.label)
    if label is None:
        fail(f"{where}: unknown label {row.label}")
    if (label.kind not in ROW_KINDS and not label.title) or paper.printed(row.label) is None:
        fail(f"{where}: label {row.label} is not a statement, a part of a labelled statement, an equation, a "
             "figure or a section")
    doc = field_.statement.doc
    source = f"{field_.statement.file}:{field_.statement.line}"
    cited = doc_spans(doc, paper)
    if not row.ranges:
        if unlocated.get(full) != row.label:
            fail(f"{where}: the settings do not allow this row without lines")
        named = [n for n in paper.labels if names_label(doc, paper, n)]
        numbers = [a if not b else f"{a}-{b}" for a, b in CITED_LINES.findall(NOT_LINES.sub(" ", doc))]
        words = [m[0] for m in STATEMENT_WORD.finditer(doc)]
        if numbers or named or words:
            causes = ([f"cites the lines {', '.join(numbers)}"] if numbers else []) \
                + ([f"names {', '.join(named)}"] if named else []) + ([f"refers to {', '.join(words)}"] if words else [])
            fail(f"{where}: the row cites no lines, but its docstring ({source}) {'; '.join(causes)}")
        return
    for a, b in row.ranges:
        missing = [n for n in range(a, b + 1) if not any(c[0] <= n <= c[1] for c in cited)]
        if missing:
            fail(f"{where}: line {missing[0]} of the cited lines {lines_text(a, b)} is cited by the docstring ({source}) "
                 "neither as a number nor through the lines of a label whose LaTeX name is written there")
    if label.kind == "part":
        outside = [span for span in row.ranges if not inside(span, (label.start, label.end))]
        if outside:
            fail(f"{where}: the cited lines {lines_text(*outside[0])} lie outside the lines {lines_text(label.start, label.end)} "
                 f"of the item of the part {row.label}")
    if names_label(doc, paper, row.label):
        return
    if label.kind == "part":
        siblings = [n for n, l in paper.labels.items()
                    if l.kind == "part" and l.parent == label.parent and n != row.label and names_label(doc, paper, n)]
        if siblings:
            fail(f"{where}: the docstring ({source}) names the part {siblings[0]}, not {row.label}")
    if label.kind not in SECTIONS:
        own = label_spans(paper, row.label)
        inner = [n for n, l in paper.labels.items() if n != row.label and l.kind not in SECTIONS
                 and any(inside((l.start, l.end), span) for span in own) and names_label(doc, paper, n)]
        if inner:
            spans = label_spans(paper, inner[0])
            fits = overlaps if paper.labels[inner[0]].kind in ("equation", "figure") else inside
            advice = (f"use {inner[0]}" if all(any(fits(span, own) for own in spans) for span in row.ranges)
                      else f"name {row.label} in the docstring")
            fail(f"{where}: the docstring ({source}) names {inner[0]}, which lies in {row.label}, but not {row.label} "
                 f"itself; {advice}")
    # A displayed equation or a figure is often cited with the sentence that introduces it.
    meets = overlaps if label.kind in ("equation", "figure") else inside
    if not any(meets(span, own) for span in row.ranges for own in label_spans(paper, row.label)):
        fail(f"{where}: the docstring ({source}) does not name {row.label}, and no cited range "
             f"{'meets' if meets is overlaps else 'lies inside'} it")
    for other, outer in paper.labels.items():
        if other != row.label and outer.kind not in SECTIONS and inside((label.start, label.end), (outer.start, outer.end)) \
                and names_label(doc, paper, other):
            fail(f"{where}: the docstring ({source}) names {other}, which contains {row.label}, but not "
                 f"{row.label} itself")



def link(decl, text):
    return f"[{text}]({decl.file}#L{decl.line})"


def check_links(content, declarations):
    """Check source links in both documents, including hand-written descriptions."""
    at = {(d.file, d.line): d.name for d in declarations.values()}
    sizes = {}
    links = re.compile(r"\[([^\]\n]+)\]\(([\w./-]+\.(?:lean|tex))#([^)]*)\)")
    for file, text in [("README.md", (ROOT / "README.md").read_text(encoding="utf-8")),
                       ("CORRESPONDENCE.md", content)]:
        for match in links.finditer(text):
            shown, path, anchor = match.groups()
            where = f"{file}: {match[0]}"
            if path not in sizes:
                target = ROOT / path
                if not target.is_file() or not target.resolve().is_relative_to(ROOT):
                    fail(f"{where} does not name a source file")
                sizes[path] = len(target.read_text(encoding="utf-8").splitlines())
            lines = re.fullmatch(r"L(\d+)(?:-L(\d+))?", anchor)
            if not lines or not 1 <= int(lines[1]) <= int(lines[2] or lines[1]) <= sizes[path]:
                fail(f"{where} has an invalid line anchor")
            name = shown.strip(chr(96))
            if path.endswith(".lean") and re.fullmatch(r"[\w.']+", name) and not name.endswith(".lean"):
                full = at.get((path, int(lines[1])), "")
                if not ("." + full).endswith("." + name):
                    fail(f"{where} points to {full or 'no public declaration'}")


def update(content, declarations, groups, prefix, unlocated, digest, labels):
    """Update only the tables between the two field markers."""
    if content.count(BEGIN) != 1 or content.count(END) != 1 or content.index(BEGIN) > content.index(END):
        fail("CORRESPONDENCE.md: expected one pair of markers around the field index")
    paper = read_paper()
    if digest != paper.sha256:
        fail(f"{PAPER} changed. Review the field references and the printed labels before updating FIELD_SHA256.")
    expected = {key: (l.kind, l.number) for key, l in paper.labels.items()}
    if expected != labels:
        fail("FIELD_LABELS differs from the kinds and numbers in the paper")
    before, _, rest = content.partition(BEGIN)
    body, _, after = rest.partition(END)
    rows = read_rows(body, paper, prefix)
    fields = read_fields(declarations, groups, prefix)
    names = {f.statement.name for f in fields}
    if names != rows.keys():
        fail(f"Field index: missing {sorted(names - rows.keys())}, extra {sorted(rows.keys() - names)}")
    if set(unlocated) != {name for name, row in rows.items() if not row.ranges}:
        fail("The rows without lines must be exactly FIELD_UNLOCATED")
    for f in fields:
        check_row(f.statement.name, rows[f.statement.name], f, paper, unlocated)
    output = []
    order = sorted(fields, key=lambda f: (rows[f.statement.name].ranges[0][0]
                                         if rows[f.statement.name].ranges else len(paper.lines) + 1,
                                         f.statement.name))
    current, titles = None, []
    for f in order:
        row = rows[f.statement.name]
        if row.ranges:
            heading = paper.section_at(row.ranges[0][0])
            if heading is None:
                fail(f"{row.where}: line {row.ranges[0][0]} is not in a numbered section with a label")
            title = f"Section {heading[2]} (`{heading[3]}`)"
        else:
            title = NO_LINES
        if title != current:
            if title in titles:
                fail(f"{row.where}: the rows of {title} are split by rows of another section; label the "
                     "subsection that separates them")
            if current is not None:
                output.append("")
            output += [f"### {title}", "", HEADER, RULE]
            current = title
            titles.append(title)
        lines = ", ".join(f"[{a}](paper/paper.tex#L{a})" if a == b else f"[{a}-{b}](paper/paper.tex#L{a}-L{b})"
                          for a, b in row.ranges) or "—"
        statement = link(f.statement, f"`{f.statement.name.removeprefix(prefix)}`")
        proof = link(f.proof, f"`{f.proof.name.removeprefix(prefix)}`")
        description = row.description
        output.append(f"| {paper.printed(row.label)} (`{row.label}`) | {lines} | {statement} | {proof} | "
                      f"{description} |")
    return before + BEGIN + "\n\n" + "\n".join(output) + "\n\n" + END + after
