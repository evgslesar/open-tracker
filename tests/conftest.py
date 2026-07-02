from __future__ import annotations

import gc
import os
from pathlib import Path

import pytest

# Each test module gets its own isolated SQLite database so that module-scoped
# create_app() calls don't fight over a single shared DB file. The env var is
# set in a module-scoped autouse fixture keyed by the module's own path, so
# parallel/sequenced runs never collide.

_DATA_DIR = Path("data")
_DATA_DIR.mkdir(exist_ok=True)


def _purge(path: Path) -> None:
    """Remove a SQLite DB and its WAL/SHM sidecars if present."""
    for candidate in (path, path.with_suffix(path.suffix + "-wal"),
                      path.with_suffix(path.suffix + "-shm")):
        if candidate.exists():
            try:
                candidate.unlink()
            except PermissionError:
                pass


@pytest.fixture(scope="module", autouse=True)
def _isolated_db(request):
    """Give each test module a fresh database file, set via env before import.

    The module-scope create_app() fixture reads the env at call time, so we set
    it per module and purge the file first to start clean.
    """
    slug = Path(request.module.__file__).stem
    db_path = _DATA_DIR / f"test_{slug}.db"
    _purge(db_path)
    os.environ["OPENTRACKER_DATABASE_URL"] = f"sqlite:///{db_path}"
    yield
    # Drop references so the SQLite handles close before we try to purge.
    gc.collect()
    _purge(db_path)
