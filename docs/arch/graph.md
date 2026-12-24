# Graph Analytics Architecture

Graph algorithms are called from Cypher, under the names the Neo4j Graph Data Science library gives them. [Graph Analytics](../cypher.md#graph-analytics) in the Cypher reference shows how to call them. This page describes how they run.

## Procedures

Each procedure is a built-in command, declared in `provisa/core/apoc_commands.yaml` with a Cypher binding, and implemented in `provisa/graph_analytics/procedures.py`. A `CALL` over HTTP or Bolt reaches it the way a call to any other [command](../commands.md) does, with the same admission and the same rules for `YIELD`.

| Module | Holds |
| --- | --- |
| `procedures.py` | The procedures, their configuration maps and the rows they answer |
| `projection.py` | Reading a graph from the model, for `gds.graph.project` and `gds.graph.project.cypher` |
| `catalog.py` | The projections each principal holds |
| `nodes.py` | The integer id of each node, and the node an id stands for |
| `node_numbers.py` | `id(n)` and `elementId(n)` in a statement |
| `as_node.py` | `gds.util.asNode` and `gds.util.asNodes` in a statement |
| `algorithms.py` | PageRank and weakly connected components |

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

Weakly connected components come from networkx. PageRank is Neo4j's formula, computed in Provisa over a scipy sparse matrix: a node's score is `(1 - d)` plus `d` times the sum of each incoming neighbour's score over its number of outgoing relationships. When it runs out of iterations it answers the scores it has, with `didConverge` set to false.

`mutate` modes write their result onto the projection's nodes. No mode writes to the model or to a source.

## In the Graph Explorer

The browser computes some measures itself, over the nodes and edges a frame displays. Every node carries `degIn`, `degOut`, `degTotal` and `degreeCentrality`, shown in the inspector and available for sizing nodes. The frame's statistics view adds counts, density, the most connected nodes, connected components and path lengths.

The **group** picker in a frame's header gathers nodes into hulls by any attribute they carry, including their domain and the clusters computed over the model's relationships. Click a hull to collapse it to a single node, and click that node to open it again. Grouping changes the drawing only.
