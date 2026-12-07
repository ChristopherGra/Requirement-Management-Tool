from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import ChangeRecord, Document, Project, Requirement
from ..services.tracing import external_parent_review, flowdown_resolution, ordered_documents
from ..web import get_project_or_404, redirect, templates

router = APIRouter()


@router.get("/projects")
def list_projects(request: Request, db: Session = Depends(get_db)):
    projects = db.query(Project).order_by(Project.code).all()
    counts = dict(
        db.query(Requirement.project_id, func.count(Requirement.id))
        .filter(Requirement.status == "active")
        .group_by(Requirement.project_id)
        .all()
    )
    return templates.TemplateResponse(
        request=request,
        name="projects_list.html",
        context={"projects": projects, "counts": counts},
    )


@router.post("/projects")
def create_project(
    db: Session = Depends(get_db),
    code: str = Form(...),
    name: str = Form(...),
    description: str = Form(""),
):
    code = code.strip()
    if not code:
        return redirect("/projects", err="Project code must not be empty")
    if db.query(Project).filter_by(code=code).first():
        return redirect("/projects", err=f"Project code '{code}' already exists")
    project = Project(code=code, name=name.strip() or code, description=description.strip())
    db.add(project)
    db.commit()
    return redirect(f"/projects/{project.slug}", msg=f"Project '{code}' created")


@router.get("/projects/{project_slug}")
def project_detail(project_slug: str, request: Request, db: Session = Depends(get_db)):
    project = get_project_or_404(db, project_slug)
    documents = ordered_documents(project)
    req_counts = dict(
        db.query(Requirement.document_id, func.count(Requirement.id))
        .filter(Requirement.project_id == project.id, Requirement.status == "active")
        .group_by(Requirement.document_id)
        .all()
    )
    deleted_counts = dict(
        db.query(Requirement.document_id, func.count(Requirement.id))
        .filter(Requirement.project_id == project.id, Requirement.status == "deleted")
        .group_by(Requirement.document_id)
        .all()
    )
    recent_changes = (
        db.query(ChangeRecord)
        .filter_by(project_id=project.id)
        .order_by(ChangeRecord.changed_at.desc())
        .limit(10)
        .all()
    )
    open_count = sum(len(g.unreviewed) for g in flowdown_resolution(db, project))
    # Only references from derived documents are flagged; the most abstract
    # document's parents point outside the dataset by definition.
    parent_open = len(external_parent_review(db, project).unreviewed)
    return templates.TemplateResponse(
        request=request,
        name="project_detail.html",
        context={
            "project": project,
            "documents": documents,
            "req_counts": req_counts,
            "deleted_counts": deleted_counts,
            "recent_changes": recent_changes,
            "open_count": open_count,
            "parent_open": parent_open,
        },
    )


@router.post("/projects/{project_slug}/delete")
def delete_project(project_slug: str, db: Session = Depends(get_db)):
    project = get_project_or_404(db, project_slug)
    code = project.code
    db.delete(project)
    db.commit()
    return redirect("/projects", msg=f"Project '{code}' deleted")


@router.post("/projects/{project_slug}/documents")
def create_document(
    project_slug: str,
    db: Session = Depends(get_db),
    label: str = Form(...),
    title: str = Form(""),
    doc_code: str = Form(""),
    revision: str = Form(""),
    hierarchy_level: str = Form(""),
    source_kind: str = Form("internal"),
):
    """Create an empty document (e.g. to establish internal requirements manually)."""
    project = get_project_or_404(db, project_slug)
    label = label.strip()
    if not label:
        return redirect(f"/projects/{project.slug}", err="Document label must not be empty")
    if db.query(Document).filter_by(project_id=project.id, label=label).first():
        return redirect(f"/projects/{project.slug}", err=f"Document '{label}' already exists")
    document = Document(
        project_id=project.id,
        label=label,
        title=title.strip(),
        doc_code=doc_code.strip(),
        revision=revision.strip(),
        hierarchy_level=int(hierarchy_level) if hierarchy_level.strip() else None,
        source_kind=source_kind,
    )
    db.add(document)
    db.commit()
    return redirect(f"/projects/{project.slug}", msg=f"Document '{label}' created")
