"""File import: inspect uploads, run RM processors, sync into the database.

Flow:
1. ``save_upload`` stores the uploaded file under data/uploads/<project code>/.
2. ``inspect_file`` reads sheet names + headers and applies RM's automatic
   column mapping so the web form only has to ask about unmapped columns.
3. ``run_import`` seeds RM's FileCache with the user's choices, runs the
   matching RM processor non-interactively, then syncs the normalized rows
   into the project database: new rows are created, existing rows are diffed
   field-by-field (recording ChangeRecords and bumping versions), and rows
   that disappeared from a re-imported document are marked deleted. So are
   rows the source itself marks deleted (see ``is_marked_deleted``), which
   are kept in the trace like every other deleted requirement.
"""
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from ..config import settings
from ..models import (
    RM_COLUMN_TO_ATTR,
    ChangeRecord,
    Document,
    Project,
    Requirement,
    RequirementLink,
    utcnow,
)
from ..rm_bridge import corrected_column_mapping, non_interactive, rm, source_text_kept
from .changes import record_change
from .render_profiles import CSVSIMPLE, RFC4180

# ParentID / RequirementID cells may hold several identifiers
ID_SPLIT_RE = re.compile(r"[\s,;]+")

# Compliance / Applicability values are single tokens by convention, but source
# documents deliver them with line breaks from wrapped spreadsheet cells. The
# vocabulary itself is left alone — a project using "Y"/"-"/"???" instead of
# C/PC/NC is not an error and aggregate_compliance concatenates it as-is (see
# CONTEXT.md) — only the characters that make the value unreadable are removed.
SHORT_VALUE_COLUMNS = ("Compliance", "Applicability", "SubSysApplicability")
# Of those, the ones whose special characters indicate a defect worth listing.
# SubSysApplicability is cleaned but not flagged: it holds a *list* of subsystem
# abbreviations ("PDU\nFCU\nHAR"), where a line break is the separator rather
# than damage, so flagging it would bury the real cases under the whole column.
FLAGGED_VALUE_COLUMNS = ("Compliance", "Applicability")
# Tab/newline/CR are deliberately absent here — they carry word separation, so
# they are collapsed into a space below rather than dropped.
_CONTROL_RE = re.compile("[\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f\\x7f-\\x9f\\u200b-\\u200f\\ufeff]")
_WHITESPACE_RUN_RE = re.compile(r"\s+")

# A source document withdraws a requirement by saying so in the row itself
# rather than removing it: "deleted" in the Notes cell of the DOORS workbooks
# (all 216 withdrawn OBC rows, 145 GNC ones), or a Definition reading
# "Deleted, moved to R-XYZ-0099" in the UVIE software csv files. Only a leading
# "deleted" counts — a note that merely mentions a deletion somewhere is prose.
DELETED_MARKER_COLUMNS = ("Notes", "Definition")
_DELETED_MARKER_RE = re.compile(r"^\s*deleted\b", re.IGNORECASE)


def is_marked_deleted(values: dict) -> bool:
    """Does the source row itself say this requirement is withdrawn?"""
    return any(_DELETED_MARKER_RE.match(values.get(col) or "") for col in DELETED_MARKER_COLUMNS)


def has_special_chars(value: str) -> bool:
    """Would ``clean_short_value`` change this value?"""
    return bool(value) and clean_short_value(value) != value


def clean_short_value(value: str) -> str:
    """Line breaks and tabs become a single space, runs of whitespace collapse,
    zero-width and control characters are dropped."""
    if not value:
        return value
    return _WHITESPACE_RUN_RE.sub(" ", _CONTROL_RE.sub("", value)).strip()


def _has_content(token: str) -> bool:
    """Tokens without any alphanumeric content ("-", "---") are table-separator
    artifacts from the source document, not identifiers."""
    return bool(re.search(r"[A-Za-z0-9]", token))


def split_ids(cell: str) -> list:
    return [token for token in ID_SPLIT_RE.split(cell or "") if token and _has_content(token)]


# A ParentID cell that says "Created" is not naming a parent: it states that
# the requirement originates in the document it sits in. There is nothing to
# trace up and nothing to review — see CONTEXT.md, "Origin Marker".
ORIGIN_MARKERS = {"created"}


def is_origin_marker(token: str) -> bool:
    return token.strip().lower() in ORIGIN_MARKERS


def has_origin_marker(cell: str) -> bool:
    return any(is_origin_marker(token) for token in split_ids(cell))


def looks_like_id(token: str) -> bool:
    """Does the token have the shape of a requirement identifier?

    ParentID cells hold more than references: review commentary ("GNC reqt,
    Figure of merit"), placeholders ("TBD") and truncated identifiers
    ("R-GNC-"). Splitting such a cell on whitespace turns
    every word into a bogus parent key, so only identifier-shaped tokens become
    trace edges: alphanumeric segments joined by -, _ or . that start alphabetic
    and end on a digit-bearing segment (R-GNC-00001, REQ-SYS-001, and the
    separator-less RGNC00002).
    """
    segments = re.split(r"[-_.]", token)
    if not all(segment.isalnum() for segment in segments):
        return False
    if not any(char.isdigit() for char in segments[-1]):
        return False
    return segments[0].isalpha() if len(segments) > 1 else segments[0][0].isalpha()


def _norm_id(token: str) -> str:
    """Canonical form for artifact-tolerant matching: line-wrapped source cells
    can lose their separators (a ParentID of R-GNC-00002 arriving as
    RGNC00002), so compare alphanumerics only, case-insensitively."""
    return re.sub(r"[^A-Za-z0-9]", "", token).upper()

EXCEL_EXTS = {".xlsx", ".xls", ".xlsm"}
CSV_EXTS = {".csv", ".csv_semicolon"}
# ``.csv_SEMICOLON`` is the file the UVIE LaTeX documents read through
# csvsimple (software_requirements.tex: \importRequirements{\dbReq}...), so it
# follows csvsimple's quoting rather than RFC 4180: a field holding the
# separator is wrapped in braces, and double quotes are ordinary text. Read the
# RFC 4180 way — which is all RM does — the braces end up in the stored values
# (213 UVIE definitions) and a row with a semicolon inside braces has too many
# fields and is dropped with only a pandas warning (5 rows in one real file).
CSVSIMPLE_EXTS = {".csv_semicolon"}


def _template_ids(template: str, header: list, rows: list) -> list:
    """RequirementIDs synthesized from raw columns, e.g. ``R-{Cat}-{N}/{Type}{Ver}``.

    Same substitution as RM's ExcelProcessor (placeholders matched to column
    names case-insensitively, unknown placeholders dropped), except that a blank
    cell contributes nothing: RM's version renders it as the text "nan", which
    turns a row without a Type into ``R-XYZ-1.0/nanR``.
    """
    parts = re.split(r"\{[^}]+\}", template)
    placeholders = re.findall(r"\{([^}]+)\}", template)
    index = {name.strip().lower(): i for i, name in enumerate(header)}
    ids = []
    for row in rows:
        out = parts[0]
        for i, name in enumerate(placeholders):
            col = index.get(name.strip().lower())
            out += (row[col].strip() if col is not None else "") + parts[i + 1]
        ids.append(out)
    return ids


def rm_readable(path: Path, id_template: str | None = None) -> tuple[Path, str | None]:
    """The file RM should read, and the id template it should still apply.

    RM reads every csv as RFC 4180, so a csvsimple file is rewritten once into
    an RFC 4180 sibling (``<name>.rfc4180.csv``, overwritten on each import) and
    RM reads that instead. The id template is applied during the rewrite, where
    blank cells can be handled, so RM gets none. Every other file is returned
    as it is.
    """
    if path.suffix.lower() not in CSVSIMPLE_EXTS:
        return path, id_template
    rows = CSVSIMPLE.read_rows(path.read_text(encoding="utf-8-sig"))
    if not rows:
        raise ValueError(f"{path.name} is empty")
    header, body = rows[0], rows[1:]
    for line_no, row in enumerate(body, start=2):
        if len(row) > len(header):
            # A separator outside any brace group: the row cannot be split
            # unambiguously, and guessing would shift every column after it.
            raise ValueError(
                f"{path.name} line {line_no}: {len(row)} fields, header has {len(header)}"
                " — a ';' outside braces?"
            )
        row.extend([""] * (len(header) - len(row)))
    if id_template:
        ids = _template_ids(id_template, header, body)
        lowered = [h.strip().lower() for h in header]
        if "requirementid" in lowered:
            col = lowered.index("requirementid")
            for row, req_id in zip(body, ids):
                row[col] = req_id
        else:
            header = header + ["RequirementID"]
            body = [row + [req_id] for row, req_id in zip(body, ids)]
    converted = path.with_name(path.name + ".rfc4180.csv")
    converted.write_text(RFC4180.render_rows([header] + body), encoding="utf-8")
    return converted, None


def detect_kind(path: Path) -> str:
    ext = Path(path).suffix.lower()
    if ext in EXCEL_EXTS:
        return "excel"
    if ext in CSV_EXTS:
        return "csv"
    if ext == ".pdf":
        return "pdf"
    raise ValueError(
        f"Unsupported file type: {ext} (use xlsx/xls/xlsm, csv/csv_SEMICOLON or pdf)"
    )


def _clean(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    text = str(value).strip()
    return "" if text.lower() == "nan" else text


def save_upload(project: Project, filename: str, content: bytes) -> Path:
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name)
    dest_dir = settings.upload_dir / project.code
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{utcnow():%Y%m%d_%H%M%S}_{safe_name}"
    dest.write_bytes(content)
    return dest


def validate_stored_path(raw_path: str) -> Path:
    """Only accept paths inside the upload directory (form round-trips them)."""
    path = Path(raw_path).resolve()
    upload_root = settings.upload_dir.resolve()
    if upload_root not in path.parents:
        raise ValueError("Invalid stored file path")
    if not path.is_file():
        raise ValueError("Stored upload no longer exists")
    return path


@dataclass
class Inspection:
    stored_path: str
    filename: str
    file_kind: str  # excel | csv | pdf
    sheet_names: list
    sheet_name: str | None
    columns: list  # standardized source headers
    auto_mapping: dict  # source -> target (RM automatic)
    unmapped: list  # source columns needing a user decision
    targets: list  # the 18 RM target columns
    collisions: list = field(default_factory=list)  # (target, [source columns]) — only one survives
    samples: dict = field(default_factory=dict)  # source column -> a few real values, PDF only


def _auto_target(lib, column: str) -> str:
    """The RM column a source column maps to, exact name first.

    RM's COLUMN_MAPPING sends "applicability" to *SubSysApplicability* and
    offers no route to Applicability at all, so a file carrying both columns —
    the real sheets do — loses one of them: the Y/N lands in the subsystem
    field and the subsystem abbreviations (OBC, PDU, "GNC/ASW") are dropped.
    An exact name match therefore wins over the alias table; the aliases still
    handle everything that isn't already named after its target.
    """
    exact = {c.lower(): c for c in lib.COLUMNS}
    normalized = column.strip().lower().replace(" ", "").replace("_", "")
    if normalized in exact:
        return exact[normalized]
    return lib.COLUMN_MAPPING.get(column, "")


def _mapping_collisions(mapping: dict) -> list:
    """Target columns that more than one source column maps to.

    Only one of them can survive the import, so this is reported rather than
    silently resolved — it is how the real subsystem data was lost.
    """
    by_target: dict[str, list] = {}
    for src, target in mapping.items():
        if target and target != "skip":
            by_target.setdefault(target, []).append(src)
    return [(target, sources) for target, sources in sorted(by_target.items()) if len(sources) > 1]


def inspect_file(path: Path, sheet_name: str | None = None) -> Inspection:
    import pandas as pd

    lib = rm()
    kind = detect_kind(path)

    if kind == "pdf":
        return Inspection(str(path), path.name, "pdf", [], None, [], {}, [], lib.COLUMNS)

    if kind == "excel":
        with pd.ExcelFile(path) as xls:
            sheets = [str(s) for s in xls.sheet_names]
            selected = sheet_name if sheet_name in sheets else sheets[0]
            df = pd.read_excel(xls, sheet_name=selected, nrows=0)
    else:  # csv — same read parameters RM's ExcelProcessor uses
        sheets, selected = [], None
        df = pd.read_csv(path, encoding="utf-8", quotechar='"', sep=";", engine="python", nrows=0)

    # mirror RM's _standardize_columns
    columns = [str(c).strip().lower().replace('"', "") for c in df.columns]
    auto_mapping, unmapped = {}, []
    for col in columns:
        target = _auto_target(lib, col)
        if target:
            auto_mapping[col] = target
        else:
            unmapped.append(col)

    return Inspection(
        stored_path=str(path),
        filename=path.name,
        file_kind=kind,
        sheet_names=sheets,
        sheet_name=selected,
        columns=columns,
        auto_mapping=auto_mapping,
        unmapped=unmapped,
        collisions=_mapping_collisions(auto_mapping),
        targets=lib.COLUMNS,
    )


def inspect_pdf(path: Path, pdf_settings: dict) -> Inspection:
    """Run the chosen extraction scheme and build an Inspection from its columns.

    Mirrors inspect_file's excel/csv path so a PDF, once its page range/crop/scheme
    are confirmed, reaches the same column-mapping screen the same way.
    """
    from .pdf_extract import extract as pdf_extract_rows

    lib = rm()
    columns, rows = pdf_extract_rows(path, pdf_settings)

    auto_mapping, unmapped = {}, []
    for col in columns:
        target = _auto_target(lib, col)
        if target:
            auto_mapping[col] = target
        else:
            unmapped.append(col)

    # A PDF's raw column "name" is really just whatever the table's cell
    # detector split off — see services/pdf_extract.py's _join_wrapped for one
    # way a header can come out cosmetically mangled ("n Justification") while
    # every actual value in the column is fine. The mapping screen can't ask
    # someone to trust a label like that, so it gets a few real values instead.
    samples = {}
    for col in columns:
        values = [row.get(col, "").strip() for row in rows]
        samples[col] = [v for v in values if v][:2]

    return Inspection(
        stored_path=str(path),
        filename=path.name,
        file_kind="pdf",
        sheet_names=[],
        sheet_name=None,
        columns=columns,
        auto_mapping=auto_mapping,
        unmapped=unmapped,
        collisions=_mapping_collisions(auto_mapping),
        samples=samples,
        targets=lib.COLUMNS,
    )


def _manually_edited_fields(db: Session, requirements: list) -> set:
    """(requirement id, RM column) pairs whose most recent change was made by hand.

    A field edited manually and then re-imported unchanged is not listed: the
    import's own ChangeRecord is the later one, so the field has already been
    handed back to the source document.
    """
    ids = [r.id for r in requirements]
    if not ids:
        return set()
    latest: dict[tuple, tuple] = {}
    records = (
        db.query(ChangeRecord)
        .filter(ChangeRecord.requirement_id.in_(ids))
        .order_by(ChangeRecord.changed_at, ChangeRecord.id)
    )
    for change in records:
        latest[(change.requirement_id, change.field)] = change.source
    return {key for key, source in latest.items() if source == "manual"}


@dataclass
class ImportSummary:
    total_rows: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    restored: int = 0
    skipped_no_id: int = 0
    conflicts: list = field(default_factory=list)  # keys already owned by another document
    duplicate_keys: list = field(default_factory=list)  # same key on several source rows
    links_resolved: int = 0
    links_external: int = 0
    links_origin: int = 0  # ParentID marked "Created" — originates in this document
    links_ignored: int = 0  # ParentID content that is not an identifier at all
    cleaned_values: list = field(default_factory=list)  # (req_key, column, raw) tidied on the way in
    overwritten_edits: list = field(default_factory=list)  # (req_key, column, manual, imported)
    applicability_forced: list = field(default_factory=list)  # req_keys whose Compliance became "-"
    links_same_level: int = 0  # parent references that resolve to a sibling, not an ancestor
    deleted_in_source: int = 0  # rows the file itself marks deleted (see is_marked_deleted)
    marked_deleted: list = field(default_factory=list)  # req_keys newly marked deleted by this import
    superseded: list = field(default_factory=list)  # labels of documents this import took over completely
    # Never populated while the verdict engine is archived (archive/verdict-engine/) —
    # left declared at their defaults so import_summary.html's guard on
    # `summary.findings` keeps working unchanged either way.
    findings: int = 0
    reasons: dict = field(default_factory=dict)


def run_import(
    db: Session,
    project: Project,
    document: Document,
    path: Path,
    *,
    sheet_name: str | None = None,
    column_mappings: dict | None = None,
    id_template: str | None = None,
    original_filename: str = "",
    pdf_settings: str | None = None,
) -> ImportSummary:
    kind = detect_kind(path)

    if kind == "pdf":
        # Native extraction (services/pdf_extract.py), not RM's PDFProcessor —
        # that scanner only recognizes one exact layout none of the real source
        # PDFs use. The chosen column mapping is applied by hand here since
        # nothing downstream of this (normalize_dataframe etc.) runs for PDFs.
        from .pdf_extract import extract as pdf_extract_rows

        lib = rm()
        settings_dict = json.loads(pdf_settings) if pdf_settings else {}
        columns, extracted = pdf_extract_rows(path, settings_dict)

        # Mirrors the non-pdf branch below: an explicit choice wins, otherwise
        # fall back to RM's alias table — import_mapping.html only emits a
        # src_cols/target_cols pair for columns the user actually had to
        # choose, so an auto-mapped column (shown as a read-only badge) has to
        # be re-derived here or it silently contributes nothing.
        chosen = column_mappings or {}
        mapping = {}
        for column in columns:
            target = chosen.get(column)
            if not target or target == "skip":
                target = _auto_target(lib, column)
            if target:
                mapping[column] = target

        rows = [
            {target: row.get(src, "") for src, target in mapping.items()}
            for row in extracted
        ]
        carried = set(mapping.values())
    else:
        lib = rm()
        rm_path, rm_template = rm_readable(path, id_template or None)
        cache = lib.FileCache(cache_dir=str(settings.rm_cache_dir))
        if column_mappings:
            cache.save_choices(str(rm_path), column_mappings=column_mappings)
        if sheet_name:
            cache.save_choices(str(rm_path), sheet_name=sheet_name)

        # Columns RM would auto-map through its own alias table are corrected
        # here: the cache only reaches columns RM considers unmapped, so an
        # exact-name match and the user's own choice both have to go in
        # through the aliases.
        overrides = {}
        for column in inspect_file(rm_path, sheet_name=sheet_name).columns:
            chosen = (column_mappings or {}).get(column)
            target = chosen if chosen and chosen != "skip" else _auto_target(lib, column)
            if target:
                overrides[column] = target

        with corrected_column_mapping(overrides), non_interactive(), source_text_kept():
            processor = lib.ExcelProcessor(cache)
            requirements = processor.extract_requirements(
                rm_path, sheet_name=sheet_name, id_template=rm_template
            )
            df = processor.requirements_to_dataframe(requirements)
            df = processor.normalize_dataframe(df)
        rows = df.to_dict(orient="records")
        carried = set(overrides.values())
    # The RM columns this file actually supplies. RM hands back all eighteen
    # whatever the file held, so a column the file never had arrives as blanks —
    # and writing those over an existing requirement would erase values that
    # came from somewhere else (the UVIE csv has no Applicability/Compliance,
    # so every re-import would wipe the verdicts recorded for it). A column the
    # file does not carry makes no claim about the requirement, and is left alone.
    carried.add("RequirementID")

    summary = ImportSummary(total_rows=len(rows))

    # Split multi-ID cells: "ID1 ID2" becomes two logical requirements (RM tracer behavior)
    incoming: dict[str, dict] = {}
    for row in rows:
        keys = split_ids(_clean(row.get("RequirementID")))
        if not keys:
            summary.skipped_no_id += 1
            continue
        for key in keys:
            # A key seen twice collapses into one requirement (last row wins).
            # Synthesized ids in particular can collide when the template's
            # columns are not unique per row, so report it instead of dropping
            # the row silently.
            if key in incoming and key not in summary.duplicate_keys:
                summary.duplicate_keys.append(key)
            incoming[key] = row

    existing_in_doc = {
        r.req_key: r
        for r in db.query(Requirement).filter_by(document_id=document.id).all()
    }
    existing_elsewhere = {
        r.req_key: r
        for r in db.query(Requirement)
        .filter(Requirement.project_id == project.id, Requirement.document_id != document.id)
        .all()
    }

    # Which fields were last written by hand: a re-import is about to overwrite
    # them from the file, and that loss should be reported rather than silent.
    # The change log is the provenance — no extra bookkeeping to keep in sync.
    manual_fields = _manually_edited_fields(db, list(existing_in_doc.values()))

    def incoming_values(req_key: str, row: dict, existing: Requirement | None) -> dict:
        """The row as it should be stored: cleaned, and with the cross-field
        rules already applied.

        Rules are applied here rather than to the saved Requirement afterwards
        so that a value the rule corrects is simply never written — which is
        what makes re-running an import a no-op instead of a fresh pair of
        change records on every run.

        For an existing requirement, columns the file does not carry keep their
        stored value (see ``carried`` above).
        """
        from .rules import applicable_compliance

        values = {}
        for col, attr in RM_COLUMN_TO_ATTR.items():
            if col == "RequirementID":
                continue
            if existing is not None and col not in carried:
                values[col] = getattr(existing, attr) or ""
                continue
            value = _clean(row.get(col))
            if col in SHORT_VALUE_COLUMNS:
                cleaned = clean_short_value(value)
                if cleaned != value:
                    summary.cleaned_values.append((req_key, col, value))
                value = cleaned
            values[col] = value

        # Only when the file says something about the pair: a stored pair the
        # file never touched is the Resolve view's business, not this import's.
        if existing is None or {"Applicability", "Compliance"} & carried:
            ruled = applicable_compliance(values["Applicability"], values["Compliance"])
            if ruled != values["Compliance"]:
                summary.applicability_forced.append(req_key)
                values["Compliance"] = ruled
        return values

    for key, row in incoming.items():
        values = incoming_values(key, row, existing_in_doc.get(key))
        in_source = is_marked_deleted(values)
        summary.deleted_in_source += in_source
        # Every requirement of a superseded document is withdrawn with it.
        marked = in_source or document.superseded_by_id is not None
        if key in existing_in_doc:
            req = existing_in_doc[key]
            changed = False
            for col, attr in RM_COLUMN_TO_ATTR.items():
                if col == "RequirementID":
                    continue
                new_value = values[col]
                old_value = getattr(req, attr) or ""
                if new_value != old_value:
                    if (req.id, col) in manual_fields:
                        summary.overwritten_edits.append((key, col, old_value, new_value))
                    record_change(db, req, col, old_value, new_value, source="import")
                    setattr(req, attr, new_value)
                    changed = True
            if marked and req.status == "active":
                record_change(db, req, "Status", "active", "deleted", source="import",
                              note="marked deleted in source document")
                req.status = "deleted"
                if in_source:
                    summary.marked_deleted.append(key)
                changed = True
            elif not marked and req.status == "deleted":
                record_change(db, req, "Status", "deleted", "active", source="import",
                              note="present, and not marked deleted, in re-imported document")
                req.status = "active"
                summary.restored += 1
                changed = True
            if changed:
                req.version += 1
                summary.updated += 1
            else:
                summary.unchanged += 1
        elif key in existing_elsewhere:
            summary.conflicts.append(key)
        else:
            req = Requirement(project_id=project.id, document_id=document.id, req_key=key)
            for col, attr in RM_COLUMN_TO_ATTR.items():
                if col == "RequirementID":
                    continue
                setattr(req, attr, values[col])
            if marked:
                req.status = "deleted"
                if in_source:
                    summary.marked_deleted.append(key)
            db.add(req)
            summary.created += 1

    # Requirements that vanished from a re-imported document are marked, not dropped
    for key, req in existing_in_doc.items():
        if key not in incoming and req.status == "active":
            record_change(db, req, "Status", "active", "deleted", source="import",
                          note="absent from re-imported document")
            req.status = "deleted"
            req.version += 1
            summary.removed += 1

    document.original_filename = original_filename or path.name
    document.stored_path = str(path)
    document.imported_at = utcnow()

    db.flush()
    counts = rebuild_links(db, project)
    summary.links_resolved = counts.resolved
    summary.links_external = counts.external
    summary.links_origin = counts.origin
    summary.links_ignored = counts.ignored
    summary.links_same_level = counts.same_level

    from .supersession import auto_supersede

    summary.superseded = [doc.label for doc in auto_supersede(db, project, document)]

    db.commit()
    return summary


@dataclass
class LinkCounts:
    resolved: int = 0  # parent key matched a requirement of this project
    external: int = 0  # identifier-shaped, but no such requirement here
    origin: int = 0  # "Created" — the requirement originates in its own document
    ignored: int = 0  # not an identifier — no trace edge, see unparsed_parent_refs
    same_level: int = 0  # resolved, but to a sibling rather than an ancestor


def _is_same_level(child, parent, levels: dict) -> bool:
    """Is this resolved parent reference not actually pointing upward?

    A parent should be more abstract than its child, i.e. at a lower hierarchy
    level. Same document is the common case: a requirement citing its own
    neighbour in the ParentID cell. Unranked documents (level None) are not
    judged — there is no order to compare against.
    """
    if child.document_id == parent.document_id:
        return True
    child_level, parent_level = levels.get(child.document_id), levels.get(parent.document_id)
    if child_level is None or parent_level is None:
        return False
    return parent_level >= child_level


def rebuild_links(db: Session, project: Project) -> LinkCounts:
    """Recompute all child->parent trace edges from parent_refs.

    Deleted requirements keep their edges, in both directions: a withdrawn
    requirement is still part of how its children came about, and dropping the
    edge would turn every child of a deleted parent into an unresolved external
    reference. What deletion changes is what the edge carries — deleted
    requirements contribute no Compliance/Applicability (tracing.py) and a
    requirement whose only parents are deleted is flagged orphaned.
    """
    db.query(RequirementLink).filter_by(project_id=project.id).delete()
    everything = db.query(Requirement).filter_by(project_id=project.id).all()
    by_key = {r.req_key: r for r in everything}
    # Separator-stripped fallback for line-break-mangled references, only
    # where the normalized form is unambiguous within the project.
    norms: dict[str, list] = {}
    for r in everything:
        norms.setdefault(_norm_id(r.req_key), []).append(r)
    by_norm = {n: reqs[0] for n, reqs in norms.items() if len(reqs) == 1}

    levels = {
        doc.id: doc.hierarchy_level
        for doc in db.query(Document).filter_by(project_id=project.id)
    }

    counts = LinkCounts()
    for req in everything:
        for parent_key in split_ids(req.parent_refs):
            if is_origin_marker(parent_key):
                # Origin, not a reference: the requirement starts here.
                counts.origin += 1
                continue
            parent = by_key.get(parent_key) or by_norm.get(_norm_id(parent_key))
            if parent is None and not looks_like_id(parent_key):
                # Prose, placeholders and truncated ids in the source cell —
                # tracked by tracing.unparsed_parent_refs, never a trace edge.
                counts.ignored += 1
                continue
            same_level = parent is not None and _is_same_level(req, parent, levels)
            db.add(
                RequirementLink(
                    project_id=project.id,
                    child_id=req.id,
                    parent_id=parent.id if parent else None,
                    parent_key=parent_key,
                    resolved=parent is not None,
                    same_level=same_level,
                )
            )
            if parent:
                counts.resolved += 1
                counts.same_level += same_level
            else:
                counts.external += 1
    return counts
