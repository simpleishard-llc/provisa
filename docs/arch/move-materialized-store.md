# Move the materialized store: design

How an organization changes its engine, or the store its engine keeps, and loses nothing its sources cannot give again (REQ-2524). Nothing here is built. Dated 2026-12-30, read on main at `21965cf4e6`.

| Evidence tag | Meaning |
|---|---|
| `[code]` | read in this tree, at the file and line given |
| `[design]` | proposed here |
| `[to prove]` | expected, and a job's test must show it |

In this page the *first region* is the one whose store moves, and the *second region* is the one that brings the new engine and store.

## 1. Recommendation

A node of the first region copies its own store, table by table, into the second region's store. It writes under the first region's schema names. Every table is read back through the second engine and compared. Writers go on during the copy, and each table they touch is copied again. Then writers wait for a last short round, and one write points the first region at the new engine and store.

Four choices hold this together `[design]`:

- **The reader is the first engine and the writer is the second engine's own replica target.** Both exist. A pair of kinds needs no code of its own, so thirty kinds are thirty readers and a dozen write faces, and no table of pairs has to be maintained.
- **The table keeps its name.** The region is part of the schema and never of the table, so the copy lands in the schema named for the first region and nothing is renamed.
- **Only the engine, the replicas store and the views store change.** The first region keeps its state, record and cache stores. Its build records, its audit log and its history of refreshes stay where they are.
- **A replica's record is valid in both stores from just before the switch.** Whichever store a node is on, before or after it reloads, its replicas read as built.

## 2. What main does today, point by point

### (1) The new engine is the engine of a second region

| Part | On main `[code]` |
|---|---|
| The platform declares regions; an organization is granted some, each naming its stores | `provisa/core/regions.py:58-146`, `provisa/core/repositories/region.py:58-107` |
| The grant is read and written | `provisa/api/admin/regions_router.py:332` (`PUT /admin/platform/orgs/{org_id}/regions`) |
| A node serves one region, named at launch | `provisa/core/process_region.py:48` |
| An organization runs on the engine and store its region names | `provisa/core/region_stores.py:194`, `provisa/api/app.py:2529` |

**Missing.** A deployment that declares no region has an implicit one. The model may not name stores or regions there (`regions.py:180`), so there is nothing to point at a new engine. The implicit region has to be declared first (section 3).

Two rules also stand in the way of some pairs. An embedded ClickHouse engine is refused beside a second platform region (`regions.py:308`). When a table names a home region, that region's replicas store must be PostgreSQL and every other region's engine must be able to read it (`regions.py:255`). Section 9 settles both.

### (2) Everything the first store holds is carried

| Part | On main `[code]` |
|---|---|
| Any engine streams a table as Arrow batches | `provisa/federation/replica_source.py:66` (`EngineTableSource`) |
| Each store kind has a write face with a build table and an atomic swap | `replica_target.py:104`, `:239`, `:435`, `:1144`; `replica_target_warehouse.py:77`, `:319`, `:553`, `:760` |
| The job that joins the two, bounded in memory | `provisa/federation/data_replicator.py:400` |
| Schemas can be named for another region | `provisa/federation/replica_address.py:180`, `:215` |

**Missing.** Nothing copies one region's store to another. `copy_tables` (`provisa/api/demo_region_seed.py:184`) does it for the demos between DuckDB and PostgreSQL files only. The write faces refuse the views schema (`provisa/federation/replica_guard.py:106`), so they cannot write kept history yet.

### (3) The first engine serves until the copy is complete and checked

| Part | On main `[code]` |
|---|---|
| A build and a batch of changes never write one replica at once, across processes | `provisa/federation/replica_locks.py:225` |
| The same within a process | `provisa/events/land_lock.py` |
| A content hash that does not depend on row order | `provisa/events/content_hash.py:80` (`RowSetHash`) |

Serving is unaffected by a copy, since the copy only reads. **Missing** are a record of what was written during the copy, a way to make every writer wait, and the comparison.

A pushed batch leaves no mark on its replica's record: the listener applies it and announces it, and `replica_state` stays as it was (`provisa/events/push_wiring.py:1227-1270`). A catch-up that looked at build times would miss exactly the rows this feature must keep. Section 6 therefore counts writes at the gate.

### (4) The switch

| Part | On main `[code]` |
|---|---|
| A region's stores are changed in one transaction | `provisa/core/repositories/region.py:75`, `regions_router.py:343` |
| A runtime is built again in place while the old one serves | `provisa/api/app.py:2509` (`rebuild_org_runtime`) |

**Missing.**

- A running node does not follow the change. Its model reload rebuilds the compiled schema and never compares the engine or store it runs on (`provisa/api/model_reload.py:530`).
- A replica's record names the store it was built in (`provisa/federation/replica_state.py:415`, `replica_builds.py:102`). After a bare change of address every replica reads as absent. Those with an expiry are built again. A load-once table is refused, and its rows are lost to the model.
- Nothing checks the copy, reports a difference or takes the switch back.

### (5) Residency

`provisa/security/residency.py:61` (`require_change`) refuses a table going from one region to another unless the caller's grant covers both. **Missing** is asking it about every table whose home is the first region.

## 3. Declaring the implicit region

Declare it under the id `default` `[design]`. The schema suffix for a region is empty when the region is `default` (`provisa/core/environments.py:100`), so every schema and cache key keeps the name it has today. Any other id would rename all of them. The id already satisfies `REGION_ID_PATTERN`.

The stores written for it are the ones the deployment runs on now: its engine kind and address, its materialized store, its cache and its state and record store. An organization that has its own engine or store on its admin row (REQ-1418, REQ-1048) gets those instead, and the row's fields are cleared in the same act, because a region and that row may not both decide (`region_stores.py:244`).

Nineteen modules name `DEFAULT_REGION`, most of them to ask whether the platform declares regions by comparing it with the node's own. Those have to ask `process_region.platform_regions()` instead. A launch without `--region` then serves `default` when the platform declares that id, so the nodes that run today keep their command line.

Declaring regions is read at launch, so the nodes of the first region restart once, one after another, before the copy starts.

## 4. What is carried

The list comes from the store's own catalog, schema by schema. A list built from the records would miss a table nobody recorded.

| Carried | Where it is | Note |
|---|---|---|
| Replicas, load-once ones included | `org_<id>_replicas` | |
| Replicas other regions read of a homed table | same schema, name ends `__for_<region>` | The name holds the reading region, which does not change |
| Materialized views | `org_<id>_mv_cache` | Carried as they stand, so nothing is refreshed to fill the new store |
| Kept history: view logs and table version logs | same schema; `<table>__versions_<id>` (`provisa/mv/bitemporal_capture.py:127`) | A log is append-only; its past exists nowhere else |
| Sealed snapshots | wherever `preserved_snapshots.location` says | `provisa/events/snapshots.py:71`; address unchanged by the move |
| Synthetic data sets | `org_<id>_syn__<name>` | |
| Stored API and GraphQL answers | `_api_cache`, `_gql_cache` | An answer kept for good is held here (`provisa/api_source/fill_cache.py:255`) |

Four things are left. A session's temporary tables (`_tmp__`) end with their session. Export views (`_export`) hold no rows and are published again by the new engine. A build's own work tables are recognised as the demo copy recognises them (`demo_region_seed.py:231`, `:248`). Indexes are built by the index builds that follow any landing, once each carried record asks for them again.

**Rows pushed into an ingest table are not in this store.** An ingest source without a host writes to the organization's model database (`provisa/api/app_loaders.py:1121`), which the move does not touch. What the store holds is the replica landed from it. The replica is carried like any other, and the new engine lands from the same place afterwards `[to prove]`. A websocket table is different: its rows exist only in the store, so they depend on section 6.

An organization's environments each have a model, a region grant and store addresses of their own (`stores.url` is the environment's: `provisa/core/env_classes.py:474`). One request moves every environment whose first region names the store. Each is copied, checked and switched by itself.

## 5. The copy and its check, for each pair of engine kinds

### Who reads and who writes

The copy runs on a node of the first region, in the process that does background work. An embedded store is a file on that node's host, so no other node could read it. The second engine is built in the same process for the second region's lane, for this work only. `build_engine(kind)` takes no address and reads the bound organization's engine first (`provisa/federation/engine.py:2060`). Built naively, the second engine would connect to the first one's address. `region_lane` therefore takes the region as an argument, and the lane's address is bound for the second engine's work through the provider that `active_org_engine_url` reads (`provisa/core/request_context.py:302`). Its materialized store is pinned (`engine.py:516`).

### Readers: the first engine

| First engine kind | Its store | How the store is read |
|---|---|---|
| duckdb | embedded file | the store broker, a slice at a time (below) |
| duckdb on a server store | PostgreSQL | `EngineTableSource` through the attached store |
| motherduck | MotherDuck | the same. Unavailable on DuckDB 2.0 (`engine_kinds.py:67`), so it can be neither side today |
| clickhouse | embedded chdb | `EngineTableSource`, in the one process that has it open |
| pg | its own database | `EngineTableSource` |
| trino, trino-byo | PostgreSQL | `EngineTableSource` |
| clickhouse-server, snowflake, databricks, bigquery, fabric, synapse | the warehouse itself | `EngineTableSource` |
| sqlalchemy, mysql, mariadb, tidb, singlestore, oracle, mssql, db2, redshift, greenplum, cockroachdb, yugabytedb, opengauss, vertica, exasol, saphana, monetdb, firebird | the database itself | `EngineTableSource` |

The broker's own read returns a whole table at once, under the file's exclusive lock (`materialize_broker.py:952`). For a large table that would fill memory and hold up every other use of the file. The move adds a broker read of one range of row ids, and each range takes the lock and lets it go. Queries and landings run between ranges. A table written between two ranges is copied again, as section 6 says of any table written during its copy.

### Writers: the second engine's store

| Second store | Write face | How a finished table replaces the last one |
|---|---|---|
| Embedded DuckDB | `DuckDBStoreTarget` | drop and rename in one transaction |
| PostgreSQL (pg, trino, trino-byo, duckdb on PostgreSQL, greenplum, yugabytedb) | `PostgresStoreTarget` | drop and rename in one transaction |
| ClickHouse, embedded or server | `ClickHouseStoreTarget` | exchange of two tables; refused where the database engine cannot |
| mssql | `SqlAlchemyStoreTarget` | drop and rename in one transaction |
| mysql, mariadb, tidb | `SqlAlchemyStoreTarget` | one `RENAME TABLE` for both |
| oracle, db2, redshift, cockroachdb, opengauss, singlestore, vertica, exasol, saphana, monetdb, firebird | `SqlAlchemyStoreTarget` | delete and insert in one transaction |
| Snowflake, Databricks, BigQuery | the warehouse's own target | overwrite in one statement or commit |
| Fabric, Synapse | `MssqlWarehouseStoreTarget` | delete and insert in one transaction, where the engine has them |
| `sqlalchemy` with any other address | as its dialect does | refused for a dialect in `SA_NO_ATOMIC_REPLACE` (`replica_target.py:365`) |

Every reader goes with every writer, because the two meet only as Arrow batches with declared types. Two kinds of pair are special:

- **Both regions name one store.** Moving from DuckDB on a PostgreSQL store to Trino on the same store changes the engine alone. The schemas are the same schemas, so nothing is copied. The new engine reads every table for the check, the records are written for its identity, and the switch follows.
- **A pair a rule refuses.** MotherDuck on DuckDB 2.0, and a store that cannot replace a table atomically, are refused before anything is copied, with the reason main already gives.

### Types

A replica's columns are the ones the second engine gives the table (`federation/residency.py`, `resolve_landing_args`), since those are what it will ask its copy for. For a view, a log or a stored answer they are what the first engine reports, by the probe views already use (`provisa/mv/store_shape.py:50`). The second store's table is declared from those types by its own write face. Nothing is guessed from the rows.

Where the second store is the platform's, the organization's storage allowance (`provisa/storage/quota.py:116`) is asked of that store before the copy starts.

### The check

A table is checked as soon as it is copied `[design]`:

1. As the first engine's batches go by, each is cast to the declared Arrow schema (`provisa/core/ir_arrow.py:93`) and added to a `RowSetHash`.
2. The second *engine* reads the finished table back. Its batches go through the same cast into a second hash.
3. The two row counts, column lists and hashes must agree. A sealed snapshot is compared in the same way. The hash recorded when it was sealed cannot be checked here: it was taken over the rows before they were stored, in the order of a key that `preserved_snapshots` does not keep (`provisa/events/snapshots.py:104`). It stays in the state store as it is.
4. The model as the second engine reads it must ask for no build of the copy (`replica_converge.py:282`, `needs_build`) and its boot must find no drift (`store_writer.py:224`). Main drops and re-creates a drifted table, which would empty a load-once one.
5. A history log's columns, as the second engine lists them, must equal the ones it gives the view's definition, in name and order. Main starts the log again when they differ (`mv/refresh.py:346`, `:446`), and a store that changes the case of a name would set that off at the first refresh after the switch.

The record of which definition a log belongs to does carry over. It is a digest of the view's name, its SQL and the versions of its sources (`mv/models.py:54`), and names no engine or store.

The cast matters. `RowSetHash` treats `1.0` and `1.00` alike, and instants in different zones. It does not treat the number 1 and the decimal 1 alike, or a boolean and the 1 that MySQL returns for it. JSON columns are compared as parsed values, since stores space and order them differently.

Some values cannot survive some pairs, whatever the code does. Oracle stores an empty string as null. A column finer than a store's timestamps loses digits. Those tables fail the check and are named. When a table fails, a second reading compares it column by column and reports the columns that differ and the keys of the first few differing rows.

The report has one line for each table: its name, its rows on both sides, `matches` or what differs. A move with any line that differs does not switch.

## 6. Catching up, and making writers wait

### One gate for every write to the store

Main has no single lock over the writers. Several take none across processes:

| Writer | Lock today `[code]` | With the gate `[design]` |
|---|---|---|
| Replica builds | the replica's own (`replica_locks.py`) | around the whole build |
| Delta appends and change groups | the replica's own | at `EngineRuntime.apply_change_group`, `append_arrow` (`federation/runtime.py:909-963`) |
| Push listeners | the replica's own; none for a row-level table (`push_wiring.py:448`) | at `EngineRuntime.apply_cdc_events` |
| Rows landed on request, row caches, stored answers | in-process, or none | at `land_source_table`, `place_rows`, and the fill and row-filter writers that go to the store directly |
| View refresh | a claim on the view (`mv/coordination.py:247`) | around the refresh, `mv/refresh.py` |
| View built from a statement's rows, change refresh | through the refresh's claim or none | same place |
| Entity builds | none on the store (`entities/runner.py:548-624`) | around the build |
| Sealing a snapshot | none (`events/snapshots.py:105`) | around the write |
| Reconciling landed tables and views at boot or after a model change | none (`federation/runtime.py:848`, `:1002`) | around each table; it may drop and create one |
| Index builds | an index lock | around the build |
| A SingleStore pipeline | the store writes by itself (`push_wiring.py:706`) | stopped for the last round; its table is always copied again |

`StoreGate` is one object on the organization's runtime. A writer enters it with the table it is about to write and leaves it when the write has ended. With no move running it does nothing more than count.

A refresh or an entity build enters once and then calls write faces that enter too. An entry made inside another passes at once, whatever the phase. Otherwise the inner one would wait for a phase that cannot come until the outer one ends.

### How other processes take part

Each process that writes the store holds one shared advisory lock on the platform database for as long as it serves the organization, on the same session the replica locks use. The lock's name holds the move's *phase number*. The state store's new `store_move` row holds the current phase, and its change reaches every node through the stamp watcher that already follows the state store (`model_reload.py:836`).

A phase changes in three steps. The move writes the next number. Each node sees it, lets its writes in progress end, gives up the lock of the old phase and takes that of the new one. The move asks for the old phase's lock exclusively, and has it once every node has gone over. A node that died holds nothing. With no move running, a write pays for no round trip.

A node can also lose its session while one of its writes is still running, and the lock is then free too early. So a writer leaving the gate confirms that its session is the one it entered with. If it is not, it reads the phase again. An unchanged phase means the write stands. After a change the write may have reached the old store too late to be copied, so it is made again in the store the region names.

A history log is the exception, since a second append would record the same refresh twice. The writer first looks in that store for the stamp it wrote, and appends only when it is absent.

| Phase | What writers do |
|---|---|
| none | write |
| copying | write, and note the table before and after in the state store (`store_move_table.begun`, `.ended`, and the node) |
| last round | wait at the gate; reads go on |
| switched | write to the store the region now names |

### Rounds

The copy starts only once every writer is noting. For each table the move reads `begun` and `ended`, copies, checks and records the hash with the count it read. The copy is good while `begun` and `ended` both still equal that count. Any other table goes into the next round. A writer that died in the middle leaves the two unequal for good. In the last round nobody is writing, so there the move sets `ended` to `begun` for every table before it reads them, and copies each one it had to settle.

A round that copies as many rows as the one before it has stopped gaining. The move then reports, and repeats a round now and then as tables change, until the administrator asks for the switch. That begins the last round. Writers wait, the remaining tables are copied and checked, and the switch follows at once.

The move holds an advisory lock of its own for as long as it runs. When its process dies, the next process that does background work takes that lock and reads the model before anything else. If the region already names the new store, the switch has happened: it goes forward to step 3 of section 7, and nobody writes to the old store again. Otherwise it sets the phase back to *copying*, so that writers go on, and continues from the hashes recorded.

An append-only history log can often be extended by its new rows alone. Its stamps are not always the time of the append, though: a calendar view stamps the end of its window (`mv/refresh.py:407`), so a later append can carry an earlier stamp. The writer's note therefore says whether it only appended, and the lowest stamp it wrote. When every append since the last copy is above the highest stamp copied, the move reads past that stamp and appends. The log's hash is the sum of its rows' hashes, so it is extended the same way.

In any other case the log is copied whole. Its row count is compared on both sides in every round, so a gap shows while writers still run. All other tables are copied whole each time.

**What waits, and for how long.** Reads of anything already stored are answered throughout. A request that must first store rows waits with the writers. Rows from Kafka wait at the broker and a batch from a websocket waits in its listener. The last round lasts as long as copying the tables written since the round before. The move shows that time, taken from their previous copy, before it asks for the switch. A very large table under constant pushes is therefore the worst case.

Writers waiting on the old runtime's gate are bound to the old engine, so they cannot simply go on after the switch. A build, a refresh or an index build ends there and is asked for again, and the new runtime runs it. A request is answered by the new runtime from its start. Push listeners hand over as section 7 describes.

## 7. The switch

Writers are waiting and every table has passed its check. Two databases have to change: the records are in the first region's state store and the region is in the model. No transaction covers both, so the order is chosen for a crash between them `[design]`.

| Step | Written | After a crash here |
|---|---|---|
| 1 | In one state-store transaction, each carried replica's record: `built_store`, `definition_hash` and `built_columns` become the new engine's, and a new column `also_built` holds the old three together. Each asks for its indexes again, and so does each view (`mv_build_state.index_state`). | The region still names the old store, and the records are valid there through `also_built`. Writers go on under the old store as section 6 says. A replica built there meanwhile is recorded for the old store alone, so the next last round finds it and copies it. |
| 2 | In one model transaction, the first region's `engine`, `replicas` and `views`, and the mark that it is moving (section 9) is taken off. This is the switch. | Done. The process that takes over finds the new store in the model and goes on from step 3. It never returns to *copying*, which would let a node that has not gone over write to the old store. |
| 3 | The phase becomes *switched*. Each node of the first region builds its runtime on the new lane and opens its gate. | Nodes that have not gone over still answer from the old store, and hold no lock to write with. |
| 4 | Once the old phase's lock is free, `also_built` is cleared. | Harmless; repeated at the next start. |

A node reads the record as it is for its own store: the main columns when `built_store` is its store, and the three in `also_built` when that names it. Both `exists_in` and `needs_build` are answered from there, so neither engine is shown the other's column types. A replica the new engine builds after step 2 leaves `also_built` as it is, so a node still on the old store goes on serving the rows it had. A view's build record names no store (`mv_build_state`, `provisa/core/schema_org.py:1579`), so a carried view reads as built on either side. Its change cursor comes from its own function and its row ledger from its rows (`mv/change_refresh.py`, `mv/delta.py`), and both stay true. Only its indexes are asked for again.

Step 4 has to clear `also_built`. With it left, someone who pointed the region back by hand would be served rows as old as the switch.

Before step 1 the move compares the region's grant with the one it started from, and a changed grant stops the switch. Step 2 compares again in its own transaction.

The two regions name one store after the switch. Their tables do not meet there, since the second region's own schemas carry its id.

**A node following the switch.** After a model reload, a node compares its lane with the one the model now names, and builds its runtime again when they differ. `rebuild_org_runtime` serves from the old runtime until the new one is ready. One thing has to change for push listeners. Today the old runtime's listeners are cancelled when it retires (`push_wiring.py:1300`), which would lose a websocket batch that was waiting. For a lane change, the new runtime's listener connects first. Then the old one is told to stop, its waiting batch is landed through the new engine, and it ends. Changes are applied by key, so one received twice does no harm.

A SingleStore pipeline's topic goes on from the offsets the pipeline had reached, carried as a demo's are (`provisa/kafka/landed_offsets.py:158`).

Nodes of *other* regions hold the first region's store address too (`region_stores.py:308`). They compare it in the same way and bind it again.

**Cache and state keys.** They carry the organization and the region's id (`provisa/cache/tenancy.py:72`, `replica_locks.py:66`, `replica_hot.py:172`), and none carries the store. The id is unchanged and those stores stay, so every key goes on being found.

**What nobody notices.** Table names, grants, rules, homes and queries are in the model, and the switch writes only the first region's row there. Clients keep their address and their session, since the nodes are the same nodes. A cursor open across the switch finishes on the old runtime.

## 8. Taking the switch back

**Before step 2** there is nothing to undo. Cancelling a move sets the phase back and takes the mark off the region. Writers go on, and the tables the move created in the second store are dropped. After a failed check the copies stay, with the report. Starting again copies only the tables that differ.

**After step 2** the old store holds every row up to the switch, and the new one alone holds what came later. Pointing the region back by hand would lose those later rows.

Undo is the same move in the other direction. The old store is given to the second region again, which needs a new grant if the switch removed it, and the same residency right is asked. Its tables are already there, their hashes are recorded, and nobody has written to them since. So the move reads each table of the new store and copies only those whose hash has changed. An undo within the hour costs one reading of the new store and a copy of whatever arrived in that hour.

The move never drops the old store. That is a separate act for whoever owns it.

## 9. Asking for a move, and the two rules in the way

A move has three acts `[design]`: it is opened, started and switched.

**Opening** grants the second region and marks the first one as moving, in one model transaction. The mark is a field of the region's grant, `moving_to`, holding the second region's id. It has to be there first for two reasons. The rules below are asked as the second region is granted, so they must already know. And a role can be given the data residency right for a region only once the organization has it (`regions.py:224`). Nothing is copied by opening.

**Starting** asks for the right. The move lists the tables and views whose home is the first region and asks `require_change` about each, from the first region to the second. All refusals are collected, so the answer names every table. This comes before the second engine is connected. A table with no home needs no right. The tables' homes are never written.

**Homed tables on a store other regions cannot read.** A team with homed tables on an embedded DuckDB store cannot add a second region today, since the second would have no way to read them (`regions.py:255`). That is this requirement's own scenario. The rule is not asked between a region and the one its `moving_to` names. Until the switch, a query for such a table on a node of the second region is refused by name, as main refuses it when a home region cannot be reached (`region_stores.py:293`). A third region is held to the rule throughout.

The switch takes the mark off, so the rule applies again in that same transaction. Either the new stores satisfy it, or the switch also removes the second region from the grant, after which there is no other region to ask about. The move says before the switch which of the two it will be.

**Embedded ClickHouse.** The rule at `regions.py:308` counts the regions the platform declares, so an organization on an embedded ClickHouse engine is refused as soon as a second one is declared, before any move could be opened. It has to count the regions the *organization* selects, leaving out the one its `moving_to` names. The reason for the rule is that other regions drop an organization's data by address when it is deleted. A node that cannot open the store therefore refuses the deletion and names the region whose nodes can.

As the destination, embedded ClickHouse is admitted when the switch removes the second region. It is written by the first region's node, so no node of the second region may have it open.

## 10. The pieces

Each piece is one job on its own branch from `main`, and each can land alone. Nothing calls M4, M5 or M7 until M8 lands. M3 adds a mark no region carries until a move is opened, and changes the embedded ClickHouse rule for every organization (section 9). M1 changes only deployments that declare `default`. M2 acts only when a region's stores change under a running node, which today needs a restart. M6 counts and does nothing else while no move runs. Pieces that share a file run one after the other.

| Job | What it does | Files | After | Proved by |
|---|---|---|---|---|
| M1 | The implicit region can be declared as `default` and nothing is renamed | `core/process_region.py`, `core/regions.py`, `core/region_stores.py`, `core/repositories/region.py`, `api/app.py`, and the other modules that compare with `DEFAULT_REGION` | none | unit: every schema and key name equal before and after; integration: a DuckDB organization with data, declared, answers the same with no build |
| M2 | A running node follows a region whose engine or store changed; listeners hand over | `api/model_reload.py`, `api/app.py`, `api/org_runtime.py`, `core/region_stores.py`, `events/push_wiring.py` | M1 | integration: two nodes, the region re-pointed, both answer from the new store with no restart; a websocket batch sent during it is landed |
| M3 | The `moving_to` mark, the two rules that read it, and the lane of the region it names, with that engine at its own address | `core/regions.py`, `core/repositories/region.py`, `core/schema_org.py`, `core/region_purge.py`, `api/admin/regions_router.py`, `core/region_stores.py`, `core/request_context.py`, new `federation/store_move/lane.py` | M2 | unit: a marked region passes both rules against the region it names and fails them against a third; with the first engine bound, the second engine reports the second address |
| M4 | List, copy and check a store: DuckDB, PostgreSQL | new `federation/store_move/{inventory,copy,check}.py`, `federation/materialize_broker.py`, `federation/replica_guard.py`, `events/content_hash.py` | M3 | integration, both directions: each row of section 4 present and equal; one changed value is reported by table, column and key; a table larger than the memory allowed is read from an embedded file while queries go on |
| M5 | The same for the other stores | tests, and the write faces where one fails | M4 | one targeted run from and to PostgreSQL for each of embedded ClickHouse, ClickHouse server, Trino, MySQL, SQL Server, Oracle, SingleStore, Snowflake, BigQuery, Databricks and Fabric |
| M6 | The gate, its phases and its notes | new `federation/store_gate.py`, `federation/replica_locks.py`, `federation/runtime.py`, `federation/replica_builds.py`, `federation/row_filter.py`, `api_source/fill_cache.py`, `api_source/engine_cache.py`, `mv/refresh.py`, `mv/governed_build.py`, `mv/change_refresh.py`, `entities/runner.py`, `events/snapshots.py`, `core/schema_org.py`, `core/store_sides.py`, `core/config_stamp.py` | none | unit: every writer of section 6 noted and held, a nested entry passes, and a check that no module writes the store outside the gate; integration: two processes, one killed mid-write, one that loses its session mid-write |
| M7 | Records valid in two stores; rounds, last round, switch, undo, cancel, start again after a crash | `federation/replica_state.py`, `core/schema_org.py`, `api/demo_replicas.py`, new `federation/store_move/{move,switch}.py`, `federation/replica_runner.py` | M2, M4, M6 | integration: a crash after each step of section 7, the one after step 2 going forward only; a calendar view's log with an append stamped before the last; a load-once table readable at every moment; the first refresh of each kind of history view after the switch appends to its log; undo with rows pushed after the switch |
| M8 | Asking for a move: open, start with the residency check, switch, the report | new `api/admin/store_move_router.py`, `security/residency.py`, `cli_platform_admin.py` | M7 | integration: refused without the right, every table named, second store empty |
| M9 | The same on the platform's Regions page | `provisa-ui/src/components/admin/PlatformRegionsTab.tsx`, `GrantEditor.tsx`, `provisa-ui/src/api/regions.ts` | M8 | UI unit tests; renders at 1280 and 1900 |
| M10 | The requirement's scenario from end to end, and the user page | `tests/features/`, `tests/steps/`, `docs/regions.md` | M8 | the scenario: DuckDB to PostgreSQL, rows pushed while it runs |

M1 and M6 can start together. M6 touches the most files and changes no behavior while no move runs. If it proves too large for one session it splits by writer, the gate itself with the runtime's write faces first. M5 may split by store. Its runs create what they bill for, delete it and read it back. MariaDB, TiDB, Db2, Redshift, Greenplum, CockroachDB, YugabyteDB, openGauss, Vertica, Exasol, SAP HANA, MonetDB, Firebird and Synapse get no run of their own. They use the write faces the others prove, and the check on every move is what stands behind them.

## 11. Decisions taken here, to confirm

Each is applied above as recommended.

1. **Which stores the switch changes.** Recommended: engine, replicas and views. State, record and cache stay, so no build record or audit row is moved. The other choice moves all six, which adds a copy of live control-plane tables to every move.
2. **When the switch happens.** Recommended: the copy runs and reports, and the administrator then asks for the switch. Writers wait only from that moment. The other choice switches by itself as soon as the check passes.
3. **Writers in the last round.** Recommended: they wait and nothing is refused. The other choice writes every change to both stores during the copy. It shortens the wait and adds a second write to each landing.
4. **The two region rules during a move.** Recommended: a region marked as moving is not held to them against the region it moves to, and the embedded ClickHouse rule counts the organization's own regions, as section 9 says. The second part holds for every organization at all times, so it amends REQ-1922. The other choice keeps them as they are, and an organization with homed tables on embedded DuckDB, or with an embedded ClickHouse engine, cannot use this feature.
5. **Who may ask.** Recommended: opening and switching belong to whoever may change an organization's regions today, the platform administrator. Starting also takes the data residency right for every homed table. The other choice lets an organization's administrator do all three.
6. **The id of the declared implicit region.** Recommended: `default`, and a node launched with no `--region` serves it. The other choice asks for a name and renames every schema and key.
