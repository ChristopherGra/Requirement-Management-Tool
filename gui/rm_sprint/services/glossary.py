"""Glossary import: acronym -> definition, from CSV, Excel or LaTeX.

Every parser returns the same plain {acronym: definition} mapping, so the
router does not care which format it was handed. Acronyms are stored as they
appear; only all-caps keys are kept, because that is what the requirements
table can recognise in prose.
"""
import csv
import re
from io import BytesIO, StringIO

from sqlalchemy.orm import Session

from ..models import Glossary, Project

# Header labels that mean "this row names the columns, it is not data".
_HEADER_WORDS = {"acronym", "abbreviation", "abbr", "short", "term", "key"}


def _decode(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("latin-1")


def _is_acronym(value: str) -> bool:
    """All-caps token: letters, digits and hyphens, with at least one letter.

    Guards the imports against picking up prose or numbering as acronyms —
    "1.2" or "Note" are not acronyms, "GNC", "AIT-2" and "R2D2" are.
    """
    return (
        len(value) >= 2
        and value == value.upper()
        and any(c.isalpha() for c in value)
        and all(c.isalnum() or c == "-" for c in value)
    )


def _accept(acronyms: dict[str, str], acronym: str, definition: str) -> None:
    acronym, definition = acronym.strip(), definition.strip()
    if acronym and definition and _is_acronym(acronym):
        acronyms.setdefault(acronym, definition)


def parse_csv_glossary(content: bytes) -> dict[str, str]:
    """Parse a CSV/TSV glossary: first column acronym, second definition.

    Delimiter is sniffed rather than assumed — RM writes semicolon-separated
    files while exported spreadsheets are usually comma-separated, and both
    turn up here. Parsed with the csv module so that a definition containing
    the delimiter ("Assembly, Integration and Verification") survives quoting.
    """
    text = _decode(content)
    if not text.strip():
        return {}

    sample = "\n".join(text.splitlines()[:20])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel  # single-column or otherwise unsniffable

    acronyms: dict[str, str] = {}
    for row in csv.reader(StringIO(text), dialect):
        if len(row) < 2:
            continue
        first = row[0].strip()
        if not first or first.startswith("#"):
            continue
        if first.lower() in _HEADER_WORDS:  # header row
            continue
        _accept(acronyms, first, row[1])
    return acronyms


def parse_excel_glossary(content: bytes) -> dict[str, str]:
    """Parse an Excel glossary: first two columns of the first sheet."""
    try:
        import openpyxl
    except ImportError:
        raise RuntimeError("openpyxl is not installed; cannot read Excel glossaries")

    workbook = openpyxl.load_workbook(BytesIO(content), read_only=True, data_only=True)
    sheet = workbook.active

    acronyms: dict[str, str] = {}
    for row in sheet.iter_rows(values_only=True):
        if not row or len(row) < 2 or row[0] is None or row[1] is None:
            continue
        first = str(row[0]).strip()
        if first.lower() in _HEADER_WORDS:
            continue
        _accept(acronyms, first, str(row[1]))
    return acronyms


def _read_group(text: str, index: int) -> tuple[str, int]:
    """Read the balanced {...} group starting at `index`.

    Returns its contents and the position after the closing brace. A glossary
    description routinely nests groups (`... is a \\gls{RISC} instruction
    set ...`), so matching up to the first '}' would silently truncate the
    entry mid-sentence — brace depth has to be counted.
    """
    if index >= len(text) or text[index] != "{":
        return "", index
    depth, start = 0, index
    while index < len(text):
        char = text[index]
        if char == "\\":  # skip an escaped character, e.g. \{ or \&
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : index], index + 1
        index += 1
    return text[start + 1 :], len(text)  # unbalanced: take the rest


def _skip_optional(text: str, index: int) -> int:
    """Step over a `[...]` optional argument if one is present."""
    if index < len(text) and text[index] == "[":
        end = text.find("]", index)
        if end != -1:
            return end + 1
    return index


_TEX_UNWRAP = re.compile(r"\\(?:gls(?:pl)?|acrshort|acrlong|text(?:it|bf|rm|tt)|emph|mbox)\{([^{}]*)\}")
_TEX_ESCAPE = re.compile(r"\\([&%$#_{}])")


def _detex(value: str) -> str:
    """Reduce a LaTeX fragment to the plain text a tooltip should show."""
    previous = None
    while previous != value:  # nested \textit{\gls{X}} needs repeat passes
        previous = value
        value = _TEX_UNWRAP.sub(r"\1", value)
    value = _TEX_ESCAPE.sub(r"\1", value)
    value = value.replace("``", '"').replace("''", '"').replace("~", " ")
    value = re.sub(r"\\[a-zA-Z]+\s*", "", value)  # drop remaining bare commands
    return re.sub(r"\s+", " ", value).strip()


def parse_latex_glossary(content: bytes) -> dict[str, str]:
    r"""Parse a glossaries-package .tex file.

    Handles `\newacronym[opts]{key}{short}{long}` and `\newglossaryentry{key}{
    name={...}, description={...}}`. If neither appears, falls back to plain
    `ACRONYM = definition` lines so that a hand-kept text list still imports.
    """
    text = _decode(content)
    acronyms: dict[str, str] = {}

    for match in re.finditer(r"\\newacronym\b", text):
        index = _skip_optional(text, match.end())
        key, index = _read_group(text, index)
        _short, index = _read_group(text, index)
        long_form, index = _read_group(text, index)
        _accept(acronyms, key, _detex(long_form))

    for match in re.finditer(r"\\newglossaryentry\b", text):
        key, index = _read_group(text, match.end())
        body, _ = _read_group(text, index)
        field = re.search(r"\bdescription\s*=\s*", body)
        if not field:
            continue
        start = field.end()
        if start < len(body) and body[start] == "{":
            description, _ = _read_group(body, start)
        else:  # unbraced value, runs to the next field
            description = body[start:].split(",")[0]
        _accept(acronyms, key, _detex(description))

    if acronyms:
        return acronyms

    # Fallback for plain lists — only consulted when the file carries no
    # glossaries markup at all, so it cannot pollute a real .tex parse.
    for line in text.splitlines():
        line = line.lstrip("% \t")
        match = re.match(r"^([A-Z][A-Z0-9-]*)\s*[=:\t]\s*(.+)$", line)
        if match:
            _accept(acronyms, match.group(1), _detex(match.group(2)))
    return acronyms


def parse_glossary(filename: str, content: bytes) -> dict[str, str]:
    """Pick a parser from the file extension, defaulting to CSV."""
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if extension in ("xlsx", "xlsm", "xls"):
        return parse_excel_glossary(content)
    if extension in ("tex", "latex"):
        return parse_latex_glossary(content)
    return parse_csv_glossary(content)


def import_glossary(
    db: Session, project: Project, acronyms: dict[str, str], replace: bool = True
) -> int:
    """Write acronyms into the project glossary, returning the number stored."""
    existing = {
        entry.acronym: entry
        for entry in db.query(Glossary).filter_by(project_id=project.id).all()
    }

    if replace:
        for entry in existing.values():
            db.delete(entry)
        db.flush()
        existing = {}

    stored = 0
    for acronym, definition in acronyms.items():
        entry = existing.get(acronym)
        if entry is None:
            db.add(Glossary(project_id=project.id, acronym=acronym, definition=definition))
        else:
            entry.definition = definition
        stored += 1

    db.commit()
    return stored
