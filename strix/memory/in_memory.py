"""Small reference backend with SQLite's built-in BM25 scorer."""

import re
import sqlite3
from contextlib import closing
from dataclasses import replace

from .backend import (
    EngagementId,
    MemoryRecord,
    RecallFilter,
    RecallHit,
    validate_save,
    validate_search,
)


class InMemoryBackend:
    def __init__(self) -> None:
        self._records: dict[str, MemoryRecord] = {}
        self._closed = False

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("Archive is closed")

    async def save(self, engagement: EngagementId, record: MemoryRecord) -> None:
        self._ensure_open()
        validate_save(engagement, record)
        previous = self._records.get(record.record_id)
        if previous:
            summary = replace(record.summary, archived_at=previous.summary.archived_at)
            record = replace(record, summary=summary)
        self._records[record.record_id] = record

    async def search(
        self, engagement: EngagementId, filters: RecallFilter, *, limit: int
    ) -> list[RecallHit]:
        self._ensure_open()
        validate_search(engagement, filters, limit)
        eligible = [
            record
            for record in self._records.values()
            if record.summary.engagement_id == engagement
            and (filters.run_id is None or record.summary.run_id == filters.run_id)
            and (filters.record_id is None or record.record_id == filters.record_id)
            and (filters.asset_id is None or record.summary.asset_id == filters.asset_id)
            and (not filters.ungrouped or record.summary.asset_id is None)
        ]
        if not filters.text:
            return [RecallHit(r.record_id, r.summary) for r in eligible[:limit]]

        # Only filtered rows contribute to ranking. Treat the input as literal terms,
        # never as a SQLite query language expression.
        terms = re.findall(r"[^\W_]+", filters.text)
        if not terms:
            return []
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("PRAGMA temp_store = MEMORY")
            db.execute("CREATE VIRTUAL TABLE docs USING fts5(content)")
            db.executemany(
                "INSERT INTO docs(rowid, content) VALUES (?, ?)",
                ((i, record.summary.search_text) for i, record in enumerate(eligible)),
            )
            matches = db.execute(
                "SELECT rowid, -rank FROM docs WHERE docs MATCH ? ORDER BY rank LIMIT ?",
                (" OR ".join(f'"{term}"' for term in terms), limit),
            )
            return [
                RecallHit(eligible[int(i)].record_id, eligible[int(i)].summary, score)
                for i, score in matches
            ]

    async def close(self) -> None:
        self._closed = True
        self._records.clear()
