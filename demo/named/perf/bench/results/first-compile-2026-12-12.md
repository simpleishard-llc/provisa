# First compile: where the cost of a query Provisa has not seen goes (2026-12-12)

Requirement REQ-2403: an ad hoc query a worker has not seen costs about 26 ms more than its repeat (`cold-start-2026-12-11.md`, part (b)). This report finds where that time goes and ranks the fixes. No product change. Internal analysis.

## Summary

A statement the worker has not seen costs 19 to 22 ms more than its repeat, averaged over six forms, on GraphQL, SQL over HTTP and pgwire, and Cypher over Bolt alike. PostgreSQL's first prepare is 1.2 ms of it. The rest is Python work on the statement's tree.

sqlglot's parse and write are cheap once (0.18 ms and 0.11 ms on these statements). The cost comes from repetition. One SQL statement over HTTP is parsed whole twice, written whole about 10 times, copied whole about 14 times and walked 222 times, so its nodes are visited 11,800 times for a statement of about 40 nodes.

| Finding | Effect |
|---|---|
| The access rules rebuild their model indexes for every statement | 2.6 ms here (289 tables). With 3,000 tables of 300 columns, governing one new statement takes 102 ms, and 5.7 ms with the fixes measured here |
| A literal written in the text recompiles the statement | SQL 15 to 17 ms and Cypher 23 ms, against 2 to 3 ms for the same statement with a bound value |
| SPARQL rebuilds its vocabulary on every request, repeats included | 196 ms a request for `org_admin` on this model |
| A full garbage collection stops the worker for 430 to 660 ms | 7 times in about 2,700 requests of this stream |
| The compiled sqlglot build does not run this commit | Three changes made after the build script was written break it |

The proposed target is a new statement within 8 ms of its repeat at p50 on every surface, a changed value or literal within 1 ms of it, and no growth of more than 1 ms between a model of 10 tables and one of 3,000.

## Setup

| | |
|---|---|
| Instance | test: compose project `provisa-firstcompile-<pid>` on leased ports, the server's own control plane, PostgreSQL in that project. local-dev was not touched |
| Host | Apple M3 Pro, 12 cores, macOS (Darwin 25.6). Other test runs were stopped by the shared slot, though other jobs' editors and builds were not |
| Commit | `e601e522bb` |
| Model | the timed bench's config (`competitor_volume.provisa_tlc_config`): 289 registered tables with the built-in domains, 3,047 columns, 123 relationships. TLC trips 2024-01, 200,000 rows, and the zones |
| Server | `IsolatedServer`, one worker, DuckDB engine, direct path to PostgreSQL, Python 3.12.0, sqlglot 30.29.0 |
| Roles | `org_admin`, which has nothing to apply on these tables, and a role of the run's own with a row filter on trips, masks on `zone` and `store_and_fwd_flag`, one hidden column and access to one domain |

## Method

Each statement selects a subset of the trip columns no earlier statement used, which is how the bench's first-compile stream (`cc58a47ebe`) makes a new shape. Every form ran 16 statements for each role. Each statement was sent new, then repeated, then sent with another bound value and then with another literal in its text. The client connection stayed open, and every answer was checked to hold rows. Figures are medians over a form's statements, averaged over the forms.

Stage times come from timers placed around the product's own stage functions when the server starts, read after each statement over a control socket. A stage's time excludes the stages it calls, and background threads such as the audit writer are left out. The timers add 0.5 to 1 ms to a new statement. Parses, writes, tree copies and walks were counted in a separate pass, whose times are not used.

Fixes marked "measured" were put in place of the product's functions in the running server and timed on the same stream. The index, single-reading and column fixes gave the same governed SQL and the same refusals as the product on 36 statements each, refused ones included. The one exception is the column fix on a whole-row read (`SELECT a FROM t a`), which has to keep every column and is noted in the fix.

The in-process access-rule timings use generated models of 10, 300 and 3,000 tables with 10 and 300 columns, each table related to the one before it.

## New against repeat

Milliseconds at the client, new / repeat, `org_admin` first and the restricted role after the semicolon.

| Form | GraphQL | SQL, HTTP | SQL, pgwire | Cypher, Bolt |
|---|---|---|---|---|
| flat read | 13.8 / 2.8; 15.3 / 3.0 | 16.6 / 2.3; 15.3 / 2.3 | 16.3 / 1.8; 14.9 / 2.0 | 18.1 / 2.3; 16.2 / 2.0 |
| filter | 15.5 / 3.4; 18.0 / 4.2 | 18.2 / 2.5; 16.0 / 2.1 | 17.8 / 2.0; 17.8 / 2.4 | 18.6 / 2.2; 16.5 / 2.1 |
| join | 34.7 / 5.5; 32.2 / 3.5 | 24.1 / 2.5; 23.6 / 2.5 | 26.6 / 2.5; 24.7 / 2.4 | 23.2 / 2.5; 22.9 / 2.6 |
| three levels | 45.1 / 5.2; 44.8 / 5.0 | 31.7 / 3.0; 30.4 / 2.6 | 33.0 / 2.3; 32.6 / 2.7 | 29.1 / 3.0; 30.4 / 3.3 |
| aggregate | 18.3 / 8.5; 18.4 / 7.5 | 28.1 / 8.6; 27.0 / 8.9 | 28.6 / 9.1; 27.2 / 8.5 | 26.0 / 8.0; 24.6 / 8.3 |
| CTE and window | no such form | 36.0 / 12.7; 35.5 / 12.8 | 37.3 / 12.3; 36.3 / 12.5 | 26.3 / 5.9; 31.6 / 7.6 |
| mean extra cost of a new statement | 20.4; 21.1 | 20.5; 19.5 | 21.6; 20.5 | 19.6; 19.4 |

The aggregate and window repeats are PostgreSQL reading the trips. The restricted role costs the same as `org_admin`: the pipeline does the same work whether or not there is a rule to apply.

## Where a new statement's time goes

Milliseconds for a new statement, both roles, all forms.

| Stage | GraphQL | SQL, HTTP | SQL, pgwire | Cypher, Bolt |
|---|---|---|---|---|
| parse (the surface's own parser, then sqlglot) | 1.26 | 1.08 | 1.30 | 0.61 |
| resolve names: surface language to SQL tree | 0.49 | | | 1.25 |
| shape digests for the cache keys | 0.51 | 0.87 | 0.89 | 0.37 |
| view expansion | 0.88 | 0.88 | 0.85 | 0.73 |
| validate: the rules | 2.81 | 2.98 | 2.98 | 2.89 |
| validate: model indexes rebuilt | 0.29 | 2.63 | 2.65 | 2.77 |
| govern: relations, masks, row filters, text | 3.63 | 2.93 | 2.96 | 3.12 |
| lower: names to catalog, then to source | 1.79 | 1.32 | 1.33 | 1.27 |
| optimize and route, with the route cache and audit open | 3.59 | 2.58 | 2.58 | 2.71 |
| materialization and residency checks | 0.21 | 0.18 | 0.18 | 0.19 |
| generate: dialect lowering and source text | 2.20 | 1.50 | 1.50 | 1.43 |
| keep the plan | 0.26 | 0.06 | 0.07 | 0.14 |
| source call (first prepare and the read) | 3.43 | 4.64 | 4.63 | 3.58 |
| surface and result | 1.27 | 0.65 | | 1.38 |
| outside the timed stages | 2.85 | 3.99 | 5.03 | 2.18 |
| **wall** | **25.5** | **26.3** | **27.0** | **24.6** |
| repeat, wall | 5.0 | 5.5 | 5.3 | 4.3 |

The source call takes 1.2 ms longer new than repeated: that is PostgreSQL parsing and planning the statement for the first time. "Outside the timed stages" is the client, the transport and the result's column types. It is 1.1 to 1.9 ms on a repeat, and on SQL most of the rest is `result_shape._registered_type`, which parses every column's registered type again (1.0 to 1.4 ms, measured).

### Repeated work

Per new statement, `org_admin`, mean over the forms.

| | GraphQL | SQL, HTTP | Cypher, Bolt | Needed (estimate) |
|---|---|---|---|---|
| sqlglot parses | 1.6 | 20.2 (2 of the whole statement, 16.7 of column types) | 3.3 | 1 on SQL, 0 elsewhere |
| writes to text | 9 | 17 (10 whole) | 12 | 3: the source's text, the shape key, the audit text |
| tree copies | 29 (12 whole) | 49 (14 whole) | 52 (13 whole) | 3: governed, lowered, written |
| walks | 228 | 222 | 243 | about 20 |
| nodes visited | 16,000 | 11,800 | 13,300 | about 1,000 |
| hashes of a node | 17 | 1,005 | 977 | under 50 |

Copies cost 2.1 to 3.1 ms a statement and writes 2.0 to 2.8 ms. Each item below repeats work another stage did.

| Repeated work | Where | Repeats |
|---|---|---|
| The statement's text is parsed again to blank its literals for the validation cache's key | `compiled_query_cache.sql_shape_digest` through `stage_trace._redacted_tree` | `prepared._parse` |
| The same blanked shape is digested twice | `prepared._shape_digest_from_tree`, then `redact_sql` | each other |
| Two whole copies, and 4 walks, when the statement reads no view | `mv/view_read.py:semantic_trees` | nothing: the copies are dropped |
| Every rule judges the statement twice, as written and case-folded | `sql_validator._validate_sql` | the first reading, whenever no unquoted name has a capital |
| `_relation_names_by_scope` runs in three rules, `_scope_relations` 10 to 20 times in one | `sql_validator` | each other |
| Seven passes over the governed tree, one for each kind of reference | `stage2._govern_selects` | each other |
| Names qualified when lowering to the catalog, and again when lowering to the source | `sql_rewrite.normalized_tables` (6 walks) | each other |
| The governed, the catalog and the source statement are each written, then written again by the next stage for its own key | `govern_statement`, `_kept_lowering_text`, `_optimize_and_route_cached`, `_written`, `bind_style._statement_text`; on the compiled surfaces `_govern_compiled` and `_route_compiled` too | each other |
| A route decision kept for the shape right beside the kept plan that holds it | `routing_cache_key` | `_kept_route` |
| 13 walks, one for each construct asked after | `dialect_capabilities.constructs` | each other |
| A whole copy to rewrite `overlaps` where the statement calls none | `pg_syntax.overlaps_restored` | nothing: the copy equals the original |
| Every column type parsed from its registered text | `result_shape._registered_type` | the previous statement's parse of the same type |
| Cypher parsed as a write before it is parsed as a read | `bolt/session.py` | `parse_cypher` |

## The same statement with another value

Milliseconds at the client, both roles, over the forms that take a value.

| Surface | New | Repeat | Another bound value | Another literal in the text |
|---|---|---|---|---|
| GraphQL | 25.6 | 4.9 | 3.3 (flat, filter, aggregate); 21.9 (join, three levels) | not tested |
| SQL, HTTP | 25.2 | 5.2 | 2.9 | 15.6 |
| SQL, pgwire | 26.1 | 5.1 | 2.5 | 16.2 |
| Cypher, Bolt | 23.6 | 4.2 | 2.2 | 23.0 |

A bound value reuses the plan on every surface. GraphQL builds its SQL tree again for another variable value (0.5 ms and one write, as the values are in `PlanRequest`'s key) and then finds the governed plan. The joins' 21.9 ms is spent in PostgreSQL. The second zone has fewer trips, and the source call alone takes 17 ms.

A literal in the text recompiles. SQL keeps only the validation and the route, each by its shape, and does the rest again. Cypher does all of it again, because the translated statement's text carries the literal. SPARQL has no parameters, so any change recompiles it.

REQ-1877 (amended 2026-12-12) already requires one prepared query for each shape on every surface. By these figures it is worth 10 to 11 ms on SQL and 19 ms on Cypher. Reading the shape off the statement's tokens takes 0.06 ms, against 0.18 ms to parse it.

## Access rules

### What each piece costs by model size

In process, milliseconds, mean over six forms (41 nodes on average). Columns are tables x columns a table.

| | 10 x 10 | 10 x 300 | 300 x 10 | 300 x 300 | 3,000 x 10 | 3,000 x 300 |
|---|---|---|---|---|---|---|
| (a) `validate_sql`, as it is | 2.09 | 2.22 | 6.41 | 8.79 | 56.9 | 85.8 |
| (a) one reading where folding changes nothing | 1.13 | 1.19 | 3.30 | 4.49 | 31.3 | 42.9 |
| (c) indexes kept for the model version | 1.94 | 1.98 | 2.18 | 2.19 | 7.79 | 6.52 |
| (a) and (c) | 1.07 | 1.07 | 1.17 | 1.18 | 3.40 | 3.39 |
| (d) `govern`, `org_admin`, as it is | 1.04 | 12.7 | 1.04 | 12.8 | 1.03 | 13.0 |
| (d) only the columns read, from a relation kept for the role | 0.88 | 1.08 | 0.89 | 1.11 | 1.04 | 1.22 |
| (f) tables with nothing to apply left as they stand | 0.43 | 0.43 | 0.43 | 0.43 | 0.49 | 0.42 |
| (d) `govern`, restricted role, as it is | 1.31 | 15.2 | 1.27 | 15.7 | 1.25 | 15.6 |
| (d) only the columns read, restricted role | 1.14 | 1.29 | 1.11 | 1.33 | 1.25 | 1.45 |
| (f) deciding whether a table has nothing to apply, µs, once | 3.5 | 98 | 3.7 | 100 | 3.6 | 101 |

### (b) The rules' walks

For one new statement, mean over the six forms, counting both readings.

| Rule | Walks | Times the statement's nodes are visited | µs |
|---|---|---|---|
| column visibility (V003) | 36 | 22.6 | 590 |
| relationship rule (V002) | 4 | 0.6 | 465 |
| copy, read as parsed, fold | 10 | 10.0 | 446 |
| masked in XMLTABLE | 14 | 10.8 | 209 |
| masked in a predicate (V005) | 14 | 9.0 | 191 |
| unreadable shapes | 8 | 8.0 | 137 |
| server functions (V006) | 4 | 3.1 | 57 |
| domain access | 4 | 2.3 | 52 |
| registered relations (V001) | 2 | 2.0 | 45 |
| XML mappings | 2 | 2.0 | 32 |
| **all rules** | **98** | **70** | **2,224** |

Governing adds 45 more walks. The µs are for the 10 x 10 model with the walk counters on, so they compare the rules and overstate each by about a third.

### (c) The indexes

Milliseconds to build one once. `_violations` builds each once for a reading and `relationship_keys` twice, so a statement pays twice these, and four times `relationship_keys`.

| Index | 10 x 10 | 300 x 10 | 300 x 300 | 3,000 x 10 | 3,000 x 300 | Kept today |
|---|---|---|---|---|---|---|
| table by id | 0.001 | 0.031 | 0.030 | 0.341 | 0.346 | no |
| table by field | 0.002 | 0.053 | 0.059 | 0.615 | 0.662 | no |
| `relationship_keys` | 0.007 | 0.228 | 0.244 | 2.90 | 3.27 | no |
| `approved_joins` | 0.011 | 0.353 | 0.381 | 4.63 | 5.01 | no; `GovernanceContext.join_keys` holds the same joins |
| `computed_joins` | 0.029 | 1.05 | 1.11 | 11.0 | 11.3 | no |
| `registered_primary_keys` | 0.003 | 0.106 | 1.26 | 1.15 | 13.2 | no |
| the role's governance context | 8 | 17 | 155 | 104 | 1,632 | yes, for each role and model version |

With the indexes kept, 2.3 ms at 3,000 tables still grows with the model: `join_guard._unrelated_in` sorts every registered key into single and composite sets for each statement, and `tables_outside_relationships` builds the set of covered pairs. Both belong with the kept indexes.

### (d) The governed relation

`_governed_relation` builds every served column of a table for each reference and `keep_each_read` drops the ones nobody reads. At 10 columns this is nearly free to leave alone: 0.12 ms for a relation against 0.04 ms. At 300 columns the relation takes 1.21 ms to build (2.62 ms with masks), and the passes over it before the columns are dropped take the rest of the 12.7 ms. Copying the columns read from a relation kept for the role, table and model version takes 0.26 ms.

### (e) `govern_statement`'s texts and the validation cache

`govern_statement`, in process, milliseconds, `org_admin`.

| | 10 x 10 | 10 x 300 | 300 x 10 | 300 x 300 | 3,000 x 10 | 3,000 x 300 |
|---|---|---|---|---|---|---|
| new statement | 5.08 | 17.6 | 10.0 | 24.9 | 57.6 | 102 |
| new, without the validation cache | 4.63 | 17.1 | 9.17 | 23.7 | 56.7 | 101 |
| another literal, with the cache | 2.80 | 15.1 | 3.10 | 15.4 | 3.23 | 16.2 |
| another literal, without it | 4.62 | 17.1 | 9.15 | 24.0 | 56.8 | 101 |
| new, with (a), (c), (d) and no cache | 3.35 | 3.52 | 3.49 | 4.26 | 5.83 | 6.63 |
| the same with (f) | 2.72 | 2.71 | 2.96 | 3.38 | 5.35 | 5.65 |
| repeat | 0.04 | 0.06 | 0.06 | 0.08 | 0.06 | 0.06 |

The validation cache costs each new statement 0.4 to 0.9 ms for its key, never helps a repeat (the kept plan answers first) and pays only when the same text arrives with another literal. With (a) and (c) in place validation itself takes about 1.1 ms, so the cache saves 0.6 ms on that one case. Once a plan is kept for each shape it has no case left. It should go with that fix.

The cache also has a latent defect, described under "Defects found".

### (f) Nothing to apply

The decision reads the rules themselves: no mask, row rule, hidden or faked column, kept-mutation overlay, computed column, stored path, differing published name, member read or person mask. It takes 3.5 µs for a table of 10 columns and 0.1 ms for one of 300, once for each role, table and model version.

On the live server, milliseconds a new statement costs over its repeat, and the repeat:

| | `org_admin` SQL, HTTP | `org_admin` GraphQL | restricted SQL, HTTP | restricted GraphQL |
|---|---|---|---|---|
| as it is | 20.9 (repeat 5.0) | 19.4 (4.5) | 19.2 (5.1) | 21.1 (4.1) |
| with (f) alone | 15.8 (4.8) | 17.3 (4.3) | 19.0 (4.9) | 20.3 (4.1) |
| (a), (c), (d), no validation cache | 14.9 (4.8) | 17.0 (4.1) | 16.0 (4.9) | 17.8 (3.7) |
| all of them with (f) | 11.4 (5.0) | 15.6 (4.2) | 16.3 (5.2) | 18.2 (3.7) |

A table left as it stands also makes every later stage cheaper, since the statement it lowers, copies and writes has no subquery for that table. The repeat does not change. The restricted role gains nothing from (f), as it should.

Two conditions came out of the prototype. A statement that reads a whole row or a star over the table keeps its governed relation, because the source may hold columns nobody registered. The column visibility rule still judges every name.

## Competitors

The same GraphQL stream (flat and zone with trips, 200 new statements), milliseconds at the client, median and p95.

| Product | New | Repeat | Another value |
|---|---|---|---|
| Hasura v2.51.9 | 1.2 (2.8) | 1.0 (2.1) | 1.2 (2.3) |
| PostGraphile 5.2.2 | 2.4 (4.6) | 1.2 (1.9) | 1.3 (2.2) |
| Apollo Server 5.5.4 + Prisma 7.10.1 | 1.8 (3.0) | 1.5 (2.3) | 1.5 (2.3) |
| Provisa | 25.5 (32.5) | 3.5 (5.6) | 4.3 (6.4) |

A new shape costs Hasura 0.2 ms over its repeat, Apollo 0.3 ms and PostGraphile 1.2 ms. Provisa's costs 22 ms.

## SPARQL

SPARQL has a kept plan, and its repeats are still slow: 233 ms for `org_admin` and 43 ms for the restricted role. The compiler needs the role's vocabulary, and `sparql_router.vocabulary_for` builds it for every request. Building it asks each relationship for its `join` identity (`gql/label_map.py:RelationshipMapping.join`), which turns the relationship's expression into SQL text. The built-in `HAS_TABLE` relationships carry a `CASE` with one branch for each registered table, and it is written 144 to 160 times a request. The cost therefore grows with the square of the model.

Keeping the vocabulary for the role and model version (measured) takes an `org_admin` repeat from 223 to 27 ms and a new statement from 255 to 57 ms. Most of the 27 ms left on a repeat is translating the query to SQL (about 10 ms) and validating it at the entry (about 12 ms, half of it the model indexes of fix 4). Both run before the pipeline looks for the statement's kept plan.

## Garbage collection

Single requests took 400 to 930 ms longer than their neighbours in every long run, in whichever stage was running. Timing the collector's own callbacks found the cause. In about 2,700 requests, a third of them new statements, the generation-2 collections ran 7 times for 431 ms at the median and 663 ms at most. The boot freezes 1.4 million objects out of the collector's reach, and 1.7 million more had been allocated since, the kept plans' trees among them. The younger generations cost 0.5 ms a request.

## The compiled sqlglot build

`scripts/build_sqlglot_compiled.py` builds, and Provisa cannot run on its output at this commit. Each break came from a change made after the script was written:

| Break | Where | What it needs |
|---|---|---|
| `mypyc classes can't have __slots__` at import | `ProvisaPostgresTokenizer`, `transpiler/sqlglot_ext.py` | the class in a module the script does not compile |
| `interpreted classes cannot inherit from compiled` at import | `LoadExtension`, `federation/duckdb_extensions.py` | the class in `transpiler/sqlglot_nodes.py`, which is compiled |
| `cannot create weak reference to 'Select' object` on every query | `transpile._written_once`, `nf_extractor.kept_table_names`, `mv/aggregate_catalog._SHAPES` | the kept text and names held on the plan. mypyc has no option for weak references to a compiled class |

A scratch copy with the three worked around gives these figures, in process, microseconds, mean over the six forms on the 10 x 10 model.

| Step | Python | Compiled | Saved |
|---|---|---|---|
| parse | 183 | 46 | 75% |
| tokenize only | 55 | 14 | 75% |
| copy a tree | 66 | 43 | 35% |
| write a tree | 113 | 84 | 26% |
| `validate_sql` | 2,092 | 1,373 | 34% |
| `govern` | 1,035 | 636 | 39% |
| lower to catalog names | 465 | 281 | 40% |
| lower to the source's text | 1,185 | 868 | 27% |
| `govern_statement`, new | 5,080 | 3,090 | 39% |

On the live server, the same streams, `org_admin` (the restricted role is within 1.5 ms of these), milliseconds:

| Surface | New, Python / compiled | Repeat | Another literal | New over its repeat |
|---|---|---|---|---|
| GraphQL | 25.5 / 17.8 | 5.1 / 4.3 | | 20.4 / 13.5 |
| SQL, HTTP | 25.8 / 18.5 | 5.3 / 4.5 | 15.3 / 10.3 | 20.5 / 14.0 |
| SQL, pgwire | 26.6 / 20.2 | 5.0 / 4.9 | 15.6 / 11.5 | 21.6 / 15.3 |
| Cypher, Bolt | 23.5 / 17.2 | 4.0 / 3.6 | 23.0 / 16.9 | 19.6 / 13.6 |

The compiled build takes 6 to 7 ms off a new statement. The two builds ran about two hours apart on a shared machine, and the source call, which compiling does not touch, was 12 to 15% quicker in the compiled run. The build's own share is therefore nearer 4 to 5 ms. A SPARQL repeat for `org_admin` falls from 223 to 119 ms, which fix 1 makes moot.

## Fixes, ranked

The order weighs the saving against the size of the job. By saving alone fix 11 comes third, and it comes late because fixes 3 to 9 take away much of the work it speeds up.

Savings are per new statement on this model unless the row says otherwise. Savings overlap. Rows 4, 5, 6 and 10 were measured together at 6.0 ms for `org_admin` SQL, and at 9.5 ms with row 3 added.

| # | Fix | Saves | Measured | Files |
|---|---|---|---|---|
| 1 | Keep the SPARQL vocabulary for the role, model version and glossary version, and compute each relationship's `join` identity once. Then look for the kept plan before translating and validating | 196 ms a request for `org_admin` on new and repeat, 15 to 21 ms for the restricted role; the lookup about 20 ms more on a repeat | the vocabulary yes, the lookup no | `api/rest/sparql_router.py`, `gql/label_map.py` |
| 2 | One kept plan for each shape, literals bound (REQ-1877 as amended) | 10 to 11 ms SQL and 19 ms Cypher whenever only a literal changed | sized from the bound-value path | `pgwire/governed_plan.py`, `pgwire/_pipeline.py`, `compiler/prepared.py`, `api/rest/cypher_plan.py`, `api/data/graphql_plan.py` |
| 3 | Leave a table with nothing to apply as it stands (f) | 5.1 ms SQL, 2.1 ms GraphQL for `org_admin`; none for a restricted table | yes | `compiler/stage2.py`, the role context |
| 4 | Keep the validator's indexes and the join guard's key sets for each role and model version (c) | 2.6 ms here; 4.9 to 6.9 ms at 300 tables and 47 to 80 ms at 3,000 | yes, without the key sets | `compiler/sql_validator.py`, `compiler/join_guard.py`, the role context |
| 5 | One text and one copy for each tree: key the route, the lowering and the source text by the statement's shape instead of writing each tree for its own key; copy only before a change | 2 to 3 ms | no, summed from the repeated writes and copies | `pgwire/_pipeline.py`, `compiler/prepared.py`, `mv/view_read.py`, `transpiler/transpile.py`, `transpiler/pg_syntax.py` |
| 6 | Build a governed relation from only the columns read (d) | 0.2 ms here; 12 ms at 300 columns, 15 ms with masks | yes | `compiler/stage2.py` |
| 7 | Read a registered column type once | 1.0 to 1.4 ms, SQL only | yes | `compiler/result_shape.py` |
| 8 | Judge one reading when folding changes nothing (a) | 1.0 ms here; 26 to 44 ms at 3,000 tables before fix 4 | yes | `compiler/sql_validator.py` |
| 9 | One walk that collects scopes, relations and constructs for every rule (b) | about 1 ms | no, estimated from the rule timings | `compiler/sql_validator.py`, `compiler/stage2.py`, `transpiler/dialect_capabilities.py` |
| 10 | Remove the validation cache, after fixes 2 and 4 (e) | 0.4 to 0.9 ms | yes | `compiler/compiled_query_cache.py`, `pgwire/_pipeline.py` |
| 11 | Ship the compiled sqlglot | 4 to 7 ms today, less once the repeated work is gone | yes, with the three breaks worked around | `scripts/build_sqlglot_compiled.py` and the five modules above |
| 12 | Keep full collections off the request path: freeze again once the warm-up has run, and collect on an idle worker | the 430 to 660 ms pause, p99.9 only | the pause, not the fix | `api/app_startup.py` |

Fixes 1, 3, 4, 7 and 8 are small and independent. Fixes 4 and 8 both edit `sql_validator.py`, so they are one job or two in order. Fix 10 waits for 2 and 4, because until then the cache saves a changed SQL literal up to 85 ms on a large model.

### The security property each fix keeps

| # | Property | How the fix keeps it | Tests that hold it (`tests/unit/`) |
|---|---|---|---|
| 1 | A role finds only the vocabulary it may see | keyed by role and by model and glossary version, as the role context is | `test_sparql_vocabulary_endpoint`, `test_sparql_vocabulary_refs`, `test_sparql_open_pattern_rights` |
| 2 | A value that decides a rule or a route is never shared between statements | a literal a rule reads stays in the key, and a shape is kept only once proven independent of its values | `test_kept_governance`, `test_kept_governance_callers`, `test_governed_plan_stages`, `test_join_guard`. A test for the literal defect below has to be written |
| 3 | Every rule that applies is applied | decided in one place, from the rules themselves, where the governed relation is built, and never from a role's name or a flag. A table without a decision is governed, and so is one read as a whole row or through a star | `test_governance_by_construction`, `test_governed_relation_outputs`, `test_governance_published_names`, `test_star_column_visibility`, `test_stage2`, `test_stage2_complex` |
| 3 | What stays for such a role | registered tables only, the relationship rule unless exempt, the row cap, server-function refusals, the approval hook, write admission and the audit record run on the statement, outside the governed relation | `test_join_guard`, `test_list_cap`, `test_catalog_scan_row_cap`, `test_sql_validator_server_functions`, `test_abac_hook_extended`, `test_write_grants_admission`, `test_audit_pipeline` |
| 4 | A rule is judged against the current model | kept in the role context, which a model change already replaces | `test_join_guard`, `test_canvas_approved_joins`, `test_junction_composite_keys`, `test_registered_forms_kept`, `test_kept_governance` |
| 5 | The text that runs is the text that was governed | the tree is governed once and no stage writes into a kept tree | `test_governed_chokepoint`, `test_view_mark_pipeline`, `test_view_mark_unforgeable`, `test_routing_cache` |
| 6 | Masks, row filters and hidden columns hold for every column read | the kept relation is the one built today and columns are only left out of it. A whole-row read takes all of them | `test_governed_relation_read_columns`, `test_governed_relation_inline`, `test_governed_relation_read_through`, `test_masked_join_keys`, `test_faked_published_names` |
| 8 | An unquoted name is judged as the source will fold it | one reading only when folding the statement leaves it equal | `test_v003_identifier_case` |
| 9 | Each rule sees the same scopes as today | the rules stay separate and read one shared map | `test_governed_sql_engine_internals`, `test_star_visibility_pipeline` and the V-rule tests above |
| 10 | A refused statement is always refused | every new text is validated | `test_kept_governance`; `test_compiled_query_cache` goes with the cache |

Fixes 7, 11 and 12 decide no rule. Fix 11 has to pass the whole unit suite on the compiled build, as the same code judges the statement. None of the twelve decides a rule in two places.

## Rust

With the repeated work gone, a new statement needs about one parse (0.18 ms), three copies (0.2 ms) and three writes (0.35 ms). That is under 1 ms of tree mechanics in Python, and the compiled build takes it to about 0.4 ms.

| Work | Worth moving |
|---|---|
| Running the source statement and encoding its rows | Yes, and REQ-2404 has already moved it |
| Reading a statement's shape off its tokens, for the key of fix 2 | Perhaps. It takes 0.06 ms in Python and 0.02 ms with the compiled tokenizer, on every request, so it matters only to the warm path |
| Parse, copy and write of trees | No. The compiled sqlglot gives a quarter to three quarters of each for no second implementation. A Rust tree would have to be converted for every Python stage that reads it |
| Validating and governing | No. The rules would exist in two languages, or every stage that touches the tree would have to move at once. Their cost is repeated walks and rebuilt indexes, which fixes 3, 4, 6, 8 and 9 remove |
| Routing, residency and materialization checks | No. 0.2 ms, and they read live Python state |

## Proposed target for REQ-2403 first compile

For the model, host and stream above, on GraphQL over HTTP, SQL over HTTP and pgwire, and Cypher over Bolt:

| Measure | Now | Target |
|---|---|---|
| A new statement over its repeat, p50 | 19 to 22 ms | 8 ms |
| The same for a role with rules | 19 to 21 ms | 10 ms |
| Only a literal or a bound value changed, over a repeat that returns as many rows | 0 bound; 10 ms SQL and 19 ms Cypher in the text | 1 ms |
| Governing a new statement on 3,000 tables over the same on 10 | 53 to 97 ms | 1 ms |
| A repeat | 4 to 5 ms | not worse |
| Parses of the statement's text | 2 on SQL | 1 |
| SPARQL repeat, `org_admin` | 223 ms (27 ms with the vocabulary kept, measured) | 10 ms |

The measured fixes take `org_admin` SQL from 20.9 to 11.4 ms. Fix 7 (1.0 ms) and fix 5 (2 to 3 ms) bring it to about 8 ms, and the compiled build adds margin. For the restricted role the measured fixes reach 16 ms. Fixes 5, 7 and 9 should take it to about 12 ms, and the compiled build, at the fifth or more it saves today, to about 9 ms. Its target is 10 ms and is the less certain of the two. A further gain there needs the governed relation itself kept as a lowered tree.

## Defects found

1. **The validation cache ignores literals a rule reads (latent).** Its key blanks every literal, on the stated ground that validation never depends on one. `join_guard` does read them: a relationship with a constant source allows `... FROM a, b WHERE b.id = 1` when 1 is that constant. In process, `b.id = 2` is refused with V002 when it comes first and admitted after `b.id = 1` has passed. Nothing in the product registers such a relationship at this commit (`JoinMeta.source_constant` is never set from a registration), so no statement reaches it today. Fix 2 must not inherit it. A relationship on a JSON key is not affected, since the key stays in the shape (tested).
2. **A role's own CTE refused (seen in process only).** For a role without `*` domain access, `_pipeline.govern_statement` collects the statement's CTE names only when the role may call at least one command, so a role with none has its CTE refused as V000. The live server's built-in commands gave the test role one, and its CTE ran.
3. **SPARQL cannot select a masked column.** For the role that masks `zone`, a query that selects `?zone` and has no `FILTER` is refused with V005, "masked and may not appear in a WHERE or HAVING clause". The likely cause is the not-null condition a required triple pattern implies; it was not traced. SQL, Cypher and GraphQL return the mask for the same column.

## Raw data

The raw data stays on the machine that ran it, under `~/provisa-agent-logs/first-compile/`: `main/result.json` (every timing, stage and count, the competitors and the fix measurements), `extra/result.json` (SPARQL, the collector, the column-type and vocabulary measurements), `compiled/` and `access/` (the six model sizes). The measurement scripts are not committed.
