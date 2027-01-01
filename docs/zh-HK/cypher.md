# 在關聯式數據上使用 Cypher {: #cypher-over-your-relational-data }

**你的資料表已經是一張圖。** 行就是節點。外部索引鍵或聯結資料表就是關係。Provisa 讓你在數據所在之處用 Cypher 查詢它們，毋須複製任何內容，也毋須載入圖形資料庫。

```cypher
MATCH (c:Customer)-[:PLACED]->(o:Order)
WHERE o.total > 1000
RETURN c.name, count(o) AS orders
ORDER BY orders DESC
```

## 資料表如何變成圖 {: #how-tables-become-a-graph }

| 在你的模型中 | 在 Cypher 中 |
|---|---|
| 資料表 | 標籤 |
| 行 | 節點 |
| 欄位 | 節點的屬性 |
| 有值的外部索引鍵 | 一個關係，沒有屬性 |
| 聯結資料表的行 | 一個關係 |
| 聯結資料表的其他欄位 | 該關係的屬性 |
| 聯結資料表的類型欄位（如有） | 該關係的類型 |

你只能看到你的角色可以看到的內容。行規則和遮罩對 Cypher 查詢的作用與對 SQL 相同，指向你的角色無法讀取的資料表的關係不會符合任何內容。

讀取時，外部索引鍵的作用與聯結資料表完全相同。它能保存的內容較少：每行最多指向另一行，而且該連結沒有屬性。

## 使用你熟悉的工具 {: #use-what-you-know }

Provisa 通過了標準 openCypher 測試套件 3,880 個案例中的 3,570 個，沒有一個失敗。其餘 310 個是有意略過的，[一致性頁面](conformance/cypher.md)給出了每一個的原因。

Neo4j Browser 和 Neo4j 驅動程式[透過 Bolt](#connect) 連線。以下程式庫已隨附：

- **圖形演算法。** Neo4j 的 Graph Data Science 程式庫中的 22 個演算法以其 Neo4j 名稱執行，其中包括 PageRank 和 Louvain。參見[圖形分析](#graph-analytics)。
- **APOC。** 你可以使用人們常用來檢查結構描述、跟隨路徑以及處理文字、清單和日期的呼叫。[Provisa 隨附的 APOC 集合](commands.md#the-apoc-set-provisa-ships)列出了每一個。

有幾處與 Neo4j 不同。模型中沒有的標籤會被拒絕，這樣拼寫錯誤就不會看起來像空答案。時間以微秒精度保存。

---

## 連線 {: #connect }

Cypher 透過三種方式存取你的數據，它們都處於相同的治理之下。

**HTTP。** 用 JSON 本文傳送 `POST /data/cypher`：`{"query": "...", "variables": {...}}`。讀取傳回帶類型的行，寫入傳回 `affected_rows`，其中包含它建立、設定和刪除的計數。`RETURN` 中的節點、關係和路徑以 JSON 傳回：

| 值 | 欄位 |
|---|---|
| 節點 | `id`, `label`, `tableLabel`, `properties` |
| 關係 | `identity`, `start`, `end`, `type`, `properties`, `startNode`, `endNode` |
| 路徑 | `nodes`, `edges` |

**Bolt。** Neo4j Browser、Bloom 和 Bolt 驅動程式像連線 Neo4j 伺服器一樣連線 Provisa。把 `PROVISA_BOLT_PORT` 設為非零值即可啟動它；預設關閉。如要使用 TLS，請設定 `PROVISA_BOLT_CERT` 和 `PROVISA_BOLT_KEY`。

用 `bolt://` 或 `neo4j://` 連線，或透過 TLS 用 `bolt+s://` 或 `neo4j+s://` 連線。`neo4j://` 驅動程式會詢問應使用哪些伺服器，Provisa 以驅動程式所連線的位址回答，因此代理伺服器或對應的容器連接埠可以正常運作。沒有傳送位址的用戶端會得到 `PROVISA_HOSTNAME`（`server.hostname`）和 Bolt 連接埠。如果沒有設定它，請求會失敗並指明該設定。

你以自己的 Provisa 使用者登入 Bolt，所選的資料庫就是你的角色。`SHOW DATABASES` 列出包含你業務網域的 `provisa_<role>`，以及另外加入系統網域的 `provisa_ops_<role>`。用 `:use` 切換。

**Arrow Flight。** Flight 以 Arrow 記錄批次傳送結果。用它把大型結果移入數據框或檔案。參見[透過 Arrow Flight 匯出大型 Cypher 結果](cypher-over-flight.md)。

透過 HTTP 和 Bolt，已註冊的命令是一個程序：`CALL command(args) YIELD col1, col2`。位置引數按順序填入命令所宣告的引數。參見[命令](commands.md)。

---

## 讀取 {: #read }

### 子句 {: #clauses }

| 子句 | 備註 |
|---|---|
| `MATCH`, `OPTIONAL MATCH` | 帶有標籤、變數和內嵌屬性的節點與關係模式 |
| `WHERE` | 位於 `MATCH`、`OPTIONAL MATCH` 或 `WITH` 之後 |
| `RETURN`, `RETURN DISTINCT` | `*`、屬性、運算式和別名 |
| `WITH` | 把值傳給查詢的下一部分，可帶自己的 `WHERE`、`ORDER BY`、`SKIP` 和 `LIMIT` |
| `ORDER BY`, `SKIP`, `LIMIT` | `ASC` 或 `DESC` |
| `UNION`, `UNION ALL` | |
| `UNWIND` | 把清單變成行 |
| `CALL { … }` | 子查詢。以 `WITH x` 開頭即可使用外層查詢的變數，而且每行執行一次 |
| `CALL db.labels()`, `db.relationshipTypes()`, `db.propertyKeys()` | 你角色的圖所包含的內容 |

### 模式 {: #patterns }

| 模式 | 符合 |
|---|---|
| `(n)` | 你的角色可以看到的每個節點 |
| `(n:Label)`, `(n:Domain:Label)` | 一張資料表的行。兩個網域有同名的資料表時，請加上網域 |
| `(n:Domain)` | 某個網域中每張資料表的行 |
| `(n:A\|B)` | 帶有兩個標籤中任何一個的節點 |
| `(n:Label {prop: value})` | 具有該屬性值的節點 |
| `(a)-[:TYPE]->(b)`, `(a)<-[:TYPE]-(b)` | 一個關係，沿箭嘴所指的方向 |
| `(a)-[r]->(b)`, `(a)-[r]-(b)` | 一個任何類型的關係，單向或任何方向 |
| `(a)-[:TYPE*1..5]->(b)` | 由一至五個關係組成的路徑 |
| `(a)-[:TYPE*]->(b)`, `[*2..]` | 沒有上限的路徑，直到最大深度（參見[限制](#limits)） |
| `shortestPath(…)`, `allShortestPaths(…)` | 對每一對端點，給出一條最短路徑，或該長度的所有路徑（參見[限制](#limits)）。兩端都需要標籤 |

可以在運算式中用 `n:Label` 或 `n IS :Label` 測試標籤。

### 運算式 {: #expressions }

運算式語法就是 openCypher 的語法。你可以使用參數（`$name`，以及較早的 `{name}`）、算術、比較、`IN`、`STARTS WITH`、`ENDS WITH`、`CONTAINS`、用於正規表示式的 `=~`、`IS NULL`、`CASE`，以及 `AND`、`OR`、`XOR` 和 `NOT`。清單和映射可以書寫、按索引存取和切片。

| 形式 | 示例 |
|---|---|
| 子查詢 | `EXISTS { MATCH … }`, `COUNT { MATCH … }`, `COLLECT { MATCH … RETURN x }` |
| 映射投影 | `n { .name, .* , extra: expr }` |
| 清單推導 | `[x IN list WHERE x > 1 \| x * 2]` |
| 模式推導 | `[(a)-[:R]->(b) \| b.name]` |
| 量詞 | `any`、`all`、`none`、`single`，如 `any(x IN list WHERE x > 1)` |
| 歸約 | `reduce(total = 0, x IN list \| total + x)` |

含有彙總的 `RETURN` 或 `WITH` 會按其餘各項分組。

### 函數 {: #functions }

| 種類 | 函數 |
|---|---|
| 彙總 | `count`, `sum`, `avg`, `min`, `max`, `collect`, `stDev`, `stDevP`, `percentileCont`, `percentileDisc` |
| 圖形 | `id`, `elementId`, `labels`, `type`, `keys`, `properties`, `nodes`, `relationships`, `startNode`, `endNode`, `length` |
| 清單 | `size`, `head`, `last`, `tail`, `range`, `reverse`, `isEmpty`, `toStringList`, `toIntegerList`, `toFloatList`, `toBooleanList` |
| 字串 | `toLower`, `toUpper`, `trim`, `ltrim`, `rtrim`, `btrim`, `left`, `right`, `substring`, `replace`, `reverse`, `split`, `size`, `normalize` |
| 轉換 | `toString`、`toInteger`、`toFloat`、`toBoolean`，各有 `OrNull` 形式，以及 `valueType` |
| 數學 | `abs`、`ceil`、`floor`、`round`、`sign`、`sqrt`、`exp`、`log`、`log10`、`log2`、`rand`、`isNaN`、`e`、`pi` 和三角函數 |
| 日期和時間 | `date`、`datetime`、`localdatetime`、`time`、`localtime`、`duration`、`timestamp`、`date.truncate` 及其同類、`duration.between`、`duration.inMonths`、`duration.inDays`、`duration.inSeconds`、`datetime.fromEpoch`、`datetime.fromEpochMillis` |
| 其他 | `coalesce`, `nullIf`, `exists`, `point`, `randomUUID` |

`log` 是自然對數。`substring` 從 0 開始計數。Cypher 沒有的函數會被拒絕，即使底層引擎有同名的函數。

### 名稱和鍵 {: #names-and-keys }

節點的屬性是其欄位對外發佈的名稱：欄位有別名時用別名，否則用 GraphQL 和 SQL 讀取它時所用的名稱。同一個名稱在每個子句中都有效。

讀取不是該標籤屬性的名稱會得到 null，與 Neo4j 相同。你的角色無法看到的欄位也這樣讀取，不會透露它的存在。寫入這樣的欄位會被拒絕，訊息為 `<Label> has no property <name>`。

每個節點都有一個內置屬性 `_id`，即它的鍵。對於複合鍵，它是節點的識別 `Label|v1|v2`，按鍵順序包含每個鍵欄位，值中的每個 `|` 或 `\` 都用 `\` 逸出。你可以在 `WHERE`、`RETURN` 和 `ORDER BY` 中使用 `_id`。

`id(n)` 則不同：它是一個固定的整數，任何其他節點都不會與它相同，無論標籤是甚麼。Bolt 傳送同一個數字，圖形演算法以 `nodeId` 傳回它。`elementId(n)` 是該 id 的文字形式。

保存物件的欄位是映射，因此 `RETURN n.address` 給你一個映射。指向已註冊類型的 GraphQL 欄位是關係，沿著它即可到達。

### 文字搜尋 {: #search-text }

當標籤的資料表含有標記為 `natural_language` 的欄位，而你的角色讀取這些欄位時不經遮罩，就可以按文字搜尋該標籤。`SHOW INDEXES` 按名稱列出每個索引。節點索引是標籤與其網域用 `_` 連接，再加上 `_fulltext`；聯結資料表的關係有一個名為 `<TYPE>_rel_fulltext` 的索引。

```cypher
CALL db.index.fulltext.queryNodes('SalesAnalytics_Orders_fulltext', '+late delivery', {limit: 10})
YIELD node, score
RETURN node, score
```

搜尋字串按 Lucene 的寫法書寫：`+` 要求某個字，`-` 排除某個字。行既按關鍵字也按含義排名，最好的在前。`db.index.fulltext.queryRelationships` 對關係做同樣的事，並產出 `relationship` 和 `score`。兩者都接受 `skip` 和 `limit`。

---

## 寫入 {: #write }

Cypher 寫入會去往兩個地方之一。對你模型的行所做的更改儲存在數據來源中。其他一切都保存在你的[圖形工作階段](#graph-session)中，只有你能看到。

| 你寫的內容 | 它的去向 |
|---|---|
| `CREATE (n:Customer {name: 'Ada'})`，指明一張資料表的標籤 | 數據來源中的新行 |
| `CREATE (n:Note {text: 'call back'})`，模型中沒有的標籤 | 你的工作階段 |
| `SET n.name = 'Ada'`，節點所屬資料表的一個欄位 | 數據來源 |
| `SET n.score = 7`，該資料表沒有的屬性 | 你的工作階段，保存在節點旁邊 |
| `SET n:Vip` | 你的工作階段，作為節點上的標記 |
| `CREATE (a)-[:TYPE]->(b)`，儲存在聯結資料表中的類型，位於兩個模型節點之間 | 聯結資料表的新行 |
| `CREATE (a)-[:NOTED]->(b)`，模型中沒有的類型 | 你的工作階段 |

一條陳述式可以同時做這兩件事。在 `CREATE (c:Customer {name: 'Ada'})-[:HAS_NOTE]->(:Note {text: 'new'})` 中，客戶是數據來源中的一行，其餘部分留在你的工作階段中。

### 寫入你的資料表 {: #write-to-your-tables }

```cypher
CREATE (n:Customer {name: 'Ada', region: 'East'}) RETURN n

MATCH (n:Customer) WHERE n.region = 'East' SET n.tier = 'gold'

MATCH (n:Customer {name: 'Ada'}) DELETE n

MATCH (c:Customer {name: 'Ada'}), (p:Product) WHERE p.sku IN ['A1', 'A2']
CREATE (c)-[:FAVOURITE {since: 2026}]->(p)
```

你需要 `write` 權限，以及涵蓋所寫欄位的操作授權。行規則和遮罩的作用與其他任何寫入相同，而且數據來源必須接受寫入：唯讀數據來源會拒絕寫入。

關係和刪除有自己的規則：

- 儲存在聯結資料表中的關係可以建立、更改和刪除。寫入會落到聯結資料表的行，並按對該資料表的寫入來治理。
- 來自外部索引鍵的關係只能讀取。要更改它，請在持有鍵欄位的節點上設定該欄位。
- `DETACH DELETE` 刪除該行以及把它與其他行連繫起來的聯結資料表的行。當節點有來自外部索引鍵的關係時，它會被拒絕，這樣就不會有其他行指向不存在的內容。
- 對欄位使用 `REMOVE` 會被拒絕。請使用 `SET n.column = null`。

寫入還會清除因它而過期的快取答案，重新整理依賴該行的複本和熱資料表，並傳送該資料表的變更事件。

### MERGE

`MERGE` 尋找模式，沒有相符時就建立它。`ON CREATE SET` 和 `ON MATCH SET` 在各自所指的情況下執行。

```cypher
MERGE (c:Customer {email: 'ada@example.com'})
ON CREATE SET c.name = 'Ada'
ON MATCH SET c.tier = 'gold'
```

尋找和建立是兩個步驟。如果兩個人在同一時刻執行同一個 `MERGE`，兩人都可能甚麼也沒找到，並且都可能建立一行。在意這一點時，請在數據來源中對該欄位加上唯一約束。

---

## 圖形工作階段 {: #graph-session }

你有一個圖形工作階段，由你的 Bolt 連線、HTTP 請求和 MCP 呼叫共用。你在其中加入的節點、關係、標籤和屬性只有你能看到。你可以在同一個查詢中把它們與模型數據一起讀取，而數據來源永遠看不到它們。

### 建立節點 {: #create-nodes }

給節點任何一個模型中沒有的標籤，也可以給多個標籤或不給標籤：

```cypher
CREATE (:Note {text: 'follow up tomorrow'})
CREATE (:Note:Urgent {text: 'call today'})
CREATE ({text: 'no label at all'})
```

帶有兩個模型標籤的節點也只屬於你，因為沒有任何行可以屬於兩張資料表。網域的名稱不能單獨用作標籤。網域是封閉的，因此工作階段中的任何內容都不會看起來像受治理的數據。

### 建立關係 {: #create-relationships }

你工作階段中的關係可以是任何類型，並連接任何兩個節點，無論是你的還是模型的：

```cypher
MATCH (c:Customer {id: 42})
CREATE (c)-[:HAS_NOTE]->(:Note {text: 'call back'})
```

然後跨兩者讀取：

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

與往常一樣，讀取客戶時適用你角色的行規則和遮罩。

### 設定標籤和屬性 {: #set-labels-and-properties }

`SET n:Label` 為任何節點加入標籤。在模型節點上，它是你工作階段中的一個標記，`labels(n)` 把它列在模型的標籤之後。`REMOVE n:Label` 會把它去掉。

該資料表沒有的屬性保存在你的工作階段中，位於節點旁邊。之後的每條陳述式都能讀到它。在你自己的節點和關係上，還可以用 `SET n = {…}` 取代全部屬性，或用 `SET n += {…}` 加入若干屬性。

### 刪除 {: #delete }

`DELETE` 移除你自己的節點和關係。仍有關係的節點會被拒絕，與 Neo4j 相同；`DETACH DELETE` 會把關係一併移除。你可以一次刪除多項：`DETACH DELETE n, r`。

如果陳述式失敗，它寫入你工作階段的內容會被復原。它已經儲存到數據來源的行仍然保存著，錯誤訊息會說明這一點。

### 為你加入的內容建立索引 {: #index-what-you-add }

大型工作階段有了索引會讀得更快：

```cypher
CREATE INDEX note_day IF NOT EXISTS FOR (n:Note) ON (n.day)
```

`FOR ()-[r:HAS_NOTE]-() ON (r.day)` 為關係的屬性建立索引。`SHOW INDEXES` 列出工作階段的索引，`DROP INDEX note_day` 移除其中一個。這些索引用於你自己的標籤和類型。模型標籤會被拒絕，因為它的索引屬於數據來源。

### 保留、儲存或清除它 {: #keep-it-save-it-or-clear-it }

你的工作階段在最後一次使用之後保留 `temp_tables.graph_session_retention_days` 天。如果你清除它，或你的權限有變更，它會更早結束。

你可以把它儲存為 Cypher 指令碼，以後執行該指令碼來重建它。Cypher 頁面在工作階段內容清單旁邊為每個操作提供了按鈕。透過 HTTP：

| 請求 | 作用 |
|---|---|
| `GET /data/cypher/session` | 列出你擁有的標籤和關係類型及其數量 |
| `GET /data/cypher/session/script` | 傳回建構該工作階段的陳述式，並填入其參數 |
| `DELETE /data/cypher/session` | 清除它 |

MCP 用戶端可以用工具清除它。Bolt 沒有用於此的程序。

SQL 暫存資料表是另一回事：每張資料表都屬於它自己的連線。

---

## 圖形分析 {: #graph-analytics }

圖形演算法透過 Neo4j Graph Data Science 程式庫的程序執行，使用其 Neo4j 名稱，經 HTTP 或 Bolt 以 `CALL` 呼叫。先投影一個具名圖形，在其上執行演算法，再把結果配對回你的節點。

| 程序 | 作用 |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | 由兩個 Cypher 查詢投影出一個圖形：一個傳回每個節點的 `id`，另一個傳回每個關係的 `source` 和 `target` |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | 投影你指定標籤的所有節點，以及它們之間你指定類型的關係。模型標籤要連同其網域一起書寫，例如 `'PetStore:Pets'`。你圖形工作階段中的標籤和類型也可以使用，既可單獨使用，也可與模型的一起使用，而 `'*'` 會取全部 |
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
| `gds.<algorithm>.write` | 執行從 `gds.pageRank` 到 `gds.kcore` 的某個演算法，並在你的圖形工作階段中把每個節點的結果設為該節點的屬性。`gds.pageRank.write` 和 `gds.louvain.write` 是其中兩個 |
| `gds.util.asNode` | 傳回 `nodeId` 所代表的節點 |
| `gds.util.asNodes` | 按清單順序傳回一組 `nodeId` 值所代表的節點 |

每個演算法都有以下三種模式。`gds.pageRank.stream` 為每個節點傳回一行，`gds.pageRank.stats` 傳回執行摘要，`gds.pageRank.mutate` 把結果設為投影圖形中的屬性。從 `gds.pageRank` 到 `gds.kcore` 的演算法為每個節點傳回一個值，它們還有第四種：`write`（如 `gds.pageRank.write`）把結果設為節點本身的屬性，保存在你的[圖形工作階段](#graph-session)中。它傳回 `mutate` 的欄位，但以 `writeMillis` 代替 `mutateMillis`。與 Neo4j 一樣，`gds.leiden`、`gds.triangleCount`、`gds.localClusteringCoefficient`、`gds.kcore` 和 `gds.spanningTree` 只在無向關係上執行：請用 `gds.graph.project` 和 `{orientation: 'UNDIRECTED'}` 投影這些關係。不在表中的 GDS 程序會被拒絕。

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

## 限制 {: #limits }

**沒有上限的路徑會在最大深度處停止。** 沒有上限的模式（`[*]`、`[*2..]` 或沒有上限的 `shortestPath`）預設最多走 1,000 個關係。沒有路徑會兩次使用同一個關係，因此在大多數數據上，走訪遠在此之前就結束了。到達最大值而仍可繼續的走訪會失敗，訊息為 `variable-length path exceeded the maximum depth 1000`；你絕不會得到被悄悄截斷的答案。知道數據有多深時，請寫上上限，例如 `[*..10]`。

營運方用 `server.limits.graph_depth_limit` 或環境變數 `PROVISA_GRAPH_DEPTH_LIMIT` 設定最大值。它在下一個查詢生效，SPARQL 屬性路徑也使用同一個值。

```yaml
server:
  limits:
    graph_depth_limit: 200
```

**最短路徑是你的數據中最短的路徑。** 對每一對端點，`shortestPath` 給出一條關係數目最少的路徑，`allShortestPaths` 給出該長度的每一條路徑。下限（`[*2..5]`）或對路徑的 `WHERE`（`length(p) >= 2`）會先得到滿足，答案是滿足它的最短路徑。在兩個標籤之間，會搜尋模型中跳數限制以內的每條路線，因此兩對端點可以由不同的關係類型連接。同一對節點之間的兩個關係是兩條路徑：`allShortestPaths` 為每個關係傳回一行。

**最短路徑搜尋有規模限制。** 一條陳述式最多包含 180 次讀取，兩個標籤之間需要更多讀取的搜尋只會走到這些讀取所能到達的跳數。如果仍可能存在更長的路徑，查詢會以 `variable-length path exceeded the maximum depth N` 失敗，其中 N 是已搜尋的跳數。無法回報這一點的查詢，例如帶有 `ORDER BY` 的查詢或 `CALL { }` 內的搜尋，會在執行前被拒絕。請寫出跳數限制（`[*..4]`）或指明關係類型，以縮小搜尋範圍。

**兩個標籤之間的最短路徑需要未遮罩的鍵。** 搜尋按節點的主索引鍵把每一跳與下一跳聯結起來。如果某個角色讀到的其中一個鍵是經遮罩的，會以 `V005` 被拒絕，除非模型在兩個標籤之間只有一條路線，並且它給每一對端點最多一條路徑。

**`shortestPath` 要寫在 `MATCH` 中。** 請寫 `MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person)) RETURN length(p)`。不能在 `RETURN` 或 `WHERE` 中呼叫它。

**外部索引鍵關係沒有屬性。** 在這樣的關係上，`r.since` 為 null。如果連結本身有內容要表達，請註冊聯結資料表。它的其他欄位會成為該關係的屬性，對其中一個欄位使用 `WHERE` 可以縮小所跟隨的關係範圍。

**標籤和類型不能由計算得出。** 像 `(n:$label)` 這樣的模式會被拒絕；請在查詢中寫出標籤。
