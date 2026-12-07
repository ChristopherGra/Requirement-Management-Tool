from sqlalchemy.orm import Session

from ..models import ChangeRecord, Requirement


def record_change(
    db: Session,
    req: Requirement,
    field: str,
    old_value: str,
    new_value: str,
    source: str,
    note: str = "",
):
    db.add(
        ChangeRecord(
            project_id=req.project_id,
            requirement_id=req.id,
            req_key=req.req_key,
            field=field,
            old_value=old_value or "",
            new_value=new_value or "",
            source=source,
            note=note,
        )
    )
