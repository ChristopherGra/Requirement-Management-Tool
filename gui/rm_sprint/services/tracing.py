"""Flowdown trace: ancestry of each leaf requirement across document levels.

Mirrors the RM tracer's model (child -> parent walk, ancestors grouped by
hierarchy level, unresolved parents reported as external) but works directly
on the project database instead of normalized files.
"""
import re
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from ..models import (
    RM_COLUMN_TO_ATTR,
    Document,
    ParentKeyDecision,
    Project,
    Requirement,
    RequirementLink,
)
from .importer import (
    FLAGGED_VALUE_COLUMNS,
    clean_short_value,
    has_origin_marker,
    has_special_chars,
    is_origin_marker,
    split_ids,
)
from .vocabulary import rollup


@dataclass
class TraceRow:
    leaf: Requirement
    external: list  # unresolved parent keys anywhere on the ancestry path
    ancestors_by_doc: dict  # document id -> sorted list of ancestor req_keys


@dataclass
class TraceResult:
    documents: list  # hierarchy order (level 0 first, unranked last)
    rows: list = field(default_factory=list)
    # Deleted requirements stay in the trace — a withdrawn requirement is still
    # where its children came from — but are shown as deleted wherever they
    # appear, as a leaf or as an ancestor.
    deleted_keys: set = field(default_factory=set)


def ordered_documents(project: Project) -> list:
    return sorted(
        project.documents,
        key=lambda d: (d.hierarchy_level is None, d.hierarchy_level or 0, d.id),
    )


def aggregate_compliance(values) -> str:
    """Worst-case aggregation: NC > PC > C. Unknown values are listed verbatim."""
    vals = {v.strip() for v in values if v and v.strip()}
    if not vals:
        return ""
    for worst in ("NC", "PC", "C"):
        if worst in vals:
            return worst
    return "/".join(sorted(vals))


def _union(values) -> str:
    vals = {v.strip() for v in values if v and v.strip()}
    return ", ".join(sorted(vals))


@dataclass
class TracedValues:
    # Rolled up from the live implementers — descendants in the most derived
    # document level, i.e. the software (vocabulary.rollup, the quality report's
    # rule); empty when nothing implements the requirement.
    up_compliance: str = ""
    up_applicability: str = ""
    up_count: int = 0  # how many implementers the rollup is taken over
    down_compliance: str = ""  # inherited from ancestors (more abstract requirements)
    down_applicability: str = ""
    # Traced values run over the whole chain, but the table only expands Direct
    # Links (one hop). These count the requirements contributing a value from
    # deeper than that hop, per field, so a row can say so instead of looking
    # like the expansion accounts for the aggregate — CONTEXT.md, "Direct Links".
    up_compliance_deeper: int = 0
    up_applicability_deeper: int = 0
    down_compliance_deeper: int = 0
    down_applicability_deeper: int = 0


def compute_traced_values(
    db: Session, project: Project, reqs: list = None, links: list = None
) -> dict:
    """Per requirement id: compliance/applicability traced through the flowdown.

    Upward (up_*), a requirement gets the rollup of its implementers: its live
    descendants in the most derived document level — on a real project the software
    requirements (vocabulary.rollup, the quality report's rule). Requirements
    in between contribute nothing of their own; one that nothing implements
    yet would otherwise turn every rollup above it into TBD, where the report
    simply does not count it. Downward (down_*), a requirement shows what its ancestors
    say: worst-case compliance, the union of applicabilities. Only the standard
    Applicability column participates — SubSysApplicability is never traced.

    Deleted requirements keep their trace links but carry no values, and a
    chain stops at them: what sits below a deleted requirement no longer
    implements anything through it.

    ``reqs``/``links`` let a caller that already loaded the project's rows
    (e.g. alongside ``compute_orphaned``) pass them in instead of this
    function re-querying the same tables.
    """
    if reqs is None:
        reqs = db.query(Requirement).filter_by(project_id=project.id, status="active").all()
    else:
        reqs = [r for r in reqs if r.status == "active"]
    if links is None:
        links = db.query(RequirementLink).filter_by(project_id=project.id, resolved=True).all()
    else:
        links = [link for link in links if link.resolved]

    by_id = {r.id: r for r in reqs}
    parents_of: dict[int, list] = {}
    children_of: dict[int, list] = {}
    for link in links:
        if link.parent_id in by_id and link.child_id in by_id:
            parents_of.setdefault(link.child_id, []).append(link.parent_id)
            children_of.setdefault(link.parent_id, []).append(link.child_id)

    def collect(start: int, adjacency: dict) -> set:
        seen: set = set()
        stack = list(adjacency.get(start, []))
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            stack.extend(adjacency.get(current, []))
        return seen

    def deeper(chain: list, adjacency: dict, req_id: int, attr: str, combine) -> int:
        """How many value-carrying requirements beyond one hop the traced value
        depends on — 0 whenever expanding this row's Direct Links would already
        produce the same value, since then there is nothing the user is missing.
        """
        one_hop = [by_id[i] for i in adjacency.get(req_id, []) if i in by_id]
        if combine(getattr(r, attr) for r in one_hop) == combine(
            getattr(r, attr) for r in chain
        ):
            return 0
        direct_ids = {r.id for r in one_hop}
        return sum(
            1
            for r in chain
            if r.id not in direct_ids and (getattr(r, attr) or "").strip()
        )

    # The implementing level: the most derived ranked document level. Without
    # ranked documents there is no level to point at, and the leaves stand in.
    levels = {d.id: d.hierarchy_level for d in project.documents}
    ranked = [
        d.hierarchy_level for d in project.documents
        if d.hierarchy_level is not None and d.superseded_by_id is None
    ]
    deepest = max(ranked) if ranked else None

    def implementers(descendants: list) -> list:
        if deepest is None:
            return [r for r in descendants if not children_of.get(r.id)]
        return [r for r in descendants if levels.get(r.document_id) == deepest]

    def rolled_deeper(leaves: list, req_id: int, position: int, attr: str) -> int:
        """``deeper`` for the rollup, which is taken over the implementers rather
        than the whole chain: compare what the direct children's own values give."""
        one_hop = [by_id[i] for i in children_of.get(req_id, [])]
        if rollup(one_hop)[position] == rollup(leaves)[position]:
            return 0
        direct_ids = {r.id for r in one_hop}
        return sum(
            1 for r in leaves if r.id not in direct_ids and (getattr(r, attr) or "").strip()
        )

    result: dict[int, TracedValues] = {}
    for req in reqs:
        descendants = [by_id[i] for i in collect(req.id, children_of)]
        ancestors = [by_id[i] for i in collect(req.id, parents_of)]
        leaves = implementers(descendants)
        up_applicability, up_compliance = rollup(leaves) if leaves else ("", "")
        result[req.id] = TracedValues(
            up_compliance=up_compliance,
            up_applicability=up_applicability,
            up_count=len(leaves),
            down_compliance=aggregate_compliance(r.compliance for r in ancestors),
            down_applicability=_union(r.applicability for r in ancestors),
            up_compliance_deeper=rolled_deeper(leaves, req.id, 1, "compliance") if leaves else 0,
            up_applicability_deeper=rolled_deeper(leaves, req.id, 0, "applicability") if leaves else 0,
            down_compliance_deeper=deeper(
                ancestors, parents_of, req.id, "compliance", aggregate_compliance
            ),
            down_applicability_deeper=deeper(
                ancestors, parents_of, req.id, "applicability", _union
            ),
        )
    return result


def compute_orphaned(
    db: Session, project: Project, reqs: list = None, links: list = None
) -> dict[int, bool]:
    """Per requirement id: has every upward path been cut off by deletion?

    A requirement with several Direct Link parents keeps its trace as long as
    any one of them is still active — losing one branch of several does not
    lose the requirement (see the deleted-parent badge on Direct Links,
    _requirement_row.html). It only counts as orphaned once every parent
    above it is gone, deleted directly or itself orphaned, which is why this
    is a fixpoint over the whole project rather than a one-hop check:
    deleting a requirement's only parent flags it, and that then flags
    everything that in turn depended only on it, all the way down.
    Requirements with no Direct Link parents at all (origin, external-only)
    are never orphaned — there is no lineage to lose.
    """
    if reqs is None:
        reqs = db.query(Requirement).filter_by(project_id=project.id).all()
    by_id = {r.id: r for r in reqs}
    if links is None:
        links = db.query(RequirementLink).filter_by(project_id=project.id, resolved=True).all()
    else:
        links = [link for link in links if link.resolved]
    parents_of: dict[int, list[int]] = {}
    for link in links:
        if link.parent_id:
            parents_of.setdefault(link.child_id, []).append(link.parent_id)

    orphaned = {r.id: False for r in reqs}
    changed = True
    while changed:
        changed = False
        for req in reqs:
            if req.status == "deleted" or orphaned[req.id]:
                continue
            parent_ids = parents_of.get(req.id)
            if not parent_ids:
                continue
            if all(by_id[pid].status == "deleted" or orphaned[pid] for pid in parent_ids):
                orphaned[req.id] = True
                changed = True
    return orphaned


@dataclass
class ParentRef:
    """One unresolved parent key referenced from a derived document, with the
    requirements referencing it and the recorded review decision."""

    parent_key: str
    prefix: str  # key family (identifier without the numeric tail), for grouping
    decision: str = ""  # "" | external | missing_doc
    note: str = ""
    children: list = field(default_factory=list)  # referencing Requirements


@dataclass
class UnparsedRef:
    """ParentID content that is not an identifier at all — kept out of the
    trace, listed so the source document can be cleaned up."""

    text: str  # its non-identifier tokens, in source order
    children: list = field(default_factory=list)  # requirements whose cell holds it


@dataclass
class ParentReview:
    top_documents: list  # most abstract level — parents unverifiable by definition
    top_refs: list = field(default_factory=list)  # (parent_key, ref count), check-only
    unreviewed: list = field(default_factory=list)  # ParentRef awaiting a decision
    external: list = field(default_factory=list)  # decided: legit external requirement
    missing_doc: list = field(default_factory=list)  # decided: document still to be imported
    unparsed: list = field(default_factory=list)  # UnparsedRef, check-only
    origins: list = field(default_factory=list)  # (Document, count), informational


def _key_prefix(key: str) -> str:
    match = re.match(r"(.+?)[-_ ]\d+\w*$", key)
    return match.group(1) if match else key


def origin_counts(db: Session, project: Project, reqs: list = None) -> list:
    """Per document: how many active requirements declare their origin there.

    A ParentID of "Created" names no parent — it says the requirement starts in
    the document it sits in. Those requirements are complete as imported: no
    missing document, nothing to resolve upward.
    """
    if reqs is None:
        reqs = (
            db.query(Requirement)
            .filter(Requirement.project_id == project.id, Requirement.status == "active")
            .filter(Requirement.parent_refs != "")
            .all()
        )
    else:
        reqs = [r for r in reqs if r.status == "active" and r.parent_refs]
    counts: dict[int, int] = {}
    for req in reqs:
        if has_origin_marker(req.parent_refs):
            counts[req.document_id] = counts.get(req.document_id, 0) + 1
    return [(doc, counts[doc.id]) for doc in ordered_documents(project) if doc.id in counts]


def unparsed_parent_refs(db: Session, project: Project, reqs: list = None, links: list = None) -> list:
    """ParentID cell content the import did not read as a reference, grouped.

    Derived by subtracting the link rows from the source cell: the importer
    creates one link per token it accepted, so whatever is left over is the
    prose, placeholder or truncated id that was skipped (see
    ``importer.looks_like_id``). Origin markers are subtracted too — they are
    deliberate content, not something to clean up (see ``origin_counts``).
    """
    if reqs is None:
        reqs = (
            db.query(Requirement)
            .filter(Requirement.project_id == project.id, Requirement.status == "active")
            .filter(Requirement.parent_refs != "")
            .all()
        )
    else:
        reqs = [r for r in reqs if r.status == "active" and r.parent_refs]
    if links is None:
        links = db.query(RequirementLink).filter_by(project_id=project.id).all()
    linked: dict[int, set] = {}
    for link in links:
        linked.setdefault(link.child_id, set()).add(link.parent_key)

    groups: dict[str, UnparsedRef] = {}
    for req in sorted(reqs, key=lambda r: r.req_key):
        known = linked.get(req.id, set())
        leftover = [
            token
            for token in split_ids(req.parent_refs)
            if token not in known and not is_origin_marker(token)
        ]
        if leftover:
            text = " ".join(leftover)
            groups.setdefault(text, UnparsedRef(text=text)).children.append(req)
    return [groups[text] for text in sorted(groups)]


def external_parent_review(
    db: Session, project: Project, reqs: list = None, links: list = None
) -> ParentReview:
    """Unresolved parent references, split by whether they need review.

    References from the most abstract document(s) (lowest hierarchy level)
    point outside the dataset by definition — they are listed for checking but
    never flagged. References from every other document must be reviewed:
    legit external requirement, or a document still to be imported.
    """
    docs = [d for d in ordered_documents(project) if d.superseded_by_id is None]
    ranked = [d.hierarchy_level for d in docs if d.hierarchy_level is not None]
    top_level = min(ranked) if ranked else None
    top_doc_ids = {d.id for d in docs if top_level is not None and d.hierarchy_level == top_level}

    decisions = {
        d.parent_key: d
        for d in db.query(ParentKeyDecision).filter_by(project_id=project.id)
    }
    review = ParentReview(top_documents=[d for d in docs if d.id in top_doc_ids])

    top_counts: dict[str, int] = {}
    refs: dict[str, ParentRef] = {}
    if links is None:
        unresolved = db.query(RequirementLink).filter_by(project_id=project.id, resolved=False).all()
    else:
        unresolved = [link for link in links if not link.resolved]
    for link in unresolved:
        if link.child.status != "active":
            continue  # a withdrawn requirement's parents are nobody's open question
        if link.child.document_id in top_doc_ids:
            top_counts[link.parent_key] = top_counts.get(link.parent_key, 0) + 1
        else:
            ref = refs.setdefault(
                link.parent_key,
                ParentRef(parent_key=link.parent_key, prefix=_key_prefix(link.parent_key)),
            )
            ref.children.append(link.child)

    review.top_refs = sorted(top_counts.items())
    review.unparsed = unparsed_parent_refs(db, project, reqs=reqs, links=links)
    review.origins = origin_counts(db, project, reqs=reqs)
    for key in sorted(refs):
        ref = refs[key]
        ref.children.sort(key=lambda r: r.req_key)
        decision = decisions.get(key)
        if decision:
            ref.decision, ref.note = decision.decision, decision.note
        bucket = {
            "": review.unreviewed,
            "external": review.external,
            "missing_doc": review.missing_doc,
        }.get(ref.decision, review.unreviewed)
        bucket.append(ref)
    return review


@dataclass
class SameLevelRef:
    """A parent reference that resolves, but not to a requirement above it.

    Two unrelated things have this shape and the importer cannot tell them
    apart: a document's own internal flowdown, which is fine, and a same-level
    cross-reference sitting in the ParentID cell, which is absorbed into the
    ancestor walk as if it were a real parent and then credits the neighbour as
    "implemented" by software that never touched it.

    So this is check-only, like an Unparsed Parent Reference: the edge still
    traces, and the judgement is the project owner's rather than the importer's
    (see .scratch/compliance-verdicts/issues/04-trace-ancestry-validated-at-import.md).
    """

    child: Requirement
    parent: Requirement
    same_document: bool


def same_level_parent_refs(db: Session, project: Project, links: list = None) -> list:
    """Resolved trace edges whose parent is not above the child, child key order."""
    if links is None:
        same_level_links = (
            db.query(RequirementLink)
            .filter_by(project_id=project.id, resolved=True, same_level=True)
            .all()
        )
    else:
        same_level_links = [link for link in links if link.resolved and link.same_level]
    refs = [
        SameLevelRef(
            child=link.child,
            parent=link.parent,
            same_document=link.child.document_id == link.parent.document_id,
        )
        for link in same_level_links
        if link.parent is not None and link.child.status == "active"
    ]
    return sorted(refs, key=lambda r: r.child.req_key)


@dataclass
class DirtyValue:
    """A Compliance/Applicability value still holding characters the import
    would now strip — check-only, like an Unparsed Parent Reference: the fix
    belongs in the source document, and re-importing applies it."""

    column: str
    raw: str
    cleaned: str
    requirements: list = field(default_factory=list)


def special_char_values(db: Session, project: Project, reqs: list = None) -> list:
    """Short values carrying line breaks or control characters, grouped.

    Scanned from current data rather than recorded at import time, so values
    that predate the cleaning show up too — and stop showing up by themselves
    once the document is re-imported or the value edited.
    """
    attrs = [(col, RM_COLUMN_TO_ATTR[col]) for col in FLAGGED_VALUE_COLUMNS]
    if reqs is None:
        reqs = (
            db.query(Requirement)
            .filter(Requirement.project_id == project.id, Requirement.status == "active")
            .all()
        )
    else:
        reqs = [r for r in reqs if r.status == "active"]
    groups: dict[tuple, DirtyValue] = {}
    for req in sorted(reqs, key=lambda r: r.req_key):
        for column, attr in attrs:
            raw = getattr(req, attr) or ""
            if not has_special_chars(raw):
                continue
            entry = groups.setdefault(
                (column, raw),
                DirtyValue(column=column, raw=raw, cleaned=clean_short_value(raw)),
            )
            entry.requirements.append(req)
    return [groups[key] for key in sorted(groups)]


@dataclass
class ResolutionGroup:
    """One document's active requirements bucketed by flowdown resolution."""

    document: Document
    unreviewed: list = field(default_factory=list)  # no children, no decision yet
    implement: list = field(default_factory=list)  # decided: flowdown still to be established
    not_applicable: list = field(default_factory=list)  # decided: no further trace down needed
    traced_count: int = 0  # requirements resolved by having children


def flowdown_resolution(
    db: Session, project: Project, reqs: list = None, links: list = None
) -> list[ResolutionGroup]:
    """Per document: which active requirements still lack a flowdown resolution.

    A requirement counts as resolved when some other requirement derives from
    it (it has Direct Link children) or when it was explicitly marked not
    applicable. Requirements marked "implement" stay listed until the flowdown
    actually exists; gaining a child auto-resolves either mark.
    """
    if reqs is None:
        reqs = db.query(Requirement).filter_by(project_id=project.id, status="active").all()
    else:
        reqs = [r for r in reqs if r.status == "active"]
    if links is None:
        resolved_links = db.query(RequirementLink).filter_by(project_id=project.id, resolved=True).all()
    else:
        resolved_links = [link for link in links if link.resolved]
    # Only a live child resolves the flowdown: a requirement whose children were
    # all deleted has lost its implementation and is open again.
    active_ids = {r.id for r in reqs}
    parent_ids = {
        link.parent_id for link in resolved_links if link.parent_id and link.child_id in active_ids
    }

    groups = {
        doc.id: ResolutionGroup(document=doc)
        for doc in ordered_documents(project)
        if doc.superseded_by_id is None  # nothing flows down from a superseded document
    }
    for req in sorted(reqs, key=lambda r: r.req_key):
        group = groups.get(req.document_id)
        if group is None:
            continue
        if req.id in parent_ids:
            group.traced_count += 1
        elif req.resolution == "not_applicable":
            group.not_applicable.append(req)
        elif req.resolution == "implement":
            group.implement.append(req)
        else:
            group.unreviewed.append(req)
    return list(groups.values())


def build_flowdown(db: Session, project: Project) -> TraceResult:
    docs = ordered_documents(project)
    doc_order = {d.id: i for i, d in enumerate(docs)}

    # Deleted requirements included: see TraceResult.deleted_keys.
    reqs = db.query(Requirement).filter_by(project_id=project.id).all()
    links = db.query(RequirementLink).filter_by(project_id=project.id).all()

    by_id = {r.id: r for r in reqs}
    links_of_child: dict[int, list] = {}
    is_parent: set[int] = set()
    for link in links:
        links_of_child.setdefault(link.child_id, []).append(link)
        if link.resolved and link.parent_id:
            is_parent.add(link.parent_id)

    # Leaves: requirements nobody derives from (RM default filter). A superseded
    # document's requirements appear only where something still names them.
    superseded = {d.id for d in docs if d.superseded_by_id is not None}
    leaves = [r for r in reqs if r.id not in is_parent and r.document_id not in superseded]

    result = TraceResult(
        documents=docs, deleted_keys={r.req_key for r in reqs if r.status == "deleted"}
    )
    for leaf in leaves:
        external: list = []
        ancestors: dict = {}
        seen = {leaf.id}
        stack = [leaf.id]
        while stack:
            current = stack.pop()
            for link in links_of_child.get(current, []):
                if link.resolved and link.parent_id:
                    if link.parent_id in seen:
                        continue
                    seen.add(link.parent_id)
                    parent = by_id.get(link.parent_id)
                    if parent:
                        ancestors.setdefault(parent.document_id, []).append(parent.req_key)
                        stack.append(parent.id)
                elif link.parent_key not in external:
                    external.append(link.parent_key)
        for keys in ancestors.values():
            keys.sort()
        result.rows.append(TraceRow(leaf=leaf, external=sorted(external), ancestors_by_doc=ancestors))

    result.rows.sort(key=lambda tr: (doc_order.get(tr.leaf.document_id, len(docs)), tr.leaf.req_key))
    return result
