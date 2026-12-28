"""Private request accounting and bounded alert baselines shared across processes."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import stat

from .transport import ServiceError


DEFAULT_CALLER_LIMIT = 30
DEFAULT_ACCOUNT_LIMIT = 100
RETENTION_DAYS = 90


class LocalState:
    def __init__(self, directory: Path, caller_limit=DEFAULT_CALLER_LIMIT,
                 account_limit=DEFAULT_ACCOUNT_LIMIT):
        self.directory = directory
        self.caller_limit = caller_limit
        self.account_limit = account_limit

    @contextmanager
    def transaction(self):
        path = self.directory / "state.sqlite3"
        try:
            self.directory.mkdir(mode=0o700, exist_ok=True)
            info = self.directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ServiceError("local_state_unavailable")
            fd = os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                    raise ServiceError("local_state_unavailable")
            finally:
                os.close(fd)
            with closing(sqlite3.connect(path, timeout=5)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS requests (
                        id INTEGER PRIMARY KEY, time TEXT NOT NULL, caller TEXT NOT NULL,
                        operation TEXT NOT NULL, outcome TEXT NOT NULL
                    )
                """)
                db.execute("CREATE INDEX IF NOT EXISTS requests_time ON requests(time)")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS alert_baselines (
                        vehicle_key TEXT PRIMARY KEY, fetched_at TEXT NOT NULL,
                        truncated INTEGER NOT NULL, keys TEXT NOT NULL
                    )
                """)
                yield db
        except (OSError, sqlite3.Error, json.JSONDecodeError):
            raise ServiceError("local_state_unavailable") from None

    def reserve(self, caller: str, operation: str) -> int:
        with self.transaction() as db:
            now = datetime.now(timezone.utc)
            day = now.date().isoformat()
            db.execute("DELETE FROM requests WHERE time < ?",
                       ((now.date() - timedelta(days=RETENTION_DAYS)).isoformat(),))
            total, mine = db.execute(
                "SELECT count(*), count(CASE WHEN caller = ? THEN 1 END) FROM requests WHERE time >= ?",
                (caller, day),
            ).fetchone()
            if total >= self.account_limit:
                raise ServiceError("account_request_limit")
            if mine >= self.caller_limit:
                raise ServiceError("caller_request_limit")
            return db.execute(
                "INSERT INTO requests(time, caller, operation, outcome) VALUES (?, ?, ?, 'reserved')",
                (now.isoformat(), caller, operation),
            ).lastrowid

    def finish(self, request_id: int, outcome: str):
        with self.transaction() as db:
            db.execute("UPDATE requests SET outcome = ? WHERE id = ?", (outcome, request_id))

    def usage(self) -> dict:
        with self.transaction() as db:
            now = datetime.now(timezone.utc)
            rows = db.execute("""
                SELECT caller, operation, outcome, count(*)
                FROM requests WHERE time >= ? GROUP BY caller, operation, outcome
                ORDER BY caller, operation, outcome
            """, (now.date().isoformat(),)).fetchall()
        return {
            "utc_day": now.date().isoformat(),
            "resets_at": (now.date() + timedelta(days=1)).isoformat() + "T00:00:00Z",
            "account_limit": self.account_limit,
            "caller_limit": self.caller_limit,
            "request_attempts": sum(row[3] for row in rows),
            "breakdown": [
                dict(caller=caller, operation=operation, outcome=outcome, request_attempts=count)
                for caller, operation, outcome, count in rows
            ],
        }

    def compare_alerts(self, vehicle_key: str, fetched_at: str, truncated: bool, alerts: list) -> dict:
        identifiable = [((row["name"], row["time"]), row) for row in alerts
                        if row.get("name") and row.get("time")]
        keys = {key for key, _ in identifiable}
        comparison = {
            "baseline_fetched_at": None,
            "baseline_truncated": None,
            "newly_observed": None,
            "unidentifiable_count": len(alerts) - len(identifiable),
        }
        with self.transaction() as db:
            baseline = db.execute(
                "SELECT fetched_at, truncated, keys FROM alert_baselines WHERE vehicle_key = ?",
                (vehicle_key,),
            ).fetchone()
            if baseline:
                previous_time, previous_truncated, previous_keys = baseline
                comparison.update(baseline_fetched_at=previous_time,
                                  baseline_truncated=bool(previous_truncated))
                if previous_time >= fetched_at:
                    return {**comparison, "status": "superseded"}
                unseen = keys - {tuple(key) for key in json.loads(previous_keys)}
                comparison["newly_observed"] = []
                for key, row in identifiable:
                    if key in unseen:
                        comparison["newly_observed"].append(row)
                        unseen.remove(key)
            db.execute(
                "INSERT OR REPLACE INTO alert_baselines VALUES (?, ?, ?, ?)",
                (vehicle_key, fetched_at, truncated, json.dumps(sorted(keys))),
            )
        return {**comparison, "status": "compared" if baseline else "baseline_created"}
