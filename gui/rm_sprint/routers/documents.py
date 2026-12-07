"""Import flow: upload -> inspect/mapping -> run, plus document deletion.

PDFs take a detour between upload and mapping: import_inspect sends a PDF to
pdf_setup.html instead of straight to import_mapping.html, and the PDF-specific
routes below (pdf_page_image / import_pdf_preview / import_pdf_confirm) run the
page browser, live-preview and settings-confirmation steps of that detour before
handing off into the same import_mapping.html / import_run every other file type
uses (see services/pdf_extract.py for why RM's own PDF importer isn't reused).
"""
import json
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Document, Requirement
from ..rm_bridge import InteractiveInputRequired
from ..services import importer, pdf_extract, supersession
from ..services.tracing import ordered_documents
from ..web import get_project_or_404, redirect, templates

router = APIRouter()


def _pdf_settings_from_form(
    page_count: int,
    excluded_pages: str,
    header_pt: float,
    footer_pt: float,
    scheme: str,
    table_index: int,
    start_label: str,
    end_label: str,
    delimiter: str,
    fields_json: str,
    start_pattern: str = "",
    body_field: str = "",
    stop_pattern: str = "",
) -> dict:
    settings_dict = {
        "scheme": scheme,
        "excluded_pages": pdf_extract.parse_page_ranges(excluded_pages, page_count),
        "header_pt": header_pt,
        "footer_pt": footer_pt,
        "table_index": table_index,
    }
    if scheme == "keyword_line":
        settings_dict["start_label"] = start_label or pdf_extract.DEFAULT_START_LABEL
        settings_dict["end_label"] = end_label or pdf_extract.DEFAULT_END_LABEL
        settings_dict["delimiter"] = delimiter or pdf_extract.DEFAULT_DELIMITER
        try:
            fields = json.loads(fields_json) if fields_json else {}
        except ValueError:
            fields = {}
        settings_dict["fields"] = fields or dict(pdf_extract.DEFAULT_KEYWORD_FIELDS)
        # Advanced, optional: for a document with no per-field labels at all —
        # several values packed onto one line, e.g. "ABC-SPW-0001 / Created /
        # T" — see pdf_extract.extract_keyword_line's start_pattern/body_field/
        # stop_pattern for what each does. Leaving start_pattern blank keeps the
        # ordinary start_label/end_label behaviour.
        if start_pattern.strip():
            settings_dict["start_pattern"] = start_pattern.strip()
            settings_dict["body_field"] = body_field.strip()
            settings_dict["stop_pattern"] = stop_pattern.strip()
    return settings_dict


@router.get("/projects/{project_slug}/import")
def import_form(project_slug: str, request: Request, db: Session = Depends(get_db)):
    project = get_project_or_404(db, project_slug)
    return templates.TemplateResponse(
        request=request,
        name="import_form.html",
        context={"project": project, "documents": ordered_documents(project)},
    )


@router.post("/projects/{project_slug}/import/inspect")
async def import_inspect(
    project_slug: str,
    request: Request,
    db: Session = Depends(get_db),
    file: UploadFile | None = File(None),
    stored_path: str = Form(""),
    sheet_name: str = Form(""),
    doc_mode: str = Form("new"),
    label: str = Form(""),
    title: str = Form(""),
    doc_code: str = Form(""),
    revision: str = Form(""),
    hierarchy_level: str = Form(""),
    source_kind: str = Form("third_party"),
    id_template: str = Form(""),
):
    project = get_project_or_404(db, project_slug)
    try:
        if file is not None and file.filename:
            content = await file.read()
            if not content:
                return redirect(f"/projects/{project.slug}/import", err="Uploaded file is empty")
            path = importer.save_upload(project, file.filename, content)
            original_filename = file.filename
        elif stored_path:
            path = importer.validate_stored_path(stored_path)
            original_filename = path.name
        else:
            return redirect(f"/projects/{project.slug}/import", err="Please choose a file")

        meta = {
            "doc_mode": doc_mode,
            "label": label,
            "title": title,
            "doc_code": doc_code,
            "revision": revision,
            "hierarchy_level": hierarchy_level,
            "source_kind": source_kind,
            "id_template": id_template,
        }

        if importer.detect_kind(path) == "pdf":
            _width_pt, height_pt = pdf_extract.page_size(path)
            return templates.TemplateResponse(
                request=request,
                name="pdf_setup.html",
                context={
                    "project": project,
                    "stored_path": str(path),
                    "original_filename": original_filename,
                    "page_count": pdf_extract.page_count(path),
                    "page_height_pt": height_pt,
                    "meta": meta,
                    "default_fields_json": json.dumps(pdf_extract.DEFAULT_KEYWORD_FIELDS),
                },
            )

        inspection = importer.inspect_file(path, sheet_name=sheet_name or None)
    except ValueError as exc:
        return redirect(f"/projects/{project.slug}/import", err=str(exc))

    return templates.TemplateResponse(
        request=request,
        name="import_mapping.html",
        context={
            "project": project,
            "inspection": inspection,
            "original_filename": original_filename,
            "meta": meta,
        },
    )


@router.get("/projects/{project_slug}/import/pdf-page")
def import_pdf_page(
    project_slug: str,
    db: Session = Depends(get_db),
    stored_path: str = "",
    page: int = 0,
    dpi: int = 110,
):
    get_project_or_404(db, project_slug)
    path = importer.validate_stored_path(stored_path)
    png = pdf_extract.render_page_png(path, page, dpi=dpi)
    return Response(content=png, media_type="image/png")


@router.post("/projects/{project_slug}/import/pdf-preview")
async def import_pdf_preview(
    project_slug: str,
    request: Request,
    db: Session = Depends(get_db),
    stored_path: str = Form(...),
    excluded_pages: str = Form(""),
    header_pt: float = Form(0),
    footer_pt: float = Form(0),
    scheme: str = Form("table"),
    table_index: int = Form(0),
    start_label: str = Form(""),
    end_label: str = Form(""),
    delimiter: str = Form(""),
    fields_json: str = Form(""),
    start_pattern: str = Form(""),
    body_field: str = Form(""),
    stop_pattern: str = Form(""),
):
    get_project_or_404(db, project_slug)
    try:
        path = importer.validate_stored_path(stored_path)
        total_pages = pdf_extract.page_count(path)
        settings_dict = _pdf_settings_from_form(
            total_pages, excluded_pages, header_pt, footer_pt, scheme,
            table_index, start_label, end_label, delimiter, fields_json,
            start_pattern, body_field, stop_pattern,
        )
        # Cap the preview to the first 5 included pages — this runs on every
        # settings tweak, so it stays fast even on a 139-page document; the
        # confirm step below runs the same function over every included page.
        included = [i for i in range(total_pages) if i not in settings_dict["excluded_pages"]]
        settings_dict["excluded_pages"] = [i for i in range(total_pages) if i not in included[:5]]
        columns, rows = pdf_extract.extract(path, settings_dict)
        error = None
    except ValueError as exc:
        columns, rows, error = [], [], str(exc)

    return templates.TemplateResponse(
        request=request,
        name="_pdf_preview.html",
        context={"columns": columns, "rows": rows[:30], "row_count": len(rows), "error": error},
    )


@router.post("/projects/{project_slug}/import/pdf-confirm")
def import_pdf_confirm(
    project_slug: str,
    request: Request,
    db: Session = Depends(get_db),
    stored_path: str = Form(...),
    original_filename: str = Form(""),
    excluded_pages: str = Form(""),
    header_pt: float = Form(0),
    footer_pt: float = Form(0),
    scheme: str = Form("table"),
    table_index: int = Form(0),
    start_label: str = Form(""),
    end_label: str = Form(""),
    delimiter: str = Form(""),
    fields_json: str = Form(""),
    start_pattern: str = Form(""),
    body_field: str = Form(""),
    stop_pattern: str = Form(""),
    doc_mode: str = Form("new"),
    label: str = Form(""),
    title: str = Form(""),
    doc_code: str = Form(""),
    revision: str = Form(""),
    hierarchy_level: str = Form(""),
    source_kind: str = Form("third_party"),
    id_template: str = Form(""),
):
    project = get_project_or_404(db, project_slug)
    try:
        path = importer.validate_stored_path(stored_path)
        total_pages = pdf_extract.page_count(path)
        settings_dict = _pdf_settings_from_form(
            total_pages, excluded_pages, header_pt, footer_pt, scheme,
            table_index, start_label, end_label, delimiter, fields_json,
            start_pattern, body_field, stop_pattern,
        )
        inspection = importer.inspect_pdf(path, settings_dict)
    except ValueError as exc:
        return redirect(f"/projects/{project.slug}/import", err=str(exc))

    return templates.TemplateResponse(
        request=request,
        name="import_mapping.html",
        context={
            "project": project,
            "inspection": inspection,
            "original_filename": original_filename,
            "meta": {
                "doc_mode": doc_mode,
                "label": label,
                "title": title,
                "doc_code": doc_code,
                "revision": revision,
                "hierarchy_level": hierarchy_level,
                "source_kind": source_kind,
                "id_template": id_template,
                "pdf_settings": json.dumps(settings_dict),
            },
        },
    )


@router.post("/projects/{project_slug}/import/run")
def import_run(
    project_slug: str,
    request: Request,
    db: Session = Depends(get_db),
    stored_path: str = Form(...),
    original_filename: str = Form(""),
    sheet_name: str = Form(""),
    doc_mode: str = Form("new"),
    label: str = Form(""),
    title: str = Form(""),
    doc_code: str = Form(""),
    revision: str = Form(""),
    hierarchy_level: str = Form(""),
    source_kind: str = Form("third_party"),
    id_template: str = Form(""),
    src_cols: list[str] = Form([]),
    target_cols: list[str] = Form([]),
    orig_id_source: str = Form(""),
    orig_id_template: str = Form(""),
    id_change_ack: str = Form(""),
    pdf_settings: str = Form(""),
):
    project = get_project_or_404(db, project_slug)
    try:
        path = importer.validate_stored_path(stored_path)
    except ValueError as exc:
        return redirect(f"/projects/{project.slug}/import", err=str(exc))

    # Resolve target document
    if doc_mode == "new":
        label = label.strip() or Path(original_filename or path.name).stem
        if db.query(Document).filter_by(project_id=project.id, label=label).first():
            return redirect(
                f"/projects/{project.slug}/import",
                err=f"Document '{label}' already exists — pick it under 'update existing' instead",
            )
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
        db.flush()
    else:
        document = db.get(Document, int(doc_mode))
        if document is None or document.project_id != project.id:
            return redirect(f"/projects/{project.slug}/import", err="Unknown document selected")
        if revision.strip():
            document.revision = revision.strip()

    column_mappings = {
        src: (target or "skip") for src, target in zip(src_cols, target_cols)
    }

    # A re-map that moves the identifier does not correct the document, it
    # replaces it: req_key is the sync key, so every existing requirement stops
    # matching, is marked deleted, and its links and annotations are orphaned.
    # The form states the count and asks for an acknowledgement; enforcing it
    # here rather than in a dialog means a stale or scripted post can't skip it.
    if orig_id_source or orig_id_template:
        new_id_source = next(
            (src for src, tgt in zip(src_cols, target_cols) if tgt == "RequirementID"), ""
        )
        identity_changed = (
            new_id_source != orig_id_source or id_template.strip() != orig_id_template
        )
        if identity_changed and id_change_ack != "1":
            return redirect(
                f"/projects/{project.slug}/documents/{document.id}/remap",
                err="This changes the RequirementID mapping, which replaces the document's "
                "requirements — tick the acknowledgement to confirm.",
            )

    # Keep the recipe with the document so it can be corrected later against the
    # stored file, instead of being reconstructed from memory.
    document.sheet_name = sheet_name or ""
    document.id_template = id_template.strip()
    if column_mappings:
        document.column_mappings = json.dumps(column_mappings)
    if pdf_settings:
        document.pdf_settings = pdf_settings

    try:
        summary = importer.run_import(
            db,
            project,
            document,
            path,
            sheet_name=sheet_name or None,
            column_mappings=column_mappings or None,
            id_template=id_template.strip() or None,
            original_filename=original_filename,
            pdf_settings=pdf_settings or None,
        )
    except InteractiveInputRequired as exc:
        db.rollback()
        return redirect(f"/projects/{project.slug}/import", err=str(exc))
    except Exception as exc:  # surface RM parsing errors to the user
        db.rollback()
        return redirect(f"/projects/{project.slug}/import", err=f"Import failed: {exc}")

    return templates.TemplateResponse(
        request=request,
        name="import_summary.html",
        context={"project": project, "document": document, "summary": summary},
    )


@router.get("/projects/{project_slug}/documents/{document_id}/settings")
def document_settings_form(
    project_slug: str, document_id: int, request: Request, db: Session = Depends(get_db)
):
    project = get_project_or_404(db, project_slug)
    document = db.get(Document, document_id)
    if document is None or document.project_id != project.id:
        return redirect(f"/projects/{project.slug}", err="Unknown document")
    return templates.TemplateResponse(
        request=request,
        name="document_settings.html",
        context={
            "project": project,
            "document": document,
            "others": [d for d in ordered_documents(project) if d.id != document.id],
        },
    )


@router.get("/projects/{project_slug}/documents/{document_id}/remap")
def document_remap_form(
    project_slug: str,
    document_id: int,
    request: Request,
    db: Session = Depends(get_db),
    sheet_name: str = "",
):
    """Re-open the column mapping for an already-imported document.

    Re-inspects the file the document was imported from, prefilled with the
    recipe that produced its current rows, so a mapping mistake can be corrected
    against the source rather than patched by hand row by row.
    """
    project = get_project_or_404(db, project_slug)
    document = db.get(Document, document_id)
    if document is None or document.project_id != project.id:
        return redirect(f"/projects/{project.slug}", err="Unknown document")
    if not document.stored_path:
        return redirect(
            f"/projects/{project.slug}/documents/{document.id}/settings",
            err=f"'{document.label}' was not created by importing a file — nothing to re-map",
        )
    try:
        path = importer.validate_stored_path(document.stored_path)
        if importer.detect_kind(path) == "pdf":
            # inspect_file has no PDF support (see pdf_setup.html for the real
            # PDF flow), and re-running the generic remap form against it would
            # silently re-extract with default settings — none of this
            # document's saved page range/crop/scheme — and mark every real
            # requirement removed. Not supported yet; refuse rather than corrupt.
            return redirect(
                f"/projects/{project.slug}/documents/{document.id}/settings",
                err=f"'{document.label}' was imported from a PDF — re-mapping it here "
                "isn't supported yet. Re-import as a new document to change its settings.",
            )
        inspection = importer.inspect_file(
            path, sheet_name=sheet_name or document.sheet_name or None
        )
    except ValueError as exc:
        return redirect(
            f"/projects/{project.slug}/documents/{document.id}/settings",
            err=f"Cannot re-read the source file: {exc}",
        )

    return templates.TemplateResponse(
        request=request,
        name="import_mapping.html",
        context={
            "project": project,
            "inspection": inspection,
            "original_filename": document.original_filename or path.name,
            "remap_document": document,
            "saved_mapping": document.mapping_dict(),
            "req_count": db.query(Requirement)
            .filter_by(document_id=document.id, status="active")
            .count(),
            "meta": {
                "doc_mode": str(document.id),
                "label": document.label,
                "title": document.title,
                "doc_code": document.doc_code,
                "revision": document.revision,
                "hierarchy_level": "" if document.hierarchy_level is None else document.hierarchy_level,
                "source_kind": document.source_kind,
                "id_template": document.id_template,
            },
        },
    )


@router.post("/projects/{project_slug}/documents/{document_id}/settings")
def document_settings_save(
    project_slug: str,
    document_id: int,
    db: Session = Depends(get_db),
    label: str = Form(...),
    title: str = Form(""),
    doc_code: str = Form(""),
    revision: str = Form(""),
    hierarchy_level: str = Form(""),
    source_kind: str = Form("third_party"),
    superseded_by: str = Form(""),
):
    project = get_project_or_404(db, project_slug)
    document = db.get(Document, document_id)
    if document is None or document.project_id != project.id:
        return redirect(f"/projects/{project.slug}", err="Unknown document")
    label = label.strip()
    if not label:
        return redirect(
            f"/projects/{project.slug}/documents/{document.id}/settings",
            err="Label must not be empty",
        )
    clash = (
        db.query(Document)
        .filter(Document.project_id == project.id, Document.label == label, Document.id != document.id)
        .first()
    )
    if clash:
        return redirect(
            f"/projects/{project.slug}/documents/{document.id}/settings",
            err=f"Another document is already labelled '{label}'",
        )
    document.label = label
    document.title = title.strip()
    document.doc_code = doc_code.strip()
    document.revision = revision.strip()
    document.hierarchy_level = int(hierarchy_level) if hierarchy_level.strip() else None
    document.source_kind = source_kind
    successor = db.get(Document, int(superseded_by)) if superseded_by.strip().isdigit() else None
    try:
        withdrawn = supersession.set_superseded(db, document, successor)
    except ValueError as exc:
        db.rollback()
        return redirect(f"/projects/{project.slug}/documents/{document.id}/settings", err=str(exc))
    db.commit()
    message = f"Settings of '{label}' saved"
    if withdrawn:
        message += (
            f" — superseded by '{successor.label}', {withdrawn} requirement(s) withdrawn"
            if successor else f" — no longer superseded, {withdrawn} requirement(s) restored"
        )
    return redirect(f"/projects/{project.slug}", msg=message)


@router.post("/projects/{project_slug}/documents/{document_id}/delete")
def delete_document(project_slug: str, document_id: int, db: Session = Depends(get_db)):
    project = get_project_or_404(db, project_slug)
    document = db.get(Document, document_id)
    if document is None or document.project_id != project.id:
        return redirect(f"/projects/{project.slug}", err="Unknown document")
    label = document.label
    # What this document superseded has no successor any more.
    for other in db.query(Document).filter_by(superseded_by_id=document.id):
        supersession.set_superseded(db, other, None)
    db.delete(document)
    db.flush()
    importer.rebuild_links(db, project)
    db.commit()
    return redirect(f"/projects/{project.slug}", msg=f"Document '{label}' deleted")
