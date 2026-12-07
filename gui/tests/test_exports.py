"""The export layer: the destination's contract, and the gate before publish.

Both tests here exist because of the same defect — half a 9,700-row appendix
missing from a delivered PDF, with no warning anywhere in the build log. One
half checks that a target's quoting contract is a tested property rather than an
assumption; the other that no row can leave the scope without being somewhere.
"""
import pytest

from rm_sprint.services.exporter import ExportBlocked, account_export, export_csv
from rm_sprint.services.render_profiles import (
    CSVSIMPLE,
    PROFILES,
    RFC4180,
    UnrepresentableValue,
)

# Values chosen to break each convention in a different place: the separator,
# the other convention's quoting character, the grouping characters, whitespace
# that a naive strip would eat, and the empty field.
ADVERSARIAL = [
    "",
    "plain",
    "a, b",
    "a;b",
    'has "quotes" inside',
    "{grouped}",
    "nested {a; b} inside",
    " leading space",
    "trailing space ",
    "back\\slash",
    "unicode — em dash",
    "-",
]


@pytest.mark.parametrize("profile", list(PROFILES.values()), ids=list(PROFILES))
@pytest.mark.parametrize("value", ADVERSARIAL)
def test_every_profile_round_trips_every_value(profile, value):
    """read(render(row)) == row, for every value the target claims to carry.

    This is the check that was missing. The old export used RFC 4180 quoting for
    a destination that reads brace grouping, and nothing anywhere compared what
    was written with what would be read back — so a field like "a, b" took its
    whole row with it, silently, about half the time.
    """
    row = [value, "next", value]
    assert profile.read_rows(profile.render_rows([row])) == [row]


def test_a_value_the_target_cannot_carry_is_refused_not_mangled():
    """csvsimple has no way to express either of these. Emitting them anyway is
    what produces a PDF that is missing rows nobody asked about."""
    assert CSVSIMPLE.unrepresentable("two\nlines")
    assert CSVSIMPLE.unrepresentable("unbalanced {brace")
    assert not CSVSIMPLE.unrepresentable("balanced {brace}")
    with pytest.raises(UnrepresentableValue):
        CSVSIMPLE.render_rows([["two\nlines"]])


def test_rfc4180_carries_what_csvsimple_cannot():
    """The two profiles differ in what they can express, which is the reason
    they are separate profiles and not one function with a flag."""
    assert not RFC4180.unrepresentable("two\nlines")
    assert RFC4180.read_rows(RFC4180.render_rows([["two\nlines", "x"]])) == [
        ["two\nlines", "x"]
    ]


@pytest.mark.rm
def test_csv_export_refuses_a_row_the_profile_cannot_write(db, chain):
    """The refusal has to name the requirement — "which row" is the only part a
    person can act on."""
    chain["mid"].definition = "first line\nsecond line"
    db.commit()
    with pytest.raises(ExportBlocked) as blocked:
        export_csv([chain["mid"]], CSVSIMPLE)
    assert "mid-1" in str(blocked.value)
    assert "Definition" in str(blocked.value)
    # ...and the same row is fine for the destination that can carry it.
    assert export_csv([chain["mid"]], RFC4180)


# ------------------------------------------------------ the verification gate


def test_a_requirement_in_no_bucket_blocks_the_export(db, chain):
    """Rendered, folded, or excluded with a reason. A fourth possibility is a
    hole, and a hole must stop the build rather than be logged."""
    scope = [chain["top"], chain["mid"], chain["leaf"]]
    accounting = account_export(scope, rendered=[chain["top"]])
    assert len(accounting.unaccounted) == 2
    with pytest.raises(ExportBlocked) as blocked:
        accounting.check()
    assert "mid-1" in str(blocked.value)


def test_folded_and_excluded_rows_are_accounted_for(db, chain):
    """Not everything has to be rendered — a section may summarise rows, and a
    row may be deliberately left out. Both are answers; silence is not."""
    accounting = account_export(
        [chain["top"], chain["mid"], chain["leaf"]],
        rendered=[chain["top"]],
        folded=[chain["mid"]],
        excluded=[(chain["leaf"], "covered by the summary above")],
    )
    assert accounting.unaccounted == []
    assert accounting.total == 3
    assert accounting.check() is accounting


# ------------------------------------------------------ output settings


@pytest.mark.rm
def test_csv_export_writes_the_projects_output_values(db, chain):
    """Rollup on, A/NA vocabulary: top-1 has nothing of its own and prints what
    implements it; the leaf has no implementers and prints its own values."""
    from rm_sprint.services.render_profiles import RFC4180 as profile
    from rm_sprint.services.vocabulary import OutputValues, OutputVocabulary

    project = chain["project"]
    project.output_rollup = True
    project.output_vocabulary = OutputVocabulary(preset="ana").to_json()
    chain["leaf"].applicability, chain["leaf"].compliance = "N", "-"
    db.commit()

    output = OutputValues.for_project(db, project)
    rows = profile.read_rows(export_csv([chain["top"], chain["leaf"]], profile, output).decode())
    header, top, leaf = rows
    appl, comp = header.index("Applicability"), header.index("Compliance")
    assert (top[appl], top[comp]) == ("NA", "NA")
    assert (leaf[appl], leaf[comp]) == ("NA", "NA")


def test_output_settings_are_saved_from_the_form(client, db, chain):
    project = chain["project"]
    response = client.post(
        f"/projects/{project.slug}/output-settings",
        data={"rollup": "1", "preset": "yn", "compliance": "= TBD\nY = C"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "/export?msg=" in response.headers["location"]
    db.refresh(project)
    assert project.output_rollup is True
    from rm_sprint.services.vocabulary import OutputVocabulary

    vocabulary = OutputVocabulary.from_json(project.output_vocabulary)
    assert vocabulary.preset == "yn"
    assert vocabulary.custom["compliance"] == {"": "TBD", "Y": "C"}
    assert "Output settings" in client.get(f"/projects/{project.slug}/export").text


def test_exports_live_on_their_own_view_not_the_overview(client, chain):
    """The Overview lists documents; everything that produces a file is on Export."""
    slug = chain["project"].slug
    overview = client.get(f"/projects/{slug}").text
    export = client.get(f"/projects/{slug}/export").text
    assert "Output settings" not in overview
    assert "/export/csv" not in overview
    assert f'href="/projects/{slug}/export"' in overview  # the tab
    for doc in chain["docs"].values():
        assert f"/export/csv?document_id={doc.id}" in export
        assert f"/export/tex?document_id={doc.id}" in export
    assert "/export/trace.csv" in export
