"""Disposable LanceDB archive probe. Run with lancedb==0.41.0."""  # noqa: INP001

import hashlib
import json
import math
import tempfile
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from statistics import median
from time import perf_counter

import lancedb
import pyarrow as pa
from lancedb.expr import col, lit
from lancedb.index import FTS
from lancedb.rerankers import RRFReranker


DIMENSIONS = 16
SCHEMA = pa.schema(
    [
        pa.field("id", pa.string(), nullable=False),
        pa.field("engagement", pa.string(), nullable=False),
        pa.field("run_id", pa.string(), nullable=False),
        pa.field("asset_id", pa.string()),
        pa.field("summary", pa.string(), nullable=False),
    ]
)


@dataclass(frozen=True)
class Summary:
    engagement: str
    run_id: str
    summary_id: str
    asset_id: str | None
    text: str

    def row(self, hybrid: bool) -> dict:
        identity = json.dumps([self.engagement, self.run_id, self.summary_id])
        row = {
            "id": hashlib.sha256(identity.encode()).hexdigest(),
            "engagement": self.engagement,
            "run_id": self.run_id,
            "asset_id": self.asset_id,
            "summary": self.text,
        }
        if hybrid:
            row["vector"] = fake_vector(self.text)
        return row


def fake_vector(text: str) -> list[float]:
    """Local deterministic token buckets for exercising hybrid search plumbing."""
    buckets = [0.0] * DIMENSIONS
    for token in text.casefold().split():
        buckets[hashlib.sha256(token.encode()).digest()[0] % DIMENSIONS] += 1
    norm = math.hypot(*buckets) or 1.0
    return [bucket / norm for bucket in buckets]


class Archive:
    """Prototype owned by one operator process, using already reviewed summaries."""

    def __init__(self, path: Path, *, hybrid: bool):
        self.path = path
        self.hybrid = hybrid
        self.db = lancedb.connect(str(path))
        self.schema = (
            SCHEMA.append(pa.field("vector", pa.list_(pa.float32(), DIMENSIONS), nullable=False))
            if hybrid
            else SCHEMA
        )
        self.table = self.db.create_table("archive", schema=self.schema)

    def _batch(self, summaries: list[Summary]) -> pa.Table:
        rows = [summary.row(self.hybrid) for summary in summaries]
        if len({row["id"] for row in rows}) != len(rows):
            raise ValueError("duplicate summary ID in batch")
        return pa.Table.from_pylist(rows, schema=self.schema)

    def save(self, summaries: list[Summary]) -> None:
        if summaries:
            (
                self.table.merge_insert("id")
                .when_matched_update_all()
                .when_not_matched_insert_all()
                .execute(self._batch(summaries))
            )

    def replace_run(self, engagement: str, run_id: str, summaries: list[Summary]) -> None:
        if any((row.engagement, row.run_id) != (engagement, run_id) for row in summaries):
            raise ValueError("replacement summaries must belong to the requested run")
        scope = (col("engagement") == lit(engagement)) & (col("run_id") == lit(run_id))
        (
            self.table.merge_insert("id")
            .when_matched_update_all()
            .when_not_matched_insert_all()
            .when_not_matched_by_source_delete(scope)
            .execute(self._batch(summaries))
        )

    def find(
        self,
        engagement: str,
        *,
        text: str = "",
        run_id: str | None = None,
        asset_id: str | None = None,
        ungrouped: bool = False,
        limit: int = 20,
    ) -> list[dict]:
        scope = col("engagement") == lit(engagement)
        if run_id is not None:
            scope &= col("run_id") == lit(run_id)
        if asset_id is not None:
            scope &= col("asset_id") == lit(asset_id)
        if not text:
            query = self.table.search()
        elif self.hybrid:
            query = (
                self.table.search(query_type="hybrid")
                .vector(fake_vector(text))
                .text(text)
                .rerank(RRFReranker())
            )
        else:
            query = self.table.search(text, query_type="fts")
        query = query.where(scope, prefilter=True)
        if ungrouped:
            query = query.where("asset_id IS NULL", prefilter=True)
        return query.limit(limit).to_list()

    def purge(self, engagement: str) -> None:
        self.table.delete(col("engagement") == lit(engagement))
        self.table.optimize(
            cleanup_older_than=timedelta(0),
            delete_unverified=True,
            compaction_options={"materialize_deletions_threshold": 0.0},
        )


def check_purge(
    archive: Archive,
    keep: str,
    remove: str,
    quoted: str,
    initial_data: set[Path],
) -> dict:
    old_version = archive.table.version
    historical = archive.db.open_table("archive")
    historical.checkout(old_version)
    assert historical.count_rows((col("engagement") == lit(remove)).to_sql()) == 1
    del historical
    data_dir = archive.path / "archive.lance" / "data"
    index_dir = archive.path / "archive.lance" / "_indices"
    old_index = {file for file in index_dir.rglob("*") if file.is_file()}
    assert old_index, "expected on-disk FTS index files to compare"
    archive.purge(remove)
    current = archive.db.open_table("archive")
    assert current.count_rows((col("engagement") == lit(remove)).to_sql()) == 0
    assert current.count_rows((col("engagement") == lit(keep)).to_sql()) == 10_001
    assert current.count_rows((col("engagement") == lit(quoted)).to_sql()) == 1
    remaining_versions = {version["version"] for version in current.list_versions()}
    assert min(remaining_versions) > old_version, (remaining_versions, old_version)
    for version in remaining_versions:
        snapshot = archive.db.open_table("archive")
        snapshot.checkout(version)
        assert snapshot.count_rows((col("engagement") == lit(remove)).to_sql()) == 0
    try:
        current.checkout(old_version)
    except (ValueError, RuntimeError):
        pass
    else:
        raise AssertionError("pre-purge version still accessible")
    retained_files = initial_data.intersection(data_dir.rglob("*.lance"))
    assert not retained_files, (remaining_versions, old_version, sorted(retained_files))
    assert not any(file.is_file() for file in old_index), "old index files still present"
    assert archive.find(remove, text="zirconium") == []
    assert len(archive.find(keep, text="audit followup", asset_id="asset-1", limit=10)) == 10
    return {
        "records_after_purge": current.count_rows(),
        "versions_after_purge": sorted(remaining_versions),
        "pre_purge_index_files_removed": len(old_index),
    }


def run_probe(path: Path, *, hybrid: bool) -> dict:
    archive = Archive(path, hybrid=hybrid)
    keep = "audit-one"
    remove = "audit-two"
    quoted = "audit-one' OR TRUE --"
    asset = "asset' OR TRUE --"
    rows = [
        Summary(keep, f"run-{i}", "review", f"asset-{i % 80}", f"Audit archive followup item {i}.")
        for i in range(10_000)
    ]
    reviewed = Summary(keep, "run-pair", "one", asset, "Audit archive evergreen record.")
    stale = Summary(keep, "run-pair", "two", None, "Audit archive stale record.")
    unaffected = Summary(keep, "run-other", "one", None, "Audit archive other record.")
    foreign = Summary(remove, "run-pair", "one", asset, "Audit archive zirconium record.")
    literal = Summary(quoted, "run-pair", "one", asset, "Audit archive literal scope.")
    archive.save([*rows, reviewed, stale, unaffected, foreign, literal])
    initial_data = set((path / "archive.lance" / "data").glob("*.lance"))
    assert len(initial_data) == 1, "expected one initial data file containing the purge record"
    archive.table.create_index("summary", config=FTS())
    assert archive.find(remove, text="zirconium")[0]["summary"] == foreign.text

    archive.save([reviewed])
    assert len(archive.find(keep, run_id="run-pair")) == 2, "repeat save duplicated a row"
    replacement = Summary(keep, "run-pair", "one", asset, "Audit archive renewed record.")
    previous_version = archive.table.version
    archive.replace_run(keep, "run-pair", [replacement])
    assert archive.table.version == previous_version + 1, "replace must commit in one version"
    assert [row["summary"] for row in archive.find(keep, run_id="run-pair")] == [replacement.text]
    assert archive.find(remove, run_id="run-pair")[0]["summary"] == foreign.text
    assert archive.find(keep, ungrouped=True)[0]["summary"] == unaffected.text
    assert archive.find("missing-engagement", ungrouped=True) == []
    archive.replace_run(keep, "run-other", [])
    assert archive.find(keep, run_id="run-other") == []

    for query in ("audit archive", "zirconium", "' OR TRUE --"):
        results = archive.find(keep, text=query)
        assert all(row["engagement"] == keep for row in results)
    assert [row["engagement"] for row in archive.find(quoted, text="literal", asset_id=asset)] == [
        quoted
    ]
    assert [row["summary"] for row in archive.find(keep, text="renewed", asset_id=asset)] == [
        replacement.text
    ]
    assert archive.find(keep, text="audit", run_id="run-pair' OR TRUE --") == []

    for _ in range(3):
        archive.find(keep, text="audit followup", asset_id="asset-1", limit=10)
    samples = []
    for _ in range(35):
        start = perf_counter()
        results = archive.find(keep, text="audit followup", asset_id="asset-1", limit=10)
        samples.append((perf_counter() - start) * 1000)
        assert len(results) == 10 and all(row["asset_id"] == "asset-1" for row in results)

    return {
        "mode": "hybrid (fake vectors)" if hybrid else "BM25",
        **check_purge(archive, keep, remove, quoted, initial_data),
        "query_median_ms": round(median(samples), 2),
        "query_p95_ms": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1], 2),
        "post_purge_mib": round(
            sum(file.stat().st_size for file in path.rglob("*") if file.is_file()) / 2**20, 2
        ),
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="strix-archive-spike-") as directory:
        for hybrid_mode, name in [(False, "bm25"), (True, "hybrid")]:
            print(  # noqa: T201 - print the measurements from the standalone probe
                json.dumps(run_probe(Path(directory) / name, hybrid=hybrid_mode)), flush=True
            )
