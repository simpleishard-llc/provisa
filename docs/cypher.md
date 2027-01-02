# Cypher over your relational data

**Your tables are already a graph.** A row is a node. A foreign key or a junction table is a relationship. Provisa lets you query them with Cypher where they are, with nothing to copy and no graph database to load.

```cypher
MATCH (c:Customer)-[:PLACED]->(o:Order)
WHERE o.total > 1000
RETURN c.name, count(o) AS orders
ORDER BY orders DESC
```

## How tables become a graph

| In your model | In Cypher |
|---|---|
| Table | Label |
| Row | Node |
| Column | Node property |
| Foreign key that is set | A relationship with no properties |
| Junction row | A relationship |
| The junction's other columns | Relationship properties |
| The junction's type column, if it has one | The type of that relationship |

You see only what your role may see. Row rules and masks apply to a Cypher query as they do to SQL, and a relationship to a table your role cannot read matches nothing.

For reading, a foreign key works just like a junction table. It holds less: each row points to at most one other row, and the link has no properties.

## Use what you know

Provisa passes 3,570 of the 3,880 cases in openCypher's standard test suite and fails none. The other 310 are skipped by design, and the [conformance page](conformance/cypher.md) gives the reason for each.

Neo4j Browser and Neo4j's drivers connect [over Bolt](#connect). These libraries come with it:

- **Graph algorithms.** 22 from Neo4j's Graph Data Science library run under their Neo4j names, PageRank and Louvain among them. See [Graph Analytics](#graph-analytics).
- **APOC.** You have the calls people commonly use to look up a schema, follow paths, and work with text, lists and dates. [The APOC set Provisa ships](commands.md#the-apoc-set-provisa-ships) names each one.

Some things differ from Neo4j. A label the model doesn't have is refused, so a typing mistake can't pass for an empty answer. Times are kept to the microsecond.

---

## Connect

Cypher reaches your data three ways, all under the same governance.

**HTTP.** Send `POST /data/cypher` with a JSON body: `{"query": "...", "variables": {...}}`. `variables` holds the values of the query's parameters, keyed by name without the `$`. A read returns typed rows, and a write returns `affected_rows` with counts of what it created, set and deleted. Nodes, relationships and paths in a `RETURN` come back as JSON:

| Value | Fields |
|---|---|
| Node | `id`, `label`, `tableLabel`, `properties` |
| Relationship | `identity`, `start`, `end`, `type`, `properties`, `startNode`, `endNode` |
| Path | `nodes`, `edges` |

**Bolt.** Neo4j Browser, Bloom and the Bolt drivers connect to Provisa as they would to a Neo4j server. Set `PROVISA_BOLT_PORT` to a non-zero value to start it; it is off by default. For TLS, set `PROVISA_BOLT_CERT` and `PROVISA_BOLT_KEY`.

Connect with `bolt://` or `neo4j://`, or with `bolt+s://` or `neo4j+s://` over TLS. A `neo4j://` driver asks which servers to use, and Provisa answers with the address the driver connected to, so a proxy or a mapped container port works. A client that sends no address is given `PROVISA_HOSTNAME` (`server.hostname`) and the Bolt port. If that isn't set, the request fails and names the setting.

You sign in to Bolt as your Provisa user, and the database you pick is your role. `SHOW DATABASES` lists `provisa_<role>`, which holds your business domains, and `provisa_ops_<role>`, which adds the system domains. Switch with `:use`.

**Arrow Flight.** Flight sends the result as Arrow record batches. Use it to move a large result into a data frame or a file. See [Export large Cypher results with Arrow Flight](cypher-over-flight.md).

Over HTTP and Bolt, a registered command is a procedure: `CALL command(args) YIELD col1, col2`. Positional arguments fill the command's declared arguments in order. See [Commands](commands.md).

---

## Read

### Clauses

| Clause | Notes |
|---|---|
| `MATCH`, `OPTIONAL MATCH` | Node and relationship patterns with labels, variables and inline properties |
| `WHERE` | After `MATCH`, `OPTIONAL MATCH` or `WITH` |
| `RETURN`, `RETURN DISTINCT` | `*`, properties, expressions and aliases |
| `WITH` | Carries values to the next part of the query, with its own `WHERE`, `ORDER BY`, `SKIP` and `LIMIT` |
| `ORDER BY`, `SKIP`, `LIMIT` | `ASC` or `DESC` |
| `UNION`, `UNION ALL` | |
| `UNWIND` | Turns a list into rows |
| `CALL { … }` | A subquery. Start it with `WITH x` to use a variable from the outer query, and it runs once for each row |
| `CALL db.labels()`, `db.relationshipTypes()`, `db.propertyKeys()` | What your role's graph holds |

### Patterns

| Pattern | Matches |
|---|---|
| `(n)` | Every node your role may see |
| `(n:Label)`, `(n:Domain:Label)` | The rows of one table. Add the domain when two domains share a table name |
| `(n:Domain)` | The rows of every table in a domain |
| `(n:A\|B)` | Nodes with either label |
| `(n:Label {prop: value})` | Nodes with that property value |
| `(a)-[:TYPE]->(b)`, `(a)<-[:TYPE]-(b)` | One relationship, in the direction the arrow points |
| `(a)-[r]->(b)`, `(a)-[r]-(b)` | A relationship of any type, in one direction or in either |
| `(a)-[:TYPE*1..5]->(b)` | A path of one to five relationships |
| `(a)-[:TYPE*]->(b)`, `[*2..]` | A path with no upper bound, up to the maximum depth (see [Limits](#limits)) |
| `shortestPath(…)`, `allShortestPaths(…)` | For each pair of ends, one shortest path, or all of that length (see [Limits](#limits)). Both ends need a label |

You can test a label in an expression as `n:Label` or `n IS :Label`.

### Expressions

The expression grammar is openCypher's. You can use parameters (`$name`, and the older `{name}`), arithmetic, comparison, `IN`, `STARTS WITH`, `ENDS WITH`, `CONTAINS`, `=~` for regular expressions, `IS NULL`, `CASE`, and `AND`, `OR`, `XOR` and `NOT`. Lists and maps can be written, indexed and sliced.

| Form | Example |
|---|---|
| Subqueries | `EXISTS { MATCH … }`, `COUNT { MATCH … }`, `COLLECT { MATCH … RETURN x }` |
| Map projection | `n { .name, .* , extra: expr }` |
| List comprehension | `[x IN list WHERE x > 1 \| x * 2]` |
| Pattern comprehension | `[(a)-[:R]->(b) \| b.name]` |
| Quantifiers | `any`, `all`, `none`, `single`, as in `any(x IN list WHERE x > 1)` |
| Fold | `reduce(total = 0, x IN list \| total + x)` |

A `RETURN` or `WITH` that holds an aggregate groups by its other items.

### Functions

| Kind | Functions |
|---|---|
| Aggregate | `count`, `sum`, `avg`, `min`, `max`, `collect`, `stDev`, `stDevP`, `percentileCont`, `percentileDisc` |
| Graph | `id`, `elementId`, `labels`, `type`, `keys`, `properties`, `nodes`, `relationships`, `startNode`, `endNode`, `length` |
| List | `size`, `head`, `last`, `tail`, `range`, `reverse`, `isEmpty`, `toStringList`, `toIntegerList`, `toFloatList`, `toBooleanList` |
| String | `toLower`, `toUpper`, `trim`, `ltrim`, `rtrim`, `btrim`, `left`, `right`, `substring`, `replace`, `reverse`, `split`, `size`, `normalize` |
| Conversion | `toString`, `toInteger`, `toFloat`, `toBoolean`, each with an `OrNull` form, and `valueType` |
| Math | `abs`, `ceil`, `floor`, `round`, `sign`, `sqrt`, `exp`, `log`, `log10`, `log2`, `rand`, `isNaN`, `e`, `pi`, and the trigonometric functions |
| Date and time | `date`, `datetime`, `localdatetime`, `time`, `localtime`, `duration`, `timestamp`, `date.truncate` and its siblings, `duration.between`, `duration.inMonths`, `duration.inDays`, `duration.inSeconds`, `datetime.fromEpoch`, `datetime.fromEpochMillis` |
| Other | `coalesce`, `nullIf`, `exists`, `point`, `randomUUID` |

`log` is the natural logarithm. `substring` counts from 0. A function Cypher doesn't have is refused, even when the engine underneath has one of that name.

### Names and keys

A node's property is its column's published name: the alias when the column has one, otherwise the name GraphQL and SQL read it by. The same name works in every clause.

Reading a name that is not a property of the label gives null, as in Neo4j. A column your role may not see reads the same way, with no sign that it exists. Writing one is refused with `<Label> has no property <name>`.

Every node has a built-in property, `_id`, which is its key. For a compound key it is the node's identity, `Label|v1|v2`, with each key column in key order and any `|` or `\` in a value escaped by a `\`. You can use `_id` in `WHERE`, `RETURN` and `ORDER BY`.

`id(n)` is something else: a permanent integer that no other node shares, whatever its label. Bolt sends the same number, and a graph algorithm answers it as `nodeId`. `elementId(n)` is that id as text.

A column that holds an object is a map, so `RETURN n.address` gives you a map. A GraphQL field that points at a registered type is a relationship, and you reach it by following it.

### Search text

A label can be searched by its text when its table has columns tagged `natural_language` that your role reads unmasked. `SHOW INDEXES` lists each index by name. A node index is the label with its domain, joined by `_`, then `_fulltext`; a junction's relationships have one named `<TYPE>_rel_fulltext`.

```cypher
CALL db.index.fulltext.queryNodes('SalesAnalytics_Orders_fulltext', '+late delivery', {limit: 10})
YIELD node, score
RETURN node, score
```

The search string is written as Lucene writes it: `+` requires a word and `-` rules one out. Rows are ranked by meaning as well as by keyword, best first. `db.index.fulltext.queryRelationships` does the same for relationships and yields `relationship` and `score`. Both take `skip` and `limit`.

---

## Write

A Cypher write goes to one of two places. Changes to rows of your model are saved to the source. Everything else is held in your [graph session](#graph-session), where only you see it.

| You write | Where it goes |
|---|---|
| `CREATE (n:Customer {name: 'Ada'})`, a label that names one table | A new row in the source |
| `CREATE (n:Note {text: 'call back'})`, a label the model doesn't have | Your session |
| `SET n.name = 'Ada'`, a column of the node's table | The source |
| `SET n.score = 7`, a property the table doesn't have | Your session, kept beside the node |
| `SET n:Vip` | Your session, as a tag on the node |
| `CREATE (a)-[:TYPE]->(b)`, a type stored in a junction table, between two model nodes | A new junction row |
| `CREATE (a)-[:TYPE]->(b)`, a type that comes from a foreign key, between two model nodes | The key column of the row that holds it, or your session when [the column can't take it](#relationships-from-a-foreign-key) |
| `CREATE (a)-[:NOTED]->(b)`, a type the model doesn't have | Your session |

One statement can do both. In `CREATE (c:Customer {name: 'Ada'})-[:HAS_NOTE]->(:Note {text: 'new'})`, the customer is a row in the source and the rest stays in your session.

### Write to your tables

```cypher
CREATE (n:Customer {name: 'Ada', region: 'East'}) RETURN n

MATCH (n:Customer) WHERE n.region = 'East' SET n.tier = 'gold'

MATCH (n:Customer {name: 'Ada'}) DELETE n

MATCH (c:Customer {name: 'Ada'}), (p:Product) WHERE p.sku IN ['A1', 'A2']
CREATE (c)-[:FAVOURITE {since: 2026}]->(p)
```

You need the `write` right and a grant for the operation that covers the columns you write. Row rules and masks apply as they do to any other write, and the source has to accept writes: a read-only one refuses them.

Relationships and deletes have rules of their own:

- A relationship stored in a junction table can be created, changed and deleted. The write goes to the junction row and is governed as a write to that table.
- A relationship that comes from a foreign key can be created and deleted. The write goes to the key column, as [the next section](#relationships-from-a-foreign-key) explains.
- `DETACH DELETE` deletes the row and the junction rows that join it to others. It is refused for a label that has any relationship from a foreign key in your model, so no other row is left pointing at nothing. Delete those relationships or point them at another row, then `DELETE` the node.
- `REMOVE` of a column is refused. Use `SET n.column = null`.

A write also clears the cached answers it makes stale, refreshes the replicas and hot tables that depend on the row, and sends the table's change events.

### Relationships from a foreign key

Here the relationship is a key column on one of the two rows. Creating it sets that column:

```cypher
MATCH (c:Customer {id: 42}), (o:Order {id: 7})
CREATE (c)-[:PLACED]->(o)
```

Order 7 now holds customer 42's key. `MERGE` sets it in the same way. When the key has several columns, each empty one is set. The write is governed as an update of the row that holds the key. If your `CREATE` makes that row too, the row is inserted with the key already in it.

Nothing is written when the row already points there, and the answer counts no relationship created. A key that points to another row is never overwritten.

Deleting the relationship empties the key column and leaves both rows in place. A key of several columns loses the ones that may be empty and aren't part of the row's own primary key.

```cypher
MATCH (:Customer {id: 42})-[r:PLACED]->(o:Order {id: 7}) DELETE r
```

#### When it stays in your session

Some relationships you `CREATE` or `MERGE` don't fit in the key column. Provisa keeps those in your [graph session](#graph-session), leaves the key as it was, and returns a warning that gives the reason:

| Reason | Example |
|---|---|
| The row already points to another row, or your role may not change that row | Order 7 belongs to customer 12 |
| The relationship has properties | `CREATE (c)-[:PLACED {via: 'phone'}]->(o)`, or a `SET r.via = 'phone'` later in the statement |
| Your role may not write the key, or reads a key column of either row masked or not at all | The customer key is hidden from you |
| The source doesn't take the write | The orders are in a read-only source |
| The key doesn't name exactly one row | It refers to a column that isn't the other table's registered primary key |

You then read it beside the model's own, so order 7 shows both customers to you and only customer 12 to everyone else.

#### What is refused

A `DELETE` of a model relationship is never kept in your session. When the model can't take it, it is refused. The table lists those cases and the other writes that are refused:

| You write | What to do |
|---|---|
| `DELETE r` where no key column can be emptied, because each is required or part of the row's own primary key | Set the column to another row's key, or delete the row |
| `DELETE r` where the source doesn't take the write | Change the row in the source itself |
| `DELETE r` where the key doesn't name exactly one row | Set the key column on the row that holds it |
| `DELETE r` where your role may not write the key, or reads a key column of either row masked or not at all | Ask for the right to read and write the key |
| `SET r.via = 'phone'` on a relationship the model already has | Keep the property on one of the two rows |
| `MERGE (c)-[:PLACED]-(o)`, with no direction | Write `(c)-[:PLACED]->(o)` |
| `CREATE (:Customer {name: 'Ada'})-[:PLACED]->(:Order {id: 8})`, where the key to store isn't stated | Give the new customer its `id` |
| A relationship your model joins on a constant or a computed value | Write the row's columns |

### MERGE

`MERGE` looks for the pattern and creates it when nothing matches. `ON CREATE SET` and `ON MATCH SET` run in the case each one names.

```cypher
MERGE (c:Customer {email: 'ada@example.com'})
ON CREATE SET c.name = 'Ada'
ON MATCH SET c.tier = 'gold'
```

The look and the create are two steps. If two people run the same `MERGE` at the same moment, both can find nothing and both can create a row. Put a unique constraint on the column in the source when that matters.

---

## Graph Session

You have one graph session, shared by your Bolt connections, your HTTP requests and your MCP calls. Nodes, relationships, labels and properties you add there are visible to you alone. You read them beside your model's data in the same query, and the source never sees them.

### Create nodes

Give a node any label the model doesn't have, several labels, or none:

```cypher
CREATE (:Note {text: 'follow up tomorrow'})
CREATE (:Note:Urgent {text: 'call today'})
CREATE ({text: 'no label at all'})
```

A node with two model labels is also yours alone, because no row can belong to two tables. A domain's name can't be used as a label on its own. Domains are closed, so nothing in a session can pass for governed data.

### Create relationships

A relationship in your session can have any type and can join any two nodes, yours or the model's:

```cypher
MATCH (c:Customer {id: 42})
CREATE (c)-[:HAS_NOTE]->(:Note {text: 'call back'})
```

Then read across both:

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

The customer is read under your role's row rules and masks, as always.

### Set labels and properties

`SET n:Label` adds a label to any node. On a model node it is a tag in your session, and `labels(n)` lists it after the model's own. `REMOVE n:Label` takes it off again.

A property the table doesn't have is held in your session beside the node. Every later statement reads it. On your own nodes and relationships you can also replace all the properties with `SET n = {…}` or add several with `SET n += {…}`.

### Delete

`DELETE` removes your own nodes and relationships. A node that still has relationships is refused, as in Neo4j; `DETACH DELETE` removes them with it. You can delete several things at once: `DETACH DELETE n, r`.

If a statement fails, what it wrote to your session is undone. A row it had already saved to a source stays saved, and the error says so.

### Index what you add

A large session reads faster with an index:

```cypher
CREATE INDEX note_day IF NOT EXISTS FOR (n:Note) ON (n.day)
```

`FOR ()-[r:HAS_NOTE]-() ON (r.day)` indexes a relationship property. `SHOW INDEXES` lists the session's indexes and `DROP INDEX note_day` removes one. These indexes are for your own labels and types. A model label is refused, because its indexes belong to the source.

### Keep it, save it or clear it

Your session is kept for `temp_tables.graph_session_retention_days` after you last use it. It ends sooner if you clear it or your rights change.

You can save it as a Cypher script and run that later to rebuild it. The Cypher page has a button for each, beside the list of what your session holds. Over HTTP:

| Request | What it does |
|---|---|
| `GET /data/cypher/session` | Lists the labels and relationship types you hold, with their counts |
| `GET /data/cypher/session/script` | Returns the statements that built the session, with their parameters filled in |
| `DELETE /data/cypher/session` | Clears it |

An MCP client can clear it with a tool. Bolt has no procedure for it.

SQL temporary tables are separate: each belongs to its own connection.

---

## Graph Analytics

Graph algorithms run through the procedures of the Neo4j Graph Data Science library, called with `CALL` over HTTP or Bolt under their Neo4j names. Project a named graph, run an algorithm over it, then match the answer back to your nodes.

| Procedure | What it does |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | Projects a graph from two Cypher queries: one returns each node's `id`, the other each relationship's `source` and `target` |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | Projects every node of the labels you name and the relationships of the types you name between them. Write a model label with its domain, as in `'PetStore:Pets'`. Labels and types from your graph session work too, alone or beside the model's, and `'*'` takes everything |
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

Each algorithm has these three modes. `gds.pageRank.stream` returns one row per node, `gds.pageRank.stats` returns a summary of the run, and `gds.pageRank.mutate` sets the result as a property in the projected graph. The algorithms from `gds.pageRank` to `gds.kcore`, which return a value for each node, have a fourth: `write`, as in `gds.pageRank.write`, sets the result as a property on the nodes themselves, held in your [graph session](#graph-session). It returns the columns of `mutate`, with `writeMillis` in place of `mutateMillis`. `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` and `gds.spanningTree` run on undirected relationships only, as in Neo4j: project them with `gds.graph.project` and `{orientation: 'UNDIRECTED'}`. A GDS procedure that is not in the table is refused.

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

## Limits

**An unbounded path stops at the maximum depth.** A pattern with no upper bound (`[*]`, `[*2..]`, or an unbounded `shortestPath`) walks up to 1,000 relationships by default. No path uses the same relationship twice, so on most data the walk ends long before that. One that reaches the maximum and could go on fails with `variable-length path exceeded the maximum depth 1000`; you never get a silently cut answer. Write an upper bound, such as `[*..10]`, when you know how deep your data goes.

An operator sets the maximum with `server.limits.graph_depth_limit`, or the environment variable `PROVISA_GRAPH_DEPTH_LIMIT`. It takes effect for the next query, and SPARQL property paths share it.

```yaml
server:
  limits:
    graph_depth_limit: 200
```

**A shortest path is the shortest your data holds.** For each pair of ends, `shortestPath` gives one path with the fewest relationships and `allShortestPaths` gives every path of that length. A lower bound (`[*2..5]`) or a `WHERE` on the path (`length(p) >= 2`) is met first, and the answer is the shortest path that meets it. Between two labels, every route of your model within the hop limit is searched, so two pairs can be joined by different relationship types. Two relationships between the same nodes are two paths: `allShortestPaths` returns a row for each.

**A shortest-path search has a size limit.** One statement can hold 180 reads, and a search between two labels that needs more goes only as many hops as they reach. If a longer path could still exist, the query fails with `variable-length path exceeded the maximum depth N`, where N is the hops it searched. A query that can't report that, such as one with `ORDER BY` or a search inside `CALL { }`, is refused before it runs. Write a hop limit (`[*..4]`) or name the relationship types to search less.

**A shortest path between two labels needs its keys unmasked.** The search joins each hop to the next by the nodes' primary keys. A role that reads one of those keys masked is refused with `V005`, except where the model has a single route between the two labels and it gives each pair at most one path.

**`shortestPath` belongs in `MATCH`.** Write `MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person)) RETURN length(p)`. It can't be called inside `RETURN` or `WHERE`.

**A foreign-key relationship has no properties.** `r.since` on one is null. Register a junction table when the link itself has something to say. Its other columns become the relationship's properties, and a `WHERE` on one narrows which relationships are followed.

**Labels and types can't be computed.** A pattern such as `(n:$label)` is refused; write the label in the query.
