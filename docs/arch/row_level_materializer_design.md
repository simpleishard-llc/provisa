# Row-Level, Query-Driven Materializer — Design

Status: built and complete (REQ-1865, REQ-1907, REQ-1915). Supersedes issue #120's "incremental
refresh" framing for tables that opt in; the whole-table incremental path from issue #120 remains
for tables that do NOT opt in.

A very large, expensive-to-scan source table whose queries are almost always point lookups is the
motivating case. A full table copy takes far too long to serve a handful of rows. This mechanism
fetches and caches only the rows each query actually asks for.

## 0. Hard constraints (given, not re-derived here)

1. Per-table opt-in (a `registered_tables` column). No global engine mode.
2. Never eager: a row is fetched only when a query's predicate resolves to a concrete key value or filter.
3. Always the full row, with no column-subset caching.
4. Each cached row tracks its own freshness independently.
5. Requires a declared primary key on at least one column.
6. A declared PK is trusted. Provisa never runtime-checks that `is_primary_key` columns are actually unique or stable against the live source.

Constraint 4 deserves detail. Each row carries two timestamps: `_row_cached_at` (when it was last
fetched from the source) and `_row_expires_at` (the reaper's horizon). The read path judges
staleness per reader from `_row_cached_at` against `max(cache_ttl, role_ttl(role))`. The two
stamps serve different purposes. `_row_cached_at` tells the read path whether to re-fetch for
this reader. `_row_expires_at` tells the reaper when no reader class can use the row any longer.
One reader with a long TTL can keep reading a row that a stricter reader would re-fetch.

There is one additional constraint the original design did not include, established during
implementation: the mechanism applies only when the bound engine declares it cannot direct-attach
the source. `active_row_materialize_tables` (`provisa/federation/query_residency.py`) filters out
tables whose source the engine can attach; those are read live and `row_materialize` is ignored for
them. A failed attach is an error.

## 1. Table-registry schema/config

### 1a. `provisa/core/schema.sql`

The column was added to `registered_tables`:

```sql
ALTER TABLE registered_tables ADD COLUMN IF NOT EXISTS row_materialize BOOLEAN NOT NULL DEFAULT FALSE;  -- REQ-1865
```

### 1b. `provisa/core/schema_org.py`

Mirrored in the `registered_tables` `Table(...)` definition:

```python
Column("row_materialize", Boolean, nullable=False, server_default=false()),
```

### 1c. `provisa/core/models.py` — `Table` model

`row_materialize: bool = False` on the `Table` model. The field's comment documents its semantics.
`Table.row_materialize_problem()` returns the reason the flag is invalid, or `None`; a
`model_validator` calls it and raises on a non-None result.

`RowMaterializeConfig` (inside `OrgConfig`) carries the operator-configurable lifecycle settings
for all row-materialized tables in the org:

- `reap_grace_period` — seconds past `_row_expires_at` before a row is reaped (default 3600)
- `reap_batch_size` — rows deleted per reaper sweep (default 1000)
- `reap_interval_seconds` — sweep cadence in seconds (default 300)
- `refresh_tick_seconds` — CDC background-refresh drain cadence in seconds (default 5)

None of these is derived from assumptions about a deployment's source characteristics.
Sizing them for a specific deployment's key-space size, source churn rate, and storage
headroom is the operator's decision, exactly as with `cache_ttl`.

### 1d. Validation

`row_materialize_problem()` enforces, as hard errors:

- `row_materialize` requires at least one `Column.is_primary_key == True` (constraint 5).
- `row_materialize` and `materialize` (the view_sql-CTAS flag) are mutually exclusive.

The `cache_ttl` check (resolved from the table's own value or inherited from its source) cannot
live in `Table`'s validator, which does not see `Source`. It is enforced in
`provisa/core/config_loader.py` and where `resolve_landing_args` (`provisa/federation/residency.py`)
already combines `table.cache_ttl or source.cache_ttl`. A table whose resolved TTL is `None`
at registration time is rejected.

## 2. Cache storage shape

### 2a. Where it lives and how rows land

`land_rows` (`provisa/federation/materialize_exec.py`) writes rows into the row cache. It works in
batches: for each batch, it holds an advisory lock on the cache table (`lock_landing`), deletes the
batch's keys, and bulk-inserts the rows via `bulk_copy`. One transaction covers both operations,
so no reader sees a key absent between delete and insert, and two concurrent landers cannot both
insert the same key.

Each row is stamped with `_row_cached_at` (the moment of this fetch) and `_row_expires_at`
(`_row_cached_at + max_accepted_ttl`). The latter is the reaper's horizon — the longest TTL any
reader class accepts on this table. Both stamps are written on every land, whether the key is new
or being refreshed.

The table's DDL reuses `build_table(schema, table, columns, pk_columns)` from `materialize_exec.py`,
with `_row_cached_at` and `_row_expires_at` appended as `TIMESTAMP WITH TIME ZONE NOT NULL` columns.

### 2b. Physical address

The row cache lives at `row_cache_address()` (`provisa/federation/query_residency.py`), which calls
`backend.replica_address()` for the base schema and table name and then wraps the table name with
`row_cache_table_name()` (`provisa/federation/replica_address.py`) to include the source
connection's version number. For a source whose connection has never changed (version 0) the name
matches the whole-table replica's name exactly. For a versioned source it is suffixed (`__v{n}`).

A table is either row-materialized or whole-table-materialized (validated mutually exclusive in
section 1d), so there is never a collision between the two shapes at one address.

## 3. The read path

### 3a. What this mechanism handles — and the refusal for an unfiltered read

A query against a row-materialized table must supply a filter. Three kinds are accepted:

- **Key bound**: `pk = $1`, `pk IN ($1, $2, ...)`, or an OR-chain of PK equalities. Resolved by
  `extract_pk_bounds` into a `PkBound` and served by `ensure_rows_resident`.
- **Join pushdown**: a JOIN whose ON condition equates one of the table's columns with a column on
  the other relation, on a table with a single-column PK. `pushdown_row_materialize` asks the engine
  for the values on the join's far side and fetches the rows that hold them.
- **Column filter**: any predicate on the table's own columns (`=`, `<>`, `<`, `<=`, `>`, `>=`,
  `IN`, `BETWEEN`, `LIKE`, `IS NULL`, combined with `AND`, `OR`, `NOT`). Resolved into a
  `FilterBound` by `extract_pk_bounds` and served by `ensure_filtered_rows_resident`
  (`provisa/federation/row_filter.py`), which pushes the filter to the source and replaces the
  matching rows in one transaction.

A query with none of these is refused at planning with HTTP 400, code
`data.row_level_filter_required`, on every surface. A filter the source cannot evaluate natively
is refused with `data.row_level_filter_not_pushable`. There is no whole-table fallback. A
row-materialized table is never read whole.

A single-source read that goes straight through the source's own driver (the DIRECT path) reads
live and is not refused.

### 3b. Where bounds are extracted

`extract_pk_bounds` (`provisa/compiler/pk_bounds.py`) walks the compiled AST's WHERE and JOIN ON
nodes. For every row-materialized table referenced it produces either a `PkBound` (key equalities
and IN predicates) or a `FilterBound` (any other qualifying predicate on the table's columns).
A table with no resolvable bound yields no entry and is later refused as unfiltered.

`_Plan` carries a `pk_bounds` field (a tuple of `PkBound` and `FilterBound` instances) populated
at the same point `sources` is populated, from the in-memory registry that `_rebuild_schemas`
publishes, so no control-plane read happens per statement.

Bound parameters (Bolt/Cypher transport: `customer_id = $1`) are resolved from the statement's
own params array, so Bolt-transport statements resolve key bounds exactly as SQL-transport
statements do.

`row_materialized_tables_by_name` keys tables by both their bare physical name and their semantic
alias, so a statement rewritten to an alias matches correctly.

### 3c. Functions that serve bound queries

`prepare_engine_residency` calls `ensure_rows_resident` (`provisa/federation/query_residency.py`)
first, then `pushdown_row_materialize` for join pushdown, then the whole-table residency step.
`ensure_rows_resident` serves `PkBound` entries itself and passes `FilterBound` entries to
`ensure_filtered_rows_resident` (`provisa/federation/row_filter.py`).

The `force=True` flag on `ensure_rows_resident` is for CDC background refresh only. It treats
already-cached keys as stale regardless of age; the caller guarantees those keys are already
present before using it.

### 3d. Fetch step

For each `PkBound`, `ensure_rows_resident`:

1. Reads `_row_cached_at` for the named keys from the cache table (a bounded lookup, one key per
   row, with no full scan).
2. Splits keys into fresh (cached and within the reader's `max(cache_ttl, role_ttl(role))`) and
   missing or stale.
3. Fetches missing or stale keys from the live source via `SourceRowLoader.load_keys_arrow`
   (`provisa/events/source_loader.py`), which returns an Arrow table. Arrow timestamps are stamped
   (`_row_cached_at`, `_row_expires_at`) as Arrow columns before landing.
4. Lands via `land_rows` (section 2a).

Each fetch is guarded by the per-key `row_lock` (section 4): after acquiring, the caller re-checks
`_row_cached_at` and skips its own fetch if the first waiter already refreshed the key.

For the join-pushdown path, `pushdown_row_materialize` asks the engine for the join values the
statement's other tables hold, then fetches the rows of the values that are missing or stale.
A join on the primary key takes its freshness from the cached row's own stamp, as a key bound does.
A join on any other column cannot, because one cached row says nothing about the other rows that
hold the same value. Its freshness comes from a record that every row of that value was fetched,
and when (`value_fetch` in `provisa/federation/row_filter.py`). That record is judged by the TTL
alone.

#### Source type declarations

Each source type declares its keyed-fetch capability in `SourceTypeDescriptor.row_fetch_by_keys`
(a `module:attribute` reference). `supports_row_fetch_by_keys` in `provisa/core/source_registry.py`
tests the declaration. A table whose source type declares none is refused at config load and on
save, naming the table and the reason.

Remote GraphQL, remote gRPC and OpenAPI sources are handled per table rather than per type. The
field `row_fetch_by_keys_per_table` on the descriptor signals this. A given table has a keyed
fetch only when its source offers a way to read that table's rows by key, such as a GraphQL field
that takes a list of primary keys. Lacking one, the table is refused by name. Two tables on the
same source may therefore have different outcomes.

For SQL sources read through their own driver, the keyed fetch is a `WHERE (pk) IN (...)`
statement pushed directly to the source. Keys are batched to fit within the source's
statement-size limit — ClickHouse's `max_query_size` is the canonical example. A run of three or
more consecutive integers of a single-column key becomes a BETWEEN clause.

#### Assembly

By the time `ensure_rows_resident` returns, every key the query names is present and fresh in the
row cache table. The already-compiled `physical_sql`, which addresses that table, reads it as a
normal landed replica. No separate merge step is needed.

## 4. Concurrency/consistency

`land_lock` (`provisa/events/land_lock.py`) is keyed per physical node — one lock for the whole
table. That granularity is correct for a whole-table REPLACE but wrong for a row cache. Locking
the entire table for every single-row fetch serializes unrelated point lookups and defeats the
purpose.

Per-key locks are in `provisa/events/row_lock.py`, keyed on `(node, pk_values)`. Each entry is a
`_RefcountedLock`. Acquiring one increments the entry's holder/waiter count and then awaits the
underlying lock. Releasing decrements the count and deletes the dict entry the instant the count
reaches zero. The dict therefore never grows past the number of keys currently contended,
regardless of how many distinct keys have ever been requested.

Three callers share the same lock: `ensure_rows_resident` for query-driven fetches, the CDC
background refresh (section 5/6b), and the reaper sweep (section 6c). A concurrent fetch for the
same key blocks behind the first. After acquiring, it re-checks `_row_cached_at`. When the first
caller already refreshed the key, the second skips its own fetch.

Because fetches can run on pgwire/Bolt/Flight connection-thread loops as well as the process
loop, the registry's lookup/insert/refcount bookkeeping is guarded by a threading lock.

`land_rows` holds `lock_landing` (an advisory lock, section 2a) around its DELETE + INSERT for
the join-pushdown case, where no per-key row lock is taken.

## 5. Relationship to `apply_cdc_events` and `materialize_pending`

Three modes exist alongside each other.

`materialize_pending` (pull, whole-table, staleness-triggered) is unchanged. A row-materialized
table has no whole-table fallback and `materialize_pending` is not called for it.

The row-level query-driven path (this document) pulls exactly the keys or rows each query names.

`apply_cdc_events` becomes, for a `row_materialize` table with a push change signal, the
background counterpart. The handler (`provisa/federation/row_materialize_cdc.py`) filters events
to keys already present in the cache and posts one `row_refresh` event naming those keys to the
event queue. It does not
call `ensure_rows_resident` inline. A background processor (`provisa/events/row_materialize_lifecycle.py`)
drains these events and calls `ensure_rows_resident(state, [bound], force=True)`, re-fetching
those keys from the live source. The event's own pushed payload is discarded. Only a live
re-fetch writes to the cache, which means there is one code path that ever writes a row.

A key not already in the cache is dropped. It is never inserted by a CDC event alone. A row
enters the cache only when a query first names it. After that, CDC keeps it warm in the
background.

A key that `load_keys_arrow` returns no row for is deleted from the cache (tombstoned) synchronously.

#### Which change signals refresh rows by key

`_rows_follow_changes` (`provisa/federation/query_residency.py`) decides this. A `debezium` or
`kafka` change signal always refreshes rows by key. A `native` signal does so only for source
types that name individual changed rows in their native feed (the `PUSH_SOURCE_TYPES` set); for
other sources (MongoDB, Cosmos DB, PostgreSQL), the native feed says the table changed but not
which row, and those rows are judged by the TTL alone. Any other change signal (probe, ttl_probe,
signal) judges rows by the TTL.

For a table whose rows follow changes, a cached row read by its key stays fresh whatever its age:
`_row_stale` returns false when `change_fed` is true. Rows selected by a filter, or by a join on a
non-key column, are still judged by the TTL, since no event says that a new row has joined the set.

## 6. Storage lifecycle: tombstone in-path, everything else out-of-band

### 6a. Tombstone — stays synchronous, in-path

A requested key the source no longer returns is deleted from the cache immediately, inside
whichever call discovered it. Nothing is deferred; a stale cached copy is not served after
the source has deleted the row.

### 6b. CDC-triggered refresh — out-of-band

`apply_cdc_events` posts a `row_refresh` work item to `provisa/events/queue.py`. A dedicated background processor (wired in
`provisa/events/row_materialize_lifecycle.py`) drains these and calls
`ensure_rows_resident(..., force=True)`. This decouples source-fetch latency from CDC ingestion.

The refresh lands later than the instant the CDC event arrives. That is acceptable: constraint 4's
per-row freshness check already means no reader trusts a cached row past its own effective TTL.

### 6c. Cold-row reaping — out-of-band, storage hygiene only

An expired but still-present row is refetched on its next touch; no read or CDC path needs to
delete it for correctness. Reaping is purely a storage concern.

A periodic sweep (`reap_row_cache` in `provisa/federation/query_residency.py`, scheduled by
`provisa/events/row_materialize_lifecycle.py`) deletes rows expired past the grace period, in
batches:

```sql
DELETE FROM <row_cache_table> WHERE _row_expires_at < now() - reap_grace_period
```

The grace period, batch size and sweep cadence are set in `RowMaterializeConfig` under
`row_materialize:` in the org config. The sweep takes the per-key `row_lock` (section 4) before
deleting each key, so it cannot race a concurrent fetch that is about to refresh the same row.

## 7. Where the build departed from the original design

**No whole-table fallback (REQ-1915).** The original design (section 3a) said an unfiltered or
non-PK query falls back to the existing whole-table materialize path. The build removes that
fallback entirely. Any filter on the table's own columns is now accepted and pushed to the source;
a query with no filter at all is refused at planning.

**Per-reader freshness (REQ-1907).** The original design treated `_row_expires_at` as the
freshness gate. The build judges freshness per reader from `_row_cached_at` against
`max(cache_ttl, role_ttl(role))`. `_row_expires_at` is only the reaper's horizon.

**`land_rows` is set-based.** The original design described per-row upserts. The build uses batched
DELETE + bulk INSERT under an advisory lock, which the store executes in one statement pair
per batch.

**Cache address is versioned.** The original design said the cache reuses `landing_target`
unchanged. The build uses `row_cache_address()` with `row_cache_table_name()`, which appends a
source connection version suffix (`__v{n}`) for sources whose connection has changed. Version 0
matches the whole-table replica's name.

**Per-key lock eviction.** The original design flagged the unbounded per-key lock dict as an open
question. The build closes it with a refcounted entry that evicts itself the instant its last
holder or waiter releases.

**Attach rule.** `row_materialize` is silently ignored for any table whose source the bound engine
declares it can attach directly. The original design did not address this.
