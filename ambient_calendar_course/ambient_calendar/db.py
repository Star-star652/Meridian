"""SQLite durable state, with short atomic transactions and no external I/O inside them."""
from contextlib import contextmanager
from pathlib import Path
import json
import sqlite3
import threading


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.depth = 0
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY, data TEXT NOT NULL, version INTEGER NOT NULL,
                status TEXT NOT NULL, sync_status TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS history (
                id TEXT PRIMARY KEY, item_id TEXT NOT NULL, action TEXT NOT NULL,
                summary TEXT NOT NULL, before_json TEXT, after_json TEXT NOT NULL,
                created_at TEXT NOT NULL, undone INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS transcripts (
                id TEXT PRIMARY KEY, text TEXT NOT NULL, mode TEXT NOT NULL,
                recorded_at TEXT NOT NULL, status TEXT NOT NULL, result TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '', idempotency_key TEXT UNIQUE NOT NULL,
                run_id TEXT, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS requests (
                key TEXT PRIMARY KEY, request_hash TEXT NOT NULL, response_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS weekly_series (
                id TEXT PRIMARY KEY, definition_hash TEXT UNIQUE NOT NULL,
                definition_json TEXT NOT NULL, created_at TEXT NOT NULL,
                last_error TEXT NOT NULL DEFAULT '', ended_from_week INTEGER);
            CREATE TABLE IF NOT EXISTS series_requests (
                key TEXT PRIMARY KEY, request_hash TEXT NOT NULL,
                series_id TEXT NOT NULL REFERENCES weekly_series(id));
            CREATE TABLE IF NOT EXISTS browser_audio_requests (
                request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, mode TEXT NOT NULL,
                recorded_at TEXT NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS reminders (
                id TEXT PRIMARY KEY, item_id TEXT NOT NULL, generation INTEGER NOT NULL,
                due_at TEXT NOT NULL, status TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS reminders_due ON reminders(status, due_at);
            CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY, reminder_id TEXT UNIQUE NOT NULL, item_id TEXT NOT NULL,
                title TEXT NOT NULL, message TEXT NOT NULL, due_at TEXT NOT NULL,
                created_at TEXT NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS retired_events (
                key TEXT PRIMARY KEY, item_id TEXT NOT NULL, data TEXT NOT NULL,
                error TEXT NOT NULL DEFAULT '', retry_at TEXT NOT NULL);
        """)
        if "ended_from_week" not in {row["name"] for row in self.all("PRAGMA table_info(weekly_series)")}:
            self.conn.execute("ALTER TABLE weekly_series ADD COLUMN ended_from_week INTEGER")

        fields = {row[1] for row in self.conn.execute("PRAGMA table_info(transcripts)")}
        for field in ("started_at", "finished_at", "related_transcript_id", "relation"):
            if field not in fields:
                self.conn.execute(f"ALTER TABLE transcripts ADD COLUMN {field} TEXT")
        if "retry_count" not in fields:
            self.conn.execute("ALTER TABLE transcripts ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0")
        if "action" not in {row[1] for row in self.conn.execute("PRAGMA table_info(requests)")}:
            self.conn.execute("ALTER TABLE requests ADD COLUMN action TEXT")
        self.conn.execute("CREATE INDEX IF NOT EXISTS history_item_version ON history(item_id,json_extract(after_json,'$.version'))")
        self.conn.execute("CREATE INDEX IF NOT EXISTS transcripts_recorded ON transcripts(mode,recorded_at)")

    @contextmanager
    def transaction(self):
        with self.lock:
            depth = self.depth
            name = f"nested_{depth}"
            self.conn.execute("BEGIN IMMEDIATE" if depth == 0 else f"SAVEPOINT {name}")
            self.depth += 1
            try:
                yield self
            except BaseException:
                self.conn.execute("ROLLBACK" if depth == 0 else f"ROLLBACK TO {name}")
                if depth:
                    self.conn.execute(f"RELEASE {name}")
                raise
            else:
                self.conn.execute("COMMIT" if depth == 0 else f"RELEASE {name}")
            finally:
                self.depth -= 1

    def execute(self, sql, values=()):
        with self.lock:
            return self.conn.execute(sql, values)

    def one(self, sql, values=()):
        with self.lock:
            row = self.conn.execute(sql, values).fetchone()
            return dict(row) if row else None

    def all(self, sql, values=()):
        with self.lock:
            return [dict(row) for row in self.conn.execute(sql, values).fetchall()]

    def item(self, item_id):
        row = self.one("SELECT data FROM items WHERE id=?", (item_id,))
        return json.loads(row["data"]) if row else None

    def items(self):
        return [json.loads(r["data"]) for r in self.all("SELECT data FROM items ORDER BY updated_at DESC, id DESC")]

    def save_item(self, item):
        self.execute("""INSERT INTO items(id,data,version,status,sync_status,updated_at) VALUES(?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET data=excluded.data,version=excluded.version,
            status=excluded.status,sync_status=excluded.sync_status,updated_at=excluded.updated_at""",
            (item["id"], encode(item), item["version"], item["status"], item["sync_status"], item["updated_at"]))

    def close(self):
        with self.lock:
            self.conn.close()
