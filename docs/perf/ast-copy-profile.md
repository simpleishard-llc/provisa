# SQLGlot tree copies on the request path

Measured 2026-12-10 on commit `a6070a937d` (sqlglot 30.29.0). Measurement only; no product code
was changed.

## Method

`scripts/perf/ast_copy_profile.py` plans each mini benchmark query (`demo/named/perf/bench/queries.py`,
the set `mini.sh` runs) through each front door that has text for it: SQL as pgwire's simple query
(`govern_pgwire_plan`), GraphQL through `graphql_endpoint`, Cypher through `cypher_router.planned_read`.
That is 16 query/door cells. Each request runs the real compile, govern, route and transpile code and
stops at the statement handed to the driver: `bound_statement` for a DIRECT plan, `engine_statement`
for an ENGINE plan. It runs once per engine (`PROVISA_ENGINE` = duckdb, pg, trino), in process,
with no server.

What stands in for a running server:

- The model is the perf demo's `config.yaml`, registered by `_build_and_register_schemas` without a
  database.
- Each source has an unconnected driver, so single-source reads route DIRECT as they do on a server.
- The event loop's default executor is the inline one pgwire and Bolt use, so off-loop work stays on
  one thread.

Each request runs in one of two modes:

- **Cold:** kept plans, the routing cache and every provisa and sqlglot `lru_cache` are cleared
  before the request.
- **Warm:** one request primes the caches, then the measured requests follow.

Every copy is counted by wrapping `Expression.__deepcopy__`, the method `copy()`, `maybe_copy`, the
builders (`select`, `from_`, `alias_`), `transform(copy=True)` and `.sql()` (the generator copies by
default) all reach. Only the outermost call is counted and timed. Each cell gets 15 measured
requests, and the tables report the median request.

One extra request per cell is attributed. For each copy it records:

- the call site: the first frame outside sqlglot and `copy`;
- the sqlglot entry that asked for the copy;
- the pass: the innermost named Provisa function on the stack;
- the number of nodes copied;
- where the copied tree came from, one of three sources.

The three sources:

- **shared:** the tree existed before the request (a kept plan, a cached form). Copying it is
  required, since the request must not change it.
- **owned-kept:** the request built the tree and something outside the request still holds it
  afterwards (a kept plan, a cache entry). The copy protects a tree that is about to be kept.
- **owned-discarded:** the request built the tree and nothing holds it once the request ends. The
  copy protected a tree that nothing reads again. This is the avoidable part. It is an upper bound:
  a pass can still read the source after the copy within the same request, so some of these copies
  are needed.

"Avoidable ms" is copy time multiplied by the share of attributed copy time that was
owned-discarded. A cProfile pass over the same requests checks the copy share (cumulative
`__deepcopy__` time against planning time; it runs higher under the profiler's own overhead).

Reproduce:

```bash
.venv/bin/python scripts/perf/ast_copy_profile.py run-all --out-dir OUT --reps 15
.venv/bin/python scripts/perf/ast_copy_profile.py report OUT/duckdb.json OUT/pg.json OUT/trino.json
```

## Findings

1. **A cold request makes 62–195 copies of 633–4,262 nodes, which take 1.2–6.5 ms, or 2.7–15.8% of
   planning.** The front-door means are 2.9–3.2 ms per cold request on every engine. Joins and
   Cypher's cross-engine reads copy the most.
2. **Avoidable copying is 0.4–4.1 ms per cold request.** The per-door mean is 1.2–2.0 ms, about
   half of all copying. No shared tree is copied on a cold request.
3. **A warm request makes almost no copies on duckdb and pg.** A SQL or Cypher request makes none.
   A GraphQL request makes one, `GraphQLPlan.prepared_copies` deep-copying the kept compiled
   fields (0.01–0.1 ms), which is required.
4. **On trino a warm request still makes 4–10 copies, 0.12–0.8 ms, 27–41% of its 0.45–2 ms
   planning.** `transpile.py:2469 Lowered.bound` copies the kept tree for every request whose
   bind style writes values or carries a tree. `bind_style.py:505 _statement_text` then writes that
   copy with `generate(copy=True)`, copying it again and discarding the result (0.17 ms per
   request). `pg_forms_geometric._routines_head_sql` adds several small `.sql()` copies.
5. **The plan-cache key re-parses and copies the statement twice: 17% of cold copy time, almost all
   of it avoidable.** `compiled_query_cache.sql_shape_digest` calls `stage_trace.redact_sql`, which
   parses the text, copies it in `transform(_blank_literal)` (`stage_trace.py:61`, transform's
   default `copy=True`), then copies the transformed tree again in `.sql()` (`stage_trace.py:66`).
   Both trees are dropped at once. `prepared._shape_digest_from_tree` (`prepared.py:190`) does
   `tree.copy().transform(...)`: the explicit copy is needed, and the transform's own copy of that
   copy is the avoidable half.
6. **`.sql()` asks for 40% of all cold copy time** (940 copies). The generator copies the tree it
   writes unless `copy=False` is passed. About half is avoidable: the tree written is often dropped
   right after, as in `_optimize_and_route_cached`'s cache guard (`_pipeline.py:1179`, which writes
   the routed tree only to compare it with the shape text) and `transpile.py:2302 _statement`.
   The other half writes a tree that is then kept: `_kept_lowering_text` (`_pipeline.py:828`),
   `govern_statement` (`_pipeline.py:2439`) and `_engine_forms` (`_pipeline.py:7219`).
7. **Builder defaults in stage 2 make 2,340 small copies over all cold cells and engines, all discarded.**
   `stage2._governed_relation` builds each governed relation with `exp.select(...).from_(source)`
   and `exp.alias_(...)`, whose default `copy=True` copies trees the function built a line earlier
   (`stage2.py:1244`, and 1,710 `alias_` copies at `stage2.py:1197`). 12.2 ms over all cold cells and engines,
   about 0.25 ms per request.
8. **The V-rule check copies the whole statement for the DAG check** (`sql_validator.py:466`,
   `_check_dag(tree.copy(), ...)`): one full copy per validation, 120 copies, all discarded. The
   comment there states why: `_check_dag` prunes joins in place, and the later checks must see the
   statement as written. A pruning check that does not change its input would make this copy
   unnecessary.
9. **Routing copies the kept lowering once per cold request** (`_pipeline.py:1101 _routed_tree` and
   `_pipeline.py:3530`). The comments there tie it to the rules that every rewrite works on the statement tree and that compiled plans and routing decisions are cached per org: `_optimize_and_route`
   changes the tree it is handed, and the source is kept. These are owned-kept and required as the
   code stands.

## Results

The tables below are the script's `report` output for the run above.

### Engine `duckdb` (commit a6070a937d, 15 reps)

| query | door | route | mode | plan ms | copies | nodes copied | copy ms | copy share | shared / kept / discarded | avoidable ms |
|---|---|---|---|---|---|---|---|---|---|---|
| point_lookup | sql | DIRECT | cold | 25.49 | 92 | 1175 | 1.936 | 7.6% | 0 / 23 / 69 | 1.079 |
| point_lookup | sql | DIRECT | warm | 0.21 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| point_lookup | graphql | DIRECT | cold | 30.17 | 67 | 1123 | 1.730 | 5.7% | 0 / 14 / 53 | 0.998 |
| point_lookup | graphql | DIRECT | warm | 0.42 | 1 | 21 | 0.018 | 4.2% | 1 / 0 / 0 | 0.000 |
| point_lookup | cypher | DIRECT | cold | 43.57 | 107 | 1763 | 2.241 | 5.1% | 0 / 25 / 82 | 1.524 |
| point_lookup | cypher | DIRECT | warm | 0.31 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| large_scan | sql | DIRECT | cold | 26.33 | 69 | 1437 | 2.080 | 7.9% | 0 / 18 / 51 | 1.137 |
| large_scan | sql | DIRECT | warm | 0.27 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| single_source_aggregation | sql | ENGINE | cold | 48.30 | 83 | 919 | 1.831 | 3.8% | 0 / 25 / 58 | 0.740 |
| single_source_aggregation | sql | ENGINE | warm | 0.27 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| single_source_aggregation | graphql | ENGINE | cold | 45.88 | 69 | 775 | 1.277 | 2.8% | 0 / 17 / 52 | 0.411 |
| single_source_aggregation | graphql | ENGINE | warm | 0.44 | 1 | 15 | 0.014 | 3.2% | 1 / 0 / 0 | 0.000 |
| single_source_aggregation | cypher | ENGINE | cold | 57.67 | 96 | 1263 | 1.668 | 2.9% | 0 / 28 / 68 | 0.581 |
| single_source_aggregation | cypher | ENGINE | warm | 0.36 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| federated_join | sql | ENGINE | cold | 56.02 | 138 | 2335 | 5.046 | 9.0% | 0 / 24 / 114 | 2.186 |
| federated_join | sql | ENGINE | warm | 0.39 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| federated_join | graphql | ENGINE | cold | 69.74 | 131 | 4006 | 5.986 | 8.6% | 0 / 23 / 108 | 2.163 |
| federated_join | graphql | ENGINE | warm | 0.86 | 1 | 129 | 0.105 | 12.1% | 1 / 0 / 0 | 0.000 |
| large_federated_join | sql | ENGINE | cold | 57.62 | 138 | 2335 | 5.157 | 8.9% | 0 / 24 / 114 | 2.242 |
| large_federated_join | sql | ENGINE | warm | 0.39 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| neo4j_materialize_cold | sql | ENGINE | cold | 44.84 | 76 | 633 | 1.193 | 2.7% | 0 / 20 / 56 | 0.497 |
| neo4j_materialize_cold | sql | ENGINE | warm | 0.25 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| neo4j_materialize_warm | sql | ENGINE | cold | 44.61 | 76 | 633 | 1.190 | 2.7% | 0 / 20 / 56 | 0.484 |
| neo4j_materialize_warm | sql | ENGINE | warm | 0.25 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| cypher_single_source | sql | ENGINE | cold | 52.93 | 117 | 1749 | 4.046 | 7.6% | 0 / 24 / 93 | 1.723 |
| cypher_single_source | sql | ENGINE | warm | 0.33 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| cypher_single_source | cypher | ENGINE | cold | 65.11 | 138 | 2161 | 2.779 | 4.3% | 0 / 27 / 111 | 0.889 |
| cypher_single_source | cypher | ENGINE | warm | 0.41 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| cypher_cross_engine | sql | ENGINE | cold | 58.88 | 149 | 2963 | 6.104 | 10.4% | 0 / 23 / 126 | 2.931 |
| cypher_cross_engine | sql | ENGINE | warm | 0.43 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| cypher_cross_engine | cypher | ENGINE | cold | 73.14 | 192 | 3603 | 4.739 | 6.5% | 0 / 26 / 166 | 1.912 |
| cypher_cross_engine | cypher | ENGINE | warm | 0.51 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |

Per front door (mean over its queries):

| door | mode | plan ms | copies | nodes copied | copy ms | copy share | avoidable ms |
|---|---|---|---|---|---|---|---|
| sql | cold | 46.11 | 104.2 | 1575 | 3.176 | 6.9% | 1.446 |
| sql | warm | 0.31 | 0.0 | 0 | 0.000 | 0.0% | 0.000 |
| graphql | cold | 48.60 | 89.0 | 1968 | 2.998 | 6.2% | 1.191 |
| graphql | warm | 0.58 | 1.0 | 55 | 0.046 | 7.9% | 0.000 |
| cypher | cold | 59.87 | 133.2 | 2198 | 2.857 | 4.8% | 1.226 |
| cypher | warm | 0.40 | 0.0 | 0 | 0.000 | 0.0% | 0.000 |

cProfile cross-check: `Expression.__deepcopy__` cumulative 2.455 s of 32.762 s planning (7.5%, under the profiler's own overhead), 26118 top-level calls.


### Engine `pg` (commit a6070a937d, 15 reps)

| query | door | route | mode | plan ms | copies | nodes copied | copy ms | copy share | shared / kept / discarded | avoidable ms |
|---|---|---|---|---|---|---|---|---|---|---|
| point_lookup | sql | DIRECT | cold | 21.65 | 92 | 1175 | 1.826 | 8.4% | 0 / 23 / 69 | 1.003 |
| point_lookup | sql | DIRECT | warm | 0.21 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| point_lookup | graphql | DIRECT | cold | 21.65 | 67 | 1123 | 1.550 | 7.2% | 0 / 14 / 53 | 0.903 |
| point_lookup | graphql | DIRECT | warm | 0.41 | 1 | 21 | 0.018 | 4.4% | 1 / 0 / 0 | 0.000 |
| point_lookup | cypher | DIRECT | cold | 34.92 | 107 | 1763 | 2.125 | 6.1% | 0 / 25 / 82 | 1.439 |
| point_lookup | cypher | DIRECT | warm | 0.30 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| large_scan | sql | DIRECT | cold | 22.95 | 69 | 1437 | 1.956 | 8.5% | 0 / 18 / 51 | 1.081 |
| large_scan | sql | DIRECT | warm | 0.27 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| single_source_aggregation | sql | ENGINE | cold | 21.12 | 80 | 944 | 1.717 | 8.1% | 0 / 18 / 62 | 1.045 |
| single_source_aggregation | sql | ENGINE | warm | 0.25 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| single_source_aggregation | graphql | ENGINE | cold | 20.37 | 62 | 787 | 1.440 | 7.1% | 0 / 9 / 53 | 0.920 |
| single_source_aggregation | graphql | ENGINE | warm | 0.42 | 1 | 15 | 0.013 | 3.2% | 1 / 0 / 0 | 0.000 |
| single_source_aggregation | cypher | ENGINE | cold | 31.27 | 93 | 1295 | 1.596 | 5.1% | 0 / 20 / 73 | 0.967 |
| single_source_aggregation | cypher | ENGINE | warm | 0.34 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| federated_join | sql | ENGINE | cold | 30.36 | 139 | 2423 | 4.728 | 15.6% | 0 / 21 / 118 | 2.885 |
| federated_join | sql | ENGINE | warm | 0.37 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| federated_join | graphql | ENGINE | cold | 39.39 | 124 | 4164 | 6.162 | 15.6% | 0 / 10 / 114 | 4.062 |
| federated_join | graphql | ENGINE | warm | 0.86 | 1 | 129 | 0.104 | 12.0% | 1 / 0 / 0 | 0.000 |
| large_federated_join | sql | ENGINE | cold | 29.92 | 139 | 2423 | 4.304 | 14.4% | 0 / 21 / 118 | 2.632 |
| large_federated_join | sql | ENGINE | warm | 0.37 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| neo4j_materialize_cold | sql | ENGINE | cold | 19.81 | 77 | 654 | 1.173 | 5.9% | 0 / 17 / 60 | 0.699 |
| neo4j_materialize_cold | sql | ENGINE | warm | 0.23 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| neo4j_materialize_warm | sql | ENGINE | cold | 20.27 | 77 | 654 | 1.165 | 5.8% | 0 / 17 / 60 | 0.704 |
| neo4j_materialize_warm | sql | ENGINE | warm | 0.24 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| cypher_single_source | sql | ENGINE | cold | 27.06 | 118 | 1816 | 3.250 | 12.0% | 0 / 21 / 97 | 2.030 |
| cypher_single_source | sql | ENGINE | warm | 0.32 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| cypher_single_source | cypher | ENGINE | cold | 38.28 | 139 | 2235 | 2.854 | 7.5% | 0 / 23 / 116 | 1.931 |
| cypher_single_source | cypher | ENGINE | warm | 0.41 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| cypher_cross_engine | sql | ENGINE | cold | 37.99 | 150 | 3082 | 6.008 | 15.8% | 0 / 20 / 130 | 3.826 |
| cypher_cross_engine | sql | ENGINE | warm | 0.43 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| cypher_cross_engine | cypher | ENGINE | cold | 46.09 | 193 | 3724 | 4.852 | 10.5% | 0 / 22 / 171 | 3.093 |
| cypher_cross_engine | cypher | ENGINE | warm | 0.51 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |

Per front door (mean over its queries):

| door | mode | plan ms | copies | nodes copied | copy ms | copy share | avoidable ms |
|---|---|---|---|---|---|---|---|
| sql | cold | 25.68 | 104.6 | 1623 | 2.903 | 11.3% | 1.767 |
| sql | warm | 0.30 | 0.0 | 0 | 0.000 | 0.0% | 0.000 |
| graphql | cold | 27.14 | 84.3 | 2025 | 3.051 | 11.2% | 1.962 |
| graphql | warm | 0.56 | 1.0 | 55 | 0.045 | 8.0% | 0.000 |
| cypher | cold | 37.64 | 133.0 | 2254 | 2.857 | 7.6% | 1.857 |
| cypher | warm | 0.39 | 0.0 | 0 | 0.000 | 0.0% | 0.000 |

cProfile cross-check: `Expression.__deepcopy__` cumulative 2.401 s of 18.901 s planning (12.7%, under the profiler's own overhead), 25938 top-level calls.


### Engine `trino` (commit a6070a937d, 15 reps)

| query | door | route | mode | plan ms | copies | nodes copied | copy ms | copy share | shared / kept / discarded | avoidable ms |
|---|---|---|---|---|---|---|---|---|---|---|
| point_lookup | sql | DIRECT | cold | 21.59 | 92 | 1175 | 1.800 | 8.3% | 0 / 23 / 69 | 0.987 |
| point_lookup | sql | DIRECT | warm | 0.20 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| point_lookup | graphql | DIRECT | cold | 21.79 | 67 | 1123 | 1.639 | 7.5% | 0 / 14 / 53 | 0.961 |
| point_lookup | graphql | DIRECT | warm | 0.39 | 1 | 21 | 0.017 | 4.4% | 1 / 0 / 0 | 0.000 |
| point_lookup | cypher | DIRECT | cold | 35.40 | 107 | 1763 | 2.185 | 6.2% | 0 / 25 / 82 | 1.445 |
| point_lookup | cypher | DIRECT | warm | 0.30 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| large_scan | sql | DIRECT | cold | 22.38 | 69 | 1437 | 1.937 | 8.7% | 0 / 18 / 51 | 1.062 |
| large_scan | sql | DIRECT | warm | 0.26 | 0 | 0 | 0.000 | 0.0% | 0 / 0 / 0 | 0.000 |
| single_source_aggregation | sql | ENGINE | cold | 44.76 | 85 | 981 | 1.803 | 4.0% | 0 / 22 / 63 | 0.842 |
| single_source_aggregation | sql | ENGINE | warm | 0.63 | 4 | 82 | 0.202 | 32.3% | 1 / 0 / 3 | 0.093 |
| single_source_aggregation | graphql | ENGINE | cold | 45.03 | 71 | 833 | 1.362 | 3.0% | 0 / 14 / 57 | 0.541 |
| single_source_aggregation | graphql | ENGINE | warm | 0.73 | 5 | 89 | 0.176 | 24.1% | 2 / 0 / 3 | 0.074 |
| single_source_aggregation | cypher | ENGINE | cold | 55.16 | 98 | 1338 | 1.758 | 3.2% | 0 / 25 / 73 | 0.701 |
| single_source_aggregation | cypher | ENGINE | warm | 0.70 | 4 | 106 | 0.195 | 27.8% | 1 / 0 / 3 | 0.088 |
| federated_join | sql | ENGINE | cold | 53.40 | 150 | 2516 | 5.124 | 9.6% | 0 / 27 / 123 | 2.326 |
| federated_join | sql | ENGINE | warm | 1.13 | 6 | 214 | 0.459 | 40.7% | 1 / 0 / 5 | 0.213 |
| federated_join | graphql | ENGINE | cold | 68.28 | 145 | 4262 | 6.491 | 9.5% | 0 / 18 / 127 | 2.856 |
| federated_join | graphql | ENGINE | warm | 1.99 | 10 | 510 | 0.804 | 40.5% | 2 / 0 / 8 | 0.299 |
| large_federated_join | sql | ENGINE | cold | 54.09 | 150 | 2516 | 5.138 | 9.5% | 0 / 27 / 123 | 2.348 |
| large_federated_join | sql | ENGINE | warm | 1.07 | 6 | 214 | 0.435 | 40.5% | 1 / 0 / 5 | 0.199 |
| neo4j_materialize_cold | sql | ENGINE | cold | 41.51 | 79 | 683 | 1.222 | 2.9% | 0 / 21 / 58 | 0.544 |
| neo4j_materialize_cold | sql | ENGINE | warm | 0.45 | 4 | 58 | 0.123 | 27.2% | 1 / 0 / 3 | 0.054 |
| neo4j_materialize_warm | sql | ENGINE | cold | 41.37 | 79 | 683 | 1.238 | 3.0% | 0 / 21 / 58 | 0.561 |
| neo4j_materialize_warm | sql | ENGINE | warm | 0.45 | 4 | 58 | 0.123 | 27.3% | 1 / 0 / 3 | 0.058 |
| cypher_single_source | sql | ENGINE | cold | 49.41 | 126 | 1886 | 3.333 | 6.7% | 0 / 26 / 100 | 1.532 |
| cypher_single_source | sql | ENGINE | warm | 0.89 | 5 | 161 | 0.349 | 39.2% | 1 / 0 / 4 | 0.159 |
| cypher_single_source | cypher | ENGINE | cold | 60.62 | 147 | 2307 | 2.886 | 4.8% | 0 / 29 / 118 | 1.069 |
| cypher_single_source | cypher | ENGINE | warm | 0.92 | 5 | 179 | 0.295 | 32.0% | 1 / 0 / 4 | 0.136 |
| cypher_cross_engine | sql | ENGINE | cold | 60.30 | 152 | 3201 | 6.173 | 10.2% | 0 / 28 / 124 | 3.229 |
| cypher_cross_engine | sql | ENGINE | warm | 1.38 | 8 | 298 | 0.551 | 39.9% | 1 / 0 / 7 | 0.296 |
| cypher_cross_engine | cypher | ENGINE | cold | 70.86 | 195 | 3848 | 5.210 | 7.4% | 0 / 31 / 164 | 2.248 |
| cypher_cross_engine | cypher | ENGINE | warm | 1.34 | 8 | 312 | 0.448 | 33.4% | 1 / 0 / 7 | 0.254 |

Per front door (mean over its queries):

| door | mode | plan ms | copies | nodes copied | copy ms | copy share | avoidable ms |
|---|---|---|---|---|---|---|---|
| sql | cold | 43.20 | 109.1 | 1675 | 3.085 | 7.1% | 1.492 |
| sql | warm | 0.72 | 4.1 | 121 | 0.249 | 34.7% | 0.119 |
| graphql | cold | 45.04 | 94.3 | 2073 | 3.164 | 7.0% | 1.453 |
| graphql | warm | 1.04 | 5.3 | 207 | 0.332 | 32.1% | 0.124 |
| cypher | cold | 55.51 | 136.8 | 2314 | 3.010 | 5.4% | 1.366 |
| cypher | warm | 0.82 | 4.2 | 149 | 0.235 | 28.8% | 0.120 |

cProfile cross-check: `Expression.__deepcopy__` cumulative 2.763 s of 32.153 s planning (8.6%, under the profiler's own overhead), 28300 top-level calls.


### Copies left on the warm path, engine `duckdb` (one request per cell)

| call site | sqlglot entry | source | copies | copy ms | cells |
|---|---|---|---|---|---|
| `provisa/api/data/graphql_plan.py:55 prepared_copies` | copy.deepcopy | shared | 3 | 0.189 | 3 |

### Copies left on the warm path, engine `pg` (one request per cell)

| call site | sqlglot entry | source | copies | copy ms | cells |
|---|---|---|---|---|---|
| `provisa/api/data/graphql_plan.py:55 prepared_copies` | copy.deepcopy | shared | 3 | 0.183 | 3 |

### Copies left on the warm path, engine `trino` (one request per cell)

| call site | sqlglot entry | source | copies | copy ms | cells |
|---|---|---|---|---|---|
| `provisa/transpiler/transpile.py:2469 bound` | sqlglot/expressions/core.py:copy | shared | 12 | 2.368 | 12 |
| `provisa/transpiler/bind_style.py:505 _statement_text` | sqlglot/generator.py:generate | owned-discarded | 12 | 2.047 | 12 |
| `provisa/api/data/graphql_plan.py:55 prepared_copies` | copy.deepcopy | shared | 3 | 0.178 | 3 |
| `provisa/transpiler/pg_forms_geometric.py:2515 _routines_head_sql` | sqlglot/generator.py:sql | owned-discarded | 43 | 0.133 | 12 |

### By sqlglot entry (how the copy was asked for), cold requests, all engines

| entry | copies | copy ms | share | shared ms | kept ms | discarded (avoidable) ms |
|---|---|---|---|---|---|---|
| sqlglot/expressions/core.py:sql | 940 | 55.13 | 39.6% | 0.00 | 28.76 | 26.37 |
| sqlglot/expressions/core.py:copy | 1631 | 53.11 | 38.2% | 0.00 | 38.86 | 14.25 |
| sqlglot/expressions/core.py:transform | 209 | 14.60 | 10.5% | 0.00 | 0.22 | 14.38 |
| sqlglot/expressions/query.py:from_ | 204 | 7.27 | 5.2% | 0.00 | 0.00 | 7.27 |
| sqlglot/expressions/core.py:alias_ | 1710 | 3.63 | 2.6% | 0.00 | 0.00 | 3.63 |
| sqlglot/generator.py:generate | 12 | 2.17 | 1.6% | 0.00 | 0.00 | 2.17 |
| copy.deepcopy | 18 | 0.89 | 0.6% | 0.00 | 0.00 | 0.89 |
| sqlglot/generator.py:sql | 86 | 0.69 | 0.5% | 0.00 | 0.00 | 0.69 |
| sqlglot/expressions/query.py:join | 45 | 0.61 | 0.4% | 0.00 | 0.00 | 0.61 |
| sqlglot/expressions/builders.py:cast | 192 | 0.51 | 0.4% | 0.00 | 0.00 | 0.51 |
| sqlglot/expressions/query.py:where | 18 | 0.34 | 0.2% | 0.00 | 0.00 | 0.34 |
| sqlglot/expressions/builders.py:select | 204 | 0.17 | 0.1% | 0.00 | 0.00 | 0.17 |
| sqlglot/expressions/query.py:group_by | 3 | 0.06 | 0.0% | 0.00 | 0.00 | 0.06 |
| sqlglot/expressions/core.py:column | 4 | 0.00 | 0.0% | 0.00 | 0.00 | 0.00 |

### By pass, cold requests, all engines

| stage | copies | copy ms | share | shared ms | kept ms | discarded (avoidable) ms |
|---|---|---|---|---|---|---|
| routing (compiled) | 230 | 27.66 | 19.9% | 0.00 | 19.94 | 7.71 |
| routing (sql) | 185 | 24.46 | 17.6% | 0.00 | 21.06 | 3.40 |
| plan-cache key (shape digest) | 231 | 23.75 | 17.1% | 0.00 | 1.90 | 21.85 |
| validation (V-rules) | 1146 | 16.02 | 11.5% | 0.00 | 3.92 | 12.10 |
| governance (stage2) | 2340 | 12.19 | 8.8% | 0.00 | 0.59 | 11.59 |
| driver statement (bound) | 103 | 9.45 | 6.8% | 0.00 | 7.15 | 2.29 |
| governance (statement) | 162 | 6.44 | 4.6% | 0.00 | 6.18 | 0.26 |
| engine physical form | 48 | 4.72 | 3.4% | 0.00 | 2.48 | 2.24 |
| governance (compiled) | 99 | 4.71 | 3.4% | 0.00 | 4.18 | 0.53 |
| sql front end | 54 | 3.23 | 2.3% | 0.00 | 0.00 | 3.23 |
| transpile (lowered statement) | 24 | 2.60 | 1.9% | 0.00 | 0.00 | 2.60 |
| cypher translate | 228 | 1.65 | 1.2% | 0.00 | 0.00 | 1.65 |
| graphql compile | 42 | 0.67 | 0.5% | 0.00 | 0.00 | 0.67 |
| kept plan (copy in) | 9 | 0.49 | 0.3% | 0.00 | 0.00 | 0.49 |
| entry statement | 12 | 0.43 | 0.3% | 0.00 | 0.43 | 0.00 |
| other (provisa/api/data/endpoint.py) | 9 | 0.40 | 0.3% | 0.00 | 0.00 | 0.40 |
| lowering to catalog-physical | 252 | 0.17 | 0.1% | 0.00 | 0.00 | 0.17 |
| other (provisa/compiler/stage2.py) | 48 | 0.10 | 0.1% | 0.00 | 0.00 | 0.10 |
| semantic naming | 54 | 0.04 | 0.0% | 0.00 | 0.00 | 0.04 |

### Avoidable copy time per cold request, ms (avoidable / all copying)

| query / door | duckdb | pg | trino |
|---|---|---|---|
| point_lookup/sql | 1.08 / 1.94 | 1.00 / 1.83 | 0.99 / 1.80 |
| point_lookup/graphql | 1.00 / 1.73 | 0.90 / 1.55 | 0.96 / 1.64 |
| point_lookup/cypher | 1.52 / 2.24 | 1.44 / 2.13 | 1.44 / 2.19 |
| large_scan/sql | 1.14 / 2.08 | 1.08 / 1.96 | 1.06 / 1.94 |
| single_source_aggregation/sql | 0.74 / 1.83 | 1.05 / 1.72 | 0.84 / 1.80 |
| single_source_aggregation/graphql | 0.41 / 1.28 | 0.92 / 1.44 | 0.54 / 1.36 |
| single_source_aggregation/cypher | 0.58 / 1.67 | 0.97 / 1.60 | 0.70 / 1.76 |
| federated_join/sql | 2.19 / 5.05 | 2.89 / 4.73 | 2.33 / 5.12 |
| federated_join/graphql | 2.16 / 5.99 | 4.06 / 6.16 | 2.86 / 6.49 |
| large_federated_join/sql | 2.24 / 5.16 | 2.63 / 4.30 | 2.35 / 5.14 |
| neo4j_materialize_cold/sql | 0.50 / 1.19 | 0.70 / 1.17 | 0.54 / 1.22 |
| neo4j_materialize_warm/sql | 0.48 / 1.19 | 0.70 / 1.17 | 0.56 / 1.24 |
| cypher_single_source/sql | 1.72 / 4.05 | 2.03 / 3.25 | 1.53 / 3.33 |
| cypher_single_source/cypher | 0.89 / 2.78 | 1.93 / 2.85 | 1.07 / 2.89 |
| cypher_cross_engine/sql | 2.93 / 6.10 | 3.83 / 6.01 | 3.23 / 6.17 |
| cypher_cross_engine/cypher | 1.91 / 4.74 | 3.09 / 4.85 | 2.25 / 5.21 |

### Top 15 call sites by copy time (all engines, doors, cold and warm)

| # | call site | copy ms | share | copies | nodes | pass | sqlglot entry | shared / kept / discarded | copy of a copy |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `provisa/observability/stage_trace.py:66 redact_sql` | 9.801 | 6.8% | 75 | 4650 | plan-cache key (shape digest) (75) | sqlglot/expressions/core.py:sql (75) | 0 / 0 / 75 | 75 |
| 2 | `provisa/pgwire/_pipeline.py:1179 _optimize_and_route_cached` | 8.734 | 6.1% | 48 | 3789 | routing (sql) (27), routing (compiled) (21) | sqlglot/expressions/core.py:sql (48) | 0 / 24 / 24 | 48 |
| 3 | `provisa/observability/stage_trace.py:61 _redacted_tree` | 8.396 | 5.8% | 75 | 4650 | plan-cache key (shape digest) (75) | sqlglot/expressions/core.py:transform (75) | 0 / 0 / 75 | 0 |
| 4 | `provisa/pgwire/_pipeline.py:828 _kept_lowering_text` | 7.213 | 5.0% | 48 | 3789 | routing (sql) (27), routing (compiled) (21) | sqlglot/expressions/core.py:sql (48) | 0 / 48 / 0 | 48 |
| 5 | `provisa/compiler/stage2.py:1244 _governed_relation` | 6.664 | 4.6% | 192 | 8382 | governance (stage2) (192) | sqlglot/expressions/builders.py:select (96), sqlglot/expressions/query.py:from_ (96) | 0 / 0 / 192 | 96 |
| 6 | `provisa/pgwire/_pipeline.py:1101 _routed_tree` | 6.451 | 4.5% | 48 | 3789 | routing (sql) (27), routing (compiled) (21) | sqlglot/expressions/core.py:copy (48) | 0 / 48 / 0 | 48 |
| 7 | `provisa/compiler/sql_validator.py:466 _violations` | 5.879 | 4.1% | 120 | 5052 | validation (V-rules) (120) | sqlglot/expressions/core.py:copy (120) | 0 / 0 / 120 | 120 |
| 8 | `provisa/transpiler/transpile.py:2520 _written_once` | 5.110 | 3.5% | 36 | 2807 | driver statement (bound) (36) | sqlglot/expressions/core.py:copy (36) | 0 / 36 / 0 | 36 |
| 9 | `provisa/transpiler/transpile.py:2302 _statement` | 4.822 | 3.3% | 36 | 2759 | engine physical form (14), transpile (lowered statement) (12) | sqlglot/expressions/core.py:sql (36) | 0 / 12 / 24 | 36 |
| 10 | `provisa/pgwire/_pipeline.py:2439 govern_statement` | 4.470 | 3.1% | 27 | 1896 | governance (statement) (27) | sqlglot/expressions/core.py:sql (27) | 0 / 27 / 0 | 27 |
| 11 | `provisa/transpiler/transpile.py:2469 bound` | 4.411 | 3.1% | 24 | 2008 | driver statement (bound) (24) | sqlglot/expressions/core.py:copy (24) | 12 / 12 / 0 | 0 |
| 12 | `provisa/transpiler/bind_style.py:505 _statement_text` | 4.212 | 2.9% | 24 | 2008 | driver statement (bound) (24) | sqlglot/generator.py:generate (24) | 0 / 0 / 24 | 24 |
| 13 | `provisa/compiler/prepared.py:190 _shape_digest_from_tree` | 3.966 | 2.7% | 54 | 1722 | plan-cache key (shape digest) (54) | sqlglot/expressions/core.py:copy (27), sqlglot/expressions/core.py:transform (27) | 0 / 27 / 27 | 54 |
| 14 | `provisa/pgwire/_pipeline.py:3530 <lambda>` | 3.950 | 2.7% | 27 | 1896 | routing (sql) (27) | sqlglot/expressions/core.py:copy (27) | 0 / 27 / 0 | 27 |
| 15 | `provisa/pgwire/_pipeline.py:7219 _engine_forms` | 3.699 | 2.6% | 15 | 1467 | routing (compiled) (15) | sqlglot/expressions/core.py:sql (15) | 0 / 10 / 5 | 15 |
