"""Run both adapters with uv run --with lancedb==0.42.1 pytest tests/test_memory_backend.py."""

import asyncio
import os
import stat
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from strix.memory import (
    ApprovedSummary,
    InMemoryBackend,
    LanceDBBackend,
    MemoryBackend,
    MemoryRecord,
    MemoryVector,
    RecallFilter,
)
from strix.memory.lance import _create_table


def approved_record() -> MemoryRecord:
    return MemoryRecord(
        summary=ApprovedSummary(
            engagement_id="alpha",
            asset_id=None,
            run_id="run-1",
            summary="Reviewed certificate inventory",
            status="completed",
            follow_up="Schedule renewal",
            archived_at=datetime(2026, 12, 1, tzinfo=UTC),
            redaction_version="v1",
        )
    )


async def test_reopen_archive(tmp_path: Path) -> None:
    pytest.importorskip("lancedb")
    root = tmp_path / "memory"
    record = approved_record()
    writer = LanceDBBackend(root)
    try:
        await writer.save("alpha", record)
    finally:
        await writer.close()

    reader = LanceDBBackend(root)
    try:
        [hit] = await reader.search("alpha", RecallFilter(text="renewal"), limit=1)
        assert hit.summary == record.summary
        assert hit.record_id == record.record_id
        assert hit.score is not None
    finally:
        await reader.close()


@pytest.fixture(params=["memory", "lance"])
async def backend(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[MemoryBackend]:
    archive: MemoryBackend
    if request.param == "lance":
        pytest.importorskip("lancedb")
        archive = LanceDBBackend(tmp_path / "memory")
    else:
        archive = InMemoryBackend()
    try:
        yield archive
    finally:
        await archive.close()


async def test_scoped_bm25_search(backend: MemoryBackend) -> None:
    record = approved_record()
    other = replace(
        record,
        summary=replace(
            record.summary, engagement_id="alpha' OR '1'='1", summary="certificate " * 10
        ),
    )
    for item in (other, record):
        await backend.save(item.summary.engagement_id, item)
    assert other.record_id != record.record_id
    assert await backend.search("alpha", RecallFilter(record_id=other.record_id), limit=1) == []
    for item in (record, other):
        scope = item.summary.engagement_id
        for term in ("CERTIFICATE", "renewal"):
            [hit] = await backend.search(scope, RecallFilter(text=term), limit=10)
            assert hit.record_id == item.record_id
            assert hit.summary == item.summary
            assert hit.score is not None
        assert await backend.search(scope, RecallFilter(text="missing"), limit=10) == []

    # Same run ID, summary key, non-null asset ID and terms in both engagements.
    shared_asset = "host' OR '1'='1"
    grouped = {
        item.summary.engagement_id: replace(
            item, summary=replace(item.summary, asset_id=shared_asset), summary_key="grouped"
        )
        for item in (record, other)
    }
    for item in grouped.values():
        await backend.save(item.summary.engagement_id, item)
    for item in (record, other):
        scope = item.summary.engagement_id
        pair = grouped[scope]
        assert pair.record_id not in {record.record_id, other.record_id}
        for filters, expected in (
            (RecallFilter(), (item, pair)),
            (RecallFilter(text="certificate"), (item, pair)),
            (RecallFilter(run_id="run-1"), (item, pair)),
            (RecallFilter(ungrouped=True), (item,)),
            (RecallFilter(asset_id=shared_asset), (pair,)),
        ):
            hits = await backend.search(scope, filters, limit=10)
            assert {(hit.record_id, hit.summary) for hit in hits} == {
                (r.record_id, r.summary) for r in expected
            }
            assert all(hit.summary.engagement_id == scope for hit in hits)


async def test_invalid_scope_rejected_before_access(backend: MemoryBackend, tmp_path: Path) -> None:
    record = approved_record()
    for scope in (None, "", "   ", " alpha", "a\x00b"):
        with pytest.raises(ValueError):
            await backend.save(scope, record)
        with pytest.raises(ValueError):
            await backend.search(scope, RecallFilter(), limit=1)
    with pytest.raises(ValueError):
        await backend.save("beta", record)
    assert not (tmp_path / "memory").exists()


def test_invalid_identity() -> None:
    record = approved_record()
    for value in (None, "", "   "):
        with pytest.raises(ValueError):
            replace(record, summary_key=value)
        with pytest.raises(ValueError):
            replace(record.summary, run_id=value)
        with pytest.raises(ValueError):
            replace(record.summary, engagement_id=value)
    with pytest.raises(ValueError):
        replace(record.summary, asset_id="")


async def test_filters_apply_before_ranking_and_limit(backend: MemoryBackend) -> None:
    first = approved_record()
    asset = "asset' OR '1'='1"
    run = "run' OR '1'='1"
    selected = replace(first, summary=replace(first.summary, run_id=run, asset_id=asset))
    stronger = replace(first, summary=replace(first.summary, summary="inventory " * 12))
    for item in (stronger, selected):
        await backend.save("alpha", item)
    for text in (None, "inventory"):
        for filters, expected in (
            (RecallFilter(text=text, asset_id=asset), selected),
            (RecallFilter(text=text, run_id=run), selected),
            (RecallFilter(text=text, ungrouped=True), stronger),
            (RecallFilter(text=text, record_id=selected.record_id), selected),
        ):
            [hit] = await backend.search("alpha", filters, limit=1)
            assert hit.summary == expected.summary
            assert hit.record_id == expected.record_id
        for filters in (
            RecallFilter(text=text, record_id="' OR '1'='1"),
            RecallFilter(text=text, run_id=run, ungrouped=True),
        ):
            assert await backend.search("alpha", filters, limit=5) == []
        assert len(await backend.search("alpha", RecallFilter(text=text), limit=1)) == 1
        assert len(await backend.search("alpha", RecallFilter(text=text), limit=5)) == 2

    with pytest.raises(ValueError):
        RecallFilter(asset_id=asset, ungrouped=True)
    for limit in (0, -1):
        with pytest.raises(ValueError):
            await backend.search("alpha", RecallFilter(), limit=limit)


async def test_edit_preserves_identity_first_archive_time_and_siblings(
    backend: MemoryBackend,
) -> None:
    first = approved_record()
    sibling = approved_record()
    assert sibling.record_id != first.record_id
    await backend.save("alpha", first)
    await backend.save("alpha", sibling)
    edited = MemoryRecord(
        summary=replace(
            first.summary,
            summary="Revised",
            asset_id="host",
            archived_at=datetime(2026, 12, 12, tzinfo=UTC),
        ),
        summary_key=first.summary_key,
    )
    assert edited.record_id == first.record_id
    await backend.save("alpha", edited)
    await backend.save("alpha", edited)
    hits = await backend.search("alpha", RecallFilter(), limit=10)
    assert len(hits) == 2
    assert {hit.record_id: hit.summary for hit in hits} == {
        first.record_id: replace(edited.summary, archived_at=first.summary.archived_at),
        sibling.record_id: sibling.summary,
    }
    [hit] = await backend.search("alpha", RecallFilter(text="certificate"), limit=10)
    assert hit.record_id == sibling.record_id


async def test_concurrent_retries(backend: MemoryBackend) -> None:
    records = [approved_record() for _ in range(3)]
    await asyncio.gather(*(backend.save("alpha", r) for r in records * 4))
    hits = await backend.search("alpha", RecallFilter(text="renewal"), limit=20)
    assert sorted(hit.record_id for hit in hits) == sorted(r.record_id for r in records)


async def test_concurrent_writers_open_the_same_new_archive(tmp_path: Path) -> None:
    pytest.importorskip("lancedb")
    root = tmp_path / "memory"
    writers = [LanceDBBackend(root) for _ in range(2)]
    record = approved_record()
    try:
        await asyncio.gather(*(writer.save("alpha", record) for writer in writers))
        [hit] = await writers[0].search("alpha", RecallFilter(), limit=10)
        assert hit.record_id == record.record_id
    finally:
        await asyncio.gather(*(writer.close() for writer in writers))


async def test_empty_archive_and_close(backend: MemoryBackend) -> None:
    assert await backend.search("alpha", RecallFilter(text="empty"), limit=1) == []
    await backend.close()
    with pytest.raises(RuntimeError):
        await backend.search("alpha", RecallFilter(), limit=1)
    with pytest.raises(RuntimeError):
        await backend.save("alpha", approved_record())


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits")
async def test_owner_only_archive(tmp_path: Path) -> None:
    pytest.importorskip("lancedb")
    root = tmp_path / "memory"
    writer = LanceDBBackend(root)
    try:
        await writer.save("alpha", approved_record())
        await writer.save("alpha", approved_record())
        assert any(p.is_file() for p in root.rglob("*"))
        for path in (root, *root.rglob("*")):
            assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    finally:
        await writer.close()


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits")
async def test_refuse_unprotected_archive(tmp_path: Path) -> None:
    pytest.importorskip("lancedb")
    root = tmp_path / "memory"
    root.mkdir()
    root.chmod(0o755)
    writer = LanceDBBackend(root)
    try:
        with pytest.raises(PermissionError):
            await writer.save("alpha", approved_record())
        with pytest.raises(PermissionError):
            await writer.search("alpha", RecallFilter(), limit=1)
        assert not list(root.iterdir())
    finally:
        await writer.close()


async def test_optional_vectors_stay_out_of_approved_text(backend: MemoryBackend) -> None:
    vector = MemoryVector(model_id="synthetic", dimensions=2, values=(0.1, 0.2))
    original = approved_record()
    record = replace(original, vector=vector)
    assert record.record_id == original.record_id
    await backend.save("alpha", record)
    [hit] = await backend.search("alpha", RecallFilter(text="renewal"), limit=1)
    assert hit.summary == original.summary
    assert await backend.search("alpha", RecallFilter(text="synthetic"), limit=1) == []
    with pytest.raises(ValueError):
        replace(vector, dimensions=3)
    with pytest.raises(NotImplementedError):
        await backend.search("alpha", RecallFilter(vector=vector), limit=1)


def test_approved_fields_are_bounded_and_completed() -> None:
    summary = approved_record().summary
    replace(summary, summary="a" * 2000, follow_up="b" * 1000)
    with pytest.raises(ValueError):
        replace(summary, summary="a" * 2001)
    with pytest.raises(ValueError):
        replace(summary, follow_up="b" * 1001)
    with pytest.raises(ValueError):
        replace(summary, status="running")
    with pytest.raises(ValueError):
        replace(summary, archived_at=summary.archived_at.replace(tzinfo=None))


async def test_bm25_ranks_repeated_terms_and_accepts_literal_quotes(backend: MemoryBackend) -> None:
    base = approved_record()
    weak = replace(base, summary=replace(base.summary, summary="team's plan for review"))
    strong = replace(
        approved_record(), summary=replace(base.summary, summary="team's review review review")
    )
    for record in (weak, strong):
        await backend.save("alpha", record)
    hits = await backend.search("alpha", RecallFilter(text="review"), limit=2)
    assert [hit.record_id for hit in hits] == [strong.record_id, weak.record_id]
    hits = await backend.search("alpha", RecallFilter(text="team's"), limit=10)
    assert {hit.record_id for hit in hits} == {weak.record_id, strong.record_id}


def test_identity_distinguishes_tuple_boundaries() -> None:
    base = approved_record()
    a = replace(base, summary=replace(base.summary, run_id="a:b"), summary_key="c")
    b = replace(base, summary=replace(base.summary, run_id="a"), summary_key="b:c")
    assert a.record_id != b.record_id


async def test_rejects_unapproved_record_and_invalid_filter_before_access(
    backend: MemoryBackend, tmp_path: Path
) -> None:
    draft = SimpleNamespace(
        summary=SimpleNamespace(engagement_id="alpha"),
        record_id="fake-id",
    )
    bad_filter = SimpleNamespace(vector=None)
    with pytest.raises(TypeError):
        await backend.save("alpha", draft)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        await backend.search("alpha", bad_filter, limit=1)  # type: ignore[arg-type]
    assert not (tmp_path / "memory").exists()


def test_memory_record_requires_approved_summary() -> None:
    draft = SimpleNamespace(engagement_id="alpha", run_id="run-1")
    with pytest.raises(TypeError):
        MemoryRecord(summary=draft)  # type: ignore[arg-type]


async def test_lance_search_empty_table_without_keyword_index(tmp_path: Path) -> None:
    lancedb = pytest.importorskip("lancedb")
    root = tmp_path / "memory"
    root.mkdir(mode=0o700)
    db = lancedb.connect(root)
    table = _create_table(db)
    assert table.count_rows() == 0
    assert table.index_stats("keyword") is None

    reader = LanceDBBackend(root)
    try:
        assert await reader.search("alpha", RecallFilter(text="renewal"), limit=1) == []
    finally:
        await reader.close()


async def test_lance_search_recovers_missing_keyword_index(tmp_path: Path) -> None:
    lancedb = pytest.importorskip("lancedb")
    root = tmp_path / "memory"
    record = approved_record()
    writer = LanceDBBackend(root)
    try:
        await writer.save("alpha", record)
    finally:
        await writer.close()

    table = lancedb.connect(root).open_table("summaries")
    table.drop_index("keyword")
    assert table.index_stats("keyword") is None

    reader = LanceDBBackend(root)
    try:
        [hit] = await reader.search("alpha", RecallFilter(text="renewal"), limit=1)
        assert hit.record_id == record.record_id
        assert hit.summary == record.summary
        assert hit.score is not None
    finally:
        await reader.close()


async def test_lance_concurrent_first_save_and_keyword_search(tmp_path: Path) -> None:
    pytest.importorskip("lancedb")
    root = tmp_path / "memory"
    record = approved_record()
    writer = LanceDBBackend(root)
    reader = LanceDBBackend(root)
    try:
        results = await asyncio.gather(
            writer.save("alpha", record),
            *(reader.search("alpha", RecallFilter(text="renewal"), limit=5) for _ in range(4)),
        )
        for hits in results[1:]:
            assert hits == [] or [hit.record_id for hit in hits] == [record.record_id]
        [hit] = await reader.search("alpha", RecallFilter(text="renewal"), limit=1)
        assert hit.record_id == record.record_id
        assert hit.summary == record.summary
    finally:
        await asyncio.gather(writer.close(), reader.close())
