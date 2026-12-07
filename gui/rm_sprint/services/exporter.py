"""Exports: DOORS-compatible CSV (semicolon), LaTeX, and trace CSV.

Two rules this module owns, both learned the expensive way (see
`.scratch/compliance-verdicts/issues/12-export-renderer-profile.md` and `13-…`):

* the *destination's* quoting contract is declared and tested, never inferred
  from a file extension (``services/render_profiles.py``);
* every requirement in scope is accounted for before anything is written, and
  the export is **blocked** if one is not — a warning in a log is how half an
  appendix goes missing.
"""
import csv
import io
import re
from dataclasses import dataclass, field

from ..models import Project
from ..rm_bridge import rm
from .render_profiles import RFC4180, UnrepresentableValue
from .tracing import TraceResult
from .vocabulary import AS_STORED, OutputValues


class ExportBlocked(RuntimeError):
    """Refusal to write a file that would not say what the data says."""


# ── the verification gate ─────────────────────────────────────────────────────


@dataclass
class ExportAccounting:
    """Where every requirement in scope ended up.

    Three legitimate destinations — rendered as its own row, folded into a
    summarised section, or deliberately excluded with a reason — and a fourth
    bucket that must always be empty.
    """

    rendered: list = field(default_factory=list)
    folded: list = field(default_factory=list)
    excluded: list = field(default_factory=list)  # (Requirement, reason)
    unaccounted: list = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.rendered) + len(self.folded) + len(self.excluded)

    def check(self) -> "ExportAccounting":
        """Raise unless every row in scope is somewhere. Returns self, so a
        caller can gate and keep the counts in one expression."""
        if self.unaccounted:
            keys = ", ".join(r.req_key for r in self.unaccounted[:10])
            more = f" (+{len(self.unaccounted) - 10} more)" if len(self.unaccounted) > 10 else ""
            raise ExportBlocked(
                f"{len(self.unaccounted)} requirement(s) in scope would not appear "
                f"in this export and are not excluded with a reason: {keys}{more}"
            )
        return self


def account_export(scope: list, rendered: list, folded=(), excluded=()) -> ExportAccounting:
    """Partition the scope. Identity is the requirement id, not the key: a key
    can repeat across projects, and this has to be exact to be worth having."""
    placed = {r.id for r in rendered} | {r.id for r in folded} | {r.id for r, _ in excluded}
    return ExportAccounting(
        rendered=list(rendered),
        folded=list(folded),
        excluded=list(excluded),
        unaccounted=[r for r in scope if r.id not in placed],
    )


# ── CSV ───────────────────────────────────────────────────────────────────────


def requirements_to_dataframe(requirements: list):
    import pandas as pd

    lib = rm()
    data = [req.to_rm_dict() for req in requirements]
    return pd.DataFrame(data, columns=lib.COLUMNS)


def _output_dict(req, output: OutputValues) -> dict:
    """The requirement's RM columns, Applicability/Compliance as the project's
    output settings write them (rolled up or as entered, in its vocabulary)."""
    values = req.to_rm_dict()
    values["Applicability"], values["Compliance"] = output.pair(req)
    return values


def export_csv(requirements: list, profile=RFC4180, output: OutputValues = AS_STORED) -> bytes:
    """Semicolon-separated CSV under a declared renderer profile.

    Defaults to RFC 4180 (what RM reads back). Pass the csvsimple profile for a
    file destined for the LaTeX toolchain, which does not implement RFC 4180 —
    and would drop, silently and entirely, every row holding a quoted field.
    """
    lib = rm()
    columns = list(lib.COLUMNS)
    rows = [columns]
    for req in requirements:
        values = _output_dict(req, output)
        row = [values.get(column, "") for column in columns]
        for column, value in zip(columns, row):
            reason = profile.unrepresentable(value)
            if reason:
                # Named here rather than at the profile, because "which row" is
                # the only part of this a person can act on.
                raise ExportBlocked(
                    f"{req.req_key} / {column} cannot be written as "
                    f"{profile.name}: {reason}"
                )
        rows.append(row)
    try:
        return profile.render_rows(rows).encode("utf-8")
    except UnrepresentableValue as exc:  # header or a value slipped past the check
        raise ExportBlocked(str(exc)) from exc


# The tracer's own convention (requirements-tracer, gen_compliance_matrices.py
# strips it again), so a trace written here reads the same there.
DELETED_SUFFIX = " [DELETED]"


def export_trace_csv(trace: TraceResult, output: OutputValues = AS_STORED) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    header = ["External"]
    header += [f"Level {i} ({doc.label})" for i, doc in enumerate(trace.documents)]
    header += [
        "Leaf Document",
        "RequirementID",
        "Title",
        "Definition",
        "Applicability",
        "Compliance",
        "ComplianceNotes",
        "Verification",
    ]
    writer.writerow(header)

    def marked(key: str) -> str:
        return key + DELETED_SUFFIX if key in trace.deleted_keys else key

    for row in trace.rows:
        record = [" ".join(row.external)]
        record += [
            " ".join(marked(key) for key in row.ancestors_by_doc.get(doc.id, []))
            for doc in trace.documents
        ]
        leaf = row.leaf
        applicability, compliance = output.pair(leaf)
        record += [
            leaf.document.label,
            marked(leaf.req_key),
            leaf.title,
            leaf.definition,
            applicability,
            compliance,
            leaf.compliance_notes,
            leaf.verification,
        ]
        writer.writerow(record)
    return buffer.getvalue().encode("utf-8")


# ── LaTeX (UVIE / SPRINT tex_generator conventions) ──────────────────────────
#
# The export is a snippet file in the style the ICD toolchain uses
# (SPRINT's tex_generator.py): it defines one
# \print<Name> macro per table, wrapping the shared template's pnptable
# environment. The column spec is passed at the call site, so the master
# document controls the layout:
#
#   \input{<DocName>.tex}
#   \print<DocName>Overview{|l|p{0.3\linewidth}|l|l|l|l|}
#   \print<DocName>{|p{0.26\linewidth}|p{0.68\linewidth}|}
#
# pnptable and the uvie-* colours come from the shared UVIE template
# (shared/template/univie.tex + colours.tex); the standalone variant below
# embeds compatible definitions so the same macros compile on their own.

_LATEX_REPLACEMENTS = [
    ("\\", r"\textbackslash{}"),
    ("&", r"\&"),
    ("%", r"\%"),
    ("$", r"\$"),
    ("#", r"\#"),
    ("_", r"\_"),
    ("{", r"\{"),
    ("}", r"\}"),
    ("~", r"\textasciitilde{}"),
    ("^", r"\textasciicircum{}"),
]


def escape_latex(text: str) -> str:
    text = text or ""
    for char, replacement in _LATEX_REPLACEMENTS:
        text = text.replace(char, replacement)
    return text.replace("\n", r"\newline ")


# Digits are invalid in TeX macro names; same translation SPRINT's
# tex_generator.texName uses.
_TEX_DIGITS = str.maketrans("1234567890", "abcdefghij")


def tex_name(text: str) -> str:
    words = re.split(r"[^0-9A-Za-z]+", text or "")
    return "".join(w[0].upper() + w[1:] for w in words if w).translate(_TEX_DIGITS) or "Export"


_DETAIL_FIELDS = [
    ("ParentID", "parent_refs"),
    ("Type", "req_type"),
    ("SubType", "sub_type"),
    ("Applicability", "applicability"),
    ("SubSys Applicability", "subsys_applicability"),
    ("Compliance", "compliance"),
    ("Compliance Notes", "compliance_notes"),
    ("Verification", "verification"),
    ("Verification Notes", "verification_notes"),
    ("Responsibility", "responsibility"),
    ("Reference Document", "reference_document"),
    ("Notes", "notes"),
    ("Remarks", "remarks"),
]

_OVERVIEW_HEADER = "ID & Title & Parent & Applicability & Compliance & Verification"


def _overview_row(req, output: OutputValues) -> str:
    e = escape_latex
    applicability, compliance = output.pair(req)
    return (
        rf"\texttt{{{e(req.req_key)}}} & {e(req.title)} & {e(req.parent_refs)}"
        rf" & {e(applicability)} & {e(compliance)} & {e(req.verification)} \\\hline"
    )


def _document_macros(doc, reqs: list, name: str, output: OutputValues = AS_STORED) -> list[str]:
    """The two \\print macros for one document: <name>Overview (one summary row
    per requirement) and <name> (one label/value pnptable per requirement,
    SPRINT gen_spec style)."""
    e = escape_latex
    caption = e(doc.title or doc.label) + " Requirements"

    lines = [
        f"% {doc.label}" + (f" — {doc.title}" if doc.title else "")
        + (f" ({doc.doc_code}" + (f" rev {doc.revision}" if doc.revision else "") + ")" if doc.doc_code else ""),
        f"% Usage: \\print{name}Overview{{<colspec, 6 cols>}}  \\print{name}{{<colspec, 2 cols>}}",
        rf"\newcommand{{\print{name}Overview}}[1]{{",
        rf"\begin{{pnptable}}{{#1}}{{{caption}}}{{tab:{name}Overview}}{{{_OVERVIEW_HEADER}}}",
    ]
    lines += [_overview_row(req, output) for req in reqs]
    lines += [r"\end{pnptable}}", ""]

    lines.append(rf"\newcommand{{\print{name}}}[1]{{")
    for i, req in enumerate(reqs):
        if i:
            lines.append(r"\medskip")
        lines.append(
            rf"\begin{{pnptable}}{{#1}}{{}}{{}}{{\texttt{{{e(req.req_key)}}} & {e(req.title)}}}"
        )
        lines.append(rf"Definition & {e(req.definition)} \\\hline")
        shown = dict(zip(("applicability", "compliance"), output.pair(req)))
        for label, attr in _DETAIL_FIELDS:
            value = shown[attr] if attr in shown else getattr(req, attr)
            if value:
                lines.append(rf"{e(label)} & {e(value)} \\\hline")
        lines.append(r"\end{pnptable}")
    lines += ["}", ""]
    return lines


def _macro_names(documents: list, requirements_by_doc: dict) -> list[tuple]:
    """(document, requirements, unique tex macro name) per non-empty document."""
    named, used = [], set()
    for doc in documents:
        reqs = requirements_by_doc.get(doc.id, [])
        if not reqs:
            continue
        name = tex_name(doc.label)
        if name in used:
            name += f"Doc{doc.id}".translate(_TEX_DIGITS)
        used.add(name)
        named.append((doc, reqs, name))
    return named


def export_latex_snippet(
    project: Project, documents: list, requirements_by_doc: dict, output: OutputValues = AS_STORED
) -> str:
    """UVIE-convention snippet: \\input it into a master document that provides
    pnptable and the uvie colours, then call the \\print macros."""
    lines = [
        f"% Requirements of project {project.code} — generated by RM-SPRINT",
        "% UVIE convention: \\input this file, then call the \\print macros below",
        "% with the column spec as argument. Requires the pnptable environment and",
        "% uvie-blue colour from the shared template (shared/template/univie.tex).",
        "",
    ]
    for doc, reqs, name in _macro_names(documents, requirements_by_doc):
        lines += _document_macros(doc, reqs, name, output)
    return "\n".join(lines) + "\n"


# pnptable as defined in the UVIE master documents (e.g. tmtcicd_rm.tex),
# uvie colours per shared/template/colours.tex — embedded so the standalone
# preview compiles without the shared template.
_STANDALONE_PREAMBLE = r"""\documentclass[11pt,a4paper]{article}
\usepackage[T1]{fontenc}
\usepackage[margin=2.2cm]{geometry}
\usepackage{longtable}
\usepackage{array}
\usepackage[table]{xcolor}
\setlength{\parindent}{0pt}

\definecolor{uvie-blue}{RGB}{0, 99, 166}
\definecolor{uvie-gray}{RGB}{102, 102, 102}

\newenvironment{pnptable}[4]{
  \begin{longtable}{#1}
  \ifx\foo#2\foo\else\caption{#2}\label{#3}\\\fi%
  \hline
  \rowcolor{uvie-blue!50}#4\\\hline\hline\endfirsthead
  \rowcolor{uvie-blue!50}#4\\\hline\hline\endhead
  }
  {
  \end{longtable}
}"""

# Call-site column specs for the standalone preview; in a master document
# these are chosen by the caller.
_OVERVIEW_COLSPEC = r"|l|p{0.26\linewidth}|p{0.12\linewidth}|p{0.1\linewidth}|p{0.09\linewidth}|p{0.1\linewidth}|"
_DETAILS_COLSPEC = r"|p{0.24\linewidth}|p{0.7\linewidth}|"


def export_latex_standalone(
    project: Project, documents: list, requirements_by_doc: dict, output: OutputValues = AS_STORED
) -> str:
    """Compilable preview: the same UVIE-style macros plus an embedded pnptable
    definition, sectioned per document and called with default column specs."""
    e = escape_latex
    named = _macro_names(documents, requirements_by_doc)
    lines = [
        _STANDALONE_PREAMBLE,
        "",
        rf"\title{{{e(project.name)} \\ \large Requirements Specification}}",
        rf"\author{{Project code: {e(project.code)}}}",
        r"\date{\today}",
        "",
    ]
    for doc, reqs, name in named:
        lines += _document_macros(doc, reqs, name, output)
    lines += [r"\begin{document}", r"\maketitle", ""]
    for doc, reqs, name in named:
        heading = e(doc.label)
        if doc.title:
            heading += f" --- {e(doc.title)}"
        lines.append(rf"\section{{{heading}}}")
        meta = []
        if doc.doc_code:
            meta.append(f"Document code: {e(doc.doc_code)}")
        if doc.revision:
            meta.append(f"Revision: {e(doc.revision)}")
        if meta:
            lines.append(r"\textit{" + r" \quad ".join(meta) + "}")
        lines += [
            "",
            rf"\print{name}Overview{{{_OVERVIEW_COLSPEC}}}",
            "",
            rf"\print{name}{{{_DETAILS_COLSPEC}}}",
            "",
        ]
    lines.append(r"\end{document}")
    return "\n".join(lines) + "\n"
