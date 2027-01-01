# Export large Cypher results with Arrow Flight

Provisa answers Cypher over Arrow Flight as well as over HTTP and Bolt. Over Flight, the result reaches your program as Arrow record batches, ready for a data frame or a Parquet file. The queries on this page read the default demo's pets, so you can run each one as it stands.

Export as a role that holds the `full_results` capability and has no `max_rows`, whether set on the role or inherited from a parent role. Any other role gets a limited number of rows, as [Get every row](#get-every-row) explains.

## In a notebook: `%%cypher`

The shortest way in is a notebook cell. Install the client into the kernel, and give it your server and credential through the environment or a profile file, as [One call: `query()`](python-client.md#one-call-query) describes. Then load the magics:

```python
%pip install "provisa-client[notebook]"
%load_ext provisa_client.magics
```

```text
%%cypher pets --role org_admin
MATCH (p:PetStore:Pets)
RETURN p.name AS name, p.price AS price
ORDER BY price DESC, name LIMIT 3
```

The cell's result is a pandas DataFrame, and the name after the magic, `pets`, also binds it in the notebook:

| name | price |
| --- | --- |
| Lion 3 | 1600.0 |
| Lion 1 | 1500.0 |
| Lion 2 | 1500.0 |

The whole DataFrame is held in the notebook's memory. Streaming spares the server and does nothing for the notebook, so a result larger than the kernel's memory still fails there. For one that size, [save it to a Parquet file](#save-the-result-to-a-parquet-file).

This is Jupyter on your own machine or server. In the Notebook tab of Provisa's own UI, the same cell works, but Python runs in your browser and the answer comes back as JSON over HTTP.

### Save the result to a Parquet file

Add `--parquet` and a file name. The rows go to the file as they arrive, so the result can be larger than the notebook's memory:

```text
%%cypher --parquet pets.parquet --role org_admin
MATCH (p:PetStore:Pets)
RETURN p.name AS name, p.price AS price, p AS pet
```

The cell answers with the file's path, its row count and its size, and makes no DataFrame. If your role's [row limit](#get-every-row) cut the result, a second line says so. Put quotes around a file name that has spaces in it.

From Python, `query_to_parquet()` does the same:

```python
import provisa_client

saved = provisa_client.query_to_parquet(
    "MATCH (p:PetStore:Pets) RETURN p.name AS name, p.price AS price, p AS pet",
    "pets.parquet",
    role="org_admin",
    replace=True,
)
print(saved.path, saved.rows, saved.bytes)
```

On a `ProvisaClient` of your own, call `flight_parquet(cypher, "pets.parquet")`.

A file that already exists is refused before the query runs. Pass `--replace` in a cell, or `replace=True` in Python, to replace it. The client writes under a temporary name in the same folder and renames the file once the last row is in. If the read fails, no new file appears, and a file you asked to replace is still the old one.

Columns read back from the file as they are in the DataFrame, so a node or a relationship is [JSON text](#what-each-value-looks-like-in-arrow) in both.

Provisa's own Notebook tab refuses `--parquet`, because Python there runs in your browser and its files are in the page's memory. A connection whose `transport` is `http` refuses it too, since only Arrow Flight streams the rows.

## From Python: `flight()` and `flight_df()`

In a script, call the client yourself. `flight()` returns a pyarrow `Table`, and `flight_df()` returns a pandas DataFrame:

```python
from provisa_client import ProvisaClient

client = ProvisaClient("http://localhost:8001", role="org_admin")

cypher = "MATCH (p:PetStore:Pets) RETURN p.name AS name, p.price AS price"
table = client.flight(cypher)
df = client.flight_df(cypher)
```

Both read the stream to its end before they return, so both hold the whole result in memory. On a server with sign-in turned on, also pass `token=`.

### Query parameters

Pass the values of a query's parameters as the second argument, keyed by name without the `$`:

```python
cypher = "MATCH (p:PetStore:Pets) WHERE p.price < $max RETURN p.name AS name, p.price AS price"
cheap = client.flight(cypher, {"max": 500})
cheap_df = client.flight_df(cypher, {"max": 500})
```

## A raw Flight ticket

Any Arrow Flight client can send Cypher. The ticket is a JSON object, and the server recognizes the language from the query itself:

```python
import json
import pyarrow.flight as flight

connection = flight.connect("grpc://localhost:8815")
ticket = flight.Ticket(json.dumps({
    "query": "MATCH (p:PetStore:Pets) WHERE p.price < 500 RETURN p.name AS name, p.price AS price",
    "role": "org_admin",
}).encode())
table = connection.do_get(ticket).read_all()
```

If the query has parameters, add their values as `variables`, keyed as above. Add `token` when sign-in is on. [Arrow Flight Clients](integrations.md#arrow-flight-clients) covers credentials.

### Read it batch by batch

To keep only one batch in memory, loop over the reader instead of calling `read_all()`. This writes the same query to a Parquet file:

```python
import os
import pyarrow.parquet as pq

reader = connection.do_get(ticket)
with pq.ParquetWriter("pets.parquet.partial", reader.schema) as out:
    for chunk in reader:
        if chunk.app_metadata is not None:
            print(chunk.app_metadata.to_pybytes().decode())
        if chunk.data.num_rows:
            out.write_batch(chunk.data)
os.rename("pets.parquet.partial", "pets.parquet")
```

A batch holds at most 8,192 rows. One with no rows carries only warnings about the answer, which the loop prints. The rename comes last on purpose: see [When the read fails partway](#when-the-read-fails-partway).

## When to use Flight, and when Bolt

| You want to | Use |
| --- | --- |
| Load a large result into pandas, Polars, DuckDB or a Parquet file | Flight |
| Work in Neo4j Browser or Bloom, or keep code written for a Neo4j driver | [Bolt](cypher.md#connect) |
| Get nodes, relationships and paths as a driver's own objects | Bolt |

Flight suits results made of columns. If you mean to walk a graph object by object, Bolt gives you typed values where Flight gives you JSON text.

## What each value looks like in Arrow

| Cypher value | Arrow type | Content |
| --- | --- | --- |
| Integer | `int64` | |
| Float | `double` | |
| Boolean | `bool` | |
| String | `string` | |
| Decimal | `string` | Its exact digits |
| Date, time or duration | `string` | As Cypher writes it, such as `2026-01-02` |
| Node, relationship or path | `string` | JSON |
| List or map | `string` | JSON |

A node is one JSON object. This is `RETURN p` for the first pet:

```json
{
  "id": "PetStore:Pets|1",
  "label": "PetStore:Pets",
  "tableLabel": "Pets",
  "properties": {
    "available": 1,
    "breedName": "Siamese",
    "id": 1,
    "name": "Cat 1",
    "price": 380.0,
    "species": "cat",
    "_id": 1
  }
}
```

A relationship carries both of its end nodes in full, as `startNode` and `endNode`, beside its `identity`, `start`, `end`, `type` and `properties`. A path has two members: `nodes` and `edges`, each a list in the order of the path. A list, such as the one `collect()` makes, is a JSON array, and nodes inside it take the form above.

Read these columns with `json.loads`:

```python
reader = connection.do_get(flight.Ticket(json.dumps({
    "query": "MATCH path = (i:Inquiries)-[:HAS_PETS]->(p:Pets) RETURN path LIMIT 1",
    "role": "org_admin",
}).encode()))
path = json.loads(reader.read_all()["path"][0].as_py())
labels = [node["label"] for node in path["nodes"]]
```

For typed columns, return properties (`p.name`, `p.price`) in place of whole nodes. The result is smaller too, since each node repeats its property names in every row.

## Get every row

Your role applies over Flight exactly as it does elsewhere. Rows its row rules exclude never leave the server, and masked columns arrive masked.

So does its row limit. A role without `full_results` gets at most 100 rows unless your administrator has set [another limit](security.md#sampling). A role's own `max_rows` always applies, even to a role that holds `full_results`. A cut answer ends normally, and its last batch carries the warning `statement.rows_cut`. `flight()`, `flight_df()` and `%%cypher` don't pass it on. The loop above prints it.

Time is limited as well. A Flight request may take an hour by default, and your own reading time counts toward it. An administrator changes this with `server.limits.request_timeouts.flight`, in seconds. A role's `max_query_time_ms` applies when it is shorter.

## When the read fails partway

Rows are usually sent while the query is still running, so an error can come after some have arrived. The source may go away, or the time limit may pass.

- In a batch loop, the batches you have read are good. The next read raises an error with the reason, in most cases a `pyarrow.flight.FlightError`.
- `read_all()`, `flight()`, `flight_df()` and `%%cypher` raise the error and return nothing.

A stream can't be resumed. Run the query again from the start, and treat a file as complete only once the loop has ended without an error. A Parquet file closed after a failure opens like any other and is simply short, which is why the example renames it as its last step.

One such error is yours to fix. A column takes its type from the first rows, and a later value of another type ends the stream with an error that names the column. Give the column a single type in the query, for example with `toString()`.
