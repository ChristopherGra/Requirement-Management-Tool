"""Glossary management routes."""
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Glossary, Project
from ..services.glossary import import_glossary, parse_glossary
from ..web import get_project_or_404, redirect, templates

router = APIRouter()


@router.get("/projects/{project_slug}/glossary")
def view_glossary(project_slug: str, request: Request, db: Session = Depends(get_db)):
    """Display project glossary."""
    project = get_project_or_404(db, project_slug)
    glossary = db.query(Glossary).filter_by(project_id=project.id).order_by(Glossary.acronym).all()
    return templates.TemplateResponse(
        request=request,
        name="glossary.html",
        context={"project": project, "glossary": glossary},
    )


@router.post("/projects/{project_slug}/glossary/import")
async def import_glossary_file(
    project_slug: str,
    db: Session = Depends(get_db),
    file: UploadFile = File(...),
    replace: str = Form("on"),
):
    """Import glossary from file (CSV, Excel, LaTeX)."""
    project = get_project_or_404(db, project_slug)

    if not file.filename:
        return redirect(f"/projects/{project.slug}/glossary", err="No file selected")

    content = await file.read()
    if not content:
        return redirect(f"/projects/{project.slug}/glossary", err="File is empty")

    try:
        acronyms = parse_glossary(file.filename, content)
    except Exception as exc:
        return redirect(f"/projects/{project.slug}/glossary", err=f"Could not read file: {exc}")

    if not acronyms:
        return redirect(
            f"/projects/{project.slug}/glossary",
            err=f"No acronyms found in {file.filename}",
        )

    replacing = replace == "on"
    count = import_glossary(db, project, acronyms, replace=replacing)
    return redirect(
        f"/projects/{project.slug}/glossary",
        msg=f"Imported {count} acronym(s) from {file.filename}"
        + (" (replaced the previous glossary)" if replacing else ""),
    )


@router.post("/projects/{project_slug}/glossary/delete/{glossary_id}")
def delete_glossary_entry(project_slug: str, glossary_id: int, db: Session = Depends(get_db)):
    """Delete a glossary entry."""
    project = get_project_or_404(db, project_slug)
    entry = db.query(Glossary).filter_by(id=glossary_id, project_id=project.id).first()
    if not entry:
        return redirect(f"/projects/{project.slug}/glossary", err="Glossary entry not found")
    acronym = entry.acronym
    db.delete(entry)
    db.commit()
    return redirect(f"/projects/{project.slug}/glossary", msg=f"Deleted '{acronym}'")


@router.get("/projects/{project_slug}/glossary.json")
def glossary_json(project_slug: str, db: Session = Depends(get_db)):
    """Return glossary as JSON for client-side lookup."""
    project = get_project_or_404(db, project_slug)
    glossary = db.query(Glossary).filter_by(project_id=project.id).all()
    return {entry.acronym: entry.definition for entry in glossary}
