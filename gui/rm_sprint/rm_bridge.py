"""Bridge to the RM repository, used as a library.

RM lives in its own repo (settings.rm_path) and uses absolute imports rooted
at its own directory (``utils``, ``processors``), so that directory is put on
sys.path before importing.

RM's processors are interactive on the CLI (sheet selection, column mapping
via ``debug_input``). In the web app those choices are collected in the import
form and pre-seeded into RM's FileCache instead; ``non_interactive()`` makes
sure any prompt RM would still raise becomes an exception rather than a hung
server process.
"""
import sys
import types
from contextlib import contextmanager

from .config import settings


class InteractiveInputRequired(RuntimeError):
    """RM asked for terminal input; the web flow must supply the choice instead."""

    def __init__(self, prompt: str):
        super().__init__(
            "RM requires an interactive choice that was not provided by the "
            f"import form: {prompt!r}"
        )
        self.prompt = prompt


def _ensure_rm_on_path():
    rm_dir = str(settings.rm_path)
    if rm_dir not in sys.path:
        sys.path.insert(0, rm_dir)


_rm = None


def rm() -> types.SimpleNamespace:
    """Import and cache the RM classes/constants used by the app."""
    global _rm
    if _rm is None:
        _ensure_rm_on_path()
        from processors import ExcelProcessor, PDFProcessor
        from utils import COLUMN_MAPPING, COLUMNS, FileCache

        _rm = types.SimpleNamespace(
            ExcelProcessor=ExcelProcessor,
            PDFProcessor=PDFProcessor,
            FileCache=FileCache,
            COLUMNS=list(COLUMNS),
            COLUMN_MAPPING=dict(COLUMN_MAPPING),
        )
    return _rm


@contextmanager
def corrected_column_mapping(targets: dict):
    """Override RM's column aliases for the duration of one import.

    RM maps columns in a first pass that reads ``COLUMN_MAPPING`` directly and
    never consults the FileCache (``ExcelProcessor._map_columns``), so a wrong
    alias cannot be corrected by seeding cached choices — the only way in is the
    table itself. It is restored on the way out, so this never leaks into
    another import or another consumer of the library.

    ``targets`` maps a standardized source column name to the RM column it
    should land in.
    """
    _ensure_rm_on_path()
    import utils.constants as _constants

    live = _constants.COLUMN_MAPPING
    missing = object()
    saved = {}
    try:
        for column, target in targets.items():
            if live.get(column, missing) != target:
                saved[column] = live.get(column, missing)
                live[column] = target
        yield
    finally:
        for column, previous in saved.items():
            if previous is missing:
                live.pop(column, None)
            else:
                live[column] = previous


@contextmanager
def source_text_kept():
    """Keep cell text as the source wrote it for the duration of one import.

    RM's ``clean_cell_value`` transliterates every cell to ASCII — right for
    RM's own LaTeX/csv outputs, wrong for a database of record: "250µs" was
    stored as "250s", "10⁻⁶" lost its minus sign, "°", "Ω" and "§" vanished.
    Only that step is switched off; the rest of RM's cleaning (whitespace,
    _x000D_, line breaks) still runs. Restored on the way out.
    """
    _ensure_rm_on_path()
    import utils.text_processing as _text_mod

    original = _text_mod.normalize_unicode_text
    _text_mod.normalize_unicode_text = lambda text: text if isinstance(text, str) else str(text)
    try:
        yield
    finally:
        _text_mod.normalize_unicode_text = original


@contextmanager
def non_interactive():
    """Replace RM's debug_input with one that raises instead of blocking."""
    _ensure_rm_on_path()
    import processors.excel_processor as _excel_mod
    import utils.io_helpers as _io_mod

    def _raise(prompt, debug_key=None):
        raise InteractiveInputRequired(str(prompt))

    patched = [(_excel_mod, _excel_mod.debug_input), (_io_mod, _io_mod.debug_input)]
    for mod, _ in patched:
        mod.debug_input = _raise
    try:
        yield
    finally:
        for mod, original in patched:
            mod.debug_input = original
