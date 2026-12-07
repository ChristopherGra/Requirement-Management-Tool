from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.responses import RedirectResponse

from .models import Project

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

_STATIC_DIR = Path(__file__).parent / "static"


def static_url(name: str) -> str:
    """URL for a static file, stamped with its modification time.

    StaticFiles sends an ETag but no Cache-Control, so browsers are free to
    apply heuristic caching and reuse a stale script without revalidating —
    which is how an edited .js can keep running its previous version until a
    hard reload. Changing the URL whenever the file changes removes that
    class of "but I already fixed it" entirely.
    """
    path = _STATIC_DIR / name
    try:
        stamp = int(path.stat().st_mtime)
    except OSError:
        return f"/static/{name}"
    return f"/static/{name}?v={stamp}"


templates.env.globals["static_url"] = static_url


def get_project_or_404(db: Session, project_slug: str) -> Project:
    # Matched in Python, not by SQL column, because the slug (code_name) is
    # computed rather than stored — see Project.slug. Project counts are small
    # (single-user tool, one row per mission project), so the full scan is fine.
    project = next((p for p in db.query(Project).all() if p.slug == project_slug), None)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def redirect(url: str, msg: str = "", err: str = "") -> RedirectResponse:
    if msg:
        url += ("&" if "?" in url else "?") + "msg=" + quote(msg)
    if err:
        url += ("&" if "?" in url else "?") + "err=" + quote(err)
    return RedirectResponse(url, status_code=303)


def wants_json(request: Request) -> bool:
    """True when the caller asked for JSON instead of the post/redirect/get a
    plain form submit expects — i.e. a background save from the browser."""
    return "application/json" in request.headers.get("accept", "")
