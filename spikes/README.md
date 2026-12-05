# LanceDB operator archive spike

This throwaway probe for [the Wayfinder spike](https://github.com/godgav/strix/issues/8)
uses synthetic operator summaries only. It tests a shared LanceDB table with an
engagement filter on each read and mutation. A summary keeps its stable ID and
original run reference whether it has an operator-assigned asset ID or is
ungrouped.

From the repository root with Python 3.12:

```sh
uv run --no-project --python 3.12 --with lancedb==0.41.0 --with pyarrow==26.0.1 \
  python spikes/lancedb_archive.py
```

The probe makes a temporary database for each mode and removes it when finished.
It uses deterministic local vectors for hybrid search and calls no model API.

## Results

Both modes passed the following assertions on Linux x86_64 with LanceDB 0.41.0
and Python 3.12.14:

- Engagement filtering precedes ranking. Searches over shared keywords, a word
  unique to another engagement, and quote-containing inputs returned only rows
  in the selected engagement. Exact run and asset filters and ungrouped lookup
  also kept that scope.
- Saving the same summary twice kept one row. Replacing a run removed stale
  summaries in one new version and preserved a run with the same ID in another
  engagement. An empty replacement cleared the specified run.
- After purging one record in a database of roughly 10,000 rows, LanceDB rejected
  checkout of the version that could read it. Both surviving versions were
  created after deletion and contained zero rows from the purged engagement.
  The original data file and all four pre-purge index files were absent.
  Non-purged records remained searchable.

| Operator search | Median | p95 | Local database after purge |
|---|---:|---:|---:|
| BM25 | 3.44 ms | 3.90 ms | 1.60 MiB |
| Hybrid, 16-dimensional fake vectors | 7.99 ms | 10.72 ms | 2.21 MiB |

These are 35 warm queries per mode returning ten results for one asset. The
corpus has short synthetic text and 10,002 rows after purge. These measurements
do not estimate production ranking quality or the cost of real embeddings.

## Interface implications

- Start with BM25. Keep search mode as an adapter choice while the archive
  defines and owns engagement, run, and asset IDs.
- Keep run replacement atomic. The filtered merge uses one commit, including
  when its replacement batch is empty.
- Scope purge to exclusive access. This probe owns its table for the entire
  run. LanceDB warns that immediate cleanup can invalidate concurrent readers
  and writers. The checks cover local table versions and observed files.
  Forensic erasure, filesystem snapshots, and backups require separate treatment.
- Use a separate schema without a vector column in BM25 mode. Passing null
  vectors to the 0.41.0 merge was rejected. In that version, filtered row counts
  also require the expression serialised as SQL, while search accepts the
  structured expression.

Concurrent writers, a process crash during purge, and upgrades to 0.42 were
outside this run. The repository's dependency cooldown excluded 0.42.1 at the
time of the probe.
