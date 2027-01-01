# 在关系数据上使用 Cypher {: #cypher-over-your-relational-data }

**您的表已经是一张图。** 行就是节点。外键或 junction 表就是关系。Provisa 让您在数据所在之处用 Cypher 查询它们，无需复制任何内容，也无需加载图数据库。

```cypher
MATCH (c:Customer)-[:PLACED]->(o:Order)
WHERE o.total > 1000
RETURN c.name, count(o) AS orders
ORDER BY orders DESC
```

## 表如何变成图 {: #how-tables-become-a-graph }

| 在您的模型中 | 在 Cypher 中 |
|---|---|
| 表 | 标签 |
| 行 | 节点 |
| 列 | 节点的属性 |
| 有值的外键 | 一个关系，没有属性 |
| junction 行 | 一个关系 |
| junction 的其他列 | 该关系的属性 |
| junction 的类型列（如果有） | 该关系的类型 |

您只能看到您的角色可以看到的内容。行规则和脱敏对 Cypher 查询的作用与对 SQL 相同，指向您的角色无法读取的表的关系不匹配任何内容。

读取时，外键的作用与 junction 表完全相同。它能保存的内容较少：每行最多指向另一行，并且该链接没有属性。

## 使用您熟悉的工具 {: #use-what-you-know }

Provisa 通过了标准 openCypher 测试套件 3,880 个用例中的 3,570 个，没有一个失败。其余 310 个是有意跳过的，[一致性页面](conformance/cypher.md)给出了每一个的原因。

Neo4j Browser 和 Neo4j 驱动[通过 Bolt](#connect) 连接。以下库已随附：

- **图算法。** Neo4j 的 Graph Data Science 库中的 22 个算法以其 Neo4j 名称运行，其中包括 PageRank 和 Louvain。参见[图分析](#graph-analytics)。
- **APOC。** 您可以使用人们常用来检查模式、跟踪路径以及处理文本、列表和日期的调用。[Provisa 随附的 APOC 集合](commands.md#the-apoc-set-provisa-ships)列出了每一个。

有几处与 Neo4j 不同。模型中没有的标签会被拒绝，这样拼写错误就不会看起来像空应答。时间以微秒精度保存。

---

## 连接 {: #connect }

Cypher 通过三种方式访问您的数据，它们都处于相同的治理之下。

**HTTP。** 用 JSON 请求体发送 `POST /data/cypher`：`{"query": "...", "variables": {...}}`。读取返回带类型的行，写入返回 `affected_rows`，其中包含它创建、设置和删除的计数。`RETURN` 中的节点、关系和路径以 JSON 返回：

| 值 | 字段 |
|---|---|
| 节点 | `id`, `label`, `tableLabel`, `properties` |
| 关系 | `identity`, `start`, `end`, `type`, `properties`, `startNode`, `endNode` |
| 路径 | `nodes`, `edges` |

**Bolt。** Neo4j Browser、Bloom 和 Bolt 驱动像连接 Neo4j 服务器一样连接 Provisa。把 `PROVISA_BOLT_PORT` 设为非零值即可启动它；默认关闭。若要使用 TLS，请设置 `PROVISA_BOLT_CERT` 和 `PROVISA_BOLT_KEY`。

用 `bolt://` 或 `neo4j://` 连接，或通过 TLS 用 `bolt+s://` 或 `neo4j+s://` 连接。`neo4j://` 驱动会询问该使用哪些服务器，Provisa 以驱动所连接的地址应答，因此代理或映射的容器端口可以正常工作。没有发送地址的客户端会得到 `PROVISA_HOSTNAME`（`server.hostname`）和 Bolt 端口。如果没有设置它，请求会失败并指明该设置。

您以自己的 Provisa 用户登录 Bolt，所选的数据库就是您的角色。`SHOW DATABASES` 列出包含您业务域的 `provisa_<role>`，以及另外加入系统域的 `provisa_ops_<role>`。用 `:use` 切换。

**Arrow Flight。** Flight 以 Arrow 记录批次发送结果。用它把大型结果移入数据帧或文件。参见[通过 Arrow Flight 导出大型 Cypher 结果](cypher-over-flight.md)。

通过 HTTP 和 Bolt，已注册的命令是一个过程：`CALL command(args) YIELD col1, col2`。位置参数按顺序填入命令所声明的参数。参见[命令](commands.md)。

---

## 读取 {: #read }

### 子句 {: #clauses }

| 子句 | 说明 |
|---|---|
| `MATCH`, `OPTIONAL MATCH` | 带有标签、变量和内联属性的节点与关系模式 |
| `WHERE` | 位于 `MATCH`、`OPTIONAL MATCH` 或 `WITH` 之后 |
| `RETURN`, `RETURN DISTINCT` | `*`、属性、表达式和别名 |
| `WITH` | 把值传给查询的下一部分，可带自己的 `WHERE`、`ORDER BY`、`SKIP` 和 `LIMIT` |
| `ORDER BY`, `SKIP`, `LIMIT` | `ASC` 或 `DESC` |
| `UNION`, `UNION ALL` | |
| `UNWIND` | 把列表变成行 |
| `CALL { … }` | 子查询。以 `WITH x` 开头即可使用外层查询的变量，并且每行运行一次 |
| `CALL db.labels()`, `db.relationshipTypes()`, `db.propertyKeys()` | 您角色的图所包含的内容 |

### 模式 {: #patterns }

| 模式 | 匹配 |
|---|---|
| `(n)` | 您的角色可以看到的每个节点 |
| `(n:Label)`, `(n:Domain:Label)` | 一张表的行。两个域有同名的表时，请加上域 |
| `(n:Domain)` | 某个域中每张表的行 |
| `(n:A\|B)` | 带有两个标签中任意一个的节点 |
| `(n:Label {prop: value})` | 具有该属性值的节点 |
| `(a)-[:TYPE]->(b)`, `(a)<-[:TYPE]-(b)` | 一个关系，沿箭头所指的方向 |
| `(a)-[r]->(b)`, `(a)-[r]-(b)` | 一个任意类型的关系，单向或任意方向 |
| `(a)-[:TYPE*1..5]->(b)` | 由一到五个关系组成的路径 |
| `(a)-[:TYPE*]->(b)`, `[*2..]` | 没有上限的路径，直到最大深度（参见[限制](#limits)） |
| `shortestPath(…)`, `allShortestPaths(…)` | 对每一对端点，给出一条最短路径，或该长度的所有路径（参见[限制](#limits)）。两端都需要标签 |

可以在表达式中用 `n:Label` 或 `n IS :Label` 测试标签。

### 表达式 {: #expressions }

表达式语法就是 openCypher 的语法。您可以使用参数（`$name`，以及较早的 `{name}`）、算术、比较、`IN`、`STARTS WITH`、`ENDS WITH`、`CONTAINS`、用于正则表达式的 `=~`、`IS NULL`、`CASE`，以及 `AND`、`OR`、`XOR` 和 `NOT`。列表和映射可以书写、按索引访问和切片。

| 形式 | 示例 |
|---|---|
| 子查询 | `EXISTS { MATCH … }`, `COUNT { MATCH … }`, `COLLECT { MATCH … RETURN x }` |
| 映射投影 | `n { .name, .* , extra: expr }` |
| 列表推导 | `[x IN list WHERE x > 1 \| x * 2]` |
| 模式推导 | `[(a)-[:R]->(b) \| b.name]` |
| 量词 | `any`、`all`、`none`、`single`，如 `any(x IN list WHERE x > 1)` |
| 归约 | `reduce(total = 0, x IN list \| total + x)` |

含有聚合的 `RETURN` 或 `WITH` 会按其余各项分组。

### 函数 {: #functions }

| 种类 | 函数 |
|---|---|
| 聚合 | `count`, `sum`, `avg`, `min`, `max`, `collect`, `stDev`, `stDevP`, `percentileCont`, `percentileDisc` |
| 图 | `id`, `elementId`, `labels`, `type`, `keys`, `properties`, `nodes`, `relationships`, `startNode`, `endNode`, `length` |
| 列表 | `size`, `head`, `last`, `tail`, `range`, `reverse`, `isEmpty`, `toStringList`, `toIntegerList`, `toFloatList`, `toBooleanList` |
| 字符串 | `toLower`, `toUpper`, `trim`, `ltrim`, `rtrim`, `btrim`, `left`, `right`, `substring`, `replace`, `reverse`, `split`, `size`, `normalize` |
| 转换 | `toString`、`toInteger`、`toFloat`、`toBoolean`，各有 `OrNull` 形式，以及 `valueType` |
| 数学 | `abs`、`ceil`、`floor`、`round`、`sign`、`sqrt`、`exp`、`log`、`log10`、`log2`、`rand`、`isNaN`、`e`、`pi` 和三角函数 |
| 日期和时间 | `date`、`datetime`、`localdatetime`、`time`、`localtime`、`duration`、`timestamp`、`date.truncate` 及其同类、`duration.between`、`duration.inMonths`、`duration.inDays`、`duration.inSeconds`、`datetime.fromEpoch`、`datetime.fromEpochMillis` |
| 其他 | `coalesce`, `nullIf`, `exists`, `point`, `randomUUID` |

`log` 是自然对数。`substring` 从 0 开始计数。Cypher 没有的函数会被拒绝，即使底层引擎有同名的函数。

### 名称和键 {: #names-and-keys }

节点的属性是其列对外发布的名称：列有别名时用别名，否则用 GraphQL 和 SQL 读取它时所用的名称。同一个名称在每个子句中都有效。

读取不是该标签属性的名称会得到 null，与 Neo4j 相同。您的角色无法看到的列也这样读取，不会透露它的存在。写入这样的列会被拒绝，消息为 `<Label> has no property <name>`。

每个节点都有一个内置属性 `_id`，即它的键。对于复合键，它是节点的标识 `Label|v1|v2`，按键顺序包含每个键列，值中的每个 `|` 或 `\` 都用 `\` 转义。您可以在 `WHERE`、`RETURN` 和 `ORDER BY` 中使用 `_id`。

`id(n)` 则不同：它是一个固定的整数，任何其他节点都不会与它相同，无论标签是什么。Bolt 发送同一个数字，图算法以 `nodeId` 返回它。`elementId(n)` 是该 id 的文本形式。

保存对象的列是映射，因此 `RETURN n.address` 给您一个映射。指向已注册类型的 GraphQL 字段是关系，沿着它即可到达。

### 文本搜索 {: #search-text }

当标签的表含有标记为 `natural_language` 的列，并且您的角色读取这些列时不经脱敏，就可以按文本搜索该标签。`SHOW INDEXES` 按名称列出每个索引。节点索引是标签与其域用 `_` 连接，再加上 `_fulltext`；junction 的关系有一个名为 `<TYPE>_rel_fulltext` 的索引。

```cypher
CALL db.index.fulltext.queryNodes('SalesAnalytics_Orders_fulltext', '+late delivery', {limit: 10})
YIELD node, score
RETURN node, score
```

搜索字符串按 Lucene 的写法书写：`+` 要求某个词，`-` 排除某个词。行既按关键词也按含义排名，最好的在前。`db.index.fulltext.queryRelationships` 对关系做同样的事，并产出 `relationship` 和 `score`。两者都接受 `skip` 和 `limit`。

---

## 写入 {: #write }

Cypher 写入会去往两个地方之一。对您模型的行所做的更改保存在数据源中。其他一切都保存在您的[图会话](#graph-session)中，只有您能看到。

| 您写的内容 | 它的去向 |
|---|---|
| `CREATE (n:Customer {name: 'Ada'})`，指明一张表的标签 | 数据源中的新行 |
| `CREATE (n:Note {text: 'call back'})`，模型中没有的标签 | 您的会话 |
| `SET n.name = 'Ada'`，节点所属表的一列 | 数据源 |
| `SET n.score = 7`，该表没有的属性 | 您的会话，保存在节点旁边 |
| `SET n:Vip` | 您的会话，作为节点上的标记 |
| `CREATE (a)-[:TYPE]->(b)`，存储在 junction 表中的类型，位于两个模型节点之间 | 新的 junction 行 |
| `CREATE (a)-[:NOTED]->(b)`，模型中没有的类型 | 您的会话 |

一条语句可以同时做这两件事。在 `CREATE (c:Customer {name: 'Ada'})-[:HAS_NOTE]->(:Note {text: 'new'})` 中，客户是数据源中的一行，其余部分留在您的会话中。

### 写入您的表 {: #write-to-your-tables }

```cypher
CREATE (n:Customer {name: 'Ada', region: 'East'}) RETURN n

MATCH (n:Customer) WHERE n.region = 'East' SET n.tier = 'gold'

MATCH (n:Customer {name: 'Ada'}) DELETE n

MATCH (c:Customer {name: 'Ada'}), (p:Product) WHERE p.sku IN ['A1', 'A2']
CREATE (c)-[:FAVOURITE {since: 2026}]->(p)
```

您需要 `write` 权限，以及涵盖所写列的操作授权。行规则和脱敏的作用与其他任何写入相同，并且数据源必须接受写入：只读数据源会拒绝写入。

关系和删除有自己的规则：

- 存储在 junction 表中的关系可以创建、更改和删除。写入会落到 junction 行，并按对该表的写入来治理。
- 来自外键的关系只能读取。要更改它，请在持有键列的节点上设置该列。
- `DETACH DELETE` 删除该行以及把它与其他行联系起来的 junction 行。当节点有来自外键的关系时，它会被拒绝，这样就不会有其他行指向不存在的内容。
- 对列使用 `REMOVE` 会被拒绝。请使用 `SET n.column = null`。

写入还会清除因它而过期的缓存应答，刷新依赖该行的副本和热表，并发送该表的变更事件。

### MERGE

`MERGE` 查找模式，没有匹配时就创建它。`ON CREATE SET` 和 `ON MATCH SET` 在各自所指的情况下运行。

```cypher
MERGE (c:Customer {email: 'ada@example.com'})
ON CREATE SET c.name = 'Ada'
ON MATCH SET c.tier = 'gold'
```

查找和创建是两个步骤。如果两个人在同一时刻运行同一个 `MERGE`，两人都可能什么也没找到，并且都可能创建一行。在意这一点时，请在数据源中对该列加上唯一约束。

---

## 图会话 {: #graph-session }

您有一个图会话，由您的 Bolt 连接、HTTP 请求和 MCP 调用共享。您在其中添加的节点、关系、标签和属性只有您能看到。您可以在同一个查询中把它们与模型数据一起读取，而数据源永远看不到它们。

### 创建节点 {: #create-nodes }

给节点任意一个模型中没有的标签，也可以给多个标签或不给标签：

```cypher
CREATE (:Note {text: 'follow up tomorrow'})
CREATE (:Note:Urgent {text: 'call today'})
CREATE ({text: 'no label at all'})
```

带有两个模型标签的节点也只属于您，因为没有任何行可以属于两张表。域的名称不能单独用作标签。域是封闭的，因此会话中的任何内容都不会看起来像受治理的数据。

### 创建关系 {: #create-relationships }

您会话中的关系可以是任何类型，并连接任意两个节点，无论是您的还是模型的：

```cypher
MATCH (c:Customer {id: 42})
CREATE (c)-[:HAS_NOTE]->(:Note {text: 'call back'})
```

然后跨两者读取：

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

与往常一样，读取客户时适用您角色的行规则和脱敏。

### 设置标签和属性 {: #set-labels-and-properties }

`SET n:Label` 为任何节点添加标签。在模型节点上，它是您会话中的一个标记，`labels(n)` 把它列在模型的标签之后。`REMOVE n:Label` 会把它去掉。

该表没有的属性保存在您的会话中，位于节点旁边。之后的每条语句都能读到它。在您自己的节点和关系上，还可以用 `SET n = {…}` 替换全部属性，或用 `SET n += {…}` 添加若干属性。

### 删除 {: #delete }

`DELETE` 移除您自己的节点和关系。仍有关系的节点会被拒绝，与 Neo4j 相同；`DETACH DELETE` 会把关系一并移除。您可以一次删除多项：`DETACH DELETE n, r`。

如果语句失败，它写入您会话的内容会被撤销。它已经保存到数据源的行仍然保存着，错误信息会说明这一点。

### 为您添加的内容建立索引 {: #index-what-you-add }

大型会话有了索引会读得更快：

```cypher
CREATE INDEX note_day IF NOT EXISTS FOR (n:Note) ON (n.day)
```

`FOR ()-[r:HAS_NOTE]-() ON (r.day)` 为关系的属性建立索引。`SHOW INDEXES` 列出会话的索引，`DROP INDEX note_day` 移除其中一个。这些索引用于您自己的标签和类型。模型标签会被拒绝，因为它的索引属于数据源。

### 保留、保存或清除它 {: #keep-it-save-it-or-clear-it }

您的会话在最后一次使用之后保留 `temp_tables.graph_session_retention_days` 天。如果您清除它，或您的权限发生变化，它会更早结束。

您可以把它保存为 Cypher 脚本，以后运行该脚本来重建它。Cypher 页面在会话内容列表旁边为每个操作提供了按钮。通过 HTTP：

| 请求 | 作用 |
|---|---|
| `GET /data/cypher/session` | 列出您拥有的标签和关系类型及其数量 |
| `GET /data/cypher/session/script` | 返回构建该会话的语句，并填入其参数 |
| `DELETE /data/cypher/session` | 清除它 |

MCP 客户端可以用工具清除它。Bolt 没有用于此的过程。

SQL 临时表是另一回事：每张表都属于它自己的连接。

---

## 图分析 {: #graph-analytics }

图算法通过 Neo4j Graph Data Science 库的过程运行，使用其 Neo4j 名称，经 HTTP 或 Bolt 以 `CALL` 调用。先投影一个命名图，在其上运行算法，再把结果匹配回您的节点。

| 过程 | 作用 |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | 由两条 Cypher 查询投影出一个图：一条返回每个节点的 `id`，另一条返回每个关系的 `source` 和 `target` |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | 投影您指定标签的所有节点，以及它们之间您指定类型的关系。模型标签要连同其域一起书写，例如 `'PetStore:Pets'`。您图会话中的标签和类型也可以使用，既可单独使用，也可与模型的一起使用，而 `'*'` 会取全部 |
| [`gds.graph.list`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-list/) | 列出您投影的图 |
| [`gds.graph.drop`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-drop/) | 移除一个投影的图 |
| [`gds.pageRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | 根据指向每个节点的关系为该节点评分 |
| [`gds.articleRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/article-rank/) | PageRank 的变体：来自关系较少的节点的关系权重更低 |
| [`gds.betweenness`](https://neo4j.com/docs/graph-data-science/current/algorithms/betweenness-centrality/) | 根据其他节点之间有多少条最短路径经过每个节点，为该节点评分 |
| [`gds.closeness`](https://neo4j.com/docs/graph-data-science/current/algorithms/closeness-centrality/) | 根据能到达每个节点的节点离它有多近，为该节点评分 |
| [`gds.closeness.harmonic`](https://neo4j.com/docs/graph-data-science/current/algorithms/harmonic-centrality/) | 适用于由分离部分组成的图的接近中心性：1 / 距离的平均值 |
| [`gds.degree`](https://neo4j.com/docs/graph-data-science/current/algorithms/degree-centrality/) | 统计每个节点的关系数 |
| [`gds.eigenvector`](https://neo4j.com/docs/graph-data-science/current/algorithms/eigenvector-centrality/) | 根据指向每个节点的节点的得分，为该节点评分 |
| [`gds.wcc`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | 查找弱连通分量：彼此之间没有关系的节点组 |
| [`gds.scc`](https://neo4j.com/docs/graph-data-science/current/algorithms/strongly-connected-components/) | 查找强连通分量：组内每个节点都能到达其他所有节点 |
| [`gds.louvain`](https://neo4j.com/docs/graph-data-science/current/algorithms/louvain/) | 查找社区：内部关系多于随机情况的节点组 |
| [`gds.leiden`](https://neo4j.com/docs/graph-data-science/current/algorithms/leiden/) | 像 Louvain 一样查找社区，但不会留下连接不良的社区 |
| [`gds.labelPropagation`](https://neo4j.com/docs/graph-data-science/current/algorithms/label-propagation/) | 把多数邻居的标签赋给每个节点，以此查找社区 |
| [`gds.triangleCount`](https://neo4j.com/docs/graph-data-science/current/algorithms/triangle-count/) | 统计每个节点所属的三角形数 |
| [`gds.localClusteringCoefficient`](https://neo4j.com/docs/graph-data-science/current/algorithms/local-clustering-coefficient/) | 返回节点的邻居中彼此也是邻居的比例 |
| [`gds.kcore`](https://neo4j.com/docs/graph-data-science/current/algorithms/k-core/) | 返回每个节点的核心值：使该节点属于一个每个节点都有 k 个关系的组的最大 k |
| [`gds.nodeSimilarity`](https://neo4j.com/docs/graph-data-science/current/algorithms/node-similarity/) | 按关系所指向的节点，找出最相似的节点 |
| [`gds.knn`](https://neo4j.com/docs/graph-data-science/current/algorithms/knn/) | 按您指定的节点属性值，找出每个节点的最近邻 |
| [`gds.shortestPath.dijkstra`](https://neo4j.com/docs/graph-data-science/current/algorithms/dijkstra-source-target/) | 找出从一个节点到一个或多个其他节点的最短路径 |
| [`gds.allShortestPaths`](https://neo4j.com/docs/graph-data-science/current/algorithms/all-pairs-shortest-path/) | 返回有路径相连的每两个节点之间的距离 |
| [`gds.bfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/bfs/) | 访问源节点可到达的节点，由近及远 |
| [`gds.dfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/dfs/) | 访问源节点可到达的节点，先沿每个分支走到尽头 |
| [`gds.spanningTree`](https://neo4j.com/docs/graph-data-science/current/algorithms/minimum-weight-spanning-tree/) | 找出一棵把源节点与其可到达的每个节点连接起来的树 |
| [`apoc.path.spanningTree`](https://neo4j.com/docs/apoc/current/overview/apoc.path/apoc.path.spanningTree/) | 为起始节点可到达的每个节点返回一条路径，按关系类型、标签和深度选择 |
| [`apoc.algo.dijkstra`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.dijkstra/) | 按您指定的关系属性，找出两个节点之间成本最低的路径 |
| [`apoc.algo.allSimplePaths`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.allSimplePaths/) | 返回两个节点之间不重复访问任何节点的所有路径，直到您指定的长度 |
| `gds.<algorithm>.write` | 运行从 `gds.pageRank` 到 `gds.kcore` 的某个算法，并在您的图会话中把每个节点的结果设为该节点的属性。`gds.pageRank.write` 和 `gds.louvain.write` 是其中两个 |
| `gds.util.asNode` | 返回 `nodeId` 所代表的节点 |
| `gds.util.asNodes` | 按列表顺序返回一组 `nodeId` 值所代表的节点 |

每个算法都有以下三种模式。`gds.pageRank.stream` 为每个节点返回一行，`gds.pageRank.stats` 返回运行摘要，`gds.pageRank.mutate` 把结果设为投影图中的属性。从 `gds.pageRank` 到 `gds.kcore` 的算法为每个节点返回一个值，它们还有第四种：`write`（如 `gds.pageRank.write`）把结果设为节点本身的属性，保存在您的[图会话](#graph-session)中。它返回 `mutate` 的列，但以 `writeMillis` 代替 `mutateMillis`。与 Neo4j 一样，`gds.leiden`、`gds.triangleCount`、`gds.localClusteringCoefficient`、`gds.kcore` 和 `gds.spanningTree` 只在无向关系上运行：请用 `gds.graph.project` 和 `{orientation: 'UNDIRECTED'}` 投影这些关系。不在表中的 GDS 过程会被拒绝。

相似度和路径过程有四点不同。`gds.shortestPath.dijkstra` 和 `gds.dfs` 没有 `stats` 模式，`gds.allShortestPaths` 只有 `stream`。它们的 `mutate` 向投影图添加关系，类型由 `mutateRelationshipType` 指定。`gds.knn` 比较先前的 `mutate` 设置的节点属性，因为投影不包含其他属性。每个关系都计为距离 1。三个 `apoc` 过程不需要投影：它们沿着您的角色可以看到的关系前进。

节点参数（例如 `sourceNode`、`targetNodes` 或 `apoc` 过程的起始节点）接受您的语句匹配到的节点或节点 ID。`path` 列就是一条路径：Bolt 驱动程序把它读作路径，Graph 页面会绘制它，`nodes(path)`、`relationships(path)` 和 `length(path)` 可以读取它。

此示例按伙伴关系为演示中的宠物排名。请逐条发送每个语句。首先投影图：

```cypher
CALL gds.graph.project.cypher(
  'companions',
  'MATCH (p:PetStore:Pets) RETURN id(p) AS id',
  'MATCH (a:PetStore:Pets)-[:BONDED_PAIR|LITTERMATE|SHARES_ENCLOSURE]->(b:PetStore:Pets) RETURN id(a) AS source, id(b) AS target'
)
YIELD graphName, nodeCount, relationshipCount
```

结果为 7 个节点和 6 个关系。读取评分：

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
```

`nodeId` 是整数，与 Neo4j 客户端收到的该节点 id 相同。在两个查询中，`id(p)` 代表它。评分采用 Neo4j 的公式，因此总和不会缩放为 1。将 `nodeId` 传给 `gds.util.asNode` 即可读取宠物本身：

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
RETURN gds.util.asNode(nodeId).name AS name, score ORDER BY score DESC LIMIT 3
```

| name | score |
| --- | --- |
| Rabbit 1 | 0.478 |
| Lion 3 | 0.395 |
| Dog 1 | 0.386 |

要把得分保留在宠物上，请写入得分。`writeProperty` 指定属性名：

```cypher
CALL gds.pageRank.write('companions', {writeProperty: 'score'}) YIELD nodePropertiesWritten
```

您的图会话中之后的每条语句都能通过 HTTP 和 Bolt 读取它：

```cypher
MATCH (p:PetStore:Pets) RETURN p.name AS name, p.score AS score ORDER BY score DESC LIMIT 3
```

不会向数据源写入任何内容，会话结束时得分随之消失。会话脚本包含设置这些得分的语句。如果模型已为这些节点使用了 `writeProperty` 指定的名称（例如 `name`），则会被拒绝。

完成后移除该图：

```cypher
CALL gds.graph.drop('companions') YIELD graphName
```

投影以您的角色读取，因此只包含您有权查看的节点和关系。它只属于您，并与您的[图会话](#graph-session)同时结束。它保存的是图的结构：关系权重、种子属性和针对部分节点的个性化得分（`sourceNodes`）会被拒绝。

---

## 限制 {: #limits }

**没有上限的路径会在最大深度处停止。** 没有上限的模式（`[*]`、`[*2..]` 或没有上限的 `shortestPath`）默认最多走 1,000 个关系。没有路径会两次使用同一个关系，因此在大多数数据上，遍历远在此之前就结束了。到达最大值而仍可继续的遍历会失败，消息为 `variable-length path exceeded the maximum depth 1000`；您绝不会得到被悄悄截断的应答。知道数据有多深时，请写上上限，例如 `[*..10]`。

运维方用 `server.limits.graph_depth_limit` 或环境变量 `PROVISA_GRAPH_DEPTH_LIMIT` 设置最大值。它在下一个查询生效，SPARQL 属性路径也使用同一个值。

```yaml
server:
  limits:
    graph_depth_limit: 200
```

**最短路径是您的数据中最短的路径。** 对每一对端点，`shortestPath` 给出一条关系数最少的路径，`allShortestPaths` 给出该长度的每一条路径。下限（`[*2..5]`）或对路径的 `WHERE`（`length(p) >= 2`）会先得到满足，答案是满足它的最短路径。在两个标签之间，会搜索模型中跳数限制以内的每条路线，因此两对端点可以由不同的关系类型连接。同一对节点之间的两个关系是两条路径：`allShortestPaths` 为每个关系返回一行。

**最短路径搜索有规模限制。** 一条语句最多包含 180 次读取，两个标签之间需要更多读取的搜索只会走到这些读取所能到达的跳数。如果仍可能存在更长的路径，查询会以 `variable-length path exceeded the maximum depth N` 失败，其中 N 是已搜索的跳数。无法报告这一点的查询，例如带有 `ORDER BY` 的查询或 `CALL { }` 内的搜索，会在运行前被拒绝。请写出跳数限制（`[*..4]`）或指明关系类型，以缩小搜索范围。

**两个标签之间的最短路径需要未脱敏的键。** 搜索按节点的主键把每一跳与下一跳联接起来。如果某个角色读到的其中一个键是脱敏的，会以 `V005` 被拒绝，除非模型在两个标签之间只有一条路线，并且它给每一对端点最多一条路径。

**`shortestPath` 要写在 `MATCH` 中。** 请写 `MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person)) RETURN length(p)`。不能在 `RETURN` 或 `WHERE` 中调用它。

**外键关系没有属性。** 在这样的关系上，`r.since` 为 null。如果链接本身有内容要表达，请注册 junction 表。它的其他列会成为该关系的属性，对其中一列使用 `WHERE` 可以缩小所跟随的关系范围。

**标签和类型不能由计算得出。** 像 `(n:$label)` 这样的模式会被拒绝；请在查询中写出标签。
