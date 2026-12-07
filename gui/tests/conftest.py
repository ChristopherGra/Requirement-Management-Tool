"""Shared test setup.

The first thing this file does is repoint the application at a throwaway data
directory, and it does so *before* importing anything from rm_sprint. That
ordering is not stylistic: rm_sprint.config builds its Settings at import time
and rm_sprint.database opens the engine from those settings at import time, so
by the time any rm_sprint module has been imported the database choice is
already made and cannot be taken back. Setting the environment here — conftest
is imported before test modules — is what guarantees a test can never write to
data/rm_sprint.sqlite3.
"""
import os
import shutil
import tempfile
from pathlib import Path

_TEST_DATA_DIR = Path(tempfile.mkdtemp(prefix="rm-sprint-tests-"))
os.environ["RM_SPRINT_DATA_DIR"] = str(_TEST_DATA_DIR)
os.environ["RM_SPRINT_DB_URL"] = f"sqlite:///{_TEST_DATA_DIR / 'test.sqlite3'}"

# Only now is it safe to import the application.
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from rm_sprint.database import Base, SessionLocal, engine, get_db  # noqa: E402
from rm_sprint.main import app  # noqa: E402
from rm_sprint.models import (  # noqa: E402
    Document,
    Project,
    Requirement,
    RequirementLink,
)

FIXTURES = Path(__file__).parent / "fixtures"


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TEST_DATA_DIR, ignore_errors=True)


@pytest.fixture(scope="session", autouse=True)
def guard_production_database():
    """Fail the whole run rather than let it touch the real database.

    Cheap insurance against someone importing rm_sprint from a root-level
    conftest later, which would silently restore the production settings and
    point every test at live project data.
    """
    url = str(engine.url)
    assert str(_TEST_DATA_DIR) in url, f"tests are pointed at {url}"
    assert "data/rm_sprint.sqlite3" not in url


@pytest.fixture
def db():
    """A clean database for one test.

    Rows are deleted rather than the schema rebuilt: emptying five small tables
    is much faster than create_all/drop_all per test, and it keeps the
    additive-migration path in init_db() exercised exactly once per session,
    the way production runs it.
    """
    session = SessionLocal()
    for table in reversed(Base.metadata.sorted_tables):
        session.execute(table.delete())
    session.commit()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(db):
    """The app, wired to the same session the test uses.

    Sharing one session means a test can seed rows, call an endpoint, and read
    the result back without committing and re-querying — and it keeps requests
    inside the same throwaway database.
    """

    def _get_db():
        yield db

    app.dependency_overrides[get_db] = _get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _make_requirement(db, document, key, **fields):
    req = Requirement(
        project_id=document.project_id, document_id=document.id, req_key=key, **fields
    )
    db.add(req)
    db.flush()
    return req


def _link(db, parent, child):
    """A resolved trace edge, as rebuild_links would have created it."""
    db.add(
        RequirementLink(
            project_id=parent.project_id,
            parent_id=parent.id,
            child_id=child.id,
            parent_key=parent.req_key,
            resolved=True,
        )
    )
    db.flush()


# Handed to tests as fixtures rather than imported from this file: conftest is
# loaded by pytest as a plugin, not as a module on the import path, so
# "from .conftest import ..." only works by accident of how the run was started.
@pytest.fixture
def make_requirement(db):
    def factory(document, key, **fields):
        return _make_requirement(db, document, key, **fields)

    return factory


@pytest.fixture
def make_link(db):
    def factory(parent, child):
        _link(db, parent, child)

    return factory


@pytest.fixture
def seed_project(db):
    """A project with one document, for tests that need somewhere to put a row."""

    def factory(code="T", label="d", level=0):
        project = Project(code=code, name=f"{code} project")
        db.add(project)
        db.flush()
        doc = Document(project_id=project.id, label=label, hierarchy_level=level)
        db.add(doc)
        db.flush()
        return project, doc

    return factory


@pytest.fixture
def chain(db):
    """A three-level flowdown, shaped so one hop does not explain the aggregate.

        L0/top-1  (no compliance of its own)
          └─ L1/mid-1   compliance C
               └─ L2/leaf-1  compliance NC

    Worst-case aggregation makes top-1's traced compliance NC, which comes from
    the *grandchild*. Expanding top-1's Direct Links shows only mid-1's "C", so
    this is exactly the case the "+N deeper" marker exists for. Several tests
    lean on that, so it is built once here rather than in each of them.
    """
    project = Project(code="T", name="Test project")
    db.add(project)
    db.flush()
    docs = {}
    for level, label in enumerate(("top", "mid", "leaf")):
        doc = Document(project_id=project.id, label=label, hierarchy_level=level)
        db.add(doc)
        docs[label] = doc
    db.flush()

    top = _make_requirement(db, docs["top"], "top-1")
    mid = _make_requirement(db, docs["mid"], "mid-1", compliance="C", applicability="Y")
    leaf = _make_requirement(db, docs["leaf"], "leaf-1", compliance="NC", applicability="Y")
    _link(db, top, mid)
    _link(db, mid, leaf)
    db.commit()
    return {"project": project, "docs": docs, "top": top, "mid": mid, "leaf": leaf}
