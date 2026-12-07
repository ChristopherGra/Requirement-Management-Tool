"""Superseded documents and the parent references lost with them.

The shape these tests keep returning to is the real one: an old parent
document, the document that replaced it, and a software requirement that
still names an old identifier.

    old / OLD-1 .. (withdrawn)        new / NEW-1 ..
                 \\                      /
                  sw / SW-1  (names a parent in one, the other, or both)
"""
import pytest

from rm_sprint.models import ChangeRecord, Document, Project, Requirement
from rm_sprint.services import importer
from rm_sprint.services.supersession import (
    _mention_re,
    auto_supersede,
    lost_parent_refs,
    set_superseded,
    superseded_comparison,
    word_diff,
)

TEXT = "The system shall be able to switch the test lamp off directly."


@pytest.fixture
def world(db, make_requirement):
    project = Project(code="S", name="Supersession")
    db.add(project)
    db.flush()
    docs = {}
    for label, level in (("old", 0), ("new", 0), ("sw", 1)):
        docs[label] = Document(project_id=project.id, label=label, hierarchy_level=level)
        db.add(docs[label])
    db.flush()

    def req(label, key, parents="", **fields):
        return make_requirement(docs[label], key, parent_refs=parents, **fields)

    def relink():
        db.flush()
        importer.rebuild_links(db, project)
        db.flush()

    return {"project": project, "docs": docs, "req": req, "relink": relink}


def _lost(db, world):
    return [(l.child.req_key, l.parent.req_key, [(s.requirement.req_key, s.basis) for s in l.successors])
            for l in lost_parent_refs(db, world["project"])]


# ---------------------------------------------------------------- the switch

def test_superseding_withdraws_every_requirement_and_says_why(db, world):
    old = world["req"]("old", "OLD-1")
    assert set_superseded(db, world["docs"]["old"], world["docs"]["new"]) == 1
    db.flush()
    assert old.status == "deleted"
    change = db.query(ChangeRecord).filter_by(requirement_id=old.id).one()
    assert (change.old_value, change.new_value) == ("active", "deleted")
    assert "superseded by new" in change.note


def test_taking_the_mark_back_restores_what_the_source_did_not_delete(db, world):
    kept = world["req"]("old", "OLD-1")
    gone = world["req"]("old", "OLD-2", notes="Deleted in issue 2", status="deleted")
    set_superseded(db, world["docs"]["old"], world["docs"]["new"])
    assert set_superseded(db, world["docs"]["old"], None) == 1
    assert (kept.status, gone.status) == ("active", "deleted")


def test_a_circle_is_refused(db, world):
    set_superseded(db, world["docs"]["old"], world["docs"]["new"])
    db.flush()
    with pytest.raises(ValueError, match="circle"):
        set_superseded(db, world["docs"]["new"], world["docs"]["old"])


# ------------------------------------------------------- lost parent references

def test_a_reference_into_a_superseded_document_is_listed_with_its_named_successor(db, world):
    world["req"]("old", "OLD-1", definition="Old wording.")
    world["req"]("new", "NEW-1", definition="Entirely different words.", updates_made="was OLD 1")
    world["req"]("sw", "SW-1", parents="OLD-1")
    set_superseded(db, world["docs"]["old"], world["docs"]["new"])
    world["relink"]()
    assert _lost(db, world) == [("SW-1", "OLD-1", [("NEW-1", "named")])]


def test_a_reference_carried_over_is_not_listed(db, world):
    """SW-1 still names OLD-1, but it also names the requirement that took
    OLD-1's place — the old identifier is only history."""
    world["req"]("old", "OLD-1")
    world["req"]("new", "NEW-1", updates_made="was OLD-1")
    world["req"]("sw", "SW-1", parents="OLD-1 NEW-1")
    set_superseded(db, world["docs"]["old"], world["docs"]["new"])
    world["relink"]()
    assert _lost(db, world) == []


def test_carried_over_counts_through_an_intermediate_level(db, world, make_requirement):
    """Case: the software names an instrument TRS row, and it is that row's parent in
    the IRD which took over the ICD-X requirement."""
    project, docs = world["project"], world["docs"]
    mid = Document(project_id=project.id, label="mid", hierarchy_level=1)
    docs["sw"].hierarchy_level = 2
    db.add(mid)
    db.flush()
    world["req"]("old", "OLD-1")
    world["req"]("new", "NEW-1", updates_made="was OLD-1")
    make_requirement(mid, "MID-1", parent_refs="NEW-1")
    world["req"]("sw", "SW-1", parents="OLD-1 MID-1")
    set_superseded(db, docs["old"], docs["new"])
    world["relink"]()
    assert _lost(db, world) == []


def test_the_same_text_under_a_new_identifier_is_found(db, world):
    """The human error this exists for: a requirement deleted and written again
    under a new identifier, with nothing recording the link."""
    world["req"]("new", "OLD-1", definition=TEXT, status="deleted")  # dropped by the new issue
    world["req"]("new", "NEW-7", definition=TEXT)
    world["req"]("new", "NEW-8", definition="The spacecraft shall survive the launch environment.")
    world["req"]("sw", "SW-1", parents="OLD-1")
    world["relink"]()
    (lost,) = lost_parent_refs(db, world["project"])
    (successor,) = lost.successors
    assert (successor.requirement.req_key, successor.basis, successor.score) == ("NEW-7", "text", 1.0)


def test_the_same_text_already_named_as_parent_is_carried_over(db, world):
    world["req"]("new", "OLD-1", definition=TEXT, status="deleted")
    world["req"]("new", "NEW-7", definition=TEXT)
    world["req"]("sw", "SW-1", parents="OLD-1 NEW-7")
    world["relink"]()
    assert _lost(db, world) == []


def test_an_empty_text_resembles_nothing(db, world):
    """Two empty strings compare as identical: an old requirement without text
    was once bound to the first current row that had none either."""
    world["req"]("new", "OLD-1", definition="", status="deleted")
    world["req"]("new", "NEW-7", definition="")
    world["req"]("sw", "SW-1", parents="OLD-1")
    world["relink"]()
    assert _lost(db, world) == [("SW-1", "OLD-1", [])]


def test_a_live_parent_is_nobodys_lost_reference(db, world):
    world["req"]("new", "NEW-1")
    world["req"]("sw", "SW-1", parents="NEW-1")
    world["relink"]()
    assert _lost(db, world) == []


def test_an_identifier_is_recognised_whatever_separates_its_parts():
    assert _mention_re("ICD-X-IRD-98765").search("was ICD-X IRD 98765 | to be reviewed")
    assert not _mention_re("ICD-X-IRD-9876").search("was ICD-X IRD 98765")
    assert not _mention_re("OLD-1").search("COLD-1")


# ------------------------------------------------------ automatic supersession

def test_a_document_that_took_over_every_reference_supersedes_the_old_one(db, world):
    world["req"]("old", "OLD-1")
    world["req"]("old", "OLD-2")
    world["req"]("new", "NEW-1", updates_made="was OLD-1")
    world["req"]("new", "NEW-2", updates_made="was OLD-2")
    world["req"]("sw", "SW-1", parents="OLD-1 NEW-1")
    world["req"]("sw", "SW-2", parents="OLD-2 NEW-2")
    world["relink"]()
    assert auto_supersede(db, world["project"], world["docs"]["new"]) == [world["docs"]["old"]]
    assert world["docs"]["old"].superseded_by_id == world["docs"]["new"].id
    assert {r.status for r in db.query(Requirement).filter_by(document_id=world["docs"]["old"].id)} == {"deleted"}


def test_one_reference_left_behind_keeps_the_old_document_live(db, world):
    world["req"]("old", "OLD-1")
    world["req"]("old", "OLD-2")
    world["req"]("new", "NEW-1", updates_made="was OLD-1")
    world["req"]("sw", "SW-1", parents="OLD-1 NEW-1")
    world["req"]("sw", "SW-2", parents="OLD-2")  # nothing took OLD-2 over
    world["relink"]()
    assert auto_supersede(db, world["project"], world["docs"]["new"]) == []
    assert world["docs"]["old"].superseded_by_id is None


def test_a_document_nothing_refers_to_is_left_alone(db, world):
    world["req"]("old", "OLD-1")
    world["req"]("new", "NEW-1", updates_made="was OLD-1")
    world["relink"]()
    assert auto_supersede(db, world["project"], world["docs"]["new"]) == []


def test_a_document_on_another_level_never_supersedes(db, world):
    """A derived document naming its parents' old identifiers is a child, not
    a replacement."""
    world["req"]("old", "OLD-1")
    world["req"]("sw", "SW-1", parents="OLD-1", updates_made="was OLD-1")
    world["relink"]()
    assert auto_supersede(db, world["project"], world["docs"]["sw"]) == []


# ------------------------------------------------------------------ the views

def test_resolve_view_lists_the_lost_reference_and_its_candidate(client, db, world):
    world["req"]("new", "OLD-1", definition=TEXT, status="deleted")
    world["req"]("new", "NEW-7", definition=TEXT)
    world["req"]("sw", "SW-1", parents="OLD-1")
    world["relink"]()
    db.commit()
    html = client.get(f"/projects/{world['project'].slug}/resolve").text
    assert "Parent references lost to a withdrawn requirement" in html
    assert "NEW-7" in html and "same text 1.00" in html


def test_settings_switch_supersedes_and_the_overview_says_so(client, db, world):
    world["req"]("old", "OLD-1")
    db.commit()
    old, new = world["docs"]["old"], world["docs"]["new"]
    response = client.post(
        f"/projects/{world['project'].slug}/documents/{old.id}/settings",
        data={"label": "old", "hierarchy_level": "0", "superseded_by": str(new.id)},
        follow_redirects=True,
    )
    assert "superseded by new" in response.text
    assert db.query(Requirement).filter_by(document_id=old.id).one().status == "deleted"
    # Its table opens on all rows: on "active" it would be empty.
    table = client.get(f"/projects/{world['project'].slug}/documents/{old.id}/requirements").text
    assert "OLD-1" in table


def test_deleting_the_successor_takes_the_mark_back(client, db, world):
    world["req"]("old", "OLD-1")
    old, new = world["docs"]["old"], world["docs"]["new"]
    set_superseded(db, old, new)
    db.commit()
    client.post(f"/projects/{world['project'].slug}/documents/{new.id}/delete")
    assert old.superseded_by_id is None
    assert db.query(Requirement).filter_by(document_id=old.id).one().status == "active"


@pytest.mark.rm
def test_importing_into_a_superseded_document_creates_withdrawn_rows(db, world):
    """The old issue imported after the new one: what the new one already holds
    is skipped as a conflict, the rest arrives withdrawn."""
    from pathlib import Path

    project, docs = world["project"], world["docs"]
    world["req"]("new", "M-001")  # carried over by identifier
    set_superseded(db, docs["old"], docs["new"])
    db.flush()
    fixture = Path(__file__).parent / "fixtures" / "mini.csv"
    stored = importer.save_upload(project, "mini.csv", fixture.read_bytes())
    summary = importer.run_import(db, project, docs["old"], stored, original_filename="mini.csv")
    assert summary.conflicts == ["M-001"] and summary.created == 3
    assert {r.status for r in db.query(Requirement).filter_by(document_id=docs["old"].id)} == {"deleted"}
    assert summary.marked_deleted == []  # nothing the file itself marks deleted


def test_a_named_successor_that_was_deleted_too_is_shown_and_carries_nothing(db, world):
    """Case: the IRD took the ICD-X requirement over and then deleted it."""
    world["req"]("old", "OLD-1")
    world["req"]("new", "NEW-1", updates_made="was OLD-1", status="deleted")
    world["req"]("sw", "SW-1", parents="OLD-1 NEW-1")
    set_superseded(db, world["docs"]["old"], world["docs"]["new"])
    world["relink"]()
    (lost,) = [l for l in lost_parent_refs(db, world["project"]) if l.parent.req_key == "OLD-1"]
    assert [(s.requirement.req_key, s.basis) for s in lost.successors] == [("NEW-1", "named")]


# --------------------------------------------------------- the comparison view

def test_the_comparison_shows_what_replaced_an_old_requirement_and_who_traced_to_it(db, world):
    """OLD-1 was carried into NEW-1 (named), and SW-1 recorded its own re-bind
    from OLD-1 to NEW-2: both replacements, SW-1 as the old trace."""
    world["req"]("old", "OLD-1", definition="The unit shall report its mode.")
    world["req"]("old", "OLD-2", definition="Nobody ever cited this one.")
    world["req"]("new", "NEW-1", definition="The unit shall report its operating mode.", updates_made="was OLD-1")
    world["req"]("new", "NEW-2", definition="Mode reports go out every second.")
    world["req"]("sw", "SW-1", parents="NEW-2", original_esa_identifier="OLD-1",
                 updates_made="OLD-1 -> NEW-2: picked up by reading")
    set_superseded(db, world["docs"]["old"], world["docs"]["new"])
    world["relink"]()
    view = superseded_comparison(db, world["project"], world["docs"]["old"])
    assert (view.total, view.with_trace) == (2, 1)
    (row,) = view.rows
    assert [(r.requirement.req_key, r.basis) for r in row.replacements] == [("NEW-1", "named"), ("NEW-2", "re-bound")]
    assert [r.req_key for r in row.replacements[1].by] == ["SW-1"]
    (child,) = row.trace
    assert (child.requirement.req_key, child.still_names, [p.req_key for p in child.now]) == ("SW-1", False, ["NEW-2"])
    assert len(superseded_comparison(db, world["project"], world["docs"]["old"], everything=True).rows) == 2


def test_without_a_recorded_successor_the_closest_text_is_offered(db, world):
    world["req"]("old", "OLD-1", definition=TEXT)
    world["req"]("new", "NEW-7", definition=TEXT)
    world["req"]("sw", "SW-1", parents="OLD-1")
    set_superseded(db, world["docs"]["old"], world["docs"]["new"])
    world["relink"]()
    (row,) = superseded_comparison(db, world["project"], world["docs"]["old"]).rows
    assert [(r.requirement.req_key, r.basis, r.score) for r in row.replacements] == [("NEW-7", "text", 1.0)]
    assert row.trace[0].still_names


def test_word_diff_marks_removed_and_added_words():
    assert word_diff("report its mode.", "report its operating mode.") == [
        ("equal", "report its "), ("ins", "operating "), ("equal", "mode."),
    ]
    assert word_diff("a b", "a c") == [("equal", "a "), ("del", "b"), ("ins", "c")]


def test_the_superseded_tab_appears_only_with_a_superseded_document(client, db, world):
    world["req"]("old", "OLD-1", definition="Old words here.")
    world["req"]("new", "NEW-1", definition="New words here.", updates_made="was OLD-1")
    world["req"]("sw", "SW-1", parents="OLD-1")
    db.commit()
    slug = world["project"].slug
    assert "/superseded" not in client.get(f"/projects/{slug}").text
    set_superseded(db, world["docs"]["old"], world["docs"]["new"])
    world["relink"]()
    db.commit()
    assert f"/projects/{slug}/superseded" in client.get(f"/projects/{slug}").text
    html = client.get(f"/projects/{slug}/superseded").text
    assert "OLD-1" in html and "NEW-1" in html
    assert '<del class="diff-del">Old </del><ins class="diff-ins">New </ins>' in html


def test_a_reason_naming_other_identifiers_is_not_old_trace(db, world):
    """"OLD-2 -> NEW-2: OLD-1 to OLD-3 deleted" re-binds OLD-2; OLD-1 only appears in the reason."""
    world["req"]("old", "OLD-1")
    world["req"]("old", "OLD-2")
    world["req"]("new", "NEW-2")
    world["req"]("sw", "SW-1", parents="NEW-2", updates_made="OLD-2 -> NEW-2: OLD-1 to OLD-3 deleted")
    set_superseded(db, world["docs"]["old"], world["docs"]["new"])
    world["relink"]()
    assert [row.old.req_key for row in superseded_comparison(db, world["project"], world["docs"]["old"]).rows] == ["OLD-2"]
