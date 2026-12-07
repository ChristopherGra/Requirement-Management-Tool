"""Superseded documents, and the parent references that were lost with them.

A document is superseded by naming the document that replaced it
(``Document.superseded_by``). That disables it: its requirements are withdrawn
(status deleted) and stay only as the record of where old identifiers come from
and what they said. Everything that already holds for a deleted requirement
then holds for them — kept in the trace, no Compliance/Applicability, no
implementer — so nothing else in the app needs to know about supersession.

What it leaves to review is the live requirement that still names a withdrawn
parent: ``lost_parent_refs``. See CONTEXT.md, "Superseded Document" and "Lost
Parent Reference".
"""
import difflib
import re
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from ..models import Document, Project, Requirement, RequirementLink
from .changes import record_change
from .importer import is_marked_deleted

# ponytail: character-level difflib ratio against fixed thresholds — it finds a
# requirement that was renumbered or lightly reworded, not one that says the
# same thing in other words. On one real re-bind, 0.60-0.68 held three right
# and four wrong matches, so everything below SAME_TEXT is a candidate to read,
# never a decision. Upgrade path: token- or embedding-based matching.
CANDIDATE = 0.60
SAME_TEXT = 0.90
MAX_CANDIDATES = 3
# ponytail: two texts are only compared when they share this fraction of the
# shorter one's words — difflib alone took 28 s on a large project's Resolve view, this
# takes 1 s. At 0.3 it drops no match on either real project (0.5 drops three);
# a rewording that keeps under a third of the words is not found either way.
SHARED_WORDS = 0.30


def _successors(document: Document) -> list:
    """The superseded-by chain above ``document``, nearest first."""
    chain, seen = [], {document.id}
    while document.superseded_by is not None and document.superseded_by.id not in seen:
        document = document.superseded_by
        chain.append(document)
        seen.add(document.id)
    return chain


def current_successor(document: Document) -> Document:
    """The live document at the end of the superseded-by chain."""
    return (_successors(document) or [document])[-1]


def set_superseded(db: Session, document: Document, successor: Document | None, *, source: str = "manual") -> int:
    """Mark ``document`` as replaced by ``successor``; ``None`` takes the mark back.

    Returns how many requirements changed status. Withdrawing them goes through
    the change log like any other edit, so the switch can be read back later.
    """
    if successor is not None:
        if successor.project_id != document.project_id:
            raise ValueError("A document can only be superseded by a document of the same project")
        if document.id in {d.id for d in [successor, *_successors(successor)]}:
            raise ValueError(f"'{successor.label}' cannot supersede '{document.label}': that would be a circle")
    if document.superseded_by_id == (successor.id if successor else None):
        return 0
    document.superseded_by = successor
    document.superseded_by_id = successor.id if successor else None  # readable before the flush
    changed = 0
    for req in db.query(Requirement).filter_by(document_id=document.id):
        if successor is not None and req.status == "active":
            record_change(db, req, "Status", "active", "deleted", source=source,
                          note=f"document superseded by {successor.label}")
            req.status = "deleted"
        # ponytail: restores everything the source does not mark deleted, so a
        # row that was absent from the last re-import comes back too — until the
        # next import of the document, which settles it.
        elif successor is None and req.status == "deleted" and not is_marked_deleted(
            {"Notes": req.notes, "Definition": req.definition}
        ):
            record_change(db, req, "Status", "deleted", "active", source=source,
                          note="document no longer superseded")
            req.status = "active"
        else:
            continue
        req.version += 1
        changed += 1
    return changed


# ── what a withdrawn requirement was carried over to ───────────────────────

def _squash(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", text or "").upper()


def _mention_re(key: str) -> re.Pattern:
    """The identifier as it may be written elsewhere: the separators between
    its parts are free ("ICD-X-IRD-98765" is cited as "ICD-X IRD 98765"), its
    ends are not ("…98765" must not match inside "…987650")."""
    parts = [re.escape(part) for part in re.split(r"[^A-Za-z0-9]+", key) if part]
    return re.compile(r"(?<![A-Za-z0-9])" + r"[^A-Za-z0-9]*".join(parts) + r"(?![A-Za-z0-9])", re.I)


def _history(req: Requirement) -> str:
    """Where a source document says what a requirement used to be: the original
    identifier and the record of updates ("was INS-TRS-0042")."""
    return f"{req.original_esa_identifier or ''}\n{req.updates_made or ''}"


def _text(req: Requirement) -> str:
    return " ".join(re.sub(r"[\"“”'’]", " ", (req.definition or "").lower()).split())


def _words(text: str) -> frozenset:
    return frozenset(re.findall(r"[a-z0-9]{3,}", text))


class _Scope:
    """One document's requirements, prepared for looking things up in."""

    def __init__(self, requirements: list):
        # A deleted requirement can still say what it replaced; only a live one
        # can be what something reads like now.
        self.history = [(r, _squash(_history(r))) for r in requirements]
        self.history = [(r, squashed) for r, squashed in self.history if squashed]
        self.texts = [(r, _text(r)) for r in requirements if r.status == "active"]
        self.texts = [(r, text, _words(text)) for r, text in self.texts if text]

    def naming(self, key: str) -> list:
        """Requirements that name ``key`` in their own history."""
        squashed, pattern = _squash(key), _mention_re(key)
        return [r for r, history in self.history if squashed in history and pattern.search(_history(r))]

    def resembling(self, text: str) -> list:
        """(requirement, score) for the closest live texts, best first. An empty
        text resembles nothing: two empty strings compare as identical."""
        if not text:
            return []
        words = _words(text)
        matcher = difflib.SequenceMatcher(autojunk=False)
        matcher.set_seq2(text)  # the sequence difflib caches its index for
        found = []
        for req, other, other_words in self.texts:
            if len(words & other_words) < SHARED_WORDS * min(len(words), len(other_words)):
                continue
            matcher.set_seq1(other)
            if (matcher.real_quick_ratio() >= CANDIDATE and matcher.quick_ratio() >= CANDIDATE
                    and (score := matcher.ratio()) >= CANDIDATE):
                found.append((req, score))
        return sorted(found, key=lambda pair: -pair[1])[:MAX_CANDIDATES]


@dataclass
class Successor:
    requirement: Requirement
    basis: str  # "named": its history names the old identifier | "text": its text resembles the old one
    score: float = 0.0  # text similarity, basis "text" only


@dataclass
class LostParent:
    """A live requirement naming a withdrawn parent that nothing it traces to
    has taken over."""

    child: Requirement
    parent: Requirement
    scope: Document  # where a successor was looked for
    successors: list = field(default_factory=list)  # Successor, named ones first


def _live_ancestors(start: int, parents_of: dict) -> set:
    seen, stack = set(), [start]
    while stack:
        for parent_id in parents_of.get(stack.pop(), ()):
            if parent_id not in seen:
                seen.add(parent_id)
                stack.append(parent_id)
    return seen


def lost_parent_refs(db: Session, project: Project) -> list:
    """Parent references of live requirements that died with their parent.

    The parent is withdrawn — deleted in its document, or in a superseded
    document — and the requirement traces to nothing that took its place. Looked
    for in the document that replaced the parent's (its own, for a requirement
    deleted by a new issue): a live requirement naming the old identifier in its
    history, or one whose text resembles the old text. The second is the case
    nobody recorded: an identifier dropped and its requirement written again
    under a new one.

    A reference is not listed once the requirement traces to such a successor
    (named, or textually the same) — it has been carried over, and the old
    identifier in the ParentID cell is only history. A named successor that was
    deleted in turn carries nothing over, and is shown as that.
    """
    reqs = db.query(Requirement).filter_by(project_id=project.id).all()
    by_id = {r.id: r for r in reqs}
    documents = {d.id: d for d in project.documents}
    links = db.query(RequirementLink).filter_by(project_id=project.id, resolved=True).all()

    def live(req_id) -> bool:
        return req_id in by_id and by_id[req_id].status == "active"

    parents_of: dict[int, list] = {}
    stale = []
    for link in links:
        if not live(link.child_id) or link.parent_id not in by_id:
            continue
        if live(link.parent_id):
            parents_of.setdefault(link.child_id, []).append(link.parent_id)
        elif link.parent_id != link.child_id:
            stale.append((by_id[link.child_id], by_id[link.parent_id]))
    if not stale:
        return []

    scopes: dict[int, _Scope] = {}

    def scope_of(document: Document) -> _Scope:
        if document.id not in scopes:
            scopes[document.id] = _Scope([r for r in reqs if r.document_id == document.id])
        return scopes[document.id]

    named: dict[int, list] = {}
    resembling: dict[int, list] = {}
    result = []
    for child, parent in stale:
        target = current_successor(documents[parent.document_id])
        scope = scope_of(target)
        if parent.id not in named:
            named[parent.id] = scope.naming(parent.req_key)
        ancestors = _live_ancestors(child.id, parents_of)
        if any(r.id in ancestors for r in named[parent.id]):
            continue
        if parent.id not in resembling:
            resembling[parent.id] = scope.resembling(_text(parent))
        if any(r.id in ancestors and score >= SAME_TEXT for r, score in resembling[parent.id]):
            continue
        successors = [Successor(r, "named") for r in named[parent.id] if r.id != child.id]
        taken = {s.requirement.id for s in successors} | {child.id}
        successors += [Successor(r, "text", score) for r, score in resembling[parent.id] if r.id not in taken]
        result.append(LostParent(child=child, parent=parent, scope=target, successors=successors))

    order = {d.id: (d.hierarchy_level is None, d.hierarchy_level or 0, d.id) for d in documents.values()}
    return sorted(result, key=lambda lost: (order[lost.child.document_id], lost.child.req_key, lost.parent.req_key))


def auto_supersede(db: Session, project: Project, document: Document) -> list:
    """Documents the one just imported has taken over completely.

    A document at the same level is marked superseded by ``document`` when
    every reference into it from elsewhere has been carried over: each
    requirement that names one of its requirements as parent also traces to a
    requirement of ``document`` whose history names that parent. One reference
    left behind is enough to leave the old document alone — it is then for a
    person to supersede it, and the Resolve view lists what was left.

    A document nothing refers to is never touched: no reference was taken
    over, so there is no evidence to act on.
    """
    if document.superseded_by_id is not None or document.hierarchy_level is None:
        return []
    db.flush()  # the session does not autoflush: links just rebuilt are still pending
    reqs = db.query(Requirement).filter_by(project_id=project.id, status="active").all()
    by_id = {r.id: r for r in reqs}
    scope = _Scope([r for r in reqs if r.document_id == document.id])
    if not scope.history:
        return []
    parents_of: dict[int, list] = {}
    references: dict[int, list] = {}  # document id -> (child, parent) from elsewhere
    for link in db.query(RequirementLink).filter_by(project_id=project.id, resolved=True):
        child, parent = by_id.get(link.child_id), by_id.get(link.parent_id)
        if child is None or parent is None:
            continue
        parents_of.setdefault(child.id, []).append(parent.id)
        if child.document_id not in (parent.document_id, document.id):
            references.setdefault(parent.document_id, []).append((child, parent))

    def carried(child: Requirement, parent: Requirement) -> bool:
        ancestors = _live_ancestors(child.id, parents_of)  # live ones only: reqs is
        return any(r.id in ancestors for r in scope.naming(parent.req_key))

    taken = []
    for other in project.documents:
        if (other.id == document.id or other.superseded_by_id is not None
                or other.hierarchy_level != document.hierarchy_level):
            continue
        refs = references.get(other.id)
        if refs and all(carried(child, parent) for child, parent in refs):
            set_superseded(db, other, document, source="import")
            taken.append(other)
    return taken


# ── the comparison view: old requirement, what replaced it, who traced to it ──

# The re-bind record a source can leave in UpdatesMade, one line per old parent:
# "IRD-XYZ-001 -> IRD-XYZ-002: IRD Issue 2 change log ...".
REBIND_RE = re.compile(r"^(.+?)\s+->\s+(\S+?):", re.M)


def _trace_history(req: Requirement) -> str:
    """A requirement's history as evidence of its old parents: a re-bind
    record counts with its old identifier only — its reason ("IRD-XYZ-003 to
    105 deleted in Issue 3") names identifiers the requirement never traced to."""
    lines = [(m.group(1) if (m := REBIND_RE.match(line)) else line) for line in (req.updates_made or "").splitlines()]
    return f"{req.original_esa_identifier or ''}\n" + "\n".join(lines)


def word_diff(old: str, new: str) -> list:
    """(tag, text) runs that turn ``old`` into ``new`` word by word: equal | del | ins."""
    a, b = re.findall(r"\S+\s*", old or ""), re.findall(r"\S+\s*", new or "")
    runs = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            runs.append(("equal", "".join(a[i1:i2])))
            continue
        if i2 > i1:
            runs.append(("del", "".join(a[i1:i2])))
        if j2 > j1:
            runs.append(("ins", "".join(b[j1:j2])))
    return runs


@dataclass
class Replacement:
    requirement: Requirement
    basis: str  # "named" (its history gives the old id) | "re-bound" (a requirement moved to it) | "text"
    score: float = 0.0  # basis "text"
    by: list = field(default_factory=list)  # basis "re-bound": the requirements whose record says so
    diff: list = field(default_factory=list)  # word_diff(old text, this text)


@dataclass
class FormerChild:
    requirement: Requirement
    still_names: bool  # its ParentID still holds the old identifier
    now: list = field(default_factory=list)  # its live parents today


@dataclass
class SupersededRow:
    old: Requirement
    replacements: list = field(default_factory=list)
    trace: list = field(default_factory=list)  # FormerChild


@dataclass
class SupersededComparison:
    document: Document
    successor: Document
    rows: list = field(default_factory=list)
    total: int = 0  # requirements in the superseded document
    with_trace: int = 0  # of those, something traced to


def _natural(key: str) -> list:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", key)]


def superseded_comparison(db: Session, project: Project, document: Document, everything: bool = False):
    """Each requirement of a superseded document beside what replaced it.

    Replaced by: a requirement of the successor document whose history names the
    old identifier, one that a re-bind record ("OLD -> NEW: why") moved a
    requirement to, or — when neither exists — the closest texts in the
    successor. Old trace: the requirements that named the old one as parent,
    either still (ParentID) or in their own history, with their parents today.

    Rows nothing traced to are left out unless ``everything``; text matching is
    only done for rows with a trace, to keep the page quick on large documents.
    """
    successor = current_successor(document)
    reqs = db.query(Requirement).filter_by(project_id=project.id).all()
    by_id = {r.id: r for r in reqs}
    by_key = {r.req_key: r for r in reqs}
    parents_of: dict[int, list] = {}
    children_of: dict[int, list] = {}
    for link in db.query(RequirementLink).filter_by(project_id=project.id, resolved=True):
        child, parent = by_id.get(link.child_id), by_id.get(link.parent_id)
        if child is None or parent is None or child.status != "active":
            continue
        if parent.status == "active":
            parents_of.setdefault(child.id, []).append(parent)
        if parent.document_id == document.id:
            children_of.setdefault(parent.id, []).append(child)

    scope = _Scope([r for r in reqs if r.document_id == successor.id])
    elsewhere = [
        (r, _squash(_trace_history(r))) for r in reqs
        if r.status == "active" and r.document_id not in (document.id, successor.id)
        and (r.original_esa_identifier or r.updates_made)
    ]
    result = SupersededComparison(document=document, successor=successor)
    for old in sorted((r for r in reqs if r.document_id == document.id), key=lambda r: _natural(r.req_key)):
        result.total += 1
        squashed, pattern = _squash(old.req_key), _mention_re(old.req_key)
        former = {c.id: FormerChild(c, still_names=True) for c in children_of.get(old.id, [])}
        for req, history in elsewhere:
            if req.id not in former and squashed in history and pattern.search(_trace_history(req)):
                former[req.id] = FormerChild(req, still_names=False)
        if former:
            result.with_trace += 1
        elif not everything:
            continue

        replacements: dict[int, Replacement] = {r.id: Replacement(r, "named") for r in scope.naming(old.req_key)}
        for child in former.values():
            for left, right in REBIND_RE.findall(child.requirement.updates_made or ""):
                new = by_key.get(right)
                if new is None or not pattern.fullmatch(left.strip()):
                    continue
                entry = replacements.setdefault(new.id, Replacement(new, "re-bound"))
                if entry.basis == "re-bound":
                    entry.by.append(child.requirement)
        if not replacements and former:
            for req, score in scope.resembling(_text(old)):
                replacements[req.id] = Replacement(req, "text", score)
        for entry in replacements.values():
            entry.diff = word_diff(old.definition, entry.requirement.definition)
        for child in former.values():
            child.now = sorted(parents_of.get(child.requirement.id, []), key=lambda r: _natural(r.req_key))
        result.rows.append(SupersededRow(
            old=old,
            replacements=list(replacements.values()),
            trace=sorted(former.values(), key=lambda c: _natural(c.requirement.req_key)),
        ))
    return result
