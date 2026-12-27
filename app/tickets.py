"""Tickets and unanswered questions, in a small SQLite file.

This is a public demo, so every visitor only sees the shared sample rows plus
their own. Nobody can read what another visitor typed. On a free server the file
is reset when the server restarts, and the samples are added again.
"""

import re
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path

from app.config import ROOT
from app.documents import load_articles

SAMPLE = "sample"
FIRST_NUMBER = 1000
CATEGORIES = ["Access", "Email", "Network", "Hardware", "Software", "Security", "Other"]
PRIORITIES = ["P1", "P2", "P3", "P4"]
TICKET_ID = re.compile(r"\bVL-(\d{4,9})\b", re.IGNORECASE)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT, visitor TEXT NOT NULL, title TEXT NOT NULL,
    category TEXT NOT NULL, priority TEXT NOT NULL, description TEXT NOT NULL,
    status TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gaps (
    visitor TEXT NOT NULL, question TEXT NOT NULL, asked INTEGER NOT NULL, last_asked TEXT NOT NULL,
    PRIMARY KEY (visitor, question));
"""

SAMPLE_TICKETS = [
    ("Label printer at dock 3 prints blank labels", "Hardware", "P2", "Gap sensor cleaned.", "In progress"),
    ("AutoCAD licence expired", "Software", "P3", "Licence expired message at start-up.", "Resolved"),
    ("Linux laptop needs VPN access", "Network", "P4", "ZenTunnel does not support Linux.", "Open"),
]  # fmt: skip
SAMPLE_GAPS = [
    ("How do I get guest wifi for a visitor?", 9),
    ("How do I order a new keyboard or mouse?", 6),
    ("The projector in the meeting room is not working", 4),
]


def priority_policy(kb_dir: Path, doc_id: str) -> str:
    """The text of the KB article that defines P1-P4."""
    return next((a.body for a in load_articles(kb_dir) if a.doc_id == doc_id), "")


def sla_for(priority: str, policy: str) -> dict:
    """Read the promised times for a priority from the KB table (never typed into code)."""
    row = re.search(rf"^\|\s*{priority}\s*\|([^|]+)\|([^|]+)\|([^|]+)\|", policy, re.MULTILINE)
    if not row:
        return {}
    note = next((ln.strip() for ln in policy.splitlines() if ln.startswith(f"{priority} tickets must")), "")
    return {"first_response": row[2].strip(), "resolution": row[3].strip(), "note": note}


class TicketStore:
    def __init__(self, path: str):
        file = Path(path)
        if path != ":memory:":
            file = file if file.is_absolute() else ROOT / file
            file.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()  # FastAPI runs requests in several threads
        self._db = sqlite3.connect(path if path == ":memory:" else file, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock, self._db:
            self._db.executescript(SCHEMA)
            if not self._db.execute("SELECT 1 FROM tickets LIMIT 1").fetchone():
                self._seed()

    def _seed(self) -> None:
        now = self._now()
        for title, category, priority, description, status in SAMPLE_TICKETS:
            self._db.execute(
                "INSERT INTO tickets (visitor, title, category, priority, description, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (SAMPLE, title, category, priority, description, status, now),
            )
        self._db.executemany(
            "INSERT OR IGNORE INTO gaps VALUES (?, ?, ?, ?)", [(SAMPLE, q, n, now) for q, n in SAMPLE_GAPS]
        )

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat(timespec="seconds")

    @staticmethod
    def _ticket(row: sqlite3.Row) -> dict:
        data = {k: row[k] for k in ("title", "category", "priority", "description", "status", "created_at")}
        return {"id": f"VL-{FIRST_NUMBER + row['id']}", **data, "sample": row["visitor"] == SAMPLE}

    def create(self, visitor: str, title: str, category: str, priority: str, description: str) -> dict:
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT INTO tickets (visitor, title, category, priority, description, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'Open', ?)",
                (visitor, title, category, priority, description, self._now()),
            )
            row = self._db.execute("SELECT * FROM tickets WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._ticket(row)

    def visible(self, visitor: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM tickets WHERE visitor IN (?, ?) ORDER BY id DESC", (visitor, SAMPLE)
            ).fetchall()
        return [self._ticket(r) for r in rows]

    def get(self, visitor: str, ticket_id: str) -> dict | None:
        m = TICKET_ID.search(ticket_id or "")
        if not m:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM tickets WHERE id = ? AND visitor IN (?, ?)",
                (int(m[1]) - FIRST_NUMBER, visitor, SAMPLE),
            ).fetchone()
        return self._ticket(row) if row else None

    def record_gap(self, visitor: str, question: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO gaps VALUES (?, ?, 1, ?) ON CONFLICT (visitor, question) "
                "DO UPDATE SET asked = asked + 1, last_asked = excluded.last_asked",
                (visitor, question, self._now()),
            )

    def gaps(self, visitor: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM gaps WHERE visitor IN (?, ?) "
                "ORDER BY visitor = ?, asked DESC, last_asked DESC",
                (visitor, SAMPLE, SAMPLE),
            ).fetchall()
        return [
            {"question": r["question"], "asked": r["asked"], "sample": r["visitor"] == SAMPLE} for r in rows
        ]
