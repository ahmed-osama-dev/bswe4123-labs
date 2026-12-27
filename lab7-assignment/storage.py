"""Idempotent simulation outputs, with crash-recoverable file projections."""
from __future__ import annotations
import json, os, sqlite3, tempfile
from pathlib import Path

class EventConflict(ValueError):
    pass

class EventStore:
    def __init__(self, root: Path, kind: str):
        self.root = root
        self.kind = kind
        root.mkdir(parents=True, exist_ok=True)
        self.db = root / (kind + ".sqlite3")
        with self._connect() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("""CREATE TABLE IF NOT EXISTS handled(
              message_id TEXT PRIMARY KEY, exam_id TEXT UNIQUE NOT NULL,
              event_json TEXT NOT NULL, worker TEXT NOT NULL)""")

    def _connect(self):
        return sqlite3.connect(self.db, timeout=15)

    def has(self, event: dict) -> bool:
        with self._connect() as c:
            row = c.execute("SELECT event_json FROM handled WHERE message_id=?", (event["message_id"],)).fetchone()
        if not row:
            return False
        if json.loads(row[0]) != event:
            raise EventConflict("same message_id with different payload")
        return True

    def _atomic_write(self, target: Path, text: str) -> None:
        fd, tmp = tempfile.mkstemp(prefix=target.name+".", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def project(self) -> None:
        # Serialize projections across competing workers. SQLite is canonical;
        # a redelivery after a crash can rebuild the output file without a second row.
        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            records = [(json.loads(r[0]), r[1]) for r in c.execute(
                "SELECT event_json, worker FROM handled ORDER BY rowid")]
            if self.kind == "notifier":
                lines = [json.dumps({"message_id": e["message_id"], "exam_id": e["exam_id"],
                          "course_code": e["course_code"], "students_count": e["students_count"],
                          "worker": w, "action": "simulated_email"}, ensure_ascii=False)
                         for e, w in records]
                self._atomic_write(self.root / "outbox.jsonl",
                                   "\n".join(lines) + ("\n" if lines else ""))
            else:
                timetable: dict[str, list[dict]] = {}
                for event, _ in records:
                    timetable.setdefault(event["day"], []).append(event)
                for entries in timetable.values():
                    entries.sort(key=lambda e: (e["start_hour"], e["exam_id"]))
                self._atomic_write(self.root / "timetable.json", json.dumps(timetable, indent=2, ensure_ascii=False) + "\n")

    def apply(self, event: dict, worker: str) -> bool:
        encoded = json.dumps(event, sort_keys=True, ensure_ascii=False)
        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT message_id, event_json FROM handled WHERE message_id=? OR exam_id=?",
                            (event["message_id"], event["exam_id"])).fetchone()
            if row is not None:
                if row[0] != event["message_id"] or json.loads(row[1]) != event:
                    raise EventConflict("conflicting exam/message identity")
                inserted = False
            else:
                c.execute("INSERT INTO handled VALUES (?,?,?,?)",
                          (event["message_id"], event["exam_id"], encoded, worker))
                inserted = True
        # Crash between commit and projection is repairable via redelivery.
        self.project()
        return inserted
