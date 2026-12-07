"""Consistency rules applied wherever a requirement is written.

Kept apart from the routers so the inline row save, the edit form, the create
form and the importer cannot drift into enforcing different things.
"""
from sqlalchemy.orm import Session

from ..models import Requirement
from .changes import record_change
from .importer import clean_short_value

# A requirement that does not apply cannot be complied with, so its Compliance
# is the "not applicable" dash rather than a compliance claim. The source
# documents already follow this (1331 of 1333 N-rows in one real project); the rule is
# what keeps it true once the values are edited here.
NOT_APPLICABLE = "N"
NOT_APPLICABLE_COMPLIANCE = "-"


def is_not_applicable(applicability: str) -> bool:
    """Does this Applicability value mean "does not apply"?

    Matched on the cleaned value, case-insensitively, so a wrapped spreadsheet
    cell ("N\\n") counts. A cell holding more than the single token — "N N" from
    a doubled source cell — deliberately does not match: it is flagged on the
    Resolve view as a value to correct rather than guessed at here.
    """
    return clean_short_value(applicability or "").upper() == NOT_APPLICABLE


def applicable_compliance(applicability: str, compliance: str) -> str:
    """The Compliance this pair of values should have.

    Pure, so the importer can apply the rule to a row's *incoming* values before
    diffing them against what is stored. Applying it afterwards instead makes
    re-import non-idempotent: the file's "C" is written, the rule corrects it
    back to "-", and the pair is recorded as two changes on every single run.
    """
    return NOT_APPLICABLE_COMPLIANCE if is_not_applicable(applicability) else compliance


def enforce_applicability(
    db: Session, req: Requirement, *, source: str = "manual", note: str = ""
) -> bool:
    """Force Compliance to "-" when Applicability says the requirement does not
    apply. Returns whether anything changed.

    Overwrites whatever Compliance held, and records it, so the pair can never
    end up claiming compliance with a requirement that does not apply.
    """
    if not is_not_applicable(req.applicability):
        return False
    old_value = req.compliance or ""
    if old_value.strip() == NOT_APPLICABLE_COMPLIANCE:
        return False
    record_change(
        db,
        req,
        "Compliance",
        old_value,
        NOT_APPLICABLE_COMPLIANCE,
        source=source,
        note=note or "Applicability is N",
    )
    req.compliance = NOT_APPLICABLE_COMPLIANCE
    return True
