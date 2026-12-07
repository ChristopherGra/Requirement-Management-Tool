"""Application settings.

Everything is overridable via environment variables so the app can be
deployed next to SPRINT later (pointing RM_SPRINT_DB_URL at MariaDB).
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings:
    def __init__(self):
        # Path to the RM repository, used as a library (processors, tracer, cache)
        self.rm_path = Path(os.environ.get("RM_SPRINT_RM_PATH", str(BASE_DIR.parent)))
        self.data_dir = Path(os.environ.get("RM_SPRINT_DATA_DIR", str(BASE_DIR / "data")))
        self.upload_dir = self.data_dir / "uploads"
        # RM's FileCache is seeded from the web mapping form, see services/importer.py
        self.rm_cache_dir = self.data_dir / "rm_cache"
        self.db_url = os.environ.get(
            "RM_SPRINT_DB_URL", f"sqlite:///{self.data_dir / 'rm_sprint.sqlite3'}"
        )

    def ensure_dirs(self):
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.rm_cache_dir.mkdir(parents=True, exist_ok=True)


settings = Settings()
