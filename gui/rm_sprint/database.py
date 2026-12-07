from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    pass


settings.ensure_dirs()

_is_sqlite = settings.db_url.startswith("sqlite")
engine = create_engine(
    settings.db_url,
    connect_args={"check_same_thread": False} if _is_sqlite else {},
)


@event.listens_for(engine, "connect")
def _sqlite_fk_pragma(dbapi_conn, _record):
    if _is_sqlite:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    from . import models  # noqa: F401  (register mappings)

    Base.metadata.create_all(engine)
    _add_missing_columns()
    _add_missing_indexes()


def _add_missing_columns():
    """Minimal migration: add columns the models define but existing tables
    lack. Handles simple additive schema changes (plain ALTER TABLE ADD
    COLUMN works on SQLite and MariaDB alike); anything else needs a real
    migration."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            existing = {col["name"] for col in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in existing:
                    continue
                ddl = (
                    f"ALTER TABLE {table.name} ADD COLUMN {column.name} "
                    f"{column.type.compile(engine.dialect)}"
                )
                default = getattr(column.default, "arg", None)
                if isinstance(default, str):
                    ddl += f" DEFAULT '{default}'"
                elif isinstance(default, bool):  # before int: bool is an int subclass
                    ddl += f" DEFAULT {int(default)}"
                elif isinstance(default, (int, float)):
                    ddl += f" DEFAULT {default}"
                conn.execute(text(ddl))


def _add_missing_indexes():
    """Create any index declared on a model but missing from the database.

    create_all() only creates indexes for tables it also creates, so an index
    added to an existing table's __table_args__ needs to be picked up here —
    checkfirst does nothing if it already exists.
    """
    for table in Base.metadata.sorted_tables:
        for index in table.indexes:
            index.create(bind=engine, checkfirst=True)
