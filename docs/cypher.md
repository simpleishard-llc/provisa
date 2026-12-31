# Cypher Query Support

Provisa translates a subset of openCypher to SQL via the `provisa/cypher/` module. Queries are parsed by a custom recursive-descent parser (no external Cypher library), schema-resolved against the model, and emitted as SQL, then routed to the target execution engine.

## Implemented Features

### Clauses

| Clause | Status | Notes |
| -------- | -------- | ------- |
| `MATCH (n:Label)` | ✓ | Node patterns with labels, variables, inline properties |
| `OPTIONAL MATCH` | ✓ | Emits LEFT JOIN |
| `WHERE` | ✓ | Full expression support; applied after MATCH |
| `RETURN` | ✓ | Star, property access, expressions, aliases |
| `RETURN DISTINCT` | ✓ | Emits SELECT DISTINCT |
| `WITH` | ✓ | Emits a named CTE (`_w0`, `_w1`, …); supports `WITH … WHERE` |
| `ORDER BY` | ✓ | ASC / DESC |
| `SKIP` / `LIMIT` | ✓ | Maps to SQL OFFSET / LIMIT |
| `UNION` / `UNION ALL` | ✓ | Recursive union across sub-ASTs |
| `CALL { … }` | ✓ | Top-level call subquery decomposition via `cypher_calls_to_sql_list` |
| `CALL { WITH x … }` | ✓ | Correlated subquery → `CROSS JOIN LATERAL`; see §Correlated CALL |
| `CALL db.labels()` | ✓ | Returns node labels from the model; no SQL translation |
| `CALL db.relationshipTypes()` | ✓ | Returns relationship types from the model |
| `CALL db.propertyKeys()` | ✓ | Returns all property key names across all node types |
| `UNWIND` | ✓ | Array-to-rows expansion; first item becomes FROM, subsequent become CROSS JOIN UNNEST |

### Match Patterns

| Pattern | Status | Notes |
| --------- | -------- | ------- |
| `(n)` (unlabeled node) | ✓ | UNION ALL over all known types |
| `(n:Label)` | ✓ | Maps to the registered table for that GraphQL type |
| `(n:Label {prop: val})` | ✓ | Inline property filter becomes WHERE |
| `(a)-[:TYPE]->(b)` | ✓ | Directed, single hop |
| `(a)<-[:TYPE]-(b)` | ✓ | Backward traversal; join columns reversed |
| `(a)-[]->(b)` | ✓ | Any directed relationship a→b; UNION ALL if multiple types match |
| `(a)-[]-(b)` | ✓ | Bidirectional; expands to UNION ALL of all forward and backward relationships |
| `(a)-[:TYPE*..N]->(b)` | ✓ | Variable-length with upper bound; recursive CTE for self-referential, flat JOIN otherwise |
| `(a)-[:TYPE*]->(b)`, `[*n..]` | ✓ | Variable-length with no upper bound; walks up to the maximum depth (see below) |
| `(a)-[]->(b)-[]->(c)` | ✓ | Multi-hop chained JOINs |
| `(n:DomainLabel)` | ✓ | Domain label → UNION ALL subquery over all types in the domain |
| `(n:A\|B)` | ✓ | Label alternation → ad-hoc domain injected into label map; UNION ALL over matching types |
| `shortestPath(…)` | ✓ | One shortest path of the data for each pair of ends (see [Behaviour notes](#behaviour-notes)); a CTE per hop, a flat JOIN where the model has one route between the two labels, `WITH RECURSIVE` between nodes of one label when neither end is narrowed |
| `allShortestPaths(…)` | ✓ | Same as `shortestPath`, with every path of the shortest length for each pair |

### Expressions and Predicates

| Feature | Status | SQL mapping |
| --------- | -------- | ------------ |
| Property access `n.prop` | ✓ | `n."prop"` |
| Parameters `$name` | ✓ | Positional `$N` |
| Legacy parameters `{name}` | ✓ | Normalised to `$name` at parse time |
| Comparison `=`, `<>`, `<`, `>`, `<=`, `>=` | ✓ | Direct |
| `AND`, `OR`, `NOT` | ✓ | Direct |
| `IS NULL` / `IS NOT NULL` | ✓ | Direct |
| `IN [list]` | ✓ | SQL IN; Cypher `[...]` bracket syntax rewritten to `(...)` |
| `STARTS WITH` | ✓ | `starts_with(col, val)` |
| `ENDS WITH` | ✓ | `col LIKE CONCAT('%', val)` |
| `CONTAINS` | ✓ | `strpos(col, val) > 0` |
| `=~` regex | ✓ | `regexp_like(col, pattern)` |
| `exists(n.prop)` | ✓ | `(n.prop) IS NOT NULL` |
| `EXISTS { MATCH … }` | ✓ | Correlated `EXISTS (SELECT 1 FROM …)` subquery |
| `COUNT { MATCH … }` | ✓ | Correlated `(SELECT count(*) FROM …)` subquery |
| `COLLECT { MATCH … RETURN x }` | ✓ | Correlated `ARRAY(SELECT x FROM …)` subquery |
| `id(n)` | ✓ | The node's permanent integer id: the one Bolt sends for it and a GDS procedure answers as `nodeId`. No two nodes share one, whatever their labels. The key is a property (`n._id`). `elementId(n)` is the same id as text |
| `labels(n)` | ✓ | `ARRAY['Label']` |
| `keys(n)` | ✓ | `ARRAY['prop1', 'prop2', …]` |
| `type(r)` | ✓ | Resolved at compile time to `'REL_TYPE'` string literal; no runtime column |
| `length(p)` | ✓ | `_t.hops` for recursive CTE paths; `1` for flat JOIN paths |
| `CASE WHEN … THEN … ELSE … END` | ✓ | Direct (searched and simple forms) |
| Implicit GROUP BY | ✓ | Non-aggregated RETURN items become GROUP BY keys when any item has an aggregate |

### Map Projections

| Syntax | SQL mapping |
| -------- | ------------ |
| `n { .prop1, .prop2 }` | `MAP(ARRAY['prop1','prop2'], ARRAY[n."prop1",n."prop2"])` |
| `n { .* }` | `MAP(ARRAY[all props...], ARRAY[n."col",...])`, expanded from schema |
| `n { .*, extra: expr }` | All schema props plus named key; combined MAP |
| `n { key: expr }` | `MAP(ARRAY['key'], ARRAY[expr])` |

**Object properties.** A column holding a declared object (a remote GraphQL type's embedded object, or any column registered with object fields) is a map property: `RETURN n.address` gives it as a map, whatever form the engine returns it in, and the node `n` carries it among its properties. A remote GraphQL field pointing at a registered type, one object or a list, is not a property; it is reached over its relationship.

### Aggregation Functions

| Cypher | SQL |
| -------- | ----- |
| `count(*)`, `count(x)` | direct |
| `count(DISTINCT x)` | `count(DISTINCT x)` |
| `collect(x)` | `array_agg(x)` |
| `avg`, `sum`, `min`, `max` | direct |
| `stDev(x)` | `stddev_samp(x)` |
| `stDevP(x)` | `stddev_pop(x)` |
| `percentileCont(x, p)` | `approx_percentile(x, p)` |
| `percentileDisc(x, p)` | `approx_percentile(x, p)` |

### String Functions

| Cypher | SQL |
| -------- | ----- |
| `toLower(x)` | `lower(x)` |
| `toUpper(x)` | `upper(x)` |
| `ltrim(x)`, `rtrim(x)`, `trim(x)` | direct |
| `replace(x, a, b)` | direct |
| `reverse(x)` | direct |
| `split(x, d)` | direct |
| `left(x, n)` | `left(x, n)` |
| `right(x, n)` | `right(x, n)` |
| `substring(x, start, len)` | `substr(x, start+1, len)` (0→1 index) |
| `size(string)` | `char_length(string)` |
| `size(list)` | `cardinality(list)` |

### Type Conversion Functions

| Cypher | SQL |
| -------- | ----- |
| `toString(x)` | `CAST(x AS VARCHAR)` |
| `toInteger(x)` | `TRY_CAST(x AS BIGINT)` |
| `toFloat(x)` | `TRY_CAST(x AS DOUBLE)` |
| `toBoolean(x)` | `TRY_CAST(x AS BOOLEAN)` |
| `toStringOrNull`, `toIntegerOrNull`, `toFloatOrNull`, `toBooleanOrNull` | `TRY_CAST` variants |

### Math Functions

| Cypher | SQL |
| -------- | ----- |
| `log(x)` | `ln(x)` (natural log) |
| `log2(x)` | `log2(x)` |
| `range(start, end)` | `sequence(start, end)` |
| `abs`, `sqrt`, `ceil`, `floor`, `round`, `sign` | passed through |

### List Functions

| Cypher | SQL |
| -------- | ----- |
| `head(list)` | `element_at(list, 1)` |
| `last(list)` | `element_at(list, -1)` |
| `tail(list)` | `slice(list, 2, cardinality(list))` |
| `isEmpty(list)` | `cardinality(list) = 0` |

### List Comprehensions

| Syntax | SQL mapping |
| -------- | ------------ |
| `[x IN list \| f(x)]` | `transform(list, x -> f(x))` |
| `[x IN list WHERE p(x)]` | `filter(list, x -> p(x))` |
| `[x IN list WHERE p(x) \| f(x)]` | `transform(filter(list, x -> p(x)), x -> f(x))` |
| `any(x IN list WHERE p(x))` | `any_match(list, x -> p(x))` |
| `all(x IN list WHERE p(x))` | `all_match(list, x -> p(x))` |
| `none(x IN list WHERE p(x))` | `none_match(list, x -> p(x))` |
| `single(x IN list WHERE p(x))` | `cardinality(filter(list, x -> p(x))) = 1` |
| `reduce(acc = init, x IN list \| expr)` | `reduce(list, init, (acc, x) -> expr, acc -> acc)` |

### Pattern Comprehensions

| Syntax | SQL mapping |
| -------- | ------------ |
| `[(a)-[:R]->(b) \| b.prop]` | `ARRAY(SELECT b."prop" FROM ... WHERE a.fk = b.pk)` |
| `[(a)-[]->(b:Label) \| b.prop]` | type-inferred from the model; same ARRAY subquery form |

### Correlated CALL Subqueries

`CALL { WITH x MATCH (x)-[:R]->(n) RETURN n.prop AS alias }` translates to `CROSS JOIN LATERAL (SELECT n."prop" AS alias FROM ... WHERE x."pk" = n."fk")`. Rules:

- The outer-scope variable (`x`) must appear in `WITH`
- Multiple imported vars (`WITH a, b`) are supported
- The first relationship in the inner MATCH whose source is a lateral-bound var determines the inner `FROM` and join condition
- Non-correlated top-level `CALL { ... }` blocks (without `WITH`) are handled by `cypher_calls_to_sql_list`

---

## Writes

Cypher supports three write patterns through the `/data/cypher` endpoint, executed by `provisa/cypher/write_translator.py`.

| Cypher | SQL |
|---|---|
| `CREATE (n:Label {props})` | `INSERT INTO catalog.schema.table (cols) VALUES (vals)` |
| `MATCH (n:Label) WHERE … DELETE n` | `DELETE FROM catalog.schema.table WHERE …` |
| `MATCH (n:Label) WHERE … SET n.prop = val, …` | `UPDATE catalog.schema.table SET col = val, … WHERE …` |

Property names map to columns via domain-prefix stripping and alias resolution; Cypher scalar values are coerced to the target column type. The response body carries an `affected_rows` count.

A node's property is its column's published name: the column's alias when it has one, else the naming convention's name for it, the name GraphQL and SQL read it by, in `MATCH`, `RETURN`, `CREATE`, `SET` and `MERGE` alike.

A name that is no property of the label is null wherever it is read (`WHERE`, `RETURN`, `ORDER BY`, any expression), as a missing property is in Neo4j. A column the label does not publish (a governed object column) or the role may not see reads the same way, as null with no sign that it exists. A write is never silent. `CREATE` or `SET` of such a name is refused with `<Label> has no property <name>`.

Every node has one built-in property, `_id`, which is its key. It is the key column's value, or for a compound key the node's identity, `Label|v1|v2` (each key column in key order, a `|` or `\` in a value escaped by a `\`). `_id` works in `WHERE`, `RETURN` and `ORDER BY`, and every returned model node carries it among its properties. A node a graph session created has no key a statement wrote. It is answered with the properties it was given (`CREATE (:X {prop: 42})` returns `(:X {prop: 42})`), and its `_id` is the session's own handle on it. Where a source's own `_id` column is the key, as a MongoDB collection's is, the built-in reads the same value.

Rules:

- The label must resolve to exactly one registered table. Ambiguous or unknown labels are hard errors; no fuzzy matching. New labels or types cannot be created through Cypher.
- Every write is gated on the target table's write restrictions: the role needs the `write` right and a grant for the operation, and the columns written must be in the grant. A role without them is rejected at compile time.
- The backing source connector must support DML. Read-only sources (Trino-federated, Iceberg without a Delta connector) reject writes at translation time.
- A relationship backed by a foreign key or by columns on one of its end tables is read-only. Writing one is refused by name.
- A relationship backed by a registered junction table is writable as an edge. `CREATE (a)-[:TYPE]->(b)` inserts the junction row when both ends are already matched in the statement; `DELETE` of such an edge deletes that row; `SET` of its properties updates it. The write is governed exactly like any other write on the junction table: write restrictions, row rules, masks and the role's admission all apply. A relationship type the model does not register, or one registered between other labels than the two nodes it joins, is refused by name. Both end nodes must be matched in the same statement; a relationship write never creates its end nodes.
- Writes run through the full write pipeline: RLS injection and post-mutation hooks (response-cache invalidation, materialized-view stale marking, Kafka change events, hot-table reload).
- `MERGE` rewrites to MATCH then CREATE under the same write rules above. It is a governed model write when the result label names exactly one model table, and ephemeral otherwise.
- `DETACH DELETE` of a model node is governed when its label names exactly one model table and each relationship it detaches is a registered junction row. A foreign-key relationship cannot be detached and is refused by name.
- `REMOVE n:Label` takes a session label off a node. `REMOVE` of a model node's properties is refused.

---

## Protocol Access

Cypher reaches the same governed pipeline over three transports:

- **HTTP.** `POST /data/cypher` with a JSON body (`{"query": "...", "params": {...}}`). Returns typed rows, or `affected_rows` for writes. Graph variables in the `RETURN` clause serialize as JSON: nodes carry `id`, `label`, `tableLabel`, and `properties`; edges carry `identity`, `start`, `end`, `type`, `properties`, `startNode`, and `endNode`; paths carry `nodes` and `edges`. Registered commands are also callable here via `CALL fn(args) YIELD col1, col2`, and positional args map to the command's declared argument names in order.
- **Bolt.** A Neo4j-compatible binary protocol server (PackStream codec, chunked framing) that lets Neo4j Browser, Bloom, and Bolt drivers run Cypher over the federated graph. It starts when `PROVISA_BOLT_PORT` is set to a non-zero value and is disabled by default; set `PROVISA_BOLT_CERT` / `PROVISA_BOLT_KEY` for TLS. Connect with `bolt://` or `neo4j://`; over TLS, `bolt+s://` or `neo4j+s://`. On `neo4j://` the driver asks for a routing table, and Provisa answers with one server, itself, at the address the driver connected to, so a proxy or a mapped container port works. A client that sends no address is given `PROVISA_HOSTNAME` (`server.hostname`) and the Bolt port; if that isn't set, the request fails and names the setting. Bolt auth maps principal to user and database to role: `SHOW DATABASES` lists one entry per (view × role) pair, named `provisa_<role>` (business domains) or `provisa_ops_<role>` (with system/meta/ops domains); `:use` selects the active role and view. Relationships receive durable integer IDs via a `rel_ids` table, mirroring the `node_ids` design. Registered commands are callable with `CALL command(args)`, and positional args map to declared argument names in order; `CALL dbms.*` / `CALL db.*` procedures take precedence. To move a large result into a data frame or a file, use Arrow Flight.
- **Arrow Flight.** Sends the result as Arrow record batches, for data frames and files. See [Export large Cypher results with Arrow Flight](cypher-over-flight.md).

### Graph Analytics

Graph algorithms run through the procedures of the Neo4j Graph Data Science library, called with `CALL` over HTTP or Bolt under their Neo4j names. Project a named graph, run an algorithm over it, then match the answer back to your nodes.

| Procedure | What it does |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | Projects a graph from two Cypher queries: one returns each node's `id`, the other each relationship's `source` and `target` |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | Projects every node of the labels you name and the relationships of the types you name between them. Write a label with its domain, as in `'PetStore:Pets'` |
| [`gds.graph.list`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-list/) | Lists your projected graphs |
| [`gds.graph.drop`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-drop/) | Removes a projected graph |
| [`gds.pageRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | Scores each node by the relationships that lead to it |
| [`gds.articleRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/article-rank/) | PageRank with less weight given to relationships from nodes that have few |
| [`gds.betweenness`](https://neo4j.com/docs/graph-data-science/current/algorithms/betweenness-centrality/) | Scores each node by how many shortest paths between other nodes pass through it |
| [`gds.closeness`](https://neo4j.com/docs/graph-data-science/current/algorithms/closeness-centrality/) | Scores each node by how near the nodes that reach it are |
| [`gds.closeness.harmonic`](https://neo4j.com/docs/graph-data-science/current/algorithms/harmonic-centrality/) | Closeness for a graph in separate parts: the average of 1 / distance |
| [`gds.degree`](https://neo4j.com/docs/graph-data-science/current/algorithms/degree-centrality/) | Counts each node's relationships |
| [`gds.eigenvector`](https://neo4j.com/docs/graph-data-science/current/algorithms/eigenvector-centrality/) | Scores each node by the scores of the nodes that lead to it |
| [`gds.wcc`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | Finds the weakly connected components: groups of nodes with no relationship between one group and another |
| [`gds.scc`](https://neo4j.com/docs/graph-data-science/current/algorithms/strongly-connected-components/) | Finds the strongly connected components: groups in which every node can reach every other |
| [`gds.louvain`](https://neo4j.com/docs/graph-data-science/current/algorithms/louvain/) | Finds communities, groups with more relationships inside them than chance would give |
| [`gds.leiden`](https://neo4j.com/docs/graph-data-science/current/algorithms/leiden/) | Finds communities as Louvain does, without leaving one badly connected |
| [`gds.labelPropagation`](https://neo4j.com/docs/graph-data-science/current/algorithms/label-propagation/) | Finds communities by giving each node the label most of its neighbours have |
| [`gds.triangleCount`](https://neo4j.com/docs/graph-data-science/current/algorithms/triangle-count/) | Counts the triangles each node is part of |
| [`gds.localClusteringCoefficient`](https://neo4j.com/docs/graph-data-science/current/algorithms/local-clustering-coefficient/) | Gives the share of a node's neighbours that are neighbours of each other |
| [`gds.kcore`](https://neo4j.com/docs/graph-data-science/current/algorithms/k-core/) | Gives each node its core value: the largest k for which it belongs to a group where every node has k relationships |
| [`gds.nodeSimilarity`](https://neo4j.com/docs/graph-data-science/current/algorithms/node-similarity/) | Finds the nodes most alike by the nodes their relationships lead to |
| [`gds.knn`](https://neo4j.com/docs/graph-data-science/current/algorithms/knn/) | Finds each node's nearest neighbours by the values of the node properties you name |
| [`gds.shortestPath.dijkstra`](https://neo4j.com/docs/graph-data-science/current/algorithms/dijkstra-source-target/) | Finds the shortest path from one node to one or more others |
| [`gds.allShortestPaths`](https://neo4j.com/docs/graph-data-science/current/algorithms/all-pairs-shortest-path/) | Gives the distance between every two nodes that a path joins |
| [`gds.bfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/bfs/) | Visits the nodes a source node reaches, the nearest first |
| [`gds.dfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/dfs/) | Visits the nodes a source node reaches, following each branch to its end first |
| [`gds.spanningTree`](https://neo4j.com/docs/graph-data-science/current/algorithms/minimum-weight-spanning-tree/) | Finds a tree that joins the source node to every node it reaches |
| [`apoc.path.spanningTree`](https://neo4j.com/docs/apoc/current/overview/apoc.path/apoc.path.spanningTree/) | Gives one path to each node a start node reaches, chosen by relationship type, label and depth |
| [`apoc.algo.dijkstra`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.dijkstra/) | Finds the cheapest path between two nodes, by a relationship property you name |
| [`apoc.algo.allSimplePaths`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.allSimplePaths/) | Gives every path between two nodes that visits no node twice, up to a length you name |
| `gds.<algorithm>.write` | Runs one of the algorithms from `gds.pageRank` to `gds.kcore` and sets each node's result as a property on the node, in your graph session. `gds.pageRank.write` and `gds.louvain.write` are two of them |
| `gds.util.asNode` | Returns the node a `nodeId` stands for |
| `gds.util.asNodes` | Returns the nodes a list of `nodeId` values stands for, in the list's order |

Each algorithm has these three modes. `gds.pageRank.stream` returns one row per node, `gds.pageRank.stats` returns a summary of the run, and `gds.pageRank.mutate` sets the result as a property in the projected graph. The algorithms from `gds.pageRank` to `gds.kcore`, which return a value for each node, have a fourth: `write`, as in `gds.pageRank.write`, sets the result as a property on the nodes themselves, held in your [graph session](#graph-session). It returns the columns of `mutate`, with `writeMillis` in place of `mutateMillis`. `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` and `gds.spanningTree` run on undirected relationships only, as in Neo4j: project them with `gds.graph.project` and `{orientation: 'UNDIRECTED'}`. A GDS procedure that is not in the table is refused by name.

The similarity and path procedures differ from that in four ways. `gds.shortestPath.dijkstra` and `gds.dfs` have no `stats` mode, and `gds.allShortestPaths` has only `stream`. Their `mutate` adds relationships to the projected graph, of the type `mutateRelationshipType` names. `gds.knn` compares node properties that an earlier `mutate` set, because a projection holds no others. Every relationship counts as a distance of 1. The three `apoc` procedures need no projection: they follow the relationships your role may see.

A node argument, such as `sourceNode`, `targetNodes` or the start node of an `apoc` procedure, takes a node your statement matched or a node id. A `path` column is a path: a Bolt driver reads it as one, the Graph page draws it, and `nodes(path)`, `relationships(path)` and `length(path)` read it.

This example ranks the demo's pets by their companions. Send each statement on its own. First, project the graph:

```cypher
CALL gds.graph.project.cypher(
  'companions',
  'MATCH (p:PetStore:Pets) RETURN id(p) AS id',
  'MATCH (a:PetStore:Pets)-[:BONDED_PAIR|LITTERMATE|SHARES_ENCLOSURE]->(b:PetStore:Pets) RETURN id(a) AS source, id(b) AS target'
)
YIELD graphName, nodeCount, relationshipCount
```

It answers 7 nodes and 6 relationships. Stream the scores:

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
```

`nodeId` is an integer: the same id that Neo4j clients receive for the node. `id(p)` in the two queries stands for it. Scores follow Neo4j's formula, so they are not scaled to add up to 1. Pass `nodeId` to `gds.util.asNode` to read the pets themselves:

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
RETURN gds.util.asNode(nodeId).name AS name, score ORDER BY score DESC LIMIT 3
```

| name | score |
| --- | --- |
| Rabbit 1 | 0.478 |
| Lion 3 | 0.395 |
| Dog 1 | 0.386 |

To keep the scores on the pets, write them. `writeProperty` names the property:

```cypher
CALL gds.pageRank.write('companions', {writeProperty: 'score'}) YIELD nodePropertiesWritten
```

Every later statement in your graph session reads it, over HTTP and Bolt:

```cypher
MATCH (p:PetStore:Pets) RETURN p.name AS name, p.score AS score ORDER BY score DESC LIMIT 3
```

Nothing is written to the source, and the scores are gone when the session ends. The session's script includes the statements that set them. A `writeProperty` that the model already uses for those nodes, such as `name`, is refused.

Drop the graph when you are done:

```cypher
CALL gds.graph.drop('companions') YIELD graphName
```

A projection is read under your role, so it holds only the nodes and relationships you may see. It belongs to you alone and lasts as long as your [graph session](#graph-session). It holds the graph's structure: relationship weights, seed properties and scores personalised to some nodes (`sourceNodes`) are refused.

---

## Graph Session

Each principal has one session graph, shared by its Bolt connections, HTTP Cypher requests and MCP calls. Within that session you can create nodes and relationships that exist only in the session, visible to that principal alone, and read them beside your governed model data in the same query.

### Creating ephemeral nodes

A `CREATE` that names a label the model does not register produces an ephemeral node. Labels follow the same `Domain:Table` convention as model nodes, with one reserved domain, `Session`:

```cypher
CREATE (:Session:Note {text: 'follow up tomorrow'})
CREATE (:Note {text: 'draft'})           -- resolves to Session:Note
```

The first free label in a `CREATE` becomes the node's storage table in the session domain. Each further label is a tag: it goes in a session `node_labels` table so `MATCH (n:Tag)` finds the node and `labels(n)` lists all its labels. A `CREATE` naming a domain label is refused by name; session nodes never join a governed domain.

A `CREATE` naming exactly one model table and no free labels is a governed model write, as before.

### Creating ephemeral relationships

An ephemeral relationship may carry any type name. When its type name matches a registered junction type and both end nodes are matched model nodes, it is a governed junction write (see §Writes). Every other relationship, with one end ephemeral or a type the model does not register, is session-scoped.

```cypher
MATCH (c:Customer {id: 42})
CREATE (n:Note {text: 'call back'})
CREATE (c)-[:HAS_NOTE]->(n)
```

The `Customer` row is governed; the `Note` and `HAS_NOTE` are session-only.

### Reading session data beside governed data

A `MATCH` on a label with session matches expands to include those matches alongside the model's rows, under the role's governance. Labels with no session matches compile exactly as before, and nothing changes for a session that holds no ephemeral objects.

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

If the session holds `Note` nodes, this returns model customers joined to their session notes. The governed `Customer` rows are read under the role's row rules and masks as always.

`labels(n)` on a model node returns its `Domain:Table` plus any session tags you added with `SET n:Tag`. On an ephemeral node it returns the labels the `CREATE` gave it.

### Adding and removing labels on live nodes

`SET n:Label` adds a label to any node in the session. On a model node it records a session tag; the model itself is not changed. `REMOVE n:Label` removes a session tag from a model node, or any label from an ephemeral node. Label writes on model nodes end with the session.

### Session scope

The session belongs to the principal on every surface: Bolt, HTTP Cypher and MCP. It is stored per principal and kept for `temp_tables.graph_session_retention_days` after its last use. It ends when the principal clears it, when the principal's rights change, or when the retention expires.

A SQL temporary table belongs to its own connection and is not part of the graph session; only the graph session is shared across a principal's connections.

### Clearing the session

Clear the session from the Cypher page (`DELETE /data/cypher/session`) or through the MCP tool. Bolt has no procedure for it.

---

## Limitations

### Design constraints

1. **Write clauses supported:**
   - `CREATE`
   - `MATCH … SET`
   - `MATCH … DELETE`
   - `MERGE`
   - `DETACH DELETE`

   Each executes as a governed table write. `MERGE` runs MATCH then CREATE under the same write rules. `DETACH DELETE` is governed when the node has an exact model target and each detached relationship is a registered junction. `REMOVE n:Label` removes a session label; `REMOVE` of a model node's properties is refused. APOC procedures are not supported.

2. **Relationship properties exist only on junction-backed edges.** An edge declared over a foreign-key column pair exists only as join metadata in the model and stores no attributes, so `WHERE r.since > 2020` or `RETURN r.weight` means nothing on it. An edge declared over a junction table does carry them. The associative table's remaining columns are the relationship's properties, and `RETURN r` returns them. A `WHERE` on one compiles to a predicate on the junction alias, so it restricts the traversal itself instead of filtering rows after assembly. The junction table is dropped from the node side of the graph schema, because it's an edge here and a table everywhere else.

3. **Bidirectional traversal** `(a)-[]-(b)` rewrites to the forward and backward UNION ALL of every matching directed relationship in the model. Every relationship in the model has a direction, and the bidirectional syntax is sugar that expands to both. The extra branches are emitted at the outermost query level. A later MATCH pattern in the same query isn't duplicated across the branches, which limits bidirectional patterns in a query with several MATCH clauses.

4. **An unbounded path stops at the maximum depth.** A variable-length pattern with no upper bound (`[*]`, `[*2..]`, or an unbounded `shortestPath`) walks up to the maximum depth, 1000 hops by default. A walk never takes the same relationship twice in one path, so on a finite graph it ends on its own. The limit is a safety net. A walk that reaches it and could still go on fails with `variable-length path exceeded the maximum depth 1000`; you never get a silently cut answer. Write an upper bound (`[*..10]`) when you know how deep the data goes.

   The maximum is the operator setting `server.limits.graph_depth_limit` (environment variable `PROVISA_GRAPH_DEPTH_LIMIT`). It takes effect for the next query, and SPARQL property paths share it.

   ```yaml
   server:
     limits:
       graph_depth_limit: 200
   ```

### Behaviour notes

5. **`shortestPath` and `allShortestPaths` follow the data, not the model.** For each pair of ends, `shortestPath` gives one path of the fewest relationships that the data holds, and `allShortestPaths` gives every path of that length. Between two labels, every route of the model within the pattern's hop limit is searched, so two pairs can get paths through different relationship types and of different lengths. A `WHERE` on the path (`length(p) >= 2`) or a lower bound (`[*2..5]`) is met first, and the shortest path that meets it is the answer. The statement stays a flat JOIN where the model has a single route between the two labels and that route gives each pair no more than one path.

   A statement holds a limited number of reads (180). A search that needs more goes as many hops as they reach. If a longer path could still exist, the query fails with `variable-length path exceeded the maximum depth N`, where N is the hops it searched. A query that can't report that, such as one with `ORDER BY` or a search inside `CALL { }`, is refused before it runs. In both cases, write a hop limit (`[*..4]`) or name the relationship types to search less.

   The search between two labels joins each hop to the next by the nodes' primary keys. A role that reads one of those keys masked is refused with `V005`, unless the statement is the flat JOIN.

6. **Two relationships between the same nodes are two paths.** When `WORKS_AT` and `MANAGES` both join a person to a company, `allShortestPaths` returns a row for each. `shortestPath` returns one.

7. **One `RelationshipMapping` per source→target pair and rel\_type combination.** If two GraphQL fields on the same source type produce the same `rel_type` string (after uppercasing) to the same target type, the second registration overwrites the first in `CypherLabelMap.relationships`. The relationship key includes source and target type names, so distinct source/target pairs with the same type name each get their own entry and are not affected.

8. **`WITH` clause CTEs are named `_w0`, `_w1`, …** Names are assigned positionally within a single translation call. Composing multiple translated queries (e.g. in a batch) can produce colliding CTE names if they are concatenated naively.

### Expression and pattern coverage

Cypher expressions are parsed into an AST and lowered node-to-node to SQL (`provisa/cypher/expr_parser.py`, `provisa/gql/expr_visitor.py`). The grammar follows the openCypher `oC_Expression` precedence tower. Supported: literals, parameters, property access, `n.prop`, index and slice, arithmetic (`+ - * / % ^`), comparison, `IN`, `STARTS WITH` / `ENDS WITH` / `CONTAINS` / `=~`, `IS [NOT] NULL`, boolean `AND` / `OR` / `XOR` / `NOT`, `CASE`, list and map literals, list and pattern comprehensions (including the `p = (…)` path binding), map projection, `reduce`, the `all` / `any` / `none` / `single` quantifiers, existential subqueries, and function calls.

9. **Labels are fixed; you cannot create object types through Cypher.** A label resolves to a known domain, a known object type or a qualified `domain:object_type`, which is the closed set the registered schema defines. Cypher never introduces a new label or type. You can create instances only of types already defined in a writable data source: `CREATE` writes rows into such a table (see §Writes) and can't define a new label or type. Both label forms are accepted and mean the same test, the postfix `n:Label` and the verbose `n IS :Label` (with its negation `n IS NOT :Label`). A qualified label is written `n:domain:object_type`.

10. **`shortestPath` and `allShortestPaths` work only inside `MATCH`.** In a pattern (`MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person))`) they translate to CTEs or a flat JOIN (see note 5) and need labeled source and target nodes. They aren't supported in expression position, for example `RETURN shortestPath((a)-[*]->(b))` or `WHERE length(shortestPath((a)-[*]->(b))) < 5`. The recursive rewrite is driven off the `MATCH` clause, and there's no correlated subquery to carry it.

11. **List comprehensions, `REDUCE` and quantifiers run against list values; pattern comprehensions traverse.** `reduce(...)`, `all/any/none/single(...)` and the list comprehension `[x IN list | …]` work over a list expression and lower to the engine's higher-order list functions. They don't walk the graph themselves. The **pattern** comprehension `[(a)-[:R]->(b) WHERE p | e]` does traverse: its graph pattern is addressed as a correlated subquery, so its source is a traversal. To feed traversal results into the list forms, use `nodes(p)` / `relationships(p)` / `collect(...)`, or use a pattern comprehension directly.
