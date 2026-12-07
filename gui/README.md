# RM-SPRINT

Project-scoped requirements management web app for space projects.

Combines the **RM** engine (normalization of third-party requirement documents
into the 18-column DOORS-compatible schema, flowdown tracing) with a
**SPRINT-attachable** web interface and database: per-project requirements,
document hierarchy, change history, and CSV/LaTeX export.

## What it does

- **Import** requirement documents (xlsx / xls / xlsm / csv / pdf) via RM's
  processors. Sheet selection and column mapping happen in the browser and are
  seeded into RM's FileCache, so RM runs fully non-interactively.
- **Unify** everything into RM's 18-column DOORS-compatible schema, stored in a
  per-project database (SQLite by default, MySQL/MariaDB-ready via SQLAlchemy).
- **Establish own requirements** in empty "internal" documents, edited in the
  browser. Requirements are always viewed **per document** (there is no
  all-requirements view; the flowdown trace is the cross-document view), with
  the most-used columns by default (ParentID, RequirementID, Title, Definition,
  Notes, SubSys Applicability, Applicability, Compliance, Compliance Notes) and
  an "All columns" toggle. Document settings (label, title, code, revision,
  hierarchy level, kind) are editable per document.
- **Annotate compliance per file**: Compliance, Applicability and Compliance
  Notes are editable inline in each document's table. Values are traced
  through the flowdown automatically: aggregated **upward** to more abstract
  requirements (worst-case NC > PC > C, applicability as union, shown grayed
  with ↑) and shown **downward** on derived requirements in separate grayed
  ↓ columns. Only the standard Applicability is traced; SubSysApplicability
  never is.
- **Handle changes**: re-importing a new revision of a document diffs it
  field-by-field against the database — updates are versioned, vanished
  requirements are marked deleted (never dropped), and every change (import or
  manual) lands in the change log with old/new value and an optional note.
- **Trace flowdown**: parent references are resolved into links across the
  document hierarchy (level 0 = most abstract); the trace view/export shows one
  row per leaf requirement with its ancestry per level, unresolved parents as
  "External".
- **Export**: DOORS-compatible CSV (semicolon-separated), compilable LaTeX
  specification per document or project, flowdown trace CSV.

## Setup

Lives in the `gui/` folder of the RM repository and uses RM (the repository root) as a library. Run everything below from `gui/`.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python run.py            # http://127.0.0.1:8000
.venv/bin/python run.py --reload   # development
```

Configuration via environment variables:

| Variable | Default | Purpose |
|----------|---------|---------|
| `RM_SPRINT_RM_PATH` | `..` (repository root) | Location of the RM library |
| `RM_SPRINT_DATA_DIR` | `./data` | SQLite DB, uploads, RM cache |
| `RM_SPRINT_DB_URL` | `sqlite:///data/rm_sprint.sqlite3` | Any SQLAlchemy URL (e.g. MariaDB next to SPRINT) |

Delete `data/` to reset everything (it is gitignored).

## Architecture

```
rm_sprint/
├── config.py          # env-based settings
├── rm_bridge.py       # imports RM as a library; guards against RM's CLI prompts
├── database.py        # SQLAlchemy engine/session (SQLite now, MariaDB later)
├── models.py          # Project, Document, Requirement (18-col), RequirementLink, ChangeRecord
├── services/
│   ├── importer.py    # upload → inspect/mapping → RM processor → DB sync with diffing
│   ├── tracing.py     # DB-based flowdown trace (leaf ancestry per hierarchy level)
│   ├── exporter.py    # DOORS CSV, LaTeX document, trace CSV
│   └── changes.py     # change record helper
├── routers/           # FastAPI routes (server-rendered)
└── templates/         # Jinja2 + Bootstrap 5
```

Relation to SPRINT: this app follows SPRINT's "web frontend + Python engine"
pattern and keeps its schema mappable onto SPRINT's requirement tables
(`projectrequirement`, `requirementrequirement`), so it can later run against
the SPRINT MariaDB or sync with it. Deployment next to SPRINT only needs
`RM_SPRINT_DB_URL` pointed at the shared database plus a link in SPRINT's
navigation.

## Data model

- **Project** — top-level scope, unique code.
- **Document** — a requirement source at one hierarchy level; either imported
  (third-party) or created empty (internal). Re-import targets the same
  document and diffs.
- **Requirement** — one row per requirement ID, all 18 RM columns, status
  (active/deleted) and a version counter. Unique per project.
- **RequirementLink** — child→parent trace edges derived from `ParentID`,
  rebuilt automatically after imports/edits; unresolved keys = external.
- **ChangeRecord** — field-level history (old/new value, import vs. manual,
  note, timestamp).

## Known decisions / open points

- Re-importing a document currently overwrites manually edited fields with the
  file's values (the change log records it, so nothing is lost). A
  "protect manual annotations (Compliance, ...)" option is an open decision.
- A requirement ID may only exist once per project; imports listing an ID that
  belongs to another document report it as a conflict and skip it.
- LaTeX export is a self-contained document; a snippet/`\input`-friendly
  variant (SPRINT generator style) is a possible next step.

## License

MIT (same as RM).
