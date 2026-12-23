# Graph Analytics Architecture

Graph algorithms are called from Cypher, under the names the Neo4j Graph Data Science library gives them. [Graph Analytics](../cypher.md#graph-analytics) in the Cypher reference shows how to call them. This page describes how they run.

## Procedures

Each procedure is a built-in command, declared in `provisa/core/apoc_commands.yaml` with a Cypher binding, and implemented in `provisa/graph_analytics/procedures.py`. A `CALL` over HTTP or Bolt reaches it the way a call to any other [command](../commands.md) does, with the same admission and the same rules for `YIELD`.

| Module | Holds |
| --- | --- |
| `procedures.py` | The procedures, their configuration maps and the rows they answer |
| `projection.py` | Reading a graph from the model, for `gds.graph.project` and `gds.graph.project.cypher` |
| `catalog.py` | The projections each principal holds |
| `algorithms.py` | PageRank and weakly connected components |

## Projections

A projection is a `networkx.MultiDiGraph` held in the memory of the server process. `gds.graph.project` writes one Cypher query per label and one per relationship type, while `gds.graph.project.cypher` runs the two queries it is given. Both go through the pipeline every Cypher read takes, as the calling role, so row rules and hidden tables shape the graph before any algorithm sees it.

Only structure is read. Property projections, relationship weights and seed values are refused by name.

The catalog keys projections by org and principal, and ties each one to the principal's [graph session](../cypher.md#graph-session). When the session is cleared or expires, its projections go too. Two people can each hold a projection called `companions` without seeing the other's.

## Algorithms

Weakly connected components come from networkx. PageRank is networkx's power iteration run in Provisa over a scipy sparse matrix, because networkx raises an error when it runs out of iterations and Neo4j answers the scores it has with `didConverge` set to false.

`mutate` modes write their result onto the projection's nodes. No mode writes to the model or to a source.

## In the Graph Explorer

The browser computes some measures itself, over the nodes and edges a frame displays. Every node carries `degIn`, `degOut`, `degTotal` and `degreeCentrality`, shown in the inspector and available for sizing nodes. The frame's statistics view adds counts, density, the most connected nodes, connected components and path lengths.

The **group** picker in a frame's header gathers nodes into hulls by any attribute they carry, including their domain and the clusters computed over the model's relationships. Click a hull to collapse it to a single node, and click that node to open it again. Grouping changes the drawing only.
