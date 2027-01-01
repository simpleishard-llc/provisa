# Integrations

## Choosing a Connection Path

| Client type | Recommended path | Why |
| ------------- | ----------------- | ----- |
| BI tools (Tableau, Power BI, Looker) | JDBC | Arrow Flight columnar streaming over the wire; BI tools have a built-in JDBC wizard and benefit from high-throughput columnar delivery for large result sets |
| psql, DBeaver, any PG-compatible tool | pgwire (native PG driver) | Uses the driver you already have, with nothing extra to install |
| Python data stack (pandas, pyarrow) | `provisa-client` or raw ADBC | Streaming Arrow batches; no row serialization overhead |
| Spark, DuckDB, high-throughput pipelines | Arrow Flight (ADBC) | Unbounded columnar streaming direct to Arrow memory |
| Service-to-service (typed contracts) | Protobuf gRPC | Per-role generated proto; streaming rows; type safety |
| Web apps, scripting | HTTP (`/data/graphql`, `/data/sql`) | No driver; standard HTTP; full query language choice |
| REST clients (JSON:API standard) | `GET /data/jsonapi/{domain_id}/{table_name}` | JSON:API v1.0 envelope; sparse fieldsets, pagination, filtering via query params; no driver |

---

## pgwire: Native PostgreSQL Driver

Provisa implements the PostgreSQL wire protocol (protocol version 3.0). Any client that speaks PostgreSQL connects without a custom driver.

Enable it by setting `PROVISA_PGWIRE_PORT` (e.g. `5433`) before starting Provisa. It is disabled when unset or `0`.

### Why pgwire instead of JDBC?

The JDBC driver carries its queries over Arrow Flight, and you have to deploy `provisa-jdbc.jar` to use it. pgwire needs nothing extra. If you already have `psql`, DBeaver, SQLAlchemy or a PG JDBC driver, you're ready, which makes it the easier path when all you send is SQL.

Pick JDBC for BI tools that have a JDBC connection wizard built in and pull large result sets, where Arrow Flight's columnar streaming pays off. pgwire takes the same free SQL against the whole published schema, with less to set up.

### psql

```bash
psql -h localhost -p 5433 -U alice -d provisa
```

### DBeaver

1. New Connection → PostgreSQL
2. Host: `localhost`, Port: `5433`, Database: `provisa`
3. Username / password as configured in Provisa
4. No extra driver download required

### SQLAlchemy (Python)

```python
from sqlalchemy import create_engine

engine = create_engine("postgresql+psycopg2://alice:secret@localhost:5433/provisa")
df = pd.read_sql("SELECT * FROM sales.orders", engine)
```

Or with `asyncpg`:

```python
engine = create_engine("postgresql+asyncpg://alice:secret@localhost:5433/provisa")
```

### Authentication

The `password` field of the startup packet carries the credential, and what the credential *is* picks the method: a personal access token, an OIDC bearer token, or a password against the configured provider. Under the `basic` provider with `auth.scram: true` the password is proved through SCRAM-SHA-256 instead of sent. Client certificates are supported. In trust mode (`none`) the username maps directly to a role and the password is ignored.

The full surface × method table is in [Security Model](security.md#surfaces-and-credentials). MD5 is not supported; enable TLS (`PROVISA_PGWIRE_CERT` / `PROVISA_PGWIRE_KEY`) when running over an untrusted network.

### Limitations

- SQL only. GraphQL and Cypher are not accepted over pgwire.
- Not read-only. Rows of registered tables are written with `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `TRUNCATE` and `COPY ... FROM STDIN`, each admitted by the role's `write` right, its write restrictions and its row filter; see [Data writes](pgwire.md#data-writes-insert-update-delete-merge-copy-from-stdin).
- No definitions: `CREATE`, `ALTER` and `DROP` are refused with SQLSTATE 0A000, except a session's own temporary table; see [Definitions](pgwire.md#definitions-create-alter-drop). `COPY ... TO STDOUT` exports in `text`, `csv` and `binary`; `COPY ... FROM STDIN` reads `text` and `csv`.
- `information_schema` and `pg_catalog` queries are intercepted and answered from a DuckDB catalog shim, so schema discovery tools work correctly.

---

## JDBC Driver

The Provisa JDBC driver uses Arrow Flight as its underlying transport. It is the recommended path for BI tools with a JDBC connection wizard.

Queries run over Arrow Flight whenever the Flight port answers when the connection is opened, and results stream a batch at a time with their column types. The Flight port is taken to be the one beside the HTTP port (8815 beside 8001); set the `flight_port` property when it is not. If the Flight port is unreachable at connect, the connection uses the HTTP API for its queries and logs that at INFO. Once a connection is on Flight, an error from the server, such as a refused credential, a role the user does not hold or a failed statement, is raised to the caller with the server's message; it is not retried over HTTP.

Schema browsing (`getTables`, `getColumns`, primary and foreign keys) is read from the same Flight port, with the signed-in credential. The driver lists the catalog of the role it acts as, so a table or column that role is not granted does not appear. A key that refers to a table or column the role is not granted is not listed either. On a connection whose Flight port was unreachable at connect, the driver reads the same catalog over HTTP (`GET /data/catalog`). The server builds both listings with one function, so the tables, column names, types and keys do not depend on which port answered.

### Connection

Download [provisa-jdbc.jar](https://provisa.dev/dl/jdbc) (always the latest release) and add it to your tool's driver path.

The JDBC URL names the server's HTTP address. Put the `https://` address after `jdbc:provisa:` when the server has one:

```text
jdbc:provisa:https://<host>
jdbc:provisa://<host>:8001
```

The second form is plain HTTP. The port in the URL is the HTTP port, where the driver signs in. With no port in the URL the driver takes Flight to be on 8815.

| Property | Default | Description |
| ----------- | --------- | ------------- |
| `user`, `password` | none | Your Provisa sign-in |
| `role` | none | The role to act as; omit it to let Provisa derive the role from your identity |
| `flight_port` | the port beside the HTTP port | The Arrow Flight port. Set it when the URL names a port such as 443 |
| `flight_tls` | follows the URL | Whether Flight uses TLS, `true` or `false`; an https URL means TLS |

Set `role`, `flight_port` and `flight_tls` as connection properties or in the URL: `jdbc:provisa:https://<host>:443?flight_port=8815`.

Authentication uses standard JDBC `user` / `password` properties. The driver exchanges them for a session token and sends it on every request. A refused sign-in fails the connection with the server's status and reason. Provisa derives the role from the signed-in identity. The optional `role` property (or `?role=` in the URL) asks to act as one role the user holds, or a comma-separated set of them; a role the user does not hold is refused. On a deployment with no auth provider there is no sign-in, and the user name is taken as the requested role.

### Flight over TLS

Your session token travels on the Flight connection, so the driver encrypts that connection whenever the URL is https. It checks the server's certificate and host name before it sends anything else.

If the certificate doesn't check out, or the Flight port isn't serving TLS, opening the connection fails with the reason. The driver doesn't retry without TLS. If nothing is listening on the Flight port, queries go to the https address.

Set `flight_tls=false` when an https API sits in front of a plaintext Flight port on a private network, or `flight_tls=true` when only the Flight port serves TLS.

A server whose certificate comes from a private authority, or is self-signed, needs that authority in the trust store of the Java runtime your tool runs on. Import it into a trust store:

```bash
keytool -importcert -noprompt -alias provisa -file ca.pem \
  -keystore provisa-trust.p12 -storetype PKCS12 -storepass changeit
```

Then name the store in your tool's Java options. One store covers both sign-in and Flight, and it takes the place of the runtime's own list of public authorities:

```text
-Djavax.net.ssl.trustStore=/path/to/provisa-trust.p12
-Djavax.net.ssl.trustStorePassword=changeit
```

### BI Tool Setup

**Tableau**

1. Manage → Drivers → Install Provisa JDBC
2. Connect → Other Databases (JDBC)
3. URL: `jdbc:provisa://localhost:8001`
4. Enter your username and password when prompted

**DBeaver** (the JDBC path; the pgwire path is above)

1. Database → New Connection → JDBC
2. Driver: add `provisa-jdbc.jar`
3. URL: `jdbc:provisa://localhost:8001`
4. Enter your username and password in the Authentication tab

**Power BI.** Use the ODBC gateway with the Provisa JDBC-ODBC bridge (included in the installer).

---

## Arrow Flight Clients

Arrow Flight (port 8815) is the recommended path for data tools that support it. Most results stream as Arrow record batches while they are read, so a large one doesn't have to fit in Provisa's memory. [Arrow Flight Endpoint](api-reference.md#arrow-flight-endpoint) lists the ones that are read whole first.

### Python (`provisa-client`)

The recommended Python path wraps both GraphQL and Arrow Flight:

```bash
pip install "provisa-client[pandas]"
```

```python
from provisa_client import ProvisaClient

client = ProvisaClient("http://localhost:8001", token="provisa_pat_...", role="analyst")

# Arrow Flight → pyarrow Table (high-throughput, streaming)
table = client.flight("SELECT id, amount FROM sales.orders")

# Arrow Flight → pandas DataFrame
df = client.flight_df("SELECT id, amount FROM sales.orders")

# GraphQL → DataFrame
df = client.query_df("{ orders { id amount } }")
```

See [docs/python-client.md](python-client.md) for the full reference including DB-API 2.0, SQLAlchemy dialect, and ADBC.

### Cypher

The same calls take Cypher. [Export large Cypher results with Arrow Flight](cypher-over-flight.md) covers the notebook magic, query parameters, raw tickets, reading batch by batch, and what a node or a path looks like in Arrow.

### Python (raw PyArrow)

```python
import pyarrow.flight as flight

client = flight.connect("grpc://localhost:8815")
ticket = flight.Ticket(b'{"query": "SELECT id, amount FROM sales.orders", "role": "analyst"}')
df = client.do_get(ticket).read_all().to_pandas()
```

That ticket works where sign-in is off, and there it must name a role. With sign-in on, every ticket carries the credential in the JSON payload, as a `token` field, which holds a provider bearer token or a personal access token. The `role` field then *requests* a role, and you can leave it out; the server derives the identity's permitted roles and substitutes the authorized value, so a role string in a ticket is never the identity. See [Security Model](security.md#surfaces-and-credentials).

```python
import json

ticket = flight.Ticket(json.dumps({
    "query": "SELECT id, amount FROM sales.orders",
    "token": "provisa_pat_...",
    "role": "analyst",
}).encode())
```

Dial `grpc+tls://` when the server's Flight port serves TLS, so the token is encrypted on the way.

Browsing needs the credential too. `list_flights`, `get_flight_info` and `get_schema` carry no ticket, so they read the credential from the call's `authorization: Bearer <token>` header and the requested role from `x-provisa-role` (one role, or a comma-separated set of held roles). With authentication on, a browsing call without a credential is refused, and the catalog it returns is the authorized role's: the tables, columns and commands that role is granted, and nothing else. A catalog ticket (a ticket with no `query`) is answered the same way from its own `token` and `role`. A client must therefore send its credential before it browses; `provisa-client` does this in `list_tables()`. On a deployment with no auth provider these calls list the whole catalog and take no credential.

```python
options = flight.FlightCallOptions(headers=[
    (b"authorization", b"Bearer provisa_pat_..."),
    (b"x-provisa-role", b"analyst"),
])
for info in client.list_flights(b"", options):
    print(info.descriptor.path)
```

### ADBC

```python
import adbc_driver_flightsql.dbapi as adbc

conn = adbc.connect("grpc://localhost:8815", db_kwargs={
    "adbc.flight.sql.authorization_header": "Bearer provisa_pat_...",
    "adbc.flight.sql.rpc.call_header.x-provisa-role": "analyst",
})
cursor = conn.cursor()
cursor.execute("SELECT id, amount FROM sales.orders")
table = cursor.fetch_arrow_table()
```

This driver can't sign in with a username and password. To use those, connect with [`adbc_connect`](python-client.md#adbc) from `provisa-client`, which exchanges them for a token first.

### DuckDB

```python
import duckdb, pyarrow.flight as flight

client = flight.connect("grpc://localhost:8815")
ticket = flight.Ticket(b'{"query": "SELECT * FROM sales.orders", "role": "analyst"}')
arrow_table = client.do_get(ticket).read_all()

conn = duckdb.connect()
result = conn.execute("SELECT region, sum(amount) FROM arrow_table GROUP BY 1").df()
```

### Spark (PySpark)

```python
from provisa_pyspark import ProvisaDataSource

spark.dataSource.register(ProvisaDataSource)
orders = (
    spark.read.format("provisa")
    .option("uri", "grpc://localhost:8815")
    .option("token", "provisa_pat_...")
    .load("sales.orders")
)
```

Install it with `pip install provisa-pyspark`; it needs Spark 4.0 or later. [Spark data source](spark-data-source.md) lists the options and how a read is split across executors.

---

## Protobuf gRPC (port 50051)

This is the service-to-service path. Provisa generates a `.proto` per role and regenerates it whenever the model or the role changes. Each role sees only the tables and columns it has access to. The service has an RPC for each table at the root of the role's schema; related tables are reached through their relationships, as in GraphQL.

Download the proto for your role:

```bash
curl http://localhost:8001/data/proto/analyst > provisa_analyst.proto
```

Use `grpc_server_reflection` to discover the schema programmatically. Reflection describes the service of the role the call is acting as, the same file as the download above. With authentication off, a reflection call names its role like any other call:

```bash
grpcurl -plaintext -H 'x-provisa-role: analyst' localhost:50051 list
```

Every RPC must carry a credential in the `authorization` metadata key, either a provider token or a personal access token. `x-provisa-role` requests a role from the identity's permitted set; it is not a credential. Client certificates are supported. See [Security Model](security.md#surfaces-and-credentials).

Streaming queries emit one message per row; mutations are unary.

---

## Invoking Commands Across Protocols

A **command** is a registered tracked function or webhook: a callable registered in the Provisa model with a `kind` (`query` or `mutation`) and an `impl_kind` that describes how it runs. Every surface routes invocations through a single governed executor (`invoke_tracked_function`) that enforces command assignment (`visible_to`), the `write` right for a mutation, and governance uniformly.

| `impl_kind` | What runs | Binding fields |
| ------------ | ----------- | --------------- |
| `source_procedure` | Stored procedure on a registered source (default) | `sourceId`, `schemaName`, `functionName` |
| `script` | Server-side script | `script` |
| `http` | Outbound HTTP call | `url`, `method` |
| `grpc` | Outbound gRPC call to an external server | `target`, `method` |
| `python` | Python callable hosted by Provisa | `callable` (e.g. `demo.py_functions:random_dataset`) |

`script` and `python` are host code, allowed only where the operator turns on `commands.allow_host_code` (see [Host code](commands.md#host-code)).

When a command declares a `return_schema` (JSON Schema with `type: array, items: object`), it is set-returning, and every surface projects it as a typed row set. The demo command `random_grpc_set` (impl_kind `grpc`) is an external gRPC bridge returning random-valued rows; it is registered in `config/provisa-install.yaml`.

### Protocol matrix

| Surface | Syntax | Example |
| --------- | -------- | --------- |
| GraphQL | `kind=query` → Query field; `kind=mutation` → Mutation field; domain-prefixed when `domain_prefix: true` | `{ ps__random_grpc_set { id region amount } }` |
| pgwire / Arrow Flight / MCP `run_sql` | `SELECT * FROM fn(args)` or `SELECT fn(args)` | `SELECT * FROM random_grpc_set()` |
| Cypher HTTP (`POST /data/cypher`) | `CALL fn(args) YIELD cols` | `CALL random_grpc_set() YIELD id, region, amount` |
| Bolt (Neo4j Browser / driver) | `CALL fn(args)`; positional args map to declared argument names | `CALL random_grpc_set()` |
| Provisa gRPC (port 50051) | Unary `CallCommand(CommandRequest{name, args_json})` → `CommandResponse{rows_json}` | `grpcurl -d '{"name":"random_grpc_set","args_json":"{}"}' ... ProvisaService/CallCommand` |

The `kind` field controls GraphQL placement only. The SQL, Cypher, Bolt and gRPC surfaces accept both `query` and `mutation` commands identically.

---

## Apollo Federation

Provisa can act as a Federation v2 subgraph, exposing its published schema to an Apollo Router or Apollo Gateway.

### Setup

Enable federation in `config.yaml`, or per organization on **Admin → Domains → Settings**:

```yaml
federation:
  enabled: true
  subgraph_name: provisa-data
  role: partner
```

A supergraph cannot pass its caller's identity to a subgraph, so the subgraph serves as one declared role. `role` names it and is required when `enabled` is true. The router connects as an ordinary client acting as that role, and `_service` and `_entities` are offered on that role's schema only. Every entity the router fetches is read through the same governed path as any other query by the role, so its row rules, masks and column visibility apply.

Provisa generates `@key` directives on primary-key columns and `@external`/`@provides` on cross-subgraph relationships automatically.

### Register with Apollo Router

In your `supergraph.yaml`:

```yaml
subgraphs:
  provisa-data:
    routing_url: http://provisa:8001/data/graphql
    schema:
      subgraph_url: http://provisa:8001/data/graphql
```

The router's requests to Provisa carry the declared role's credentials. With authentication disabled, the `X-Provisa-Role` header selects it; in the router's `router.yaml`:

```yaml
headers:
  subgraphs:
    provisa-data:
      request:
        - insert:
            name: x-provisa-role
            value: partner
```

Run `rover supergraph compose --config supergraph.yaml` to generate the supergraph schema.

### Entities

Provisa responds to `_entities` queries for cross-subgraph joins. Any table with a designated primary key whose key columns the declared role can see is resolvable as a Federation entity. A representation whose row the role cannot read resolves to `null`.

---

## Hasura v2 / DDN Import

See [docs/import.md](import.md) for migrating from Hasura to Provisa.

---

## Kafka

See [docs/sources.md](sources.md#kafka-sources) for Kafka topic configuration as read-only tables and query result sinks.

---

## Data Quality Checkers

Soda Core and Great Expectations connect to Provisa through pgwire, like any other postgres client. That is the whole integration. The checker holds one postgres driver and scans the federated view, so a Snowflake table, an Iceberg table and a Mongo collection are all checked by the same contract dialect with no per-system checker.

The scan runs in a child interpreter, `python -m provisa.dq.worker`, which is the only place `soda_core` or `great_expectations` is imported. Nothing is linked into the server process, and a checker crash takes down a subprocess rather than the event loop.

Scan results land as ordinary source rows, so cadence, freshness, events, lineage, governance, RLS, the grid and export all apply without a second mechanism. Contract authoring, the result envelope and the derived registration are covered in [docs/sources.md](sources.md#data-quality-checkers).

### Installing a checker

Neither library ships by default. The installer asks which one you want, and the answer becomes `dq_checker: none|soda|gx` in `~/.provisa/config.yaml`. On the Docker tier `scripts/provisa` turns that into the `PROVISA_EXTRAS` build arg; on the native tier `first-launch.sh` installs the matching pyproject extra into the venv.

| `dq_checker` | Library | Licence | Hosted cloud plane |
| -------------- | --------- | --------- | -------------------- |
| `soda` | `soda-postgres` | Elastic License 2.0 | Refused (`cloud_eligible: false`) |
| `gx` | `great-expectations[postgresql]` | Apache 2.0 | Allowed |

Elastic License 2.0 bars providing the software to third parties as a hosted service, which is what running Soda inside the SaaS plane on a tenant's behalf would be. A hosted deployment that wants Soda points at a Soda endpoint the operator runs themselves. See [docs/configuration.md](configuration.md#data-quality-checkers-soda-great_expectations) for the connection keys.

---

## Apache Ossie Semantic Interchange

Provisa exchanges semantic models with Apache Ossie (spec 0.2.0.dev0, incubating; formerly Open Semantic Interchange) through a boundary adapter. Provisa's internal vocabulary is never renamed to Ossie's. The spec says breaking changes are likely, so the coupling stays inside the adapter.

The draft spec has changed shape without changing its version string. The adapter follows the
spec as it stands at `apache/ossie` commit `642cb894` (2026-10-10): one model per document,
with `version`, `name`, `datasets`, `relationships`, and `metrics` at the document's root, and
an enumerated `datatype`. The export is checked in the unit tests against that commit's
`core-spec/ossie-schema.json`.

### Export

The canonical export surface is a live HTTP endpoint. It derives the Ossie document from live state on every request, with no cache and no generation step.

```http
GET /admin/ossie
```

The response is a YAML document with `Content-Disposition: attachment; filename=provisa.ossie.yaml`.

The Metrics page also offers a **Download** button and a copyable endpoint URL in the Ossie
Interchange panel, both pointing to the same endpoint.

#### What is exported

The adapter maps Provisa objects to Ossie objects as follows:

| Provisa object | Ossie object | Notes |
| --- | --- | --- |
| `Table` | `dataset` | `source` = `catalog.schema.table`; primary/unique keys from column config and `UniqueConstraint` |
| `Column` | `field` | `expression` = column reference (ANSI_SQL dialect); time columns gain `dimension.is_time: true` |
| `Relationship` | `relationship` | Alias used as name when set; computed (function-target) relationships are skipped |
| `Metric` | `metric` | `name`, `expression` (ANSI_SQL), `datatype` (mapped as a column's is), `description`, `ai_context` |
| `modeling_role` / `modeling_history` | `custom_extensions[].vendor_name="provisa"` | Round-trip only; other tools may ignore |

A relationship over several columns lists each column in `from_columns` and `to_columns`. A
model with no table is refused with a `422`, because an Ossie document has at least one dataset.

Governance, RLS, lineage, and graph semantics are not exported. They may travel in the optional
`provisa` custom_extensions slot for round-trip fidelity, but interchange never depends on other
tools reading it.

A column type outside Ossie's vocabulary is written as `Opaque`, with the type's own name in the
field's `provisa` extension, which is what the spec directs for a known type it has no member
for. A column with no type recorded states no `datatype`. The adapter never maps to a type the
column does not have.

#### Type mapping

| Provisa / source type | Ossie `datatype` |
| --- | --- |
| `varchar`, `text`, `char`, `uuid`, `string` | `String` |
| `int`, `integer`, `bigint`, `smallint`, `int4`, `int8`, `tinyint` | `Integer` |
| `numeric`, `decimal` | `Decimal` |
| `float`, `double`, `real` | `Float` |
| `bool`, `boolean` | `Boolean` |
| `date` | `Date` |
| `time` | `Time` |
| `timestamp`, `datetime` | `DateTime` |
| `timestamptz`, `timestamp with time zone` | `DateTimeTz` |
| anything else | `Opaque`, with the type's name in the `provisa` extension |

Ossie's `Decimal` carries no precision or scale, so `numeric(10,2)` is exported as `Decimal`
and comes back from an import as `decimal`.

### Import

Import accepts an Ossie document (YAML or JSON) and returns registration proposals. Nothing is registered automatically, and imported definitions never skip the review step.

```http
POST /admin/ossie/import
Content-Type: text/yaml   (or application/json)

<ossie document>
```

The server parses the document with `parse_ossie_model`, which validates structure and returns an
`OssieImport` dataclass containing proposed tables, relationships, and metrics as plain dicts.
Any structural problem is a `400` with a path-named error, e.g.
`ossie import: missing $.datasets[1].source`.

The importer reads the flat document shape only. Three things are refused:

- A document that wraps its model in `semantic_model`, the shape the draft spec had before
  September 2026. The error says the document predates the flat shape and how to move it.
- A `version` other than `0.2.0.dev0`.
- A `datatype` that is not a member of Ossie's vocabulary; the error names the path and lists
  the members.

A proposed column or metric carries the type its Ossie datatype stands for (`Integer` proposes
`bigint`, `DateTime` proposes `timestamp`). `Opaque` proposes the type the `provisa` extension
names when the document came from Provisa, and no type otherwise. An `ai_context` given as an
object is read by its `instructions`.

A field is proposed as a column only when its expression is one column of the source. A field
whose expression is a computation is not proposed; the review screen names it under its table
as not imported. A field that renames its column is proposed as that column, with the field's
name as the column's alias. A dataset's `source` must have three parts,
`source.schema.table`; a query or a shorter name is refused, and the error says so.

#### Coming from dbt, Cube, Snowflake, and other semantic layers

The Apache Ossie project maintains converters between Ossie and other tools' model formats. Run
the converter for your tool, then post its output to the import endpoint or pick the file in the
review screen below. Provisa reads the Ossie document; it does not read the other tool's files.

| Coming from | Converter command | What it reads |
|---|---|---|
| dbt (semantic layer) | `ossie-dbt msi-to-ossie -i target/semantic_manifest.json -o semantic_model.yaml` | The `semantic_manifest.json` that dbt writes for MetricFlow |
| Cube | `ossie-cube import -i model/ -o model.yaml` | A Cube model directory, or individual cube and view files |

The same repository holds converters for Snowflake, Databricks, Microsoft, Salesforce,
ThoughtSpot, Sigma, Omni, Hex, GoodData, and others; each has its own README.

Two limits to know before converting:

- The dbt converter reads the semantic-layer manifest only. A dbt project without semantic
  models has nothing for it to convert. It drops conversion metrics, private metrics, and
  natural-key entities, and prints a warning for each.

- A converter's output follows the spec as that converter's own commit has it. Provisa reads
  the flat shape of `apache/ossie` commit `642cb894`; a converter older than September 2026
  writes the `semantic_model` wrapper, which Provisa refuses.

Both paths were run on 2026-10-10 with the converters installed from `apache/ossie` commit
`642cb894` (they are not published as packages; they install from the repository's
`converters/dbt` and `converters/cube` directories and need Python 3.11 or later). A model of
two tables, one relationship, and one metric was exported from Provisa, converted to a dbt
semantic manifest and to a Cube model, converted back to Ossie by `ossie-dbt msi-to-ossie` and
`ossie-cube import`, and read by `parse_ossie_model`:

| Path | Result |
|---|---|
| Cube model → Ossie → Provisa | Read. Tables, keys, column types, the relationship, and the metric all came back; the relationship's name was the converter's (`orders_to_customers`). |
| dbt semantic manifest → Ossie → Provisa | Read. Tables, primary keys, and the metric came back. Column types did not (the converter's output states none), and the relationship came back as the converter derived it from dbt entities, which was not the registered one. Review the relationships before applying. |

The dbt converter refuses a model in which any table has a unique constraint over several
columns ("MetricFlow entities cannot represent composite keys losslessly").

#### The review screen

In the UI, the **Import** button (Metrics page → Ossie Interchange panel) opens a file picker. After the document is posted and parsed, a review modal opens with every proposed table, relationship, and metric listed as a checked item. The modeler can uncheck anything to exclude it. Clicking **Apply** registers the checked items through the existing registration mutations: tables first, then relationships (which reference tables), then metrics.

The modeling role and history stored in a Provisa-exported Ossie document round-trip correctly
through import.

### dbt sources file

For a dbt project that does not use the semantic layer, Provisa writes a dbt `sources.yml`
directly. It is derived from the live model on every request.

```http
GET /admin/dbt/sources?role=<role id>
```

The response is YAML with `Content-Disposition: attachment; filename=provisa.sources.yml`. The
caller needs `org_settings`, and `role` must be a role the caller holds; the holder of
`access_config` may name any role. The Metrics page's interchange panel offers the same download
for the role in use.

The file lists each table the role is served, under a dbt source per source and schema (named
by the source id, or `<source>_<schema>` when a source has tables in more than one schema),
with the table's description, the served columns' descriptions, and these tests:

| The model states | The file writes |
|---|---|
| A primary key of one column | `unique` and `not_null` on that column |
| A primary key of several columns | `not_null` on each column |
| A unique constraint of one column | `unique` on that column |
| A relationship between two tables the role is both served | `relationships` on the source column, to `source('<source>', '<table>')` |

A column the role is not served is absent, as is a table with no served column. A key over
several columns has no standard dbt test; the file's opening comment names each one, and no
test is written for it. The model records no nullability, so `not_null` appears on key columns
only. The file carries no metrics, row security, masking, roles, or lineage, and its opening
comment says so.

A file generated from a model of two tables and one relationship was parsed by dbt-core 1.12.5
with dbt-duckdb 1.11.0: two sources and five tests, no warnings. dbt-core 1.9.11 does not read
its `relationships` tests, which nest their arguments under `arguments`; versions between the
two were not tried.

---

## Metrics Across Protocols

A governed metric's definition, meaning its expression, description and `ai_context`, travels with the
value into every query surface through one compiler expansion. There are no copies. The compiler
reserves the `metrics` schema for SQL access; each protocol then adds its own metadata channel.

### SQL / pgwire

Address any metric as a virtual relation in the `metrics` schema. The dimension columns you select
become the GROUP BY:

```sql
-- Grand total
SELECT value FROM metrics.net_revenue;

-- By region
SELECT region, value FROM metrics.net_revenue GROUP BY region;

-- By region and month, filtered
SELECT region, month, value
FROM metrics.net_revenue
WHERE net_revenue.status = 'completed'
GROUP BY region, month;
```

The compiler expands the `metrics.<name>` form into the real grouped aggregate before governance
runs. Column descriptions are surfaced as `pg_description` entries, so DBeaver and psql `\d+`
show them.

`SELECT *` is rejected, so name the columns you want.

### GraphQL

Metrics project inside the `_aggregate` root field as a `metrics` block.

The definition text (`description`, `ai_context`) appears in GraphQL introspection docs, so
schema-aware tools and codegen pick it up automatically.

### MCP (AI clients) {: #mcp-ai-agents }

Two tools expose metrics to MCP clients:

- **`list_metrics`.** Returns all governed metrics visible to the session, with `name`,
  `description`, and `ai_context`.
- **`query_metric`.** Accepts a metric name plus a dimension list and calls the compiler's
  semantic-SQL path, returning the aggregate result.

AI clients that call `list_metrics` before constructing a query select a governed metric by name
rather than writing aggregation SQL by hand. The `ai_context` field is the place to put the
definition text that guides correct selection.

### Arrow Flight

Metrics are addressable as metric flight descriptors returning Arrow tables.

Use the same `metrics.<name>` SQL form via the standard Flight SQL ticket path.

### Bolt / Cypher (Neo4j Browser)

Call a metric using the `provisa.metric()` procedure:

```cypher
CALL provisa.metric('net_revenue', ['region']) YIELD region, value
```

Fact and Dimension tables carry `:Fact` and `:Dimension` node labels in the federated graph, so
Bloom renders the star shape automatically.

### Natural language queries

The NL schema matcher resolves metric vocabulary in natural-language questions directly to a metric
plus dimensions, then generates semantic SQL.

Fact tables are tagged `[fact]` in the NL prompt; dimension tables are tagged `[dimension]`. The
matcher biases join paths fact-to-dimension when resolving questions.

### Streaming

Combine `view_metrics` with `materialize` to keep a metric view current as its inputs change, using
the existing materialization machinery. No new pipeline is required.

### Observability (OTel)

Metric evaluations are traced and exportable as OpenTelemetry metrics.
