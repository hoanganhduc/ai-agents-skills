# SPDX-License-Identifier: GPL-3.0-or-later
"""The /lean/ part of a companion site: positions of the paper's marked passages.

Each passage between `% lax begin <Lean name>` and `% lax end` gets a region on
the printed page. A copy of the paper's TeX source has each marker replaced by
`\\CompanionMark` (assets/companionpos.sty), which records a zero-size position
with zref; the copy and an unmarked copy are compiled with the same
compile_tree function, and the two must give the same page images and words. The
positions are read from the .aux file and fitted to the words that pdftotext
finds between them.

Three rules apply to markers in the copy:
- an end marker followed by a blank line moves after the blank line, so it ends
  the paragraph instead of adding an empty line after a display (Lax moves such
  markers the same way);
- a passage marked inside a float (table or figure) becomes the whole float;
- markers inside display mathematics, verbatim text, or a box outside a float
  (tabular, adjustbox, minipage, pictures) are refused: a position recorded
  there is wrong, or the marker breaks the build.

The view, the marker syntax and the passage-boundary rule follow the design of
the Lax archive's paper view (https://laxarchive.org), restated from its
specification; no code, styles or text of Lax are used.
"""

from __future__ import annotations

import hashlib
import html
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
POSITION_PACKAGE = HERE / "assets" / "companionpos.sty"
MARKER = re.compile(r"^\s*%\s*lax (?:begin (?P<name>[A-Za-z_][\w.']*)|end)\s*$")
TOKEN = re.compile(r"\\\\|\\\[|\\\]|\\(begin|end)\s*\{([^{}]*)\}")
FLOATS = frozenset({"table", "table*", "figure", "figure*"})
BOXES = frozenset({"tabular", "tabular*", "tabularx", "array", "adjustbox", "minipage", "tikzpicture", "picture"})
DISPLAYS = frozenset({
    "equation", "equation*", "align", "align*", "gather", "gather*", "multline", "multline*",
    "flalign", "flalign*", "alignat", "alignat*", "eqnarray", "eqnarray*", "displaymath",
})
VERBATIM = frozenset({"verbatim", "verbatim*", "Verbatim", "lstlisting", "minted", "comment"})
LABEL = re.compile(r"^\\zref@newlabel\{companion:(?P<n>\d+):(?P<side>[be]):(?P<mode>[vhm])\}\{(?P<props>.*)\}\s*$", re.M)
BLOCK = re.compile(r"^\\zref@newlabel\{companion-(float|notes):(\d+):([be])\}\{(.*)\}\s*$", re.M)
PROPERTY = re.compile(r"\\(\w+)\{(-?\d+)\}")
GEOMETRY = re.compile(r"\\CompanionGeometry" + r"\{(-?[\d.]+)pt\}" * 7 + r"\{([01])\}\{([01])\}")
SP_PER_BP = 65536 * 72.27 / 72  # TeX's scaled points in one PDF point
PT_PER_BP = 72.27 / 72
# Estimate baselines from Poppler word boxes. Matching is between baselines,
# never between a baseline and the full height of a box on a neighbouring row.
ASCENT, DESCENT, TOLERANCE = 0.8, 0.25, 2.5
MARGIN = 0.7


@dataclass
class Mark:
    number: int
    name: str
    file: str
    begin_line: int
    end_line: int
    placement: str = "here"  # here, after-blank-line (end moved) or float (the whole float)
    begin: dict = field(default_factory=dict)
    end: dict = field(default_factory=dict)
    regions: list = field(default_factory=list)
    words: str = ""


def code_part(line: str) -> str:
    """The line without its comment: everything before the first % not escaped by a backslash."""
    backslashes = 0
    for index, char in enumerate(line):
        if char == "%" and backslashes % 2 == 0:
            return line[:index]
        backslashes = backslashes + 1 if char == "\\" else 0
    return line


def _after_placement(lines: list[str], index: int, column: int) -> tuple[int, int]:
    """Where a mark can go after \\begin{<float>}: past its optional [placement] argument."""
    rest = code_part(lines[index])[column:]
    stripped = rest.lstrip()
    if stripped.startswith("[") and "]" in stripped:
        return index, column + len(rest) - len(stripped) + stripped.index("]") + 1
    if not stripped and index + 1 < len(lines):
        following = code_part(lines[index + 1])
        lead = following.lstrip()
        if lead.startswith("[") and "]" in lead:
            return index + 1, len(following) - len(lead) + lead.index("]") + 1
    return index, column


def scan_environments(lines: list[str]) -> tuple[list[tuple[list[str], int | None, bool]], dict[int, dict]]:
    """For each line, the environments open at its start, the innermost float and whether a
    \\[ display is open; and for each float, where a mark can go at its start and end."""
    stack: list[tuple[str, int | None]] = []
    open_at = []
    floats: dict[int, dict] = {}
    display = False
    for index, line in enumerate(lines):
        float_id = next((entry[1] for entry in reversed(stack) if entry[1] is not None), None)
        open_at.append(([entry[0] for entry in stack], float_id, display))
        for match in TOKEN.finditer(code_part(line)):
            token = match.group(0)
            if token == "\\[":
                display = True
            elif token == "\\]":
                display = False
            elif match.group(1) == "begin":
                name = match.group(2).strip()
                if name == "document":
                    stack.clear()
                new_float = None
                if name in FLOATS:
                    new_float = len(floats)
                    floats[new_float] = {"begin": _after_placement(lines, index, match.end()), "end": None}
                stack.append((name, new_float))
            elif match.group(1) == "end":
                name = match.group(2).strip()
                depth = next((i for i in range(len(stack) - 1, -1, -1) if stack[i][0] == name), None)
                if depth is not None:
                    closed = stack[depth][1]
                    del stack[depth:]
                    if closed is not None:
                        floats[closed]["end"] = (index, match.start())
    return open_at, floats


def _blank_after_ends(lines: list[str], index: int) -> int | None:
    """The blank line that follows the end marker at ``index`` and any end markers right after
    it, or None. The empty string after a file's last newline is no blank line."""
    following = index + 1
    while following < len(lines) and (match := MARKER.match(lines[following])) and not match.group("name"):
        following += 1
    if following < len(lines) - 1 and not lines[following].strip():
        return following
    return None


def mark_source(text: str, file: str, start: int) -> tuple[str, list[Mark]]:
    """Replace the markers of ``text`` by \\CompanionMark calls, following the rules above.

    Marks are numbered from ``start`` in line order, and an end closes the innermost
    open mark. Line numbers in the marks are those of ``text``. Raises ValueError for
    an unbalanced marker or one in a place where no position can be recorded.
    """
    lines = text.split("\n")
    open_at, floats = scan_environments(lines)
    output = list(lines)
    inserts: dict[int, list[tuple[int, int, str]]] = {}
    after: dict[int, list[str]] = {}
    marks: list[Mark] = []
    stack: list[tuple[Mark, int | None]] = []
    for index, line in enumerate(lines):
        match = MARKER.match(line)
        if not match:
            continue
        where = f"{file}:{index + 1}"
        environments, float_id, display = open_at[index]
        blocked = next((name for name in environments if name in DISPLAYS or name in VERBATIM), None)
        if display or blocked:
            raise ValueError(f"{where}: a marker inside {blocked or 'display mathematics'} is not supported")
        box = next((name for name in environments if name in BOXES), None)
        if box and float_id is None:
            raise ValueError(f"{where}: a marker inside {box} outside a float is not supported; "
                             f"put the markers around the {box}")
        output[index] = "%"
        if match.group("name"):
            mark = Mark(start + len(marks), match.group("name"), file, index + 1, 0)
            marks.append(mark)
            stack.append((mark, float_id))
            call = f"\\CompanionMark{{b}}{{{mark.number}}}"
            if float_id is None:
                output[index] = call + "%"
            else:
                mark.placement = "float"
                row, column = floats[float_id]["begin"]
                inserts.setdefault(row, []).append((column, len(marks), call))
            continue
        if not stack:
            raise ValueError(f"{where}: lax end without lax begin")
        mark, begin_float = stack.pop()
        mark.end_line = index + 1
        if begin_float != float_id:
            raise ValueError(f"{where}: the passage {mark.name} from line {mark.begin_line} begins and ends "
                             "in different floats, or in a float and outside it")
        call = f"\\CompanionMark{{e}}{{{mark.number}}}"
        if float_id is not None:
            if floats[float_id]["end"] is None:
                raise ValueError(f"{where}: the float around this marker has no end in this file")
            row, column = floats[float_id]["end"]
            inserts.setdefault(row, []).append((column, len(marks) + len(inserts.get(row, [])), call))
        elif _blank_after_ends(lines, index) is not None:
            # The end markers that close nested passages together all move past the blank line.
            mark.placement = "after-blank-line"
            after.setdefault(_blank_after_ends(lines, index), []).append(call + "%")
        else:
            output[index] = call + "%"
    if stack:
        mark = stack[-1][0]
        raise ValueError(f"{file}:{mark.begin_line}: lax begin {mark.name} is never closed")
    for row, items in inserts.items():
        text_row = output[row]
        # Right to left, so earlier columns stay valid; at one column the first mark comes first.
        for column, _, call in sorted(items, key=lambda item: (item[0], item[1]), reverse=True):
            text_row = text_row[:column] + call + text_row[column:]
        output[row] = text_row
    result = []
    for index, row in enumerate(output):
        result.append(row)
        result.extend(after.get(index, []))
    return "\n".join(result), marks


def copy_paper(paper: Path, target: Path, *, marked: bool, root: str) -> list[Mark]:
    """Copy ``paper`` to ``target``; with ``marked``, mark the .tex files (the root file first,
    then the others by path) and load the position package at the top of the root file."""
    shutil.copytree(paper, target, symlinks=False)
    marks: list[Mark] = []
    if not marked:
        return marks
    paths = sorted(target.rglob("*.tex"), key=lambda p: (p.relative_to(target).as_posix() != root,
                                                         p.relative_to(target).as_posix()))
    for path in paths:
        relative = path.relative_to(target).as_posix()
        text, found = mark_source(path.read_text(encoding="utf-8"), relative, len(marks) + 1)
        if relative == root:
            text = "\\RequirePackage{companionpos}\n" + text
        path.write_text(text, encoding="utf-8")
        marks.extend(found)
    shutil.copyfile(POSITION_PACKAGE, target / POSITION_PACKAGE.name)
    return marks


def read_positions(aux: str, marks: list[Mark]) -> dict:
    """Fill each mark's begin and end from the .aux text and return the page geometry.

    A point is its page, x and y in PDF points (origin at the bottom left), the TeX
    mode (v, h or m) and the value of the page counter on that page.
    """
    geometry = GEOMETRY.search(aux)
    if geometry is None:
        raise ValueError("the .aux file has no \\CompanionGeometry line: the position package was not loaded")
    width, height, odd, even, text_width, top, text_height = (float(value) / PT_PER_BP
                                                               for value in geometry.groups()[:7])
    if geometry.group(9) == "1":
        raise ValueError("two-column layouts are not supported yet")
    by_number = {mark.number: mark for mark in marks}
    for match in LABEL.finditer(aux):
        mark = by_number.get(int(match.group("n")))
        if mark is None:
            continue
        props = dict(PROPERTY.findall(match.group("props")))
        point = {
            "page": int(props["abspage"]),
            "x": round(int(props["posx"]) / SP_PER_BP, 3),
            "y": round(int(props["posy"]) / SP_PER_BP, 3),
            "mode": match.group("mode"),
            "page_value": int(props.get("companionpage", "1")),
        }
        setattr(mark, "begin" if match.group("side") == "b" else "end", point)
    # Store vertical limits in PDF points measured from the bottom. Floats
    # are often printed on a different page from their source environment.
    blocks = {}
    starts = {}
    for kind, number, side, props in BLOCK.findall(aux):
        values = dict(PROPERTY.findall(props))
        page = int(values["abspage"])
        y = int(values["posy"]) / SP_PER_BP
        if kind == "notes":
            blocks.setdefault(page, []).append((0, y))
        elif side == "b":
            starts[page, number] = y
        elif (page, number) in starts:
            blocks.setdefault(page, []).append((y, starts.pop((page, number))))
        else:
            raise ValueError(f"unmatched float end on page {page}")
    if starts:
        raise ValueError("incomplete float positions")
    return {"blocks": blocks, "page_width": round(width, 3), "page_height": round(height, 3), "odd_left": round(odd, 3),
            "even_left": round(even, 3), "text_width": round(text_width, 3), "text_top": round(top, 3),
            "text_height": round(text_height, 3), "twoside": geometry.group(8) == "1"}


def page_words(bbox_html: str) -> dict[int, list[tuple[float, float, float, float, str]]]:
    """pdftotext -bbox output: per page, the words in reading order as (x_min, y_min, x_max,
    y_max, text), origin at the top left."""
    return page_layout(bbox_html)[1]


def page_layout(bbox_html: str) -> tuple[list[list[float]], dict[int, list]]:
    """pdftotext -bbox output: the size of each page in points, and per page its words."""
    sizes: list[list[float]] = []
    pages: dict[int, list] = {}
    for match in re.finditer(r'<page width="([\d.]+)" height="([\d.]+)">|<word xMin="([\d.]+)" '
                             r'yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">([^<]*)</word>', bbox_html):
        if match.group(1):
            sizes.append([float(match.group(1)), float(match.group(2))])
            pages[len(sizes)] = []
        else:
            pages[len(sizes)].append((*(float(match.group(i)) for i in range(3, 7)), html.unescape(match.group(7))))
    return sizes, pages


def _baseline(word) -> float:
    return word[3] - DESCENT * (word[3] - word[1]) / (ASCENT + DESCENT)


def text_edges(geometry: dict, page_value: int) -> tuple[float, float]:
    """Left and right edge of the text block on a page with this page-counter value."""
    even = geometry["twoside"] and page_value % 2 == 0
    left = geometry["even_left"] if even else geometry["odd_left"]
    return left, left + geometry["text_width"]


def _in_text_block(word, geometry: dict, left: float, right: float) -> bool:
    """Whether the word lies in the text block, so running heads, page numbers and margin
    notes never join a passage (Lax's paper view excludes them the same way)."""
    baseline = _baseline(word)
    centre = (word[0] + word[2]) / 2
    return (geometry["text_top"] - TOLERANCE <= baseline <= geometry["text_top"] + geometry["text_height"] + TOLERANCE
            and left - 2 * TOLERANCE <= centre <= right + 2 * TOLERANCE)


def _lines(words: list) -> list:
    """Assign each word to one text line, including subscripts and superscripts.

    Start with the most frequent baselines. A small raised digit must not start
    a new row when a regular line is within half a typical word height.
    """
    if not words:
        return []
    radius = median(w[3] - w[1] for w in words) * 0.45
    groups = {}
    for y, _ in Counter(round(_baseline(w)) for w in words).most_common():
        if all(abs(y - other) > radius for other in groups):
            groups[y] = []
    for word in words:
        y = _baseline(word)
        groups[min(groups, key=lambda a: abs(a - y))].append(word)
    lines = []
    for _, row in sorted(groups.items()):
        row.sort(key=lambda w: w[0])
        base = median(_baseline(w) for w in row)
        centre = median((w[1] + w[3]) / 2 for w in row)
        lines.append((base, centre, row))
    return lines


def _separator(above: tuple, below: tuple) -> float:
    """Keep the cut between rows clear of raised and lowered word centres."""
    cut = (above[1] + below[1]) / 2
    last = max((w[1] + w[3]) / 2 for w in above[2])
    first = min((w[1] + w[3]) / 2 for w in below[2])
    if last < first and not last + MARGIN <= cut <= first - MARGIN:
        return (last + first) / 2
    return cut


def _cut(point: dict, height: float, base: float) -> float:
    """Horizontal cut on this line. All words on earlier lines precede the
    marker and all words on later lines follow it."""
    delta = base - (height - point["y"])
    if point["mode"] != "v" and abs(delta) <= TOLERANCE:
        return point["x"]
    return -float("inf") if delta > TOLERANCE else float("inf")


def fit_regions(mark: Mark, geometry: dict, words: dict[int, list], page_heights: list[float]) -> None:
    """Fit each printed line separately, in PDF points from the bottom left."""
    first, last = mark.begin["page"], mark.end["page"]
    texts = []
    for page in range(first, last + 1):
        height = page_heights[page - 1]
        left, right = text_edges(geometry, mark.begin["page_value"] + page - first)
        blocks = geometry.get("blocks", {}).get(page, [])
        floating = mark.placement == "float"
        body = [w for w in words.get(page, []) if _in_text_block(w, geometry, left, right)
                and (floating or not any(lo <= height - _baseline(w) <= hi for lo, hi in blocks))]
        lines = _lines(body)
        rects = []
        for i, (base, _, row) in enumerate(lines):
            start = _cut(mark.begin, height, base) if page == first else -float("inf")
            end = _cut(mark.end, height, base) if page == last else float("inf")
            inside = [w for w in row if start < (w[0] + w[2]) / 2 <= end]
            if not inside:
                continue
            texts.extend(w[4] for w in inside)
            x0 = min(w[0] for w in inside) - MARGIN
            x1 = max(w[2] for w in inside) + MARGIN
            top = min(w[1] for w in inside) - MARGIN
            bottom = max(w[3] for w in inside) + MARGIN
            # Adjacent marks share a single cut. Round edges before taking
            # differences, so even sub-pixel rounding cannot invert a band.
            if i:
                top = max(top, _separator(lines[i - 1], lines[i]))
            if i + 1 < len(lines):
                bottom = min(bottom, _separator(lines[i], lines[i + 1]))
            x0, x1 = round(max(x0, start), 2), round(min(x1, end), 2)
            y0, y1 = round(height - bottom, 2), round(height - top, 2)
            rects.append([x0, y0, round(x1 - x0, 2), round(y1 - y0, 2)])
        if rects:
            if floating:
                # A marker inside a float stands for the entire illustration.
                rects = [[left, mark.end["y"], round(right - left, 2), round(mark.begin["y"] - mark.end["y"], 2)]]
            if any(w <= 0 or h <= 0 for _, _, w, h in rects):
                raise ValueError(f"{mark.name}, page {page}: empty or inverted passage rectangle")
            mark.regions.append({"page": page, "rects": rects})
    mark.words = " ".join(texts)


def check_regions(marks: list[Mark], words: dict[int, list], heights: list[float]) -> None:
    """Two separate source passages cannot claim the same printed word.
    Nested marks and multiple declarations inside a single float are intentional."""
    owners = {}
    for mark in marks:
        for region in mark.regions:
            page = region["page"]
            for index, (x0, y0, x1, y1, text) in enumerate(words[page]):
                x, y = (x0 + x1) / 2, heights[page - 1] - (y0 + y1) / 2
                if not any(a <= x < a + w and b <= y < b + h for a, b, w, h in region["rects"]):
                    continue
                key = (mark.file, page, index)
                for other in owners.get(key, []):
                    if mark.placement == other.placement == "float":
                        continue
                    if mark.begin_line > other.end_line or other.begin_line > mark.end_line:
                        raise ValueError(f"page {page}: {text!r} belongs to separate passages "
                                         f"{other.name} and {mark.name}")
                owners.setdefault(key, []).append(mark)


def page_digests(pdf: Path, workdir: Path, prefix: str, words: dict[int, list]) -> list[str]:
    """sha256 of each page's raster at 50 dpi and of its words with their boxes, to compare two builds."""
    subprocess.run(["pdftoppm", "-r", "50", "-png", str(pdf), str(workdir / prefix)], check=True,
                   capture_output=True, timeout=600)
    images = sorted(workdir.glob(f"{prefix}-*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))
    return [hashlib.sha256(image.read_bytes() + repr(words.get(number, [])).encode()).hexdigest()
            for number, image in enumerate(images, start=1)]


def _layout(pdf: Path) -> tuple[list[list[float]], dict[int, list]]:
    out = subprocess.run(["pdftotext", "-bbox", str(pdf), "-"], check=True, capture_output=True, timeout=600)
    return page_layout(out.stdout.decode("utf-8", "replace"))


def differing_pages(first: Path, second: Path, work: Path) -> list[int]:
    """Pages whose image at 50 dpi or whose words differ between two PDFs; an extra page counts. The page images
    go to a new folder in ``work``, so that no image of an earlier comparison is read."""
    work = Path(tempfile.mkdtemp(prefix="compare-", dir=work))
    digests = []
    for index, pdf in enumerate((first, second)):
        prefix = f"compare{index}"
        digests.append(page_digests(pdf, work, prefix, _layout(pdf)[1]))
    differing = [i + 1 for i, (a, b) in enumerate(zip(*digests)) if a != b]
    if len(digests[0]) != len(digests[1]):
        differing.append(min(len(digests[0]), len(digests[1])) + 1)
    return differing


def compile_problems(warnings: list[str]) -> tuple[list[str], list[str]]:
    """The warnings of compile_tree that stop a build, and those that only say how it went.

    A build stops when LaTeX did not converge, when a bibliography or index tool is missing or failed, or when
    the bibliography is missing. A bibliography taken from a shipped .bbl because the .bib is absent, and
    BibTeX's status 1, which means warnings only, do not stop it.
    """
    fatal, notes = [], []
    for warning in warnings:
        if "comes from the shipped" in warning or re.match(r"BibTeX exited with status 1(?::|$)", warning):
            notes.append(warning)
        else:
            fatal.append(warning)
    return fatal, notes


def unplaced_marks(positions: dict) -> list[str]:
    """The marked passages that fit no words of the printed page, so that no region could be drawn; they are
    reported, never guessed."""
    return [f"{m['name']} ({m['file']}, lines {m['begin_line']}-{m['end_line']})"
            for m in positions["marks"] if not m["regions"]]


def mark_positions(paper: Path, root: str, work: Path, compile_tree) -> dict:
    """Compile the paper with and without marks and return the positions of its marked passages.

    ``compile_tree`` is the LaTeX compiler. The result
    holds the geometry, the marks with their regions and words, and the pages
    whose image or words differ between the two builds (it must be empty).
    """
    marked_dir, plain_dir = work / "marked", work / "plain"
    marks = copy_paper(paper, marked_dir, marked=True, root=root)
    copy_paper(paper, plain_dir, marked=False, root=root)
    pdfs, notes = {}, []
    for name, directory in (("marked", marked_dir), ("plain", plain_dir)):
        result = compile_tree(str(directory), root)
        if result.returncode != 0 or not result.pdf_path:
            raise ValueError(f"the {name} build failed: {result.latex_output[-1500:]}")
        fatal, said = compile_problems(result.warnings)
        if fatal:
            raise ValueError(f"the {name} build: {'; '.join(fatal)}")
        notes += [w for w in said if w not in notes]
        pdfs[name] = Path(result.pdf_path)
    geometry = read_positions((marked_dir / (root[:-4] + ".aux")).read_text(encoding="utf-8", errors="replace"), marks)
    missing = [mark.number for mark in marks if not mark.begin or not mark.end]
    if missing:
        raise ValueError(f"no position was recorded for marks {missing[:5]}")
    layouts = {name: _layout(pdf) for name, pdf in pdfs.items()}
    words = {name: layout[1] for name, layout in layouts.items()}
    heights = [size[1] for size in layouts["marked"][0]]
    for mark in marks:
        fit_regions(mark, geometry, words["marked"], heights)
    check_regions(marks, words["marked"], heights)
    marked_pages = page_digests(pdfs["marked"], work, "marked", words["marked"])
    plain_pages = page_digests(pdfs["plain"], work, "plain", words["plain"])
    differing = [i + 1 for i, (a, b) in enumerate(zip(marked_pages, plain_pages)) if a != b]
    if len(marked_pages) != len(plain_pages):
        differing.append(max(len(marked_pages), len(plain_pages)))
    return {
        "geometry": geometry,
        "pages": len(marked_pages),
        "page_sizes": layouts["plain"][0],
        "differing_pages": differing,
        "pdf": str(pdfs["plain"]),
        "marks": [mark.__dict__ for mark in marks],
        "compile_notes": notes,
    }
