import re

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Document, Requirement
from ..services import exporter
from ..services.render_profiles import PROFILES, RFC4180
from ..services.tracing import build_flowdown, ordered_documents
from ..services.vocabulary import (
    DEFAULT_PRESET,
    PRESETS,
    OutputValues,
    OutputVocabulary,
    format_replacements,
    parse_replacements,
)
from ..web import get_project_or_404, redirect, templates

router = APIRouter()


def _export_view(project) -> str:
    return f"/projects/{project.slug}/export"


@router.get("/projects/{project_slug}/export")
def export_view(project_slug: str, request: Request, db: Session = Depends(get_db)):
    """The Export view: every export of the project and the settings they share."""
    project = get_project_or_404(db, project_slug)
    active_counts = dict(
        db.query(Requirement.document_id, func.count(Requirement.id))
        .filter(Requirement.project_id == project.id, Requirement.status == "active")
        .group_by(Requirement.document_id)
        .all()
    )
    return templates.TemplateResponse(
        request=request,
        name="export.html",
        context={
            "project": project,
            "documents": ordered_documents(project),
            "active_counts": active_counts,
            "vocabulary": OutputVocabulary.from_json(project.output_vocabulary),
            "presets": PRESETS,
            "format_replacements": format_replacements,
        },
    )


@router.post("/projects/{project_slug}/output-settings")
def save_output_settings(
    project_slug: str,
    db: Session = Depends(get_db),
    rollup: str = Form(""),
    preset: str = Form(DEFAULT_PRESET),
    applicability: str = Form(""),
    compliance: str = Form(""),
):
    """How exports write Applicability/Compliance — services/vocabulary.py."""
    project = get_project_or_404(db, project_slug)
    if preset not in PRESETS:
        return redirect(_export_view(project), err=f"Unknown vocabulary '{preset}'")
    vocabulary = OutputVocabulary(
        preset=preset,
        custom={
            "applicability": parse_replacements(applicability),
            "compliance": parse_replacements(compliance),
        },
    )
    project.output_rollup = bool(rollup)
    project.output_vocabulary = vocabulary.to_json()
    db.commit()
    return redirect(_export_view(project), msg="Output settings saved")


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "export"


def _selected_requirements(db: Session, project, document_id: int | None):
    query = db.query(Requirement).filter_by(project_id=project.id, status="active")
    if document_id:
        query = query.filter_by(document_id=document_id)
    return query.order_by(Requirement.document_id, Requirement.req_key).all()


@router.get("/projects/{project_slug}/export/csv")
def export_csv(
    project_slug: str,
    document_id: int | None = None,
    profile: str = RFC4180.name,
    db: Session = Depends(get_db),
):
    """?profile=csvsimple for a file the LaTeX toolchain will read correctly —
    it does not implement RFC 4180 (services/render_profiles.py)."""
    project = get_project_or_404(db, project_slug)
    renderer = PROFILES.get(profile)
    if renderer is None:
        return redirect(
            _export_view(project),
            err=f"Unknown export profile '{profile}' — one of {', '.join(PROFILES)}",
        )
    requirements = _selected_requirements(db, project, document_id)
    scope = "all"
    if document_id:
        document = db.get(Document, document_id)
        scope = document.label if document else "document"
    filename = _safe(f"{project.code}_{scope}_requirements") + ".csv"
    try:
        # Every selected requirement becomes a row here, so the gate is a
        # tautology today — and stays true the day it stops being one.
        exporter.account_export(requirements, requirements).check()
        content = exporter.export_csv(
            requirements, renderer, output=OutputValues.for_project(db, project)
        )
    except exporter.ExportBlocked as blocked:
        return redirect(_export_view(project), err=str(blocked))
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/projects/{project_slug}/export/tex")
def export_tex(
    project_slug: str,
    document_id: int | None = None,
    standalone: bool = False,
    db: Session = Depends(get_db),
):
    """UVIE-convention snippet by default (\\print macros over pnptable, to be
    \\input into a master document); ?standalone=1 for a compilable preview."""
    project = get_project_or_404(db, project_slug)
    documents = ordered_documents(project)
    if document_id:
        documents = [d for d in documents if d.id == document_id]
        if not documents:
            return redirect(_export_view(project), err="Unknown document")
    scope = _selected_requirements(db, project, document_id)
    requirements_by_doc: dict[int, list] = {}
    for req in scope:
        requirements_by_doc.setdefault(req.document_id, []).append(req)

    # What will actually be written: only documents that made it into the macro
    # list contribute rows. A requirement whose document did not is in scope and
    # in no bucket — exactly the silent hole this gate exists for.
    rendered = [req for doc in documents for req in requirements_by_doc.get(doc.id, [])]
    try:
        exporter.account_export(scope, rendered).check()
    except exporter.ExportBlocked as blocked:
        return redirect(_export_view(project), err=str(blocked))

    output = OutputValues.for_project(db, project)
    if standalone:
        tex = exporter.export_latex_standalone(project, documents, requirements_by_doc, output)
        scope = documents[0].label if document_id else "all"
        filename = _safe(f"{project.code}_{scope}_requirements") + ".tex"
    else:
        tex = exporter.export_latex_snippet(project, documents, requirements_by_doc, output)
        # Snippet files are named after their \print macro, like the ICD's
        # icd/Cr/<Name>.tex inputs.
        scope = exporter.tex_name(documents[0].label) if document_id else _safe(project.code)
        filename = f"{scope}.tex"
    return Response(
        content=tex,
        media_type="application/x-tex; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/projects/{project_slug}/export/trace.csv")
def export_trace(project_slug: str, db: Session = Depends(get_db)):
    project = get_project_or_404(db, project_slug)
    trace = build_flowdown(db, project)
    filename = _safe(f"{project.code}_flowdown_trace") + ".csv"
    return Response(
        content=exporter.export_trace_csv(trace, OutputValues.for_project(db, project)),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
