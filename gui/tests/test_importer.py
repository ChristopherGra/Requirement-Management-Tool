"""The import pipeline, end to end, against a real four-row file.

Marked `rm` because these actually load the RM library and parse a file — about
a second each rather than a millisecond. They earn it: import is the only place
that writes thousands of rows at once, it is where the real subsystem data was
silently destroyed, and it is the one path whose failure is expensive to undo.

The fixture (tests/fixtures/mini.csv) is deliberately awkward:
  M-001  ParentID "Created", Applicability N with a stale Compliance C
  M-002  SubSysApplicability holding a two-entry list across a line break
  M-003  Applicability N with empty Compliance
  M-004  a parent that does not exist, and a Compliance wrapped across lines
"""
from pathlib import Path

import pytest

from rm_sprint.models import ChangeRecord, Document, Project
from rm_sprint.services import importer

pytestmark = pytest.mark.rm

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def imported(db):
    """Import mini.csv into a fresh project and hand back the summary."""
    project = Project(code="IMP", name="Import test")
    db.add(project)
    db.flush()
    doc = Document(project_id=project.id, label="Mini", hierarchy_level=0)
    db.add(doc)
    db.flush()
    stored = importer.save_upload(project, "mini.csv", (FIXTURES / "mini.csv").read_bytes())
    summary = importer.run_import(db, project, doc, stored, original_filename="mini.csv")
    db.commit()
    return {"project": project, "doc": doc, "path": stored, "summary": summary}


def _by_key(db, project):
    from rm_sprint.models import Requirement

    return {
        r.req_key: r
        for r in db.query(Requirement).filter_by(project_id=project.id).all()
    }


def test_all_rows_arrive(db, imported):
    assert imported["summary"].created == 4
    assert set(_by_key(db, imported["project"])) == {"M-001", "M-002", "M-003", "M-004"}


def test_applicability_lands_in_applicability(db, imported):
    """The subsystem data loss, caught at the level it happened.

    RM's alias table sent the source "Applicability" column into
    SubSysApplicability and dropped the subsystem abbreviations entirely — for
    every real document, silently, with nothing in the import summary to say
    so. Both columns must survive, in their own fields.
    """
    rows = _by_key(db, imported["project"])
    assert rows["M-001"].applicability == "N"
    assert rows["M-001"].subsys_applicability == "OBC"


def test_subsystem_lists_are_flattened_not_lost(db, imported):
    """A line break inside SubSysApplicability separates two subsystems. It is
    collapsed to a space so the value reads on one line, and must not be
    deleted (which would weld "GNCASW" into a subsystem that does not exist)."""
    assert _by_key(db, imported["project"])["M-002"].subsys_applicability == "GNC ASW"


def test_short_values_are_cleaned_on_the_way_in(db, imported):
    """M-004's Compliance is wrapped across two lines in the source."""
    assert _by_key(db, imported["project"])["M-004"].compliance == "C C"
    assert imported["summary"].cleaned_values


def test_the_applicability_rule_is_applied_at_import(db, imported):
    """Not only on manual edits: a file may itself contain the contradiction,
    and the rule is meant to hold for every requirement in the database."""
    rows = _by_key(db, imported["project"])
    assert rows["M-001"].compliance == "-"   # was C in the file
    assert rows["M-003"].compliance == "-"   # was empty
    assert set(imported["summary"].applicability_forced) == {"M-001", "M-003"}


def test_origin_and_external_parents_are_told_apart(db, imported):
    """"Created" states the requirement originates here — nothing to resolve.
    "M-999" names a parent that is genuinely missing. Conflating them either
    invents work or hides it."""
    summary = imported["summary"]
    assert summary.links_origin == 1        # M-001
    assert summary.links_external == 1      # M-004 -> M-999
    assert summary.links_resolved == 2      # M-002, M-003 -> M-001


def test_the_recipe_is_available_for_a_re_map(db, imported):
    """A mapping cannot be corrected later if it was never recorded — which is
    why the real sheet and mapping had to be reconstructed by hand."""
    assert importer.inspect_file(imported["path"]).auto_mapping["applicability"] == "Applicability"


# ---------------------------------------------------------- re-importing

def test_re_import_is_idempotent(db, imported):
    """A re-map re-runs the import in place, so running it twice must be a
    no-op. If it were not, every re-map would inflate the change log and the
    summary would report work that did not happen — and you could not trust the
    "0 created, 0 deleted" that makes a re-map safe to accept.
    """
    before = db.query(ChangeRecord).count()
    summary = importer.run_import(
        db, imported["project"], imported["doc"], imported["path"]
    )
    db.commit()
    assert (summary.created, summary.updated, summary.removed) == (0, 0, 0)
    assert summary.unchanged == 4
    assert db.query(ChangeRecord).count() == before


def test_re_import_reports_the_manual_edits_it_overwrites(db, imported):
    """Losing a hand-typed value to a re-import is acceptable; losing it
    silently is not. Provenance comes from the change log — the most recent
    change to a field decides whether it counted as manual."""
    from rm_sprint.services.changes import record_change

    req = _by_key(db, imported["project"])["M-002"]
    record_change(db, req, "Title", req.title, "Edited by hand", source="manual")
    req.title = "Edited by hand"
    db.commit()

    summary = importer.run_import(
        db, imported["project"], imported["doc"], imported["path"]
    )
    db.commit()
    assert [(k, c) for k, c, _, _ in summary.overwritten_edits] == [("M-002", "Title")]
    assert _by_key(db, imported["project"])["M-002"].title == "Second"


def test_a_row_that_vanishes_is_marked_not_dropped(db, imported):
    """Requirements are never deleted by an import: history and existing links
    would go with them. They are marked, and reappear if the row comes back."""
    from rm_sprint.models import Requirement

    extra = Requirement(
        project_id=imported["project"].id,
        document_id=imported["doc"].id,
        req_key="M-OLD",
    )
    db.add(extra)
    db.commit()

    summary = importer.run_import(
        db, imported["project"], imported["doc"], imported["path"]
    )
    db.commit()
    assert summary.removed == 1
    db.refresh(extra)
    assert extra.status == "deleted"


# ------------------------------------------------ csvsimple sources, deletions

SW_TEMPLATE = "R-{Cat}-{N}/{Type}{Ver}"
SW_MAPPING = {
    "cat": "skip",
    "n": "skip",
    "closeout": "ComplianceNotes",
    "test": "VerificationNotes",
    "codetrace": "ReferenceDocument",
}


@pytest.fixture
def imported_sw(db):
    """Import mini_sw.csv_SEMICOLON — the UVIE software requirement file shape:
    brace-grouped fields, a semicolon inside braces, a blank Type, and a row
    whose Definition withdraws it ("Deleted, moved to ...")."""
    project = Project(code="SW", name="Software")
    db.add(project)
    db.flush()
    doc = Document(project_id=project.id, label="SW", hierarchy_level=4)
    db.add(doc)
    db.flush()
    name = "mini_sw.csv_SEMICOLON"
    stored = importer.save_upload(project, name, (FIXTURES / name).read_bytes())
    summary = importer.run_import(
        db, project, doc, stored, column_mappings=SW_MAPPING, id_template=SW_TEMPLATE,
        original_filename=name,
    )
    db.commit()
    return {"project": project, "doc": doc, "path": stored, "summary": summary}


def test_csvsimple_braces_are_grouping_not_content(db, imported_sw):
    """Read the RFC 4180 way, the braces land in the stored text (213 UVIE
    definitions) and a semicolon inside them splits the row until pandas
    drops it (5 rows in one real file). csvsimple is what these files are written for."""
    rows = _by_key(db, imported_sw["project"])
    assert rows["R-GEN-1.0/P/R"].definition == r"The software shall route TMs; see \textbf{RD-01}"
    assert rows["R-GEN-3.0/P/A"].definition == 'Count the "squash count", then stop'


def test_template_ids_skip_blank_cells(db, imported_sw):
    """RM's own template turns a blank Type into the text "nan"."""
    assert set(_by_key(db, imported_sw["project"])) == {
        "R-GEN-1.0/P/R", "R-GEN-2.0/T", "R-GEN-3.0/P/A",
    }


def test_rows_the_source_marks_deleted_are_kept_but_deleted(db, imported_sw):
    rows = _by_key(db, imported_sw["project"])
    assert rows["R-GEN-2.0/T"].status == "deleted"
    assert rows["R-GEN-1.0/P/R"].status == "active"
    assert imported_sw["summary"].deleted_in_source == 1
    assert imported_sw["summary"].marked_deleted == ["R-GEN-2.0/T"]


def test_deleted_requirements_keep_their_trace_links(db, imported_sw):
    """Both directions: the deleted row still names its parent, and its child
    still resolves to it instead of becoming an unresolved external reference."""
    from rm_sprint.models import RequirementLink

    rows = _by_key(db, imported_sw["project"])
    edges = {
        (link.child.req_key, link.parent.req_key)
        for link in db.query(RequirementLink).filter_by(resolved=True)
    }
    assert ("R-GEN-2.0/T", "R-GEN-1.0/P/R") in edges
    assert ("R-GEN-3.0/P/A", "R-GEN-2.0/T") in edges
    assert imported_sw["summary"].links_external == 0
    assert rows["R-GEN-3.0/P/A"].status == "active"


def test_re_import_with_deleted_rows_is_idempotent(db, imported_sw):
    before = db.query(ChangeRecord).count()
    summary = importer.run_import(
        db, imported_sw["project"], imported_sw["doc"], imported_sw["path"],
        column_mappings=SW_MAPPING, id_template=SW_TEMPLATE,
    )
    db.commit()
    assert (summary.created, summary.updated, summary.removed, summary.restored) == (0, 0, 0, 0)
    assert summary.marked_deleted == []
    assert db.query(ChangeRecord).count() == before


def test_columns_the_file_does_not_carry_are_left_alone(db, imported_sw):
    """The software csv has no Applicability/Compliance. Verdicts recorded for
    it elsewhere must survive the next re-import instead of being blanked."""
    req = _by_key(db, imported_sw["project"])["R-GEN-1.0/P/R"]
    req.applicability, req.compliance = "A", "C"
    db.commit()
    summary = importer.run_import(
        db, imported_sw["project"], imported_sw["doc"], imported_sw["path"],
        column_mappings=SW_MAPPING, id_template=SW_TEMPLATE,
    )
    db.commit()
    req = _by_key(db, imported_sw["project"])["R-GEN-1.0/P/R"]
    assert (req.applicability, req.compliance) == ("A", "C")
    assert summary.updated == 0


def test_notes_marker_deletes_and_its_removal_restores(db, imported):
    """The DOORS workbooks mark a withdrawn requirement with "deleted" in Notes.
    Taking the marker out again brings the requirement back."""
    import shutil

    marked = imported["path"].with_name("mini_marked.csv")
    text = imported["path"].read_text().replace(";a note;", ";Deleted - superseded;")
    marked.write_text(text)
    summary = importer.run_import(db, imported["project"], imported["doc"], marked)
    db.commit()
    assert summary.marked_deleted == ["M-001"]
    assert _by_key(db, imported["project"])["M-001"].status == "deleted"

    shutil.copy(imported["path"], marked)
    summary = importer.run_import(db, imported["project"], imported["doc"], marked)
    db.commit()
    assert summary.restored == 1
    assert _by_key(db, imported["project"])["M-001"].status == "active"


def test_a_note_that_only_mentions_deletion_is_not_a_marker():
    assert importer.is_marked_deleted({"Notes": "deleted"})
    assert importer.is_marked_deleted({"Definition": "  Deleted, not applicable"})
    assert not importer.is_marked_deleted({"Notes": "to be deleted from MRD later"})
    assert not importer.is_marked_deleted({"Notes": "deletedness"})


def test_source_text_is_stored_as_written(db):
    """RM transliterates every cell to ASCII for its own outputs: "250µs" became
    "250s" and 10⁻⁶ lost its minus sign — meaning lost, in every real
    document. The database keeps what the source says."""
    project = Project(code="UTF", name="Unicode")
    db.add(project)
    db.flush()
    doc = Document(project_id=project.id, label="U", hierarchy_level=0)
    db.add(doc)
    db.flush()
    text = "Accuracy of 250µs (TBC) ≤ 4.2 × 10⁻⁶ m s⁻² at 20 °C, ±5 Ω — “quoted” § 2.7"
    content = f"RequirementID;Definition\nU-1;{text}\n".encode("utf-8")
    stored = importer.save_upload(project, "unicode.csv", content)
    importer.run_import(db, project, doc, stored, original_filename="unicode.csv")
    db.commit()
    assert _by_key(db, project)["U-1"].definition == text
