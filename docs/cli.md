# CLI Reference

The `provisa` command is the single entry point for the pip-installed embedded tier. It starts the runtime, manages licenses, triggers metadata publishing, deploys models, queries the instance in any of the languages it speaks and controls the maintenance banner. You need no Docker, no Node and no external services.

Provisa is on PyPI. Install it with the `embedded` extra, which also pulls in the offline DuckDB
extensions and the embedded PostgreSQL model store:

```bash
pip install 'provisa[embedded]'
```

On Linux, add PyTorch's CPU index as well:

```bash
pip install 'provisa[embedded]' \
  --extra-index-url https://download.pytorch.org/whl/cpu
```

With uv or Poetry, add `provisa[embedded]` as any other PyPI package (`uv add 'provisa[embedded]'`,
`poetry add 'provisa[embedded]'`). On Linux, take torch from PyTorch's CPU index. With uv, add
`torch` as a direct dependency too, because uv applies a source only to a direct dependency:

```toml
[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true

[tool.uv.sources]
torch = [{ index = "pytorch-cpu", marker = "sys_platform == 'linux'" }]
```

The extra carries the embedding library for the default embedding model (sentence-transformers on a
CPU-only PyTorch), as every installer does. PyPI's Linux PyTorch wheel is the CUDA build, which pulls
in about 2.5 GB of GPU libraries Provisa never loads; the CPU index keeps them out. macOS and Windows
wheels on PyPI are CPU-only already, so the plain command is enough there.

The embedding library adds about 700 MB to the install, most of it PyTorch. The default model itself
(about 180 MB) is downloaded from the Hugging Face hub the first time it is used. Behind a firewall,
point that download at a mirror with the `embedding.hub_endpoint` setting; see
[Runtime Settings](admin.md#runtime-settings).

**Platform requirements.** `provisa run` requires Python 3.12 and a platform with a pgserver
wheel: linux x86_64, macOS, or Windows x86_64. Linux aarch64 has no pgserver wheel and no source
distribution, so the embedded tier does not run there. Use the container tier on aarch64.

---

## Shared options

Several subcommands call the Provisa HTTP API. They share three flags and two environment
variables.

| Flag | Default | Env var fallback |
| --- | --- | --- |
| `--api <url>` | `http://127.0.0.1:8000` | `PROVISA_API_URL` |
| `--token <token>` | _(none)_ | `PROVISA_API_TOKEN` |
| `--timeout <seconds>` | 300 (30 for `maintenance`) | _(none)_ |

`--api` is the base URL of a running Provisa instance. Under multitenancy the host names the organization, so `https://acme.provisa.org` routes to acme's tenant. `--token` is a Bearer token. When it is empty, no `Authorization` header is sent, which is what an unauthenticated deployment expects.

Set both variables in your CI environment to avoid repeating them on every call:

```bash
export PROVISA_API_URL=https://acme.provisa.org
export PROVISA_API_TOKEN=<token>
```

Subcommands that accept these flags: `api`, `query`, `explain`, `metadata export`, every `env`
subcommand (`list`, `show`, `create`, `delete`, `bind`, `diff`, `merge`, `deploy`, `revert`, `redo`,
`fetch`, `push`, `pull`), `maintenance on`, `maintenance off`, `maintenance status`.

---

## start-ui-install.sh --faulthandler

`./start-ui-install.sh --faulthandler` runs the backend with `PYTHONFAULTHANDLER=1` and registers `SIGUSR1` in the backend process and its reload children. While the backend hangs, `kill -USR1 <pid>` writes every thread's stack to the backend log (`backend.log` in the log directory) and the process keeps running. At start the script prints the backend pid and the command. A reload child prints its own pid to the log when it starts. Without the flag nothing changes. It combines with the other flags, for example `--demo --faulthandler`.

---

## provisa run

Start the embedded Provisa system in a single process: the API server plus the server for the UI's static files and proxy. No Docker, no Node and no external services are involved.

```
provisa run [--demo] [--host HOST] [--api-port PORT] [--ui-port PORT]
            [--no-browser] [--reset] [--data-dir DIR]
```

### Flags

| Flag | Default | Notes |
| --- | --- | --- |
| `--demo` | off | Load the bundled demo, with pet-store and shelter sample domains over embedded SQLite |
| `--host` | `127.0.0.1` | Bind address for both servers |
| `--api-port` | `8000` | API server port |
| `--ui-port` | `3000` | UI static/proxy server port |
| `--no-browser` | off | Skip opening a browser when the UI is ready; still prints the URL |
| `--reset` | off | Drop and rebuild the embedded control-plane store before starting; use after a Provisa upgrade if startup reports a schema mismatch |
| `--data-dir` | `~/.provisa/native` | Directory that holds the embedded PostgreSQL cluster and DuckDB extension cache |
| `--mode` | `every` | Process mode: `every` serves requests and runs background work; `query` serves requests only; `coordinator` runs background work only. See [How to Scale](how-to-scale.md) |
| `--region` | _(none)_ | The platform region this node serves. Required when the platform declares regions; refused when it declares none. Set via `PROVISA_REGION` |

### Environment variables

`provisa run` reads several additional variables before the HTTP servers start.
Set them to override the defaults that `load_profile("native", ...)` would otherwise apply.

| Variable | Effect |
| --- | --- |
| `TRINO_HOST` / `TRINO_PORT` | Replace the embedded DuckDB engine with a customer-supplied Trino coordinator |
| `PROVISA_ENGINE_URL` | Alternative way to point at an external federation engine |
| `PROVISA_CONFIG` | Config file to load; `--demo` sets this to the bundled demo config |
| `PROVISA_DEMO` | Set to `1` by `--demo`; marks the session as a demo run |
| `PROVISA_DEMO_DIR` | Path to the demo's sample-data directory; set by `--demo` |
| `PROVISA_DUCKDB_EXT_DIR` | Pre-staged DuckDB extension directory; filled once by `python -m provisa.runtime_deps.stage_assets` at first launch; on a source checkout, absent means DuckDB's per-user directory, filled by `scripts/stage_duckdb_extensions.py`. Nothing is downloaded at runtime |
| `PROVISA_MODE` | Process mode for this node: `every`, `query`, or `coordinator`. Set automatically by `--mode`; set it directly for container or VM launches that bypass the CLI |
| `PROVISA_REGION` | Platform region for this node. Set automatically by `--region`; mirrors the same rules |

### Startup sequence

1. Platform check: aborts with a clear message on unsupported Python or missing pgserver.
2. `--reset` (if requested): drops the embedded PostgreSQL cluster; it rebuilds on the next step.
3. Demo config (if `--demo`): sets `PROVISA_CONFIG` and `PROVISA_DEMO_DIR`.
4. Embedded environment: starts the PostgreSQL model store, resolves its socket URL, and
   stages offline DuckDB extensions if `provisa-duckdb-ext` is installed.
5. Schema drift check: scans the live model store for missing columns. If any are found,
   prints a `--reset` hint and exits with code 1. V1 has no migrations; a column added in a
   newer release requires a reset.
6. Both servers start concurrently. The ready announcer polls `GET /ready` (not `/health`, because the `/ready` endpoint confirms the store is attached and the engine is warm) and opens the browser when it returns 200.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Clean shutdown (Ctrl-C) |
| 1 | Startup error (platform check failed, demo config missing, schema drift detected) |

### Example

```bash
# Start with the demo data
provisa run --demo

# Start on non-default ports, no browser
provisa run --api-port 8080 --ui-port 4000 --no-browser

# Upgrade: reset the model store first, then start
provisa run --reset

# Point at an external Trino cluster instead of the embedded DuckDB engine
TRINO_HOST=trino.internal TRINO_PORT=8080 provisa run

# Run as a query node in a scaled deployment
provisa run --mode query

# Run as a coordinator node
provisa run --mode coordinator

# Query node in a regional deployment
provisa run --mode query --region us-east-1
```

---

## provisa license apply

Verify and install a license file offline. The file is the `license.json` issued by
provisa.dev.

```
provisa license apply <file>
```

| Argument | Notes |
| --- | --- |
| `file` | Path to the license file; `~` expansion is applied |

Exit code 0 means the license is valid and installed. Exit code 1 means it was rejected; the
reason prints to stderr.

```bash
provisa license apply ~/Downloads/license.json
```

---

## provisa license status

Show the machine ID, trial state, elapsed days, and license validity.

```
provisa license status
```

No flags. It prints five lines (machine ID, first-seen date, elapsed days, trial state and license state) and exits 0.

```
Machine ID:   a1b2c3d4e5f6...
First seen:   2026-07-01
Elapsed:      83.0 days
Trial:        active
Licensed:     no (no license installed)
```

---

## provisa metadata export

Trigger the running server's on-demand metadata publish. The command posts to `POST /admin/syncing/publish`, the publish the Context Sync page's **Publish now** runs, to every entry whose direction includes Export, so both paths send the same full snapshot.

```
provisa metadata export [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Flag | Default | Notes |
| --- | --- | --- |
| `--api` | `$PROVISA_API_URL`, then `http://127.0.0.1:8000` | Under multitenancy the host names the org |
| `--token` | `$PROVISA_API_TOKEN` | Bearer token for an identity holding `org_settings`; omit on unauthenticated deployments |
| `--timeout` | `300` | Seconds before the HTTP call is abandoned |

| Exit code | Meaning |
| --- | --- |
| 0 | Every asset published |
| 1 | Partial publish or connection failure; per-asset errors print to stderr |

```bash
provisa metadata export \
  --api  https://acme.provisa.org \
  --token "$PROVISA_API_TOKEN"

# Cron example — daily at 06:00
# 0 6 * * *  provisa metadata export --api https://acme.provisa.org >> /var/log/provisa-export.log 2>&1
```

[Metadata Export](metadata-export.md#from-the-command-line) has the full configuration reference, covering providers, credentials, `reconcile_cron` and the snapshot's contents.

---

## provisa api

Call any endpoint on a running instance. One generic command covers every route the API offers, with no code per feature. The server's checks apply as they do to any other caller.

```
provisa api METHOD PATH [--data BODY] [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Argument / Flag | Notes |
| --- | --- |
| `METHOD` | One of `GET`, `POST`, `PUT`, `PATCH`, `DELETE` |
| `PATH` | Path on the instance, including any query string; the instance's base URL is prepended |
| `--data` | JSON request body. Pass the text directly, `@file` to read a file, or `@-` to read stdin |
| `--api` | See [Shared options](#shared-options) |
| `--token` | Bearer token; default `$PROVISA_API_TOKEN` |
| `--timeout` | Default 30 s |

Stdout is the response body, byte for byte — on success and on a refusal — so a refusal's error code is there to read. HTTP status is not echoed unless it is an error, which prints `HTTP <status>` to stderr.

| Exit code | Meaning |
| --- | --- |
| 0 | The instance answered with a success status |
| 1 | The instance answered with an error status, or could not be reached |
| 2 | Usage error; no call was made |

```bash
# Read the acting org's settings
provisa api GET /admin/settings \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# Apply a config update from a file
provisa api PUT /admin/config \
  --data @./config/provisa.yaml \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# Trigger a metadata publish and pipe the JSON response through jq
provisa api POST /admin/syncing/publish \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN" | jq .
```

---

## provisa query

Send a statement in any language to a running instance and read the answer. It goes through the same endpoint a client uses (SQL over HTTP or pgwire, GraphQL, Cypher over Bolt, SPARQL, Arrow Flight, gRPC, REST or MCP), so the role's rights, row rules, masks and refusals are the server's.

There is no interactive mode. Use psql over pgwire for SQL and cypher-shell over Bolt for Cypher.

```
provisa query LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
              --role ROLE [--org ORG] [--expect-refused CODE]
              [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

| Argument / Flag | Notes |
| --- | --- |
| `LANGUAGE` | One of `sql`, `graphql`, `cypher`, `sparql`, `grpc`, `rest`, `mcp` |
| `STATEMENT` | The statement text (`sql`, `graphql`, `cypher`, `sparql`), the gRPC type name (`grpc`), the path and query string (`rest`), or the tool name (`mcp`). Pass `-` to read from stdin |
| `--file` | Read the statement from this file instead |
| `--arguments` | A JSON object: GraphQL variables, Cypher parameters, the gRPC request body, or MCP tool arguments |
| `--role` | Required. The role the statement runs as; sets `X-Provisa-Role` |
| `--org` | The organization; sets `X-Org-Provisa` |
| `--expect-refused CODE` | Exit 0 only when the statement is refused with this exact error code |
| `--api` | See [Shared options](#shared-options) |
| `--token` | Bearer token; default `$PROVISA_API_TOKEN` |
| `--mcp-url` | MCP endpoint; default `$PROVISA_MCP_URL` |
| `--timeout` | Default 300 s |

Stdout is one JSON document, keys sorted. Stderr carries the status line (`refused: <code>: <detail>` or `failed: <code>: <detail>`).

| Exit code | Meaning |
| --- | --- |
| 0 | Answered, or refused with the code `--expect-refused` names |
| 1 | Refused: the instance declined the statement (HTTP 4xx) |
| 2 | Usage error |
| 3 | `--expect-refused` was not met: the statement was answered, or refused under another code |
| 4 | Failed: the instance could not be reached, or answered 5xx |

Pass `--expect-refused` with the full error code, never bare. A statement with a typo is also refused, and a bare assertion would pass on it.

```bash
# Run a SQL query as the analyst role
provisa query sql "SELECT id, name FROM customers LIMIT 5" \
  --role analyst --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# GraphQL query with variables
provisa query graphql 'query GetOrders($limit: Int) { orders(limit: {value: $limit}) { id } }' \
  --arguments '{"limit": 10}' \
  --role analyst

# Cypher query from a file
provisa query cypher --file queries/find_account.cypher \
  --arguments '{"id": "acct_42"}' \
  --role analyst

# Assert that a restricted role is refused on a column it cannot see
provisa query sql "SELECT ssn FROM customers LIMIT 1" \
  --role viewer \
  --expect-refused governance.column_not_visible

# MCP tool call
provisa query mcp list_tables \
  --role analyst --mcp-url "$PROVISA_MCP_URL"
```

---

## provisa explain

Show the SQL that a statement in any language produces. All the same flags as `query` apply; the server runs every compilation and governance step, then returns the plan instead of executing it.

```
provisa explain LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
                --role ROLE [--org ORG]
                [--analyze] [--expect-refused CODE]
                [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

The `--analyze` flag runs the statement and reports real timings alongside the plan. Without it, nothing is executed.

Stdout is one JSON document with:

| Key | Contents |
| --- | --- |
| `semantic` | The statement as the compiler parsed it, with views expanded |
| `governed` | The statement after governance rules are applied |
| `optimized` | The statement after the optimizer, with the rules that fired |
| `route` | Which engine will execute it, and why |
| `native` | The statement in the target engine's SQL dialect |
| `engine_plan` | The engine's own query plan (when available) |
| `timings` | Real execution timings (`--analyze` only) |

A statement the role is not permitted to run prints the refusal and exits 1.

Exit codes are the same as `provisa query`.

```bash
# See the SQL an analyst's GraphQL query becomes
provisa explain graphql \
  'query { orders { id customer { name } } }' \
  --role analyst

# Check what SQL a Cypher path produces, then run it and time it
provisa explain cypher \
  "MATCH (c:Customer)-[:PLACED]->(o:Order) RETURN c.name, count(o)" \
  --role analyst --analyze
```

---

## provisa env

Run the environment lifecycle against a running Provisa. Every subcommand is a call to
the admin API the UI calls; the CLI decides nothing. The allow-list of what a copy carries, the
merge and removal rules, binding, protection and the caller's rights are the server's, so they
hold however the operation is invoked.

```
provisa env {list,show,create,delete,bind,diff,merge,deploy,revert,redo,fetch,push,pull} --org ORG ...
```

### Flags every subcommand takes

| Flag | Required | Notes |
| --- | --- | --- |
| `--org` | yes | Organization holding the environment |
| `--json` | no | Print the API's answer as JSON, for a script |
| `--api` | no | See [Shared options](#shared-options) |
| `--token` | no | Bearer token for an identity that may perform the operation |
| `--timeout` | no | Seconds; default 300 |

Subcommands that act on one environment also take `--env ENV` (required). `list`, `diff`,
`merge` and `fetch` do not; `diff` and `merge` name their environments with `--from` and `--into`.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Done, or a dry run that applied nothing |
| 1 | Refused. The refusing rule's code prints on stderr as `refused (<code>): <detail>`; under `--json` it is `{"refused": {...}}` on stdout |
| 2 | Proposed, not applied: the target environment is protected and the change waits for an approval |

Exit code 2 is intentional. A pipeline that treated a pending approval as a released deploy would
be wrong.

### provisa env list

List the org's environments, with each one's status and the build it is at. The status is `absent`,
`present, inert` (the model is there and none of its sources is bound) or `ready`, with the number
of sources bound. No flags beyond the shared ones.

```
provisa env list --org ORG [--json]
```

### provisa env show

Show one environment, its status and its current build. Exits 1 with `environments.unknown` when the
environment does not exist.

```
provisa env show --org ORG --env ENV [--json]
```

### provisa env create

Create an environment holding another's model, with its data chosen at creation. The API
decides which choices the caller may make.

```
provisa env create --org ORG --env NAME --data-mode MODE
                   [--from SOURCE] [--mutation-handling HANDLING] [--expires-at ISO8601]
```

| Flag | Required | Notes |
| --- | --- | --- |
| `--env` | yes | Name of the new environment |
| `--from` | no | Environment to start from; default `prod` |
| `--data-mode` | yes | `inherit`, `unbound`, `test_fake` or `test_synthetic`: the connections of the `--from` environment, copied as written there, none until it binds its own, or test data |
| `--mutation-handling` | no | `refused`, `reversible` or `direct`; default `refused` |
| `--expires-at` | no | ISO-8601 instant after which the environment is deleted |

```bash
provisa env create --org acme --env feature-x --from prod --data-mode test_fake
```

### provisa env delete

Retire an environment. Its branches go only when named.

```
provisa env delete --org ORG --env ENV [--delete-branch] [--delete-remote-branch]
```

| Flag | Notes |
| --- | --- |
| `--delete-branch` | Also delete its branch |
| `--delete-remote-branch` | Also delete its branch on the remote |

### provisa env bind

Set where one of an environment's sources connects. The bind applies at once, and the identity
needs the `environment_data` capability.

```
provisa env bind --org ORG --env ENV --source SOURCE --binding {own,copied,unbound}
                 [--host HOST] [--port PORT] [--database DATABASE] [--username USERNAME]
                 [--path PATH] [--password-env VAR]
```

| Flag | Required | Notes |
| --- | --- | --- |
| `--env` | yes | Environment whose source is bound. `prod` is refused with `environments.prod_immutable` |
| `--source` | yes | Id of the source to bind |
| `--binding` | yes | `own` gives the environment a connection of its own, `copied` copies the parent's connection again, and `unbound` leaves the source with none |
| `--host` | no | Host of the environment's own connection |
| `--port` | no | Port of the environment's own connection, an integer |
| `--database` | no | Database of the environment's own connection |
| `--username` | no | User of the environment's own connection |
| `--path` | no | File path of the environment's own connection, for a file source |
| `--password-env VAR` | no | Name of the environment variable that holds the password |

The connection flags and `--password-env` go with `--binding own`. Give the whole connection: nothing
is taken from the one the source had, so a flag you leave out is stored empty. A connection missing
something the source's type needs is refused with `environments.data_refused`, naming what is
missing, and the source keeps the binding it had. A PostgreSQL source needs `--host`, `--port` and
`--database`, for example. Some types need settings that have no flag here, such as the HTTP path of
a Databricks warehouse or the registration of a REST API. Edit those sources on the Sources page of
the environment.

Sending a connection flag or `--password-env` with `copied` or `unbound` is refused with
`environments.data_refused`. Because `copied` shows the parent's real rows, the identity must also
have the right to read them there.

There is no `--password` flag, since every process on the host can read a command's arguments. Put
the password in an environment variable and pass the variable's name. If that variable is unset or
empty, the command exits 1 before it calls the API. Each `own` bind replaces the stored password, so
pass `--password-env` every time the connection needs one; without it the stored password is empty.

| Exit code | Meaning |
| --- | --- |
| 0 | Bound |
| 1 | Refused by the API, or the `--password-env` variable is unset or empty |
| 2 | Usage error, such as a missing flag or an unknown `--binding`; no call was made |

```bash
# STAGING_DB_PASSWORD is set by the CI secret store
provisa env bind --org acme --env staging --source orders --binding own \
  --host db.staging.internal --port 5432 --database orders --username app \
  --password-env STAGING_DB_PASSWORD

# Copy the parent's connection again
provisa env bind --org acme --env staging --source orders --binding copied
```

### provisa env diff

Report what merging one environment into another would do. It is a GET of `merge-preview`, so it
cannot write; hand it to a runner that must not change anything.

```
provisa env diff --org ORG --from SOURCE --into TARGET [--removals] [--select PATH ...]
```

| Flag | Required | Notes |
| --- | --- | --- |
| `--from` | yes | Environment merged from |
| `--into` | yes | Environment merged into |
| `--removals` | no | Also remove from the target what the source no longer has |
| `--select PATH` | no | Scope the merge to this object, by its path in the model (`metrics/revenue.yaml`); repeat for more. What it requires and the target lacks is carried with it and listed |

### provisa env merge

Merge one environment into another, by identity.

```
provisa env merge --org ORG --from SOURCE --into TARGET
                  [--removals] [--select PATH ...] [--dry-run] [--message MSG]
                  [--retire-source] [--retire-remote]
```

| Flag | Required | Notes |
| --- | --- | --- |
| `--from` | yes | Environment merged from |
| `--into` | yes | Environment merged into |
| `--removals` | no | Also remove from the target what the source no longer has |
| `--select PATH` | no | Scope the merge to this object, by its path in the model (`metrics/revenue.yaml`); repeat for more. What it requires and the target lacks is carried with it and listed |
| `--dry-run` | no | Print the merge report and apply none of it |
| `--message` | no | What the merge does; required to apply |
| `--retire-source` | no | Delete the source once its work has landed |
| `--retire-remote` | no | With `--retire-source`, also delete the source's branch on the remote |

### provisa env deploy

Deploy the model at a git ref into an environment, making that tree the environment's current
model. This is the command a deployment pipeline runs; a deploy is always an
invocation carrying an identity against a named control plane.

```
provisa env deploy --org ORG --env ENV --ref REF [--dry-run] [--message MSG]
```

| Flag | Required | Notes |
| --- | --- | --- |
| `--env` | yes | Environment that will hold the deployed model |
| `--ref` | yes | Branch or commit in the org's repository |
| `--dry-run` | no | Report what the deploy would do; apply nothing |
| `--message` | no | Note carried onto an approval request when the target is protected |

A load into an existing environment never applies roles. There is no `--seed`; the API refuses a seed
with `environments.seed_only_at_creation`.

```bash
# Fetch remote branches, then deploy
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

provisa env deploy \
  --org acme --env prod --ref "origin/main" \
  --message "release: $GIT_COMMIT_MSG" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

### provisa env revert

Put an environment back to a previous build. With no `--to` it steps back one commit
along the environment's own history. With `--to` it is the ordinary deploy of that build.

```
provisa env revert --org ORG --env ENV [--to BUILD] [--message MSG]
```

| Flag | Required | Notes |
| --- | --- | --- |
| `--env` | yes | Environment to revert |
| `--to` | no | Build to deploy; default is the one before the current build |
| `--message` | no | Note carried onto an approval request |

### provisa env redo

Step forward again toward the build a revert departed from.

```
provisa env redo --org ORG --env ENV
```

### provisa env fetch

Fetch the org's remote branches into its Provisa repository. Run this before a deploy
when you want to name `origin/<branch>`. Provisa never runs it on a timer.

```
provisa env fetch --org ORG
```

Prints one line per fetched branch, `origin/<name>  <sha12>`.

```bash
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# origin/main  a1b2c3d4e5f6
# origin/dev   9f8e7d6c5b4a
```

### provisa env push

Send an environment's branch to the org's remote. Prints `nothing to send` when there
is nothing to push.

```
provisa env push --org ORG --env ENV
```

### provisa env pull

Apply what the remote holds for an environment. Prints
`<env> already holds what the remote does` when there is nothing to apply. Exit code 2 applies as
for deploy.

```
provisa env pull --org ORG --env ENV
```

For the full explanation of environment classes, protection rules, merge reports, and the
approval lifecycle, see [Environments](environments.md#the-env-cli-commands).

---

## provisa maintenance on

Raise the scheduled-maintenance banner on the deployment. Run this before planned work that takes the data plane down. Switching `var.engine_cluster_mode` is one example, because it replaces the engine cluster and every shard on it.

```
provisa maintenance on [--message MSG] [--ends-at ISO8601]
                       [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Flag | Notes |
| --- | --- |
| `--message` | Override the deployment's standard wording; default is the server's standard message |
| `--ends-at` | ISO-8601 instant the work is expected to end, e.g. `2026-08-14T22:30:00Z`; default is no estimate |
| `--api` | See [Shared options](#shared-options) |
| `--token` | Bearer token for an identity holding `platform_settings` |
| `--timeout` | Default 30 s |

Prints the resulting banner state and exits 0. Raises `SystemExit` on HTTP or connection failure.

```bash
provisa maintenance on \
  --message "Engine cluster rolling upgrade" \
  --ends-at "2026-09-22T03:00:00Z" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

---

## provisa maintenance off

Clear the maintenance banner once the work is done.

```
provisa maintenance off [--api URL] [--token TOKEN] [--timeout SECONDS]
```

Prints the resulting banner state (active: false) and exits 0.

```bash
provisa maintenance off --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# Maintenance notice: OFF
```

---

## provisa maintenance status

Show the current maintenance banner state without changing it.

```
provisa maintenance status [--api URL] [--token TOKEN] [--timeout SECONDS]
```

Prints the banner state and exits 0.

```
Maintenance notice: ON
  Message:  Engine cluster rolling upgrade
  Since:    2026-09-22T01:15:00Z
  Ends at:  2026-09-22T03:00:00Z
```

---

## Quick reference

| Command | What it does |
|---|---|
| `provisa run` | Start the embedded API + UI |
| `provisa run --demo` | Start with pet-store / shelter sample data |
| `provisa run --reset` | Rebuild the model store before starting |
| `provisa run --mode query` | Start as a query-only node (scaled deployment) |
| `provisa run --mode coordinator` | Start as a background-work-only node (scaled deployment) |
| `provisa run --mode query --region REGION` | Start as a query node in a named region |
| `provisa license apply <file>` | Install a license file offline |
| `provisa license status` | Show machine ID and trial / license state |
| `provisa metadata export` | Publish the metadata snapshot on demand |
| `provisa api METHOD PATH` | Call any endpoint on a running instance |
| `provisa query LANG STATEMENT --role ROLE` | Run a statement as a client would |
| `provisa explain LANG STATEMENT --role ROLE` | Show the SQL a statement produces |
| `provisa explain LANG STATEMENT --role ROLE --analyze` | Show the plan and time it |
| `provisa env list --org ORG` | List the org's environments and their builds |
| `provisa env show --org ORG --env ENV` | Show one environment |
| `provisa env create --org ORG --env ENV --data-mode MODE` | Create an environment from another |
| `provisa env delete --org ORG --env ENV` | Retire an environment |
| `provisa env bind --org ORG --env ENV --source SOURCE --binding BINDING` | Bind one of an environment's sources |
| `provisa env diff --org ORG --from A --into B` | Preview a merge (read-only) |
| `provisa env merge --org ORG --from A --into B` | Merge one environment into another |
| `provisa env deploy --org ORG --env ENV --ref REF` | Deploy a ref into an environment |
| `provisa env revert --org ORG --env ENV [--to BUILD]` | Step back one commit, or deploy a build |
| `provisa env redo --org ORG --env ENV` | Step forward again |
| `provisa env fetch --org ORG` | Fetch remote branches into the Provisa repo |
| `provisa env push --org ORG --env ENV` | Send an environment's branch to the remote |
| `provisa env pull --org ORG --env ENV` | Apply what the remote holds |
| `provisa maintenance on` | Raise the maintenance banner |
| `provisa maintenance off` | Clear the maintenance banner |
| `provisa maintenance status` | Show the current banner state |

## See also

- [Environments](environments.md): environment model, protected environments, deploy approval lifecycle
- [Metadata Export](metadata-export.md): catalog providers, configuration, and what the snapshot contains
- [Deployment](deployment.md): container tier and cloud deployment
- [How to Scale](how-to-scale.md): process modes, query nodes, coordinators and regions
