"""PDF requirement extraction: page rendering, table and keyword-line readout schemes.

RM's own PDFProcessor (processors/pdf_processor.py) only recognizes one exact
layout — lines starting "ID :" through "Compliance Comment :", with hardcoded field
labels and a blind "skip the first 120 characters" header guess — which matches none
of the real source documents it was tested on (genuine multi-page
tables with a repeating header row and a running page header/footer). This module
replaces it natively rather than patching RM's own source, per rm_bridge.py's existing
convention of overriding RM's behavior from RM_SPRINT's side.

Header/footer trim and page exclusion are expressed once — a per-page clip rect and an
included-page list — and reused identically by both schemes and by the live preview, so
a setting means the same thing wherever it is read.
"""
import re
from pathlib import Path

import fitz

# Generalizes RM's hardcoded PDF_KEYWORDS (utils/constants.py) into a starting
# point the user can edit — label text, delimiter and start/end markers are all
# settings now, not literals baked into the scanner. Validated against the real
# document this scheme was built for (a multi-page TRS table): a
# label's own line is normally short, and any further unlabeled lines are its
# multi-line continuation — except "Object Type :", whose own value is a
# one-word category ("Requirement" / "Info") immediately followed by the
# requirement's actual free-text description with no label of its own. A
# target written as "A>B" keeps that distinction: the line's own value goes to
# A, its continuation goes to B instead of back onto A.
DEFAULT_KEYWORD_FIELDS = {
    "ID": "RequirementID",
    "Object Type": "Type>Definition",
    "Source": "ParentID",
    "Verification Method": "Verification",
    "Compliance": "Compliance",
    "Subsystem Allocation": "Responsibility",
    "Justification & Comments": "Notes",
    "Compliance Comment": "ComplianceNotes",
}
DEFAULT_START_LABEL = "ID"
DEFAULT_END_LABEL = "Compliance Comment"
DEFAULT_DELIMITER = ":"


def page_count(path) -> int:
    with fitz.open(str(path)) as doc:
        return doc.page_count


def render_page_png(path, page_index: int, dpi: int = 110) -> bytes:
    with fitz.open(str(path)) as doc:
        page = doc[page_index]
        pix = page.get_pixmap(dpi=dpi)
        return pix.tobytes("png")


def page_size(path, page_index: int = 0):
    """(width_pt, height_pt) of one page — assumes a uniform page size across
    the document, true of every source PDF sampled so far."""
    with fitz.open(str(path)) as doc:
        r = doc[page_index].rect
        return r.width, r.height


def _included_pages(doc, settings: dict) -> list:
    excluded = set(settings.get("excluded_pages") or [])
    return [i for i in range(doc.page_count) if i not in excluded]


def _clip_rect(page, header_pt: float, footer_pt: float) -> fitz.Rect:
    r = page.rect
    return fitz.Rect(r.x0, r.y0 + header_pt, r.x1, r.y1 - footer_pt)


def _normalize_header(cells) -> list:
    return [" ".join(str(c or "").split()) for c in cells]


def _join_wrapped(text: str) -> str:
    """Join a cell's wrapped lines back into one value.

    A narrow ID column wraps "R-ABC-0012" as "R-ABC-\\n0012" — collapsing that
    to a plain space ("R-ABC- 0012") reads as *two* identifiers once run_import
    splits RequirementID/ParentID cells on whitespace (RM's one-cell-several-ids
    convention), silently losing the prefix from every requirement key. A line
    ending in a hyphen is a wrapped continuation, not a word boundary, so it
    joins with nothing; everything else joins with a space, same as normal text
    wrap.
    """
    lines = str(text or "").split("\n")
    joined = lines[0] if lines else ""
    for line in lines[1:]:
        joined += line if joined.endswith("-") else " " + line
    return " ".join(joined.split())


def extract_table(path, settings: dict):
    """Table scheme: PyMuPDF's own table detector, clipped to exclude the header/footer band.

    A later page's table is only appended when its header row matches the first
    table's exactly (after whitespace normalization) — DOORS exports reprint the same
    header on every section break, but a genuinely different table shape (an appendix,
    a differently-columned aside) is kept out rather than silently forced into the
    first table's columns.
    """
    header_pt = float(settings.get("header_pt", 0) or 0)
    footer_pt = float(settings.get("footer_pt", 0) or 0)
    table_index = int(settings.get("table_index", 0) or 0)

    columns: list = []
    rows: list = []
    with fitz.open(str(path)) as doc:
        for i in _included_pages(doc, settings):
            page = doc[i]
            clip = _clip_rect(page, header_pt, footer_pt)
            tables = page.find_tables(clip=clip).tables
            if not tables or table_index >= len(tables):
                continue
            data = tables[table_index].extract()
            if not data:
                continue
            header, *body = data
            header = _normalize_header(header)
            if not columns:
                columns = header
            elif header != columns:
                continue
            for raw in body:
                rows.append({col: _join_wrapped(val) for col, val in zip(columns, raw)})
    return columns, rows


def extract_keyword_line(path, settings: dict):
    """Keyword-line scheme: a labeled field starts on a line and continues until the
    next recognized label or the end-of-block marker.

    Generalizes RM's hardcoded scanner: which label starts a block, which ends it, the
    label/value delimiter, and the label -> target-column map are all settings.
    """
    header_pt = float(settings.get("header_pt", 0) or 0)
    footer_pt = float(settings.get("footer_pt", 0) or 0)
    start_label = settings.get("start_label") or DEFAULT_START_LABEL
    end_label = settings.get("end_label") or DEFAULT_END_LABEL
    delimiter = settings.get("delimiter") or DEFAULT_DELIMITER
    fields = settings.get("fields") or DEFAULT_KEYWORD_FIELDS
    # A document that packs several values onto one unlabeled line — an ID,
    # status and verification code separated by "/" rather than each on its
    # own "label :" line (the SpaceWire spec) — has no
    # literal label a block can start on. start_pattern is a regex with named
    # groups for that case: a matching line starts a block and its groups are
    # read straight into their (identically-named) target columns, and
    # body_field is where the free text that follows — again with no label of
    # its own — accumulates. Leaving start_pattern unset keeps the normal
    # start_label/end_label/fields behaviour unchanged.
    start_pattern = settings.get("start_pattern") or ""
    body_field = settings.get("body_field") or ""
    start_re = re.compile(start_pattern) if start_pattern else None
    # Without an end_label, a regex-started block has nothing marking where its
    # content actually ends — it runs until the next start_pattern match, which
    # on the SpaceWire spec means ~1 in 4 blocks absorb the next section's
    # heading ("4.4" on its own line, then "Printed Circuit Board (PCB)
    # Tracks") whenever a subsection boundary falls right after a requirement.
    # stop_pattern names lines that are never real block content — matching one
    # ends the block there, discarding whatever the crude next-match boundary
    # would otherwise have swept in after it.
    stop_pattern = settings.get("stop_pattern") or ""
    stop_re = re.compile(stop_pattern) if stop_pattern else None

    # "Target" is the usual case: the label's own value, and any further
    # unlabeled lines continue that same value. "Target>Continuation" is for a
    # label like "Object Type :" whose own value is short and immediately
    # followed by free text that belongs in a different field entirely.
    targets = {label: spec.split(">", 1) if ">" in spec else (spec, spec) for label, spec in fields.items()}
    columns = list(dict.fromkeys(t for pair in targets.values() for t in pair))
    if start_re:
        columns = list(dict.fromkeys(columns + list(start_re.groupindex.keys())))
    if body_field and body_field not in columns:
        columns.append(body_field)

    def starts_label(line: str, label: str) -> bool:
        return line.startswith(label + delimiter) or line.startswith(label + " " + delimiter)

    lines: list = []
    with fitz.open(str(path)) as doc:
        for i in _included_pages(doc, settings):
            page = doc[i]
            clip = _clip_rect(page, header_pt, footer_pt)
            text = page.get_text(clip=clip)
            lines.extend(line.strip() for line in text.split("\n") if line.strip())

    blocks: list = []
    current: list = []
    if start_re:
        for line in lines:
            if start_re.match(line):
                if current:
                    blocks.append(current)
                current = [line]
            elif current:
                current.append(line)
        if current:
            blocks.append(current)
    else:
        recording = False
        for line in lines:
            if starts_label(line, start_label):
                recording = True
                current = [line]
            elif recording:
                current.append(line)
                if starts_label(line, end_label) or end_label in line:
                    blocks.append(current)
                    recording, current = False, []

    rows = []
    for block in blocks:
        values = {col: "" for col in columns}
        active = body_field or None
        remaining = block
        if start_re:
            m = start_re.match(block[0])
            if m:
                for name, val in m.groupdict().items():
                    values[name] = (val or "").strip()
                remaining = block[1:]
        for line in remaining:
            if stop_re and stop_re.match(line):
                break
            matched = None
            for label, (own_target, continue_target) in targets.items():
                if starts_label(line, label):
                    values[own_target] = line.split(delimiter, 1)[1].strip()
                    matched = continue_target
                    break
            if matched:
                active = matched
            elif active:
                sep = "" if values[active].endswith("-") else " "
                values[active] = (values[active] + sep + line).strip()
        rows.append(values)
    return columns, rows


def extract(path, settings: dict):
    scheme = (settings or {}).get("scheme", "table")
    if scheme == "keyword_line":
        return extract_keyword_line(path, settings or {})
    return extract_table(path, settings or {})


def parse_page_ranges(spec: str, page_count: int) -> list:
    """'1-24, 139' (1-based, as shown to the user) -> sorted 0-based page indices.

    Out-of-range numbers are dropped rather than raising — a range typed against
    the wrong page count (e.g. before a page was re-counted) should not crash the
    preview, just exclude nothing for that piece.
    """
    excluded = set()
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_s, end_s = part.split("-", 1)
        else:
            start_s = end_s = part
        try:
            start, end = int(start_s), int(end_s)
        except ValueError:
            continue
        for n in range(start, end + 1):
            if 1 <= n <= page_count:
                excluded.add(n - 1)
    return sorted(excluded)


def format_page_ranges(excluded_pages) -> str:
    """Inverse of parse_page_ranges, for redisplaying a saved setting."""
    pages = sorted(set(excluded_pages or []))
    if not pages:
        return ""
    parts = []
    start = prev = pages[0]
    for n in pages[1:]:
        if n == prev + 1:
            prev = n
            continue
        parts.append(f"{start + 1}-{prev + 1}" if prev != start else str(start + 1))
        start = prev = n
    parts.append(f"{start + 1}-{prev + 1}" if prev != start else str(start + 1))
    return ", ".join(parts)
