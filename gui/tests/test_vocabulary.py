"""Rollup and output vocabulary — services/vocabulary.py.

The rollup is the existing quality report's rule (gen_compliance_matrices.py,
fold_compliance), adopted so RM-SPRINT can produce the report's values itself.
Where it differs from a worst-case aggregate is exactly where these tests look.
"""
from itertools import count
from types import SimpleNamespace

import pytest

from rm_sprint.services.vocabulary import (
    OutputValues,
    OutputVocabulary,
    fold_applicability,
    fold_compliance,
    parse_replacements,
    rollup,
)


@pytest.mark.parametrize(
    "values, expected",
    [
        (["C", "C"], "C"),
        (["C", "NC"], "PC"),    # mixed evidence is partial, not the worst child
        (["C", "PC"], "PC"),
        (["NC", "NC"], "NC"),
        (["NC", "PC"], "NC"),
        (["PC"], "PC"),
        (["-", "NA"], "-"),     # only not-applicable
        (["C", "-"], "C"),      # a not-applicable child says nothing either way
        (["C", ""], "TBD"),     # a blank is nobody's judgement — never NC
        (["C", "Y"], "TBD"),    # outside the vocabulary: unassessed, not guessed
        ([], "-"),
    ],
)
def test_fold_compliance(values, expected):
    assert fold_compliance(values) == expected


@pytest.mark.parametrize(
    "values, expected",
    [
        (["A", "N"], "Y"),
        (["Y"], "Y"),
        (["N", "NA"], "N"),
        (["N", ""], "TBD"),
        (["N N"], "TBD"),       # a doubled cell is not a clean answer
    ],
)
def test_fold_applicability(values, expected):
    assert fold_applicability(values) == expected


_ids = count(1)


def _req(applicability="", compliance=""):
    return SimpleNamespace(id=next(_ids), applicability=applicability, compliance=compliance)


def test_rollup_of_requirements_that_do_not_apply_is_not_applicable():
    assert rollup([_req("N", "-"), _req("NA", "NA")]) == ("N", "-")


def test_rollup_with_an_unassessed_applicability_is_unassessed():
    assert rollup([_req("N", "-"), _req("", "")]) == ("TBD", "TBD")


def test_presets_rewrite_both_fields():
    ana = OutputVocabulary(preset="ana")
    assert ana.apply("applicability", "Y") == "A"
    assert ana.apply("applicability", "n") == "NA"
    assert ana.apply("compliance", "-") == "NA"
    assert ana.apply("compliance", "PC") == "PC"      # untouched tokens pass through
    yn = OutputVocabulary(preset="yn")
    assert yn.apply("applicability", "A") == "Y"
    assert yn.apply("compliance", "NA") == "-"


def test_own_replacements_override_the_preset_and_can_fill_blanks():
    vocabulary = OutputVocabulary(
        preset="ana",
        custom={"applicability": {"N": "not applicable"}, "compliance": {"": "TBD", "y": "C"}},
    )
    assert vocabulary.apply("applicability", "N") == "not applicable"
    assert vocabulary.apply("applicability", "Y") == "A"
    assert vocabulary.apply("compliance", "") == "TBD"
    assert vocabulary.apply("compliance", "Y") == "C"


def test_vocabulary_round_trips_through_json():
    vocabulary = OutputVocabulary(preset="yn", custom={"applicability": {"A": "yes"}, "compliance": {}})
    assert OutputVocabulary.from_json(vocabulary.to_json()) == vocabulary
    assert OutputVocabulary.from_json("").preset == "stored"
    assert OutputVocabulary.from_json('{"preset": "nonsense"}').preset == "stored"


def test_replacement_lines_split_on_the_first_equals_sign():
    assert parse_replacements("Y = A\n= TBD\nno equals here\nx = a=b") == {
        "Y": "A", "": "TBD", "x": "a=b",
    }


def test_rollup_output_falls_back_to_own_values_without_implementers():
    leaf = _req("N", "-")
    parent = _req("A", "C")
    traced = {parent.id: SimpleNamespace(up_count=2, up_applicability="Y", up_compliance="PC")}
    output = OutputValues(vocabulary=OutputVocabulary(preset="ana"), rollup=True, traced=traced)
    assert output.pair(parent) == ("A", "PC")
    assert output.pair(leaf) == ("NA", "NA")
