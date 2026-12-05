# LanceDB capabilities for the memory backend contract

Research for [issue #3](https://github.com/godgav/strix/issues/3), part of the wayfinder map
[#2](https://github.com/godgav/strix/issues/2). Scope: LanceDB Python 0.41.0 and 0.42.x
(0.42.1 is current on PyPI as of 2026-12-05).

## Answer

- All four operations map onto public LanceDB APIs. They behave the same in 0.41.0 (bundles Lance 14.0.2) and 0.42.1 (bundles Lance 15.0.0). The only exceptions are in [Gotchas](#gotchas).
- **`remember`**: `merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(arrow_table)`. Concurrent upserts of the *same new id* from one process silently create duplicate rows. Fix: declare `set_unenforced_primary_key("id")` and pass Arrow data with a non-null `id`. Also dedupe each batch yourself.
- **`recall`**: native BM25 index via `create_index(col, config=FTS())`. Tantivy is gone, and each FTS index covers one column. Hybrid: `search(query_type="hybrid").vector(v).text(q)`. Both take `.where(filter, prefilter=True)`. The prefilter runs before ranking on both legs, and RRF fuses only the filtered rows. Build filters with `lancedb.expr.col/lit`: an f-string filter was injectable across engagements in our test. Row isolation holds, but BM25 statistics are corpus-wide.
- **`replace_scan`**: one atomic `merge_insert(...).when_not_matched_by_source_delete(<engagement+scan predicate>)`. This is a single commit, which beats delete-then-add.
- **`purge`**: `delete(...)`, then `optimize(cleanup_older_than=timedelta(0), delete_unverified=True, compaction_options={"materialize_deletions_threshold": 0.0})`, with no other process touching the table. With default compaction options, every purged byte survived on disk in a reproducible case. That covered data files, FTS and scalar index files, and the delete predicate (holding the engagement name) in the manifest. A table per engagement plus `drop_table` removed everything with no caveats.
- **Concurrency**: optimistic concurrency control makes writes from several processes and from asyncio safe on a local filesystem. Exceptions: the duplicate-insert race above, and a `cleanup_older_than=0` prune, which broke a concurrent writer.
- **Metadata**: schema metadata set at `create_table` persists but can't be changed through lancedb. Per-field metadata (`update_field_metadata`) can.
- **Wheels**: manylinux_2_28 x86_64 and aarch64, macOS 11+ arm64, and win_amd64 only. There is no Intel-mac wheel, no musllinux, and no manylinux2014. 0.42 requires Python 3.11+.

## Method and versions

- Every claim cites the source that owns it. Sources are pinned to the release tags: lancedb [`v0.42.1`](https://github.com/lancedb/lancedb/tree/v0.42.1) (b21c885), lancedb [`v0.41.0`](https://github.com/lancedb/lancedb/tree/v0.41.0) (3936a8b), and Lance [`v15.0.0`](https://github.com/lance-format/lance/tree/v15.0.0), which is what lancedb 0.42.x pins ([Cargo.toml](https://github.com/lancedb/lancedb/blob/v0.42.1/Cargo.toml#L22), [commit fe059e7](https://github.com/lancedb/lancedb/commit/fe059e7a8dcffb31d31e96e0cc868501c9ab5a85)). lancedb 0.41.0 pins Lance `=14.0.2` ([Cargo.toml](https://github.com/lancedb/lancedb/blob/v0.41.0/Cargo.toml#L21)).
- The user docs are cited from their source in the lancedb repo (`docs/web/*.mdx`), which renders at docs.lancedb.com. The rendered sites (docs.lancedb.com, lancedb.com) and the GitHub release pages were blocked by this session's network policy, so release notes come from the git log between the tags.
- **[ran]** marks claims I confirmed by running code. I used a scratch venv per version (`lancedb==0.42.1` and `lancedb==0.41.0`, Python 3.12, pyarrow 26, Linux x86_64, local filesystem), outside the repo. The scripts aren't committed. Every [ran] result was identical on both versions unless noted.

## `remember`: upsert by deterministic id

```python
import pyarrow as pa

SCHEMA = pa.schema([pa.field("id", pa.string(), nullable=False), ...], metadata={...})
table.set_unenforced_primary_key("id")          # once, at table creation

batch = pa.Table.from_pylist(dedupe_by_id(records), schema=SCHEMA)
result = (
    table.merge_insert("id")
    .when_matched_update_all()
    .when_not_matched_insert_all()
    .execute(batch)
)  # MergeResult(version, num_updated_rows, num_inserted_rows, num_deleted_rows, num_attempts, num_rows)
```

Semantics:

- `merge_insert(on)` joins source to target on `on`. It splits rows into *matched*, *not matched* (source only) and *not matched by source* (target only), and one transaction can update, insert and delete. Updated rows are deleted and re-appended, so row order changes ([`Table.merge_insert` docstring](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L2566-L2628); [Merge insert docs](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/ingestion/merge-insert.mdx#L39-L57)).
- One call is one commit (version +1) **[ran]**. In Lance it is an `Update` transaction, "both a delete and an append" ([Lance transaction spec, Update](https://github.com/lance-format/lance/blob/v15.0.0/docs/src/format/table/transaction.md#L409-L443)).
- Updated text is searchable right away: the old row is deleted, and the new row is found by flat search until the index is optimized **[ran]**.

Caveats:

- **Duplicate ids within one source batch.** The docstring says multiple matches are "undefined" ([merge.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/merge.py#L43-L66)). In practice, two source rows for an *existing* id raise `Ambiguous merge inserts are prohibited`. Two source rows for a *new* id are **both inserted** with no error **[ran]**. The docs say to check for duplicate and null keys yourself, because "a primary-key declaration does not enforce uniqueness on ordinary writes" ([merge-insert.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/ingestion/merge-insert.mdx#L54-L57)).
- **Concurrent upserts of the same new id duplicate rows** unless an unenforced primary key is declared. 100 concurrent `AsyncTable.merge_insert` calls over 10 new ids produced 100 rows. Eight threads sharing a sync `Table` produced 34 duplicate rows (19 on 0.41.0). All reported success **[ran]**. With `set_unenforced_primary_key("id")`, the asyncio test produced exactly 10 rows, and the conflicts were retried (`num_attempts` 2–3) **[ran]**. Why: Lance attaches the inserted-keys filter used for conflict detection only when the `on` columns equal the declared unenforced primary key ([merge_insert.rs `primary_key_field_ids`](https://github.com/lance-format/lance/blob/v15.0.0/rust/lance/src/dataset/write/merge_insert.rs#L493-L507)). The primary-key setter is documented as "LanceDB does not check uniqueness on writes; the columns are recorded … so that features such as `merge_insert` can use them" ([`AsyncTable.set_unenforced_primary_key`](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L7495-L7518)).
- **With a primary key set, list-of-dict input fails.** The inferred schema marks `id` nullable, and Lance rejects it with `Primary key column and all its ancestors must not be nullable`. Pass a `pa.Table` or `RecordBatch` built with the non-null schema **[ran]**.
- Conflict retries are bounded: by default the retry loop is cancelled 30 s after the first attempt, so a timeout can surface as an error under contention ([`execute` docstring](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/merge.py#L158-L220)).

## `recall`: BM25 and hybrid with a prefilter

### Index creation

```python
from lancedb.index import FTS, Bitmap, BTree
table.create_index("search_text", config=FTS())        # BM25, native Lance FTS
table.create_index("engagement", config=Bitmap())      # optional: speeds up the prefilter
table.create_index("id", config=BTree())               # optional: speeds up merge_insert matching
```

- **Native only.** Tantivy FTS was removed in Python 0.32.0 ([commit c54888a](https://github.com/lancedb/lancedb/commit/c54888a83aa267fb722856d316e1b886d0f713b6)). `use_tantivy=True`, `ordering_field_names` and a non-default `writer_heap_size` raise `ValueError` in both 0.41 and 0.42 ([table.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L5626-L5640); [fts-index.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/indexing/fts-index.mdx#L55-L56)) **[ran]**.
- **One column per index.** "Native FTS indexes can only be created on a single field at a time. To search over multiple text fields, create a separate FTS index for each field" ([table.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L2389-L2392)). Passing a list raises **[ran]**. To search `title` and `text` you can:
  - (a) store one derived `search_text = title + "\n" + text` column with one index. This works on both versions and avoids ambiguous index selection.
  - (b) build two indexes and query with `MultiMatchQuery` (both versions), which scores per column and keeps the best.
  - (c) build two indexes and query with `CombinedFieldsQuery` (BM25F, **0.42+ only**, [commit 8917743](https://github.com/lancedb/lancedb/commit/891774343e203bb883983863fd0124eabac27590); [docs](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/search/full-text-search.mdx#L817-L859)). It raises `ImportError` on 0.41.0 **[ran]**.
  - With several FTS indexes, name the column (`fts_columns=`). Otherwise selection is implicit ([full-text-search.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/search/full-text-search.mdx#L179)).
- `create_fts_index(...)` still works but has been deprecated since 0.25.0 in favour of `create_index(col, config=FTS())` ([table.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L5584-L5623)). `AsyncTable` has only `create_index` ([fts-index.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/indexing/fts-index.mdx#L51-L53)).
- **An index is required.** An FTS query without one raises `Cannot perform full text search unless an INVERTED index has been created` **[ran]**. Create the index together with the table.
- **Incremental, not a rebuild.** Rows written after the index was built stay unindexed but are still searched by flat scan. `.fast_search()` skips them. `optimize()` folds them into the index without a full rebuild ([incremental-indexing.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/indexing/incremental-indexing.mdx#L22-L52); [full-text-search.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/search/full-text-search.mdx#L235-L262)). `index_stats("text_idx")` went from `num_unindexed_rows=1` to `0` after `optimize()`, and the new row was found before and after **[ran]**. In Lance the FTS update tokenizes only the new rows into new partitions and copies the old partitions unchanged ([inverted builder `update`](https://github.com/lance-format/lance/blob/v15.0.0/rust/lance-index/src/scalar/inverted/builder.rs#L299-L337)). `replace=True` forces a rebuild ([docstring](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L2393-L2396), which notes the replace is not atomic).

### Queries

```python
from lancedb.expr import col, lit
from lancedb.rerankers import RRFReranker

scope = (col("engagement") == lit(engagement)) & (col("kind") == lit(kind)) & (col("target") == lit(target))

# BM25
table.search(q, query_type="fts", fts_columns="search_text").where(scope, prefilter=True).limit(k).to_list()

# hybrid BM25 + vector, RRF
(table.search(query_type="hybrid", fts_columns="search_text")
      .vector(query_vec).text(q)
      .where(scope, prefilter=True)
      .rerank(RRFReranker())          # default when omitted
      .limit(k).to_list())
```

- **The prefilter runs before ranking.** `where(..., prefilter=True)` is the default, and filters "before vector search" ([query.py `where`](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/query.py#L1739-L1770)). "Prefiltering, the default, limits the rows eligible for retrieval before search chooses its candidates … On hybrid queries, the filter applies to both the vector and full-text searches" ([filtering.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/search/filtering.mdx#L47-L58); [hybrid-search.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/search/hybrid-search.mdx#L338-L343)). In code, the hybrid builder copies the same `where` into both legs ([query.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/query.py#L3991-L3993)). It runs the legs in a thread pool ([L3354-L3394](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/query.py#L3354-L3394)) and fuses client-side with `RRFReranker` by default ([L4026-L4027](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/query.py#L4026-L4027)). Fusion only sees rows that already passed the filter.
- **Test [ran].** Engagement B held 20 docs that outscore A's one doc for "injection". With `limit(1)`, the prefilter returned A's doc. The postfilter (`prefilter=False`) returned nothing. Hybrid with the prefilter returned only engagement-A rows.
- **RRF:** `score = Σ 1/(rank + K)` with ranks counted from 1 and `K=60` ([rrf.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/rerankers/rrf.py#L15-L73)). The 0.42 "one-based ranks" fix ([commit b49b603](https://github.com/lancedb/lancedb/commit/b49b603ebc2ea3cb45b5a32d875f7a4eb0f9d91d)) changed only the Rust reranker (Node/Rust SDKs). The Python sync and async hybrid paths both use the Python `RRFReranker` ([AsyncHybridQuery](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/query.py#L5715-L5735)).
- **Optional vectors work.** A nullable `fixed_size_list<float32, dim>` column is fine. Rows with a null vector are skipped by the vector leg but still found by the BM25 leg of a hybrid query **[ran]**. No vector index is needed at memory-store scale (flat kNN).
- **Use the `Expr` API for scope filters, not f-strings.** With engagement `eng-a' OR '1'='1`, the f-string filter `f"engagement = '{name}'"` returned rows from *both* engagements. `col("engagement") == lit(name)` returned none **[ran]**. `Expr` is accepted by `where`, `delete` and `when_not_matched_by_source_delete` in 0.41 and 0.42 ([expr.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/expr.py#L1-L18); [merge.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/merge.py#L76-L100)).
- **BM25 statistics are corpus-wide, not per engagement.** "BM25 scores depend on the indexed corpus and its term statistics" ([full-text-search.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/search/full-text-search.mdx#L181-L183)). The same engagement-A doc scored 0.907 alone and 0.0134 once 200 engagement-B docs containing the term were added **[ran, 0.42.1]**. Rows don't leak, but one engagement's data shifts another's scores and term weights. Don't threshold on absolute `_score`.
- Hybrid queries don't support `order_by` or `to_batches` ([query.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/query.py#L3254-L3275)). The vector you pass must come from the same model and dimension as the stored ones ([hybrid-search.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/search/hybrid-search.mdx#L254-L272)).

## `replace_scan`: delete one scan's records, insert new ones

```python
scan_scope = (col("engagement") == lit(engagement)) & (col("scan_id") == lit(scan_id))
(table.merge_insert("id")
      .when_matched_update_all()
      .when_not_matched_insert_all()
      .when_not_matched_by_source_delete(scan_scope)
      .execute(new_rows_for_this_scan))
```

- Lance documents this "Replace a Portion of Data" pattern as "similar to performing both a delete and an insert in a single transaction" ([Lance guide](https://github.com/lance-format/lance/blob/v15.0.0/docs/src/guide/read_and_write.md#L392-L427)). The condition limits which target-only rows are deleted ([merge.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/merge.py#L76-L100)). The LanceDB docs warn that the source must be the *complete* set for that scope ([merge-insert.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/ingestion/merge-insert.mdx#L158-L163)).
- **[ran]** One commit (version +1). It returned `num_updated_rows=1, num_inserted_rows=1, num_deleted_rows=2`. Other scans of the same engagement and the same `scan_id` in another engagement were untouched. The `Expr` condition worked too.
- `delete(scope)` followed by `add(rows)` also works, but it is two commits. A concurrent reader can see the scan empty in between, and a crash between the two loses the scan. Prefer the single merge.

## `purge`: delete an engagement and physically remove it

### What `delete`, `optimize` and cleanup actually do

- `delete` is a soft delete. Rows are marked in deletion vectors, or a fully deleted fragment is dropped from the manifest. Data files are not rewritten ([Lance guide](https://github.com/lance-format/lance/blob/v15.0.0/docs/src/guide/read_and_write.md#L185-L193)). LanceDB: "Deletion does not imply immediate physical erasure of every stored copy of the data" ([delete.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/ingestion/delete.mdx#L60-L72)).
- Embedded `optimize()` runs **compact → prune → index update**, in that order ([`Table::optimize_full`](https://github.com/lancedb/lancedb/blob/v0.42.1/rust/lancedb/src/table.rs#L2297-L2366)). Prune keeps the latest version and tagged versions and defaults to 7 days ([cleanup.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/maintenance/cleanup.mdx#L37-L75)). `cleanup_older_than=timedelta(0)` makes every older version eligible and emits a `UserWarning` ([table.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L238-L263)). `delete_unverified=True` also removes files from in-progress or failed transactions younger than 7 days. It is "only … when you can guarantee **no other process is writing to the table**" ([cleanup.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/maintenance/cleanup.mdx#L231-L251)).
- Compaction rewrites a fragment with deletions only if `deleted/physical > materialize_deletions_threshold` (**default 0.1**) ([planning.rs candidacy](https://github.com/lance-format/lance/blob/v15.0.0/rust/lance-table-runtime/src/optimize/planning.rs#L994-L998); [defaults](https://github.com/lance-format/lance/blob/v15.0.0/rust/lance-table-runtime/src/optimize/planning.rs#L360-L366); [lancedb `CompactionOptions`](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L363-L447)). Otherwise a small fragment is only a "compact with neighbours" candidate, and a lone one is a no-op ([`is_noop`](https://github.com/lance-format/lance/blob/v15.0.0/rust/lance-table-runtime/src/optimize/planning.rs#L2345-L2357)). A fragment that isn't rewritten keeps the purged rows' bytes. The current version still references that file, so no amount of cleanup can delete it.
- Indices: when compaction rewrites, the FTS index is remapped. Removed docs are dropped, along with tokens whose posting lists end up empty ([inverted `remap_with`](https://github.com/lance-format/lance/blob/v15.0.0/rust/lance-index/src/scalar/inverted/builder.rs#L1284-L1310)). Without a rewrite, the old index partitions are copied forward unchanged (see `update` above).
- The `Delete` transaction "stores the deletion condition" ([transaction spec](https://github.com/lance-format/lance/blob/v15.0.0/docs/src/format/table/transaction.md#L113-L117)). A predicate such as `engagement = 'acme'` is therefore written into `_transactions/*.txn` and the inline manifest section.

### Test (purged engagement = 5% of one 600-row fragment, FTS + BTree + Bitmap indices) **[ran]**

| `optimize(cleanup_older_than=timedelta(0), delete_unverified=True, ...)` | Purged bytes on disk afterwards | Pre-delete index dirs still present | Versions left |
|---|---|---|---|
| default `compaction_options` | **All survive**: data file (text, title, id, engagement), scalar index files, delete predicate in the `_versions` manifest and the `_transactions` file | 4 of 4 | 1 (the delete itself) |
| `compaction_options={"materialize_deletions_threshold": 0.0}` | **None** found by a byte grep of every file | 0 of 4 | 1 |

Variants with default options came out clean on 0.42.1: the engagement at 50% of each fragment, in its own fragments (whole-fragment delete), or next to a small neighbour fragment. So the default leaks only in the low-fraction, no-neighbour case, but that case is exactly what a mature single-fragment store looks like. The `index_stats` counts dropped to the live row count in both cases, so they can't be used to tell whether index files were cleaned. FTS tokens are not plain-text-grepable, so I checked index survival by comparing index directory UUIDs.

### Recommended purge sequence

```python
with exclusive_lock(memory_dir):                       # no other reader/writer, any process
    n = table.count_rows(eng_scope)                    # Expr filter
    if n:                                              # a no-op delete still commits the predicate
        table.delete(eng_scope)
        table.optimize(
            cleanup_older_than=timedelta(0),
            delete_unverified=True,
            compaction_options={"materialize_deletions_threshold": 0.0},
        )
        assert [v["version"] for v in table.list_versions()] == [table.version]
```

- Don't use `table.cleanup_old_versions(...)`. It has been deprecated since 0.21.0 and needs the optional `pylance` package: it raised `ImportError` in a plain `lancedb` install **[ran]** ([table.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L6338-L6366), [`to_lance`](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L4676-L4684)).
- Don't create tags on the memory table. Cleanup never removes tagged versions ([cleanup.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/maintenance/cleanup.mdx#L41-L75)).
- A no-op purge (an engagement with no rows) commits a version whose manifest and transaction file contain the predicate. Nothing later prunes it, so the engagement name stays on disk **[ran, 0.42.1]**. Count first, as above.
- **Alternative that removes all of these caveats:** one table per engagement, named by a hash of the engagement so the name doesn't leak into paths. `purge` becomes `db.drop_table(name)`. After `drop_table`, the table directory was gone and no file contained the engagement name **[ran]**. This also isolates BM25 statistics structurally and makes the engagement prefilter redundant, though `kind` and `target` still need it. The cost: `recall` must open the right table, and there is no cross-engagement search, which is out of scope anyway. Docs: "Table version history cannot undo `drop_table`" ([guarantees.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/basics/guarantees.mdx#L79-L80)).

## Concurrency

- **Model.** Lance uses MVCC with optimistic concurrency. Commits rely on atomic rename-if-not-exists or put-if-not-exists ([transaction spec](https://github.com/lance-format/lance/blob/v15.0.0/docs/src/format/table/transaction.md#L1-L23)). Conflicts are *rebasable* (retried automatically), *retryable* (the app must redo the operation) or *incompatible* ([conflict resolution](https://github.com/lance-format/lance/blob/v15.0.0/docs/src/format/table/transaction.md#L836-L870)). Update and Delete rebase against each other and are a retryable conflict with a concurrent Rewrite (compaction) on overlapping fragments ([Delete](https://github.com/lance-format/lance/blob/v15.0.0/docs/src/format/table/transaction.md#L128-L150), [Update](https://github.com/lance-format/lance/blob/v15.0.0/docs/src/format/table/transaction.md#L423-L443)). LanceDB: "Applications must handle failed writes … Do not rely on a particular ordering between independent writers" ([guarantees.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/basics/guarantees.mdx#L33-L44)).
- **Two processes [ran].** 2 × 60 `merge_insert` calls on the same table, with distinct and overlapping ids: 0 errors, correct counts, 3 automatic retries. A writer in one process racing a default `optimize()` loop in another: 0 errors on either side over 150 writes and 758 optimizes (0.42.1).
- **asyncio and threads in one process [ran].** 100 concurrent `AsyncTable.merge_insert` calls via `asyncio.gather` gave 0 errors. Eight threads sharing one sync `Table` also gave 0 errors. Correctness caveat: duplicates on same-new-key inserts unless a primary key is declared (see `remember`). The sync API runs every call on one background event-loop thread ([background_loop.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/background_loop.py#L11-L66)). Calling it directly inside a coroutine works but blocks the caller's loop. From asyncio code, use `lancedb.connect_async` / `AsyncTable`, or `asyncio.to_thread` (both [ran]).
- **Aggressive prune is not concurrency-safe [ran].** With one process looping `optimize(cleanup_older_than=0, delete_unverified=True)`, a writer/reader in another process failed **149 of 150** operations with `Not found: …/data/…` (150 of 150 on 0.41.0). The table stayed readable afterwards. This matches the docstring warning ([table.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L3369-L3391)). Run `purge` under a cross-process exclusive lock.
- **Visibility.** An embedded table handle doesn't see other handles' or processes' commits unless you set `read_consistency_interval` or call `checkout_latest()` ([consistency.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/tables/consistency.mdx#L25-L30)).

## Table-level metadata (embedding model and dimensions)

- **At creation:** `pa.schema([...], metadata={"strix.memory.embedding_model": ..., "strix.memory.embedding_dim": ...})`. This persisted through `add`, `merge_insert`, `delete`, `optimize`, `update_field_metadata` and a reopen **[ran]**. A 0.42 regression test confirms merge insert preserves target schema metadata ([commit f9389f1](https://github.com/lancedb/lancedb/commit/f9389f113ee7cd7d6f4109af8023eeb95d136c0a)). The vector dimension is also intrinsic to the `fixed_size_list` type.
- **Changing it later:** lancedb has no table-level schema-metadata setter. Only per-field `update_field_metadata({"path": "vector", "metadata": {...}})` exists. It merges keys, `None` deletes one, each call is one commit, and no data is rewritten ([table.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L4158-L4194); [management/table.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/management/table.mdx#L1435-L1446), which names "embedding model versions" as a use). It's present in 0.41.0 too **[ran]**. Table-level `replace_schema_metadata` / `update_schema_metadata` exist only on pylance's `LanceDataset` ([lance dataset.py](https://github.com/lance-format/lance/blob/v15.0.0/python/python/lance/dataset.py#L1266)), which is an extra dependency.
- **Suggestion:** put immutable facts (schema version) in schema metadata, and put the embedding model and dimension on the `vector` field's metadata. Switching models changes the dimension, which means a new column or table anyway.

## Platform wheels

From PyPI metadata ([lancedb JSON](https://pypi.org/pypi/lancedb/json); [0.42.1 files](https://pypi.org/project/lancedb/0.42.1/#files)), built by [pypi-publish.yml](https://github.com/lancedb/lancedb/blob/v0.42.1/.github/workflows/pypi-publish.yml#L36-L116):

| Version | Wheels (abi3) | sdist | `Requires-Python` |
|---|---|---|---|
| 0.41.0 | `cp310-abi3`: manylinux_2_28 x86_64, manylinux_2_28 aarch64, macosx_11_0_arm64, win_amd64 | yes | >=3.10 |
| 0.42.0 / 0.42.1 | `cp311-abi3`: same four platforms | yes | >=3.11 ([commit 52209f1](https://github.com/lancedb/lancedb/commit/52209f10c32b7343aa5704ce2c8296a17b813738)) |

- **None of these exist:** macOS x86_64 (the last one shipped in 0.25.3; dropped from 0.26.0), musllinux/Alpine, manylinux2014/glibc < 2.28 (dropped from 0.34.0), Windows arm64. On those platforms pip falls back to the sdist, which means a Rust source build. Gate the `memory` extra with markers. The docs also state "LanceDB doesn't publish a binary for Intel Macs" ([vscode.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/integrations/ai/vscode.mdx#L262)).
- `lancedb-compat` (same import name, which conflicts with `lancedb`) is a manylinux_2_28 x86_64 build for CPUs without AVX2 ([workflow](https://github.com/lancedb/lancedb/blob/v0.42.1/.github/workflows/pypi-publish.yml#L57-L70); [PyPI](https://pypi.org/pypi/lancedb-compat/json)).
- Strix requires Python >=3.12 (`pyproject.toml`), so 0.42's floor doesn't matter.

## Gotchas

1. **Default `optimize()` does not guarantee physical deletion.** Use `materialize_deletions_threshold=0.0` plus `cleanup_older_than=timedelta(0)` and `delete_unverified=True`, under an exclusive lock, or use table-per-engagement with `drop_table` (see `purge`).
2. **Duplicate rows from concurrent upserts** unless `set_unenforced_primary_key("id")` is set. Setting it then requires Arrow input with a non-null `id`. Also dedupe within each batch.
3. **f-string SQL filters are injectable.** Build every scope filter with `lancedb.expr.col/lit`, in one choke point.
4. **0.41 → 0.42 means Lance 14 → 15, and the built-in stop-word lists changed.** "Rebuild affected FTS indexes with the same configuration before serving queries with the updated SDK" ([fts-index.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/indexing/fts-index.mdx#L126-L128)). The default `remove_stop_words` is on for the `simple` tokenizer ([table.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py#L2441-L2445)). Either pin `custom_stop_words` (unaffected) or rebuild on upgrade (`replace=True`). Tables written by either version opened, searched and appended in the other **[ran]** (simple schema, no new features).
5. **0.42-only APIs:** `CombinedFieldsQuery`, the FTS `operator=` / `count_rows()` ([commit 1feec84](https://github.com/lancedb/lancedb/commit/1feec84d2bb8166919a9c52640a7ad64d6f6e0e2)), and `exist_ok=` on `create_fts_index`. 0.42 also has breaking changes in other areas (typed query errors, empty hybrid result columns; see `git log v0.41.0..v0.42.1`). Pin `lancedb>=0.41,<0.43` and test against both, or just `>=0.42,<0.43`.
6. **Every write is a commit.** A no-op `delete` still creates a version **[ran]**, and many small writes create many fragments. LanceDB logs a warning at 100 small fragments ([compaction.mdx](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/maintenance/compaction.mdx#L401-L414)). Run `optimize()` after harvest. Lance auto-cleanup is off by default ([write.rs test](https://github.com/lance-format/lance/blob/v15.0.0/rust/lance/src/dataset/write.rs#L530-L536)).
7. **FTS needs an index before the first query.** Create it at table creation. An empty table is fine, and later rows are flat-searched until `optimize()`.
8. **`index_stats` reflects live rows**, not what index files still hold on disk. Don't use it to verify a purge.
9. **BM25 scores are relative and corpus-wide.** Use ranks, not thresholds.

## Sources

Primary sources, pinned to tags:

- lancedb `v0.42.1` Python SDK: [table.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/table.py), [query.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/query.py), [merge.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/merge.py), [expr.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/expr.py), [rerankers/rrf.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/rerankers/rrf.py), [background_loop.py](https://github.com/lancedb/lancedb/blob/v0.42.1/python/python/lancedb/background_loop.py).
- lancedb `v0.42.1` Rust core: [table.rs `optimize_full`](https://github.com/lancedb/lancedb/blob/v0.42.1/rust/lancedb/src/table.rs#L2297-L2366), [table/optimize.rs](https://github.com/lancedb/lancedb/blob/v0.42.1/rust/lancedb/src/table/optimize.rs#L342-L386).
- lancedb `v0.41.0` for comparison: [table.py](https://github.com/lancedb/lancedb/blob/v0.41.0/python/python/lancedb/table.py), [Cargo.toml](https://github.com/lancedb/lancedb/blob/v0.41.0/Cargo.toml).
- LanceDB docs source (renders at docs.lancedb.com), at `v0.42.1`: [fts-index](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/indexing/fts-index.mdx), [incremental-indexing](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/indexing/incremental-indexing.mdx), [full-text-search](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/search/full-text-search.mdx), [hybrid-search](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/search/hybrid-search.mdx), [filtering](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/search/filtering.mdx), [merge-insert](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/ingestion/merge-insert.mdx), [delete](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/ingestion/delete.mdx), [cleanup](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/maintenance/cleanup.mdx), [compaction](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/maintenance/compaction.mdx), [guarantees](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/basics/guarantees.mdx), [consistency](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/tables/consistency.mdx), [management/table](https://github.com/lancedb/lancedb/blob/v0.42.1/docs/web/management/table.mdx).
- Lance `v15.0.0`: [transaction spec](https://github.com/lance-format/lance/blob/v15.0.0/docs/src/format/table/transaction.md), [read and write guide](https://github.com/lance-format/lance/blob/v15.0.0/docs/src/guide/read_and_write.md), [compaction planning.rs](https://github.com/lance-format/lance/blob/v15.0.0/rust/lance-table-runtime/src/optimize/planning.rs), [inverted index builder.rs](https://github.com/lance-format/lance/blob/v15.0.0/rust/lance-index/src/scalar/inverted/builder.rs), [merge_insert.rs](https://github.com/lance-format/lance/blob/v15.0.0/rust/lance/src/dataset/write/merge_insert.rs).
- Release history (git log `v0.41.0..v0.42.1`): [fe059e7](https://github.com/lancedb/lancedb/commit/fe059e7a8dcffb31d31e96e0cc868501c9ab5a85) Lance 15 pin, [52209f1](https://github.com/lancedb/lancedb/commit/52209f10c32b7343aa5704ce2c8296a17b813738) drop Python 3.10, [b49b603](https://github.com/lancedb/lancedb/commit/b49b603ebc2ea3cb45b5a32d875f7a4eb0f9d91d) RRF ranks, [8917743](https://github.com/lancedb/lancedb/commit/891774343e203bb883983863fd0124eabac27590) CombinedFieldsQuery, [1feec84](https://github.com/lancedb/lancedb/commit/1feec84d2bb8166919a9c52640a7ad64d6f6e0e2) FTS operators, [f9389f1](https://github.com/lancedb/lancedb/commit/f9389f113ee7cd7d6f4109af8023eeb95d136c0a) merge insert keeps schema metadata. Also [c54888a](https://github.com/lancedb/lancedb/commit/c54888a83aa267fb722856d316e1b886d0f713b6), Tantivy removal (Python 0.32.0).
- PyPI: [lancedb JSON API](https://pypi.org/pypi/lancedb/json), [lancedb 0.42.1 files](https://pypi.org/project/lancedb/0.42.1/#files), [lancedb 0.41.0 files](https://pypi.org/project/lancedb/0.41.0/#files), [lancedb-compat](https://pypi.org/pypi/lancedb-compat/json). The [publish workflow](https://github.com/lancedb/lancedb/blob/v0.42.1/.github/workflows/pypi-publish.yml) is on GitHub.
