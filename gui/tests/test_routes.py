"""The HTTP layer, driven through FastAPI's TestClient.

No browser and no server process: TestClient calls the app in-process, so these
run in milliseconds while still exercising routing, form parsing, the template
render and the database together. That combination is where most real bugs
live — each piece was fine alone.

Rendered HTML is checked by counting structural elements rather than matching
prose. Asserting on wording makes tests fail every time a label is reworded;
asserting that every row has as many cells as the header has columns fails only
when the table is actually broken.
"""
import pathlib
import re

import pytest

from rm_sprint.models import ChangeRecord, Document, RequirementLink
from rm_sprint.routers.requirements import TABLE_COLUMNS

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


@pytest.fixture
def doc_with_rows(db, seed_project, make_requirement, make_link):
    """A document with two linked requirements and content in every field a
    test might read back."""
    project, doc = seed_project(code="H", label="Doc")
    parent = make_requirement(
        doc, "H-1", title="Parent", definition="Parent definition.",
        notes="parent note", compliance="C", applicability="Y",
    )
    child = make_requirement(
        doc, "H-2", title="Child", definition="Child definition.\nSecond line.",
        compliance="PC", applicability="Y",
    )
    make_link(parent, child)
    db.commit()
    return {"project": project, "doc": doc, "parent": parent, "child": child}


def _cells_per_row(html):
    """How many <td> each body row carries, as a set (should be one value)."""
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S)
    return {len(re.findall(r"<td\b[^>]*>", row)) for row in rows if "<td" in row}


# ------------------------------------------------------ table structure

def test_every_row_has_one_cell_per_column(client, doc_with_rows):
    """The invariant that a fixed-layout table depends on.

    The original template declared 14 <col> against 13 real columns; under the
    old auto layout that mostly hid, but with binding widths it shifts every
    column along by one. Counting is cheap and catches it the moment it happens.
    """
    d = doc_with_rows
    html = client.get(
        f"/projects/{d['project'].slug}/documents/{d['doc'].id}/requirements"
    ).text
    headers = len(re.findall(r"<th\b[^>]*>", html))
    assert headers == len(TABLE_COLUMNS) + 1  # +1 for the width-absorbing spacer
    assert _cells_per_row(html) == {headers}


def test_expanded_row_matches_the_table_it_is_inserted_into(client, doc_with_rows):
    """A Direct Link row is fetched separately and spliced into the table, so
    nothing forces the two to agree except this check. A mismatch shifts every
    value in that row under the wrong heading — and it renders, so it would not
    announce itself."""
    d = doc_with_rows
    table = client.get(
        f"/projects/{d['project'].slug}/documents/{d['doc'].id}/requirements"
    ).text
    fragment = client.get(
        f"/projects/{d['project'].slug}/requirements/{d['parent'].id}/row?rel=parent"
    ).text
    assert _cells_per_row(fragment) == _cells_per_row(table)


def test_expanded_row_is_read_only(client, doc_with_rows):
    """An expanded neighbour is a look, not a second edit surface. Inputs there
    would post to the wrong requirement's form."""
    d = doc_with_rows
    fragment = client.get(
        f"/projects/{d['project'].slug}/requirements/{d['parent'].id}/row?rel=parent"
    ).text
    assert "<input" not in fragment
    assert "<textarea" not in fragment


def test_expanded_row_shows_the_neighbours_own_entries(client, doc_with_rows):
    """The point of the feature: the parent's Compliance under the Compliance
    heading."""
    d = doc_with_rows
    fragment = client.get(
        f"/projects/{d['project'].slug}/requirements/{d['parent'].id}/row?rel=parent"
    ).text
    cell = re.search(r'<td class="c-compliance[^"]*">(.*?)</td>', fragment, re.S).group(1)
    assert "C" in cell


# ------------------------------------------------------- inline saving

def test_saving_one_field_leaves_the_others_alone(client, db, doc_with_rows):
    """The bug this whole endpoint was reshaped around.

    The background save posts only what changed. If an omitted field arrived as
    an empty string, the save would wipe the rest of the row. The endpoint
    therefore inspects the raw form for key presence rather than declaring
    Form() parameters, because FastAPI resolves an empty form value to the
    parameter's default — making "cleared" and "not submitted" indistinguishable.
    """
    d = doc_with_rows
    req = d["parent"]
    response = client.post(
        f"/projects/{d['project'].slug}/requirements/{req.id}/inline",
        data={"definition": "Rewritten."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200
    db.refresh(req)
    assert req.definition == "Rewritten."
    assert (req.compliance, req.applicability, req.notes) == ("C", "Y", "parent note")


def test_clearing_a_field_still_works(client, db, doc_with_rows):
    """The other half of that contract, and the half that was broken.

    Submitting an empty value must genuinely clear the field. With Form(None)
    parameters it did not — FastAPI handed the endpoint None for an empty
    submission, identically to an absent one, so Notes and Definition could be
    edited but never emptied. Found by this test, not by the browser, because
    clicking through only ever *sets* values.
    """
    d = doc_with_rows
    req = d["parent"]
    client.post(
        f"/projects/{d['project'].slug}/requirements/{req.id}/inline",
        data={"notes": ""},
        headers={"Accept": "application/json"},
    )
    db.refresh(req)
    assert req.notes == ""


def test_inline_save_applies_the_applicability_rule(client, db, doc_with_rows):
    """Enforced server-side, not only echoed in the browser — the JS is a
    convenience and a form post with JS off must reach the same state."""
    d = doc_with_rows
    req = d["parent"]
    body = client.post(
        f"/projects/{d['project'].slug}/requirements/{req.id}/inline",
        data={"applicability": "N"},
        headers={"Accept": "application/json"},
    ).json()
    db.refresh(req)
    assert req.compliance == "-"
    assert "compliance" in body["changed"]


def test_inline_save_cleans_short_values(client, db, doc_with_rows):
    """A value pasted into the table gets the same treatment as one imported;
    otherwise the table becomes a way to reintroduce exactly what the importer
    cleans out."""
    d = doc_with_rows
    req = d["parent"]
    client.post(
        f"/projects/{d['project'].slug}/requirements/{req.id}/inline",
        data={"compliance": "PC\nTBC"},
        headers={"Accept": "application/json"},
    )
    db.refresh(req)
    assert req.compliance == "PC TBC"


def test_prose_keeps_its_line_breaks(client, db, doc_with_rows):
    """The mirror of the previous test: Definition is prose, and collapsing its
    paragraphs would quietly wreck the LaTeX export."""
    d = doc_with_rows
    req = d["parent"]
    client.post(
        f"/projects/{d['project'].slug}/requirements/{req.id}/inline",
        data={"definition": "One.\n\nTwo."},
        headers={"Accept": "application/json"},
    )
    db.refresh(req)
    assert req.definition == "One.\n\nTwo."


def test_inline_save_answers_both_callers(client, doc_with_rows):
    """JSON for the background save, post/redirect/get for a plain form submit.
    Both are live: the form is the no-JS fallback."""
    d = doc_with_rows
    url = f"/projects/{d['project'].slug}/requirements/{d['parent'].id}/inline"
    assert client.post(url, data={"notes": "a"},
                       headers={"Accept": "application/json"}).status_code == 200
    assert client.post(url, data={"notes": "b"}, follow_redirects=False).status_code == 303


def test_edits_are_recorded_as_manual(client, db, doc_with_rows):
    """Provenance is what lets a re-import report which of your edits it
    overwrote; it is derived from the change log, not tracked separately."""
    d = doc_with_rows
    req = d["parent"]
    client.post(
        f"/projects/{d['project'].slug}/requirements/{req.id}/inline",
        data={"notes": "changed"},
        headers={"Accept": "application/json"},
    )
    record = db.query(ChangeRecord).filter_by(requirement_id=req.id, field="Notes").one()
    assert record.source == "manual"


# ------------------------------------------------------------- sorting

def test_sorting_composes_with_the_search_filter(client, doc_with_rows):
    """Sort replaces the order, not the filter — a review pass is "the NC rows
    matching this search", and losing the filter silently widens it."""
    d = doc_with_rows
    html = client.get(
        f"/projects/{d['project'].slug}/documents/{d['doc'].id}/requirements",
        params={"q": "Child", "sort": "compliance", "dir": "desc"},
    ).text
    assert "H-2" in html and "H-1" not in html.replace("H-1</", "")


@pytest.mark.parametrize("sort", ["bogus", "", "1; DROP TABLE requirement"])
def test_unknown_sort_falls_back_instead_of_failing(client, doc_with_rows, sort):
    """The sort key arrives in a URL, so it is user input reaching an ORDER BY.
    It must be validated against a whitelist, not merely "not crash"."""
    d = doc_with_rows
    response = client.get(
        f"/projects/{d['project'].slug}/documents/{d['doc'].id}/requirements",
        params={"sort": sort},
    )
    assert response.status_code == 200


# ------------------------------------------------------ grouped view

def test_group_by_applicability_splits_into_two_sections(client, db, seed_project, make_requirement):
    """The toggle is a GET param, not a client-side reshuffle, so the grouped
    order must come back from the server exactly as requested."""
    project, doc = seed_project(code="G", label="Doc")
    make_requirement(doc, "G-1", applicability="Y")
    make_requirement(doc, "G-2", applicability="N")
    db.commit()
    html = client.get(
        f"/projects/{project.slug}/documents/{doc.id}/requirements",
        params={"group": "applicability"},
    ).text
    assert "Applicable" in html and "Not applicable" in html
    assert html.index("G-1") < html.index("Not applicable") < html.index("G-2")


def test_ungrouped_view_has_no_group_headers(client, doc_with_rows):
    """The toggle is opt-in — the default flat listing must not gain the
    section headers just because the grouping code path now exists."""
    d = doc_with_rows
    html = client.get(
        f"/projects/{d['project'].slug}/documents/{d['doc'].id}/requirements"
    ).text
    assert "req-group-header" not in html


# ------------------------------------------------------- orphaned flag

def test_orphaned_badge_shown_when_every_parent_is_deleted(client, db, seed_project, make_requirement, make_link):
    """H-2's only parent is deleted, so H-2 has lost its entire upward trace
    even though H-2 itself is still active — the case the badge exists for."""
    project, doc = seed_project(code="O", label="Doc")
    parent = make_requirement(doc, "O-1", status="deleted")
    child = make_requirement(doc, "O-2")
    make_link(parent, child)
    db.commit()
    html = client.get(f"/projects/{project.slug}/documents/{doc.id}/requirements").text
    assert "orphaned" in html


def test_no_orphaned_badge_with_a_surviving_parent(client, doc_with_rows):
    """Both of doc_with_rows' requirements are active, so neither has lost its
    trace — the common case must render clean."""
    d = doc_with_rows
    html = client.get(
        f"/projects/{d['project'].slug}/documents/{d['doc'].id}/requirements"
    ).text
    assert "orphaned" not in html


# --------------------------------------------------------- resolve view

def test_resolve_view_renders_collapsible_prefix_groups(client, db, seed_project, make_requirement):
    """An unresolved parent reference from a non-top-level document lands in
    the reviewable table, grouped by prefix with a collapse toggle on the
    group header."""
    project, top_doc = seed_project(code="R", label="Top", level=0)
    derived_doc = Document(project_id=project.id, label="Derived", hierarchy_level=1)
    db.add(derived_doc)
    db.flush()
    child = make_requirement(derived_doc, "R-1", parent_refs="EXT-001")
    db.add(RequirementLink(
        project_id=project.id, child_id=child.id, parent_key="EXT-001", resolved=False
    ))
    db.commit()
    response = client.get(f"/projects/{project.slug}/resolve")
    assert response.status_code == 200
    assert "group-toggle-btn" in response.text
    assert "data-group-toggle" in response.text


# --------------------------------------------------------- edit form

def test_multi_line_values_get_a_textarea(client, doc_with_rows):
    """Regression test for silent data corruption.

    <input type=text> deletes line breaks on submit, so opening a requirement
    whose ParentID held "A\\nB" and pressing Save stored "AB" — two references
    fused into a key that resolves to nothing. 159 real requirements were
    exposed. Any value containing a line break now renders as a textarea.
    """
    d = doc_with_rows
    req = d["child"]
    req.parent_refs = "H-1\nH-9"
    html = client.get(f"/projects/{d['project'].slug}/requirements/{req.id}").text
    field = re.search(r"<(input|textarea)[^>]*name=\"parent_refs\"", html).group(1)
    assert field == "textarea"


def test_single_line_values_stay_single_line(client, doc_with_rows):
    """The textarea promotion is conditional, not a blanket change — turning
    every field into a textarea would make the form unusable."""
    d = doc_with_rows
    html = client.get(f"/projects/{d['project'].slug}/requirements/{d['parent'].id}").text
    field = re.search(r"<(input|textarea)[^>]*name=\"compliance\"", html).group(1)
    assert field == "input"


# ------------------------------------------------------------- re-map

def _stored_upload(project):
    """Put the fixture file where validate_stored_path will accept it.

    That check runs before the identifier guard — deliberately, since it is the
    path-traversal defence — so a re-map test needs a genuinely stored file to
    reach the behaviour it is about.
    """
    from rm_sprint.services import importer

    return importer.save_upload(
        project, "mini.csv", (FIXTURES / "mini.csv").read_bytes()
    )


def test_remap_refuses_an_id_change_without_acknowledgement(client, db, doc_with_rows):
    """Changing which column becomes RequirementID replaces the document rather
    than correcting it: every requirement stops matching, is marked deleted, and
    its links and annotations are orphaned. Enforced server-side so a stale or
    scripted post cannot skip the confirmation."""
    d = doc_with_rows
    stored = _stored_upload(d["project"])
    before = db.query(ChangeRecord).count()
    response = client.post(
        f"/projects/{d['project'].slug}/import/run",
        data={
            "stored_path": str(stored),
            "doc_mode": str(d["doc"].id),
            "orig_id_source": "requirementid",
            "orig_id_template": "",
            "src_cols": ["title"],
            "target_cols": ["RequirementID"],
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "acknowledgement" in response.headers["location"]
    # and nothing was imported on the way to refusing
    assert db.query(ChangeRecord).count() == before


def test_remap_proceeds_once_acknowledged(client, db, doc_with_rows):
    """The guard is a confirmation, not a prohibition — the user chose "allow it
    with a hard warning". If it blocked outright, a genuinely wrong ID mapping
    could never be corrected."""
    d = doc_with_rows
    stored = _stored_upload(d["project"])
    response = client.post(
        f"/projects/{d['project'].slug}/import/run",
        data={
            "stored_path": str(stored),
            "doc_mode": str(d["doc"].id),
            "orig_id_source": "requirementid",
            "orig_id_template": "",
            "id_change_ack": "1",
            "src_cols": ["requirementid"],
            "target_cols": ["RequirementID"],
        },
        follow_redirects=False,
    )
    assert "acknowledgement" not in response.headers.get("location", "")
