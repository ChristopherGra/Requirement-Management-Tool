"""Flowdown aggregation and the "+N deeper" marker.

The domain logic with the least visible failure mode: a wrong traced value looks
like a plausible traced value. These tests use the three-level `chain` fixture,
built so the transitive answer and the one-hop answer differ.
"""
from rm_sprint.services.tracing import (
    build_flowdown,
    compute_orphaned,
    compute_traced_values,
    flowdown_resolution,
    special_char_values,
)


def test_compliance_aggregates_up_the_whole_chain(db, chain):
    """"Up" is the rollup of the implementers — descendants in the most derived
    level. top-1 has no compliance of its own and a child saying "C", but the
    requirement actually implementing it, the grandchild, says "NC"."""
    traced = compute_traced_values(db, chain["project"])
    assert traced[chain["top"].id].up_compliance == "NC"
    assert traced[chain["top"].id].up_count == 1


def test_mixed_implementers_roll_up_to_partial_not_worst_case(db, chain, make_requirement, make_link):
    """The quality report's rule: C alongside NC is partial compliance. The
    worst-case aggregate this replaced reported NC, i.e. nothing complied."""
    extra = make_requirement(chain["docs"]["leaf"], "leaf-2", compliance="C", applicability="Y")
    make_link(chain["mid"], extra)
    db.commit()
    traced = compute_traced_values(db, chain["project"])
    assert traced[chain["top"].id].up_compliance == "PC"
    assert traced[chain["top"].id].up_applicability == "Y"


def test_an_unassessed_implementer_makes_the_rollup_tbd(db, chain, make_requirement, make_link):
    extra = make_requirement(chain["docs"]["leaf"], "leaf-2", applicability="Y")
    make_link(chain["mid"], extra)
    db.commit()
    assert compute_traced_values(db, chain["project"])[chain["top"].id].up_compliance == "TBD"


def test_compliance_is_inherited_down_the_whole_chain(db, chain):
    """"Down" is the mirror image: the leaf inherits from every ancestor."""
    traced = compute_traced_values(db, chain["project"])
    assert traced[chain["leaf"].id].down_compliance == "C"


def test_deeper_marks_an_aggregate_one_hop_cannot_explain(db, chain):
    """The whole point of the marker.

    top-1's Direct Links show mid-1's "C", but the value displayed is "NC" from
    the grandchild. Expanding the row would look like it disagreed with the
    number above it, so the number says "+1" instead.
    """
    traced = compute_traced_values(db, chain["project"])
    assert traced[chain["top"].id].up_compliance_deeper == 1


def test_no_marker_when_the_direct_links_already_explain_the_value(db, chain):
    """The first implementation counted every contributor beyond one hop and
    flagged 1764 of 4634 real requirements — noise that would have trained you
    to ignore the marker. It must be silent whenever expanding the row would
    produce the same answer, which is the common case.
    """
    traced = compute_traced_values(db, chain["project"])
    # mid-1's only descendant is its own direct child, so nothing is hidden.
    assert traced[chain["mid"].id].up_compliance == "NC"
    assert traced[chain["mid"].id].up_compliance_deeper == 0
    # and the leaf has no descendants at all
    assert traced[chain["leaf"].id].up_compliance_deeper == 0


def test_deleted_requirements_do_not_contribute(db, chain, make_requirement):
    """Deleted rows stay in the table for history. If they still aggregated, a
    requirement removed from a re-imported document would go on dragging a whole
    branch's compliance down."""
    extra = make_requirement(
        chain["docs"]["leaf"], "leaf-2", compliance="NC", status="deleted"
    )
    db.commit()
    traced = compute_traced_values(db, chain["project"])
    assert extra.id not in traced


def test_special_values_are_scanned_from_current_data(db, chain):
    """The Resolve list is derived by scanning, not recorded at import time, so
    values that predate the cleaning show up and clean themselves once edited."""
    chain["mid"].compliance = "-\n-"
    db.commit()
    (found,) = special_char_values(db, chain["project"])
    assert found.column == "Compliance"
    assert found.cleaned == "- -"
    assert [r.req_key for r in found.requirements] == ["mid-1"]


def test_subsystem_lists_are_not_flagged(db, chain):
    """SubSysApplicability holds a list ("PDU\\nFCU\\nHAR") where a line break
    separates entries rather than damaging one. It is still cleaned, but
    flagging it would bury the real cases under most of the column — on a real project,
    ~1000 rows against a handful of genuine ones.
    """
    chain["mid"].subsys_applicability = "PDU\nFCU"
    db.commit()
    assert special_char_values(db, chain["project"]) == []


def test_identical_values_are_grouped(db, chain):
    """Grouping is what makes the list actionable: one line per distinct bad
    value with its requirements, not one line per requirement."""
    chain["mid"].compliance = "-\n-"
    chain["leaf"].compliance = "-\n-"
    db.commit()
    found = special_char_values(db, chain["project"])
    assert len(found) == 1
    assert {r.req_key for r in found[0].requirements} == {"mid-1", "leaf-1"}


def test_deleted_parent_orphans_its_only_child(db, chain):
    """top-1 is mid-1's only parent. Deleting top-1 cuts mid-1's only upward
    path, so mid-1 is orphaned even though mid-1 itself is still active."""
    chain["top"].status = "deleted"
    db.commit()
    orphaned = compute_orphaned(db, chain["project"])
    assert orphaned[chain["mid"].id] is True


def test_orphaned_propagates_down_a_single_branch(db, chain):
    """leaf-1's only parent (mid-1) depends only on the now-deleted top-1, so
    leaf-1 is orphaned too — every requirement built on a deleted lineage is,
    not just the requirement that lost its direct parent."""
    chain["top"].status = "deleted"
    db.commit()
    orphaned = compute_orphaned(db, chain["project"])
    assert orphaned[chain["leaf"].id] is True


def test_one_surviving_parent_keeps_a_requirement_covered(db, chain, make_requirement, make_link):
    """mid-1 gains a second, still-active parent. Losing top-1 does not orphan
    mid-1 as long as one branch of its trace survives — several parents can
    branch into one child, and only one of them going away doesn't lose it."""
    other_top = make_requirement(chain["docs"]["top"], "top-2")
    make_link(other_top, chain["mid"])
    chain["top"].status = "deleted"
    db.commit()
    orphaned = compute_orphaned(db, chain["project"])
    assert orphaned[chain["mid"].id] is False


def test_no_parents_is_never_orphaned(db, chain):
    """top-1 has no Direct Link parents of its own — there is no lineage to
    lose, so it is never flagged even though nothing traces up from it."""
    orphaned = compute_orphaned(db, chain["project"])
    assert orphaned[chain["top"].id] is False


def test_a_deleted_requirement_is_not_itself_marked_orphaned(db, chain):
    """Orphaned describes a requirement that is still active but has lost
    every upward path. A requirement that is itself deleted already says so
    via its own status, so it is excluded rather than double-flagged."""
    chain["top"].status = "deleted"
    db.commit()
    orphaned = compute_orphaned(db, chain["project"])
    assert orphaned[chain["top"].id] is False


def test_a_deleted_implementer_stops_counting_but_stays_in_the_trace(db, chain):
    """"Deleted IDs must stay because of trace but flagged as deleted." The
    leaf keeps its link and its trace row; its NC no longer reaches mid-1, which
    is left with nothing implementing it — so it is open on the Resolve view."""
    chain["leaf"].status = "deleted"
    db.commit()
    traced = compute_traced_values(db, chain["project"])
    assert traced[chain["mid"].id].up_count == 0
    assert traced[chain["mid"].id].up_compliance == ""
    # mid-1 is not an implementer (not the most derived level), so top-1 has none either
    assert traced[chain["top"].id].up_compliance == ""

    trace = build_flowdown(db, chain["project"])
    (row,) = trace.rows
    assert row.leaf.req_key == "leaf-1"
    assert trace.deleted_keys == {"leaf-1"}

    groups = {g.document.label: g for g in flowdown_resolution(db, chain["project"])}
    assert [r.req_key for r in groups["mid"].unreviewed] == ["mid-1"]


def test_requirements_in_between_do_not_count_as_implementers(db, chain, make_requirement, make_link):
    """An intermediate requirement nothing implements yet, with no verdict of its
    own, must not turn the rollup above it into TBD — the report only counts the
    software. Here a second mid-level child of top-1 has no children and no values."""
    idle = make_requirement(chain["docs"]["mid"], "mid-2")
    make_link(chain["top"], idle)
    db.commit()
    traced = compute_traced_values(db, chain["project"])
    assert traced[chain["top"].id].up_compliance == "NC"
    assert traced[chain["top"].id].up_count == 1
