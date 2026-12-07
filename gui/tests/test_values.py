"""Functions that transform a value and touch nothing else.

These need no database, no app and no RM, so they run in microseconds and can
be exhaustive about edge cases. Everything that *can* be tested at this layer
should be: a failure here names one function, and there is nowhere else for the
bug to be hiding.
"""
import types

import pytest

from rm_sprint.services.importer import (
    _auto_target,
    _mapping_collisions,
    clean_short_value,
    has_origin_marker,
    has_special_chars,
    is_origin_marker,
    looks_like_id,
    split_ids,
)
from rm_sprint.services.rules import is_not_applicable
from rm_sprint.services.tracing import aggregate_compliance


# ---------------------------------------------------------------- cleaning

@pytest.mark.parametrize(
    "raw, expected",
    [
        ("C", "C"),                    # already clean: must pass through untouched
        ("", ""),
        ("PC\nTBC", "PC TBC"),         # wrapped spreadsheet cell
        ("A\tB", "A B"),
        ("Y\r\nN", "Y N"),
        ("a  b", "a b"),               # runs collapse
        ("  Y  ", "Y"),                # surrounding whitespace goes
        ("N/A​X", "N/AX"),        # zero-width character is dropped, not spaced
        ("A\x07B", "AB"),              # control character likewise
    ],
)
def test_clean_short_value(raw, expected):
    """This function rewrites stored data on every import and every inline save,
    so its exact behaviour is a contract, not an implementation detail."""
    assert clean_short_value(raw) == expected


def test_cleaning_separates_rather_than_welds():
    """A line break means the cell held two things; deleting it would fuse them.

    Pinned deliberately: welding is precisely the corruption an <input> caused
    in the edit form ("R-PRD-0101\\nR-PRD-0102" -> one unresolvable key), and the
    cheapest way to reintroduce it here is a well-meaning "strip whitespace".
    """
    assert clean_short_value("PC\nTBC") != "PCTBC"


def test_has_special_chars_agrees_with_cleaning():
    """The Resolve list is derived from this predicate. If it disagrees with the
    cleaner, the page either nags about values that are already fine or stays
    silent about ones that are not."""
    for value in ("C", "", "PC\nTBC", "  Y  ", "a b"):
        assert has_special_chars(value) == (clean_short_value(value) != value)


# ------------------------------------------------------- applicability rule

@pytest.mark.parametrize("value", ["N", "n", " N ", "N\n", "\tN"])
def test_not_applicable_accepts_the_single_token(value):
    assert is_not_applicable(value) is True


@pytest.mark.parametrize("value", ["Y", "", "-", "No", "N/A", "NN"])
def test_not_applicable_rejects_everything_else(value):
    assert is_not_applicable(value) is False


def test_doubled_cell_is_not_treated_as_N():
    """"N N" comes from a source cell holding "N\\nN". It probably means N, but
    the rule refuses to guess and leaves it for a human — pinned because
    "helpfully" matching it would silently rewrite Compliance on rows nobody
    reviewed."""
    assert is_not_applicable("N N") is False


# ------------------------------------------------------------ ID parsing

def test_split_ids_handles_every_separator():
    """ParentID cells arrive space-, comma-, semicolon- and newline-separated.
    Everything downstream — the trace, Resolve, the expandable rows — is built
    on this one split."""
    assert split_ids("A-1 B-2,C-3;D-4\nE-5") == ["A-1", "B-2", "C-3", "D-4", "E-5"]


def test_split_ids_drops_separator_artifacts():
    """Table exports leave "-" and "---" cells behind; they are not parents."""
    assert split_ids("-") == []
    assert split_ids("A-1 --- B-2") == ["A-1", "B-2"]


@pytest.mark.parametrize(
    "token, is_id",
    [
        ("R-GNC-0001", True),
        ("R_FGS_0100", True),
        ("TBD", False),          # placeholder, not a reference
        ("R-GNC-", False),       # truncated id
        ("Figure", False),       # review commentary
    ],
)
def test_looks_like_id(token, is_id):
    """What is not an identifier never becomes a trace edge — it is recovered
    on the Resolve view instead. Getting this wrong either invents links or
    hides real ones."""
    assert looks_like_id(token) is is_id


def test_origin_marker_is_recognised_case_insensitively():
    """"Created" states that a requirement starts in its own document. It is not
    a missing parent, and must never be reported as one."""
    assert is_origin_marker("Created") and is_origin_marker("created")
    assert has_origin_marker("Created") is True
    assert has_origin_marker("R-PRD-1") is False


# ------------------------------------------------------------ aggregation

def test_compliance_aggregates_worst_case():
    """NC beats PC beats C: a parent is only as compliant as its worst child."""
    assert aggregate_compliance(["C", "NC", "C"]) == "NC"
    assert aggregate_compliance(["C", "PC"]) == "PC"
    assert aggregate_compliance(["C", "C"]) == "C"
    assert aggregate_compliance(["", None]) == ""


def test_unknown_vocabulary_is_concatenated_not_coerced():
    """A project writing Y/-/??? instead of C/PC/NC is not making a mistake.
    Pinned because "cleaning up" these values would silently rewrite the
    compliance position of a whole document."""
    assert aggregate_compliance(["Y", "-"]) == "-/Y"


# ------------------------------------------------------- column mapping

def _fake_rm(aliases):
    """A stand-in for the RM library.

    _auto_target only needs COLUMNS and COLUMN_MAPPING, so passing a fake keeps
    these tests free of the real library — fast, and able to reproduce the
    broken alias table even now that RM itself has been fixed.
    """
    return types.SimpleNamespace(
        COLUMNS=["RequirementID", "SubSysApplicability", "Applicability", "Notes"],
        COLUMN_MAPPING=aliases,
    )


def test_exact_column_name_beats_a_wrong_alias():
    """The subsystem data loss in one assertion.

    RM's alias table sent "applicability" to SubSysApplicability, so a file with
    both columns lost one: the Y/N landed in the subsystem field and the
    subsystem abbreviations were dropped. An exact name match now wins.
    """
    lib = _fake_rm({"applicability": "SubSysApplicability"})
    assert _auto_target(lib, "applicability") == "Applicability"
    assert _auto_target(lib, "subsysapplicability") == "SubSysApplicability"


def test_aliases_still_apply_to_columns_named_differently():
    """The exact-match rule must not disable the alias table it sits in front
    of — most real files name their columns nothing like the schema."""
    lib = _fake_rm({"comment": "Notes"})
    assert _auto_target(lib, "comment") == "Notes"
    assert _auto_target(lib, "something else") == ""


def test_collisions_are_reported():
    """Two source columns aiming at one target: only one survives the import.
    Detecting it is the difference between a warning and silent data loss."""
    assert _mapping_collisions({"a": "Notes", "b": "Notes", "c": "Title"}) == [
        ("Notes", ["a", "b"])
    ]


def test_no_collision_when_targets_differ():
    assert _mapping_collisions({"a": "Notes", "b": "Title", "c": "skip", "d": "skip"}) == []
