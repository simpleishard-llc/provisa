# Cypher 查询支持 {: #cypher-query-support }

Provisa 通过 `provisa/cypher/` 模块将 openCypher 的一个子集转换为 SQL。查询由一个自定义的递归下降解析器解析（不依赖外部 Cypher 库），针对模型进行架构解析，生成 SQL，然后路由到目标执行引擎。

## 已实现的特性 {: #implemented-features }

### 子句 {: #clauses }

| 子句 | 状态 | 说明 |
| -------- | -------- | ------- |
| `MATCH (n:Label)` | ✓ | 带标签、变量、内联属性的节点模式 |
| `OPTIONAL MATCH` | ✓ | 生成 LEFT JOIN |
| `WHERE` | ✓ | 完整的表达式支持；在 MATCH 之后应用 |
| `RETURN` | ✓ | 星号、属性访问、表达式、别名 |
| `RETURN DISTINCT` | ✓ | 生成 SELECT DISTINCT |
| `WITH` | ✓ | 生成一个命名 CTE（`_w0`、`_w1`……）；支持 `WITH … WHERE` |
| `ORDER BY` | ✓ | ASC / DESC |
| `SKIP` / `LIMIT` | ✓ | 映射到 SQL OFFSET / LIMIT |
| `UNION` / `UNION ALL` | ✓ | 跨子 AST 的递归联合 |
| `CALL { … }` | ✓ | 通过 `cypher_calls_to_sql_list` 进行顶层 call 子查询分解 |
| `CALL { WITH x … }` | ✓ | 相关子查询 → `CROSS JOIN LATERAL`；参见 §相关 CALL |
| `CALL db.labels()` | ✓ | 从模型返回节点标签；无 SQL 转换 |
| `CALL db.relationshipTypes()` | ✓ | 从模型返回关系类型 |
| `CALL db.propertyKeys()` | ✓ | 返回所有节点类型下的全部属性键名称 |
| `UNWIND` | ✓ | 数组转行展开；第一项成为 FROM，后续项成为 CROSS JOIN UNNEST |

### 匹配模式 {: #match-patterns }

| 模式 | 状态 | 说明 |
| --------- | -------- | ------- |
| `(n)`（无标签节点） | ✓ | 对所有已知类型的 UNION ALL |
| `(n:Label)` | ✓ | 映射到该 GraphQL 类型对应的已注册表 |
| `(n:Label {prop: val})` | ✓ | 内联属性过滤转为 WHERE |
| `(a)-[:TYPE]->(b)` | ✓ | 有向，单跳 |
| `(a)<-[:TYPE]-(b)` | ✓ | 反向遍历；联结列反转 |
| `(a)-[]->(b)` | ✓ | 任意 a→b 方向的关系；若匹配多个类型则为 UNION ALL |
| `(a)-[]-(b)` | ✓ | 双向；展开为所有正向和反向关系的 UNION ALL |
| `(a)-[:TYPE*..N]->(b)` | ✓ | 带上界的变长路径；自引用情形用递归 CTE，否则用扁平 JOIN |
| `(a)-[:TYPE*]->(b)`、`[*n..]` | ✓ | 无上界的变长路径；最多走到最大深度（见下文） |
| `(a)-[]->(b)-[]->(c)` | ✓ | 多跳链式 JOIN |
| `(n:DomainLabel)` | ✓ | 域标签 → 针对该域下所有类型的 UNION ALL 子查询 |
| `(n:A\|B)` | ✓ | 标签交替 → 临时域注入标签映射；对匹配类型做 UNION ALL |
| `shortestPath(…)` | ✓ | 异构端点用扁平 JOIN；同类型/自引用用 WITH RECURSIVE CTE |
| `allShortestPaths(…)` | ✓ | 与 shortestPath 相同，但不带 LIMIT 1 |

### 表达式与谓词 {: #expressions-and-predicates }

| 特性 | 状态 | SQL 映射 |
| --------- | -------- | ------------ |
| 属性访问 `n.prop` | ✓ | `n."prop"` |
| 参数 `$name` | ✓ | 位置化的 `$N` |
| 旧式参数 `{name}` | ✓ | 解析时规范化为 `$name` |
| 比较 `=`、`<>`、`<`、`>`、`<=`、`>=` | ✓ | 直接映射 |
| `AND`、`OR`、`NOT` | ✓ | 直接映射 |
| `IS NULL` / `IS NOT NULL` | ✓ | 直接映射 |
| `IN [list]` | ✓ | SQL IN；Cypher 的 `[...]` 方括号语法重写为 `(...)` |
| `STARTS WITH` | ✓ | `starts_with(col, val)` |
| `ENDS WITH` | ✓ | `col LIKE CONCAT('%', val)` |
| `CONTAINS` | ✓ | `strpos(col, val) > 0` |
| `=~` 正则 | ✓ | `regexp_like(col, pattern)` |
| `exists(n.prop)` | ✓ | `(n.prop) IS NOT NULL` |
| `EXISTS { MATCH … }` | ✓ | 相关的 `EXISTS (SELECT 1 FROM …)` 子查询 |
| `COUNT { MATCH … }` | ✓ | 相关的 `(SELECT count(*) FROM …)` 子查询 |
| `COLLECT { MATCH … RETURN x }` | ✓ | 相关的 `ARRAY(SELECT x FROM …)` 子查询 |
| `id(n)` | ✓ | 节点的永久整数 id：与 Bolt 为该节点发送的 id 以及 GDS 过程以 `nodeId` 返回的 id 相同。无论标签如何，任何两个节点都不会共用一个 id。键是一个属性（`n._id`）。`elementId(n)` 是同一 id 的文本形式 |
| `labels(n)` | ✓ | `ARRAY['Label']` |
| `keys(n)` | ✓ | `ARRAY['prop1', 'prop2', …]` |
| `type(r)` | ✓ | 编译期解析为 `'REL_TYPE'` 字符串字面量；无运行时列 |
| `length(p)` | ✓ | 递归 CTE 路径为 `_t.hops`；扁平 JOIN 路径为 `1` |
| `CASE WHEN … THEN … ELSE … END` | ✓ | 直接映射（搜索式和简单式两种形式） |
| 隐式 GROUP BY | ✓ | 当任一项包含聚合函数时，未聚合的 RETURN 项成为 GROUP BY 键 |

### 映射投影 {: #map-projections }

| 语法 | SQL 映射 |
| -------- | ------------ |
| `n { .prop1, .prop2 }` | `MAP(ARRAY['prop1','prop2'], ARRAY[n."prop1",n."prop2"])` |
| `n { .* }` | `MAP(ARRAY[all props...], ARRAY[n."col",...])` —— 从架构展开 |
| `n { .*, extra: expr }` | 全部架构属性加上命名键；合并后的 MAP |
| `n { key: expr }` | `MAP(ARRAY['key'], ARRAY[expr])` |

**对象属性。** 持有已声明对象的列（远程 GraphQL 类型的嵌入对象，或任何带对象字段注册的列）是映射属性：`RETURN n.address` 以映射返回它，无论引擎以何种形式返回，节点 `n` 也在其属性中携带它。指向已注册类型的远程 GraphQL 字段（一个对象或一个列表）不是属性；通过其关系到达。

### 聚合函数 {: #aggregation-functions }

| Cypher | SQL |
| -------- | ----- |
| `count(*)`、`count(x)` | 直接映射 |
| `count(DISTINCT x)` | `count(DISTINCT x)` |
| `collect(x)` | `array_agg(x)` |
| `avg`、`sum`、`min`、`max` | 直接映射 |
| `stDev(x)` | `stddev_samp(x)` |
| `stDevP(x)` | `stddev_pop(x)` |
| `percentileCont(x, p)` | `approx_percentile(x, p)` |
| `percentileDisc(x, p)` | `approx_percentile(x, p)` |

### 字符串函数 {: #string-functions }

| Cypher | SQL |
| -------- | ----- |
| `toLower(x)` | `lower(x)` |
| `toUpper(x)` | `upper(x)` |
| `ltrim(x)`、`rtrim(x)`、`trim(x)` | 直接映射 |
| `replace(x, a, b)` | 直接映射 |
| `reverse(x)` | 直接映射 |
| `split(x, d)` | 直接映射 |
| `left(x, n)` | `left(x, n)` |
| `right(x, n)` | `right(x, n)` |
| `substring(x, start, len)` | `substr(x, start+1, len)`（0→1 索引） |
| `size(string)` | `char_length(string)` |
| `size(list)` | `cardinality(list)` |

### 类型转换函数 {: #type-conversion-functions }

| Cypher | SQL |
| -------- | ----- |
| `toString(x)` | `CAST(x AS VARCHAR)` |
| `toInteger(x)` | `TRY_CAST(x AS BIGINT)` |
| `toFloat(x)` | `TRY_CAST(x AS DOUBLE)` |
| `toBoolean(x)` | `TRY_CAST(x AS BOOLEAN)` |
| `toStringOrNull`、`toIntegerOrNull`、`toFloatOrNull`、`toBooleanOrNull` | `TRY_CAST` 变体 |

### 数学函数 {: #math-functions }

| Cypher | SQL |
| -------- | ----- |
| `log(x)` | `ln(x)`（自然对数） |
| `log2(x)` | `log2(x)` |
| `range(start, end)` | `sequence(start, end)` |
| `abs`、`sqrt`、`ceil`、`floor`、`round`、`sign` | 直接透传 |

### 列表函数 {: #list-functions }

| Cypher | SQL |
| -------- | ----- |
| `head(list)` | `element_at(list, 1)` |
| `last(list)` | `element_at(list, -1)` |
| `tail(list)` | `slice(list, 2, cardinality(list))` |
| `isEmpty(list)` | `cardinality(list) = 0` |

### 列表推导式 {: #list-comprehensions }

| 语法 | SQL 映射 |
| -------- | ------------ |
| `[x IN list \| f(x)]` | `transform(list, x -> f(x))` |
| `[x IN list WHERE p(x)]` | `filter(list, x -> p(x))` |
| `[x IN list WHERE p(x) \| f(x)]` | `transform(filter(list, x -> p(x)), x -> f(x))` |
| `any(x IN list WHERE p(x))` | `any_match(list, x -> p(x))` |
| `all(x IN list WHERE p(x))` | `all_match(list, x -> p(x))` |
| `none(x IN list WHERE p(x))` | `none_match(list, x -> p(x))` |
| `single(x IN list WHERE p(x))` | `cardinality(filter(list, x -> p(x))) = 1` |
| `reduce(acc = init, x IN list \| expr)` | `reduce(list, init, (acc, x) -> expr, acc -> acc)` |

### 模式推导式 {: #pattern-comprehensions }

| 语法 | SQL 映射 |
| -------- | ------------ |
| `[(a)-[:R]->(b) \| b.prop]` | `ARRAY(SELECT b."prop" FROM ... WHERE a.fk = b.pk)` |
| `[(a)-[]->(b:Label) \| b.prop]` | 从模型推断类型；相同的 ARRAY 子查询形式 |

### 相关 CALL 子查询 {: #correlated-call-subqueries }

`CALL { WITH x MATCH (x)-[:R]->(n) RETURN n.prop AS alias }` 转换为 `CROSS JOIN LATERAL (SELECT n."prop" AS alias FROM ... WHERE x."pk" = n."fk")`。规则：

- 外层作用域变量（`x`）必须出现在 `WITH` 中
- 支持多个导入变量（`WITH a, b`）
- 内层 MATCH 中第一个源为横向绑定变量的关系，决定了内层的 `FROM` 和联结条件
- 不带 `WITH` 的非相关顶层 `CALL { ... }` 块由 `cypher_calls_to_sql_list` 处理

---

## 写入 {: #writes }

Cypher 通过 `/data/cypher` 端点支持三种写入模式，由 `provisa/cypher/write_translator.py` 执行。

| Cypher | SQL |
|---|---|
| `CREATE (n:Label {props})` | `INSERT INTO catalog.schema.table (cols) VALUES (vals)` |
| `MATCH (n:Label) WHERE … DELETE n` | `DELETE FROM catalog.schema.table WHERE …` |
| `MATCH (n:Label) WHERE … SET n.prop = val, …` | `UPDATE catalog.schema.table SET col = val, … WHERE …` |

属性名称通过域前缀剥离和别名解析映射到列；Cypher 标量值会被强制转换为目标列类型。响应体携带 `affected_rows` 计数。

节点的属性是其列的发布名称：列有别名时用别名，否则用命名约定下的名称——即 GraphQL 和 SQL 读取它所用的名称——在 `MATCH`、`RETURN`、`CREATE`、`SET` 和 `MERGE` 中一致。

不是该标签属性的名称，在任何被读取的地方（`WHERE`、`RETURN`、`ORDER BY`、任何表达式）都为 null，就像 Neo4j 中缺失的属性一样。标签未发布的列（受治理的对象列）或角色不能看到的列，读取结果相同：为 null，并且没有任何迹象表明它存在。写入从不静默。对这样的名称执行 `CREATE` 或 `SET` 会被拒绝，并报错 `<Label> has no property <name>`。

每个节点都有一个内置属性 `_id`，即它的键。它是键列的值；对于复合键，则是节点的标识 `Label|v1|v2`（按键顺序排列的每个键列，值中的 `|` 或 `\` 用 `\` 转义）。`_id` 可用于 `WHERE`、`RETURN` 和 `ORDER BY`，每个返回的模型节点在其属性中都带有它。图会话创建的节点没有语句写入的键。它以其被给定的属性应答（`CREATE (:X {prop: 42})` 返回 `(:X {prop: 42})`），其 `_id` 是会话对它自己的句柄。当数据源自己的 `_id` 列就是键时（例如 MongoDB 集合），内置属性读取的就是同一个值。

规则：

- 标签必须精确解析到一张已注册的表。歧义或未知标签是硬性错误；不进行模糊匹配。无法通过 Cypher 创建新标签或新类型。
- 每次写入都受目标表写入限制的门控：角色需要 `write` 权利和该操作的授权，且写入的列必须在授权中。不满足的角色会在编译期被拒绝。
- 后端数据源连接器必须支持 DML。只读数据源（Trino 联邦、没有 Delta 连接器的 Iceberg）会在转换时拒绝写入。
- 由外键或某个端点表上的列支撑的关系是只读的。写入它会被按名拒绝。
- 由已注册联结表支撑的关系可作为边写入。当两个端点已在语句中匹配时，`CREATE (a)-[:TYPE]->(b)` 会插入联结行；对这样的边执行 `DELETE` 会删除该行；对其属性执行 `SET` 会更新它。该写入与联结表上的任何其他写入受到完全相同的治理：写入限制、行规则、脱敏和角色的准入都适用。模型未注册的关系类型，或注册在它所连接的两个节点之外的标签之间的关系类型，会被按名拒绝。两个端点节点都必须在同一条语句中被匹配；关系写入从不创建其端点节点。
- 写入会经过完整的写入流水线：RLS 注入和变更后钩子（响应缓存失效、物化视图过期标记、Kafka 变更事件、热表重新加载）。
- `MERGE` 在上述相同的写入规则下改写为 MATCH 再 CREATE。当结果标签恰好指定一张模型表时，它是受治理的模型写入，否则是临时的。模型节点的 `DETACH DELETE` 在其标签恰好指定一张模型表、且它所分离的每个关系都是已注册的联结行时受治理。外键关系不能被分离，会被按名拒绝。
- `REMOVE n:Label` 会从节点上移除一个会话标签。对模型节点的属性执行 `REMOVE` 会被拒绝。

---

## 协议访问 {: #protocol-access }

Cypher 通过两种传输方式访问同一个受治理的流水线：

- **HTTP** —— `POST /data/cypher`，携带一个 JSON 请求体（`{"query": "...", "params": {...}}`）。返回类型化的行数据，写入操作则返回 `affected_rows`。`RETURN` 子句中的图变量序列化为 JSON：节点携带 `id`、`label`、`tableLabel` 和 `properties`；边携带 `identity`、`start`、`end`、`type`、`properties`、`startNode` 和 `endNode`；路径携带 `nodes`、`edges` 和 `length`/`hops`。已注册的命令也可以在这里通过 `CALL fn(args) YIELD col1, col2` 调用，位置参数按顺序映射到该命令声明的参数名称。
- **Bolt** —— 一个与 Neo4j 兼容的二进制协议服务器（PackStream 编解码、分块成帧），使 Neo4j Browser、Bloom 以及各类 Bolt 驱动能够对联邦图运行 Cypher。当 `PROVISA_BOLT_PORT` 被设置为非零值时启动，默认禁用；设置 `PROVISA_BOLT_CERT` / `PROVISA_BOLT_KEY` 以启用 TLS。 Bolt 认证将主体映射到用户，将数据库映射到角色：`SHOW DATABASES` 为每个（视图 × 角色）组合列出一个条目，命名为 `provisa_<role>`（业务域）或 `provisa_ops_<role>`（带 system/meta/ops 域）；`:use` 选择活动的角色和视图。关系通过 `rel_ids` 表获得持久的整数 ID，与 `node_ids` 的设计相仿。已注册的命令可以通过 `CALL command(args)` 调用，位置参数按顺序映射到声明的参数名称；`CALL dbms.*` / `CALL db.*` 过程优先。

### 图分析 {: #graph-analytics }

图算法通过 Neo4j Graph Data Science 库的过程运行，使用其 Neo4j 名称，经 HTTP 或 Bolt 以 `CALL` 调用。先投影一个命名图，在其上运行算法，再把结果匹配回您的节点。

| 过程 | 作用 |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | 由两条 Cypher 查询投影出一个图：一条返回每个节点的 `id`，另一条返回每个关系的 `source` 和 `target` |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | 投影您指定标签的所有节点，以及它们之间您指定类型的关系。标签要连同其域一起书写，例如 `'PetStore:Pets'` |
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
| [`gds.pageRank.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | 运行 `gds.pageRank`，并在您的图会话中把每个节点的得分设为该节点的属性 |
| [`gds.wcc.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | 运行 `gds.wcc`，并在您的图会话中把每个节点所属的连通分量设为该节点的属性 |
| `gds.util.asNode` | 返回 `nodeId` 所代表的节点 |
| `gds.util.asNodes` | 按列表顺序返回一组 `nodeId` 值所代表的节点 |

每个算法都有以下三种模式。`gds.pageRank.stream` 为每个节点返回一行，`gds.pageRank.stats` 返回运行摘要，`gds.pageRank.mutate` 把结果设为投影图中的属性。`gds.pageRank` 和 `gds.wcc` 还有第四种：`gds.pageRank.write` 和 `gds.wcc.write` 把结果设为节点本身的属性，保存在您的[图会话](#graph-session)中。与 Neo4j 一样，`gds.leiden`、`gds.triangleCount`、`gds.localClusteringCoefficient`、`gds.kcore` 和 `gds.spanningTree` 只在无向关系上运行：请用 `gds.graph.project` 和 `{orientation: 'UNDIRECTED'}` 投影这些关系。不在表中的 GDS 过程会按名称被拒绝。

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

## 图会话 {: #graph-session }

每个主体有一个会话图，由其 Bolt 连接、HTTP Cypher 请求和 MCP 调用共用。在该会话中，您可以创建仅存在于会话中的节点和关系，只有该主体可见，并可在同一个查询中把它们与受治理的模型数据放在一起读取。

### 创建临时节点 {: #creating-ephemeral-nodes }

指定了模型未注册标签的 `CREATE` 会产生一个临时节点。标签遵循与模型节点相同的 `Domain:Table` 约定，并保留一个域 `Session`：

```cypher
CREATE (:Session:Note {text: 'follow up tomorrow'})
CREATE (:Note {text: 'draft'})           -- resolves to Session:Note
```

`CREATE` 中第一个空闲标签成为该节点在会话域中的存储表。每个后续标签是一个标记：它进入会话的 `node_labels` 表，使 `MATCH (n:Tag)` 能找到该节点，`labels(n)` 列出它的所有标签。指定了域标签的 `CREATE` 会被按名拒绝；会话节点从不加入受治理的域。

恰好指定一张模型表且没有空闲标签的 `CREATE` 仍是受治理的模型写入，与以前一样。

### 创建临时关系 {: #creating-ephemeral-relationships }

临时关系可以带任意类型名。当它的类型名与已注册的联结类型匹配，并且两个端点节点都是已匹配的模型节点时，它是受治理的联结写入（参见 §写入）。其他每个关系，只要一端是临时的，或者类型是模型未注册的，就仅限于会话范围。

```cypher
MATCH (c:Customer {id: 42})
CREATE (n:Note {text: 'call back'})
CREATE (c)-[:HAS_NOTE]->(n)
```

`Customer` 行受治理；`Note` 和 `HAS_NOTE` 仅存在于会话中。

### 在受治理的数据旁读取会话数据 {: #reading-session-data-beside-governed-data }

对具有会话匹配项的标签执行 `MATCH`，会在角色的治理之下，把这些匹配项与模型的行一起展开。没有会话匹配项的标签与以前完全一样地编译，没有临时对象的会话不会有任何变化。

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

如果会话中存有 `Note` 节点，这会返回与其会话笔记联结的模型客户。受治理的 `Customer` 行一如既往地按角色的行规则和脱敏读取。

模型节点上的 `labels(n)` 返回其 `Domain:Table` 以及您用 `SET n:Tag` 添加的任何会话标记。临时节点上则返回 `CREATE` 给它的标签。

### 在现有节点上添加和移除标签 {: #adding-and-removing-labels-on-live-nodes }

`SET n:Label` 会给会话中的任何节点添加一个标签。在模型节点上，它记录一个会话标记；模型本身不会改变。`REMOVE n:Label` 会从模型节点上移除会话标记，或从临时节点上移除任何标签。模型节点上的标签写入随会话结束而结束。

### 会话范围 {: #session-scope }

会话在每个接口（Bolt、HTTP Cypher 和 MCP）上都属于主体。它按主体存储，并在最后一次使用后保留 `temp_tables.graph_session_retention_days` 天。它在主体清除它、主体的权限变化或保留期到期时结束。

SQL 临时表属于它自己的连接，不属于图会话；只有图会话会在主体的各个连接之间共享。

### 清除会话 {: #clearing-the-session }

可从 Cypher 页面（`DELETE /data/cypher/session`）或通过 MCP 工具清除会话。Bolt 没有对应的过程。

---

## 限制 {: #limitations }

### 设计约束 {: #design-constraints }

1. **支持的写入子句：**
   - `CREATE`
   - `MATCH … SET`
   - `MATCH … DELETE`
   - `MERGE`
   - `DETACH DELETE`

   每个都作为受治理的表写入执行。`MERGE` 在相同的写入规则下先 MATCH 再 CREATE。当节点有确切的模型目标、且所分离的每个关系都是已注册的联结时，`DETACH DELETE` 受治理。`REMOVE n:Label` 移除会话标签；对模型节点的属性执行 `REMOVE` 会被拒绝。不支持 APOC 过程。

2. **关系属性只存在于由联结表支撑的边上。** 基于一对外键列声明的边，在模型中只作为连接元数据存在，不存储任何属性，所以 `WHERE r.since > 2020` 或 `RETURN r.weight` 对它没有意义。基于联结表声明的边则带有属性。关联表的其余列就是该关系的属性，`RETURN r` 会返回它们。对其中某个属性的 `WHERE` 会编译为联结表别名上的谓词，因此它约束的是遍历本身，而不是在组装后过滤行。联结表会从图模式的节点一侧去掉：它在这里是边，在其他地方都是表。

3. **双向遍历** `(a)-[]-(b)` 会改写为模型中所有匹配的有向关系的正向与反向 UNION ALL。模型中的每个关系都有方向，双向语法只是展开为两个方向的语法糖。额外的分支在查询的最外层生成。同一查询中后续的 MATCH 模式不会在各分支中复制，这限制了含多个 MATCH 子句的查询中的双向模式。

4. **无界路径止于最大深度。** 没有上界的变长模式（`[*]`、`[*2..]` 或无界的 `shortestPath`）最多走到最大深度，默认 1000 跳。一次遍历在同一条路径中从不两次经过同一个关系，因此在有限的图上它会自行结束。该限制是安全网。到达该限制且本可继续的遍历会以 `variable-length path exceeded the maximum depth 1000` 失败；您绝不会得到被静默截断的答案。当您知道数据有多深时，请写出上界（`[*..10]`）。

   最大值是运维设置 `server.limits.graph_depth_limit`（环境变量 `PROVISA_GRAPH_DEPTH_LIMIT`）。它对下一个查询生效，SPARQL 属性路径也共用它。

   ```yaml
   server:
     limits:
       graph_depth_limit: 200
   ```

### 行为说明 {: #behaviour-notes }

5. **非自引用路径上的 `shortestPath` 使用扁平 JOIN，不按跳数排序。** 当起点与终点类型不同、且模式中不存在自引用关系时，转换器会沿最短的模式路径生成一条扁平 JOIN 链。该代码路径不跟踪跳数，所以不会生成 `ORDER BY hops`。结果是结构上最短的模式路径，它可能不同于跨多行数据的最短路径。

6. **多条架构路径会产生 `UNION ALL`。** 当两条跳数相同的架构路径连接相同的起点和终点类型时（例如 `Person -[WORKS_AT]-> Company` 和 `Person -[MANAGES]-> Company`），两者都会作为 `UNION ALL` 分支生成。不会对同时出现在两个分支中的重复行进行去重。

7. **每个 源→目标 类型对与 rel_type 组合只对应一个 `RelationshipMapping`。** 如果同一源类型上的两个 GraphQL 字段生成了相同的 `rel_type` 字符串（大写化后）指向相同的目标类型，第二次注册会覆盖 `CypherLabelMap.relationships` 中的第一次。关系键包含源和目标类型名称，因此类型名称相同但源/目标不同的关系对各自拥有独立条目，不受影响。

8. **`WITH` 子句 CTE 命名为 `_w0`、`_w1`……**名称在单次转换调用内按位置分配。若朴素地拼接多个已转换的查询（例如批处理场景），可能产生冲突的 CTE 名称。

### 表达式与模式覆盖范围 {: #expression-and-pattern-coverage }

Cypher 表达式被解析为 AST，并逐节点下推为 SQL（`provisa/cypher/expr_parser.py`、`provisa/gql/expr_visitor.py`）。该语法遵循 openCypher 的 `oC_Expression` 优先级体系。已支持：字面量、参数、属性访问、`n.prop`、索引与切片、算术运算（`+ - * / % ^`）、比较、`IN`、`STARTS WITH` / `ENDS WITH` / `CONTAINS` / `=~`、`IS [NOT] NULL`、布尔 `AND` / `OR` / `XOR` / `NOT`、`CASE`、列表与映射字面量、列表与模式推导式（包括 `p = (…)` 路径绑定）、映射投影、`reduce`、`all` / `any` / `none` / `single` 量词、存在性子查询，以及函数调用。

9. **标签是固定的；您无法通过 Cypher 创建对象类型。** 标签会解析为已知领域、已知对象类型或限定形式的 `domain:object_type`，也就是已注册模式定义的封闭集合。Cypher 从不引入新的标签或类型。您只能为可写数据源中已定义的类型创建实例：`CREATE` 会向这类表写入行（见 §Writes），但不能定义新的标签或类型。两种标签形式都可接受，表示同一个判断：后缀形式 `n:Label` 和完整形式 `n IS :Label`（及其否定 `n IS NOT :Label`）。限定标签写作 `n:domain:object_type`。

10. **`shortestPath` 和 `allShortestPaths` 只能在 `MATCH` 内部使用。** 在模式中（`MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person))`），它们会转换为 `WITH RECURSIVE` CTE，并要求起点和终点节点带标签。它们不支持出现在表达式位置，例如 `RETURN shortestPath((a)-[*]->(b))` 或 `WHERE length(shortestPath((a)-[*]->(b))) < 5`。递归改写由 `MATCH` 子句驱动，没有相关子查询可以承载它。

11. **列表推导式、`REDUCE` 和量词作用于列表值；模式推导式则进行遍历。** `reduce(...)`、`all/any/none/single(...)` 以及列表推导式 `[x IN list | …]` 作用于列表表达式，并下降为引擎的高阶列表函数。它们本身不遍历图。**模式**推导式 `[(a)-[:R]->(b) WHERE p | e]` 则会遍历：它的图模式按相关子查询处理，所以它的来源就是一次遍历。要把遍历结果送入列表形式，请使用 `nodes(p)` / `relationships(p)` / `collect(...)`，或直接使用模式推导式。
