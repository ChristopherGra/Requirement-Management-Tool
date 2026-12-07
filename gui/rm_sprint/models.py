import json
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# Mapping between RM's 18-column DOORS-compatible schema and Requirement attributes.
# Order matters: it is the export column order.
RM_COLUMN_TO_ATTR = {
    "ParentID": "parent_refs",
    "RequirementID": "req_key",
    "Type": "req_type",
    "SubType": "sub_type",
    "Title": "title",
    "Definition": "definition",
    "Notes": "notes",
    "Remarks": "remarks",
    "Responsibility": "responsibility",
    "SubSysApplicability": "subsys_applicability",
    "Applicability": "applicability",
    "Compliance": "compliance",
    "ComplianceNotes": "compliance_notes",
    "Verification": "verification",
    "VerificationNotes": "verification_notes",
    "ReferenceDocument": "reference_document",
    "OriginalESAIdentifier": "original_esa_identifier",
    "UpdatesMade": "updates_made",
}
ATTR_TO_RM_COLUMN = {attr: col for col, attr in RM_COLUMN_TO_ATTR.items()}


class Project(Base):
    __tablename__ = "project"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(256))
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    # How this project's exports write Applicability/Compliance (services/
    # vocabulary.py): rolled up from the implementing requirements or as
    # entered, and in which tokens — JSON {"preset": "yn"|"ana"|"stored",
    # "applicability": {value: replacement}, "compliance": {...}}.
    output_rollup: Mapped[bool] = mapped_column(Boolean, default=False)
    output_vocabulary: Mapped[str] = mapped_column(Text, default="")

    @property
    def slug(self) -> str:
        """URL identifier: code alone isn't descriptive enough once a project's
        name (e.g. "ASW") repeats across missions, so the two are combined —
        unique because code already is, e.g. "PROJ_ASW"."""
        return f"{self.code}_{self.name}"

    documents: Mapped[list["Document"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="Document.hierarchy_level",
    )
    requirements: Mapped[list["Requirement"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    changes: Mapped[list["ChangeRecord"]] = relationship(
        cascade="all, delete-orphan", order_by="ChangeRecord.changed_at.desc()"
    )
    parent_key_decisions: Mapped[list["ParentKeyDecision"]] = relationship(
        cascade="all, delete-orphan"
    )
    glossary: Mapped[list["Glossary"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class Document(Base):
    """A requirement source at one level of the flowdown hierarchy.

    Either imported from a file (third-party or own baseline) or created empty
    to hold internally established requirements. hierarchy_level 0 is the most
    abstract level (e.g. mission requirements); None means unranked/extra.
    """

    __tablename__ = "document"
    __table_args__ = (UniqueConstraint("project_id", "label"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id"))
    label: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(256), default="")
    doc_code: Mapped[str] = mapped_column(String(128), default="")
    revision: Mapped[str] = mapped_column(String(64), default="")
    hierarchy_level: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    source_kind: Mapped[str] = mapped_column(String(16), default="third_party")  # third_party | internal
    original_filename: Mapped[str] = mapped_column(Text, default="")
    stored_path: Mapped[str] = mapped_column(Text, default="")
    imported_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    # The import recipe that produced this document's rows, kept so the mapping
    # can be corrected later against the stored file without being re-derived by
    # hand — several documents typically come from different sheets of one
    # workbook, and the sheet is not recoverable from the file alone.
    sheet_name: Mapped[str] = mapped_column(Text, default="")
    column_mappings: Mapped[str] = mapped_column(Text, default="")  # JSON: source column -> RM column
    id_template: Mapped[str] = mapped_column(Text, default="")
    pdf_settings: Mapped[str] = mapped_column(Text, default="")  # JSON: page range, header/footer crop, scheme

    # Set = this document has been replaced by that one and is disabled: its
    # requirements are withdrawn (status deleted) and stay only as the record
    # of where old identifiers come from — services/supersession.py.
    superseded_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("document.id"), default=None)
    superseded_by: Mapped[Optional["Document"]] = relationship(remote_side="Document.id")

    def mapping_dict(self) -> dict:
        if not self.column_mappings:
            return {}
        try:
            return json.loads(self.column_mappings)
        except ValueError:
            return {}

    project: Mapped["Project"] = relationship(back_populates="documents")
    requirements: Mapped[list["Requirement"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )


class Requirement(Base):
    __tablename__ = "requirement"
    __table_args__ = (UniqueConstraint("project_id", "req_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id"))
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id"))

    req_key: Mapped[str] = mapped_column(String(128))  # RequirementID
    parent_refs: Mapped[str] = mapped_column(Text, default="")  # raw ParentID string
    req_type: Mapped[str] = mapped_column(Text, default="")
    sub_type: Mapped[str] = mapped_column(Text, default="")
    title: Mapped[str] = mapped_column(Text, default="")
    definition: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    remarks: Mapped[str] = mapped_column(Text, default="")
    responsibility: Mapped[str] = mapped_column(Text, default="")
    subsys_applicability: Mapped[str] = mapped_column(Text, default="")
    applicability: Mapped[str] = mapped_column(Text, default="")
    compliance: Mapped[str] = mapped_column(Text, default="")
    compliance_notes: Mapped[str] = mapped_column(Text, default="")
    verification: Mapped[str] = mapped_column(Text, default="")
    verification_notes: Mapped[str] = mapped_column(Text, default="")
    reference_document: Mapped[str] = mapped_column(Text, default="")
    original_esa_identifier: Mapped[str] = mapped_column(Text, default="")
    updates_made: Mapped[str] = mapped_column(Text, default="")

    # Flowdown resolution: a requirement is resolved by having children
    # (traced down) or by an explicit decision — "implement" (flowdown still
    # to be established) or "not_applicable" (no further trace down needed).
    # Empty string = not reviewed yet.
    resolution: Mapped[str] = mapped_column(String(16), default="")  # "" | implement | not_applicable
    resolution_note: Mapped[str] = mapped_column(Text, default="")

    status: Mapped[str] = mapped_column(String(16), default="active")  # active | deleted
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    project: Mapped["Project"] = relationship(back_populates="requirements")
    document: Mapped["Document"] = relationship(back_populates="requirements")
    links_as_child: Mapped[list["RequirementLink"]] = relationship(
        foreign_keys="RequirementLink.child_id",
        back_populates="child",
        cascade="all, delete-orphan",
    )
    links_as_parent: Mapped[list["RequirementLink"]] = relationship(
        foreign_keys="RequirementLink.parent_id",
        back_populates="parent",
        cascade="all, delete-orphan",
    )
    changes: Mapped[list["ChangeRecord"]] = relationship(
        cascade="all, delete-orphan", order_by="ChangeRecord.changed_at.desc()"
    )

    def to_rm_dict(self) -> dict:
        return {col: getattr(self, attr) or "" for col, attr in RM_COLUMN_TO_ATTR.items()}


class RequirementLink(Base):
    """One child->parent trace edge, derived from Requirement.parent_refs.

    resolved=False means the referenced parent key does not exist in the
    project (an external / higher-level requirement). same_level=True means it
    does exist but is not hierarchically above the child — see below.
    """

    __tablename__ = "requirementlink"
    __table_args__ = (Index("ix_requirementlink_project_resolved", "project_id", "resolved"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id"))
    child_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"))
    parent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("requirement.id"), default=None)
    parent_key: Mapped[str] = mapped_column(String(128))
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    # The resolved parent is not above the child in the hierarchy — same
    # document, or a document at the same or a more derived level. Two very
    # different things look identical here: a document's own internal flowdown
    # (legitimate), and a cross-reference to a neighbour that happens to sit in
    # the ParentID cell (which credits a requirement to software that never
    # touched it). Only a person can tell them apart, so this is flagged for
    # review and never silently dropped — the edge still traces. One real project has 450.
    same_level: Mapped[bool] = mapped_column(Boolean, default=False)

    child: Mapped["Requirement"] = relationship(
        foreign_keys=[child_id], back_populates="links_as_child"
    )
    parent: Mapped[Optional["Requirement"]] = relationship(
        foreign_keys=[parent_id], back_populates="links_as_parent"
    )


class ParentKeyDecision(Base):
    """Review decision for an unresolved parent reference.

    Keyed by the referenced parent key (not the RequirementLink row) because
    rebuild_links recreates all links on every import — the decision has to
    survive that. Applies to every requirement referencing the key.
    """

    __tablename__ = "parentkeydecision"
    __table_args__ = (UniqueConstraint("project_id", "parent_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id"))
    parent_key: Mapped[str] = mapped_column(String(128))
    decision: Mapped[str] = mapped_column(String(16))  # external | missing_doc
    note: Mapped[str] = mapped_column(Text, default="")
    decided_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class ChangeRecord(Base):
    __tablename__ = "changerecord"
    __table_args__ = (Index("ix_changerecord_project_id", "project_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id"))
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"))
    req_key: Mapped[str] = mapped_column(String(128))  # denormalized for readable history
    field: Mapped[str] = mapped_column(String(64))
    old_value: Mapped[str] = mapped_column(Text, default="")
    new_value: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(16), default="manual")  # import | manual
    note: Mapped[str] = mapped_column(Text, default="")
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Glossary(Base):
    """Acronym definitions per project."""

    __tablename__ = "glossary"
    __table_args__ = (UniqueConstraint("project_id", "acronym"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id"))
    acronym: Mapped[str] = mapped_column(String(64))  # all-caps
    definition: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    project: Mapped["Project"] = relationship(back_populates="glossary")
