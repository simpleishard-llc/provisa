# SSE Subscriptions

Provisa supports real-time push over Server-Sent Events (SSE). Clients receive a stream of change events without polling.

## Sources

Subscriptions target a **registered table**:

| Source | `strategy` values available |
| -------- | ------------------------- |
| Table (PostgreSQL) | `native` (LISTEN/NOTIFY), `poll` |
| Table (non-PG RDBMS with a source `cdc` block) | `debezium`, `kafka`, `poll` |
| Table (federated view / any other source) | `poll` only |

### PostgreSQL trigger auto-installation

Provisa automatically installs `AFTER INSERT OR UPDATE OR DELETE` triggers on all **pre-approved** PostgreSQL tables at startup. These triggers call `pg_notify('provisa_{table}', ...)` so that subscriptions pick up raw DML as well as Provisa mutations.

If trigger installation fails (e.g. insufficient privilege, because the database role must own the table), Provisa falls back to watermark polling for that table, provided a `watermark_column` is configured. A warning is logged.

### Cross-datasource view subscriptions

For views that join multiple datasources via the federation engine, add a `watermark_column` to the table registration. The column must exist in the view SQL (it need not appear in the GraphQL schema):

```sql
-- Example: federated view with derived watermark
CREATE OR REPLACE VIEW orders_with_segments AS
SELECT o.*, s.name AS segment_name,
       GREATEST(o.updated_at, s.updated_at) AS _watermark
FROM postgresql.public.orders o
JOIN mysql.crm.customer_segments s ON o.customer_id = s.customer_id;
```

Register with `watermark_column: _watermark`. Provisa polls using `WHERE _watermark > <last_seen>`.

### Nested relationship subscriptions

When the subscription field selects fields from joined tables (via registered relationships), Provisa watches **all** involved physical tables simultaneously. A change to any joined table re-fires the subscription query.

## Endpoint

Subscribe to a table:

```http
GET /data/subscribe/{table}
Accept: text/event-stream
```

The connection stays open and emits one JSON event per change:

```text
data: {"event":"insert","table":"orders","row":{"id":43,"amount":55.00,"region":"east"}}

data: {"event":"update","table":"orders","row":{"id":42,"amount":199.00,"region":"west"}}
```

## Delivery Modes

Delivery is selected by `live.strategy` on the table config:

| `strategy` | Mechanism | Available for | Requires |
| ------------ | ----------- | --------------- | --------- |
| `native` | PostgreSQL `LISTEN`/`NOTIFY`, MongoDB Change Streams | PG, MongoDB | Nothing extra |
| `debezium` | Kafka topic from Debezium connector | Non-PG RDBMS tables | Source-level `cdc` block (Debezium + Kafka) |
| `kafka` | Arbitrary Kafka delta topic | Any Kafka-fed table | Source-level `cdc` block |
| `poll` | Watermark-based polling | Any table with a watermark | `watermark_column` |

### LISTEN/NOTIFY

Provisa issues `LISTEN <channel>` on a persistent PG connection. Provisa mutations fire `NOTIFY` automatically. External writers must call `NOTIFY <channel>, '<payload>'` after writes. This needs no additional infrastructure.

### Polling

Provisa re-executes the source query periodically, selecting only rows where `watermark_column > last_watermark`. Diffs are emitted as SSE events. Poll cannot see hard deletes, because a removed row leaves no advancing watermark. To make a delete visible, use a soft delete (e.g. set a `deleted_at` flag) that bumps the watermark column; the delete then arrives as an update event carrying the soft-delete marker.

Table poll config (in `provisa.yaml`):

```yaml
tables:
  - id: federated_orders
    source_id: federated-source
    live:
      strategy: poll
      watermark_column: updated_at
      poll_interval: 30
      outputs:
        - type: sse
```

### Debezium CDC

This needs a running Debezium connector writing to Kafka. Provisa consumes the Kafka topic and forwards change events to connected SSE clients.

CDC transport is configured once per source in a `cdc` block; topics are derived as `{topic_prefix}.{schema}.{table}` and never repeated per table. Each table then selects `strategy: debezium`:

```yaml
sources:
  - id: sales-mysql
    cdc:
      bootstrap_servers: kafka:9092
      topic_prefix: debezium
      # schema_registry_url: http://schema-registry:8081   # set for Avro; omit for JSON
    tables:
      - id: orders
        live:
          strategy: debezium
```

#### Message encodings

A Debezium topic is read in one of two encodings, and each message says which it is.

| Encoding | What the topic carries | What the source needs |
|---|---|---|
| JSON | The Debezium JSON converter's envelope, with or without the `schema`/`payload` wrapper | Nothing beyond the `cdc` block |
| Avro | The Confluent schema-registry wire format: a zero byte, a four-byte schema id, one Avro datum | `schema_registry_url`, and how to authenticate to it |

Avro messages are decoded with the schema their id names, fetched from the registry once and kept. A topic whose schema has evolved is read correctly, because every message names the schema that wrote it. Protobuf and JSON Schema topics are not read.

An Avro message is never read as JSON. Each way of failing to read one is refused:

| Situation | Refusal |
|---|---|
| Avro message, source names no registry | `subscribe.avro_topic_without_registry`, naming the topic |
| Registry down or not answering in time | `subscribe.schema_registry_unreachable` |
| Registry rejects the source's credentials | `subscribe.schema_registry_refused_credentials` |
| Schema id the registry does not hold | `subscribe.schema_id_unknown`, carrying the id |
| The id names a Protobuf or JSON schema | `subscribe.schema_not_avro` |

A registry that is down or rejects the credentials is refused when the subscription starts, before the stream opens. A registry lookup waits at most 5 seconds to connect and 10 seconds for an answer, and less when the request has less time left.

#### Schema registry authentication

`schema_registry_auth` names one method; the fields that method needs are checked when the source is saved.

| `schema_registry_auth` | Required fields | Sent to the registry |
|---|---|---|
| `none` (default) | — | No credentials |
| `basic` | `schema_registry_username`, `schema_registry_password` | HTTP basic authentication |
| `bearer` | `schema_registry_token` | `Authorization: Bearer <token>` (a static token) |
| `mtls` | `schema_registry_client_cert`, `schema_registry_client_key` | The client certificate, in the TLS handshake |

`schema_registry_ca` is optional with every method. It is a CA bundle to trust when the registry's certificate is not signed by a public authority.

The password and the token follow the secrets contract. A value typed in the source form is stored in the org vault and the source keeps a `${secret:NAME}` reference; a reference written in a config file (`${env:...}`, `${secret:...}`) is kept as written. The certificate, key and CA bundle are files the Provisa server process opens, named by absolute path.

```yaml
sources:
  - id: sales-mysql
    cdc:
      bootstrap_servers: kafka:9092
      topic_prefix: debezium
      schema_registry_url: https://schema-registry:8081
      schema_registry_auth: basic
      schema_registry_username: provisa
      schema_registry_password: ${secret:registry_password}
      schema_registry_ca: /etc/provisa/registry-ca.pem
```

## When a Stream Ends on a Failure

A stream that has opened has already answered `200`, so a failure after that point cannot be an HTTP status. The subscriber receives one last frame saying why, and then the stream closes. A stream never closes on a failure without that frame.

The frame carries what the same failure would be answered with on an ordinary request:

| Failure | Body |
|---|---|
| A refusal with a code (a schema registry's, a region's, a governance refusal) | `detail`, `code`, `params` |
| The request's deadline | `detail: "Request timed out"` |
| Anything unexpected | `detail: "Internal server error"`, `type` (the exception's type name) |

Every body also carries `subscription_id`. For an unexpected failure the message and traceback are in the server log under that id, not in the frame.

The table subscription (`/data/subscribe/{table}`) sends the body as the data of an event named `stream_error`:

```text
event: stream_error
data: {"detail": "Topic 'debezium.app.orders' carries Avro messages, and its source names no schema registry to read them with: set the source's schema registry URL", "code": "subscribe.avro_topic_without_registry", "params": {"topic": "debezium.app.orders"}, "subscription_id": "5f0c2a9d41b7e386"}
```

The event is not named `error`, because an `EventSource` raises its own `error` event when a connection drops and a listener could not tell the two apart. Listen for it by name:

```javascript
source.addEventListener("stream_error", (e) => {
  const { detail, code, params } = JSON.parse(e.data);
  source.close();
});
```

A GraphQL subscription keeps the GraphQL response shape, with the code and params under `extensions`:

```json
{"errors": [{"message": "…", "extensions": {"code": "subscribe.avro_topic_without_registry", "params": {"topic": "debezium.app.orders"}, "subscription_id": "5f0c2a9d41b7e386"}}]}
```

One case does not end a GraphQL subscription: when the re-read after a single change fails, that frame is sent in the same shape and the stream goes on to the next change. A failure of the initial read, of the change feed itself, or of starting it, is the last frame.

## Kafka Sink Redirect

Any GraphQL subscription can be redirected to a Kafka topic instead of streaming back to the client. Add the `X-Provisa-Sink` header to the subscription request:

```yaml
POST /data/graphql
Authorization: Bearer <token>
Content-Type: application/json
X-Provisa-Sink: kafka://broker:9092/my-topic
```

The server responds `202 Accepted` immediately and starts a background task that:

1. Watches for table changes using the same provider resolution as SSE (LISTEN/NOTIFY → asyncpg poll → federated poll)
2. Re-executes the equivalent query on each change
3. Publishes the result as a JSON message to the named Kafka topic

The sink runs for the lifetime of the server process. Restart the server to stop it.

**URI format:** `kafka://[broker:port]/topic`

- If `broker:port` is omitted, `KAFKA_BOOTSTRAP_SERVERS` env var is used (default: `localhost:9092`)
- `topic` is required

**Example (curl):**

```bash
curl -X POST http://localhost:8000/data/graphql \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "X-Provisa-Sink: kafka://kafka:9092/orders-live" \
  -d '{"query": "subscription { orders { id status amount } }"}'
# → 202 {"status":"streaming","sink":"kafka://kafka:9092/orders-live","table":"orders"}
```

### Kafka Sink as a Config-Level Second Output

A poll-based table subscription can simultaneously publish to a Kafka topic via `provisa.yaml`. SSE subscription and Kafka sink are both outputs of the same Live Query Engine. Each output tracks its watermark independently.

```yaml
tables:
  - id: active-orders
    live:
      strategy: poll
      watermark_column: updated_at
      poll_interval: 30
      outputs:
        - type: sse
        - type: kafka
          topic: provisa.active-orders
          bootstrap_servers: kafka:9092
          key_column: id
          role: analyst           # required: the rows are published governed as this role
```

A Kafka output publishes the table's rows governed as the role it names: its row rules, column visibility and masks apply as to a read by that role. An output without `role` is refused when the configuration loads.

## Security

All subscription modes enforce the same security pipeline as regular queries:

- RLS filters are applied to every emitted row
- Masked columns appear masked in events
- Role authorization is checked at connection time

## Client Example

```javascript
// Table subscription (LISTEN/NOTIFY)
const source = new EventSource('/data/subscribe/orders', {
  headers: { 'Authorization': 'Bearer <token>' }
});

source.onmessage = (e) => {
  const event = JSON.parse(e.data);
  console.log(event.event, event.row);
};
```
