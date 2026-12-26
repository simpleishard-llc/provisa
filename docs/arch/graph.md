# Graph Analytics Architecture

Graph algorithms are called from Cypher, under the names the Neo4j Graph Data Science library gives them. [Graph Analytics](../cypher.md#graph-analytics) in the Cypher reference shows how to call them. This page describes how they run.

## Procedures

Each procedure is a built-in command, declared in `provisa/core/apoc_commands.yaml` with a Cypher binding, and implemented in `provisa/graph_analytics`. A `CALL` over HTTP or Bolt reaches it the way a call to any other [command](../commands.md) does, with the same admission and the same rules for `YIELD`.

| Module | Holds |
| --- | --- |
| `procedures.py` | The catalog's procedures: `gds.graph.project`, `gds.graph.project.cypher`, `gds.graph.list` and `gds.graph.drop` |
| `modes.py` | Each algorithm's configuration map and the rows its stream, stats, mutate and write modes answer |
| `write_back.py` | Setting a write mode's result on the nodes in the caller's graph session |
| `projection.py` | Reading a graph from the model, for `gds.graph.project` and `gds.graph.project.cypher` |
| `catalog.py` | The projections each principal holds |
| `nodes.py` | The integer id of each node, and the node an id stands for |
| `node_numbers.py` | `id(n)` and `elementId(n)` in a statement |
| `as_node.py` | `gds.util.asNode` and `gds.util.asNodes` in a statement |
| `algorithms.py` | Centrality, components, triangles and core values |
| `communities.py` | Louvain, Leiden and label propagation |
| `relationship_modes.py` | The configuration and modes of the similarity and path algorithms, whose `mutate` adds relationships |
| `similarity.py` | Node similarity and k nearest neighbours |
| `paths.py` | Shortest paths, breadth-first and depth-first search and spanning trees |
| `path_values.py` | The `path` column: the nodes read as the calling role, and the relationships between them |
| `../gql/virtual.py` | Virtual nodes and relationships: the SQL that makes one, and its number |
| `apoc_paths.py` | `apoc.path.spanningTree`, `apoc.algo.dijkstra` and `apoc.algo.allSimplePaths`, which read the model and use no projection |

## Projections

A projection is stored in the control plane, in the `graph_projections` table, so every server process reads the same one. An algorithm loads it as a `networkx.MultiDiGraph`. `gds.graph.project` writes one Cypher query per label and one per relationship type, while `gds.graph.project.cypher` runs the two queries it is given. Both go through the pipeline every Cypher read takes, as the calling role, so row rules and hidden tables shape the graph before any algorithm sees it.

Only structure is read. Property projections, relationship weights and seed values are refused by name.

The catalog keys projections by org and principal. Ending the principal's [graph session](../cypher.md#graph-session) deletes them, whether it is cleared, expires or ends because the principal's rights changed. Two people can each hold a projection called `companions` without seeing the other's.

## Node ids

A projection knows each node by an integer. For a model node it is the id in the `node_ids` table, which Bolt and HTTP also answer for that node. A node of the graph session itself has its number in the session, negated. `id(n)` is this integer in every Cypher statement.

The ids live in the control plane and the nodes in their own sources, so `node_numbers.py` rewrites each `id(n)` before the statement is governed:

- Returned as it is, `id(n)` is read as the node's label and key. The answer replaces that with the id, and registers a node that has none yet.
- Compared with a number, a parameter or a list, each number is looked up in `node_ids` and the statement asks the table for that key. No other row is read, and nothing is registered.
- Compared with another node's id, the labels and keys are compared.
- Used any other way (`ORDER BY`, `<`, arithmetic), the nodes it can be are read as the calling role and registered, and their ids are joined to the statement. On a large label this reads every key, so filter the nodes first.

The `WHERE` of a `SET` or `DELETE` on a model table follows the same rules, except in the last case. There the nodes the condition holds for are read as the calling role, and the write names them by key.

In a Cypher projection the `id`, `source` and `target` columns take `id(n)`, `elementId(n)` or the node itself. Any other integer is refused by name, because a table's key can be the id of a different node.

`gds.util.asNode` reads the nodes through the Cypher pipeline as the calling role. An id that names no node, or a node the role may not read, answers null, and `gds.util.asNodes` leaves it out of its list. The argument is a value the statement holds: a column a procedure yielded, a number or a parameter. A model table's column is refused.

## Algorithms

| Procedure | Computed by |
| --- | --- |
| `gds.pageRank`, `gds.articleRank` | Provisa, over a scipy sparse matrix |
| `gds.eigenvector` | Provisa, by power iteration over a scipy sparse matrix |
| `gds.betweenness` | Provisa, with Brandes' algorithm |
| `gds.closeness`, `gds.closeness.harmonic` | scipy's shortest paths |
| `gds.degree` | networkx |
| `gds.wcc`, `gds.scc` | networkx |
| `gds.louvain`, `gds.leiden` | Provisa: networkx has no Leiden, and its Louvain takes no `maxIterations` |
| `gds.labelPropagation` | Provisa |
| `gds.triangleCount`, `gds.localClusteringCoefficient` | networkx's list of triangles |
| `gds.kcore` | Provisa, by removing the node with the fewest relationships again and again |
| `gds.nodeSimilarity` | Provisa, over the nodes each two nodes both lead to |
| `gds.knn` | Provisa, over numpy arrays, comparing every two nodes |
| `gds.shortestPath.dijkstra`, `gds.allShortestPaths`, `gds.bfs`, `gds.dfs`, `gds.spanningTree` | Provisa, by walking the projection |

An algorithm runs in a worker thread, so a long one does not hold up other requests.

**PageRank.** Every node starts with a score of `1 - d` and sends it, shared over its outgoing relationships. A node adds `d` times what it is sent to its score, and passes that change on if it is above `tolerance`. ArticleRank shares each score over the node's out-degree plus the average out-degree. When either runs out of iterations it answers the scores it has, with `didConverge` set to false.

**Parallel relationships.** Two relationships between the same nodes count twice wherever relationships or paths are counted. Triangles and the clustering coefficient count neighbours, so there they are one. networkx reads them as one, which is why betweenness and core values are computed here.

**Direction.** Closeness and harmonic centrality use the distance from every other node to the one being scored. Leiden, triangle count, local clustering coefficient, k-core and spanning tree refuse a projection with a relationship type that is not `UNDIRECTED`. `gds.graph.project.cypher` has no orientation, so those five need `gds.graph.project`.

**Communities.** Nodes are visited in the projection's order. Leiden draws at random from `randomSeed`, or from a fixed seed when the call names none, so two calls answer the same. A community's id is the position in the projection of its first node; for label propagation it is the position of the node the label began at.

**Similarity.** Neo4j's k nearest neighbours samples the pairs it compares. Here every two nodes are compared, so the answer is exact: `ranIterations` is 1, and the keys that steer the sampling are accepted and change nothing.

**Distance.** A projection holds no relationship weight, so every relationship counts 1. The weight of `apoc.algo.dijkstra` is a property of the model's own relationships.

**Paths.** A path from a projection has the caller's own nodes and relationships that exist only in the answer: type `PATH_0`, `PATH_1` and so on with a `cost` for `gds.shortestPath.dijkstra`, and `NEXT` for the two searches. A path from an `apoc` procedure has the relationships of the model and of the caller's graph session, each with its own id and direction. A relationship filter that names no type takes the relationships a hop of no type takes in a pattern. Those procedures read one step of the graph at a time through the Cypher pipeline, in batches no larger than the role's row limit. A read the limit would cut short is refused, because a missing relationship would make the answer wrong.

**Node arguments.** A call that is given a node the statement matched runs once for each such node. The nodes are read first, with everything before the `CALL`, and each answer's rows are joined back to the node they are for.

`mutate` modes write their result into the projection: a property on its nodes, or relationships for similarity and paths. No mode writes to the model or to a source.

**Write mode.** Each algorithm that answers a value for each node, from `gds.pageRank.write` to `gds.kcore.write`, sets `writeProperty` on the nodes in the caller's graph session. For each label it runs a Cypher `UNWIND ... MATCH ... SET` as the calling role, in batches no larger than the role's row limit. The session records each batch as it records any write, so the session's script replays it. The recorded values are the ones that were computed: a replay sets them again on the nodes its runner may read, and does not run the algorithm. A `writeProperty` that names a column of a projected label is refused before anything is written, because setting it would write to the source.

## In the Graph Explorer

The browser computes some measures itself, over the nodes and edges a frame displays. Every node carries `degIn`, `degOut`, `degTotal` and `degreeCentrality`, shown in the inspector and available for sizing nodes. The frame's statistics view adds counts, density, the most connected nodes, connected components and path lengths.

The **group** picker in a frame's header gathers nodes into hulls by any attribute they carry, including their domain and the clusters computed over the model's relationships. Click a hull to collapse it to a single node, and click that node to open it again. Grouping changes the drawing only.
