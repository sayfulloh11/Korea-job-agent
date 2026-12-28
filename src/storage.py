"""Seen-IDs store (git-friendly JSON) + SQLite history for deduplication."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .models import JobPosting

logger = logging.getLogger("korea_job_agent.storage")


class SeenStore:
    """Tracks which postings were already published.

    * ``data/seen_ids.json`` – small, tracked in git, capped at ``limit`` ids
      (oldest ids are dropped).  This is what the GitHub Actions workflow
      commits back so the next daily run never re-posts the same job.
    * ``data/jobs.db`` – optional SQLite history for local analytics/debugging
      (not tracked in git).
    """

    def __init__(
        self,
        seen_ids_path: str = "data/seen_ids.json",
        db_path: str = "data/jobs.db",
        limit: int = 2000,
        record_history: bool = True,
    ):
        self.seen_ids_path = Path(seen_ids_path)
        self.db_path = Path(db_path)
        self.limit = max(1, int(limit))
        self.record_history = record_history
        self._ids: list[str] = []
        self._id_set: set[str] = set()
        self._conn: sqlite3.Connection | None = None
        self._load_ids()
        if self.record_history:
            self._init_db()

    # ------------------------------------------------------------- JSON store
    def _load_ids(self) -> None:
        if not self.seen_ids_path.exists():
            return
        try:
            raw = json.loads(self.seen_ids_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not read %s (%s); starting with empty seen store", self.seen_ids_path, exc)
            return
        if isinstance(raw, dict):
            ids = raw.get("ids", [])
        elif isinstance(raw, list):
            ids = raw
        else:
            ids = []
        for item in ids:
            key = str(item).strip()
            if key and key not in self._id_set:
                self._ids.append(key)
                self._id_set.add(key)
        if len(self._ids) > self.limit:
            self._ids = self._ids[-self.limit :]
            self._id_set = set(self._ids)

    def save_ids(self) -> None:
        """Atomically persist the id list (kept as last ``limit`` ids)."""
        self._ids = self._ids[-self.limit :]
        self._id_set = set(self._ids)
        self.seen_ids_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "count": len(self._ids),
            "ids": self._ids,
        }
        fd, tmp_path = tempfile.mkstemp(
            dir=str(self.seen_ids_path.parent), prefix=".seen_ids.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=1)
                fh.write("\n")
            os.replace(tmp_path, self.seen_ids_path)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def is_seen(self, key: str) -> bool:
        return key in self._id_set

    def filter_new(self, postings: Iterable[JobPosting]) -> tuple[list[JobPosting], int]:
        """Split postings into (unseen, number_of_seen_skipped)."""
        fresh: list[JobPosting] = []
        skipped = 0
        batch_keys: set[str] = set()
        for posting in postings:
            uid = posting.uid()
            if uid in self._id_set or uid in batch_keys:
                skipped += 1
                continue
            batch_keys.add(uid)
            fresh.append(posting)
        return fresh, skipped

    def add_many(self, postings_or_keys: Iterable[JobPosting | str]) -> int:
        """Mark postings/keys as seen.  Call :meth:`save_ids` to persist."""
        added = 0
        for item in postings_or_keys:
            key = item.uid() if isinstance(item, JobPosting) else str(item)
            if key and key not in self._id_set:
                self._ids.append(key)
                self._id_set.add(key)
                added += 1
        if len(self._ids) > self.limit:
            self._ids = self._ids[-self.limit :]
            self._id_set = set(self._ids)
        return added

    @property
    def count(self) -> int:
        return len(self._ids)

    def all_ids(self) -> list[str]:
        return list(self._ids)

    # -------------------------------------------------------- SQLite history
    def _init_db(self) -> None:
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.db_path))
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    uid TEXT PRIMARY KEY,
                    source TEXT,
                    category TEXT,
                    title TEXT,
                    title_en TEXT,
                    company TEXT,
                    region TEXT,
                    url TEXT,
                    score INTEGER,
                    posted_date TEXT,
                    deadline TEXT,
                    first_seen TEXT,
                    payload TEXT
                )
                """
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            logger.warning("SQLite history disabled (%s)", exc)
            self._conn = None

    def record_jobs(self, postings: Iterable[JobPosting]) -> int:
        """Insert published postings into the local SQLite history."""
        if self._conn is None:
            return 0
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        rows = 0
        for posting in postings:
            try:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO jobs
                    (uid, source, category, title, title_en, company, region, url,
                     score, posted_date, deadline, first_seen, payload)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        posting.uid(),
                        posting.source,
                        posting.category,
                        posting.title,
                        posting.title_en,
                        posting.company,
                        posting.region,
                        posting.url,
                        int(posting.score),
                        posting.posted_date,
                        posting.deadline,
                        now,
                        json.dumps(posting.to_dict(), ensure_ascii=False),
                    ),
                )
                rows += 1
            except sqlite3.Error as exc:
                logger.warning("Could not record job %s: %s", posting.uid(), exc)
        if self._conn is not None:
            self._conn.commit()
        return rows

    def history_count(self) -> int:
        if self._conn is None:
            return 0
        try:
            cur = self._conn.execute("SELECT COUNT(*) FROM jobs")
            return int(cur.fetchone()[0])
        except sqlite3.Error:
            return 0

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None
