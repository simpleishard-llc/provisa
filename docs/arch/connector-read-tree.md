# Connector reads take the statement as a tree (REQ-913)

Proposed 2026-12-05. Line numbers are on `feat/ast913-bind-style-2` at `c1dd8e217e`, which holds
`refactor/ast913-integrate-3`.

## The problem

`connector_contract.Read.statement` is PostgreSQL text
(`provisa/federation/connector_contract.py:39-50`). The pipeline holds the statement as a tree and
writes it out for the contract. The connector that reads it parses it again.

| Producer | What it renders | Consumer and its parse |
|---|---|---|
| `_proxy_plan` (`pgwire/_pipeline.py:753-799`) | passes `governed_sql`, though it holds `governed_tree` | `QdrantContract.plan` parses it (`qdrant/contract.py:33`), lowers it, renders it (`:34`); `QdrantDriver.reason` parses that render again (`qdrant/direct.py:618`) |
| `land_direct_reads` (`api/data/materialization.py:664-668`) | `exec_tree.sql(dialect="postgres")` | `_mat_pipeline_table` (`:539-617`); the JDBC floor's `row_limit` parses it (`jdbc_source/table.py:128`). `CodeProxy` and the Qdrant search landing never read it |
| `_materialize_api_to_engine_cache` (`materialization.py:2166-2176`) | the same render | the same consumers |
| API, GraphQL remote, gRPC remote calls (`api_source/contract.py:58`, `graphql_remote/contract.py:45`, `source_adapters/grpc_remote_contract.py:43`) | `statement=""` | none; `Lands.plan` reads only the arguments |

The DIRECT path shows the same pattern one level down. The plan keeps the statement as a
`transpile.Lowered` tree (`_pipeline.py:331-353`, built at `:3812-3827`), and every driver gets a
`BoundStatement` rendered from it (`bind_style.py:164-250`). Two drivers parse that text back:

- `QdrantDriver.execute` (`qdrant/direct.py:625-628`), bind style `DOLLAR`.
- `CodeDriver.execute` (`codesource/direct.py:118-125`), bind style `INLINE`. `direct.read` parses
  the text (`:145`), then `_Read.of` hands it to `residual.nf_given` (`codehost/residual.py:454`)
  and `residual.read_context` (`:341`), and `residual.answer_reads` parses it a fourth time
  (`:599`).

The live-only part read does it too. `live_only.cut` builds a tree and keeps its render
(`federation/live_only.py:57-61`, `:228`). `read` then sends that text to `driver.reason`, which
parses it, and to `driver.execute`, which parses it again (`:240-243`). `qdrant.direct.route_reason`
(`qdrant/direct.py:898-907`) has no caller.

The REQ-913 guard scans none of the connector modules. Its roots
(`tests/unit/req_913_scan.py:96-104`) are `compiler`, `transpiler`, `pgwire`, `executor`,
`federation`, `mv`, `cypher`, `gql` and `sparql`.

## What crosses a process boundary today

- **A built code image.** `_Read.answer_in_image` (`codesource/direct.py:228-254`) sends a JSON
  frame (`codehost/front.py:94-96`) whose `residual` holds `sql` (DuckDB text), `dialect`, `table`,
  `schema` and the arguments as base64 Arrow IPC. The image's front end hands `residual["sql"]` to
  its own copy of `residual.answer` (`front.py:572-581`). The image pins `sqlglot==30.23.0`
  (`codehost/front_requirements.txt`); Provisa pins `sqlglot>=30.29,<30.30` (`pyproject.toml:34`).
- **The pgwire sidecar.** An engine that attaches a code source sends its own SQL over pgwire.
  `pgfront.Session.execute_sql` parses it (`codehost/pgfront.py:529`), `_bound` parses it again
  (`:429`), and `_read` passes the text to `nf_given`, `read_context` and `answer`
  (`:580-623`), each of which parses it.
- **A dev-mode worker** gets the function's arguments and its read context, a dict
  (`codesource/direct.py:262-272`). No SQL reaches it.

## Options

### 1. Recommended: the contract carries the tree; tree-reading drivers get the tree; text only at a process boundary

- `Read.statement` becomes `exp.Expr | None`. The tree is the caller's and is read-only to the
  connector, which copies it before any change. `None` is a call made for its arguments alone (an
  API endpoint, a remote field, a remote method), which `Lands` plans from its arguments.
  `QdrantContract.plan` asserts a tree.
- `_proxy_plan` passes `governed_tree`. The materialization step passes `exec_tree`. The JDBC
  floor's `row_limit` reads the tree and is computed before the read's first await, so a later
  change to `exec_tree` cannot reach it.
- `QdrantDriver.reason(tree, table)`. `live_only.Part` keeps its tree.
- A new bind style `TREE` in `bind_style.py`. `Lowered.bound` for it returns a `BoundStatement`
  with a new field `tree`: a copy of the lowered tree, its parameters `$N` nodes, the values beside
  it. Its `text` is still rendered once, for the trace and the span. `QdrantDriver` and
  `CodeDriver` take `TREE` and read `statement.tree`. No DIRECT call site changes: each already
  passes `plan.bound_statement(pools)`.
- `CodeDriver` writes each value into its tree as a literal node (the tree form of the deleted
  text `_bound`). `direct.read`, `_Read.of` and the `residual` functions take the tree. In dev
  mode the statement is never text.
- Across a process boundary the statement stays text in the remote's dialect, rendered once:
  `answer_in_image` writes the DuckDB text for the frame. The image's front end and the pgwire
  sidecar each parse it once where it enters, as a `client-statement` step, and hand the tree to
  `residual`. The frame protocol is unchanged, so an image built before this change keeps working.

Trade-offs: `Read` and `BoundStatement` change shape, so every stand-in that builds them changes.
`BoundStatement.tree` is a copy per execution, made only for a `TREE` driver. A tree shared by
reference can be changed by a careless connector; the contract states the copy rule, and the
Qdrant and floor tests assert the caller's tree is unchanged after the call.

### 2. The contract carries a `Lowered`

`Read` would carry the statement lowered for the connector's dialect, as the DIRECT plan does.

The plan-time gate runs before routing, with no values. Qdrant needs the physical
names (`lowered_to_physical` with the role's context), the code source needs DuckDB, the floor
needs only the LIMIT. Lowering per connector at routing time spends a dialect lowering on reads
that then land, and moves the connector's dialect choice into the pipeline. With no values at the gate, a `BoundStatement` cannot be used there at all. Option 1 already uses `Lowered`
where it fits, on the DIRECT path.

### 3. A serialized tree across the process boundary

The frame would carry `sqlglot.serde.dump` of the tree, and the image would `load` it.

Trade-offs: the image and Provisa run different sqlglot versions (30.23.0 and 30.29), and a
serialized tree names node classes and argument keys, which change between versions. Provisa's
own writer nodes (`bind_style.Statement`, `pg_forms_geometric.RoutinesHead`) do not exist in the
image. The image's DuckDB needs text anyway (`residual.answer_reads` ends in
`con.sql(duckdb_sql.as_duckdb(tree))`). The pgwire sidecar's statement is the engine's text and
cannot change. Every built image would need a rebuild for the new protocol. Rejected.

## Jobs

All four start after `feat/ast913-bind-style-2` lands, since it changes `qdrant/direct.py`,
`codesource/direct.py`, `materialization.py`, `bind_style.py`, `transpile.py` and `_pipeline.py`.

| Order | Job | Owns | Done when |
|---|---|---|---|
| 1 | `ast913-tree-bind-style` | `transpiler/bind_style.py` (`TREE`, `BoundStatement.tree`), `transpiler/transpile.py` (`Lowered.bound`), `qdrant/direct.py` (`bind_style`, `execute`) | `QdrantDriver.execute` reads `statement.tree`, no parse; bind-style unit tests cover `TREE` |
| 2a | `ast913-read-tree-contract` | `federation/connector_contract.py`, `qdrant/contract.py`, `qdrant/direct.py` (`reason`; delete `route_reason`), `federation/live_only.py`, `jdbc_source/table.py`, `api/data/materialization.py` (the `Read` and floor sites), `pgwire/_pipeline.py` (`_proxy_plan` and its call), `api_source/contract.py`, `graphql_remote/contract.py`, `source_adapters/grpc_remote_contract.py` | no render feeds `Read`; Qdrant plan, live-only part and floor read parse nothing; the caller's tree is unchanged after each |
| 2b | `ast913-code-read-tree` | `codesource/direct.py`, `codehost/residual.py`, `codehost/front.py`, `codehost/pgfront.py` | `CodeDriver` is `TREE`; dev-mode reads parse nothing; the image front end and pgwire sidecar parse once where text enters; an image built from `main` still answers |
| 3 | `ast913-scan-connectors` | `tests/unit/req_913_scan.py`, `tests/unit/req_913_sql_text_ratchet.json`, step comments in the scanned files | the scan covers `qdrant`, `codesource`, `codehost`, `jdbc_source` and `api/data/materialization.py`; every remaining site is an annotated step or a ratchet row with its follow-up job |

2a and 2b run in parallel after 1: they share no file. `materialization.py` and `_pipeline.py` are
hotspots; 2a holds them, so no other job edits those regions while it runs.
