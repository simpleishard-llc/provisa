# API Reference

## Overview

Provisa exposes REST endpoints under two prefixes: `/data` for query execution and schema introspection, and `/admin` for configuration management. Most data endpoints require a role identifier. Admin configuration operations use a Strawberry GraphQL API at `/admin/graphql`.

---

## Authentication

When `auth.provider` is configured in `provisa.yaml`, all endpoints except `/health` and `/setup/status` require an `Authorization: Bearer <token>` header.

Without auth configured, the server runs in dev mode. Any request is treated as the `anonymous` identity, which maps to all configured roles with wildcard domain access.

**Login (`POST /auth/login`)** is provided by the active auth provider when `provider: basic` is configured. Credential format and response depend on the provider.

**Identity introspection:**

```http
GET /auth/me
```

Returns the authenticated user's id, email, display name, org memberships, and role assignments. In dev mode returns `dev_mode: true` with all role IDs listed.

```http
GET /auth/provider-type
```

Returns `{"provider": "<name>"}` or `{"provider": null}` when auth is unconfigured.

---

## Data Endpoints

### `POST /data/graphql`

Execute a GraphQL query or mutation.

**Request body:**

```json
{
  "query": "{ orders(where: {region: {eq: \"us\"}}) { id amount } }",
  "variables": {},
  "role": "org_admin",
  "extensions": {}
}
```

**Filters.** A field's `where` takes one condition per column, each with its operators: `eq`, `neq`, `in`, `is_null`, and on ordered types `gt`, `gte`, `lt`, `lte`, and on text `like` and `ilike` (`like` with case ignored). Conditions in one object must all hold. `_and` and `_or` take a list of where objects, all or any of which must hold; `_not` takes one where object, and keeps the rows it does not hold for. `_not` is SQL's NOT: a comparison with a null value is neither true nor false, so `{_not: {name: {eq: "x"}}}` does not keep a row whose `name` is null. A relationship's name takes a where object for the related rows. A masked column cannot be filtered on, inside `_not` as anywhere else.

The request runs as its acting role: the authenticated user's role, or in dev mode (no auth) the `X-Provisa-Role` header, `org_admin` when the header is absent. The `role` field in the body does not select a role. If it is present it must equal the acting role; a different value returns `400` with code `data.role_mismatch`, naming both roles. The same rule applies to `POST /data/sql`, `POST /data/query` and `POST /query/nl`.

**GraphQL over HTTP.** The endpoint follows the GraphQL-over-HTTP specification. It also answers `GET /data/graphql`, with `query`, `operationName`, `variables` and `extensions` URL-encoded (`variables` and `extensions` as JSON strings); a mutation sent with `GET` returns `405`. A request whose `Accept` lists `application/graphql-response+json` before `application/json` is answered with that media type; every other request is answered with `application/json`. A request that is not a GraphQL request returns `400`: no body, a body that is not a JSON object, or a parameter of the wrong JSON type (`query` and `operationName` are strings, `variables` and `extensions` are objects). A document that does not parse or validate, or whose variables do not coerce, is answered with its `errors` and no `data`: status `200` under `application/json`, and `400` under `application/graphql-response+json` or when `Accept` asks for a file format such as CSV.

The `extensions` field supports the Automatic Persisted Query (APQ) protocol:

```json
{
  "extensions": {"persistedQuery": {"sha256Hash": "<sha256-of-query>"}}
}
```

**Headers:**

- `X-Provisa-Role`: the role to run as (dev mode); with auth, a role request honored only when assigned to the user
- `Accept`: response format (see Content Negotiation)
- `Authorization`: `Bearer <token>` when auth is enabled
- `X-Provisa-Redirect-Format`: format of the redirected file, by name or MIME type; sent without a threshold, it forces the redirect at any size
- `X-Provisa-Redirect-Threshold`: row count above which this result is redirected; needs no other header, and may not be higher than the operator's threshold
- `X-Provisa-Redirect`: `true` to force redirect unconditionally

**Response cache:** opt-in per request with the `@cached` operation directive (`query @cached(ttl: 60) { ... }`, `ttl` optional); the same directive applies to GraphQL sent over Arrow Flight. Cypher opts in with a `// @provisa cache=true` or `// @provisa cache_ttl=N` line, SPARQL (`/data/sparql`) with a `# @provisa cache=true` or `# @provisa cache_ttl=N` line, gRPC with `x-provisa-cache: true` or `x-provisa-cache-ttl: N` call metadata. Without it the request neither reads nor writes the response cache. The `X-Provisa-Cache` response header reports `HIT` or `MISS`. See [Cache](configuration.md#per-request-opt-in).

#### Response cache request headers

`/data/graphql`, `/data/cypher`, the Neo4j Query API (`/db/{database}/query/v2`), `/data/rest` and `/data/jsonapi` also take the opt-in as a request header. Each form below behaves like `@cached(ttl: N)`:

| Header | Same as |
| --- | --- |
| `Cache-Control: max-age=N` or `Cache-Control: max-stale=N` | `@cached(ttl: N)` |
| `Cache-Control: max-stale` (no value) | `@cached` (the operator's TTL) |
| `Cache-Control: no-cache` or `no-store` | no cache, the same as sending nothing |
| `x-provisa-cache: true` | `@cached` |
| `x-provisa-cache-ttl: N` | `@cached(ttl: N)` |

A request without one of these headers and without a hint in its text is not cached, although plain HTTP caches by default. The operator's cache settings still apply as for `@cached`: a header never makes a read fresher than they allow, and is never refused for asking for a longer `ttl`. Other `Cache-Control` directives (`no-transform`, `min-fresh`, ...) are ignored, as RFC 9111 requires of a cache.

A request can state the opt-in more than once: in its text and in a header, or in two headers. If they agree, it is cached once as asked. If they disagree (for example `@cached(ttl: 60)` with `Cache-Control: max-age=5`, or `x-provisa-cache-ttl: 10` with `Cache-Control: max-age=20`), the request fails with `400` and code `data.invalid_cache_control`, naming each form it sent. A value of `N` that is not a whole number of seconds fails the same way. Neither form is picked over the other.

```bash
curl -H 'Cache-Control: max-age=120' -H 'X-Provisa-Role: analyst' \
  'http://localhost:8001/data/rest/sales/orders?limit=10'
```

**Response (JSON inline):**

```json
{
  "data": {
    "orders": [
      {"id": 1, "amount": 99.99}
    ]
  }
}
```

**Response (redirect):**

```json
{
  "data": {"orders": null},
  "redirect": {
    "redirect_url": "https://...",
    "row_count": 50000,
    "expires_in": 3600,
    "content_type": "application/vnd.apache.parquet"
  }
}
```

**Response (multi-root redirect):**

```json
{
  "data": {
    "orders": null,
    "customers": null
  },
  "redirects": {
    "orders": {
      "redirect_url": "https://...",
      "row_count": 50000,
      "expires_in": 3600,
      "content_type": "application/vnd.apache.parquet"
    },
    "customers": {
      "redirect_url": "https://...",
      "row_count": 10000,
      "expires_in": 3600,
      "content_type": "application/vnd.apache.parquet"
    }
  }
}
```

A multi-root answer streams inline whatever the size of its fields, unless the request asks for a redirect. The `redirects` key (plural) then maps field names to redirect info.

**Cache headers:**

- `X-Provisa-Cache: HIT|MISS`
- `X-Provisa-Cache-Age: <seconds>` (on HIT)

**Required capabilities.** `QUERY_DEVELOPMENT` for all requests including introspection.

---

### Content Negotiation

| Accept Header | Format |
| --- | --- |
| `application/json` | JSON (default) |
| `application/x-ndjson` | Newline-delimited JSON |
| `text/csv` | CSV |
| `application/vnd.apache.parquet` | Parquet |
| `application/vnd.apache.arrow.stream` | Arrow IPC |

---

### Redirect

A result is written to S3, and a presigned URL returned, in four cases:

- it has more rows than the operator's configured threshold;
- it has more rows than the threshold the request names, with `X-Provisa-Redirect-Threshold: N` or the GraphQL `@redirect(threshold: N)` directive;
- the request names a format and no threshold, with `X-Provisa-Redirect-Format` or `@redirect(format: ...)`, whatever the size;
- the request sends `X-Provisa-Redirect: true`, whatever the size.

With a format and a threshold together, the threshold decides and the format says how the file is written. A result at or under the request's own threshold is answered inline. `X-Provisa-Redirect: true` with a threshold redirects at any size. A threshold higher than the operator's is refused with HTTP 403.

The operator's threshold does not apply to a GraphQL JSON answer over HTTP. It streams inline at any size unless the request asks for a redirect in one of the other three ways. See [Size Redis for large GraphQL answers](configuration.md#size-redis-for-large-graphql-answers).

| Redirect Format | Written by | Memory |
| --- | --- | --- |
| `application/vnd.apache.parquet` | federated CTAS | None; data never passes through Provisa |
| `application/x-orc` | federated CTAS | None; data never passes through Provisa |
| `application/json` | Provisa | Memory-bound |
| `application/x-ndjson` | Provisa | Memory-bound |
| `text/csv` | Provisa | Memory-bound |
| `application/vnd.apache.arrow.stream` | Provisa | Memory-bound |

For large analytical exports, use the Parquet or ORC redirect. The federation engine writes straight to S3 in parallel, and no data passes through Provisa.

```yaml
X-Provisa-Redirect-Format: application/vnd.apache.parquet
X-Provisa-Redirect-Threshold: 1000
```

---

### `POST /data/sql`

Execute raw SQL through the Stage 2 governance pipeline.

**Request body:**

```json
{
  "sql": "SELECT id, amount FROM orders WHERE region = 'us'",
  "role": "org_admin"
}
```

`params` (optional) carries the values of the statement's `$1…$n` placeholders, in order, apart from its text:

```json
{
  "sql": "SELECT id, amount FROM orders WHERE region = $1 AND amount > $2",
  "params": ["us", 100]
}
```

The values are bound when the statement runs, by the engine or the source's driver, and are never written into the statement, so a value can't change what the statement is. They go with exactly one statement whose placeholders number them exactly. A batch of statements, a placeholder with no value, or a value no placeholder takes is refused with `400` and code `data.sql_parameters_do_not_fit` before the statement is governed or run. A statement without placeholders is sent without `params`, as before.

**Required capabilities:** `QUERY_DEVELOPMENT`.

Governance violations on `POST /data/sql` return HTTP 403.

**Response.** Same format as `/data/graphql` (JSON rows by default, content-negotiated via `Accept`).

---

### `POST /data/sql/search_text`

Search the text columns the caller may read, and get each database's results as soon as it has finished. It is the same call as `SELECT * FROM provisa.search_text(...)` sent to `POST /data/sql`, with the same rights, masks, row rules, approval and audit record. That form gives one final ranked answer instead.

**Request body:**

```json
{
  "question": "late payment",
  "k": 10,
  "domains": "sales,support",
  "tables": "",
  "role": "org_admin"
}
```

Only `question` is required. `k` is the number of hits asked for from each database (10 when left out). `domains` and `tables` are comma-separated names that narrow the search. The `X-Provisa-Role` header selects the role as it does on `POST /data/sql`.

**Response.** `text/event-stream`, one JSON message on each `data:` line. The `type` field says which message it is.

| `type` | When | Other fields |
| --- | --- | --- |
| `start` | First | `sources`: the databases searched. `rows`: the columns that can't be searched, each with its reason |
| `source` | Once for each database, in the order they finish | `source`: the database. `rows`: its best hits, then its columns not searched. `remaining`: the databases still being searched |
| `done` | Last, when the search is complete | None |
| `error` | Last, when the search fails after it began | `detail`, `code` (`null` when the error has none) and `params` |

```text
data: {"type":"start","sources":["PostgreSQL 1","PostgreSQL 2",null],"rows":[]}

data: {"type":"source","source":"PostgreSQL 2","rows":[{"domain":"sales","table":"notes","column":"body","row_key":"7","snippet":"Their late payment was waived","score":0.91,"ranked_by":"meaning+keyword","mentions":"[]","not_searched":null}],"remaining":["PostgreSQL 1",null]}

data: {"type":"done"}
```

A row has the columns `provisa.search_text` returns; `mentions` is a JSON array as text. `not_searched` is `null` on a hit. On a column that was not searched it holds the reason, and only `domain`, `table` and `column` are filled beside it.

- **Names.** A database is named by the label of its type or brand in the source picker, such as `PostgreSQL` or `GitHub`. Where one search covers two alike they are numbered, and a name stands for the same database in every message of that search. `Provisa` is Provisa's own tables and views. `null` is the reference library, which counts as one database. Source ids are never sent.
- **Refused databases.** A database whose every read the role is refused is not listed, and the numbering does not show it. One refused after the search began gets no `source` message and is gone from the next `remaining`.
- **Slow and failing databases.** Neither fails the search. A column whose database answered with an error, or did not answer in time, is in that database's `rows` with the reason. The search ends in `error` when no database answered.
- **Keywords.** Each English word of the question is also searched in every form the dictionary gives it: `deliveries` finds `delivery`, `paid` finds `paying`, `went` finds `goes`. A row scores by the whole words it holds that are one of those forms. Words are not cut down to a stem, so a noun and a verb that are different dictionary words do not find each other by keyword: `deliveries` does not find `delivered`. A word the dictionary does not list, such as a name, a code or a word in another language, is searched as typed.
- **Ranking.** Each database's hits are ranked among themselves. Order the hits of several databases by `score`.
- **Time limit.** The search runs until its request's timeout is nearly reached, and then names what has not finished.
- **Cancel.** Close the request. The statements still running are cancelled through their drivers. [Three drivers have no cancel](engines.md#statements-that-cannot-be-cancelled).

A call refused before the first message is an ordinary HTTP error. The text of an `error` message is redacted as an HTTP error's is.

---

### `POST /data/query`

One endpoint for every query language. It accepts GraphQL, SQL or Cypher and detects which one it got.

Cypher queries can also be submitted to the Cypher-only `POST /data/cypher` endpoint.

**Request body:**

```json
{
  "query": "{ orders { id } }",
  "variables": {},
  "role": "org_admin"
}
```

`variables` holds a GraphQL query's variables, or a Cypher query's parameters keyed by name without the `$`. `POST /data/cypher` takes them the same way. On both endpoints, a Cypher request that sends `params` is refused with `400` and code `cypher.refused`.

Returns `{"data": ...}` for GraphQL, `{"columns": [...], "rows": [...]}` for SQL and Cypher.

The `X-Provisa-Redirect`, `X-Provisa-Redirect-Format` and `X-Provisa-Redirect-Threshold` headers apply to all three. See [Redirect](#redirect).

---

### `POST /data/sql/explain`

Explain or analyze a SQL statement through the governed pipeline.

The endpoint wraps the **governed** SQL in the dialect's EXPLAIN syntax, which is the statement that runs under the caller's role after RLS and masking. The plan you see is for the authorized version of the query. It isn't the plan of the raw input.

**Request body:**

```json
{
  "sql": "SELECT id, amount FROM orders",
  "role": "org_admin",
  "analyze": false
}
```

Set `analyze: true` to run EXPLAIN ANALYZE. The query executes and the plan carries real row counts and timings. Not every dialect supports ANALYZE; see the table in [Query plans and statistics](engines.md#query-plans-and-statistics).

**Response.** `{"plan": "<plan text or JSON>", "dialect": "trino", "analyzed": false}`

`400` when the dialect has no EXPLAIN support, or `analyze: true` is requested on a dialect that does not support it (e.g. SQLite).

---

### `GET /data/engine/state`

Return the engine shard's current state without waking it.

The UI polls this endpoint to show a startup banner while the engine is cold-starting. It never wakes the engine, so polling is safe and doesn't count as activity for the idle reaper.

**Response:**

```json
{"state": "ready"}
```

Possible values:

| State | Meaning |
| --- | --- |
| `always-on` | Desktop, self-hosted, or BYO coordinator; no lifecycle management |
| `ready` | Shard is up and accepting queries |
| `starting` | Cold-start in progress |
| `stopped` | Shard is scaled to zero |

---

### `POST /data/engine/prewarm`

Trigger an engine wake without running a query.

Returns `202 Accepted` immediately, and the wake runs in the background. Use it when you want the engine ready before the first query arrives, for example from a scheduler that runs queries a few minutes later.

**Response.** `202 Accepted`, body `{"started": true}`

---

### `GET /data/rest/{domain_id}/{table_name}`

Auto-generated plain REST endpoint for every registered table. The query string maps to GraphQL arguments and the request compiles and executes through the same pipeline (RLS, masking, routing) as GraphQL.

**Query parameters:**

- `limit`: max rows (≥ 1)
- `offset`: skip rows (≥ 0)
- `fields`: comma-separated field names as the GraphQL schema spells them, camelCase under the default naming convention, e.g. `?fields=orderId,amount` (defaults to all scalar fields). `filter` and `orderBy` field names follow the same spelling. JSON:API takes the physical column name instead (`fields[orders]=order_id`).
- `filter`: JSON array of `{"field", "comparator", "value"}` filter objects. A value is read as its column's type, so `"100"` on a number column compares as 100; a value its column's type cannot hold returns `400`.
- `where`: a whole condition as one JSON object, shaped as the GraphQL `where` argument: `_and`, `_or`, `_not`, every operator, and a relationship's own condition, e.g. `?where={"_or":[{"region":{"eq":"EU"}},{"customer":{"name":{"like":"A%"}}}]}`. Names follow the GraphQL spelling. A request gives `filter` or `where`; both together return `400`.
- `orderBy`: JSON array of `{"field", "direction"}` sort objects. `direction` is one of the six values of the [`orderBy` format](#orderby-argument-format). `field` may be a dot-path through a to-one relationship (`customer.name`); with `groupBy` it may be `aggregate.count` or `aggregate.<function>.<field>`.
- `fieldArgs`: the arguments of the fields read, as one JSON object keyed by the field's dot-path, e.g. `?fields=id,lines.sku&fieldArgs={"lines":{"order_by":[{"sku":"asc"}],"limit":2}}`. The key `""` is the table itself and takes the arguments with no parameter of their own, such as `distinct_on` or `having`. A path the request does not read returns `400`.
- `params`: the table's parameters as one JSON object keyed by parameter name, e.g. `?params={"region":"EU"}`. A table registered over an API, or a query table, has a parameter for each input its source takes. A read that leaves out a required parameter returns `400` naming it, as does a name the table has no parameter for. Each value is checked against its parameter's type.

Filter values and parameter values travel beside the GraphQL text the endpoint builds, as variables, so a value containing a quote is compared as written.

The authenticated role is required; unauthenticated requests return `401`. An OpenAPI spec for these routes is served at `GET /data/rest/openapi.json` with Swagger UI at `GET /data/rest/docs`.

**Response cache:** opt in with a request header, `Cache-Control: max-age=N` or `x-provisa-cache: true` (see [Response cache request headers](#response-cache-request-headers)). Every response carries `X-Provisa-Cache: HIT|MISS`, and `X-Provisa-Cache-Age` on a hit.

#### OpenAPI / Swagger UI Explorer

The OpenAPI explorer page (`/app/openapi`) embeds the Swagger UI in a sandboxed iframe. The spec is scoped to the role, so only tables and columns the current role can see appear, and the domain selector can narrow it further. The UI switches between light and dark themes by itself.

The page loads the spec HTML with `fetch()` instead of a direct iframe `src`. That way the request carries the session's bearer token, and Swagger UI's own relative requests resolve against the same origin.

Opened from an NL "Open in OpenAPI" link, or from "See it in OpenAPI" in the GraphQL page's Provisa panel, the page expands the target endpoint, fills in the query parameters from the URL it is handed (e.g. `aggregate`, `groupBy`) and clicks Execute, polling the DOM so that each step finishes before the next starts.

---

### `GET /data/jsonapi/{domain_id}/{table_name}`

Auto-generated [JSON:API](https://jsonapi.org)-compliant endpoint for every registered table. Same RLS, masking, and routing as GraphQL.

**`Accept` header:** must include `application/vnd.api+json` (the JSON:API media type) or the request returns `406`.

**Query parameters:**

- `fields[<type>]`: sparse fieldsets, e.g. `?fields[orders]=amount`. Names are the physical column names, e.g. `fields[orders]=order_id`, as are `filter[...]`, `sort` and the emitted attribute keys. REST takes the GraphQL spelling instead (`fields=orderId`).
- `filter[<col>]` / `filter[<col>][<op>]`: e.g. `?filter[region]=US`, `?filter[amount][gt]=100`. A value is read as its column's type; a value the type cannot hold returns `400`.
- `filter`: a whole condition as one JSON object, as the REST endpoint's `where`, with physical names: `?filter={"_or":[{"region":{"eq":"EU"}},{"order_total":{"gt":100}}]}`.
- `params`: the table's parameters as one JSON object keyed by parameter name, e.g. `?params={"region":"EU"}`, as on the REST endpoint. A missing required parameter returns `400` naming it; an unknown name or a value of the wrong type returns `400` with `source.parameter` set to `params`. Pagination links keep the parameter.
- `sort`: comma-separated, `-` prefix for descending, e.g. `?sort=-created_at,amount`. A key may be a dot-path through a to-one relationship (`customer.name`) and may end in `:nulls_first` or `:nulls_last`. With `groupBy` it may be `aggregate.count` or `aggregate.<function>.<column>`.
- `page[number]` / `page[size]`: pagination
- `page[offset]`: the rows skipped before the first page, for a start that is no multiple of `page[size]`
- `fieldArgs`: the arguments of the fields read, as on the REST endpoint, with physical names
- `page[total]`: `true` counts the rows the filter matches and returns `meta.total` and `links.last`. Without it the response carries `links.self`, `links.first`, `links.prev` and `links.next` only, and the database runs no count. Any value other than `true` or `false` returns `400`. Links in a response keep the parameter.
- `aggregate`: comma-separated aggregate functions to run instead of row retrieval: `count`, `sum`, `avg`, `stddev`, `variance`, `min`, `max`. Use `?aggregate=count,sum` to request a subset. Aggregate responses return `data: null` with results in `meta.aggregate`.
- `groupBy`: comma-separated column names; used with `?aggregate=` to group results. Only columns in the table's `DistinctOnColumn` enum are valid; the server returns `400` for any column the role cannot see.
- `includeNodes`: `true` to include base-table scalar columns (and joined dimension scalars named in `include=`) inside each group row's `nodes` array. Required when an NL group-by query also requests dimension details.

- `include`: comma-separated relationship names, physical spelling, e.g. `?include=order_items,shipment`. Each related resource is returned once in `included`, and each primary resource links what it includes under `relationships.<name>.data` (a list of resource identifiers for a to-many relationship, one identifier or `null` for a to-one).

Responses are resource objects with `type`/`id`/`attributes`. No table is refused because it declares no primary key. A resource's `id` is chosen in this order:

1. Its declared primary key. For a composite key, the values are joined by `:` in key order (`7:2` for order 7 line 2). A `:` or `\` inside a value is escaped with `\`.
2. The column an approved relationship points at.
3. A column named `id`.
4. The resource's position in the response.

A single-resource lookup (`GET /data/jsonapi/{domain_id}/{table_name}/{id}`) is offered only when the id is a real identifier, one of the first three. A table identified only by position responds to list requests and includes but not to single-resource lookups.

For `include`, a resource reached by a many-to-one relationship is identified by the column that relationship points at. A resource reached by a one-to-many relationship is identified by its primary key when one is declared, otherwise by its position among its parent's included resources. Every child row stays its own resource.

Errors follow the JSON:API error object shape.

**Response cache:** opt in with a request header, `Cache-Control: max-age=N` or `x-provisa-cache: true` (see [Response cache request headers](#response-cache-request-headers)). Every response carries `X-Provisa-Cache: HIT|MISS`, and `X-Provisa-Cache-Age` on a hit. Two forms that disagree return `400` as a JSON:API error object.

#### JSON:API commands {: #jsonapi-commands }

Commands assigned to a role are served at `/data/jsonapi/<domain>/commands/<name>`.

- A query-kind command: `GET /data/jsonapi/<domain>/commands/<name>` with the same `filter`, `sort`, `page[number]`, `page[size]` and declared-argument parameters table reads take. Rows are returned under `meta.rows`; a command row is not a resource, so there is no `data` envelope.
- A mutation-kind command: `POST /data/jsonapi/<domain>/commands/<name>`. The body is a JSON object whose `meta` field holds the command's arguments. The response carries the return value under `meta`.

The name `commands` is reserved: a table named `commands` is refused at registration, so the command path never shadows a table.

#### JSON:API Explorer

The JSON:API explorer page (`/app/jsonapi`) is a browser UI over these endpoints. Select a table from the domain-grouped list, then configure:

- **Fields.** Choose which columns to include (sparse fieldset); leave all unchecked to request every column.
- **Relationships.** Select FK-derived relationship names to sideload via `?include=`
- **Filter.** Field, operator (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `like`), and value.
- **Sort.** One field, ascending or descending.
- **Aggregate.** Pick group-by columns from the server-validated list, then check one or more aggregate functions; when group-by columns are selected, an "Include nodes" checkbox appends base-table scalar columns to each row.
- **Page size.** Resources per page, with first/prev/next/last navigation.

Results render in a formatted summary view (resource cards with clickable relationship anchors) or a raw JSON tab. The live request URL is shown and can be copied. Table selection and page size persist across sessions in `localStorage`.

When navigated from an NL "Open in JSON:API" link, the explorer pre-selects the table and seeds the aggregate picker from the NL-generated query parameters, then auto-runs the request.

---

### `POST /query/nl`

Submit a natural-language question. The service starts an async job and returns `202 Accepted` with a `job_id` immediately. Requires an LLM provider configured under the `ai_models` config section.

**Request body:**

```json
{"q": "How many orders were placed last month?", "role": "org_admin"}
```

`strict` sets what the generated queries may use: `"api"` (the default), `"sql_cypher"` or `"any_join"`. The last is answered as `"sql_cypher"` for a role that may not bypass approved relationships. `GET /query/nl/mode` lists the choices the acting role has, as `{"choices": [...]}`. The older values `true` and `false` still work, as `"api"` and `"any_join"`.

Returns `{"job_id": "<id>"}`. Exceeding the per-role NL rate limit returns `429` with a `Retry-After` header.

**Retrieve the result:**

- `GET /query/nl/{job_id}`: poll. Returns the job document.
- `GET /query/nl/{job_id}/stream`: SSE. One `branch` event per generation target as it completes, then a `done` event.

Three generation loops (Cypher, GraphQL, SQL) run in parallel, each validated through the compiler and refined on error. The prompt is scoped to the role's visible schema. The result document keys each branch by target:

```json
{
  "job_id": "<id>",
  "state": "complete",
  "branches": {
    "cypher":  {"query": "MATCH ...", "result": {...}, "error": null, "elapsed_ms": 41, "route": "direct"},
    "graphql": {"query": "{ ... }",   "result": {...}, "error": null, "elapsed_ms": 41, "route": "direct"},
    "sql":     {"query": "SELECT ...", "result": {...}, "error": null, "elapsed_ms": 41, "route": "direct"}
  }
}
```

`elapsed_ms` is how long the query took to run, and `route` is how it was answered: `direct` (by its source), `engine` (by the federation engine) or `cache`. Both are `null` for a branch with no query; `route` is also `null` for a JSON:API or OpenAPI row read, which its own endpoint answers.

A branch that runs out of iterations returns `query: null`, `result: null` and an `error` string. Every generated query runs under the consumer's rights with Stage 2 governance applied; the service never goes around governance.

#### The Ask your data page

**Ask your data** is an [agent](define-an-agent.md) that comes with Provisa, on the Agents page. It works within the domains and the role chosen in the question box. Enter asks, and Shift+Enter adds a line. The answer opens with a summary and the rows, drawn as a chart where they suit one and as a table otherwise. Beside them the page says how the question was answered, and below it shows the query in each language. You can ask a follow-up at the foot of the page.

#### NL Group-By with Dimension Details

Take an NL group-by query that also projects columns from a joined dimension table, such as "count of inquiries by user with user name and email". The runner derives per-field dot-paths (`dim_paths`) from the dimension columns in the SELECT. Those paths fill the `includeNodes=` parameter in the URLs generated for the JSON:API and OpenAPI panels, so those panels ask for the same joined-dimension fields the SQL and GraphQL branches resolved. Without them, `includeNodes=true` would return only the base aggregate table's own scalar fields.

On the gRPC panel, the generated `{Type}GroupByRequest` carries `include_nodes` (bool) and `include` (repeated string of relationship field names). The returned `{Type}GroupByRow` includes a typed `nodes` field with the dimension-detail rows.

---

### `GET /data/sdl`

Return the GraphQL SDL for a role's schema.

**Headers:** `X-Provisa-Role: <role_id>` (required)

**Query parameters:**

- `domain`: comma-separated domain IDs. When set, the response is filtered to the named domain(s) and tables reachable from them.

**Response:** `text/plain` GraphQL SDL.

---

### `GET /data/introspection`

Return GraphQL introspection JSON, optionally domain-filtered.

**Headers:** `X-Provisa-Role: <role_id>` (required)

**Query parameters.** `domain` takes comma-separated domain IDs.

**Response:** `application/json` introspection result.

---

### `GET /data/graph-schema`

Return the graph view of the role's schema: node labels and their relationship types, for Cypher/graph clients. Includes `pk_columns` per node label so callers can determine primary-key columns.

**Response.** `application/json` with `node_labels` (each carrying `pk`/`pk_columns`) and `relationship_types`.

Each relationship type also carries `junction_table_name` and `properties`. On a junction-backed edge, the first names the associative table it traverses, and the second lists that table's columns readable as `r.attr` and filterable in `WHERE`. On a foreign-key-backed edge the name is `null` and the property list is empty, which is how a client tells the two apart. The junction table itself is never a node label. It is the edge, so it has no pill in a graph client and no row in `node_labels`.

---

### `GET /data/domains`

Return domain IDs accessible to the requesting role.

**Headers:** `X-Provisa-Role: <role_id>` (required)

**Response:** `["sales", "support", ...]`

---

### `GET /data/schema-version`

Return the current schema version string. Combines a per-boot nonce with a rebuild counter. Clients use this to invalidate schema caches after server restarts.

**Response:** `{"version": "<boot-id>-<counter>"}`

---

### `GET /data/catalog`

Return the catalog of the role the request runs as: the tables that role is served, as the Arrow Flight listing gives them.

**Response.** `{"tables": [{"path": ["<domain>", "<table>"], "schema": "<base64>"}]}`. `schema` is the table's Arrow schema in the Arrow IPC encoding: each column under the name SQL reads it by, with its registered type, its description, and its key metadata (`primary_key`, `references`) in the field metadata. Commands and metrics are not listed.

The role is the one the auth layer established (`X-Provisa-Role` may request a held role, or a comma-separated set). A deployment with no auth provider lists the whole catalog, as the Flight listing does. The JDBC driver reads this route when the Flight port is unreachable.

---

### `GET /data/proto/{role_id}`

Return the auto-generated `.proto` file for a role.

**Response:** `text/plain` protobuf schema.

`{role_id}` is one role the caller holds, or a comma-separated set of held roles (`analyst,org_admin`), which is served as the set's meta-role: the union of what its members are granted. A role the caller does not hold is refused with `403 auth.role_not_assigned`, and a meta-role id named directly with `403 auth.meta_role_named`. `?domains=a,b` narrows the proto to those domains; a domain the role does not reach is refused with `403 data.domain_not_accessible`. A role with no data surface answers `404 data.no_proto_for_role`, an unknown role `404 data.no_role`, and a model that has not been built yet `503 data.schema_cache_not_ready`.

Each table in the role's schema produces a proto `message`. Relationships produce nested message fields. The service lists RPCs only for the tables at the root of the role's schema, the same tables its GraphQL `Query` type lists; a related table has its message and is reached through its relationship.

Add `?domains=a,b` to restrict the file to those domains. The service then lists RPCs for the chosen domains' own tables; tables related to them appear as messages.

The file follows the model. It is rebuilt with the role's schema whenever the model or the role changes, a meta-role's included. Type mapping: `integer → int32`, `bigint → int64`, `varchar → string`, `decimal → double`, `boolean → bool`, `timestamp → google.protobuf.Timestamp`.

---

### `GET /data/subscribe/{table}`

Server-Sent Events stream for real-time change notifications from a table.

Notification delivery uses a pluggable provider chosen per source type: PostgreSQL sources use `LISTEN/NOTIFY` (via asyncpg), MongoDB sources use Change Streams (`collection.watch()`), and Kafka sources use consumer groups. Each provider implements a common async watch interface. RLS filtering and schema validation apply regardless of provider. WebSocket and RSS sources are also supported.

**`X-Provisa-Sink` header.** Set it to a Kafka target (e.g. `kafka://broker:9092/topic`) to redirect change events to a Kafka sink instead of the SSE response. The server launches a sink consumer and returns `202 Accepted`, so no stream stays open.

### `POST /data/sources/{source_id}/signal`

Tells Provisa that a source changed, with no rows: the receiver of the `signal` change signal. Each table of the source whose change signal is `signal` (its own, else its source's) is treated as written, as a write through Provisa is: its cached responses are dropped, the materialized views over it go stale, and a build of its replica is asked for. A load-protected table's build waits for its off-peak window. `?table=schema.table` signals one table.

The caller's role needs the write right and must reach the domain of every table it signals. The answer is `202 Accepted` with the tables signalled:

```json
{"signalled": ["public.orders"]}
```

A source that does not exist, or a `table` it does not have, answers `404`; a source with no table on the `signal` change signal answers `409`, because nothing would be refreshed.

---

## Admin REST Endpoints

### Config

#### `GET /admin/config`

Download the current `provisa.yaml` as `application/x-yaml` with a `Content-Disposition: attachment` header.

#### `PUT /admin/config`

Upload a revised config YAML. The server writes a `.bak` backup, saves the new file, reloads the deployment's settings from it, and applies it to the model store as an explicit one-time seed: what the file declares is added or updated through the model store, and nothing is removed. A later restart reads the file's settings and never applies its model again; the model store alone owns the model after the first start.

**Request body:** Raw YAML content.

**Response:**

```json
{
  "success": true,
  "message": "Config uploaded and applied",
  "text_proposals": [
    {
      "source_id": "pg",
      "schema_name": "public",
      "table_name": "tickets",
      "proposal": {
        "status": "sampled",
        "error": null,
        "columns": [
          {"name": "notes", "prose": true, "ticked": true, "reason": "prose",
           "values": 100, "words": 12.0, "different": 0.97, "found": null}
        ],
        "key": ["id"],
        "suggested_key": null,
        "updates_followed": false,
        "suggested_timestamp": null
      }
    }
  ]
}
```

`text_proposals` is described under [Text proposals of an apply](#text-proposals-of-an-apply).

On reload failure: `{"success": false, "message": "<error>"}`.

#### Text proposals of an apply

`PUT /admin/config` and `POST /admin/import/hasura/apply` answer `text_proposals`: one entry for each table the apply registered for the first time, in the order the config declares them. A table the org already held gets no entry, so applying the same file again answers an empty list. A dry run registers nothing and answers none.

Each entry names the table (`source_id`, `schema_name`, `table_name`) and holds the `proposal` the registration form shows for it, read from a sample of the table's text columns:

| Field | Meaning |
|---|---|
| `status` | `sampled`; `failed` (the table is registered, the sample could not be read, `error` says why); `not_read` (nothing samples the source, or the table is withdrawn); `source_declares` (an application source, whose connector tags its own natural language columns) |
| `columns` | One per text column judged: `ticked` is what the form would tick `natural_language`, `reason` why, with `values`, `words` (median words) and `different` (share of distinct values) |
| `key` | The table's primary key. Empty: nothing is ticked, and `suggested_key` is the column the sample suggests |
| `updates_followed` | Whether the source feeds its own changes; when false, `suggested_timestamp` is the column the sample suggests as the row's last-modified time |

A proposal tags nothing. The config's `tag_assignments` state what is tagged.

The samples of one apply are read together, at most 8 tables at a time, so the answer waits for the slowest samples rather than for every sample in turn. A failed sample is answered beside the others and the apply stands.

`provisa apply` prints one line per proposal after the counts; `--json` prints the answer as it is.

#### `GET /admin/config/live`

Download the model as it stands, written as a configuration file. It holds the deployment file's settings, with every model section read from the model store: stores, regions, sources, domains, roles, data products, glossary terms, tables and their columns, relationships, metrics, tags and their assignments, row filters, commands, webhooks, scheduled triggers and naming rules. Applied to an empty model store, the file builds the same model. What the deployment seeds into every store (the built-in sources and their tables, the system domains, `org_admin` and `platform_admin`) is left out.

**Query parameter.** `sections` (optional) is a comma-separated list of model sections, e.g. `sources,tables`. Only those sections are written; an unknown name answers 400 `settings.export_unknown_section`.

The endpoint is open in every deployment to a caller with the deployment-settings right; the Configuration File section of the admin page exposes it as **Export Model**.

Returns `application/x-yaml` with `Content-Disposition: attachment; filename=provisa.live.yaml`.

#### `GET /admin/config/diff`

Returns both sides of the config diff, `original` (the startup baseline) and `current` (the live state), normalized the same way, so the comparison shows only real changes and ignores reordering and comment drift.

**Response:**

```json
{"original": "<yaml>", "current": "<yaml>"}
```

#### `POST /admin/config/patch`

Generate a unified-diff patch from the baseline to the posted config.

Send the revised YAML as the request body. The response is a `text/x-patch` file (`provisa.config.patch`) that `git apply` or `patch` can apply as it is, which is handy for committing config changes made in the UI through a CI/CD pipeline.

---

### Settings

#### `GET /admin/settings`

Return current platform settings as JSON.

**Response:**

```json
{
  "redirect": {
    "enabled": true,
    "threshold": 10000,
    "default_format": "application/vnd.apache.parquet",
    "ttl": 3600
  },
  "sampling": {
    "default_sample_size": 1000
  },
  "cache": {
    "default_ttl": 300
  },
  "naming": {
    "domain_prefix": false,
    "convention": "apollo_graphql"
  },
  "relationships": {
    "auto_track_fk": true
  },
  "otel": {
    "endpoint": "http://otel-collector:4318",
    "service_name": "provisa",
    "sample_rate": 1.0,
    "support_endpoint": "",
    "support_redact_sql_literals": true,
    "support_redact_attributes": []
  }
}
```

#### `PUT /admin/settings`

Updates platform settings at runtime. Every field is optional, and only keys present in the body are changed.

**Request body (partial example):**

```json
{
  "otel": {
    "support_endpoint": "https://telemetry.vendor.com/v1/traces",
    "support_redact_sql_literals": true,
    "support_redact_attributes": ["db.statement", "user.email"]
  },
  "cache": {"default_ttl": 600}
}
```

Updatable fields per section:

- `redirect`: `enabled`, `threshold`, `default_format`, `ttl`
- `sampling`: `default_sample_size`
- `cache`: `default_ttl`
- `naming`: `domain_prefix`, `convention`. Writes to the config file and triggers a schema reload.
- `relationships`: `auto_track_fk`. Governs foreign-key tracking only. A junction-backed relationship is declared on the table registration and is never inferred, so this setting does not reach it.
- `otel`: `endpoint`, `service_name`, `sample_rate`, `support_endpoint`, `support_redact_sql_literals`, `support_redact_attributes`

**Response:**

```json
{"success": true, "updated": ["otel.support_endpoint", "cache.default_ttl"]}
```

---

### AI Models

#### `GET /admin/ai-models`

Return the acting org's AI-model assignments, vector-model registry, and NL rate limit.

**Response:**

```json
{
  "ai_models": {
    "relationship_inference": {"vendor": "anthropic", "model": "claude-sonnet-4-5"},
    "sql_generation": "...",
    "...": "..."
  },
  "model_limits": {"anthropic": {"claude-sonnet-4-5": {...}}},
  "vector_models": [...],
  "ai_endpoints": [...],
  "nl": {"rate_limit": 20},
  "api_keys_set": {"anthropic": true, "openai": false, "jev": false},
  "deployment_keys": true,
  "restart_required_note": "AI model settings apply to this org and take effect on the next query."
}
```

`ai_models` has one entry per role: `table_description`, `column_description`, `relationship_inference`, `sql_generation`, `table_selection`, `mcp_chat` and `glossary_term_finding`. Each entry is a model name, or an object with `vendor`, `model` and an optional `fallback`. The model id in the example is illustrative.

API keys are never sent back. `api_keys_set` says only whether the org stored a key for each vendor and for Jev. A key the deployment's environment supplies is not counted. `deployment_keys` is `true` on an install of one organization, where a vendor with no key set falls back to the deployment's environment variable. On a server of many organizations it is `false`. See [Where an AI key comes from](secrets.md#where-an-ai-key-comes-from). Changes apply from the next request, with no restart.

#### `PUT /admin/ai-models`

Update the org's AI-model assignments, vector-model registry, or NL rate limit. Takes effect on the next request.

Each `vector_models` entry can say how its service is asked for embeddings:

| Field | Meaning | Default |
|---|---|---|
| `batch_texts` | The most texts one request holds | `null`, the provider's own limit |
| `batch_tokens` | The most tokens one request holds | `null`, the provider's own limit |
| `concurrent_requests` | How many requests run at a time | `4` |
| `price_per_million_tokens` | What the service charges, in USD per million input tokens. The registration form prices a table's first embedding run with it | `null`, no price and no cost shown |

A batch or request value that is not a whole number above zero is refused with a `400`, and so is a price below zero or one that is not a number.

#### `GET /admin/ai-models/vendors/{vendor}/models`

Return the model names a vendor currently serves, for the model picker.

The list is read live from the vendor's own list-models API, with the same key the org's calls to that vendor use ([Where an AI key comes from](secrets.md#where-an-ai-key-comes-from)). A model released after this build shipped can be selected the same day the vendor starts serving it.

`{vendor}` may also be the id of one of your enabled AI endpoints. Its models are then read from the endpoint's own address, with the endpoint's key.

| Status | Code | When |
|---|---|---|
| `400` | `ai_models.vendor_has_no_model_api` | The vendor publishes no list-models API and no enabled endpoint has that id. Enter the model name directly |
| `409` | `ai.key_required` | There is no key to use for the vendor |
| `409` | `ai.endpoint_key_unset` | The endpoint's key resolves to nothing |
| `409` | `ai.endpoint_key_from_server`, `ai.endpoint_address_from_server` | On a server of many organizations, the endpoint's key or address comes from the server's environment |
| `502` | `ai_models.vendor_list_failed` | The vendor rejected the listing with an HTTP error |
| `502` | `ai_models.vendor_unreachable` | The vendor could not be reached |

---

### Federation Engine

#### `GET /admin/federation-engine`

Return the current federation-engine selection, its connection config, and the full selectable-engine registry.

**Response:**

```json
{
  "current": "trino",
  "persisted": "trino",
  "registry": [
    {"key": "trino", "label": "Trino (embedded)", "fields": [...]},
    {"key": "duckdb", "label": "DuckDB", "fields": []}
  ],
  "note": "Changing the federation engine takes effect after the service is restarted."
}
```

The `current` key is the engine running right now; `persisted` is what is written to the config file and will load on the next restart. They diverge when the config was changed but the service has not restarted yet.

#### `PUT /admin/federation-engine`

Persist a federation-engine selection.

**Request body:**

```json
{"engine": "trino", "federation_engine_url": "http://trino-coordinator:8080"}
```

The selection is written to the platform config and takes effect after the next service restart, because the engine is chosen once at boot.

---

### Domain Policy

#### `POST /admin/domain-policy`

Change the acting org's domain policy (`use_domains` / `default_domain`).

The switch removes nothing. It is refused with `409` and code `settings.domain_policy_catalog_exists` while the acting org has a catalog: a registered table, a source or a domain the deployment did not seed. The refusal's `params` count each kind (`tables`, `sources`, `domains`). Delete those objects first, each through its own action, then switch. When a config file declares any of that catalog the code is `settings.domain_policy_catalog_in_config`: the next load would restore it, so the policy is set in the config file.

**Request body:**

```json
{
  "use_domains": true,
  "default_domain": "default"
}
```

`use_domains: null` clears the org's override and falls back to the deployment-level setting. `use_domains: false` requires `default_domain` (the single domain name all tables land in). The catalog rebuild is synchronous; the response returns once schemas are ready.

---

### Observability

#### `GET /admin/traces/recent`

Return up to N recent completed spans from the in-memory span buffer.

**Query parameters.** `limit` (default 50, max 200)

**Response:** `{"traces": [...]}`

#### `GET /admin/dashboard/usage`

The query figures behind the [Admin Dashboard](admin.md#admin-dashboard), for your organization. `period` is `24h`, `7d` or `30d`. Needs the `observability` right, and answers `409` when the query log is off.

#### `GET /admin/usage/export`

Usage by principal, data product, protocol surface and day, as CSV for a billing system. Provisa meters and exports; it does not invoice. `from` and `to` are dates in UTC, both included.

The columns are `day`, `user_id`, `user_name`, `product_id`, `source`, `stage`, `query_count`, `row_count` and `bytes_sent`, read from the governed table `ops.usage_by_principal`. Needs the `observability` right and a role that reads every one of those columns; the role's masks and row rules apply. Answers `403` when the role does not read them all, and `409` when the query log is off or the role's row limit would cut the export.

A query that reads two data products counts in full under each, so a person's lines added up over products come to more than that person's total. A query that reads none has an empty `product_id`. `bytes_sent` is what the caller was sent, cached answers included. The servers of a region share one record, so their usage is one number. A deployment of several regions records usage in each: take one export per region and add them.

A text cell that starts with `=`, `+`, `-`, `@`, a tab or a line break, such as a user id that is a phone number, is written with a leading `'`, so a spreadsheet shows it and does not run it. Strip that `'` when a program reads the file. The access review export does the same.

#### `POST /admin/query-engine/reload-catalog`

Hot-reload a named catalog in the federation engine coordinator via its REST API. Reconnects Provisa's internal connection and re-runs OTel DDL.

**Query parameters:** `catalog` (default `"otel"`)

**Response:**

```json
{"success": true, "errors": []}
```

#### `POST /admin/query-engine/restart`

Restart the federation engine container (single-node dev only).

**Query parameters.** `container` (defaults to `QUERY_ENGINE_CONTAINER` env var, then `"trino"`)

---

### Discovery

#### `POST /admin/discover/relationships`

Run relationship discovery while you wait. The run is stored like one started from the discovery dialog, and its proposals are kept as candidates.

**Request body:**

```json
{
  "scope": "domain",
  "domain_id": "sales",
  "kinds": ["foreign_keys", "semantics"]
}
```

`scope` is one of `"table"`, `"domain"` or `"cross-domain"`. A `"table"` scope compares the tables of that table's domain and needs `table_id` (integer). A `"domain"` scope needs `domain_id`. A `"cross-domain"` scope compares the tables of every domain. To compare chosen domains or tables, start a run with `POST /admin/discover/runs`.

The caller needs the `create_relationship` capability.

| Status | Code | When |
|---|---|---|
| `400` | `discovery.table_id_required` | `scope` is `"table"` and `table_id` is missing |
| `400` | `discovery.domain_id_required` | `scope` is `"domain"` and `domain_id` is missing |
| `404` | `discovery.table_not_found` | `table_id` names no registered table |
| `422` | — | The body has a field not named here, or `kinds` is empty |

`kinds` names at least one of `"foreign_keys"` and `"semantics"`. The `semantics` kind asks the model your organization assigns to relationship inference. When that model's vendor has no key to use, the request is refused with `409` and code `discovery.semantics_unavailable`.

**Response.** The run, the number of candidates found, their ids, and a report for each kind that ran:

```json
{"run": {...}, "candidates_found": 12, "stored_ids": [1, 2, 3], "foreign_keys": {...}, "semantics": {...}}
```

A run that fails answers `502` with code `discovery.run_failed`.

#### MDM mappings

An ended run can also propose views that translate an external MDM's crosswalk into Provisa's. [Entity resolution](entity-resolution.md) explains the review. Every route needs `create_relationship`.

| Method | Path | What it does |
| --- | --- | --- |
| `GET` | `/admin/discover/runs/{run_id}/mdm-mappings` | The tables that look like a crosswalk, each with its proposed view, what the view gives and the evidence. Answers `409` while the run is going |
| `POST` | `/admin/discover/mdm-mappings/sql` | The view for the readings you chose, where a column reads more than one way |
| `POST` | `/admin/discover/mdm-mappings/preview` | What your edited SQL gives. Body: `entity`, `sql` |
| `POST` | `/admin/discover/mdm-mappings` | Create the view. Body: `name`, `domain_id`, `sql`. Also needs `create_view` |

#### `GET /admin/discover/candidates`

List pending relationship candidates.

#### `POST /admin/discover/candidates/{candidate_id}/accept`

Accept a candidate and register it as a relationship.

**Request body (optional):** `{"name": "custom-relationship-name"}`

#### `POST /admin/discover/candidates/{candidate_id}/reject`

Reject a candidate.

**Request body.** `{"reason": "Not a real join"}`

#### `GET /admin/discover/candidates/rejected/count`

Return count of rejected candidates.

#### `DELETE /admin/discover/candidates/rejected`

Delete all rejected candidates.

---

### Source Crawl

#### `POST /admin/sources/crawl`

Crawl a data source to introspect its schema and register tables.

---

### Source Table Search

#### `GET /admin/sources/{source_id}/tables/search`

Search available (not yet registered) tables in a source by name.

---

### Table Profiling

#### `POST /admin/tables/{table_id}/profile`

Runs a column profile on a registered table: cardinality, min/max and null rates.

---

### Source Descriptions

#### `POST /admin/source-meta/db-description`

Generate LLM-assisted descriptions for a source's tables and columns.

---

### Object Storage

#### `GET /admin/org-storage`

Report the acting org's storage footprint against its platform allowance, and whether the org has registered its own store.

When the org has registered its own DSN, its materializations go there and are no longer counted against the allowance. The DSN itself is never returned.

#### `GET /admin/platform/orgs/{org_id}/storage`

The same report for a named organization. Requires a platform administrator.

#### `PUT /admin/platform/orgs/{org_id}/storage`

Register (or clear) a named organization's own materialization store. Requires a platform administrator; an organization that does not exist is a 404.

**Request body:**

```json
{"storage_url": "s3://my-bucket/provisa?region=us-east-1&access_key=..."}
```

The DSN is checked against the federation engine before it's accepted, so an unusable DSN fails at registration instead of hours later during a refresh. The value is encrypted at rest and never returned by GET.

Send `storage_url: null` to clear the org's own store and return its materializations to the platform store (and allowance). The org runtime is rebuilt in the same call, so the new store is effective immediately.

---

### Org Encryption

#### `GET /admin/org-encryption`

Return the org's current key status: fingerprint, id, and provenance. Never returns key material.

When the org has set no key, returns `{"configured": false}`. Every org starts in this state and inherits the deployment's key.

#### `PUT /admin/org-encryption`

Set or rotate the org's at-rest encryption key.

**Request body:**

```json
{"key_b64": "<32 raw bytes, base64-encoded>"}
```

Leave out `key_b64` to have Provisa generate a key. That's the safest choice, since the key never shows up in a clipboard or a request log. Supplying `key_b64` brings your own key.

Rotation adds a new active entry to the key ring and retains the old one, so data written under the previous key remains readable. Rotation is not re-encryption. There is no delete endpoint, because retiring the last key would make every wrapped payload unreadable.

The live ring is rebound in the same call, so the next encrypted write uses the new key immediately.

---

### Hasura / DDN Import

#### `POST /admin/import/hasura/preview`

Convert a Hasura v2 or DDN project archive into proposed Provisa config without writing anything.

**Request body:**

```json
{
  "filename": "my-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` is `"auto"` (detected from archive structure), `"hasura_v2"`, or `"ddn"`.

**Response:**

```json
{
  "config_yaml": "...",
  "warnings": ["..."],
  "summary": {
    "sources": 1, "domains": 2, "tables": 40,
    "columns": 180, "roles": 3, "relationships": 15, "rls_rules": 6
  }
}
```

Nothing is persisted. The preview is not cached server-side; `apply` takes the YAML you supply, so what applies is exactly what was reviewed (and optionally edited).

#### `POST /admin/import/hasura/apply`

Load a previously previewed config into the acting org.

**Request body:**

```json
{"config_yaml": "<yaml string>"}
```

An import is an explicit one-time seed of the acting org's model store, the same apply as `PUT /admin/config`: it adds and updates what the imported config declares through the model store, guards and versions included, and removes nothing it does not mention. There is no `replace` field. The engine catalogs of the sources it declares, the org's pools and its schemas are rebuilt before the response returns.

**Response.** `{"summary": {...}, "text_proposals": [...]}`. `summary` holds the counts of what the imported config declares. `text_proposals` is described under [Text proposals of an apply](#text-proposals-of-an-apply); the import page lists them after an apply.

---

### Apache Ossie Interchange

#### `GET /admin/ossie`

Export the org's governed model as an Apache Ossie (incubating) YAML document.

The document is built from live state on every request and never cached, so it can't be stale. Tables become `dataset` objects, columns become `field` objects, and relationships map to Ossie `relationship` objects.

Returns `text/yaml` with `Content-Disposition: attachment; filename=provisa.ossie.yaml`.

#### `GET /admin/dbt/sources`

Download the governed catalog as a dbt `sources.yml`, as one role is served it.

**Query parameter.** `role` is a role the caller holds, or any role for the holder of `access_config`.

Returns `text/yaml` with `Content-Disposition: attachment; filename=provisa.sources.yml`. An unknown role is a `404` with code `dbt_sources.unknown_role`. See [integrations](integrations.md#dbt-sources-file) for what the file contains.

#### `POST /admin/ossie/import`

Parse an Ossie YAML or JSON document and return proposed table and relationship registrations.

**Request body.** Raw Ossie YAML or JSON. Format is auto-detected.

**Response:**

```json
{
  "proposals": {
    "tables": [...],
    "relationships": [...]
  }
}
```

Nothing is registered. Use the admin UI's review screen to accept or trim proposals before any mutation fires.

---

### Actions (Functions and Webhooks)

All endpoints are under the `/admin/actions` prefix.

Every invocation, whether from GraphQL, SQL, Cypher, Bolt, Arrow Flight, MCP `run_sql` or Provisa gRPC, goes through one governed executor. It enforces command assignment (`visible_to`), the `write` right for a mutation, and governance, the same way each time. See [docs/integrations.md](integrations.md#invoking-commands-across-protocols) for the call syntax of each protocol.

#### `GET /admin/actions`

Return all tracked DB functions and webhooks.

**Response:**

```json
{
  "functions": [
    {
      "name": "random_grpc_set",
      "implKind": "grpc",
      "binding": {"target": "localhost:50071", "method": "/provisa.demo.RandomData/GetRandomSet"},
      "returns": "",
      "returnSchema": {
        "type": "array",
        "items": {"type": "object", "properties": {"id": {"type": "integer"}, "region": {"type": "string"}}}
      },
      "arguments": [],
      "visibleTo": ["admin"],
      "domainId": "pet-store",
      "description": "Demo gRPC command returning random rows",
      "kind": "query"
    }
  ],
  "webhooks": [
    {
      "name": "add-pet",
      "url": "https://petstore.example.com/pets",
      "method": "POST",
      "kind": "mutation",
      "approved": true
    }
  ]
}
```

Each webhook object carries an `approved` boolean. A webhook is approved once a steward executes its creation request; config-declared webhooks are auto-approved. An unapproved webhook is registered but not exposed on any surface.

#### `POST /admin/actions/functions`

Register a tracked function (command).

**Key fields:**

| Field | Required | Description |
| --- | --- | --- |
| `name` | Yes | Unique command name |
| `kind` | Yes | `"query"` → GraphQL Query field; `"mutation"` → Mutation field |
| `implKind` | No | How the command runs (see table below; default `source_procedure`) |
| `binding` | No | `implKind`-specific connection details (JSON object) |
| `returnSchema` | No | JSON Schema `{type:"array", items:{type:"object", properties:{...}}}`; makes the command set-returning on every surface |
| `arguments` | No | `[{name, type}]` argument definitions; positional order matters for SQL and Bolt callers |
| `visibleTo` | No | Role IDs the command is assigned to (empty: every role). A `mutation` also needs the `write` right |
| `domainId` | No | Domain for GraphQL placement and access control |

**`implKind` values:**

| `implKind` | What runs | `binding` fields |
| --- | --- | --- |
| `source_procedure` | Stored procedure on a registered source (default) | `sourceId`, `schemaName`, `functionName` |
| `script` | Server-side script (host code) | `script` |
| `http` | Outbound HTTP call | `url`, `method` |
| `grpc` | Outbound gRPC call to an external server | `target`, `method` |
| `python` | Python callable hosted by Provisa (host code) | `callable` (e.g. `"demo.py_functions:random_dataset"`) |

`script` and `python` are host code. While the deployment setting `commands.allow_host_code` is off, as it is by default, registering, updating or calling one is refused with HTTP 403 and the code `functions.host_code_refused` (see [Host code](commands.md#host-code)).

The demo command `random_grpc_set` (`implKind: grpc`) shows a set-returning command with `returnSchema` in practice; it is in `config/provisa-install.yaml`.

#### `PUT /admin/actions/functions/{name}`

Update a tracked function by name.

#### `DELETE /admin/actions/functions/{name}`

Delete a tracked function by name.

#### `POST /admin/actions/webhooks`

Registers a tracked webhook. Registering or updating a webhook queues a steward approval request, and the webhook becomes active on every surface only once a steward approves it. Webhooks declared in config are approved automatically. **Request body fields:** `name`, `url`, `method`, `timeoutMs`, `returns`, `inlineReturnType`, `arguments`, `visibleTo`, `domainId`, `description`, `kind`.

#### `PUT /admin/actions/webhooks/{name}`

Update a tracked webhook by name. Any edit resets approval to pending until re-approved.

#### `DELETE /admin/actions/webhooks/{name}`

Delete a tracked webhook by name.

#### `POST /admin/actions/test`

Test an action (function or webhook) by name.

---

### Agents

[Agents](define-an-agent.md) have two sets of routes. The first is for anyone entitled to the agent:

| Method | Path | What it does |
|---|---|---|
| `GET` | `/admin/agents` | The agents you may use |
| `GET` | `/admin/agents/{name}` | One of them |
| `GET` | `/admin/agents/{name}/contract` | What a call takes and the results it returns |
| `GET` | `/admin/agents/{name}/page` | The page's layout, and each setting with your value |
| `PUT` | `/admin/agents/{name}/settings` | Save your own settings. One left out goes back to its default |
| `POST` | `/admin/agents/{name}/widgets/{at}/rows` | The rows of the block at that place on the page, for the page values you send |

The second needs `agent_rw` in the agent's domain:

| Method | Path | What it does |
|---|---|---|
| `GET` | `/admin/agent-definitions` | The full definitions in your domains |
| `GET` | `/admin/agent-definitions/{name}` | One definition |
| `PUT` | `/admin/agent-definitions/{name}` | Create or replace an agent |
| `DELETE` | `/admin/agent-definitions/{name}` | Delete it. Refused while another agent uses it |
| `POST` | `/admin/agent-definitions/{name}/page` | The page a definition would draw, without saving it |
| `POST` | `/admin/agent-definitions/{name}/pin` | Add an answer from the conversation to the page |
| `POST` | `/admin/agent-definitions/{name}/plan` | The steps of a conversation as a fixed plan, to read and save |
| `GET` | `/admin/agent-widgets` | The blocks a page can hold, with their parameters |
| `GET` | `/admin/agent-models` | The providers a step can name. Add `/{provider}` for its models |

To talk to an agent over HTTP, see [the request and event format](embedded-agents.md#the-request-and-event-format).

### Roles

All endpoints are under the `/admin/roles` prefix.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/admin/roles/` | List all roles |
| `POST` | `/admin/roles/` | Create a role |
| `PUT` | `/admin/roles/{role_id}` | Update a role |
| `DELETE` | `/admin/roles/{role_id}` | Delete a role |

---

### Users

All endpoints are under the `/admin/users` prefix.

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/admin/users/` | Create a local user |
| `GET` | `/admin/users/` | List local users |
| `GET` | `/admin/users/{user_id}` | Get a user |
| `PUT` | `/admin/users/{user_id}` | Update a user |
| `PATCH` | `/admin/users/{user_id}/password` | Change password |
| `DELETE` | `/admin/users/{user_id}` | Delete a user |
| `GET` | `/admin/users/{user_id}/assignments` | List role assignments |
| `POST` | `/admin/users/{user_id}/assignments` | Add a role assignment |
| `DELETE` | `/admin/users/{user_id}/assignments/{assignment_id}` | Remove a role assignment |

Anyone can change their own password. Creating, changing or deleting an account otherwise asks for `user_management` in `prod`, whichever environment serves the request. Role assignments belong to one environment, so they ask for it there.

On a deployment with several organizations, an administrator sees only the accounts of their own organization's members. Any other account answers `404`. An account that also belongs to another organization, or holds a platform right the administrator lacks, can be changed only by that person or a platform administrator. Trying answers `403` with code `users.account_beyond_org`. The administrator can still remove that person from their organization.

---

### Organizations

All endpoints are under `/admin/orgs`.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/admin/orgs/` | List orgs |
| `POST` | `/admin/orgs/` | Create an org |
| `PUT` | `/admin/orgs/{org_id}` | Update an org |
| `DELETE` | `/admin/orgs/{org_id}` | Delete an org |
| `GET` | `/admin/orgs/{org_id}/members` | List members |
| `POST` | `/admin/orgs/{org_id}/members` | Add a member |
| `DELETE` | `/admin/orgs/{org_id}/members/{user_id}` | Remove a member |

Membership and invitations ask for `user_management` in the organization's `prod`. Where a deployment has several organizations, an organization's administrator can name only people who are already members, and anyone else answers `403` with code `orgs.member_by_invitation`. New people join by [invitation](#invites). A platform administrator can add anyone.

---

### Invites

All endpoints are under `/admin/invites`.

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/admin/invites/` | Create an invite |
| `GET` | `/admin/invites/` | List pending invites |
| `DELETE` | `/admin/invites/{token}` | Revoke an invite |

---

### Admin GraphQL

#### `POST /admin/graphql`

Strawberry GraphQL endpoint for all admin operations: source and table CRUD, relationship management, domain configuration, RLS rules, cache control, naming conventions, scheduled task management, and query compilation.

For the full schema reference (every Query field, Mutation field, and input/output type), see [Admin GraphQL API Reference](admin-graphql.md).

**Key mutations:**

```graphql
# Cache
mutation { update_source_cache(source_id: "sales-pg", enabled: true, ttl: 600) { success } }
mutation { update_table_cache(table_id: 1, ttl: 60) { success } }

# Naming conventions
mutation { update_source_naming(source_id: "legacy-db", convention: "camelCase") { success } }
mutation { update_table_naming(table_id: 1, convention: "PascalCase") { success } }

# Scheduled tasks
mutation { toggle_scheduled_task(name: "daily-report", enabled: false) { success } }

# Compile a query (returns enforcement metadata and routed SQL)
mutation {
  compile_query(input: {role: "admin", query: "{ orders { id } }"}) {
    sql semantic_sql trino_sql direct_sql route route_reason sources root_field
    enforcement { rls_filters_applied columns_excluded masking_applied }
  }
}
```

---

### Setup

#### `GET /setup/status`

Return first-run setup status. Always unauthenticated.

#### `POST /setup/`

Complete first-run setup.

---

## Health Check

#### `GET /health` or `HEAD /health`

Returns `{"status": "ok"}`. Always unauthenticated.

---

## Error Responses

| Status | Meaning |
| --- | --- |
| 400 | Invalid query, validation error, or SQL parse error |
| 401 | Missing or invalid auth token |
| 403 | Insufficient capabilities; governance violation |
| 404 | Role, resource, or config file not found |
| 422 | Missing required header (e.g. `X-Provisa-Role`) |
| 503 | Database or source not connected; dependency unavailable |
| 504 | Request timed out |

Governance violations on `POST /data/sql` return HTTP 403 with a structured body:

```json
{
  "detail": {
    "violations": [
      {"code": "V000", "message": "Table 'orders' is not accessible for role 'analyst'"}
    ]
  }
}
```

All other errors use: `{"detail": "<message>"}`.

---

## Arrow Flight Endpoint

Port `8815`. Native Arrow columnar transport over gRPC.

Queries and catalog discovery are both available on the same connection. The full governance pipeline (RLS, masking, sampling) is applied to every query.

Catalog discovery (`list_flights`, `get_flight_info`, `get_schema`, and a ticket with no `query`) lists what the caller's role is granted. With authentication on, the three ticketless calls take the credential from the `authorization: Bearer` call header and the role from `x-provisa-role`, and are refused without a credential; see [Integrations](integrations.md#arrow-flight-clients). A ticket carries the credential itself, in a `token` field.

**Ticket format** (JSON):

```json
{"query": "{ customers { name email } }", "role": "analyst", "variables": {}}
```

`variables` holds a GraphQL query's variables, or a Cypher query's parameters keyed by name without the `$`. For Cypher, see [Export large Cypher results with Arrow Flight](cypher-over-flight.md#a-raw-flight-ticket).

**Usage (Python):**

```python
import pyarrow.flight as flight

client = flight.FlightClient("grpc://localhost:8815")
ticket = flight.Ticket(b'{"query": "{ orders { id amount } }", "role": "admin"}')
# Stream batch-by-batch
for batch in client.do_get(ticket):
    process(batch.data)
# Or read all at once
table = client.do_get(ticket).read_all()
```

Most answers stream: Provisa sends each record batch as it reads it. Some are read whole before the first batch is sent, among them an answer from the response cache, a command's result, a SPARQL `SELECT`, a GraphQL query answered straight from one source, and a read from a source whose driver can't stream.

When Trino is the engine, its query results reach Provisa through the Zaychik Flight SQL proxy (`ZAYCHIK_HOST`, and `ZAYCHIK_PORT`, 8480 by default). There is no other route. If the proxy can't be reached, Provisa retries for up to `PROVISA_RETRY_BUDGET_SECS` (30 seconds by default), and then the request fails with the connection error.

**Warnings.** What an answer says about itself rides the stream as the `app_metadata` of a zero-row batch: `{"provisa_warnings": [{"code", "params", "message"}]}`. Warnings known before the rows are read come in a zero-row batch ahead of them. A warning known only once the rows are read comes in a second zero-row batch, the last of the stream: `statement.rows_cut` says the answer was cut at a row limit and more rows match. Read `app_metadata` on every batch, the last included.

---

## Protobuf gRPC Endpoint

Port `50051` (override with `GRPC_PORT` env var or `server.grpc_port` config).

Pass the role in the `x-provisa-role` gRPC metadata key. If absent, the server aborts with `UNAUTHENTICATED`.

Download the role-specific proto from `GET /data/proto/{role_id}`. Only tables and columns visible to that role appear.

```proto
service ProvisaService {
  rpc QueryOrders (QueryOrdersRequest) returns (stream Orders);
  rpc InsertOrders (InsertOrdersRequest) returns (InsertOrdersResponse);
}
```

Each table at the root of the role's schema produces a `Query{TypeName}` streaming RPC. These are the tables the role's GraphQL `Query` type lists. A table the role reaches only through a relationship has no RPC of its own, as it has no root field in GraphQL. `Insert{TypeName}` RPCs exist for schema symmetry but abort with `UNIMPLEMENTED`.

**Parameters.** A table with parameters (a table registered over an API, or a query table) has a `{TypeName}Params` message, one optional field per parameter named without its `_nf_` prefix, and `Query{TypeName}Request` carries it as `params`. Each value set there reaches the source as the parameter, bound into the statement; a name that is not one of the table's parameters is refused with `INVALID_ARGUMENT`, and a read that leaves out a required parameter is refused naming it. The HTTP gRPC proxy takes the same values as the body's `params` object (HTTP 400, code `data.invalid_parameter`, for an unknown name or a value of the wrong JSON type).

**Conditions, order and field arguments.** `Query{TypeName}Request` takes `filter` for equality on columns and `where` for a whole condition: a `google.protobuf.Struct` shaped as the GraphQL `where` argument, with the message's field names. `order_by` is a list of `{field, direction}`; `field` may be a dot-path through a to-one relationship. `field_args` is a `Struct` holding the arguments of the fields read, keyed by dot-path, with `""` for the table itself. The aggregate and group-by requests take `where` and `field_args` too, and the HTTP gRPC proxy takes all of them in its JSON body.

A method that is not part of the caller's role's service answers `UNIMPLEMENTED`.

`grpc_reflection.v1alpha` is enabled for service discovery without a pre-compiled proto. Reflection describes each caller the service of the role it is acting as: the same `.proto` that role downloads from `GET /data/proto/{role_id}`. It lists the Provisa service and the reflection service by name, and describes the Provisa service's file.

A reflection call is identified like any other gRPC call. With authentication on, the role comes from the caller's credential. With authentication off, name the role in `x-provisa-role`; on a deployment that serves more than one organisation, also name the organisation in `x-provisa-org`. A call without them is refused as `UNAUTHENTICATED`. On a deployment with authentication off, reflection stays disabled unless `server.grpc_allow_unsecured_reflection` is set.

```bash
grpcurl -plaintext -H 'x-provisa-role: analyst' localhost:50051 list
grpcurl -plaintext -H 'x-provisa-role: analyst' \
  -d '{}' localhost:50051 provisa.v1.ProvisaService/QueryOrders
```

The gRPC server starts when the model loaded at startup defines a gRPC service. Each call is then served from the model its worker holds. A table registered or changed while the server is running is served and described [within the propagation interval](environments.md#changing-the-model-of-a-running-server).

#### Aggregate and Group-By RPCs

When a table has `enable_aggregates` set, the generated proto includes two additional RPCs alongside `Query{TypeName}`:

- **`Query{TypeName}Aggregate`.** Returns aggregate scalars for the table (`count`; `sum`, `avg`, `stddev`, `variance` per numeric column; `min`, `max` per comparable column)
- **`Query{TypeName}GroupBy`.** Returns one row per group key with aggregate sub-fields and, optionally, base-table scalars and joined-dimension rows in a `nodes` field.

Both go through the same compiler aggregate pipeline as GraphQL's `{field}_aggregate` and `{field}_group_by` root fields, so there's no separate aggregate implementation.

**`funcs` field.** The request message accepts a `funcs` repeated-string field. Valid values are `count`, `sum`, `avg`, `stddev`, `variance`, `min`, and `max`. When `funcs` is omitted, every function the schema exposes for that table is requested. When set, only the named functions appear. If none of the named functions apply to the table's column types, the query falls back to `count`.

**`include_nodes` and `include` fields.** `Query{TypeName}GroupBy` requests may set `include_nodes: true` to include base-table scalar columns in each row's `nodes` field. The `include` repeated-string field names many-to-one relationship fields whose scalar columns are also nested inside `nodes`. This matches the JSON:API `?includeNodes=` / `?include=` behavior.

---

## JDBC Driver

The Provisa JDBC driver (`provisa-jdbc-<release>.jar`) exposes the semantic catalog to BI tools (Tableau, PowerBI, DBeaver).

**Connection URL:** `jdbc:provisa://host:port`

Domains map to JDBC schemas. Tables use their registered aliases. Columns use aliases and surface descriptions as `REMARKS`. Standard metadata methods (`getPrimaryKeys`, `getImportedKeys`, `getExportedKeys`) expose semantic relationships as PK/FK metadata.

**SQL support.** `SELECT * FROM <alias> [WHERE col = 'value']`.

The driver requests Arrow IPC redirect by default. Results stream batch-by-batch via `ArrowStreamReader`, bounded to one record batch in memory.

---

## `orderBy` Argument Format

The `order_by` argument uses `{column: direction}` objects with a 6-value direction enum:

```json
{
  "query": "{ orders(order_by: [{created_at: desc_nulls_last}]) { id created_at } }",
  "role": "admin"
}
```

Supported directions: `asc`, `desc`, `asc_nulls_first`, `asc_nulls_last`, `desc_nulls_first`, `desc_nulls_last`.

---

## Subscriptions

SSE subscriptions are available at `GET /data/subscribe/{table}`. Notification delivery uses a pluggable provider selected per source type: PostgreSQL sources use `LISTEN/NOTIFY`, MongoDB sources use Change Streams, and Kafka sources use consumer groups. RLS filtering and schema validation apply regardless of provider. WebSocket and RSS sources are also supported via the same endpoint.

---

## Business Glossary

The business glossary maps physical field names, as they appear in the source databases, onto a shared human vocabulary. Every column registered in the model gets a term automatically, so nobody has to enter anything to fill the glossary. Curators add definitions, relationships and experts on top of what the system derives.

### How Terms Are Derived

When Provisa registers or updates a table's columns, `normalize_term` (`provisa/core/glossary.py`) runs on every column name and produces a canonical phrase.

Normalization applies five rules in sequence:

1. Split on camelCase boundaries and separator characters (`_`, `-`, `.`, `/`, whitespace).
2. Case-fold the result to lowercase.
3. Expand a fixed abbreviation table (e.g. `cust` → `customer`, `amt` → `amount`, `dt` → `date`, `id` → `identifier`, `key` → `identifier`, `guid` → `identifier`).
4. Strip a trailing **proxy token** (`identifier`, `code`, `index`, or `reference`). A column named for its key or code is pointing at the underlying concept through a stand-in value, so the term should be the concept itself. The last remaining token is never stripped.
5. Qualify a **too-generic phrase** with the table's concept. When the full normalized phrase is a bare attribute word (`name`, `identifier`, `date`, `location`, `message`, `first name`, `last name`, and similar), the term becomes `<table concept> <phrase>`: `employees.first_name` → `employee first name`, `orders.id` → `order identifier`. One shared `name` term across unrelated tables would merge distinct meanings; qualification connects each column to its enclosing concept instead. The table concept is the table's business name, normalized with a singular head noun (`order_lines` → `order line`).

Native-filter pseudo-columns (`_nf_`-prefixed, or any column carrying `native_filter_type`) are query-parameter machinery and derive no terms.

Because `id`, `key`, `pk`, and `sk` all expand to `identifier` before the proxy check, three physically different column names land on exactly the same term:

| Physical name | After normalization |
| --- | --- |
| `cust_id` | `customer` |
| `customerId` | `customer` |
| `CUSTOMER_KEY` | `customer` |
| `txn_amt` | `transaction amount` |

The first three collapse to one term. `transaction amount` keeps both tokens because `amount` isn't a proxy. A bare `id` column, with no tokens before it, can't be stripped, so it normalizes to `identifier` and the term isn't empty.

Key columns don't take a normalized term. Every column of a primary key puts its ref on its table's Class term, and every column of a declared foreign key puts its ref on the target table's Class, whatever it is called. A keyed table with no Class proposes a draft one, named for its concept. See [Ontology](ontology.md#classes-properties-and-concepts) for the roles and how keys are placed.

### Lifecycle

Terms are **derived from semantic-layer membership**. The table repository is the one write path: it reconciles a table's columns on every save, and settles the terms a deletion leaves without refs.

**When a column is added.** Provisa looks up its term by name. If the term exists, the column gets a ref to it, and a term deprecated by losing its last column is revived. If no term exists yet, a draft one is created.

**When a column departs** (a schema change or a table removal), its ref is deleted and the term is **settled**. An uncurated term with no refs left is removed with its edges. A curated term (one with a definition, an edge, an expert, a tag or a retirement) is deprecated and kept, and so is any term whose removal would leave a Concept with no path to data.

Each term has one status: `draft`, `live`, `deprecated` or `retired`. The list, the detail and the meta view carry it. A curator changes it only through the status actions below; a `PATCH` that sets a status is refused. See [Ontology](ontology.md#status) for what each status means.

### Curation Endpoints

All endpoints are under `/admin/glossary` and need a configured org. Reading takes the `glossary_read` right, and every change takes `glossary_rw`, within the domains the caller may reach. Every change triggers a metadata publish.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/admin/glossary/terms` | List terms, each with its `status`, its `grounding`, `agent_visible` and its `findings` count. Query params: `q` (name/definition search), `include_deprecated` (default `true`) |
| `GET` | `/admin/glossary/terms/{term_id}` | Get term detail: definition, status, grounding, physical refs, typed edges, experts, tags, and for a `grounded_pending` term the drafts whose approval grounds it (`pending_on`). `table_relationships` lists the relationships its tables take part in, each with its name, its two ends and the table or junction it comes from, for the tables the caller may read |
| `POST` | `/admin/glossary/terms` | Create a Concept, a term with no columns or tables |
| `PATCH` | `/admin/glossary/terms/{term_id}` | Rename, set the definition, set a Concept's domains, or toggle export exclusion |
| `DELETE` | `/admin/glossary/terms/{term_id}` | Delete a term that holds no columns |
| `POST` | `/admin/glossary/refs/move` | Move one column's ref to a different term |
| `GET` | `/admin/glossary/terms/{term_id}/tables` | List the tables a Class grounds |
| `POST` | `/admin/glossary/terms/{term_id}/tables` | Ground a table on the term, making it the table's Class |
| `DELETE` | `/admin/glossary/terms/{term_id}/tables/{table_id}` | Unground a table; its keys return to its proposed Class |
| `POST` | `/admin/glossary/terms/{term_id}/approve` | Approve a draft term; it needs a definition |
| `GET` | `/admin/glossary/approvable` | The defined, grounded drafts you may approve together |
| `POST` | `/admin/glossary/approve` | Approve several such drafts together: `{"term_ids": [...]}`. One that isn't such a draft refuses the batch |
| `GET` | `/admin/glossary/terms/{term_id}/impact` | What `action` (`approve`, `retire` with `successor`, or `bind` with `table_id` and optional `column_name`) would change, changing nothing |
| `GET` | `/admin/glossary/stewardship` | The terms AI can see, the `grounded_pending` terms each waiting on one approval, and the approved terms that reach no data |
| `POST` | `/admin/glossary/terms/{term_id}/deprecate` | Deprecate an approved term |
| `POST` | `/admin/glossary/terms/{term_id}/retire` | Retire a term, moving its columns or tables to a successor |
| `POST` | `/admin/glossary/terms/{term_id}/restore` | Clear a retirement or a curator's deprecation |
| `GET` | `/admin/glossary/terms/{term_id}/applied-history` | A retired term's columns and tables as of the commit before its retirement |
| `GET` | `/admin/glossary/findings` | Each term with findings, and its findings |
| `POST` | `/admin/glossary/terms/{term_id}/edges` | Add a typed relationship edge between two terms |
| `DELETE` | `/admin/glossary/terms/{term_id}/edges` | Remove an edge (query params: `to_term_id`, `rel_type`) |
| `POST` | `/admin/glossary/terms/{term_id}/experts` | Tag a user as an expert or author for a term |
| `DELETE` | `/admin/glossary/terms/{term_id}/experts/{user_id}` | Remove a user's expert/author designation |
| `GET` | `/admin/glossary/people` | The org's members a term can name as expert or author: `user_id`, `email`, `display_name`. Takes `glossary_rw`, not `user_management` |
| `POST` | `/admin/glossary/terms/{term_id}/definition/generate` | Draft a definition for one term using the org's AI model; returns text only, and nothing persists until saved |
| `POST` | `/admin/glossary/definitions/generate` | Generate and persist definitions for every term that has none; never overwrites human-authored text |
| `POST` | `/admin/glossary/relationships/generate` | Propose and persist typed edges across the whole glossary using the org's AI model |

A term's role is derived from what it grounds and is never set. A `PATCH` or create that sets `is_abstract` is refused (`glossary.abstract_is_derived`).

**`POST /admin/glossary/terms` body:**

```json
{"name": "revenue", "definition": "Recognized net revenue after returns and discounts."}
```

**`POST /admin/glossary/terms/{term_id}/edges` body:**

```json
{"to_term_id": 42, "rel_type": "KIND_OF"}
```

Valid `rel_type` values: `KIND_OF`, `PART_OF`, `SYNONYM_OF`, `RELATED_TO`, `VALID_VALUE_OF`, `DERIVED_FROM`, `REPLACES`, `PREFERRED_TERM_FOR`, `TRANSLATION_OF`, `ANTONYM_OF`.

**`POST /admin/glossary/terms/{term_id}/experts` body:**

```json
{"user_id": "alice@example.com", "kind": "author"}
```

Valid `kind` values: `expert`, `author`.

**`POST /admin/glossary/refs/move` body:**

```json
{"table_id": 7, "column_name": "cust_id", "to_term_id": 12}
```

Moving a ref settles the term that lost it. Use it to merge two terms that normalization kept apart, for example when a source uses a non-standard abbreviation that the expansion table doesn't cover.

A move into a Class is refused (`glossary.term_is_class`), and so is a move of a key column, whatever the target (`glossary.key_column_derived`, naming the column, its table and its Class).

When the move would take `pii` off the column, it is refused with `409 tag.move_loses`, listing each column with the tags it `loses` and `gains`. Send the move again with `confirm_tag_loss` naming every lost tag, or with `carry_tags: true` to put the lost tags on the term the column moves to:

```json
{"table_id": 7, "column_name": "email", "to_term_id": 12, "confirm_tag_loss": ["pii"]}
```

Retirement and a relationship save or delete that re-homes key refs take the same two fields.

Deleting a term that still holds columns returns `400 glossary.invalid`, naming the tables. Retire it, or move its columns, first. Deleting a Class ungrounds its tables first, so their keys return to their proposed Classes.

**`POST /admin/glossary/terms/{term_id}/deprecate` body:**

```json
{"reason": "Superseded by net revenue", "retire_on": "2026-12-31"}
```

`reason` is required. `retire_on` is optional and can't be in the past; on that date the org's scheduler retires the term. Only an approved term can be deprecated.

**`POST /admin/glossary/terms/{term_id}/retire` body:**

```json
{"reason": "Merged into customer", "successor": 12}
```

`successor` is required when the term holds columns or tables. A Property's successor must be a Property or a Concept, and a Class's a Class or a Concept. The term's columns, or its tables with their keys, move to the successor, which gets a `REPLACES` edge to the retired term. The response lists each moved column's tag changes. Each refusal is a `400` naming the rule: `glossary.reason_required`, `glossary.successor_required`, `glossary.successor_is_self`, `glossary.successor_retired` or `glossary.successor_role`.

**`GET /admin/glossary/findings` response:**

```json
[
  {
    "term_id": 3,
    "term": "customer",
    "findings": [
      {
        "kind": "unlinked_tables",
        "code": "glossary.finding.unlinked_tables",
        "message": "the class is grounded in tables that same-entity relationships do not all join",
        "params": {"tables": "pg.public.customers, crm.public.contacts"}
      }
    ]
  }
]
```

The kinds are `unlinked_tables`, `class_and_attribute`, `tag_wrong_kind`, `retirement_blocked` and `no_data`. A term with no findings is left out, and a plain draft is not a finding. The endpoint reports and changes nothing.

**`PATCH /admin/glossary/terms/{term_id}`, `export_excluded` field:**

```json
{"export_excluded": true}
```

Setting `export_excluded` to `true` withholds the term from all metadata export snapshots, whatever its refs or role. Setting it back to `false` restores the term to the snapshot on the next publish. Curation data (definition, edges, experts) is unaffected.

### AI-Assisted Curation

The org's configured AI model can draft definitions and propose relationship edges across the whole glossary in one operation. Both bulk actions take the `glossary_rw` right and a configured org.

**`POST /admin/glossary/definitions/generate`**

Goes through every term in the glossary, skips those that already have a definition, and calls the org's AI model to draft one for each of the rest. Each draft is saved straight away, with no editor step, unlike the per-term draft endpoint (`POST /admin/glossary/terms/{term_id}/definition/generate`). A definition a person wrote is never overwritten, because a term that has one is skipped before any model call. One publish notification covers the whole batch.

Response:

```json
{"generated": 12}
```

`generated` is the count of terms that received a new definition. It is zero when every term already has one.

**`POST /admin/glossary/relationships/generate`**

Sends the full term list to the org's AI model with a prompt that specifies the ten allowed edge types (`KIND_OF`, `PART_OF`, `SYNONYM_OF`, `RELATED_TO`, `VALID_VALUE_OF`, `DERIVED_FROM`, `REPLACES`, `PREFERRED_TERM_FOR`, `TRANSLATION_OF`, `ANTONYM_OF`) and asks for only confident proposals. The model responds with a JSON array; each entry is validated before any write. Unknown term names, self-edges, and edge types outside the closed enum are silently dropped. Valid proposals are upserted idempotently. Re-running the action does not duplicate edges. One publish notification covers the batch. The endpoint returns `{"added": 0}` immediately when the glossary contains fewer than two non-deprecated terms.

Response:

```json
{"added": 5}
```

`added` is the number of edges written. An edge that already existed still counts. The upsert succeeds, but the edge's data doesn't change.

### MCP `search_terms` Tool

```
search_terms(query, role=None, limit=25)
```

Searches term names and definitions with a case-insensitive substring match, up to `limit` results, among approved terms, whether or not any data is tied to them, and defined drafts on a path to data that holds an approved term. Each result has `name`, `definition`, `status` (`approved` or `draft`), `grounding` (`grounded`, `grounded_pending`, or `not_grounded` when no data is tied to the term, whose refs, `bindings` and `paths` are then empty), physical refs (with `source_id`, `schema_name`, `table_name`, `column_name`), `bindings`, `experts`, `domains` and `paths`. Each path runs from the term down to the first term holding a binding. A step is a named term, `{term_id, name, status}`, or an undefined term as an anonymous `{hop}`, distinct per term; the data end also lists its `bindings`.

Use `search_terms` before writing SQL to find every physical field that represents a concept by name. For example, searching `"order date"` returns the term and all `order_dt`, `orderDate`, `ORDER_DATE` columns across every registered table.

### MCP Statistics Tools

```
describe(sql, role=None)
correlate(sql, columns, method="pearson", role=None)
regress(sql, target, features, kind="linear", role=None)
compare(sql, value, group, role=None)
forecast(sql, time, value, horizon, seasonal_periods=None, role=None)
```

Each tool takes a dataset defined by `sql` and runs it through the same governed pipeline as `run_sql`, as the caller's role: row rules, masks and redaction apply, SQL the pipeline refuses fails as it fails for `run_sql`, and a role the caller does not hold is refused. Each returns results, never the rows, with the method it used and the `n` it counted.

| Tool | Returns |
| --- | --- |
| `describe` | Per column: `count`, `missing`, `distinct`; for a number `mean`, `sd`, `min`, `max` and `quantiles` (p0, p5, p25, p50, p75, p95, p100); `top_values` (the five most frequent) |
| `correlate` | The `pearson` or `spearman` correlation `matrix` of the numeric `columns`, over the rows complete in all of them, and that `n` |
| `regress` | `kind="linear"`: ordinary least squares `coefficients` (`estimate`, `se`, `p_value`), `r_squared`, `adj_r_squared`. `kind="logistic"`: a two-valued `target`, maximum-likelihood `coefficients`, `pseudo_r_squared`, `auc` and the `positive_value`. A text feature becomes one indicator per value but its first |
| `compare` | Each group's `n`, `mean` and `sd`; for two groups Welch's t-test (`t`, `df`, `p_value`) and Cohen's d; for more, one-way ANOVA (`f`, `df_between`, `df_within`, `p_value`) and eta squared |
| `forecast` | `horizon` points past the last `time`, each with `value`, `lower` and `upper` (95% prediction interval), by exponential smoothing (ETS) with additive error, an additive trend from 10 points, and additive seasonality when `seasonal_periods` is given |

The engine computes what it can over every row the role reads: `describe`'s counts, distinct counts, means, standard deviations, minimums and maximums, and each group's `n`, mean and variance for `compare`. A fitted model, `describe`'s quantiles and top values read at most `mcp.stats_max_rows` rows (Admin → Settings → Limits; 100,000 by default). Every answer that reads rows gives `rows_read`, `row_cap` and `truncated`, and a role's own row limit is reported under `warnings` as it is for `run_sql`.

Stats tools return only results, so the rows behind an analysis never enter the model's context. That is data minimization by default. Access control is what limits what AI can learn. To keep identities out of its reach, grant the role it acts as only the columns that identify no one; a role that can read a column can aggregate it, and aggregates over small groups can still identify individuals. See [Security](security.md#statistics-over-mcp).

### Metadata Export

The glossary term graph is included in every `MetadataSnapshot` built by `build_snapshot`.

The export applies the same filters as the rest of the snapshot:

- Only approved terms publish, each with its grounding (`grounded`, `grounded_pending` or `not_grounded`), judged on the columns and tables that publish.
- A column publishes when it passes both the **Data Product** filter (the table's `data_product` flag must be `true`) and the **technical** column filter (columns tagged `technical` are withheld). A term whose refs are all withheld this way is withheld with them.
- An approved Concept publishes with its grounding, `not_grounded` when it reaches no published term.
- A term marked `export_excluded` is withheld outright.
- An approved term a curator deprecated since publishes with its `status`, `status_reason` and `retire_on`, for each catalog to map to its own deprecation marker.
- An edge between two terms publishes only when both endpoint terms publish.

Every vendor adapter publishes the term graph natively, into a glossary container that Provisa owns and creates idempotently. An existing catalog glossary is left alone:

| Provider | Container | Terms | Relations | Deprecation |
| --- | --- | --- | --- | --- |
| Apache Atlas | "Provisa Glossary" (glossary API) | glossary terms, definition on `longDescription` | KIND_OF → `isA`, SYNONYM_OF → `synonyms`, RELATED_TO/PART_OF → `seeAlso` | `[DEPRECATED]` shortDescription marker |
| Atlan | Provisa glossary by stable qualifiedName | `longDescription` (never the human-edited `userDescription`) | same Atlas mapping | `certificateStatus = DEPRECATED` |
| DataHub | `urn:li:glossaryNode:provisa.<org>` | `glossaryTermInfo` aspect per term | KIND_OF → Inherits, PART_OF → Contains (inverted), RELATED_TO/SYNONYM_OF → related terms | deprecation aspect; renames follow URN succession |
| OpenMetadata | Provisa glossary via `/v1/glossaries` | fqn-keyed PUT, renames PATCH-rebind by stored UUID | KIND_OF → native parent hierarchy, SYNONYM_OF → `synonyms`, others → `relatedTerms` | `entityStatus` |
| Collibra | Glossary-type domain "Provisa Glossary" | Business Term assets via the Import API | native Business Term relation types | asset status |

What counts is the binding. A matching name means nothing. Each published term's vendor id is recorded in `catalog_bindings` under the term's URN (`provisa://<org>/terms/<name>`), and Provisa changes or deletes a glossary item on the vendor side only when it holds that binding, or when the item lives in the container Provisa created. A glossary item with no Provisa binding came from the external system and is never touched. Updates read and merge, so fields a steward added to Provisa's own terms survive, and nothing is deleted when a term leaves the snapshot. Each term carries its role (class, property or concept) as a property of the term: `provisaRole` in DataHub's custom properties, an OpenMetadata custom property, the term's additional attributes in Atlas, Purview and Atlan, and the `Provisa Role` attribute in Collibra. In DataHub the org's Provisa node has a child node for each role, named Classes, Properties and Concepts. OpenMetadata has no glossary node other than a term, so each role is a group term holding the role's top-level terms, and a term with a `KIND_OF` parent stays beneath that parent. Provisa also assigns each term to the data it means. A class term is assigned to the published tables it grounds, a property term to its published columns, and a concept to nothing. Each assignment is written as the catalog's own automated one and attributed to Provisa: an `Automated` label in OpenMetadata, a term association attributed to Provisa's actor in DataHub, a semantic assignment whose source is Provisa in Atlas and Atlan, and a relation created by Provisa's user in Collibra. Provisa adds and withdraws only those, so an assignment a steward made is never removed or duplicated. An assignment is not withdrawn because a request failed. On Collibra the assignments go through the relations API rather than the Import API, because the import would replace a steward's relations of the same type. On Collibra in particular, the Import API replaces what it's sent, and safety rests on containment. The payload names only assets inside the Provisa glossary domain and relations only between Provisa terms, so steward glossaries and their relations are out of reach.

---

## Data Products

A data product groups tables published together for consumption, owned by exactly one domain. Fields follow the ODPS (Open Data Product Standard) vocabulary where Provisa already has the source of truth. The admin UI exposes Data Products under **Admin → Data Products**.

### Capabilities

| Capability | Grants |
| --- | --- |
| `data_product_read` | Read access to the `data_products` query field and the Data Products admin page. Seeded by default to `org_admin`, `analyst`, `developer`, and `modeler`. |
| `data_product_rw` | Create and delete mutations. Enables the New / Edit / Delete controls in the UI. |

### Admin GraphQL

All data product operations go through `POST /admin/graphql`.

**Query:**

```graphql
query {
  data_products {
    id
    domain_id
    name
    owner_role
    team_role
    purpose
    limitations
    usage
    version
    status
    sla
    support
    custom_properties
  }
}
```

Requires `data_product_read`.

**Create or update:**

```graphql
mutation {
  create_data_product(input: {
    id: "customer_360"
    domain_id: "sales"
    name: "Customer 360"
    owner_role: "data-product-owner"
    team_role: "sales-analytics"
    purpose: "Single view of a customer across all touchpoints."
    status: "active"
    version: "1.0.0"
  }) {
    success
    message
  }
}
```

`create_data_product` upserts: calling it with an existing `id` updates the record. Requires `data_product_rw`.

**Delete:**

```graphql
mutation {
  delete_data_product(id: "customer_360") {
    success
    message
  }
}
```

Deleting a product clears `product_id` from every member table, removing their membership. Requires `data_product_rw`.

### Field schema

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | `String` | Yes | Machine-readable stable identifier, e.g. `customer_360` |
| `domain_id` | `String` | Yes | Owning domain. Member tables must share this `domain_id`; mismatches are rejected at save time |
| `name` | `String` | Yes | Display name |
| `owner_role` | `String` | No | Role accountable for this product; distinct from the domain steward |
| `team_role` | `String` | No | Role whose holders maintain this product day-to-day; resolves to individuals |
| `purpose` | `String` | No | What this product publishes and why |
| `limitations` | `String` | No | Known constraints, caveats, or exclusions |
| `usage` | `String` | No | How to consume this product |
| `version` | `String` | No | e.g. `1.2.0` |
| `status` | `String` | No | e.g. `proposed`, `active`, `deprecated`, `retired` |
| `sla` | `String` | No | Service-level commitments as prose, because a product spans multiple tables and a structured SLA cannot unambiguously name which member it describes |
| `support` | `String` | No | Free-text support guidance |
| `custom_properties` | `JSON` | No | Arbitrary key-value metadata not covered by the standard fields |

Two more fields exist on the model but aren't exposed in `DataProductType` / `DataProductInput`. They are specific to the Snowflake Horizon Catalog:

| Field | Notes |
| --- | --- |
| `support_contact` | Email or URL; required by Horizon Catalog organization listing manifests |
| `publish` | `true` to publish Horizon listings immediately; new listings default to DRAFT |

### Table membership

A table joins a data product when its `product_id` field is set on the table edit form. The picker offers only products whose `domain_id` matches the table's own domain, so a table in domain `marketing` is never offered a product in domain `sales`.

Commands in the same domain may also be assigned as members.

### Metadata export filter

`build_snapshot` applies `data_products_only=True` for every catalog publish. Tables without a `product_id` are withheld from the snapshot, along with their relationship edges, lineage edges, and governance tags. Sources and domains always publish. Glossary terms publish only when at least one of their physical refs belongs to an exported (product-member) table.

A product with no exported members gets no snapshot entry, because a listing with no members would misrepresent the product to the catalog.

### Data product support by catalog target

`MetadataSnapshot.data_products` reaches every adapter, but only adapters whose platform has a native data-product concept publish it as an entity of its own; the rest publish the member tables (already filtered above) without a product grouping.

| Target | Data product representation |
| --- | --- |
| Snowflake Horizon | Each product becomes a `SHARE` over its member tables' physical addresses, wrapped in an internal `CREATE ORGANIZATION LISTING`, a native Horizon Catalog Data Product. `publish=true` takes the listing live immediately; otherwise it lands as DRAFT. |
| BigQuery Dataplex | Each product becomes an Analytics Hub listing via `/v1/dataProducts`. |
| OpenMetadata | Each product becomes a native `DataProduct` entity (`/api/v1/dataProducts`), with domain-derived ownership. |
| DataHub | Each product becomes a native `dataProduct` entity (`urn:li:dataProduct:...`) with its own `dataProductProperties`/ownership aspects. |
| Collibra | Each product becomes an asset of a `Data Product` community type, related to its member tables via a `Data Product groups Table` relation. |
| Atlan | Published as a custom `DataProduct` typedef guess. Atlan has no documented stable type name for this concept, so the mapping is best-effort. |
| Apache Atlas | Published as a custom `provisa_data_product` typedef with a `provisa_data_product_members` relation, because Atlas has no native data-product entity type. |
| OpenLineage | No entity of its own; member tables carry a `provisa_data_product` custom facet naming the owning product. |
