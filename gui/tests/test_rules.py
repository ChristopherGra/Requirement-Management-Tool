"""The Applicability -> Compliance rule.

A requirement that does not apply cannot be complied with, so Applicability "N"
forces Compliance to "-". These tests use a database because the rule writes a
ChangeRecord: *that* it changes the value is half the behaviour, that the change
is recorded and attributable is the other half.
"""
import pytest

from rm_sprint.models import ChangeRecord
from rm_sprint.services.rules import enforce_applicability


@pytest.fixture
def requirement(seed_project, make_requirement):
    """One requirement, with whatever field values the test cares about."""

    def factory(**fields):
        _, doc = seed_project()
        return make_requirement(doc, "R-1", **fields)

    return factory


def _changes(db, req, field):
    # SessionLocal is created with autoflush=False, so a pending ChangeRecord is
    # invisible to a query until it is written out. Production reaches the same
    # point by committing at the end of the request; flushing here keeps the
    # test honest without inventing a transaction boundary the app does not have.
    db.flush()
    return (
        db.query(ChangeRecord)
        .filter_by(requirement_id=req.id, field=field)
        .all()
    )


def test_N_overwrites_an_existing_compliance(db, requirement):
    """The decision was "overwrite, and log it" rather than "fill only when
    empty": leaving a stale "C" next to "does not apply" is the contradiction
    the rule exists to prevent."""
    req = requirement(applicability="N", compliance="C")
    assert enforce_applicability(db, req) is True
    assert req.compliance == "-"


def test_the_overwrite_is_recorded_with_its_reason(db, requirement):
    """A rule that edits data silently is indistinguishable from a bug when you
    find the value later. The change log must say what did it and why."""
    req = requirement(applicability="N", compliance="C")
    enforce_applicability(db, req, source="import")
    (record,) = _changes(db, req, "Compliance")
    assert (record.old_value, record.new_value) == ("C", "-")
    assert record.source == "import"
    assert "Applicability" in record.note


def test_empty_compliance_is_filled(db, requirement):
    req = requirement(applicability="N", compliance="")
    assert enforce_applicability(db, req) is True
    assert req.compliance == "-"


def test_applicable_requirements_are_left_alone(db, requirement):
    """Guards against over-application: the rule must not touch the compliance
    position of every requirement that happens to pass through a save."""
    req = requirement(applicability="Y", compliance="PC")
    assert enforce_applicability(db, req) is False
    assert req.compliance == "PC"
    assert _changes(db, req, "Compliance") == []


def test_rule_is_idempotent(db, requirement):
    """Every write path calls this, and imports call it for thousands of rows.
    If a value already satisfying the rule still counted as a change, the change
    log would gain a spurious entry per row per import and the import summary
    would report work it did not do."""
    req = requirement(applicability="N", compliance="-")
    assert enforce_applicability(db, req) is False
    assert _changes(db, req, "Compliance") == []


def test_doubled_cell_is_left_for_a_human(db, requirement):
    """"N N" (from a source cell holding "N\\nN") is not acted on — see
    test_values.test_doubled_cell_is_not_treated_as_N for the reasoning. Checked
    again here because the consequence is a *write*, not just a predicate."""
    req = requirement(applicability="N N", compliance="C")
    assert enforce_applicability(db, req) is False
    assert req.compliance == "C"
