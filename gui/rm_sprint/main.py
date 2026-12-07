from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.responses import RedirectResponse

from .database import init_db
from .routers import documents, exports, glossary, projects, requirements

app = FastAPI(title="RM-SPRINT Requirements Management")

init_db()

app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
app.mount("/img", StaticFiles(directory=str(Path(__file__).parent.parent / "img")), name="img")

app.include_router(projects.router)
app.include_router(documents.router)
app.include_router(requirements.router)
app.include_router(exports.router)
app.include_router(glossary.router)


@app.get("/")
def root():
    return RedirectResponse("/projects")
