import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StoreDB:
    def __init__(self, db_path: str = "agent_state.db") -> None:
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    request TEXT NOT NULL,
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    report_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS proposals (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    args_json TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    reasoning TEXT NOT NULL,
                    policy_decision TEXT NOT NULL,
                    review_status TEXT NOT NULL DEFAULT 'pending',
                    reviewer_comment TEXT,
                    execution_status TEXT NOT NULL DEFAULT 'pending',
                    readback_json TEXT
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    latency_ms INTEGER DEFAULT 0,
                    tokens_in INTEGER DEFAULT 0,
                    tokens_out INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                """
            )

    def append_event(
        self,
        run_id: str,
        event_type: str,
        payload: dict,
        latency_ms: int = 0,
        tokens_in: int = 0,
        tokens_out: int = 0,
    ) -> None:
        with self._connect() as conn:
            row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM events WHERE run_id = ?", (run_id,)).fetchone()
            next_seq = int(row["m"]) + 1
            conn.execute(
                """
                INSERT INTO events (run_id, seq, event_type, payload_json, latency_ms, tokens_in, tokens_out, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, next_seq, event_type, json.dumps(payload), latency_ms, tokens_in, tokens_out, utc_now()),
            )
