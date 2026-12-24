"""Append-only audit log. Every entry carries the hash of the one before it, so later changes show.

The log is also the memory between runs: the state of every invoice is the last entry written about it."""

import hashlib
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from pydantic import TypeAdapter

from app.files import write_atomic
from app.models import Decision, Result

SCHEMA = """
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, time TEXT NOT NULL, event TEXT NOT NULL, file TEXT NOT NULL,
    sha256 TEXT NOT NULL, data TEXT NOT NULL, previous TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS no_update BEFORE UPDATE ON log BEGIN SELECT RAISE(ABORT, 'the log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS no_delete BEFORE DELETE ON log BEGIN SELECT RAISE(ABORT, 'the log is append-only'); END;
"""
START = "0" * 64
RESULT = TypeAdapter(Result)


class AuditError(Exception):
    """The log was tampered with, or someone else wrote to it in the meantime."""


def _hash(*values: object) -> str:
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


class AuditLog:
    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.path, self.originals, self.head = folder / "audit.db", folder / "originals", START
        self.checkpoint = folder / "audit.head"  # number and hash of the newest entry
        with closing(self._open()) as db:
            db.executescript(SCHEMA)

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10, isolation_level=None)

    def results(self) -> list[Result]:
        """Verify the whole chain and return the latest state of every invoice."""
        state, previous, number = dict[str, Result](), START, 0
        saved = self.checkpoint.read_text("utf-8") if self.checkpoint.exists() else "0"
        count, _, head = saved.partition(" ")
        with closing(self._open()) as db:
            rows = db.execute("SELECT id, time, event, file, sha256, data, previous, hash FROM log ORDER BY id")
            for number, (*values, stored) in enumerate(rows, 1):
                if values[0] != number or values[-1] != previous or _hash(*values) != stored:
                    raise AuditError(f"The audit log was changed at entry {number}")
                previous = stored
                if number == int(count) and stored != head:
                    raise AuditError("The audit log does not match its checkpoint")
                if values[2] != Decision.SKIPPED:
                    result = RESULT.validate_json(values[5])
                    state[result.key] = result
        # after a crash the log can be one step ahead of the checkpoint, but never behind it
        if number < int(count) or (number and not int(count)):
            raise AuditError(f"The audit log has {number} entries, but its checkpoint says {count}")
        self.head = previous
        return list(state.values())

    def append(self, *results: Result, event: str = "", first: Callable[[], object] = lambda: None) -> None:
        """All entries or none. `first` runs while the log is locked; if it fails, nothing is written.

        Fails if the log moved on since it was last read, because the decision may then rest on old facts."""
        with closing(self._open()) as db:
            db.execute("BEGIN IMMEDIATE")
            number, head = db.execute("SELECT id, hash FROM log ORDER BY id DESC LIMIT 1").fetchone() or (0, START)
            if head != self.head:
                raise AuditError("The audit log was changed by someone else, please try again")
            first()
            for result in results:
                number += 1
                values = (number, datetime.now(UTC).isoformat(timespec="seconds"), event or result.decision.value,
                          result.file, result.sha256, RESULT.dump_json(result).decode(), head)  # fmt: skip
                head = _hash(*values)
                db.execute("INSERT INTO log VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (*values, head))
            db.execute("COMMIT")
            self.head = head
            write_atomic(self.checkpoint, f"{number} {head}".encode())

    def store(self, source: Path, result: Result) -> None:
        """Keep the unchanged original under its hash. Files that were refused before hashing have none."""
        target = self.original(result)
        if result.sha256 and not target.exists():
            data = source.read_bytes()
            if hashlib.sha256(data).hexdigest() != result.sha256:
                raise AuditError(f"{source.name} changed while it was processed")
            write_atomic(target, data)

    def original(self, result: Result) -> Path:
        return self.originals / f"{result.sha256}{Path(result.file).suffix.lower()}"
