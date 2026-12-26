# Cypher 查詢支援 {: #cypher-query-support }

Provisa 透過 `provisa/cypher/` 模組將 openCypher 的子集轉譯為 SQL。 查詢由一個自訂的遞迴下降剖析器剖析（不使用外部 Cypher 程式庫），對照模型進行結構描述解析，轉譯為 SQL 後，再路由至目標執行引擎。

## 已實作功能 {: #implemented-features }

### 子句 {: #clauses }

| 子句 | 狀態 | 備註 |
| -------- | -------- | ------- |
| `MATCH (n:Label)` | ✓ | 具標籤、變數、內嵌屬性的節點模式 |
| `OPTIONAL MATCH` | ✓ | 產出 LEFT JOIN |
| `WHERE` | ✓ | 完整運算式支援；於 MATCH 之後套用 |
| `RETURN` | ✓ | 星號、屬性存取、運算式、別名 |
| `RETURN DISTINCT` | ✓ | 產出 SELECT DISTINCT |
| `WITH` | ✓ | 產出一個具名 CTE（`_w0`、`_w1`、……）；支援 `WITH … WHERE` |
| `ORDER BY` | ✓ | ASC / DESC |
| `SKIP` / `LIMIT` | ✓ | 對應至 SQL 的 OFFSET / LIMIT |
| `UNION` / `UNION ALL` | ✓ | 跨子 AST 的遞迴聯集 |
| `CALL { … }` | ✓ | 經 `cypher_calls_to_sql_list` 進行頂層 call 子查詢分解 |
| `CALL { WITH x … }` | ✓ | 相關子查詢 → `CROSS JOIN LATERAL`；見「§相關 CALL」小節 |
| `CALL db.labels()` | ✓ | 自模型回傳節點標籤；無 SQL 轉譯 |
| `CALL db.relationshipTypes()` | ✓ | 自模型回傳關係型別 |
| `CALL db.propertyKeys()` | ✓ | 回傳所有節點型別中的所有屬性鍵名稱 |
| `UNWIND` | ✓ | 陣列展開為資料列；第一個項目成為 FROM，後續項目成為 CROSS JOIN UNNEST |

### 比對模式 {: #match-patterns }

| 模式 | 狀態 | 備註 |
| --------- | -------- | ------- |
| `(n)`（無標籤節點） | ✓ | 對所有已知型別執行 UNION ALL |
| `(n:Label)` | ✓ | 對應至該 GraphQL 型別所註冊的資料表 |
| `(n:Label {prop: val})` | ✓ | 內嵌屬性篩選條件成為 WHERE |
| `(a)-[:TYPE]->(b)` | ✓ | 有向、單跳 |
| `(a)<-[:TYPE]-(b)` | ✓ | 反向走訪；JOIN 欄位反轉 |
| `(a)-[]->(b)` | ✓ | 任意方向的 a→b 關係；若符合多個型別則 UNION ALL |
| `(a)-[]-(b)` | ✓ | 雙向；展開為所有正向及反向關係的 UNION ALL |
| `(a)-[:TYPE*..N]->(b)` | ✓ | 具上界的可變長度；自我參照時使用遞迴 CTE，否則使用扁平 JOIN |
| `(a)-[:TYPE*]->(b)`、`[*n..]` | ✓ | 無上界的可變長度；走訪至最大深度（見下文） |
| `(a)-[]->(b)-[]->(c)` | ✓ | 多跳鏈式 JOIN |
| `(n:DomainLabel)` | ✓ | 領域標籤 → 對該領域內所有型別執行 UNION ALL 子查詢 |
| `(n:A\|B)` | ✓ | 標籤替代 → 將特設領域注入標籤對應表；對符合的型別執行 UNION ALL |
| `shortestPath(…)` | ✓ | 異質端點使用扁平 JOIN；同型別／自我參照使用 WITH RECURSIVE CTE |
| `allShortestPaths(…)` | ✓ | 與 shortestPath 相同，惟不含 LIMIT 1 |

### 運算式與述詞 {: #expressions-and-predicates }

| 功能 | 狀態 | SQL 對應 |
| --------- | -------- | ------------ |
| 屬性存取 `n.prop` | ✓ | `n."prop"` |
| 參數 `$name` | ✓ | 位置式 `$N` |
| 舊式參數 `{name}` | ✓ | 於剖析時正規化為 `$name` |
| 比較 `=`、`<>`、`<`、`>`、`<=`、`>=` | ✓ | 直接對應 |
| `AND`、`OR`、`NOT` | ✓ | 直接對應 |
| `IS NULL` / `IS NOT NULL` | ✓ | 直接對應 |
| `IN [list]` | ✓ | SQL IN；Cypher 的 `[...]` 中括號語法改寫為 `(...)` |
| `STARTS WITH` | ✓ | `starts_with(col, val)` |
| `ENDS WITH` | ✓ | `col LIKE CONCAT('%', val)` |
| `CONTAINS` | ✓ | `strpos(col, val) > 0` |
| `=~` 正規表達式 | ✓ | `regexp_like(col, pattern)` |
| `exists(n.prop)` | ✓ | `(n.prop) IS NOT NULL` |
| `EXISTS { MATCH … }` | ✓ | 相關的 `EXISTS (SELECT 1 FROM …)` 子查詢 |
| `COUNT { MATCH … }` | ✓ | 相關的 `(SELECT count(*) FROM …)` 子查詢 |
| `COLLECT { MATCH … RETURN x }` | ✓ | 相關的 `ARRAY(SELECT x FROM …)` 子查詢 |
| `id(n)` | ✓ | 節點的永久整數 id：與 Bolt 為該節點傳送的 id，以及 GDS 程序以 `nodeId` 傳回的 id 相同。無論標籤為何，任何兩個節點都不會共用同一 id。鍵是一個屬性（`n._id`）。`elementId(n)` 是同一 id 的文字形式 |
| `labels(n)` | ✓ | `ARRAY['Label']` |
| `keys(n)` | ✓ | `ARRAY['prop1', 'prop2', …]` |
| `type(r)` | ✓ | 於編譯時解析為 `'REL_TYPE'` 字串常值；無執行時欄位 |
| `length(p)` | ✓ | 遞迴 CTE 路徑用 `_t.hops`；扁平 JOIN 路徑用 `1` |
| `CASE WHEN … THEN … ELSE … END` | ✓ | 直接對應（搜尋式及簡式兩種形式） |
| 隱含 GROUP BY | ✓ | 當任一項目含有聚合函式時，未聚合的 RETURN 項目成為 GROUP BY 鍵值 |

### Map 投影 {: #map-projections }

| 語法 | SQL 對應 |
| -------- | ------------ |
| `n { .prop1, .prop2 }` | `MAP(ARRAY['prop1','prop2'], ARRAY[n."prop1",n."prop2"])` |
| `n { .* }` | `MAP(ARRAY[all props...], ARRAY[n."col",...])`，自結構描述展開 |
| `n { .*, extra: expr }` | 所有結構描述屬性加上具名鍵值；合併的 MAP |
| `n { key: expr }` | `MAP(ARRAY['key'], ARRAY[expr])` |

**物件屬性。** 持有已宣告物件的欄（遠端 GraphQL 類型的嵌入物件，或任何帶物件欄位登記的欄）是映射屬性：`RETURN n.address` 以映射返回它，無論引擎以何種形式返回，節點 `n` 也在其屬性中攜帶它。指向已登記類型的遠端 GraphQL 欄位（一個物件或一個列表）不是屬性；透過其關聯到達。

### 聚合函式 {: #aggregation-functions }

| Cypher | SQL |
| -------- | ----- |
| `count(*)`、`count(x)` | 直接對應 |
| `count(DISTINCT x)` | `count(DISTINCT x)` |
| `collect(x)` | `array_agg(x)` |
| `avg`、`sum`、`min`、`max` | 直接對應 |
| `stDev(x)` | `stddev_samp(x)` |
| `stDevP(x)` | `stddev_pop(x)` |
| `percentileCont(x, p)` | `approx_percentile(x, p)` |
| `percentileDisc(x, p)` | `approx_percentile(x, p)` |

### 字串函式 {: #string-functions }

| Cypher | SQL |
| -------- | ----- |
| `toLower(x)` | `lower(x)` |
| `toUpper(x)` | `upper(x)` |
| `ltrim(x)`、`rtrim(x)`、`trim(x)` | 直接對應 |
| `replace(x, a, b)` | 直接對應 |
| `reverse(x)` | 直接對應 |
| `split(x, d)` | 直接對應 |
| `left(x, n)` | `left(x, n)` |
| `right(x, n)` | `right(x, n)` |
| `substring(x, start, len)` | `substr(x, start+1, len)`（0→1 索引） |
| `size(string)` | `char_length(string)` |
| `size(list)` | `cardinality(list)` |

### 型別轉換函式 {: #type-conversion-functions }

| Cypher | SQL |
| -------- | ----- |
| `toString(x)` | `CAST(x AS VARCHAR)` |
| `toInteger(x)` | `TRY_CAST(x AS BIGINT)` |
| `toFloat(x)` | `TRY_CAST(x AS DOUBLE)` |
| `toBoolean(x)` | `TRY_CAST(x AS BOOLEAN)` |
| `toStringOrNull`、`toIntegerOrNull`、`toFloatOrNull`、`toBooleanOrNull` | `TRY_CAST` 各變體 |

### 數學函式 {: #math-functions }

| Cypher | SQL |
| -------- | ----- |
| `log(x)` | `ln(x)`（自然對數） |
| `log2(x)` | `log2(x)` |
| `range(start, end)` | `sequence(start, end)` |
| `abs`、`sqrt`、`ceil`、`floor`、`round`、`sign` | 直接傳遞 |

### 清單函式 {: #list-functions }

| Cypher | SQL |
| -------- | ----- |
| `head(list)` | `element_at(list, 1)` |
| `last(list)` | `element_at(list, -1)` |
| `tail(list)` | `slice(list, 2, cardinality(list))` |
| `isEmpty(list)` | `cardinality(list) = 0` |

### 清單推導式 {: #list-comprehensions }

| 語法 | SQL 對應 |
| -------- | ------------ |
| `[x IN list \| f(x)]` | `transform(list, x -> f(x))` |
| `[x IN list WHERE p(x)]` | `filter(list, x -> p(x))` |
| `[x IN list WHERE p(x) \| f(x)]` | `transform(filter(list, x -> p(x)), x -> f(x))` |
| `any(x IN list WHERE p(x))` | `any_match(list, x -> p(x))` |
| `all(x IN list WHERE p(x))` | `all_match(list, x -> p(x))` |
| `none(x IN list WHERE p(x))` | `none_match(list, x -> p(x))` |
| `single(x IN list WHERE p(x))` | `cardinality(filter(list, x -> p(x))) = 1` |
| `reduce(acc = init, x IN list \| expr)` | `reduce(list, init, (acc, x) -> expr, acc -> acc)` |

### 模式推導式 {: #pattern-comprehensions }

| 語法 | SQL 對應 |
| -------- | ------------ |
| `[(a)-[:R]->(b) \| b.prop]` | `ARRAY(SELECT b."prop" FROM ... WHERE a.fk = b.pk)` |
| `[(a)-[]->(b:Label) \| b.prop]` | 型別自模型推斷；相同的 ARRAY 子查詢型態 |

### 相關 CALL 子查詢 {: #correlated-call-subqueries }

`CALL { WITH x MATCH (x)-[:R]->(n) RETURN n.prop AS alias }` 轉譯為 `CROSS JOIN LATERAL (SELECT n."prop" AS alias FROM ... WHERE x."pk" = n."fk")`。 規則：

- 外層作用域變數（`x`）必須出現於 `WITH` 中
- 支援多個匯入變數（`WITH a, b`）
- 內層 MATCH 中，來源為 lateral-bound 變數的第一個關係，決定了內層的 `FROM` 及 JOIN 條件
- 非相關的頂層 `CALL { ... }` 區塊（無 `WITH`）由 `cypher_calls_to_sql_list` 處理

---

## 寫入 {: #writes }

Cypher 透過 `/data/cypher` 端點支援三種寫入模式，由 `provisa/cypher/write_translator.py` 執行。

| Cypher | SQL |
|---|---|
| `CREATE (n:Label {props})` | `INSERT INTO catalog.schema.table (cols) VALUES (vals)` |
| `MATCH (n:Label) WHERE … DELETE n` | `DELETE FROM catalog.schema.table WHERE …` |
| `MATCH (n:Label) WHERE … SET n.prop = val, …` | `UPDATE catalog.schema.table SET col = val, … WHERE …` |

屬性名稱經由領域前綴剝除及別名解析對應至欄位；Cypher 純量值會被強制轉換為目標欄位型別。 回應本文帶有一個 `affected_rows` 計數。

節點的屬性是其欄位的發佈名稱：欄位有別名時用別名，否則用命名慣例下的名稱——即 GraphQL 和 SQL 讀取它所用的名稱——在 `MATCH`、`RETURN`、`CREATE`、`SET` 和 `MERGE` 中一致。

不屬於該標籤屬性的名稱，在任何被讀取的地方（`WHERE`、`RETURN`、`ORDER BY`、任何運算式）都是 null，如同 Neo4j 中缺少的屬性。標籤未發佈的欄位（受治理的物件欄位），或角色不可見的欄位，讀取方式相同：為 null，且沒有任何跡象顯示它存在。寫入絕不會靜默。對這類名稱做 `CREATE` 或 `SET` 會以 `<Label> has no property <name>` 被拒絕。

每個節點都有一個內建屬性 `_id`，即它的鍵。它是鍵欄位的值，或對複合鍵而言是節點的身分 `Label|v1|v2`（按鍵順序列出每個鍵欄位，值中的 `|` 或 `\` 以 `\` 跳脫）。`_id` 可用於 `WHERE`、`RETURN` 和 `ORDER BY`，每個傳回的模型節點都在其屬性中帶有它。由圖形工作階段建立的節點沒有任何陳述式寫入的鍵。它以所給的屬性回應（`CREATE (:X {prop: 42})` 傳回 `(:X {prop: 42})`），其 `_id` 是工作階段自己對它的控制代碼。當數據來源自己的 `_id` 欄位就是鍵時（例如 MongoDB 集合），內建屬性讀取到相同的值。

規則：

- 該標籤必須恰好解析至一個已註冊的資料表。含糊或未知的標籤即為硬性錯誤；不進行模糊比對。無法透過 Cypher 建立新標籤或型別。
- 每次寫入均受目標資料表寫入限制的閘控：角色需要 `write` 權利和該操作的授權，且寫入的欄位必須在授權中。不符合的角色會於編譯時被拒絕。
- 該後端數據來源連接器必須支援 DML。唯讀數據來源（Trino 聯邦、無 Delta 連接器的 Iceberg）會於轉譯時拒絕寫入。
- 由外部索引鍵或由其端點資料表之一上的欄位支撐的關係是唯讀的。寫入它會按名稱被拒絕。
- 由已註冊的聯結資料表支撐的關係，可以作為邊來寫入。當兩端都已在陳述式中匹配時，`CREATE (a)-[:TYPE]->(b)` 會插入聯結列；對這類邊做 `DELETE` 會刪除該列；對其屬性做 `SET` 會更新它。這項寫入的治理方式與聯結資料表上的任何其他寫入完全相同：寫入限制、列規則、遮罩和角色的准入都適用。模型未註冊的關係類型，或註冊在與其所連接的兩個節點不同的標籤之間的關係類型，會按名稱被拒絕。兩個端點節點必須在同一陳述式中被匹配；關係寫入絕不會建立它的端點節點。
- 寫入會經過完整的寫入管線：RLS 注入及變異後掛鉤（回應快取失效、具體化檢視標記過期、Kafka 變更事件、熱資料表重新載入）。
- `MERGE` 在上述相同的寫入規則下，改寫為 MATCH 再 CREATE。當結果標籤恰好指名一個模型資料表時，它是受治理的模型寫入，否則是暫存的。
- 當節點的標籤恰好指名一個模型資料表，且它所分離的每條關係都是已註冊的聯結列時，模型節點的 `DETACH DELETE` 才受治理。外部索引鍵關係無法被分離，會按名稱被拒絕。
- `REMOVE n:Label` 會從節點移除一個工作階段標籤。對模型節點的屬性做 `REMOVE` 會被拒絕。

---

## 協定存取 {: #protocol-access }

Cypher 經由兩種傳輸方式抵達相同的受治理管線：

- **HTTP**——`POST /data/cypher`，帶一個 JSON 本文（`{"query": "...", "params": {...}}`）。回傳具型別的資料列，或於寫入時回傳 `affected_rows`。`RETURN` 子句中的圖形變數序列化為 JSON：節點帶有 `id`、`label`、`tableLabel` 及 `properties`；邊帶有 `identity`、`start`、`end`、`type`、`properties`、`startNode` 及 `endNode`；路徑帶有 `nodes`、`edges` 及 `length`/`hops`。 已註冊的命令亦可於此處經 `CALL fn(args) YIELD col1, col2` 呼叫，位置式引數依序對應至該命令所宣告的引數名稱。
- **Bolt**——一個相容於 Neo4j 的二進位協定伺服器（PackStream 編解碼器、分塊 framing），讓 Neo4j Browser、Bloom 及 Bolt 驅動程式可於聯邦圖形上執行 Cypher。 當 `PROVISA_BOLT_PORT` 設為非零值時啟動，預設為停用；TLS 請設定 `PROVISA_BOLT_CERT` / `PROVISA_BOLT_KEY`。 Bolt 驗證將主體對應至使用者，將資料庫對應至角色：`SHOW DATABASES` 會為每個（檢視 × 角色）配對列出一筆項目，命名為 `provisa_<role>`（業務領域）或 `provisa_ops_<role>`（含系統/中繼/ops 領域）；`:use` 選取使用中的角色及檢視。 關係經由一個 `rel_ids` 資料表取得持久性整數 ID，其設計仿照 `node_ids`。 已註冊的命令可以 `CALL command(args)` 呼叫，位置式引數依序對應至已宣告的引數名稱；`CALL dbms.*` / `CALL db.*` 程序具優先權。

### 圖形分析 {: #graph-analytics }

圖形演算法透過 Neo4j Graph Data Science 程式庫的程序執行，使用其 Neo4j 名稱，經 HTTP 或 Bolt 以 `CALL` 呼叫。先投影一個具名圖形，在其上執行演算法，再把結果配對回你的節點。

| 程序 | 作用 |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | 由兩個 Cypher 查詢投影出一個圖形：一個傳回每個節點的 `id`，另一個傳回每個關係的 `source` 和 `target` |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | 投影你指定標籤的所有節點，以及它們之間你指定類型的關係。標籤要連同其網域一起書寫，例如 `'PetStore:Pets'` |
| [`gds.graph.list`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-list/) | 列出你投影的圖形 |
| [`gds.graph.drop`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-drop/) | 移除一個投影的圖形 |
| [`gds.pageRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | 根據指向每個節點的關係為該節點評分 |
| [`gds.articleRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/article-rank/) | PageRank 的變體：來自關係較少的節點的關係權重較低 |
| [`gds.betweenness`](https://neo4j.com/docs/graph-data-science/current/algorithms/betweenness-centrality/) | 根據其他節點之間有多少條最短路徑經過每個節點，為該節點評分 |
| [`gds.closeness`](https://neo4j.com/docs/graph-data-science/current/algorithms/closeness-centrality/) | 根據能到達每個節點的節點離它有多近，為該節點評分 |
| [`gds.closeness.harmonic`](https://neo4j.com/docs/graph-data-science/current/algorithms/harmonic-centrality/) | 適用於由分離部分組成的圖形的接近中心性：1 / 距離的平均值 |
| [`gds.degree`](https://neo4j.com/docs/graph-data-science/current/algorithms/degree-centrality/) | 統計每個節點的關係數 |
| [`gds.eigenvector`](https://neo4j.com/docs/graph-data-science/current/algorithms/eigenvector-centrality/) | 根據指向每個節點的節點的分數，為該節點評分 |
| [`gds.wcc`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | 找出弱連通分量：彼此之間沒有關係的節點組 |
| [`gds.scc`](https://neo4j.com/docs/graph-data-science/current/algorithms/strongly-connected-components/) | 找出強連通分量：組內每個節點都能到達其他所有節點 |
| [`gds.louvain`](https://neo4j.com/docs/graph-data-science/current/algorithms/louvain/) | 找出社群：內部關係多於隨機情況的節點組 |
| [`gds.leiden`](https://neo4j.com/docs/graph-data-science/current/algorithms/leiden/) | 像 Louvain 一樣找出社群，但不會留下連接不良的社群 |
| [`gds.labelPropagation`](https://neo4j.com/docs/graph-data-science/current/algorithms/label-propagation/) | 把多數鄰居的標籤給予每個節點，以此找出社群 |
| [`gds.triangleCount`](https://neo4j.com/docs/graph-data-science/current/algorithms/triangle-count/) | 統計每個節點所屬的三角形數 |
| [`gds.localClusteringCoefficient`](https://neo4j.com/docs/graph-data-science/current/algorithms/local-clustering-coefficient/) | 傳回節點的鄰居中彼此也是鄰居的比例 |
| [`gds.kcore`](https://neo4j.com/docs/graph-data-science/current/algorithms/k-core/) | 傳回每個節點的核心值：使該節點屬於一個每個節點都有 k 個關係的組的最大 k |
| [`gds.nodeSimilarity`](https://neo4j.com/docs/graph-data-science/current/algorithms/node-similarity/) | 按關係所指向的節點，找出最相似的節點 |
| [`gds.knn`](https://neo4j.com/docs/graph-data-science/current/algorithms/knn/) | 按你指定的節點屬性值，找出每個節點的最近鄰 |
| [`gds.shortestPath.dijkstra`](https://neo4j.com/docs/graph-data-science/current/algorithms/dijkstra-source-target/) | 找出從一個節點到一個或多個其他節點的最短路徑 |
| [`gds.allShortestPaths`](https://neo4j.com/docs/graph-data-science/current/algorithms/all-pairs-shortest-path/) | 傳回有路徑相連的每兩個節點之間的距離 |
| [`gds.bfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/bfs/) | 走訪來源節點可到達的節點，由近至遠 |
| [`gds.dfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/dfs/) | 走訪來源節點可到達的節點，先沿每個分支走到盡頭 |
| [`gds.spanningTree`](https://neo4j.com/docs/graph-data-science/current/algorithms/minimum-weight-spanning-tree/) | 找出一棵把來源節點與其可到達的每個節點連接起來的樹 |
| [`apoc.path.spanningTree`](https://neo4j.com/docs/apoc/current/overview/apoc.path/apoc.path.spanningTree/) | 為起始節點可到達的每個節點傳回一條路徑，按關係類型、標籤和深度選擇 |
| [`apoc.algo.dijkstra`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.dijkstra/) | 按你指定的關係屬性，找出兩個節點之間成本最低的路徑 |
| [`apoc.algo.allSimplePaths`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.allSimplePaths/) | 傳回兩個節點之間不重複走訪任何節點的所有路徑，直至你指定的長度 |
| [`gds.pageRank.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | 執行 `gds.pageRank`，並在你的圖形工作階段中把每個節點的分數設為該節點的屬性 |
| [`gds.wcc.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | 執行 `gds.wcc`，並在你的圖形工作階段中把每個節點所屬的連通分量設為該節點的屬性 |
| `gds.util.asNode` | 傳回 `nodeId` 所代表的節點 |
| `gds.util.asNodes` | 按清單順序傳回一組 `nodeId` 值所代表的節點 |

每個演算法都有以下三種模式。`gds.pageRank.stream` 為每個節點傳回一行，`gds.pageRank.stats` 傳回執行摘要，`gds.pageRank.mutate` 把結果設為投影圖形中的屬性。`gds.pageRank` 和 `gds.wcc` 還有第四種：`gds.pageRank.write` 和 `gds.wcc.write` 把結果設為節點本身的屬性，保存在你的[圖形工作階段](#graph-session)中。與 Neo4j 一樣，`gds.leiden`、`gds.triangleCount`、`gds.localClusteringCoefficient`、`gds.kcore` 和 `gds.spanningTree` 只在無向關係上執行：請用 `gds.graph.project` 和 `{orientation: 'UNDIRECTED'}` 投影這些關係。不在表中的 GDS 程序會按名稱被拒絕。

相似度和路徑程序有四點不同。`gds.shortestPath.dijkstra` 和 `gds.dfs` 沒有 `stats` 模式，`gds.allShortestPaths` 只有 `stream`。它們的 `mutate` 向投影圖形加入關係，類型由 `mutateRelationshipType` 指定。`gds.knn` 比較先前的 `mutate` 設定的節點屬性，因為投影不包含其他屬性。每個關係都計為距離 1。三個 `apoc` 程序不需要投影：它們沿着你的角色可以看到的關係前進。

節點參數（例如 `sourceNode`、`targetNodes` 或 `apoc` 程序的起始節點）接受你的陳述式配對到的節點或節點 ID。`path` 欄就是一條路徑：Bolt 驅動程式把它讀作路徑，Graph 頁面會繪製它，`nodes(path)`、`relationships(path)` 和 `length(path)` 可以讀取它。

此範例按同伴關係為示範中的寵物排名。請逐一傳送每個陳述式。首先投影圖形：

```cypher
CALL gds.graph.project.cypher(
  'companions',
  'MATCH (p:PetStore:Pets) RETURN id(p) AS id',
  'MATCH (a:PetStore:Pets)-[:BONDED_PAIR|LITTERMATE|SHARES_ENCLOSURE]->(b:PetStore:Pets) RETURN id(a) AS source, id(b) AS target'
)
YIELD graphName, nodeCount, relationshipCount
```

結果為 7 個節點和 6 個關係。讀取評分：

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
```

`nodeId` 是整數，與 Neo4j 用戶端收到的該節點 id 相同。在兩個查詢中，`id(p)` 代表它。評分採用 Neo4j 的公式，因此總和不會縮放為 1。將 `nodeId` 傳給 `gds.util.asNode` 即可讀取寵物本身：

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
RETURN gds.util.asNode(nodeId).name AS name, score ORDER BY score DESC LIMIT 3
```

| name | score |
| --- | --- |
| Rabbit 1 | 0.478 |
| Lion 3 | 0.395 |
| Dog 1 | 0.386 |

要把分數保留在寵物上，請寫入分數。`writeProperty` 指定屬性名稱：

```cypher
CALL gds.pageRank.write('companions', {writeProperty: 'score'}) YIELD nodePropertiesWritten
```

你的圖形工作階段中之後的每個陳述式都能透過 HTTP 和 Bolt 讀取它：

```cypher
MATCH (p:PetStore:Pets) RETURN p.name AS name, p.score AS score ORDER BY score DESC LIMIT 3
```

不會向資料來源寫入任何內容，工作階段結束時分數隨之消失。工作階段指令碼包含設定這些分數的陳述式。如果模型已為這些節點使用了 `writeProperty` 指定的名稱（例如 `name`），則會被拒絕。

完成後移除該圖形：

```cypher
CALL gds.graph.drop('companions') YIELD graphName
```

投影以你的角色讀取，因此只包含你有權查看的節點和關係。它只屬於你，並與你的[圖形工作階段](#graph-session)同時結束。它保存的是圖形的結構：關係權重、種子屬性和針對部分節點的個人化分數（`sourceNodes`）會被拒絕。

---

## 圖形工作階段 {: #graph-session }

每個主體有一個工作階段圖，由其 Bolt 連線、HTTP Cypher 請求和 MCP 呼叫共用。在該工作階段內，你可以建立只存在於工作階段、僅該主體可見的節點和關係，並在同一個查詢中把它們與受治理的模型數據放在一起讀取。

### 建立暫存節點 {: #creating-ephemeral-nodes }

`CREATE` 若指名了模型未註冊的標籤，就會產生暫存節點。標籤遵循與模型節點相同的 `Domain:Table` 慣例，另有一個保留網域 `Session`：

```cypher
CREATE (:Session:Note {text: 'follow up tomorrow'})
CREATE (:Note {text: 'draft'})           -- resolves to Session:Note
```

`CREATE` 中第一個自由標籤成為節點在工作階段網域中的儲存資料表。其後的每個標籤是一個標記：它進入工作階段的 `node_labels` 資料表，讓 `MATCH (n:Tag)` 能找到該節點，`labels(n)` 列出它的所有標籤。指名網域標籤的 `CREATE` 會按名稱被拒絕；工作階段節點絕不會加入受治理的網域。

指名恰好一個模型資料表、且沒有自由標籤的 `CREATE` 是受治理的模型寫入，與以往相同。

### 建立暫存關係 {: #creating-ephemeral-relationships }

暫存關係可以帶任何類型名稱。當它的類型名稱符合已註冊的聯結類型，且兩個端點節點都是已匹配的模型節點時，它是受治理的聯結寫入（見 §寫入）。其他所有關係，即一端為暫存節點、或類型為模型未註冊者，都屬於工作階段範圍。

```cypher
MATCH (c:Customer {id: 42})
CREATE (n:Note {text: 'call back'})
CREATE (c)-[:HAS_NOTE]->(n)
```

`Customer` 列是受治理的；`Note` 和 `HAS_NOTE` 僅存在於工作階段。

### 把工作階段數據與受治理數據並排讀取 {: #reading-session-data-beside-governed-data }

對有工作階段匹配的標籤做 `MATCH`，會展開為把這些匹配與模型的資料列並列，並受角色的治理約束。沒有工作階段匹配的標籤，編譯方式與以往完全相同；對於不持有任何暫存物件的工作階段，沒有任何改變。

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

如果工作階段持有 `Note` 節點，這會傳回與其工作階段備註聯結的模型客戶。受治理的 `Customer` 列一如既往，依角色的列規則和遮罩讀取。

模型節點上的 `labels(n)` 傳回它的 `Domain:Table`，加上你以 `SET n:Tag` 新增的任何工作階段標記。暫存節點上則傳回 `CREATE` 給它的標籤。

### 在現有節點上新增和移除標籤 {: #adding-and-removing-labels-on-live-nodes }

`SET n:Label` 會為工作階段中的任何節點新增標籤。在模型節點上，它記錄一個工作階段標記；模型本身不會改變。`REMOVE n:Label` 會從模型節點移除工作階段標記，或從暫存節點移除任何標籤。模型節點上的標籤寫入隨工作階段結束。

### 工作階段範圍 {: #session-scope }

在每個介面（Bolt、HTTP Cypher 和 MCP）上，工作階段都屬於主體。它按主體儲存，並在最後一次使用後保留 `temp_tables.graph_session_retention_days` 天。它在主體清除它、主體的權利改變，或保留期屆滿時結束。

SQL 暫存資料表屬於其自己的連線，不屬於圖形工作階段；只有圖形工作階段會在同一主體的各個連線之間共用。

### 清除工作階段 {: #clearing-the-session }

從 Cypher 頁面（`DELETE /data/cypher/session`）或透過 MCP 工具清除工作階段。Bolt 沒有對應的程序。

---

## 限制 {: #limitations }

### 設計限制 {: #design-constraints }

1. **支援的寫入子句：**
   - `CREATE`
   - `MATCH … SET`
   - `MATCH … DELETE`
   - `MERGE`
   - `DETACH DELETE`

   每項都以受治理的資料表寫入執行。`MERGE` 在相同的寫入規則下先執行 MATCH 再執行 CREATE。當節點有確切的模型目標，且每條被分離的關係都是已註冊的聯結資料表時，`DETACH DELETE` 才受治理。`REMOVE n:Label` 會移除工作階段標籤；對模型節點的屬性做 `REMOVE` 會被拒絕。不支援 APOC 程序。

2. **關係屬性只存在於由聯結資料表支撐的邊上。** 基於一對外鍵欄宣告的邊，在模型中只作為連接中繼資料存在，不儲存任何屬性，所以 `WHERE r.since > 2020` 或 `RETURN r.weight` 對它沒有意義。基於聯結資料表宣告的邊則帶有屬性。關聯表的其餘欄就是該關係的屬性，`RETURN r` 會傳回它們。對其中某個屬性的 `WHERE` 會編譯為聯結資料表別名上的謂詞，因此它約束的是走訪本身，而不是在組裝後篩選列。聯結資料表會從圖結構描述的節點一側去掉：它在這裏是邊，在其他地方都是資料表。

3. **雙向走訪** `(a)-[]-(b)` 會改寫為模型中所有符合的有向關係的正向與反向 UNION ALL。模型中的每個關係都有方向，雙向語法只是展開為兩個方向的語法糖。額外的分支在查詢的最外層產生。同一查詢中後續的 MATCH 模式不會在各分支中複製，這限制了含多個 MATCH 子句的查詢中的雙向模式。

4. **無界路徑止於最大深度。** 沒有上界的可變長度模式（`[*]`、`[*2..]` 或無界的 `shortestPath`）會走訪至最大深度，預設為 1000 跳。走訪在同一條路徑中絕不會兩次經過同一關係，所以在有限的圖上它會自行結束。這個上限是安全網。走到上限且仍可繼續的走訪，會以 `variable-length path exceeded the maximum depth 1000` 失敗；你絕不會得到被悄悄截斷的答案。當你知道數據有多深時，請寫上界（`[*..10]`）。

   上限是營運者設定 `server.limits.graph_depth_limit`（環境變數 `PROVISA_GRAPH_DEPTH_LIMIT`）。它對下一個查詢生效，SPARQL 屬性路徑也共用它。

   ```yaml
   server:
     limits:
       graph_depth_limit: 200
   ```

### 行為說明 {: #behaviour-notes }

5. **非自我參照路徑上的 `shortestPath` 使用扁平 JOIN，不按跳數排序。** 當起點與終點類型不同、且結構描述中不存在自我參照關係時，轉換器會沿最短的結構描述路徑產生一條扁平 JOIN 鏈。該程式碼路徑不追蹤跳數，所以不會產生 `ORDER BY hops`。結果是結構上最短的結構描述路徑，它可能不同於跨多列資料的最短路徑。

6. **多條結構描述路徑會產出 `UNION ALL`。**當兩條跳數相同的結構描述路徑連接相同的起訖型別時（例如 `Person -[WORKS_AT]-> Company` 及 `Person -[MANAGES]-> Company`），兩者均以 `UNION ALL` 分支發出。 不會對兩分支中皆出現的資料列進行去重複。

7. **每對來源→目標及 rel_type 組合僅有一個 `RelationshipMapping`。**若同一來源型別上的兩個 GraphQL 欄位，對同一目標型別產出相同的 `rel_type` 字串（轉大寫後），則第二次註冊會覆寫 `CypherLabelMap.relationships` 中的第一次註冊。該關係鍵值包含來源及目標型別名稱，因此具相同型別名稱的相異來源/目標配對，各自擁有獨立項目，不受影響。

8. **`WITH` 子句 CTE 命名為 `_w0`、`_w1`、……** 名稱於單次轉譯呼叫內依位置指派。若將多個已轉譯查詢組合（例如批次處理）而以樸素方式串接，可能產生 CTE 名稱衝突。

### 運算式與模式涵蓋範圍 {: #expression-and-pattern-coverage }

Cypher 運算式會被剖析為一個 AST，並逐節點降階為 SQL（`provisa/cypher/expr_parser.py`、`provisa/gql/expr_visitor.py`）。該文法遵循 openCypher 的 `oC_Expression` 優先權層級。支援項目：常值、參數、屬性存取、`n.prop`、索引與切片、算術運算（`+ - * / % ^`）、比較、`IN`、`STARTS WITH` / `ENDS WITH` / `CONTAINS` / `=~`、`IS [NOT] NULL`、布林 `AND` / `OR` / `XOR` / `NOT`、`CASE`、清單及 map 常值、清單及模式推導式（包含 `p = (…)` 路徑繫結）、map 投影、`reduce`、`all` / `any` / `none` / `single` 量詞、存在性子查詢，以及函式呼叫。

9. **標籤為固定值；您無法透過 Cypher 建立物件型別。** 標籤會解析為已知領域、已知物件型別或限定形式的 `domain:object_type`，也就是已登錄結構描述定義的封閉集合。Cypher 從不引入新的標籤或型別。您只能為可寫入資料來源中已定義的型別建立實例：`CREATE` 會向這類資料表寫入列（見 §Writes），但不能定義新的標籤或型別。兩種標籤形式都可接受，表示同一個判斷：後綴形式 `n:Label` 及完整形式 `n IS :Label`（及其否定 `n IS NOT :Label`）。限定標籤寫作 `n:domain:object_type`。

10. **`shortestPath` 及 `allShortestPaths` 只能在 `MATCH` 內部使用。** 在模式中（`MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person))`），它們會轉換為 `WITH RECURSIVE` CTE，並要求起點及終點節點帶標籤。它們不支援出現在運算式位置，例如 `RETURN shortestPath((a)-[*]->(b))` 或 `WHERE length(shortestPath((a)-[*]->(b))) < 5`。遞迴改寫由 `MATCH` 子句驅動，沒有相關子查詢可以承載它。

11. **清單推導式、`REDUCE` 及量詞均作用於清單值；模式推導式則進行走訪。** `reduce(...)`、`all/any/none/single(...)` 以及清單推導式 `[x IN list | …]` 作用於清單運算式，並下降為引擎的高階清單函數。它們本身不走訪圖。**模式**推導式 `[(a)-[:R]->(b) WHERE p | e]` 則會走訪：它的圖模式按相關子查詢處理，所以它的來源就是一次走訪。要把走訪結果送入清單形式，請使用 `nodes(p)` / `relationships(p)` / `collect(...)`，或直接使用模式推導式。
