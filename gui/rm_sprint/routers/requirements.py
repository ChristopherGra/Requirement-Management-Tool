from dataclasses import dataclass

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import (
    RM_COLUMN_TO_ATTR,
    ChangeRecord,
    Document,
    ParentKeyDecision,
    Requirement,
    RequirementLink,
)
from ..services.changes import record_change
from ..services.rules import enforce_applicability, is_not_applicable
from ..services.importer import (
    SHORT_VALUE_COLUMNS,
    clean_short_value,
    has_origin_marker,
    rebuild_links,
)
from ..services.supersession import lost_parent_refs, superseded_comparison
from ..services.tracing import (
    build_flowdown,
    compute_orphaned,
    compute_traced_values,
    external_parent_review,
    flowdown_resolution,
    ordered_documents,
    same_level_parent_refs,
    special_char_values,
)
from ..web import get_project_or_404, redirect, templates, wants_json

router = APIRouter()

# Fields rendered as textarea in the edit form; the rest are single-line inputs
_TEXTAREA_COLS = {"Definition", "Notes", "Remarks", "ComplianceNotes", "VerificationNotes", "UpdatesMade"}


@dataclass(frozen=True)
class Column:
    """One column of the requirements table.

    The single source of truth for the header, the body cells, the width
    defaults and the show/hide chooser, so those four can't drift apart.

    Every column is always rendered: which ones you actually see is a client-side
    preference stored per project, which is why the table carries no <colgroup> —
    widths sit on the <th> (fixed layout reads them the same way) so hiding a
    column is a plain class toggle that can't desynchronise from the rows.
    """

    key: str  # stable id — used in the chooser and in the saved width/visibility state
    label: str
    kind: str  # how the cell renders: see the {% if %} ladder in requirements_table.html
    width: str
    attr: str = ""  # Requirement attribute this column reads
    sort: str = ""  # sortable on this attribute when set
    default: bool = True  # part of the default visible set


# Widths sum to ~86.5rem for the default set, which fits a 1440px viewport
# inside container-fluid px-4 without a horizontal scrollbar. Dragging a column
# grows the table past that — the point of the fixed layout.
TABLE_COLUMNS = [
    Column("parents", "ParentID", "parents", "5.5rem"),
    Column("req_key", "ID", "key", "7.5rem", attr="req_key", sort="req_key"),
    Column("children", "Children", "children", "5.5rem"),
    Column("title", "Title", "prose", "7.5rem", attr="title", sort="title"),
    Column("definition", "Definition", "prose-edit", "12rem", attr="definition"),
    Column("notes", "Notes", "prose-edit", "5rem", attr="notes"),
    Column("subsys_applicability", "SubSys Appl.", "text", "5rem",
           attr="subsys_applicability", sort="subsys_applicability"),
    Column("applicability", "Applicability", "annotation", "7.5rem",
           attr="applicability", sort="applicability"),
    Column("down_applicability", "Appl. ↓", "traced", "4.5rem"),
    Column("compliance", "Compliance", "annotation", "7rem",
           attr="compliance", sort="compliance"),
    Column("down_compliance", "Comp. ↓", "traced", "4.5rem"),
    Column("compliance_notes", "Compliance Notes", "annotation", "7rem", attr="compliance_notes"),
    Column("req_type", "Type", "text", "7rem", attr="req_type", sort="req_type", default=False),
    Column("sub_type", "SubType", "text", "7rem", attr="sub_type", sort="sub_type", default=False),
    Column("remarks", "Remarks", "prose", "12rem", attr="remarks", default=False),
    Column("responsibility", "Responsibility", "text", "8rem",
           attr="responsibility", sort="responsibility", default=False),
    Column("verification", "Verification", "text", "7rem",
           attr="verification", sort="verification", default=False),
    Column("verification_notes", "VerificationNotes", "prose", "10rem",
           attr="verification_notes", default=False),
    Column("reference_document", "ReferenceDocument", "text", "9rem",
           attr="reference_document", default=False),
    Column("original_esa_identifier", "OriginalESAIdentifier", "text", "9rem",
           attr="original_esa_identifier", default=False),
    Column("updates_made", "UpdatesMade", "prose", "10rem", attr="updates_made", default=False),
    Column("actions", "", "actions", "8rem"),
]

_SORTABLE = {c.sort: c for c in TABLE_COLUMNS if c.sort}


def _form_fields(req: Requirement | None):
    fields = []
    for col, attr in RM_COLUMN_TO_ATTR.items():
        if col == "RequirementID":
            continue
        value = (getattr(req, attr) or "") if req else ""
        fields.append(
            {
                "column": col,
                "attr": attr,
                "value": value,
                # A single-line <input> silently deletes line breaks on submit,
                # so a multi-line value opened in one comes back welded together
                # ("R-PRD-0101\nR-PRD-0102" -> "R-PRD-0101R-PRD-0102", two parent
                # references fused into a key that resolves to nothing). Any
                # value that actually holds a line break therefore gets a
                # textarea, whatever the field normally uses.
                "textarea": col in _TEXTAREA_COLS or "\n" in value,
            }
        )
    return fields


def _get_document(db: Session, project, document_id: int) -> Document | None:
    document = db.get(Document, document_id)
    if document is None or document.project_id != project.id:
        return None
    return document


def _direct_links(db: Session, project, requirements: list[Requirement]) -> dict:
    """For each requirement, its Direct Links: the immediate (one-hop) parent/child
    Requirement rows, not the transitive flowdown chain (see services/tracing.py).

    Lets the requirements table render clickable, expandable parent/child rows
    inline so an imported document's auto-resolved links can be eyeballed against
    the neighboring definitions. External (unresolved) parent keys are kept
    verbatim since there's no requirement row to expand; this doesn't distinguish
    a genuinely external reference from a broken/typo'd one.
    """
    ids = [r.id for r in requirements]
    links = {
        r.id: {
            "parents": [],
            "children": [],
            "external_parents": [],
            # "Created" in ParentID: originates here, so no parent is missing.
            "origin": has_origin_marker(r.parent_refs),
        }
        for r in requirements
    }
    if not ids:
        return links

    req_links = (
        db.query(RequirementLink)
        .filter(RequirementLink.project_id == project.id)
        .filter(or_(RequirementLink.child_id.in_(ids), RequirementLink.parent_id.in_(ids)))
        .all()
    )
    related_ids = {rl.child_id for rl in req_links} | {rl.parent_id for rl in req_links if rl.parent_id}
    related = {r.id: r for r in db.query(Requirement).filter(Requirement.id.in_(related_ids)).all()}

    for rl in req_links:
        if rl.child_id in links:
            if rl.parent_id and rl.parent_id in related:
                links[rl.child_id]["parents"].append(related[rl.parent_id])
            elif not rl.resolved:
                links[rl.child_id]["external_parents"].append(rl.parent_key)
        if rl.parent_id in links and rl.child_id in related:
            links[rl.parent_id]["children"].append(related[rl.child_id])

    for entry in links.values():
        entry["parents"].sort(key=lambda r: r.req_key)
        entry["children"].sort(key=lambda r: r.req_key)
        entry["external_parents"].sort()
    return links


@router.get("/projects/{project_slug}/documents/{document_id}/requirements")
def document_requirements(
    project_slug: str,
    document_id: int,
    request: Request,
    db: Session = Depends(get_db),
    q: str = "",
    status: str = "",
    sort: str = "req_key",
    dir: str = "asc",
    group: str = "",
):
    project = get_project_or_404(db, project_slug)
    document = _get_document(db, project, document_id)
    if document is None:
        return redirect(f"/projects/{project.slug}", err="Unknown document")

    # Every row of a superseded document is withdrawn: opening it on "active"
    # would show an empty table.
    status = status or ("all" if document.superseded_by_id else "active")
    query = db.query(Requirement).filter_by(project_id=project.id, document_id=document.id)
    if status in ("active", "deleted"):
        query = query.filter(Requirement.status == status)
    if q.strip():
        needle = f"%{q.strip()}%"
        query = query.filter(
            or_(
                Requirement.req_key.like(needle),
                Requirement.title.like(needle),
                Requirement.definition.like(needle),
            )
        )

    # Sorting composes with the status/search filter rather than replacing it,
    # so a review pass can be "the NC rows matching this search". req_key is the
    # tiebreaker everywhere, so equal values keep the document's own order.
    if sort not in _SORTABLE:
        sort = "req_key"
    descending = dir == "desc"
    order = getattr(Requirement, sort)
    query = query.order_by(order.desc() if descending else order.asc())
    if sort != "req_key":
        query = query.order_by(Requirement.req_key.asc())
    requirements = query.all()
    # Shared across compute_traced_values and compute_orphaned so the project's
    # requirements/links are loaded once instead of once per function.
    all_reqs = db.query(Requirement).filter_by(project_id=project.id).all()
    resolved_links = db.query(RequirementLink).filter_by(project_id=project.id, resolved=True).all()
    traced = compute_traced_values(db, project, reqs=all_reqs, links=resolved_links)
    links = _direct_links(db, project, requirements)
    orphaned = compute_orphaned(db, project, reqs=all_reqs, links=resolved_links)

    # External-parent badge state: the most abstract document's references are
    # unverifiable by definition; elsewhere they carry the review decision.
    ranked = [d.hierarchy_level for d in project.documents if d.hierarchy_level is not None]
    top_doc = ranked and document.hierarchy_level == min(ranked)
    parent_decisions = {
        d.parent_key: d.decision
        for d in db.query(ParentKeyDecision).filter_by(project_id=project.id)
    }

    # Grouped view: same rows, split into Applicable / Not Applicable per the
    # Applicability Rule, so a reviewer can work through one bucket at a time
    # instead of scanning a mixed list. A GET param, not a client-side
    # reshuffle, so it composes with search/sort/status like the rest of the
    # filter row and survives a reload.
    grouped = group == "applicability"
    req_groups = None
    if grouped:
        not_applicable = [r for r in requirements if is_not_applicable(r.applicability)]
        skip = {r.id for r in not_applicable}
        req_groups = [
            ("Applicable", [r for r in requirements if r.id not in skip]),
            ("Not applicable", not_applicable),
        ]

    return templates.TemplateResponse(
        request=request,
        name="requirements_table.html",
        context={
            "project": project,
            "document": document,
            "requirements": requirements,
            "traced": traced,
            "links": links,
            "orphaned": orphaned,
            "top_doc": top_doc,
            "parent_decisions": parent_decisions,
            "filter_q": q,
            "filter_status": status,
            "grouped": grouped,
            "req_groups": req_groups,
            "columns": TABLE_COLUMNS,
            "sort": sort,
            "sort_dir": "desc" if descending else "asc",
        },
    )


@router.get("/projects/{project_slug}/requirements/{requirement_id}/row")
def requirement_row(
    project_slug: str,
    requirement_id: int,
    request: Request,
    db: Session = Depends(get_db),
    rel: str = "parent",
):
    """One requirement rendered as an expanded Direct Link row.

    Fetched when its key is clicked rather than pre-rendered hidden with the
    page: on the largest real document, the hidden rows were 2730 of them and 29% of a 5.4 MB
    document, nearly all never opened.

    Every column is rendered here, exactly as in the table, so the client's
    show/hide state applies to the fragment without the server knowing it.
    """
    project = get_project_or_404(db, project_slug)
    req = db.get(Requirement, requirement_id)
    if req is None or req.project_id != project.id:
        return JSONResponse({"ok": False, "error": "Unknown requirement"}, status_code=404)

    # No traced values: an expanded row shows the requirement's own entries, not
    # a second-hand aggregate that invites being read as a direct value. That
    # also keeps the fetch off compute_traced_values, which is project-wide.
    return templates.TemplateResponse(
        request=request,
        name="_requirement_row.html",
        context={
            "project": project,
            "r": req,
            "t": None,
            "columns": TABLE_COLUMNS,
            "rel": "parent" if rel == "parent" else "child",
            "expanded": True,
            "rlinks": None,
            "orphaned": {},
        },
    )


# Fields the requirements table may write without leaving the page.
_INLINE_FIELDS = (
    ("compliance", "Compliance"),
    ("applicability", "Applicability"),
    ("compliance_notes", "ComplianceNotes"),
    ("definition", "Definition"),
    ("notes", "Notes"),
)


@router.post("/projects/{project_slug}/requirements/{requirement_id}/inline")
async def requirement_inline_update(
    project_slug: str,
    requirement_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """Row-level edit from the requirements table: the compliance/applicability
    annotation plus the Definition and Notes prose.

    The raw form is read rather than declared as Form() parameters because the
    background save posts only the field that changed, and the two cases have to
    stay apart: a field that is absent must be left alone, a field submitted
    empty must be cleared. Declared parameters cannot express that — FastAPI
    resolves an empty form value to the parameter's default, so "cleared" and
    "not submitted" arrive identically and one of the two behaviours is lost.
    """
    project = get_project_or_404(db, project_slug)
    req = db.get(Requirement, requirement_id)
    if req is None or req.project_id != project.id:
        return _decision_failed(
            request, f"/projects/{project.slug}", "Unknown requirement"
        )

    form = await request.form()
    changed = []
    for attr, column in _INLINE_FIELDS:
        if attr not in form:
            continue
        new_value = str(form[attr])
        # Prose keeps its line breaks; short values are tidied the same way the
        # importer tidies them, so a pasted cell can't reintroduce the problem.
        if column in SHORT_VALUE_COLUMNS:
            new_value = clean_short_value(new_value)
        else:
            new_value = new_value.strip()
        old_value = getattr(req, attr) or ""
        if new_value != old_value:
            record_change(db, req, column, old_value, new_value, source="manual")
            setattr(req, attr, new_value)
            changed.append(attr)

    if enforce_applicability(db, req) and "compliance" not in changed:
        changed.append("compliance")

    back = f"/projects/{project.slug}/documents/{req.document_id}/requirements"
    message = ""
    if changed:
        req.version += 1
        db.commit()
        message = f"{req.req_key} saved (v{req.version})"

    if wants_json(request):
        return JSONResponse(
            {
                "ok": True,
                "requirement_id": req.id,
                "version": req.version,
                "changed": changed,
                "values": {attr: getattr(req, attr) or "" for attr, _ in _INLINE_FIELDS},
                "message": message,
            }
        )
    return redirect(back, msg=message) if changed else redirect(back)


@router.get("/projects/{project_slug}/requirements/new")
def requirement_new_form(
    project_slug: str,
    request: Request,
    db: Session = Depends(get_db),
    document_id: int | None = None,
):
    project = get_project_or_404(db, project_slug)
    return templates.TemplateResponse(
        request=request,
        name="requirement_edit.html",
        context={
            "project": project,
            "documents": ordered_documents(project),
            "req": None,
            "fields": _form_fields(None),
            "selected_document_id": document_id,
        },
    )


@router.post("/projects/{project_slug}/requirements/new")
async def requirement_create(project_slug: str, request: Request, db: Session = Depends(get_db)):
    project = get_project_or_404(db, project_slug)
    form = await request.form()
    req_key = str(form.get("req_key", "")).strip()
    if not req_key:
        return redirect(f"/projects/{project.slug}/requirements/new", err="Requirement ID is required")
    if db.query(Requirement).filter_by(project_id=project.id, req_key=req_key).first():
        return redirect(
            f"/projects/{project.slug}/requirements/new",
            err=f"Requirement '{req_key}' already exists in this project",
        )
    document = db.get(Document, int(form.get("document_id", 0) or 0))
    if document is None or document.project_id != project.id:
        return redirect(f"/projects/{project.slug}/requirements/new", err="Please select a document")

    req = Requirement(project_id=project.id, document_id=document.id, req_key=req_key)
    for col, attr in RM_COLUMN_TO_ATTR.items():
        if col == "RequirementID":
            continue
        value = str(form.get(attr, ""))
        setattr(req, attr, clean_short_value(value) if col in SHORT_VALUE_COLUMNS else value.strip())
    db.add(req)
    db.flush()
    enforce_applicability(db, req)
    rebuild_links(db, project)
    db.commit()
    return redirect(
        f"/projects/{project.slug}/documents/{document.id}/requirements",
        msg=f"Requirement '{req_key}' created",
    )


@router.get("/projects/{project_slug}/requirements/{requirement_id}")
def requirement_edit_form(
    project_slug: str, requirement_id: int, request: Request, db: Session = Depends(get_db)
):
    project = get_project_or_404(db, project_slug)
    req = db.get(Requirement, requirement_id)
    if req is None or req.project_id != project.id:
        return redirect(f"/projects/{project.slug}", err="Unknown requirement")
    changes = (
        db.query(ChangeRecord)
        .filter_by(requirement_id=req.id)
        .order_by(ChangeRecord.changed_at.desc())
        .limit(50)
        .all()
    )
    return templates.TemplateResponse(
        request=request,
        name="requirement_edit.html",
        context={
            "project": project,
            "documents": ordered_documents(project),
            "req": req,
            "fields": _form_fields(req),
            "selected_document_id": req.document_id,
            "changes": changes,
        },
    )


@router.post("/projects/{project_slug}/requirements/{requirement_id}")
async def requirement_update(
    project_slug: str, requirement_id: int, request: Request, db: Session = Depends(get_db)
):
    project = get_project_or_404(db, project_slug)
    req = db.get(Requirement, requirement_id)
    if req is None or req.project_id != project.id:
        return redirect(f"/projects/{project.slug}", err="Unknown requirement")

    form = await request.form()
    note = str(form.get("change_note", "")).strip()
    changed = False
    parents_changed = False

    for col, attr in RM_COLUMN_TO_ATTR.items():
        if col == "RequirementID" or attr not in form:
            continue
        new_value = str(form.get(attr, ""))
        old_value = getattr(req, attr) or ""
        if new_value != old_value:
            record_change(db, req, col, old_value, new_value, source="manual", note=note)
            setattr(req, attr, new_value)
            changed = True
            if attr == "parent_refs":
                parents_changed = True

    new_status = str(form.get("status", req.status))
    if new_status in ("active", "deleted") and new_status != req.status:
        record_change(db, req, "Status", req.status, new_status, source="manual", note=note)
        req.status = new_status
        changed = True
        parents_changed = True  # visibility in trace changes

    if enforce_applicability(db, req, note=note):
        changed = True

    if changed:
        req.version += 1
        if parents_changed:
            # A re-parented or deleted requirement moves the trace itself, so
            # the flowdown links have to be rebuilt from the current data.
            db.flush()
            rebuild_links(db, project)
        db.commit()
        return redirect(
            f"/projects/{project.slug}/requirements/{req.id}",
            msg=f"Saved — now version {req.version}",
        )
    return redirect(f"/projects/{project.slug}/requirements/{req.id}", msg="No changes detected")


@router.get("/projects/{project_slug}/changes")
def change_log(
    project_slug: str,
    request: Request,
    db: Session = Depends(get_db),
    q: str = "",
):
    project = get_project_or_404(db, project_slug)
    query = db.query(ChangeRecord).filter_by(project_id=project.id)
    if q.strip():
        query = query.filter(ChangeRecord.req_key.like(f"%{q.strip()}%"))
    changes = query.order_by(ChangeRecord.changed_at.desc()).limit(500).all()
    return templates.TemplateResponse(
        request=request,
        name="changes.html",
        context={"project": project, "changes": changes, "filter_q": q},
    )


@router.get("/projects/{project_slug}/resolve")
def resolve_view(project_slug: str, request: Request, db: Session = Depends(get_db)):
    """Review requirements without flowdown: decide per requirement whether it
    still needs to be implemented or is not applicable (= resolved)."""
    project = get_project_or_404(db, project_slug)
    # Shared across the five calls below so the project's active requirements
    # and links are loaded once instead of once per function.
    reqs = db.query(Requirement).filter_by(project_id=project.id, status="active").all()
    links = db.query(RequirementLink).filter_by(project_id=project.id).all()
    groups = flowdown_resolution(db, project, reqs=reqs, links=links)
    parents = external_parent_review(db, project, reqs=reqs, links=links)
    return templates.TemplateResponse(
        request=request,
        name="resolve.html",
        context={
            "project": project,
            "groups": groups,
            "open_count": sum(len(g.unreviewed) for g in groups),
            "parents": parents,
            "special_values": special_char_values(db, project, reqs=reqs),
            "same_level": same_level_parent_refs(db, project, links=links),
            "lost": lost_parent_refs(db, project),
        },
    )


def _decision_failed(request: Request, back: str, message: str):
    """Refuse a resolve-view write the way the caller asked: JSON for the
    background saves, post/redirect/get with a flash for a plain form submit."""
    if wants_json(request):
        return JSONResponse({"ok": False, "error": message}, status_code=400)
    return redirect(back, err=message)


@router.post("/projects/{project_slug}/parent-keys/decision")
def parent_key_decision(
    project_slug: str,
    request: Request,
    db: Session = Depends(get_db),
    parent_key: str = Form(""),
    prefix: str = Form(""),
    decision: str = Form(""),
    note: str = Form(""),
):
    """Record the review decision for unresolved parent references — one key,
    or every currently undecided key of a prefix group. Empty decision clears."""
    project = get_project_or_404(db, project_slug)
    back = f"/projects/{project.slug}/resolve"
    if decision not in ("", "external", "missing_doc"):
        return _decision_failed(request, back, "Unknown decision")
    if not parent_key and not prefix:
        return _decision_failed(request, back, "No parent key given")

    note = note.strip()
    if parent_key:
        # Single key: the targets are known without recomputing the review,
        # which costs a full pass over the project's links.
        targets = [parent_key]
    else:
        review = external_parent_review(db, project)
        if decision:
            targets = [r.parent_key for r in review.unreviewed if r.prefix == prefix]
        else:  # clear the whole prefix group
            targets = [
                r.parent_key
                for r in review.external + review.missing_doc
                if r.prefix == prefix
            ]
    if not targets:
        return _decision_failed(request, back, "Nothing to update")

    existing = {
        d.parent_key: d
        for d in db.query(ParentKeyDecision).filter_by(project_id=project.id)
        .filter(ParentKeyDecision.parent_key.in_(targets))
    }
    for key in targets:
        row = existing.get(key)
        if not decision:
            if row is not None:
                db.delete(row)
        elif row is None:
            db.add(
                ParentKeyDecision(
                    project_id=project.id, parent_key=key, decision=decision, note=note
                )
            )
        else:
            row.decision, row.note = decision, note
    db.commit()

    labels = {"": "back to review", "external": "legit external", "missing_doc": "document missing"}
    scope = parent_key or f"{len(targets)} reference(s) '{prefix}…'"
    message = f"{scope}: {labels[decision]}"
    if wants_json(request):
        return JSONResponse(
            {"ok": True, "keys": targets, "decision": decision, "note": note, "message": message}
        )
    return redirect(back, msg=message)


@router.post("/projects/{project_slug}/requirements/{requirement_id}/resolution")
def requirement_resolution(
    project_slug: str,
    requirement_id: int,
    request: Request,
    db: Session = Depends(get_db),
    resolution: str = Form(""),
    note: str = Form(""),
):
    """Record the flowdown-resolution decision for one requirement."""
    project = get_project_or_404(db, project_slug)
    back = f"/projects/{project.slug}/resolve"
    req = db.get(Requirement, requirement_id)
    if req is None or req.project_id != project.id:
        return _decision_failed(request, back, "Unknown requirement")
    if resolution not in ("", "implement", "not_applicable"):
        return _decision_failed(request, back, "Unknown resolution")

    note = note.strip()
    labels = {"": "open", "implement": "needs implementation", "not_applicable": "not applicable"}
    old = req.resolution or ""
    unchanged = resolution == old and note == (req.resolution_note or "")
    if not unchanged:
        record_change(
            db, req, "Resolution", labels[old], labels[resolution], source="manual", note=note
        )
        req.resolution = resolution
        req.resolution_note = note if resolution else ""
        req.version += 1
        db.commit()

    message = "" if unchanged else f"{req.req_key}: {labels[resolution]}"
    if wants_json(request):
        return JSONResponse(
            {
                "ok": True,
                "requirement_id": req.id,
                "resolution": resolution,
                "note": req.resolution_note,
                "message": message,
            }
        )
    return redirect(back, msg=message)


@router.get("/projects/{project_slug}/superseded")
def superseded_view(
    project_slug: str, request: Request, db: Session = Depends(get_db), doc: int = 0, show: str = ""
):
    """One superseded document at a time: each old requirement beside what
    replaced it, with both texts, and the trace that ran through it."""
    project = get_project_or_404(db, project_slug)
    superseded = [d for d in ordered_documents(project) if d.superseded_by_id]
    current = next((d for d in superseded if d.id == doc), superseded[0] if superseded else None)
    return templates.TemplateResponse(
        request=request,
        name="superseded.html",
        context={
            "project": project,
            "superseded": superseded,
            "view": superseded_comparison(db, project, current, everything=show == "all") if current else None,
            "show_all": show == "all",
        },
    )


@router.get("/projects/{project_slug}/trace")
def trace_view(project_slug: str, request: Request, db: Session = Depends(get_db)):
    project = get_project_or_404(db, project_slug)
    trace = build_flowdown(db, project)
    return templates.TemplateResponse(
        request=request,
        name="trace.html",
        context={
            "project": project,
            "trace": trace,
            "traced": compute_traced_values(db, project),
        },
    )
