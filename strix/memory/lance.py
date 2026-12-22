"""Embedded operator archive. Only the dedicated worker imports the optional database."""

import asyncio
import multiprocessing
import os
import stat
import tempfile
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, fields
from importlib import import_module
from pathlib import Path
from typing import Any


if os.name == "posix":
    import fcntl

from .backend import (
    ApprovedSummary,
    EngagementId,
    MemoryRecord,
    RecallFilter,
    RecallHit,
    validate_keyword_search,
    validate_save,
)


def _configure_worker_env(root: Path) -> None:
    # Lance creates files on native threads. A worker-local mask covers even transient
    # files without changing permissions for unrelated writes in the scan process.
    os.umask(0o077)
    os.environ["TMPDIR"] = os.environ["TMP"] = os.environ["TEMP"] = str(root)
    tempfile.tempdir = str(root)


def _check_root(root: Path) -> None:
    if os.name != "posix":
        raise PermissionError("The local archive requires POSIX owner-only permissions")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Archive root must be a private directory owned by this user")


def _create_table(db: Any) -> Any:
    pa = import_module("pyarrow")
    schema = pa.schema(
        [
            pa.field("record_id", pa.string(), nullable=False),
            pa.field("summary_key", pa.string(), nullable=False),
            pa.field("engagement_id", pa.string(), nullable=False),
            pa.field("asset_id", pa.string(), nullable=False),
            pa.field("run_id", pa.string(), nullable=False),
            pa.field("summary", pa.string(), nullable=False),
            pa.field("status", pa.string(), nullable=False),
            pa.field("follow_up", pa.string(), nullable=False),
            pa.field("archived_at", pa.timestamp("us", tz="UTC"), nullable=False),
            pa.field("redaction_version", pa.string(), nullable=False),
            pa.field("search_text", pa.string(), nullable=False),
            pa.field(
                "vector",
                pa.struct(
                    [
                        pa.field("model_id", pa.string(), nullable=False),
                        pa.field("dimensions", pa.int32(), nullable=False),
                        pa.field("values", pa.list_(pa.float64()), nullable=False),
                    ]
                ),
            ),
        ]
    )
    return db.create_table("summaries", schema=schema)


def _save(root: Path, record: MemoryRecord) -> None:
    # Serialize the first-date lookup and merge across independently opened archives.
    _check_root(root)
    with (root / ".write.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        db = import_module("lancedb").connect(root)
        table = (
            db.open_table("summaries")
            if "summaries" in db.list_tables().tables
            else _create_table(db)
        )
        # Also cover a previous process exiting between creation and key declaration.
        if table.count_rows() == 0:
            table.set_unenforced_primary_key("record_id")
        _upsert(table, record)


def _ensure_keyword_index(table: Any) -> None:
    # Lance includes unindexed fragments in BM25. Refresh when they reach half
    # the corpus so new saves don't eventually turn every search into a full scan.
    stats = table.index_stats("keyword")
    if stats is None or stats.num_unindexed_rows >= stats.num_indexed_rows:
        fts = import_module("lancedb.index").FTS(stem=False, remove_stop_words=False)
        table.create_index("search_text", config=fts, name="keyword", replace=True)


def _upsert(table: Any, record: MemoryRecord) -> None:
    expr = import_module("lancedb.expr")
    predicate = (expr.col("engagement_id") == expr.lit(record.summary.engagement_id)) & (
        expr.col("record_id") == expr.lit(record.record_id)
    )
    existing = table.search().where(predicate).select(["archived_at"]).limit(1).to_list()
    row = {
        **asdict(record.summary),
        # Empty IDs are invalid, so this is an unambiguous typed equality filter.
        "asset_id": record.summary.asset_id or "",
        "archived_at": existing[0]["archived_at"] if existing else record.summary.archived_at,
        "record_id": record.record_id,
        "summary_key": record.summary_key,
        "search_text": record.summary.search_text,
        "vector": asdict(record.vector) if record.vector else None,
    }
    data = import_module("pyarrow").Table.from_pylist([row], schema=table.schema)
    table.merge_insert("record_id").when_matched_update_all().when_not_matched_insert_all().execute(
        data
    )
    _ensure_keyword_index(table)


def _search(
    root: Path, engagement: EngagementId, filters: RecallFilter, limit: int
) -> list[RecallHit]:
    _check_root(root)
    with (root / ".write.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        db = import_module("lancedb").connect(root)
        if "summaries" not in db.list_tables().tables:
            return []
        table = db.open_table("summaries")
        if filters.text and table.index_stats("keyword") is None:
            if table.count_rows() == 0:
                return []
            fcntl.flock(lock, fcntl.LOCK_UN)
            fcntl.flock(lock, fcntl.LOCK_EX)
            table = db.open_table("summaries")
            if table.index_stats("keyword") is None:
                if table.count_rows() == 0:
                    return []
                _ensure_keyword_index(table)
                table = db.open_table("summaries")
            fcntl.flock(lock, fcntl.LOCK_SH)
        expr = import_module("lancedb.expr")
        predicate = expr.col("engagement_id") == expr.lit(engagement)
        for name in ("run_id", "record_id", "asset_id"):
            value = getattr(filters, name)
            if value is not None:
                predicate &= expr.col(name) == expr.lit(value)
        if filters.ungrouped:
            predicate &= expr.col("asset_id") == expr.lit("")
        query = table.search()
        if filters.text:
            match = import_module("lancedb.query").MatchQuery(filters.text, "search_text")
            query = table.search(match, query_type="fts")
        rows = query.where(predicate, prefilter=True).limit(limit).to_list()
    for row in rows:
        row["asset_id"] = row["asset_id"] or None
    return [
        RecallHit(
            row["record_id"],
            ApprovedSummary(**{f.name: row[f.name] for f in fields(ApprovedSummary)}),
            row.get("_score"),
        )
        for row in rows
    ]


class LanceDBBackend:
    """Local POSIX archive. Supply a private directory on an encrypted volume.

    The first valid operation starts a worker. Always await close() when finished.
    """

    def __init__(self, root: Path) -> None:
        self._root = root.absolute()
        self._worker = ProcessPoolExecutor(
            max_workers=1,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_configure_worker_env,
            initargs=(self._root,),
        )

    async def save(self, engagement: EngagementId, record: MemoryRecord) -> None:
        """Persist or update an approved record in the local LanceDB archive."""
        validate_save(engagement, record)
        await asyncio.get_running_loop().run_in_executor(self._worker, _save, self._root, record)

    async def search(
        self, engagement: EngagementId, filters: RecallFilter, *, limit: int
    ) -> list[RecallHit]:
        """Search archived records in engagement using LanceDB filters and BM25 FTS."""
        validate_keyword_search(engagement, filters, limit)
        return await asyncio.get_running_loop().run_in_executor(
            self._worker, _search, self._root, engagement, filters, limit
        )

    async def close(self) -> None:
        """Shut down the background worker process and release archive handles."""
        await asyncio.to_thread(self._worker.shutdown)
