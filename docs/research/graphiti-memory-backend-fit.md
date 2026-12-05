# Would a Graphiti adapter fit the `MemoryBackend` interface?

Research for [#4](https://github.com/godgav/strix/issues/4), part of the map [#2](https://github.com/godgav/strix/issues/2).

- **Checked:** 2026-12-05, against **graphiti-core 0.32.1**, the latest release on [PyPI][pypi] (uploaded 2026-11-24, tag `v0.32.1`, commit `b22ae9e`). Source links point at that tag. Where `main` (commit `736cc2a`, 2026-12-01) differs in a way that matters, the text says so.
- **Sources:** primary only. These are the getzep/graphiti source, README, SECURITY.md, design specs and commit history, plus PyPI metadata. The hosted docs at `help.getzep.com` didn't resolve from this session (the session's network policy blocks the host). So the in-repo README, docstrings and specs stand in for them. GitHub release pages for these tags have no notes beyond the tag, so the commit log is the release record.
- **Not run:** nothing needed an LLM key or a database server. Claims about behavior come from reading the code at the cited lines.

## Answer

Not unchanged, but close. Every change below is one a LanceDB adapter can also implement, so the seam stays real.

- Every method has a Graphiti implementation, **if the adapter skips Graphiti's episode pipeline** and writes Strix's typed records as entity nodes (plus optional fact edges) with ids the caller chooses. `add_episode` always runs LLM extraction, JSON episodes included ([source][node-ops-json]), and can't create an episode under a new caller id ([source][add-episode-uuid]). Graphiti gives "the same trust to all episodes in a `group_id`" ([SECURITY.md][security]).
- Structured data can go in with **no LLM calls**: `graphiti.nodes.entity.save_bulk` and `graphiti.edges.entity.save_bulk` write nodes and edges directly ([nodes][ns-nodes], [edges][ns-edges]). `add_triplet` is the low-cost middle ground: no LLM call when the nodes resolve by id and no similar edge exists, otherwise one small-model call ([source][add-triplet], [edge path][edge-nocand]).
- `group_id` is a **hard prefilter** on Neo4j and FalkorDB when the caller passes it: it sits inside the full-text query and the Cypher `WHERE` ([source][fulltext-query], [source][node-similarity]), and FalkorDB keeps each group in its own graph ([source][falkor-clone]). `None`, `[]` and `['']` silently mean "all groups" ([source][search-core]), and Graphiti leaves tenant isolation to the application ([README][readme-servers]).
- The interface needs seven changes: one validated engagement per call; async methods; caller-owned deterministic ids with upsert semantics; `observed_at` and a cross-scan `key` on records; `recall` returning scored hits, with `limit` as a ceiling and an optional query vector; `replace_scan` redefined as a non-atomic, idempotent re-harvest; and `stats(engagement)`.
- **Kuzu is gone:** deprecated in 0.29.2 (June 2026) and removed in 0.32.0 (November 2026) ([deprecation][c-kuzu-deprecate], [removal][c-kuzu-remove]). The embedded options today are FalkorDB Lite and the new Relate driver ([README][readme-install]).

## Background: Strix records are not Graphiti episodes

Graphiti's unit of ingestion is an *episode*: raw content (`message`, `text` or `json`) that an LLM turns into entity nodes and fact edges ([`EpisodeType`][episode-type], [`add_episode` steps][add-episode-steps]). Strix's `MemoryRecord` is already at the extracted level: a typed finding, coverage entry, threat model, note or lesson. So a record maps better to an **entity node** (or a fact edge) than to an episode. Graphiti offers three write paths:

| Path | API | LLM calls | Ids the caller chooses | Notes |
|---|---|---|---|---|
| Episode | `add_episode`, `add_episode_bulk` | Several per episode: entity extraction, node dedupe, edge extraction, dedupe and contradiction, timestamps, summaries ([steps][add-episode-steps], [bulk docstring][add-episode-bulk-doc]) | No. `uuid=` loads an **existing** episode to reprocess it ([source][add-episode-uuid]); derived nodes are created without one, so they get a random `uuid4` ([node default][node-uuid], [extraction][node-create]) | JSON episodes use the `extract_nodes.extract_json` prompt, so they are still LLM-extracted ([source][node-ops-json]) |
| Triplet | `add_triplet(source, edge, target)` | **0** when both nodes resolve by uuid and the edge is a verbatim duplicate, or has no similar edge and already has `valid_at` ([edge fast path][edge-decide], [no-candidate path][edge-nocand], [timestamp skip][edge-ts]). Otherwise 1 small-model dedupe/contradiction call, plus a node-dedupe call for new nodes that have look-alike candidates ([node resolution][node-resolve]). `add_triplet` also runs a group-wide hybrid search for invalidation candidates ([source][add-triplet]), so in a populated graph expect the one call | Yes, but an existing edge uuid with different endpoints is re-keyed to a fresh `uuid4` ([source][add-triplet]) | Always embeds missing vectors ([bulk save][bulk-embed]). It writes through the instance driver, not a per-group clone ([source][add-triplet]) |
| Direct | `graphiti.nodes.entity.save` / `save_bulk`, `graphiti.edges.entity.save` / `save_bulk`, `graphiti.nodes.episode.save` | **0** | Yes. Saves `MERGE` on `uuid` ([queries][node-save-queries]) | `save` calls the embedder and `save_bulk` doesn't ([nodes][ns-nodes], [edges][ns-edges]). No dedupe and no automatic invalidation |

The direct path is the fit for Strix: deterministic, free of LLM cost, and the caller controls ids. It uses Graphiti as a typed, temporal graph store with full-text and vector search, not as an extractor.

## Method-by-method mapping

| Method | Graphiti API | Fit | Notes |
|---|---|---|---|
| `remember(records)` | `graphiti.nodes.entity.save_bulk` (one `EntityNode` per record, label = kind). Optionally `graphiti.edges.entity.save_bulk` for `(target)-[OBSERVED]->(record)` facts with `valid_at` = scan time ([`EntityEdge` temporal fields][entity-edge]) | **Needs change** | Ids must be caller-owned and deterministic: `MERGE` matches on `uuid` alone, not `(uuid, group_id)` ([queries][node-save-queries]), so the id must embed the engagement. Records carry no time, but Graphiti's temporal fields need one. A mixed-engagement batch has to be split, because FalkorDB stores each group in its own graph ([clone][falkor-clone]) and the namespace API is bound to the instance driver ([source][namespaces-bind]). It must be async ([`add_episode`][add-episode], [`close`][close]: the whole API is `async def`) |
| `recall(query, filter, limit)` | `search_(query, config=<BM25-only NodeSearchConfig>, group_ids=[g], search_filter=SearchFilters(node_labels=[...]))`, mapping `EntityNode.attributes` back to a record ([`search_`][search-underscore], [attributes round-trip][entity-record]) | **Clean, with caveats** | `engagement` maps to `group_ids` as a hard prefilter (see below). `kinds` maps to `node_labels`: exact for cosine, but on Neo4j BM25 it filters only the index's top `2×limit` ([fulltext query][node-fulltext], [2×limit][search-2x]). `targets` and `exclude_scan_id` can't be pushed down, because `SearchFilters.property_filters` is declared but never read ([filters][search-filters]), so the adapter over-fetches and post-filters. `search()` returns edges only ([source][search]). The default `search_` recipe reranks with a cross-encoder that makes one chat-completion call per candidate ([default][search-underscore], [reranker][reranker]), so the adapter must pass its own config. A BM25-only config never calls the embedder ([source][search-core]) |
| `replace_scan(engagement, scan_id, records)` | `EntityNode.get_by_attribute_values(driver, group_id, {"scan_id": s}, labels, limit)`, then `graphiti.nodes.entity.delete_by_uuids` ([lookup][get-by-attr], [delete][delete-by-uuids]). With episodes: `remove_episode` per episode | **Needs change** | Graphiti has no delete-by-property API. `remove_episode` makes LLM calls to rebuild the summaries of surviving nodes ([source][remove-episode-llm]). FalkorDB has no transactions: the base driver's wrapper "execute[s] immediately" ([source][driver-tx]), so delete-then-write can't be atomic. Graphiti's model is append plus invalidate, so replacing a rescan's history would erase the regression signal Graphiti is wanted for |
| `purge(engagement)` | `clear_data(driver, [group_id])`, which deletes `Entity`, `Episodic`, `Community` and `Saga` nodes in the group ([source][clear-data]). On FalkorDB, run it on the group's graph | **Clean** | Footguns: `clear_data(driver, None)` runs `MATCH (n) DETACH DELETE n` on the whole database ([source][clear-data]). `Node.delete_by_group_id` skips `Saga` nodes ([source][delete-by-group]) |
| `stats()` | None. Count nodes by label within the group with `driver.execute_query`. On FalkorDB, one graph per engagement ([clone][falkor-clone]) | **Needs change** | A global `stats()` has to enumerate graphs on FalkorDB and scan across groups on Neo4j. Scope it to one engagement and return a typed result |
| `close()` | `await graphiti.close()`, which closes the concurrent-ingestion state store and the driver ([source][close]) | **Clean if async** | — |

### Record and filter mapping

| `MemoryRecord` field | Graphiti representation | Notes |
|---|---|---|
| `engagement` | `group_id` | Must match `^[a-zA-Z0-9_-]+$`; the empty string also passes validation, and it is Neo4j's default group ([`validate_group_id`][helpers-group]). On FalkorDB it is also the graph name, and the default group is `'_'` ([driver][falkor-driver], [`get_default_group_id`][helpers-default]) |
| `kind` | Node label, e.g. `StrixFinding` | Labels must match `^[A-Za-z_][A-Za-z0-9_]*$` ([pattern][helpers-label-pattern], [validator][helpers-labels]). Pushed down with `SearchFilters.node_labels` |
| `title` | `EntityNode.name` | Indexed for BM25 ([index][fulltext-indices]). It is also the **only** text the built-in embedder embeds ([source][entity-node]) |
| `text` | `EntityNode.summary` | Indexed for BM25 only ([index][fulltext-indices]) |
| `target`, `scan_id`, `tags` | Node properties (`EntityNode.attributes`) | Each attribute is written as its own property ([source][entity-save]). Lookup by value works through `get_by_attribute_values` ([source][get-by-attr]); there is no search filter |
| `attributes` | One JSON-string property | Graphiti copies attribute keys onto the node as-is. It **silently drops** keys that collide with built-in fields ([source][entity-save]), and custom types may not reuse those names ([source][entity-types-validate]) |
| *(missing)* id | `uuid` | See change 3 |
| *(missing)* time | `created_at`, edge `valid_at` / `invalid_at` / `expired_at` | See change 4 |

| Filter | Pushdown in Graphiti |
|---|---|
| `engagement` (required) | Yes. A hard prefilter (next section) |
| `kinds` | Yes, as `node_labels`. Exact for cosine. A post-filter over the top `2×limit` for Neo4j BM25 |
| `targets` | No. Post-filter |
| `exclude_scan_id` | No. Post-filter |

## The three specific questions

### Can Graphiti ingest structured data without LLM extraction?

**Yes, by skipping episodes.** JSON episodes are not that path: `EpisodeType.json` only switches the extraction prompt to `extract_nodes.extract_json` ([source][node-ops-json]). The `fact_triple` episode type has no handling of its own in 0.32.1 ([enum][episode-type]); extraction falls back to the text prompt ([source][node-ops-json]). The LLM-free and low-LLM options are:

- **Direct node and edge writes.** `graphiti.nodes.entity.save_bulk` and `graphiti.edges.entity.save_bulk` take caller-built `EntityNode` and `EntityEdge` objects (uuid, labels, attributes, `valid_at` and `invalid_at` included). They write without an LLM and without the embedder ([nodes][ns-nodes], [edges][ns-edges]). `save` (not bulk) embeds the node name or edge fact first. It's not verified here whether the Neo4j and FalkorDB save queries accept a node with no embedding when embeddings are off; the spike should check.
- **`add_triplet`.** It resolves nodes by uuid first, then by identity properties and similarity, and calls the LLM only for nodes left unresolved that have candidates ([source][node-resolve]). For the edge it has a verbatim fast path ([source][edge-decide]). It makes no call when nothing similar exists, no custom edge model applies and `valid_at` is set ([source][edge-nocand], [timestamp skip][edge-ts]). Otherwise it makes one small-model call. It always embeds vectors that are missing ([source][bulk-embed]), and it doesn't link an episode through `MENTIONS`: it saves no episodic nodes or edges ([source][add-triplet]).
- **GLiNER2 (experimental)** moves entity extraction to a local model, but edges and dedupe still use the LLM ([example README][gliner2]). It doesn't help here.

### Is `group_id` filtering a hard prefilter?

**Yes, on Neo4j and FalkorDB, when a group is passed.**

- **Full-text, Neo4j.** The group is a clause inside the Lucene query (`group_id:"g" AND (...)`) against an index that covers `group_id` ([query builder][fulltext-query], [index definitions][fulltext-indices]). The top-k is therefore computed within the group, and a Cypher `WHERE n.group_id IN $group_ids` re-checks it ([source][node-fulltext]).
- **Full-text, FalkorDB.** The RediSearch query starts with `(@group_id:"g")` ([source][falkor-fulltext]).
- **Vector.** The search is an exact scan, `MATCH (n:Entity) WHERE n.group_id IN $group_ids`, before the cosine score ([source][node-similarity]).
- **FalkorDB, physically.** `handle_multiple_group_ids` sends a single-group call to the graph named after the group. Multi-group calls run once per graph and merge the results ([source][decorator], [clone][falkor-clone]).

The caveats are the real isolation risk:

- `search()` turns `None`, `[]` and `['']` into "no group filter" ([source][search-core]). On FalkorDB, `None` and `[]` send the call to the driver's default graph instead ([source][decorator]).
- `remove_episode` and `get_nodes_and_edges_by_episode` skip the group check when `group_id` is `None`. Their docstrings say "Multi-tenant callers must pass group_id" ([source][multi-tenant-doc], [source][remove-episode]). `EntityNode.get_by_uuid` and `Node.delete_by_uuids` don't take a group at all ([source][entity-get-by-uuid], [source][delete-by-uuids]).
- The namespace API and `add_triplet` use the instance driver. `add_episode` and `search` instead route by group through a call-scoped clone ([namespaces][namespaces-bind], [add_triplet][add-triplet], [request scope][request-scope]). On FalkorDB the adapter therefore needs one driver or `Graphiti` instance per engagement.
- Graphiti says isolation is the application's job: "Your service must supply authentication, authorization, tenant isolation, and input controls" ([README][readme-servers]).
- Scoping is still being hardened. 0.32.0 added "Scope edge UUID lookups and saga summaries by group" ([commit][c-scope]). After 0.32.1, `main` fixed a Lucene precedence bug that, with **several** groups, required only the last group ([commit][c-lucene]); that fix is unreleased. Strix passes one group per call, which the bug doesn't affect.

### What is the status of the Kuzu driver?

**Removed.** Graphiti deprecated it on 2026-06-06 because "the upstream Kuzu project is no longer maintained" ([commit][c-kuzu-deprecate], [warning in 0.31.2][kuzu-warning], [extra marked deprecated][kuzu-extra]). The first release with the deprecation was 0.29.2 (2026-06-08, [PyPI][pypi-history]). The driver was deleted in "Remove the Kuzu driver (#2151)" on 2026-11-14 ([commit][c-kuzu-remove]), first released in 0.32.0 (2026-11-23). The embedded, serverless options today are:

- **FalkorDB Lite:** the `falkordblite` extra. It needs Python 3.12+ and pins `redis<9` ([pyproject][pyproject], [README][readme-install]).
- **Relate:** "an embedded graph database that runs inside your Python process". It needs Python 3.11+, pins `relate-db==1.0.1`, and was added in 0.32.0 ([README][readme-install], [commit][c-relate], [pyproject][pyproject]).

Neither was evaluated here for isolation or search behavior. Neo4j, FalkorDB server and Neptune all need a server.

## Recommended interface changes

Signatures are illustrative. The interface ticket ([#11](https://github.com/godgav/strix/issues/11)) locks the final names.

```python
EngagementId = NewType("EngagementId", str)  # validated in core: non-empty, ^[A-Za-z0-9_-]+$

class MemoryBackend(Protocol):
    async def remember(self, engagement: EngagementId, records: Sequence[MemoryRecord]) -> WriteResult: ...
    async def recall(
        self,
        engagement: EngagementId,
        query: str,
        filter: RecallFilter,
        limit: int,
        query_vector: Sequence[float] | None = None,
    ) -> list[RecallHit]: ...
    async def replace_scan(self, engagement: EngagementId, scan_id: str, records: Sequence[MemoryRecord]) -> WriteResult: ...
    async def purge(self, engagement: EngagementId) -> int: ...
    async def stats(self, engagement: EngagementId) -> MemoryStats: ...
    async def close(self) -> None: ...
```

1. **Pass one validated engagement to every call.** Use a core-validated `EngagementId` (non-empty, `^[A-Za-z0-9_-]+$`) as an explicit argument. `remember` takes it too, and rejects any record whose `engagement` differs. `RecallFilter` keeps only the optional narrowing fields.
   *Why:* Graphiti treats an empty or missing group as "all groups" ([source][search-core]). On FalkorDB the group is a graph name ([clone][falkor-clone]), and Graphiti's charset is `^[a-zA-Z0-9_-]+$` ([source][helpers-group]). A batch is written to one graph. Validating once in core gives both adapters the same rule. An equivalent shape is a handle bound to one engagement (`store.open(engagement)`), which matches FalkorDB's one-graph-per-engagement model exactly.
2. **Make every method `async def`.**
   *Why:* Graphiti's public API is asyncio-only ([`add_episode`][add-episode], [`search_`][search-underscore], [`close`][close]), and Strix's scan entry point is already async ([`run_strix_scan`][strix-runner]). A sync interface would force a Graphiti adapter to nest event loops. A LanceDB adapter can wrap blocking calls in a thread.
3. **Give records caller-owned deterministic ids, and make `remember` an idempotent upsert by id.** Add `MemoryRecord.id`, computed in core from engagement, kind, scan id and a natural key, e.g. as a UUIDv5. The engagement must be part of the id.
   *Why:* Graphiti can't take a new caller id through `add_episode` ([source][add-episode-uuid]), and derived nodes get random ids ([source][node-uuid]). Direct saves `MERGE` on `uuid` alone ([source][node-save-queries]). `delete_by_uuids` and `get_by_uuid` ignore the group ([source][delete-by-uuids], [source][entity-get-by-uuid]). An id without the engagement could therefore overwrite another engagement's record on a shared Neo4j database. Deterministic ids also make the `strix memory ingest` backfill and re-harvests idempotent on both backends.
4. **Add `observed_at: datetime` (UTC, required) and `key: str | None` to `MemoryRecord`.** `observed_at` is when the scan saw the record. `key` is the stable identity of "the same finding, check or lesson" across scans; its rule depends on target identity in [#7](https://github.com/godgav/strix/issues/7).
   *Why:* Graphiti's temporal model is bi-temporal edges: `valid_at` and `invalid_at` for event time, `created_at` and `expired_at` for transaction time ([source][entity-edge]). Its invalidation logic compares those dates ([source][edge-temporal]). Regression tracking, the reason to want Graphiti, needs to know that key K from scan N reappears in scan N+2. Without a time and a cross-scan key, a Graphiti adapter is a slower LanceDB. LanceDB just stores both columns.
5. **Make `recall` return `list[RecallHit]`, where a hit is a record, a score and the backend's own id. Treat `limit` as a ceiling, and accept an optional `query_vector`.** Filters are guaranteed exact, but a backend may return fewer than `limit` hits. Records may also carry an optional precomputed `vector`.
   *Why:* Graphiti can push down only the group and labels. `targets` and `exclude_scan_id` must be post-filtered ([filters][search-filters], [fulltext][node-fulltext]), after Graphiti's own `2×limit` over-fetch ([source][search-2x]). Graphiti accepts precomputed vectors: `search_(query_vector=...)` ([source][search-underscore]), and `save_bulk` stores the `name_embedding` it's given ([source][ns-nodes]). But its built-in embedder embeds only the node name ([source][entity-node]), and its default clients are OpenAI ([source][ctor-defaults]). Computing embeddings in a Strix service in front of the backend keeps vectors identical across adapters. It also keeps embedding cost on Strix's LiteLLM path, the open "cost accounting" item on the map.
6. **Redefine `replace_scan` as an idempotent re-harvest of one scan, and don't promise atomicity.** The contract: upsert the given records, then delete the scan's records whose ids aren't in the new set. Readers may briefly see both. A rescan always gets a new `scan_id`; it never replaces an earlier scan.
   *Why:* Graphiti has no delete-by-property API; `get_by_attribute_values` plus `delete_by_uuids` is the path ([lookup][get-by-attr], [delete][delete-by-uuids]). FalkorDB has no transactions ([source][driver-tx]). `remove_episode` makes LLM calls ([source][remove-episode-llm]). Graphiti's model appends and invalidates, so history must survive rescans.
7. **Scope `stats` to one engagement: `stats(engagement) -> MemoryStats`, with counts per kind and per scan.** If the CLI needs a list of engagements, add a separate admin method.
   *Why:* Graphiti has no stats API, and FalkorDB stores each engagement as its own graph ([clone][falkor-clone]). Per-engagement scope keeps isolation the default even for counts.
8. **Contract notes (no signature change):**
   - No read-after-write guarantee between `remember` and `recall`. Graphiti's own design spec says "the Graphiti code does not show the full-text freshness of any backend" and defaults its index lag to 300 s ([spec][spec-freshness], [config][ingest-config]). Strix recalls at scan start and harvests at scan end, so this is acceptable.
   - Adapters must not run LLM extraction on record text by default. Graphiti trusts every episode in a group equally, and "a newer episode can change or invalidate facts from an older episode" ([SECURITY.md][security]). Scan-derived text can contain attacker-controlled content. This feeds [#6](https://github.com/godgav/strix/issues/6).

**Deferred, not v1:** a temporal-history query (e.g. `history(engagement, key)` for regressions) as a separate, optional protocol. That way LanceDB doesn't have to fake it, and a Graphiti adapter can add it later.

## Risks

- **Pre-1.0 churn.** Graphiti is 0.x, and releases are frequent ([PyPI history][pypi-history]). The direct-write path rides on the driver-operations redesign; the driver still carries "Legacy interfaces (kept for backwards compatibility during Phase 1)" ([source][driver-base]). Pin an exact version.
- **Unreleased fixes on `main`.** After 0.32.1, `main` fixed a Lucene precedence bug for multi-group full-text queries ([commit][c-lucene]) and parameter collisions in OR'd temporal filters ([commit][c-temporal]). Until a release ships them, use one group per call and avoid OR'd date filters.
- **Isolation footguns.** Some calls skip the group filter or match every group: empty or missing groups, `clear_data(None)`, unscoped `get_by_uuid` and `delete_by_uuids`, and instance-bound namespaces on FalkorDB (sources above). The adapter needs tests that try each cross-engagement path.
- **Telemetry is on by default.** Graphiti sends anonymous usage data to PostHog when a `Graphiti` object is created ([README][readme-telemetry], [constructor][ctor-telemetry], [dependency][pyproject]). The adapter must set `GRAPHITI_TELEMETRY_ENABLED=false` before it constructs Graphiti, for offline and air-gapped use.
- **Default OpenAI clients.** `Graphiti()` builds an `OpenAIClient`, `OpenAIEmbedder` and `OpenAIRerankerClient` unless clients are passed ([source][ctor-defaults]). The adapter must inject stub clients, or LiteLLM-backed ones so cost counts against `--max-budget`.
- **Servers vs embedded.** Strix's v1 default is embedded LanceDB. Graphiti's embedded options are FalkorDB Lite (Python 3.12+) and Relate (pinned `relate-db==1.0.1`, about three weeks old). Both are unverified here, and Kuzu is gone.
- **Semantic recall quality.** With Graphiti's own embedder, the cosine search sees only the record title ([source][entity-node]). Precomputed vectors (change 5) avoid this.
- **Prompt injection, if extraction is ever enabled.** Graphiti's reference servers send episode content to the LLM unfiltered ([SECURITY.md][security]). With deterministic writes, no record text reaches an LLM.
- **Regression semantics are Strix's to define.** Graphiti marks edges invalid when an LLM decides a new fact contradicts an old one ([edge decision][edge-decide], [invalidation][edge-temporal]). On the direct path, the adapter sets `invalid_at` itself. Deciding that a finding is fixed because a rescan didn't report it needs Strix's coverage evidence; Graphiti can't infer it.
- **Unverified here:** whether saving a node with no embedding works on each database, FalkorDB Lite and Relate behavior, and real LLM call counts per episode. These belong in a spike if Graphiti moves past "fit".

## Sources

Graphiti source at tag `v0.32.1`:

- `graphiti_core/graphiti.py`: [constructor defaults][ctor-defaults], [telemetry call][ctor-telemetry], [namespace binding][namespaces-bind], [`close`][close], [`_resolve_request_scope`][request-scope], [`add_episode`][add-episode], [`add_episode` steps][add-episode-steps], [episode uuid handling][add-episode-uuid], [`add_episode_bulk` docstring][add-episode-bulk-doc], [`search`][search], [`search_`][search-underscore], [`get_nodes_and_edges_by_episode`][multi-tenant-doc], [`add_triplet`][add-triplet], [`remove_episode`][remove-episode], [summary rebuild][remove-episode-llm]
- `graphiti_core/nodes.py`: [`EpisodeType`][episode-type], [`Node` uuid and labels][node-uuid], [`delete_by_group_id`][delete-by-group], [`delete_by_uuids`][delete-by-uuids], [`EntityNode` and name embedding][entity-node], [`EntityNode.save`][entity-save], [`EntityNode.get_by_uuid`][entity-get-by-uuid], [`get_by_attribute_values`][get-by-attr], [record parsing][entity-record]
- `graphiti_core/edges.py`: [`EntityEdge` temporal fields][entity-edge]
- `graphiti_core/search/`: [`search()` core][search-core], [`node_search` 2×limit][search-2x], [`SearchFilters`][search-filters], [`fulltext_query`][fulltext-query], [`node_fulltext_search`][node-fulltext], [`node_similarity_search`][node-similarity]
- `graphiti_core/cross_encoder/openai_reranker_client.py`: [per-passage LLM calls][reranker]
- `graphiti_core/driver/`: [`GraphDriver` base and transaction][driver-base], [`transaction` docstring][driver-tx], [`FalkorDriver`][falkor-driver], [`FalkorDriver.clone`][falkor-clone], [FalkorDB full-text query][falkor-fulltext]
- [`graphiti_core/decorators.py` `handle_multiple_group_ids`][decorator]
- `graphiti_core/helpers.py`: [`get_default_group_id`][helpers-default], [`validate_group_id`][helpers-group], [label pattern][helpers-label-pattern], [`validate_node_labels`][helpers-labels]
- [`graphiti_core/graph_queries.py` full-text indices][fulltext-indices]
- [`graphiti_core/models/nodes/node_db_queries.py` save queries][node-save-queries]
- [`graphiti_core/utils/maintenance/graph_data_operations.py` `clear_data`][clear-data]
- `graphiti_core/utils/maintenance/edge_operations.py`: [temporal invalidation][edge-temporal], [timestamp skip][edge-ts], [edge decision][edge-decide], [no-candidate path][edge-nocand]
- `graphiti_core/utils/maintenance/node_operations.py`: [extraction prompt by episode type][node-ops-json], [extracted node creation][node-create], [node resolution][node-resolve]
- [`graphiti_core/utils/bulk_utils.py` embedding on bulk save][bulk-embed]
- [`graphiti_core/utils/ontology_utils/entity_types_utils.py`][entity-types-validate]
- [`graphiti_core/namespaces/nodes.py`][ns-nodes], [`graphiti_core/namespaces/edges.py`][ns-edges]
- [`graphiti_core/ingestion/config.py`][ingest-config], [`spec/concurrent-group-ingestion.md` §12.1][spec-freshness]
- README: [installation and embedded drivers][readme-install], [reference servers and tenant isolation][readme-servers], [telemetry][readme-telemetry]
- [SECURITY.md scope][security]
- [pyproject.toml extras][pyproject]
- [examples/gliner2/README.md][gliner2]

Graphiti history:

- [Kuzu deprecation commit (#1548)][c-kuzu-deprecate], [Kuzu warning in v0.31.2][kuzu-warning], [deprecated `kuzu` extra in v0.31.2][kuzu-extra], [Kuzu removal commit (#2151)][c-kuzu-remove]
- [Relate driver commit (#2158)][c-relate], [group scoping commit in 0.32.0][c-scope]
- [Lucene group precedence fix (unreleased)][c-lucene], [temporal OR-filter fix (unreleased)][c-temporal]

PyPI: [graphiti-core 0.32.1][pypi], [release history][pypi-history].

Strix: [`run_strix_scan`][strix-runner].

[pypi]: https://pypi.org/project/graphiti-core/0.32.1/
[pypi-history]: https://pypi.org/project/graphiti-core/#history
[ctor-defaults]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L382-L399
[ctor-telemetry]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L430-L431
[namespaces-bind]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L426-L428
[close]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L497-L531
[request-scope]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L1600-L1628
[add-episode]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L1630-L1713
[add-episode-steps]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L1814-L1882
[add-episode-uuid]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L1791-L1805
[add-episode-bulk-doc]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L2011-L2027
[search]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L2316-L2375
[search-underscore]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L2392-L2420
[multi-tenant-doc]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L2422-L2434
[add-triplet]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L2473-L2660
[remove-episode]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L2662-L2672
[remove-episode-llm]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graphiti.py#L2741-L2767
[episode-type]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/nodes.py#L59-L95
[node-uuid]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/nodes.py#L98-L111
[delete-by-group]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/nodes.py#L157-L189
[delete-by-uuids]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/nodes.py#L191-L236
[entity-node]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/nodes.py#L499-L515
[entity-save]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/nodes.py#L546-L574
[entity-get-by-uuid]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/nodes.py#L576-L599
[get-by-attr]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/nodes.py#L666-L732
[entity-record]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/nodes.py#L1154-L1180
[entity-edge]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/edges.py#L228-L259
[search-core]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/search/search.py#L98-L157
[search-2x]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/search/search.py#L503-L518
[search-filters]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/search/search_filters.py#L55-L106
[fulltext-query]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/search/search_utils.py#L85-L108
[node-fulltext]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/search/search_utils.py#L514-L604
[node-similarity]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/search/search_utils.py#L607-L700
[reranker]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/cross_encoder/openai_reranker_client.py#L62-L99
[driver-base]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/driver/driver.py#L90-L134
[driver-tx]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/driver/driver.py#L147-L162
[falkor-driver]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/driver/falkordb_driver.py#L135-L166
[falkor-clone]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/driver/falkordb_driver.py#L342-L355
[falkor-fulltext]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/driver/falkordb/fulltext.py#L58-L83
[decorator]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/decorators.py#L29-L121
[helpers-default]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/helpers.py#L77-L85
[helpers-group]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/helpers.py#L145-L168
[helpers-label-pattern]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/helpers.py#L35
[helpers-labels]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/helpers.py#L183-L195
[fulltext-indices]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/graph_queries.py#L75-L120
[node-save-queries]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/models/nodes/node_db_queries.py#L30-L157
[clear-data]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/utils/maintenance/graph_data_operations.py#L34-L62
[edge-temporal]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/utils/maintenance/edge_operations.py#L762-L830
[edge-ts]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/utils/maintenance/edge_operations.py#L833-L854
[edge-decide]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/utils/maintenance/edge_operations.py#L928-L990
[edge-nocand]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/utils/maintenance/edge_operations.py#L1081-L1113
[node-ops-json]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/utils/maintenance/node_operations.py#L303-L333
[node-create]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/utils/maintenance/node_operations.py#L365-L373
[node-resolve]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/utils/maintenance/node_operations.py#L882-L960
[bulk-embed]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/utils/bulk_utils.py#L200-L206
[entity-types-validate]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/utils/ontology_utils/entity_types_utils.py#L23-L37
[ns-nodes]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/namespaces/nodes.py#L42-L57
[ns-edges]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/namespaces/edges.py#L47-L62
[ingest-config]: https://github.com/getzep/graphiti/blob/v0.32.1/graphiti_core/ingestion/config.py#L51-L71
[spec-freshness]: https://github.com/getzep/graphiti/blob/v0.32.1/spec/concurrent-group-ingestion.md?plain=1#L1060-L1072
[readme-install]: https://github.com/getzep/graphiti/blob/v0.32.1/README.md?plain=1#L160-L242
[readme-servers]: https://github.com/getzep/graphiti/blob/v0.32.1/README.md?plain=1#L321-L347
[readme-telemetry]: https://github.com/getzep/graphiti/blob/v0.32.1/README.md?plain=1#L851-L931
[security]: https://github.com/getzep/graphiti/blob/v0.32.1/SECURITY.md?plain=1#L11-L29
[pyproject]: https://github.com/getzep/graphiti/blob/v0.32.1/pyproject.toml#L11-L42
[gliner2]: https://github.com/getzep/graphiti/blob/v0.32.1/examples/gliner2/README.md?plain=1#L1-L8
[c-kuzu-deprecate]: https://github.com/getzep/graphiti/commit/57778eb5bff2231a53d6ccbc8dc6e386c47b1f11
[kuzu-warning]: https://github.com/getzep/graphiti/blob/v0.31.2/graphiti_core/driver/kuzu_driver.py#L146-L151
[kuzu-extra]: https://github.com/getzep/graphiti/blob/v0.31.2/pyproject.toml#L32-L33
[c-kuzu-remove]: https://github.com/getzep/graphiti/commit/3a8a78c997a07cceeb3411ede533b0f342d71c64
[c-relate]: https://github.com/getzep/graphiti/commit/f70795371dd1bba79b2b85deec4978b4ed37bb00
[c-scope]: https://github.com/getzep/graphiti/commit/653ee5f07e347e84b46d7b72455fd1bb72f9b5c9
[c-lucene]: https://github.com/getzep/graphiti/commit/c685bab084d9ce40bae52dac5f0531f10506f7d7
[c-temporal]: https://github.com/getzep/graphiti/commit/912de012ebe64c737b325f2d942584aa4956105d
[strix-runner]: https://github.com/godgav/strix/blob/main/strix/core/runner.py#L237
