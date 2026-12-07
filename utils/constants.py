"""
Shared constants for requirements processing.
Contains column definitions, mappings, and normalization rules.
"""

# Target column order and names (DOORS-compatible 18-column schema)
COLUMNS = [
    "ParentID",
    "RequirementID",
    "Type",
    "SubType",
    "Title",
    "Definition",
    "Notes",
    "Remarks",
    "Responsibility",
    "SubSysApplicability",
    "Applicability",
    "Compliance",
    "ComplianceNotes",
    "Verification",
    "VerificationNotes",
    "ReferenceDocument",
    "OriginalESAIdentifier",
    "UpdatesMade"
]

# Define how incoming columns map to target columns (case-insensitive keys)
COLUMN_MAPPING = {
    "req id": "RequirementID",
    "requirement id": "RequirementID",
    "requirementid": "RequirementID",
    "id": "RequirementID",
    "object identifier": "RequirementID",
    "object id": "RequirementID",
    "parent": "ParentID",
    "parent id": "ParentID",
    "parentid": "ParentID",
    "parent requirement id": "ParentID",
    "source": "ParentID",
    "referenceid": "ParentID",
    "object type": "Type",
    "type": "Type",
    "sub-type": "SubType",
    "subtype": "SubType",
    "title": "Title",
    "shorttext": "Title",
    "definition": "Definition",
    "description": "Definition",
    "req description": "Definition",
    "text": "Definition",
    "note": "Notes",
    "notes": "Notes",
    "comments": "Notes",
    "comment": "Notes",
    "remarks": "Remarks",
    "responsibility": "Responsibility",
    "responsible": "Responsibility",
    "owner": "Responsibility",
    "subsysapplicability": "SubSysApplicability",
    "subsys applicability": "SubSysApplicability",
    "applicability": "Applicability",
    "applicable": "SubSysApplicability",
    "app." : "SubSysApplicability",
    "verification": "Verification",
    "verification method": "Verification",
    "ver." : "Verification",
    "ver": "Verification",
    "compliance": "Compliance",
    "status": "Compliance",
    "compliance status": "Compliance",
    "comp.": "Compliance",
    "compliance note": "ComplianceNotes",
    "compliance notes": "ComplianceNotes",
    "compliance comment": "ComplianceNotes",
    "compliancenotes": "ComplianceNotes",
    "verification note": "VerificationNotes",
    "verification notes": "VerificationNotes",
    "verification comment": "VerificationNotes",
    "verificationnotes": "VerificationNotes",
    "reference": "ReferenceDocument",
    "reference document": "ReferenceDocument",
    "ref doc": "ReferenceDocument",
    "document": "ReferenceDocument",
    "referencedocument" : "ReferenceDocument",
    "original esa identifier": "OriginalESAIdentifier",
    "orginal esa identifier": "OriginalESAIdentifier",  # Common typo
    "esa identifier": "OriginalESAIdentifier",
    "esa id": "OriginalESAIdentifier",
    "originalesaidentifier": "OriginalESAIdentifier",
    "toplevelreq": "OriginalESAIdentifier",
    "updates made": "UpdatesMade",
    "updates": "UpdatesMade",
    "updatesmade": "UpdatesMade",
}

# Compliance normalization mapping
COMPLIANCE_MAP = {
    "compliant": "C",
    "c": "C",
    "non-compliant": "NC",
    "non compliant": "NC",
    "noncompliant": "NC",
    "not-compliant": "NC",
    "not compliant": "NC",
    "notcompliant": "NC",
    "nc": "NC",
    "partially-compliant": "PC",
    "partially compliant": "PC",
    "partial-compliant": "PC",
    "partial compliant": "PC",
    "partially": "PC",
    "partial": "PC",
    "pc": "PC"
}

# PDF keyword mapping (from read_pdf.py)
PDF_KEYWORDS = {
    "ID :": "requirement_id",
    "Object Type :": "type",
    "Source :": "source",
    "Verification Method :": "verification",
    "Compliance :": "compliance",
    "Subsystem Allocation :": "allocation",
    "Justification & Comments :": "comments",
    "Compliance Comment :": "compliance_comment",
    # Add truncated safeguards
    "ompliance Comment :": "compliance_comment",
}

# Debug mode configuration
DEBUG_MODE = False  # Set to True to enable automatic responses
DEBUG_RESPONSES = {
    "sheet_selection": "1",      # Always select first sheet
    "column_mapping": "skip",    # Always skip unmapped columns
}

# Cache configuration
CACHE_DIR = ".cache"
CACHE_FILE = "file_processing_cache.json"
