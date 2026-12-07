"""Rolled-up Applicability/Compliance and the vocabulary exports print them in.

Two separate things live here because every output needs both, in this order:

1. **Rollup** — what a requirement's Applicability/Compliance come to once the
   requirements implementing it are taken into account. The rule is the one the
   existing quality report is built with (gen_compliance_matrices.py,
   ``fold_compliance``), taken over a requirement's implementers — its live
   descendants in the most derived document level, the software on a real project
   (tracing.compute_traced_values):

       all C                 -> C
       C mixed with PC / NC  -> PC     (mixed evidence is partial, not worst-case)
       no C, some NC         -> NC
       no C, only PC         -> PC
       only not-applicable   -> -
       anything unassessed   -> TBD    (a blank is nobody's judgement, never NC)

   Applicability: applies if any implementer applies; does not apply if every one says
   so; otherwise TBD. A requirement that does not apply has Compliance "-".

2. **Output vocabulary** — the tokens an export writes. Stored values are left as
   the sources wrote them (A or Y, N, NA or -); a project picks Y/N or A/NA for
   its outputs and may override any single token on top of that.

Rolled values use RM_SPRINT's own tokens (Y / N / TBD, C / PC / NC / - / TBD),
so they pass through the same replacement table as stored ones.
"""
import json
from dataclasses import dataclass, field

from .importer import clean_short_value

UNASSESSED = "TBD"
APPLIES, DOES_NOT_APPLY = "Y", "N"
NOT_APPLICABLE_COMPLIANCE = "-"

_APPLIES_TOKENS = {"Y", "A", "YES"}
_NOT_APPLIES_TOKENS = {"N", "NA", "NO", "N/A"}
_NA_COMPLIANCE_TOKENS = {"-", "NA", "N/A"}
_COMPLIANCE_TOKENS = {"C", "PC", "NC"}


def _token(value) -> str:
    return clean_short_value(value or "").upper()


def applicability_state(value) -> str:
    """Y, N, or "" when the value says neither (blank, "TBD", "N N", ...)."""
    token = _token(value)
    if token in _APPLIES_TOKENS:
        return APPLIES
    if token in _NOT_APPLIES_TOKENS:
        return DOES_NOT_APPLY
    return ""


def fold_applicability(values) -> str:
    states = [applicability_state(v) for v in values]
    if APPLIES in states:
        return APPLIES
    if not states or "" in states:
        return UNASSESSED
    return DOES_NOT_APPLY


def fold_compliance(values) -> str:
    """The report's fold. Anything outside C/PC/NC/not-applicable — blank,
    "TBD", a project's own "Y" — is unassessed: it states no judgement this
    rule can combine, and reading it as NC would invent one."""
    seen = set()
    for value in values:
        token = _token(value)
        if token in _NA_COMPLIANCE_TOKENS:
            seen.add(NOT_APPLICABLE_COMPLIANCE)
        elif token in _COMPLIANCE_TOKENS:
            seen.add(token)
        else:
            seen.add(UNASSESSED)
    if not seen or seen == {NOT_APPLICABLE_COMPLIANCE}:
        return NOT_APPLICABLE_COMPLIANCE
    if UNASSESSED in seen:
        return UNASSESSED
    seen.discard(NOT_APPLICABLE_COMPLIANCE)
    if seen == {"C"}:
        return "C"
    if "C" in seen:
        return "PC"
    if "NC" in seen:
        return "NC"
    return "PC"


def rollup(requirements) -> tuple[str, str]:
    """(Applicability, Compliance) rolled up from these requirements' own values."""
    requirements = list(requirements)
    applicability = fold_applicability(r.applicability for r in requirements)
    if applicability == DOES_NOT_APPLY:
        return applicability, NOT_APPLICABLE_COMPLIANCE
    if applicability == UNASSESSED:
        return applicability, UNASSESSED
    return applicability, fold_compliance(r.compliance for r in requirements)


# ── output vocabulary ────────────────────────────────────────────────────────

# Each preset is just a pre-filled replacement table; a project's own entries
# are applied on top. "stored" writes values exactly as held.
PRESETS = {
    "stored": {"label": "As stored", "applicability": {}, "compliance": {}},
    "yn": {
        "label": "Y / N",
        "applicability": {"A": "Y", "NA": "N"},
        "compliance": {"NA": "-"},
    },
    "ana": {
        "label": "A / NA",
        "applicability": {"Y": "A", "N": "NA"},
        "compliance": {"-": "NA"},
    },
}
DEFAULT_PRESET = "stored"
FIELDS = ("applicability", "compliance")


def _normalize_table(table: dict) -> dict:
    """Keys matched case-insensitively on the cleaned value; "" is a valid key
    (a blank cell can be given a replacement, e.g. "TBD")."""
    return {clean_short_value(str(k)).upper(): str(v) for k, v in (table or {}).items()}


@dataclass
class OutputVocabulary:
    preset: str = DEFAULT_PRESET
    custom: dict = field(default_factory=lambda: {f: {} for f in FIELDS})

    @classmethod
    def from_json(cls, raw: str) -> "OutputVocabulary":
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        preset = data.get("preset") if data.get("preset") in PRESETS else DEFAULT_PRESET
        return cls(preset=preset, custom={f: dict(data.get(f) or {}) for f in FIELDS})

    def to_json(self) -> str:
        return json.dumps({"preset": self.preset, **self.custom}, sort_keys=True)

    def table(self, field_name: str) -> dict:
        table = _normalize_table(PRESETS[self.preset][field_name])
        table.update(_normalize_table(self.custom.get(field_name)))
        return table

    def apply(self, field_name: str, value) -> str:
        value = value or ""
        return self.table(field_name).get(clean_short_value(value).upper(), value)


def parse_replacements(text: str) -> dict:
    """One ``value = replacement`` per line, as typed on the settings form.

    Split on the first "=", so a replacement may itself contain one. A line
    starting with "=" gives the blank cell a replacement. Lines without "="
    are ignored rather than guessed at.
    """
    table = {}
    for line in (text or "").splitlines():
        if "=" not in line:
            continue
        value, replacement = line.split("=", 1)
        table[value.strip()] = replacement.strip()
    return table


def format_replacements(table: dict) -> str:
    return "\n".join(f"{value} = {replacement}" for value, replacement in (table or {}).items())


def rolled_values(requirement, traced) -> tuple[str, str]:
    """What a rollup output prints for this requirement: the rolled-up pair when
    something implements it, its own values when nothing does."""
    if traced is not None and traced.up_count:
        return traced.up_applicability, traced.up_compliance
    return requirement.applicability or "", requirement.compliance or ""


@dataclass
class OutputValues:
    """Applicability/Compliance as one project's exports should write them."""

    vocabulary: OutputVocabulary
    rollup: bool = False
    traced: dict = field(default_factory=dict)  # requirement id -> TracedValues, rollup only

    @classmethod
    def for_project(cls, db, project) -> "OutputValues":
        from .tracing import compute_traced_values

        vocabulary = OutputVocabulary.from_json(project.output_vocabulary)
        traced = compute_traced_values(db, project) if project.output_rollup else {}
        return cls(vocabulary=vocabulary, rollup=bool(project.output_rollup), traced=traced)

    def pair(self, requirement) -> tuple[str, str]:
        if self.rollup:
            applicability, compliance = rolled_values(requirement, self.traced.get(requirement.id))
        else:
            applicability, compliance = requirement.applicability or "", requirement.compliance or ""
        return (
            self.vocabulary.apply("applicability", applicability),
            self.vocabulary.apply("compliance", compliance),
        )


# Stored values, printed as stored — what every export did before the
# setting existed, and what a caller without a project gets.
AS_STORED = OutputValues(vocabulary=OutputVocabulary())
