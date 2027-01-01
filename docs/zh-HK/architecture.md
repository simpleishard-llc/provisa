# Provisa 架構 {: #provisa-architecture }

## 概覽 {: #overview }

Provisa 是一個數據控制平面：一個編譯器及執行環境，將您已有的數據來源、引擎和工具變成一個受管治、供應商中立的數據編織（data fabric），可部署於本地、雲端，或在同一模型下橫跨兩者。聯邦、指標、本體與管治出自單一模型，適用於小型團隊與大型企業。它為異質數據來源提供統一的 API，並具備治理、安全性及效能優化。用戶端可透過 SQL、GraphQL 或 Cypher 查詢；三者套用完全相同的治理規則。

模型是唯一加入語義的地方。要擴充模型，就在數據虛擬化層註冊新的數據來源或彙總。這保持了清晰的分隔：平台之外的任何東西都無法加入語義，亦正因如此才能實現真正的數據治理。由編譯器強制執行：無論使用哪種查詢語言，已批准的關係目錄都是唯一依據。

同一個平台同時承擔營運型及分析型讀取。只涉及一個數據來源的查詢會經由其原生驅動程式直達該數據來源，通常 100 毫秒內傳回；跨數據來源連接的查詢則在您為分析規模選定的聯邦引擎中執行。

```text
Config YAML → PG Metadata → Federation Catalogs
                               ↓
         Federation engine metadata → Schema Generator → SDL / SQL catalog / Cypher labels / gRPC proto (per role)
                                     ↓
                     Query → Parser → SQL Compiler → Transpiler
                                     ↓
                             Router (Smart Dispatch)
                         /           |            \
                    Federation  Direct PG      Direct MySQL/etc.
                         \           |            /
                              Executor Pool
                                     ↓
                         ┌───── Inline ─────┐     ┌──── Redirect ────┐
                         │  JSON (HTTP)     │     │  CTAS → S3       │
                         │  Arrow (Flight)  │     │  (Parquet, ORC)  │
                         │  Protobuf (gRPC) │     │  Provisa → S3    │
                         └─────────────────-┘     │  (JSON, CSV, …)  │
                                                  └─────────────────-┘
```

## 查詢介面 {: #query-interfaces }

每個介面都是獨立的傳輸方式，四者套用同一條安全管道（RLS、遮罩、抽樣、角色檢查）。用戶端從不直接與聯邦引擎通訊。查詢語言（SQL、GraphQL 或 Cypher）與傳輸方式無關，多種語言可以經由同一種傳輸到達。

| 連接埠 | 傳輸方式 | 所接受的查詢語言 | 使用情境 |
| ------ | ----------- | -------------------------- | ---------- |
| 8001 | HTTP | GraphQL、SQL、Cypher | 網頁用戶端、BI 工具、curl、REST 消費端 |
| 8815 | Arrow Flight (gRPC) | SQL（經由 Arrow Flight SQL） | 數據工具（Pandas、DuckDB、Spark、ADBC） |
| 50051 | Protobuf gRPC | 依角色產生的 proto RPC | 具型別合約的服務對服務通訊 |
| 可設定¹ | PostgreSQL 線路協定 (pgwire) | SQL | psql、DBeaver、SQLAlchemy，任何相容 PG 的用戶端 |

¹ 設定 `PROVISA_PGWIRE_PORT`（例如 5433）。未設定或為 `0` 時停用。

### HTTP（連接埠 8001） {: #http-port-8001 }

同一連接埠下有多個端點，以路徑區分：

| 路徑 | 語言 | 備註 |
| ------ | ---------- | ------- |
| `POST /data/graphql` | GraphQL | 讀取及 mutation；透過 `extensions.persistedQuery` 接受 APQ 雜湊值 |
| `POST /data/sql` | SQL | 唯讀；沒有能力閘控——由物件可視性 + RLS + 遮罩治理 |
| `POST /data/query` | Cypher | 唯讀；標準角色 |
| `POST /query/nl` | 自然語言 | 依來源類型轉譯為 SQL/GraphQL/Cypher |
| `GET /data/subscribe/{table}` | GraphQL | SSE 訂閱串流 |
| `POST /db/{database}/query/v2` | Cypher（Neo4j 相容） | Neo4j HTTP API 相容墊片 |
| `POST /admin/graphql` | GraphQL | 管理 API（需要 superuser/admin 角色） |

所有路徑預設傳回 JSON。透過內容協商 (content negotiation) 支援 `Accept: text/csv`、`application/vnd.apache.parquet`、`application/vnd.apache.arrow.stream` 及 `application/octet-stream`（原始二進位）。超出所設定大小門檻的結果，會自動被重新導向至一個已簽署的 S3 網址。

### Arrow Flight（連接埠 8815） {: #arrow-flight-port-8815 }

以 gRPC 進行原生 Arrow 欄式傳輸。用戶端送出一張 JSON ticket：

```json
{"query": "SELECT name, email FROM customers", "role": "analyst"}
```

並以延遲串流方式收到 Arrow RecordBatches。當 Zaychik Flight SQL 代理伺服器可用時，數據會以 Arrow record batches 串流方式端對端流動：

```text
Client ←(Arrow batches)← Provisa Flight Server ←(Arrow batches)← Zaychik ←(JDBC)← Federation Engine
```

完整結果從不保存在 Provisa 的記憶體中：批次一到就轉發出去。這令 Arrow Flight 成為一條沒有上限的路徑，適合任意大小的結果。

### Protobuf gRPC（連接埠 50051） {: #protobuf-grpc-port-50051 }

依角色自動由數據結構描述產生 `.proto`。串流式查詢（每列一則訊息）、單向 (unary) mutation。已啟用伺服器反射 (server reflection)。角色透過 `x-provisa-role` metadata 鍵傳遞。 反射向每個呼叫方描述其自身角色的服務。

### PostgreSQL 線路協定 / pgwire（可設定連接埠） {: #postgresql-wire-protocol-pgwire-configurable-port }

使用 `buenavista` 程式庫，實作 PostgreSQL 前端/後端線路協定。任何相容 PostgreSQL 的用戶端（`psql`、DBeaver、搭配 `psycopg2` 的 SQLAlchemy、JDBC）都可以在不做任何修改的情況下連線。僅接受 SQL。完整的治理管線（RLS、遮罩、網域權限）同樣適用於 pgwire 連線。將 `PROVISA_PGWIRE_PORT` 設定為非零連接埠即可啟用。

## 請求管線 {: #request-pipeline }

系統接受三種查詢語言，三者在各自完成剖析及編譯後匯合到治理階段。三者都可以寫入：GraphQL 變更、SQL 的 `INSERT`、`UPDATE`、`DELETE`、`MERGE` 及 `TRUNCATE`，以及 Cypher 的 `CREATE`、`SET` 及 `DELETE`，都會轉換為 SQL 並經過同一個寫入准入。查詢本身沒有能力關卡。任何已驗證身分都可以用任何語言查詢，數據僅由物件可見性、RLS 及遮罩來治理。

| 介面 | 讀取 | 寫入 | 查詢閘控 |
| --- | --- | --- | --- |
| GraphQL（`/data/graphql`） | 是 | 是（mutation） | 無——僅有數據層治理 |
| SQL（`/data/sql`） | 是 | 否 | 無——僅有數據層治理 |
| Cypher（`/data/query`） | 是 | 否 | 無——僅有數據層治理 |

```mermaid
flowchart TD
    A[GraphQL Request] --> B[Auth / Role Resolution]
    A2[SQL Request] --> B
    A3[Cypher Request] --> B
    B --> E[APQ Hash Check]
    E --> F[Parse & Validate]
    F --> G[Extract Directives / Hints]
    G --> H{Cache Hit?}
    H -- yes --> R
    H -- no --> I{Input Type}
    I -- GraphQL --> I1[Compile → Semantic SQL]
    I -- SQL --> I2[Parse & Validate SQL\nApply Namespace / Source Binding]
    I -- Cypher --> I3[Translate Cypher → SQL\nResolve Node / Rel Mappings]
    I1 --> J[Governance: RLS + Masking + Visibility + Sampling]
    I2 --> J
    I3 --> J
    J --> K[MV Rewrite]
    K --> L{Route}
    L -- Direct --> M[Transpile → Source Dialect\nExecute via Driver]
    L -- Federation --> N[Transpile → Federation SQL\nInject Session Hints\nExecute via Federation Engine / Flight]
    L -- Materialize --> O[Fetch from REST / GraphQL / gRPC\nMaterialize → S3 Parquet\nPost-filter via Federation Engine]
    L -- Mutation --> P[RLS Injection\nTranspile → Source Dialect\nExecute via Driver\nInvalidate Cache + MV\nEmit Change Event]
    M --> Q{Redirect?}
    N --> Q
    O --> Q
    Q -- yes --> S[Upload to S3\nReturn Signed URL]
    Q -- no --> R[Serialize: JSON / CSV / Parquet / Arrow]
    R --> T[Store in Cache]
    T --> U[Return to Client]
    P --> U
```

**路由決策：**

| 路由 | 適用情況 |
| --- | --- |
| **快取 (Cache)** | 結果快取命中——最先被評估，在不執行任何查詢的情況下傳回已儲存的結果 |
| **廉價計數 (Cheap-count)** | 對一個未具體化來源的 `count(*)` 形狀查詢，且該來源可提供精確的原生計數——路由至原生計數呼叫，而非以具體化方式計數 |
| **直接 (Direct)** | 單一來源 + 具備原生驅動程式 + 具備聯邦連接器 |
| **聯邦 (Federation)** | 多來源聯邦，或該來源具備連接器但沒有驅動程式 |
| **具體化 (Materialize)** | 該來源沒有聯邦連接器——先擷取並快取至 S3/PG |
| **Mutation** | 寫入：當數據來源有自己的驅動程式時由其執行；否則由引擎經由寫入該數據來源的連接器執行 |

路由所消費的是治理後優化階段的輸出。治理階段可能會 ADD（新增）來源（RLS 子查詢判斷式）；優化階段可能會將其 REMOVE（移除）（熱資料表的 VALUES-CTE 內嵌、API 快取重寫、union 分支剪枝）。因此，一個經過內嵌後收合為單一現用來源的聯邦查詢，會被重新路由為直接查詢。

### 多根查詢 (Multi-Root Queries) {: #multi-root-queries }

具有多個根欄位的 GraphQL 查詢（例如 `{ orders { id } customers { name } }`）會被編譯為個別的 SQL 查詢，並各自獨立執行。SQL 及 Cypher 請求依定義為單根 (single-root)。多個結果會被合併為單一回應：

- 低於重新導向門檻的欄位會直接內嵌於 `data` 中傳回
- 超過門檻的欄位會被重新導向，並在 `redirects` 中提供逐欄位的項目
- 二進位格式（Parquet、Arrow）僅支援單根查詢

## 查詢管道 {: #query-pipeline }

每次讀取都要經過五個階段。GraphQL、Cypher、SPARQL、gRPC 和 SQL 是入口，而非階段——每種語言都會在管線開始前編譯或轉換為語意 SQL。

```mermaid
flowchart TD
    REST[REST and JSON:API] --> GQL[GraphQL]
    GQL --> SEM[Semantic SQL]
    GRPC[gRPC] --> GQL
    CY[Cypher] --> GP[Graph pattern form]
    SP[SPARQL] --> GP
    GP --> SEM
    SQL[SQL] --> SEM
    SEM --> GOV[Governed SQL]
    GOV --> OPT[Optimized SQL]
    OPT --> ROUTE{Plan and route}
    ROUTE -- "one source, direct driver" --> DIRECT[Native SQL in the source's dialect]
    ROUTE -- "otherwise" --> ENGINE[Native SQL in the engine's dialect]
```

### 前端 {: #front-ends }

前端解析一種語言，並以模型的術語說明它讀取的內容。GraphQL 直接編譯為語義 SQL。OpenAPI 文件描述的 REST 端點、JSON:API 端點和 gRPC，會根據每個請求建構一條 GraphQL 查詢，再以同樣方式編譯。唯一的例外是 JSON:API 的 `page[total]`，即總資料列數，它由 JSON:API 傳輸層自行組成。Cypher 和 SPARQL 被解析為兩種圖語言共用的同一種圖模式形式，再由這種形式編譯為語義 SQL。你針對模型的資料表編寫的 SQL 本身就是語義 SQL，因此它從下一個階段進入。沒有任何前端決定誰可以讀取甚麼。

### 語義 SQL {: #semantic-sql }

語義 SQL 讀取的是模型。它的資料表帶有網域限定（`sales.orders`），它的欄位是模型發佈的欄位，它的連接是已宣告的關係。它不涉及數據存放在哪裏。

巢狀讀取會編譯為一條規範的 CTE 管道，對每個引擎都相同，並且只依據已宣告的關係建構。根 CTE 帶着篩選、排序、限制和偏移讀取根資料表。每個一對多層級都是一個獨立的 CTE。它按關係的鍵把自己的資料表與父層 CTE 連接，用 `ROW_NUMBER() OVER (PARTITION BY ...)` 取每個父層的前幾行，並按父層彙總成一個 JSON 清單。最後的 `SELECT` 讀取根 CTE，並按父鍵對每個層級做左連接。提出相同問題的 GraphQL、Cypher 和 SPARQL 讀取會編譯為同一條陳述式。

Cypher 轉換器為每個 `WITH` 階段寫一個 CTE；將這些形式與標準管線對齊是後續工作。在完成之前，等效的 Cypher 和 GraphQL 讀取並不總能編譯為相同的語意 SQL。GraphQL 編譯器將帶參數的巢狀欄位寫成每父層一次的 `LEFT JOIN LATERAL` 聯結。兩種當前形式均出現在下面的範例中。

### 受治理的 SQL {: #governed-sql }

治理一次過作用於整條語義陳述式。其中每個 `SELECT` 都會套用讀取角色的可見性規則、列級安全和遮罩，因此每個巢狀層級都在自己的深度上被篩選。條件為子查詢的列級規則會讀取另一張資料表，所以治理可能為陳述式增加數據來源。

### 優化後的 SQL {: #optimized-sql }

優化階段以在每個引擎上都成立的方式改寫受治理的陳述式。它在具體化檢視表能回答部分陳述式的地方重新代入具體化檢視表，把細小而經常讀取的資料表內嵌為 `VALUES`，並去掉陳述式無法到達的 API 快取分支和 union 分支。這裏沒有任何部分知道將由哪個引擎執行陳述式。這些改寫可能去掉數據來源。一次聯邦讀取如果其餘數據來源都被內嵌，就只剩下一個即時數據來源。

### 規劃與路由 {: #plan-and-route }

聯邦引擎是預設選項，路由讀取優化後的數據來源。只有當陳述式按順序通過全部六個關卡時，才會直接在其數據來源上執行。第一個未通過的關卡說明原因。

| 關卡 | 檢查內容 |
|---|---|
| `one_source` | 優化後讀取單一數據來源，或讀取共享同一實體資料庫的數據來源 |
| `dialect_supports` | 該數據來源的方言支援陳述式中的每一種結構 |
| `access_path` | 數據來源存在直連驅動程式、API 呼叫方或代碼函數 |
| `colocated_login` | 被計為同一資料庫的數據來源共享相同的登入憑證 |
| `not_forced` | 未應用任何算子下限、虛構欄位或要求引擎執行的條件 |
| `trusted_to_answer` | 非 SQL 數據來源能夠在不進行進程內額外篩選的情況下傳回完整數據集 |

快取、副本和管理員（steward）的情況見[請求管線](#request-pipeline)。

### 原生 SQL {: #native-sql }

原生階段把路由後的陳述式寫成方言：直連讀取用數據來源的方言，聯邦讀取用引擎的方言。它選擇 JSON 彙總函數和物件函數的寫法，為沒有資料列的父層寫出空清單，在方言不支援 `DISTINCT ON` 時把它改寫為 `ROW_NUMBER()`，並選擇引擎特有的形式，例如每個父層一次的 `LATERAL` 連接或 CTE 具體化提示。

### 完整範例 {: #a-worked-example }

這條 GraphQL 讀取請求一個客戶及其金額最大的三張訂單：

```graphql
{
  customers(where: { name: { eq: "Acme" } }) {
    id
    name
    orders(order_by: { amount: desc }, limit: 3) {
      id
      amount
    }
  }
}
```

在規範形式下，它編譯為以下語義 SQL：

```sql
WITH customers AS (
  SELECT c.id, c.name
  FROM sales.customers AS c
  WHERE c.name = 'Acme'
),
customers_orders AS (
  SELECT ranked.customer_id,
         JSON_AGG(JSON_OBJECT('id', ranked.id, 'amount', ranked.amount)
                  ORDER BY ranked.amount DESC, ranked.id) AS orders
  FROM (
    SELECT o.customer_id, o.id, o.amount,
           ROW_NUMBER() OVER (PARTITION BY o.customer_id
                              ORDER BY o.amount DESC, o.id) AS rn
    FROM sales.orders AS o
    JOIN customers AS p ON o.customer_id = p.id
  ) AS ranked
  WHERE ranked.rn <= 3
  GROUP BY ranked.customer_id
)
SELECT customers.id, customers.name, customers_orders.orders
FROM customers
LEFT JOIN customers_orders ON customers_orders.customer_id = customers.id
```

訂單的 id 用來打破排名中的並列，因此金額相同的兩張訂單總是以相同的次序傳回。沒有訂單的客戶在 `customers_orders` 中沒有資料列；原生階段會為它寫出空清單。

同樣的讀取以 Cypher 編寫，先配對客戶，再在子查詢中讀取最大的三張訂單：

```cypher
MATCH (a:Customers)
WHERE a.name = 'Acme'
CALL {
  WITH a
  OPTIONAL MATCH (a)-[:HAS_ORDERS]->(b:Orders)
  RETURN b.id AS id, b.amount AS amount
  ORDER BY b.amount DESC
  LIMIT 3
}
RETURN a.id, a.name, id AS orders__id, amount AS orders__amount
```

在規範形式下，這條 Cypher 讀取和 GraphQL 讀取會編譯為上面的陳述式。「作為查詢開啟」正是依賴這一點：一條 GraphQL 讀取交給 Cypher 頁面後，傳回相同的結果。

目前，GraphQL 編譯器會把巢狀層級寫成每個父層一次的 lateral 連接：

```sql
SELECT "t0"."id", "t0"."name", "t1"."id" AS "orders__id", "t1"."amount" AS "orders__amount"
FROM (SELECT * FROM "sales"."customers" "t0" WHERE "t0"."name" = $2 LIMIT 100) "t0"
LEFT JOIN LATERAL (
  SELECT * FROM "sales"."orders" WHERE "customer_id" = "t0"."id" ORDER BY "amount" DESC LIMIT $1
) "t1" ON TRUE
```

你可以在 GraphQL 頁面的 Provisa 面板中查看任何 GraphQL 讀取的語義 SQL。

## 聯邦執行路徑 {: #federation-execution-paths }

| 路徑 | 傳輸方式 | 途徑 | 使用時機 |
| ------ | ----------- | ----- | ----------- |
| REST | 聯邦引擎用戶端（HTTP :8080） | 直接語句 | 目錄佈建與寫入 |
| Flight SQL | `adbc-driver-flightsql`（gRPC :8480） | Zaychik 代理伺服器 → Trino 用戶端協定 | 每一次讀取 |
| CTAS | 聯邦引擎用戶端（HTTP :8080） | 直接寫入，Iceberg 至 S3 | Parquet/ORC 重新導向 |

### Zaychik Arrow Flight SQL 代理伺服器 {: #zaychik-arrow-flight-sql-proxy }

聯邦引擎並非原生支援 Arrow Flight SQL 協定。[Zaychik](https://github.com/Raiffeisen-DGTL/zaychik-trino-proxy) 是一個 Java 代理伺服器，實作了 Arrow Flight SQL gRPC 介面。Provisa 的映像對它加了修補，令它透過 Trino 的用戶端協定執行每條語句，並以 Arrow record batches 的形式將結果串流回傳。

```text
ADBC client → gRPC :8480 → Zaychik → Trino client protocol :8080 → Federation Engine → JSON pages → Arrow batches → client
```

Trino 只以 JSON 傳回結果，分頁或以 spool 方式。Zaychik 在 Java 中把它們一次性轉換為 Arrow，所以沒有任何 Python 接觸資料行；該解碼是 Trino 讀取剩餘的成本。Provisa 中每一次 Trino 讀取，無論是資料行還是 Arrow，都經過這條路徑。

Provisa 的 Flight 伺服器（連接埠 8815）以 ADBC 用戶端的身分連接至 Zaychik，因此 Arrow 端對端串流，結果從不具體化。

### Iceberg 結果目錄 {: #iceberg-results-catalog }

CTAS 重新導向使用一個 Iceberg 連接器（`results` 目錄），其後端為現有 PostgreSQL 實例上的一個 JDBC 目錄。Iceberg 透過原生 S3 檔案系統（`fs.native-s3.enabled=true`），將 Parquet/ORC 檔案直接寫入 MinIO/S3。

## 聯邦引擎 {: #federation-engines }

Provisa 在啟動時根據 `PROVISA_ENGINE` 環境變數、管理介面中儲存的設定或預設值選擇聯邦引擎。如果甚麼都沒設定，預設是 DuckDB，完全在程序內執行，毋須外部服務。選擇方式見[設定](configuration.md#federation-engine)。

每一個引擎都是 `provisa/federation/engine.py` 中定義的一個 `FederationEngine` 實例。該實例擁有一組連接器集合，決定該引擎可以即時讀取（ATTACH）哪些來源類型，以及哪些必須先落地至該引擎的具體化儲存區。

### 驅動程式類別 {: #driver-classes }

| 類別 | 意義 | 範例 |
| ------- | --------- | --------- |
| `BROAD` | 透過原生連接器觸及多種外部來源類型 | Trino |
| `PARTIAL` | 觸及一個子集（關聯式、檔案、雲端物件/數據湖），並落地其餘一切 | DuckDB、PostgreSQL、ClickHouse、Databricks、Snowflake、BigQuery、Fabric、Synapse |
| `SELF_ONLY` | 僅觸及自身的儲存區；其他每一種來源皆需落地 | SQLAlchemy |

### 可用引擎 {: #available-engines }

| 引擎鍵值 | 方言 | MPP | 外部連結機制 | 身分驗證 |
| ----------- | --------- | ----- | ------------------------ | ------ |
| `trino` / `trino-byo` | Trino SQL | 是 | Trino 目錄（廣泛的連接器集合） | JDBC 憑證 |
| `pg` | PostgreSQL | 否 | FDW / pg_duckdb | PostgreSQL 憑證 |
| `duckdb` | DuckDB | 否 | 擴充功能原生 ATTACH | 無（行程內） |
| `clickhouse` / `clickhouse-server` | ClickHouse | 是（分片） | S3 / IcebergS3 / DeltaLake 資料表引擎 | ClickHouse 憑證 |
| `snowflake` | Snowflake | 是 | 外部 stage + 外部資料表 | `PROVISA_ENGINE_URL` |
| `databricks` | Databricks SQL | 是 | 經由 REST 的 Unity Catalog 外部資料表 | Bearer token（`federation_hints` 中的 `http_path`） |
| `bigquery` | BigQuery | 是（Dremel） | BigQuery 外部 / BigLake 資料表 | `GOOGLE_APPLICATION_CREDENTIALS` 服務帳戶金鑰 |
| `fabric` | T-SQL | 是 | OneLake shortcut → OPENROWSET | Azure AD（`az login` / 受管理身分） |
| `synapse` | T-SQL | 是 | ADLS OPENROWSET / 外部資料表 | Azure AD |
| `sqlalchemy` | 任何 SQLAlchemy 方言 | 否 | 無（僅限落地） | 依方言而定的憑證 |

### 零設定預設值：DuckDB {: #zero-config-default-duckdb }

當 `PROVISA_ENGINE` 未設定時，Provisa 使用完全內嵌、行程內執行的 DuckDB 引擎。DuckDB 的具體化儲存區是位於 `$PROVISA_DATA_DIR/materialize.duckdb` 的一個內嵌 DuckDB 檔案（預設為 `~/.provisa/materialize.duckdb`）。不需要任何外部資料庫或服務。

DuckDB 每個檔案只容許一個寫入者，所以 `store_connection.py` 經引擎自身的連線寫入內嵌儲存，從不另開一個獨立連線。這是引擎及具體化儲存按設計共用檔案控制代碼的唯一情況。

### Arrow 原生讀取傳輸 {: #arrow-native-read-transport }

ClickHouse、DuckDB、Snowflake、Databricks、BigQuery、Fabric 及 Synapse 全部宣告支援 `EngineCapability.ARROW` 及 `EngineCapability.ARROW_STREAM`。針對這些引擎的查詢會直接傳回 Arrow RecordBatches；完全繞過資料列序列化路徑。Flight 伺服器會將這些批次串流給用戶端，而不會在 Provisa 的行程記憶體中具體化完整結果。對 Trino 而言，Arrow 串流依賴 Zaychik 代理伺服器；對數據倉庫引擎而言，則由該引擎自身原生的 Arrow API（Databricks 的 Cloud Fetch、BigQuery 的 Storage Read API、DuckDB 及 Snowflake 的 `fetch_arrow_table`）餵送 Flight 串流。

### 外部數據連結（ATTACH） {: #external-data-links-attach }

每一個數據倉庫引擎皆可就地掃描雲端物件/數據湖數據，而不落地任何複本。位於 S3、GCS 或 OneLake 上的 Parquet、CSV、Iceberg 及 Delta Lake 檔案，可直接以原生資料表的方式附加至引擎。ATTACH（就地掃描）或 LAND（複製進儲存區）這項策略，是由連接器所宣告的 `Mechanism` 決定；規劃器 (planner) 中不存在任何依引擎而異的分支邏輯。`Mechanism.ATTACH_R` 連接器觸發零複製掃描；`Mechanism.DIRECT` 或缺席的連接器則觸發落地。

Attach 會在附加時自動佈建所有先決條件：

| 引擎 | 物件/數據湖格式 | 機制 | 自動佈建 |
| -------- | ------------------- | ---------- | ---------------------------------- |
| Databricks | parquet、csv、iceberg、delta_lake | UC 外部資料表（`ATTACH_R`） | REST 安裝 Unity Catalog 儲存體憑證 + 外部位置，再執行 `CREATE TABLE … USING <format> LOCATION …`——已於 Cloudflare R2 上實際驗證 |
| BigQuery | parquet、csv、json、iceberg、delta_lake | BigQuery 外部 / BigLake 資料表（`ATTACH_R`） | `CREATE OR REPLACE EXTERNAL TABLE … OPTIONS(format=…, uris=[…])`——已實際驗證 |
| ClickHouse | csv、parquet、iceberg、delta_lake | S3 / IcebergS3 / DeltaLake 資料表引擎（`ATTACH_R`） | 於附加時執行驗證探測——已於 Cloudflare R2 上實際驗證 |
| Fabric | parquet、csv、iceberg、delta_lake | OneLake shortcut → OPENROWSET（`ATTACH_R`） | REST 建立一個 `AmazonS3Compatible` 連線 + lakehouse + shortcut；傳回 OneLake 的 `BULK` 路徑——已實際驗證透過 Fabric 讀取 R2 |
| Snowflake | parquet、csv、json、iceberg、delta_lake | 外部 stage + 外部資料表（`ATTACH_R`） | `CREATE STAGE … URL=… CREDENTIALS=…`，再執行 `CREATE OR REPLACE EXTERNAL TABLE … LOCATION=@stage FILE_FORMAT=(TYPE=…)`——已實作；尚未實測（無可用帳戶） |

雲端儲存體的憑證放在該來源的 `federation_hints` 中傳遞（見[來源](sources.md#warehouses-as-named-sources)）。任何無法 ATTACH 的來源類型，會先落地至該引擎的具體化儲存區。

### 欄式具體化寫入 {: #columnar-materialization-writes }

`provisa/core/database.py` 中的 `Connection.bulk_copy`，會依儲存區方言選擇最快的批量匯入路徑：PostgreSQL 儲存區使用二進位 `COPY`（asyncpg 的 `copy_records_to_table`），其餘所有關聯式儲存區則使用單一個 `executemany` 預備陳述式。DuckDB 內嵌儲存區則透過 `store_connection.py` 中的 `land_duckdb_native` 落地：整批僅呼叫一次 `executemany`。

## 大型結果重新導向 {: #large-result-redirect }

超出資料列門檻的結果，會被重新導向至相容 S3 的儲存體（MinIO），而不是直接內嵌傳回。

透過 HTTP 的 GraphQL JSON 答案是例外。它無論大小都在回應中串流傳送，只有請求要求時才會重新導向。行到達時，Provisa 把每個根欄位的清單寫入 Redis，然後從那裡串流傳送回應本文。參見[為大型 GraphQL 答案規劃 Redis 大小](configuration.md#size-redis-for-large-graphql-answers)。

### 重新導向模式 {: #redirect-modes }

| 模式 | 運作方式 | 數據是否經手 Provisa？ |
| ------ | ------------- | ---------------------- |
| **CTAS**（Parquet、ORC） | 聯邦引擎透過 `CREATE TABLE AS SELECT` 直接寫入 S3 | 否 |
| **Provisa 上傳**（JSON、NDJSON、CSV、Arrow IPC） | Provisa 序列化並透過 boto3 上傳 | 是 |

對於 CTAS 原生支援的格式，Provisa 完全不經手數據：聯邦引擎直接把檔案寫入 MinIO/S3。這是大型分析匯出的首選路徑。

### 沒有物件儲存 {: #with-no-object-store }

設定了物件儲存（端點，或 AWS S3 的憑證）且引擎能自行寫出所要求的格式時，結果會進入物件儲存。否則結果會寫入組織目錄下的檔案 `<data directory>/orgs/<org>/results/`。 已設定、引擎會寫入但無法連上的儲存會令請求失敗並指出該儲存。結果不會改為寫入目錄。

| 引擎 | 自行寫出檔案 | 格式 |
| ------ | ---------------------- | ------- |
| DuckDB | `COPY (query) TO '<file>'` | parquet, csv, json, ndjson |
| PostgreSQL | `COPY (query) TO STDOUT`，串流至 Provisa 主機上的檔案 | csv |
| 任何其他格式或引擎 | 由 Provisa 根據資料列寫出 | parquet, orc, csv, arrow, json, ndjson |

該控點具有與物件儲存控點相同的鍵，其中 `"sink": "local"`，`redirect_url` 為 `/data/redirect-file/<name>`，即回應伺服器上的一個路徑。 只有要求該結果的使用者才能取得它。每次取得都會把請求本身的身份與檔案旁記錄的擁有者比較，對其他任何人回應 403，對沒有身份的請求回應 401。

超過 `redirect.ttl` 的檔案會以 404 回應並被刪除。計時器會在到期時刪除它，與物件儲存的結果被刪除的方式相同。每個新結果也會清理組織的結果目錄，從而移除計時器因重新啟動而終止的檔案。

### 重新導向標頭 (Headers) {: #redirect-headers }

| 標頭 | 效果 |
| -------- | -------- |
| `X-Provisa-Redirect-Format: <mime>` | 以此格式重新導向（除非設有門檻，否則隱含強制導向） |
| `X-Provisa-Redirect-Threshold: N` | 結果超過 N 行時重新導向，否則直接回答；N 不能超過營運方的門檻 |
| `X-Provisa-Redirect: true` | 無論大小都強制重新導向，除非另行指明，否則使用預設格式 |

這些標頭實現由用戶端控制的重新導向。它們適用於 `/data/graphql`、`/data/sql`、`/data/rest`、`/data/jsonapi` 和 `/data/cypher`。格式標頭和門檻標頭不需要其他標頭。gRPC 以呼叫中繼資料的形式接受相同的名稱，Bolt 以交易中繼資料的形式接受 `provisa_redirect`、`provisa_redirect_format` 和 `provisa_redirect_threshold`。在 GraphQL 中，操作上的 `@redirect(format:, threshold:)` 與這些標頭的作用相同。

**回應：**

```json
{
  "data": {"orders": null},
  "redirect": {
    "redirect_url": "https://minio:9000/provisa-results/results/abc.parquet?...",
    "row_count": 50000,
    "expires_in": 3600,
    "content_type": "application/vnd.apache.parquet"
  }
}
```

### 伺服器設定 {: #server-configuration }

| 環境變數 | 預設值 | 用途 |
| --------- | --------- | --------- |
| `PROVISA_REDIRECT_ENABLED` | `false` | 啟用伺服器端門檻式重新導向 |
| `PROVISA_REDIRECT_THRESHOLD` | `100000` | 預設資料列數門檻 |
| `PROVISA_REDIRECT_FORMAT` | `parquet` | 預設重新導向格式 |
| `PROVISA_REDIRECT_BUCKET` | `provisa-results` | S3 儲存桶名稱 |
| `PROVISA_REDIRECT_ENDPOINT` | | 相容 S3 的端點網址 |
| `PROVISA_REDIRECT_TTL` | `3600` | 預先簽署網址的 TTL（秒） |

## 路由決策樹 {: #routing-decision-tree }

```text
Multi-source query? → Federation engine
NoSQL source (MongoDB, Cassandra)? → Federation engine
Uses path columns on non-PG source? → Federation engine
Single RDBMS with driver? → Direct (sub-100ms target)
Single RDBMS without driver? → Federation engine
Steward hint "federated"? → Federation engine (override)
Steward hint "direct"? → Direct (if possible)
Redirect to Parquet/ORC? → Federation engine (CTAS, regardless of source count)
```

## 聯邦查詢優化 {: #federation-query-optimization }

Provisa 會自動為聯邦引擎以成本為基礎的最佳化器準備統計資料，令跨數據來源查詢計劃基於數據的真實分佈，而不是寫死的預設值。

### 自動統計資料 (`ANALYZE`) {: #automatic-statistics-analyze }

於來源登記時，Provisa 會針對每一個已發佈的資料表執行 `ANALYZE catalog.schema.table`。此舉會蒐集：

- 資料列數
- 逐欄位：null 比例、相異值數量、最小/最大值、直方圖（視連接器而定）

優化器會利用這些資料，估算篩選查詢的選擇率 (selectivity)。若沒有統計資料，會回退至固定的預設值（例如相等判斷式的選擇率為 10%），這在資料傾斜或高基數的數據上會產生不良的 join 計畫。有了統計資料，估算便足夠準確，能為大多數工作負載作出正確的廣播式 (broadcast) 或分割式 (partitioned) join 決策。

**涵蓋範圍**：統計資料支援因連接器而異。PostgreSQL、MySQL、Hive、Iceberg 及 Delta Lake 完全支援 `ANALYZE`；MongoDB 及 Cassandra 部分支援或不支援。連接器不收集統計資料的目錄會被略過，失敗的 `ANALYZE` 會記入日誌並略過，所以註冊永遠不會被阻塞。

**選擇率的限制**：統計資料提供的是逐欄位估算值。對於相關聯的判斷式（`WHERE region = 'US' AND city = 'Seattle'`），優化器假設欄位彼此獨立，這可能會低估資料列數。這是所有成本導向優化器中，欄位層級統計資料共有的已知限制。

**API 來源**：PostgreSQL 中的 `api_cache_{table_name}` 資料表，會在每一次快取重新整理週期後自動被分析，因此優化器在將以 API 為後端的來源與關聯式來源 join 時，能取得目前的資料列估算值。

### 管理功能：重新整理統計資料 {: #admin-refresh-statistics }

可透過管理 API 隨選重新執行統計資料蒐集：

```graphql
mutation {
  refreshSourceStatistics(sourceId: "sales-pg") {
    tablesAnalyzed
    failures { table message }
  }
}
```

當某個來源自登記以來已收到大量新數據時，此功能十分有用。

## 具體化檢視 (Materialized Views) {: #materialized-views }

MV 預先運算昂貴查詢的結果，從而加快這些查詢。查詢無需任何修改即可使用它們。

### 作為 MV 提示的關聯 {: #relationships-as-mv-hints }

關係宣告既是治理產物，亦是聯結形態的結構化描述。這個形態（資料表、資料行、聯結類型）正是 MV 最佳化器所需要的，所以關係可以直接驅動具體化。

對於**跨數據來源的關係**，這一切在啟動時自動發生：每個設定了 `materialize: true`、且兩端落在多於一個數據來源中的關係，都會產生一個 `JoinPattern` MV（`auto-mv-<rel_id>`），毋須獨立的 MV 設定。編譯器在查詢中看到這個聯結時，重寫器會在呼叫方無感知的情況下換上預先具體化的結果。同一數據來源內的關係不會產生任何東西，因為這些 JOIN 經直接執行已經很快。

**經由關聯表的關係**會具體化整條遍歷。關聯表是第三條腿，所以該模式包含來源一跳、關聯表一跳，以及把資料列限定到某一種邊類型的判別值，關聯表自身的資料行會與目標的資料行一起落到檢視中。由於關聯表算作一條腿，如果關聯表所在的數據來源與它連接的兩個資料表不同，即使那兩個資料表同屬一個數據來源，這條邊亦算跨數據來源。重寫器把兩跳作為一條鏈來比對，第二跳必須從第一跳引入的別名出發。因此，不經過關聯表而到達同樣兩個資料表的查詢會讀取基礎資料表，為某個判別值建構的檢視亦永遠不會回答按另一個判別值篩選的遍歷。

實際的結果是：核准一項關聯的數據管家，同時也在決定該 join 是否適合作為具體化的候選對象。

### 模式 (Modes) {: #modes }

| 模式 | 設定 | 行為 |
| ------ | -------- | ---------- |
| **Join-pattern** | MV 設定中的 `join_pattern` | 將相符的 JOIN 重寫為讀取 MV 資料表 |
| **自訂 SQL** | MV 設定中的 `sql` | 任意 SELECT，可選擇性地於 SDL 中公開 |
| **自動具體化關聯** | 跨來源關聯（自動） | 自動產生一個 join-pattern MV；不需設定 |
| **數據管家具體化關聯** | 同來源關聯上的 `materialize: true` | 針對熱門同來源 join 路徑的明確選擇加入 |

### 自動具體化 {: #auto-materialization }

跨來源 JOIN 是成本最高的查詢（永遠聯邦化）。跨來源關聯會在啟動時自動產生 MV 定義：

```yaml
relationships:
  - id: orders-to-reviews
    source_table_id: orders        # sales-pg
    target_table_id: product_reviews  # reviews-mongo
    source_column: product_id
    target_column: product_id
    cardinality: one-to-many
    materialize: true              # auto-create MV
    refresh_interval: 600          # refresh every 10 minutes
```

只有跨來源關聯會產生 MV（同來源 JOIN 透過直接執行已相當快速）。MV 一開始處於 `STALE` 狀態，會由背景重新整理迴圈重新整理，之後才會被查詢優化器使用。

### 重新整理生命週期 {: #refresh-lifecycle }

```text
STALE → (refresh loop picks up) → REFRESHING → FRESH
  ↑                                                |
  └──── mutation hits source table ────────────────┘
```

重新整理迴圈每 30 秒執行一次，檢查 `get_due_for_refresh()`，並透過聯邦引擎針對 MV 目標資料表執行 `CREATE TABLE AS SELECT`（首次執行）或 `DELETE + INSERT`（後續執行）。

## 模組對照表 {: #module-map }

| 模組 | 用途 |
| -------- | --------- |
| `api/` | FastAPI 應用程式、路由器、中介軟體、生命週期管理 |
| `api/flight/` | Arrow Flight 伺服器（gRPC，連接埠 8815） |
| `api/admin/` | Strawberry GraphQL 管理 API——設定、探索、檢視 |
| `api/rest/` | 從已登記資料表自動產生的 REST 端點 |
| `api/jsonapi/` | 具分頁及錯誤處理的自動產生 JSON:API 端點 |
| `api/data/subscribe.py` | SSE 訂閱——LISTEN/NOTIFY、輪詢、Debezium CDC |
| `compiler/` | GraphQL/SQL 剖析器、語義 SQL 產生器、RLS、遮罩、抽樣、兩階段治理（`stage2.py`） |
| `cypher/` | Cypher → SQL 轉譯器、剖析器、標籤對照表、Cypher mutation 寫入轉譯器 |
| `pgwire/` | PostgreSQL 線路協定伺服器；`catalog.py` 攔截 pg_catalog/information_schema 以實現逐角色物件可視性 |
| `vector/` | 向量搜尋——模型登記冊、嵌入供應商（openai/ollama/huggingface）、`cosine_similarity()` 轉譯、副本嵌入欄上的 HNSW 索引、宣告式嵌入產生 |
| `compiler/federation.py` | Apollo Federation v2 子圖支援 |
| `transpiler/` | 方言轉譯、路由邏輯 |
| `executor/` | 聯邦式/直接執行、序列化、輸出格式 |
| `executor/drivers/` | 直接來源驅動程式（PostgreSQL、MySQL、DuckDB、Snowflake、Databricks、ClickHouse……） |
| `executor/trino_flight.py` | 聯邦引擎的 ADBC Flight SQL 用戶端 |
| `executor/ctas_write.py` | 以 CTAS 為基礎的重新導向（聯邦引擎寫入 S3） |
| `executor/redirect.py` | S3 重新導向邏輯，Provisa 端上傳 |
| `federation/engine.py` | `FederationEngine`、`DriverClass`、`_ENGINE_BUILDERS`、`ENGINE_REGISTRY`、`build_engine` |
| `federation/connector.py` | 連接器抽象——Trino、ClickHouse；`Mechanism`、`WarehouseNativeConnector` |
| `federation/connector_duckdb.py` | DuckDB 及 PostgreSQL FDW 連接器定義 |
| `federation/snowflake_connectors.py` | Snowflake 外部 stage + 外部資料表 ATTACH 連接器 |
| `federation/databricks_connectors.py` | Databricks UC 外部資料表 ATTACH 連接器 |
| `federation/bigquery_connectors.py` | BigQuery 外部 / BigLake ATTACH 連接器 |
| `federation/databricks_uc.py` | Unity Catalog 憑證 + 外部位置自動佈建 |
| `federation/databricks_backend.py` | Databricks SQL 倉庫執行後端 |
| `federation/snowflake_backend.py` | Snowflake 執行後端 |
| `federation/bigquery_backend.py` | BigQuery 執行後端（Storage Read API Arrow 傳輸） |
| `federation/mssql_warehouse_backend.py` | Fabric Warehouse + Synapse 執行後端（經 ODBC 的 T-SQL） |
| `federation/mssql_warehouse_connectors.py` | Fabric / Synapse 的 OPENROWSET ATTACH 連接器 |
| `federation/fabric_shortcuts.py` | OneLake shortcut 自動佈建（連線 → lakehouse → shortcut） |
| `federation/clickhouse_backend.py` | ClickHouse 執行後端 |
| `federation/duckdb_backend.py` | DuckDB 行程內執行後端 |
| `federation/pg_backend.py` | PostgreSQL 執行後端 |
| `federation/store_connection.py` | DuckDB 原生具體化儲存區寫入介面 |
| `registry/` | 持久化查詢登記冊、治理 |
| `security/` | 可視性、權限、欄位遮罩 |
| `cache/` | 以 Redis 為後端的查詢結果快取（熱層） |
| `mv/` | 具體化檢視登記冊、重新整理、SQL 重寫器 |
| `events/` | 數據集變更事件及觸發器派發 |
| `webhooks/` | mutation 及事件的出站 webhook 執行 |
| `scheduler/` | 以 APScheduler 為基礎的背景工作管理——觸發 webhook 及 mutation 的 cron 及間隔式觸發器，以及即時 Kafka 輸出的輪詢 |
| `apq/` | Apollo APQ 線路協定——以 Redis 為後端的查詢雜湊快取；與結果快取分開 |
| `compiler/cursor.py` | Relay 風格的游標式分頁——所有清單查詢上的 `first`/`after`/`last`/`before` 引數及 `pageInfo` 產生 |
| `compiler/aggregate_gen.py` | 自動產生具 `count`、`sum`、`avg`、`min`、`max` 子欄位及已篩選 `nodes` 存取的 `{table}_aggregate` 查詢型別 |
| `compiler/enum_detect.py` | 列舉型別自動偵測——PostgreSQL 原生列舉型別（`pg_enum`）以 GraphQL 列舉型別而非字串純量的形式公開 |
| `compiler/hints.py` | 聯邦效能提示——以 SQL 註解形式內嵌的查詢層級路由指令（`-- @provisa route=federated`），可覆寫自動路由 |
| `compiler/mutation_gen.py` | Mutation 編譯器；欄位預設集——於 insert/update 時套用的伺服器端靜態值或工作階段變數值，不會公開於 mutation 輸入型別中 |
| `auth/approval_hook.py` | ABAC 核准掛鉤——查詢執行前呼叫的可插拔外部授權；webhook、gRPC 及 unix_socket 傳輸方式；逐資料表/來源/全域範圍；可設定的回退政策 |
| `subscriptions/` | SSE 訂閱狀態及派送 |
| `discovery/` | LLM 關聯探索（Claude API） |
| `grpc/` | Proto 產生、gRPC 伺服器、反射 |
| `api_source/` | 具 PG 快取的 REST/GraphQL/gRPC API 來源 |
| `kafka/` | Kafka 主題來源、sink、Schema Registry |
| `auth/` | 可插拔身分驗證供應商、中介軟體、角色對映 |
| `core/` | 設定、模型、DB、儲存庫、機密；角色模型支援 `parents` 及用於角色繼承的 `flatten_roles()`；`standard_roles.yaml` 定義標準角色 |
| `hasura_v2/` | Hasura v2 metadata → Provisa 設定轉換器 |
| `ddn/` | Hasura DDN supergraph → Provisa 設定轉換器 |
| `mongodb/` | MongoDB 來源連接器 |
| `elasticsearch/` | Elasticsearch 來源連接器 |
| `cassandra/` | Cassandra 來源連接器 |
| `prometheus/` | Prometheus 指標來源連接器 |
| `source_adapters/` | 用於來源連線的通用轉接層 |

## 管理 API {: #admin-api }

管理用的 Strawberry GraphQL API 掛載於 `/admin/graphql`（HTTP 連接埠 8001）。它與數據 GraphQL 端點分開，且需要 superuser 或 admin 角色。

| 能力 | 說明 |
| ----------- | ------------- |
| 設定下載/上傳 | 匯出或取代完整的 Provisa YAML 設定 |
| 關聯編輯器 | 建立、更新、刪除關聯定義 |
| AI FK 探索 | 觸發由 Claude 驅動的 FK 候選分析 |
| 結構描述內省 | 瀏覽已發佈的資料表、欄位及角色 |
| 檢視管理 | 登記並管理具體化檢視定義 |

## AI 模型設定 {: #ai-models-configuration }

`GET /admin/ai-models` 及 `PUT /admin/ai-models` 為每個組織設定 LLM 管線。

這些設定**按機構生效**：每個機構的選擇疊加在部署設定之上，由下一個請求起生效，毋須重新啟動。

**逐操作模型指派。**八項操作各自具有可設定的供應商及模型字串：

| 操作 | 驅動的內容 |
| --------- | -------------- |
| `table_description` | 由 LLM 產生的資料表描述 |
| `column_description` | 由 LLM 產生的欄位描述 |
| `relationship_inference` | FK 候選探索 |
| `sql_generation` | 自然語言 → SQL 產生 |
| `table_selection` | 選擇要納入自然語言提示的資料表 |
| `mcp_chat` | 聊天助手面板的工具使用迴圈 |
| `glossary_term_finding` | 尋找術語。它沒有預設值：在選定之前，掃描會被拒絕 |
| `library_pdf_structure` | 把非結構化 PDF 或純文字文件讀入參考資料庫。沒有預設值：參見[讀取非結構化 PDF](#reading-an-unstructured-pdf) |

供應商欄位接受任何相容 `aisuite` 的供應商（`anthropic`、`openai`、`groq`、`mistral`、`cohere` 及其他），或是一個本機端點（`ollama`、`lmstudio`）。將模型字串留空，會移除該組織的覆寫設定，回復為部署層級的預設值。

**自然語言速率限制。**一個可選的、按角色套用的每期間請求數上限。超額請求會傳回帶有 `Retry-After` 的 `429`。

**向量模型登記冊。**一份嵌入模型清單（欄位：`id`、`provider`、`dimensions`，可選的 `api_key_env` 及 `base_url`、`enabled` 旗標）。全清單取代：每一項都必須具備 `id`、`provider` 及 `dimensions`，否則該次寫入會被拒絕，回傳 `400`。

**API 金鑰。** 每個供應商的 LLM API 金鑰都經 `provisa.core.org_secrets` 加密儲存（見下文）。`GET` 回應只說明每個供應商是否設定了金鑰，從不傳回金鑰值。為某個供應商傳送空字串會清除其金鑰。在單一組織的安裝上，該供應商的呼叫隨即改用部署的環境變數。在多組織的伺服器上，該供應商沒有金鑰，其呼叫會被拒絕。見 [AI 金鑰從哪裏來](secrets.md#where-an-ai-key-comes-from)。


### 讀取非結構化 PDF {: #reading-an-unstructured-pdf }

本節既適用於 PDF，也適用於純文字文件（`.txt`）。

帶有書籤、連續標題編號或標題與正文明顯不同的 PDF，僅由參考資料庫的規則讀取。純文字按同樣的規則讀取，使用它能夠帶有的線索：獨立成行的短行、全大寫、下方有一行 `=` 或 `-` 的行、位於縮排區塊之上且以冒號結尾的行，以及區塊之間的空行。沒有這些線索的文件按位置讀取，其章節是推測出來的。對於這樣的文件，組織的模型可以決定如何讀取。

向模型展示文件行的樣本和讀取規則，它給出該文件的讀取概要：

- 目錄在哪裡，或者沒有目錄；
- 索引在哪裡，或者沒有索引；
- 每個標題級別以甚麼為標記。

PDF 和純文字的分別在於概要如何定位它們：

|  | PDF | 純文字 |
|---|---|---|
| 樣本中的每一行帶有 | 所在頁、文字、樣式（字型大小、粗體、斜體、字型、大小寫）、標題編號，以及它是否獨立成行 | 行號、文字、線索、字數、是否為區塊的開頭，以及標題編號 |
| 目錄和索引的定位方式 | 按頁 | 按行 |
| 標題級別的標記方式 | 字型大小、粗體、斜體、全大寫、標題編號、字型 | 全大寫、標題編號、底線（`=` 或 `-`）、獨立成行、位於縮排區塊之上的冒號、字數上限 |

例如，PDF 的 1 級可以是粗體、14 點、全大寫，2 級是編號 1.2、粗體。純文字的 1 級可以是全大寫並以 `=` 作底線，2 級是編號 1.2。

然後規則把該概要套用到每一行。與其他任何文件一樣，目錄和索引不計入章節和片段。不適合文件的概要不會被使用，規則會自行讀取該文件。以下情況表示概要不適合：

- 標題級別指明了該格式不帶有的線索，例如純文字中的字型大小；
- 它在純文字中按頁、或在 PDF 中按行定位目錄或索引；
- 它的目錄或索引超出了文件末尾；
- 它的目錄和索引重疊；
- 它沒有指明目錄、索引和標題級別中的任何一項；
- 它把每一頁或每一行都排除在外；
- 某個標題級別具有正文的樣式，又沒有標題編號把它區分開來；
- 文件中沒有任何一行具有某個標題級別的樣式；
- 它把超過三分之一的正文行變成了標題。

概要按文件內容與文件一起保存，因此沒有變更的檔案不會再次傳送，其章節在各次掃描之間保持不變。數據管家可以在文件的詳情面板中更正概要：對 PDF 的更正給出頁和字體樣式，對純文字的更正給出行和文字線索。更正以同樣方式檢查，並取代模型的概要，直到檔案有變更。

**Admin → AI Models** 中的兩項設定會啟用它：

- 用於 `library_pdf_structure` 的模型，它沒有預設值；
- **Read the structure of unstructured PDFs and plain text with this model**（`PUT /admin/ai-models` 上的 `library.pdf_structure_by_model`），預設關閉。

只有當規則在 PDF 或純文字中找不到結構，並且兩項都已設定時，才會詢問模型。否則由規則自行讀取文件。其他每種格式都僅由規則讀取。如果指明的模型所屬供應商沒有金鑰，該文件的索引會失敗並附上原因，模型呼叫失敗時也是如此：規則不會代替它讀取。

## 逐組織加密機密 {: #per-org-encrypted-secrets }

`provisa/core/org_secrets.py` 儲存絕不能以明文形式出現在資料庫中的憑證。其中保存 AI 供應商的 API 金鑰（`{vendor}_api_key`）及 Jev 金鑰（`jev_api_key`）。

這些值用 `provisa.encryption.runtime` 中程序級的 `encryption_service` 加密，與 `api_sources.auth` 使用同一機制。

支援十二個相容 `aisuite` 的供應商：`anthropic`、`openai`、`cohere`、`groq`、`mistral`、`xai`、`deepseek`、`together`、`fireworks`、`nebius`、`sambanova` 及 `inception`。Google、AWS 及 Azure 因需要超出單純 API 金鑰以外的設定（專案 ID、IAM 角色、地區）而被排除。本機端點供應商（`ollama`、`lmstudio`）因同樣理由——沒有金鑰——而被排除。

向 `write_org_secret` 傳遞 `value=None` 會刪除該資料列。讀取某項機密的呼叫方會立即消費它（例如用以建構一個 LLM 用戶端），且不得在任何 API 回應中將其原樣回傳。

## 自動產生的 REST 及 JSON:API 端點 {: #auto-generated-rest-jsonapi-endpoints }

已登記的資料表會與 GraphQL 介面並列，公開為 REST 及 JSON:API 端點。

| 介面 | 掛載路徑 | 規格 |
| ----------- | ----------- | ------ |
| REST | `/rest/<table-id>` | 帶有查詢參數的簡單 GET/POST |
| JSON:API | `/jsonapi/<table-id>` | 符合 [jsonapi.org](https://jsonapi.org) 規範——分頁、關聯、錯誤物件 |

這些端點套用與 GraphQL 端點相同的安全管線（RLS、遮罩、角色檢查）。

## 訂閱 {: #subscriptions }

SSE 訂閱服務於 `GET /data/subscribe/{table}`。三種傳送模式：

| 模式 | 機制 | 使用時機 |
| ------ | ----------- | ----------- |
| **LISTEN/NOTIFY** | 針對某個頻道的 PostgreSQL `LISTEN` | 具有 mutation 活動的 PG 來源 |
| **輪詢 (Polling)** | 依間隔重新執行查詢 | 非 PG 來源，或 CDC 不可用時 |
| **Debezium CDC** | 來自 Debezium 連接器的 Kafka 主題 | 高頻率的變更串流 |

用戶端會收到 `text/event-stream`，每一個變更的資料列或差異對應一則 JSON 事件。

## 事件與 Webhook 系統 {: #event-webhook-system }

資料庫 mutation（INSERT/UPDATE/DELETE）可透過 `events/` 及 `webhooks/` 模組觸發出站事件。

```text
Mutation executed → EventDispatcher → match event trigger rules
                                          ↓
                               WebhookExecutor → HTTP POST to configured URL
```

事件觸發器在設定中定義，並依資料表、操作類型及選擇性的資料列篩選條件進行比對。Webhook 承載內容 (payload) 包含操作類型、變更的資料列及角色情境。

## 背景服務 {: #background-services }

在應用程式生命週期中（`api/app.py`），有四個背景迴圈啟動：

| 服務 | 間隔 | 用途 |
| --------- | ---------- | --------- |
| MV 重新整理迴圈 | 30 秒 | 輪詢 `get_due_for_refresh()`，對過期的 MV 執行 CTAS 或 DELETE+INSERT |
| 熱複製評估 | `replication.hot_interval` | 提升陳述式數目超過其門檻的資料表並要求其副本；降級跌至一半以下的資料表。在持有排程器鎖的唯一程序中執行 |
| 熱資料表重新整理 | `hot_tables.refresh_interval` | 從數據來源重新讀取記憶體中保存的每張資料表，並捨棄無法讀取的資料表。在每個工作行程中針對該行程自己的行執行 |
| API 來源輪詢器 | 逐來源間隔 | 重新擷取並重新快取遠端 REST/GraphQL/gRPC 來源 |

### 熱資料表與繁忙時複製的資料表 {: #hot-tables-and-replicated-when-busy-tables }

| 層級 | 儲存體 | 提升條件 | 存取延遲 |
| ------ | --------- | ------------------- | ---------------- |
| 熱 (Hot) | 行程內記憶體 | 資料列數 < 門檻，或為某項關聯的目標 | < 1 毫秒 |
| 繁忙時複製 | 引擎儲存中的副本 | `replicate` 為 Default 或 Hot-N，且讀取該資料表的受治理陳述式超過其門檻 | 引擎對其自身儲存的讀取 |
| 冷 (Cold) | 遠端來源 | 預設 | 50–500 毫秒 |

一張資料表最多屬於兩者之一：由熱層管理的資料表不會因繁忙而被複製。

引擎讀取的小型資料表預設從記憶體回答。引擎在行數不超過 `hot_tables.auto_threshold`（預設 1,000）的資料表上，或在同樣小的關係目標資料表上執行第一條陳述式時，例如與另一個數據來源的資料表聯結，會把整張資料表載入到為該讀取提供服務的工作行程的記憶體中。之後引擎在那裡執行的陳述式由這些行回答。直接送往其數據來源的陳述式不會載入任何內容，並從該數據來源讀取當前的行，即使該資料表正保存在記憶體中。

- **透過 Provisa 進行的寫入**在每個工作行程的下一次讀取中可見。寫入會更改為該資料表保存的標記，標記位於共用 Redis 中；部署沒有共用 Redis 或平台有多個區域時，則位於控制平面中。工作行程在從記憶體回答之前檢查該標記，標記已更改時就讀取數據來源。每條由記憶體中的資料表回答的陳述式，檢查只需與該儲存區往返一次。
- **在 Provisa 之外對數據來源所做的更改**在重新整理間隔 `hot_tables.refresh_interval` 之後可見（未設定時為具體化檢視的預設存活時間，300 秒）。
- **要對某張資料表關閉它**，請在設定檔中對該資料表設定 `hot: false`。`hot: true` 在伺服器啟動時載入該資料表，並從記憶體回答對它的每次讀取。任何資料表的保存都不會超過 `hot_tables.max_rows`（未設定時為上面的大小限制）或 `hot_tables.max_bytes`。

## Metadata 匯入（Hasura v2 / DDN） {: #metadata-import-hasura-v2-ddn }

既有的 Hasura 部署可以轉換為 Provisa 設定，不需人手改寫。

| 模組 | 輸入 | 輸出 |
| -------- | ------- | -------- |
| `hasura_v2/` | Hasura v2 `metadata.yaml` | Provisa `config.yaml` |
| `ddn/` | Hasura DDN supergraph JSON | Provisa `config.yaml` |

兩個轉換器都會對映已追蹤的資料表、關聯、權限及遠端結構描述。結果是一份可直接部署的完整 Provisa 設定。

## Apollo Federation

`compiler/federation.py` 將 Provisa 公開為一個 Apollo Federation v2 子圖。子圖 SDL 是從已發佈的結構描述自動產生，主鍵欄位上帶有 `@key` 指令，跨子圖關聯上則帶有 `@external`/`@provides` 標註。Provisa 會回應聯邦閘道 (federation gateway) 所需的 `_entities` 及 `_service` 查詢。

## 游標式分頁 {: #cursor-based-pagination }

所有清單查詢都透過 `compiler/cursor.py` 支援 Relay 風格的游標式分頁。用戶端傳遞 `first`/`after`（向前）或 `last`/`before`（向後）引數。編譯器將資料列位置編碼為一個不透明的 base64 游標，並注入相應的 `WHERE`/`LIMIT` 子句。每一個清單查詢都會傳回一個 `pageInfo` 物件：

| 欄位 | 型別 | 說明 |
| ------- | ------ | ------------- |
| `hasNextPage` | Boolean | 若此頁之後仍有更多結果，則為 true |
| `hasPreviousPage` | Boolean | 若此頁之前存在結果，則為 true |
| `startCursor` | String | 此頁第一個節點的游標 |
| `endCursor` | String | 此頁最後一個節點的游標 |

## 聚合查詢 {: #aggregate-queries }

每個已登記的資料表都會取得一個自動產生的 `{table}_aggregate` 根欄位（`compiler/aggregate_gen.py`）。聚合型別為每個數值欄位公開 `count`、`sum`、`avg`、`min`、`max`，並提供 `nodes` 供具完整欄位選擇的已篩選資料列存取（與基礎查詢相同的 RLS/遮罩）。來自任何介面（SQL 或編譯查詢）的單一資料表聚合，都可由一個預先聚合該資料表的新鮮具體化檢視回應，無需任何宣告。SQL 為單一資料表 `GROUP BY`、並含有具名 `SUM`、`COUNT`、`MIN` 和 `MAX` 的檢視，可服務那些依其分組欄位的子集分組、且只以這些欄位篩選的聚合。每個聚合都在已儲存的聚合之上重新聚合（`COUNT` 為已儲存計數之和，`AVG` 由同一欄位已儲存的總和與計數求得）；檢視無法精確回答的任何東西都留給資料表。改寫在治理之後執行，所以檢視某個分組欄位上的列篩選會被帶到檢視上，而任何其他欄位上的列篩選，或對被加總欄位的遮罩，會讓這次讀取留給資料表。

## 自動持久化查詢 (APQ) {: #automatic-persisted-queries-apq }

`apq/cache.py` 實作了 Apollo APQ 線路協定。當用戶端僅送出一個查詢雜湊值（`extensions.persistedQuery`）時，Provisa 會在 Redis 中查找它。未命中時會傳回一個 `PersistedQueryNotFound` 錯誤；用戶端隨後以完整的查詢內容重試，Provisa 會將其儲存。這與結果快取（`cache/`）是分開的。

## 繼承式角色 {: #inherited-roles }

權利與授權在執行階段以不同方式解析。

角色在 `parents` 中依序指名它所繼承的角色。在建構執行階段時，`security/inheritance.py` 依該順序對每個角色的祖先做深度優先走訪，每個只走一次，並把它們摺疊進建構過程本身對已載入數據的副本之中，因此之後每一次查找都繼續以執行角色的 id 為鍵。

**權利。** 角色持有的是它被賦予的內容，與其父角色所持內容的聯集的交集，能力、網域和區域皆然，由 `effective_rights` 處理。標準角色的能力是疊加在其祖先之上，而不是取交集。

**授權。** 欄位的 `visible_to`，以及指標、函式或 webhook 的 `visible_to`，只要有任何一項指名了該子角色，或子角色鏈中的任何祖先角色，就對該子角色成立。`expand_grants` 把子角色附加到每個指名了祖先的授權清單上。遮罩項目的解析由 `security/masking.resolve` 另行處理，它走同一條鏈。

**列篩選。** RLS 按資料表解析：子角色自己的規則（其資料表規則先於網域規則），與其父角色所解析的規則以 OR 合併。沒有規則的父角色代表每一列。寫入限制按操作以同樣方式解析：其欄位取聯集，其資料列和檢查條件以 OR 合併。

**屬性。** 屬性（速率限制、`max_rows`、工作階段值）來自角色本身，否則來自第一個設定了它的祖先，依宣告的父角色順序深度優先搜尋。

父角色必須存在，並且只能指名一次。角色不能是自己的父角色，無論是直接的還是透過循環。被其他角色繼承的角色，在其所有子角色改掛到其他父角色之前不能刪除。

標準角色定義於 `core/standard_roles.yaml`，在每次 `init_schema`（`db.assert_standard_roles`）時寫入每個模型結構描述，並被管理介面和設定載入器拒絕更改。每個角色各司一職：`viewer`、`analyst`、`data_writer`、`developer`、`modeler`、`data_product_owner`、`data_steward`、`security_admin`、`dq_steward`、`source_admin`、`member_admin`、`org_operator`、`org_admin` 和 `platform_admin`。請求以它所指名的角色行事，每個角色都檢查其在所服務環境中的指派；多個角色合成一個元角色，即其權利的聯集（`security/meta_role.py`）。因為角色和指派是各環境結構描述中的資料列，一個人在某環境中可以做甚麼只取決於該處指派了甚麼，沒有任何環境會覆寫權利。「Try it Out」訪客所持的沙盒角色是標準角色的聯集；訪客透過指名 `viewer` 或 `data_steward` 的授權讀取複製示範的欄位，沙盒繼承了這些授權。

## ABAC 核准掛鉤 {: #abac-approval-hook }

`auth/approval_hook.py` 是一個可插拔的授權掛鉤，於 RLS 及遮罩之後、查詢執行之前被呼叫。它可與外部政策引擎（OPA、自訂 ABAC 服務）整合。

| 設定 | 說明 |
| --------- | ------------- |
| 傳輸方式 | `webhook`（HTTP POST）、`grpc` 或 `unix_socket` |
| 範圍 | 逐資料表、逐來源，或全域 |
| 回退政策 | 掛鉤端點無法觸及時的 `allow` 或 `deny` |

## 列舉型別自動偵測 {: #enum-type-auto-detection }

`compiler/enum_detect.py` 在產生結構描述時檢查 PostgreSQL 原生列舉類型（`pg_enum`）。使用 PostgreSQL 使用者自訂列舉類型的資料行會成為 GraphQL 列舉類型，其取值成為列舉成員，而不是字串純量。

## 排程觸發器 {: #scheduled-triggers }

`scheduler/jobs.py` 使用 APScheduler 執行以 cron 或間隔式觸發器定義的背景工作。每項工作可以 POST 至一個 webhook 網址，或對數據端點執行一項 mutation；表的即時 Kafka 輸出（`live.outputs`）在同一排程器上輪詢。觸發器透過管理 API（`scheduledTrigger` mutation）或 YAML 設定中的 `scheduled_triggers` 鍵進行設定。

## 聯邦效能提示 {: #federation-performance-hints }

`compiler/hints.py` 會以 Provisa 的註解語法，剖析內嵌於查詢中的數據管家提示。提示格式因查詢語言而異：

```graphql
# @provisa route=federated
{ orders { id amount } }
```

```sql
-- @provisa route=federated
SELECT id, amount FROM orders
```

```cypher
// @provisa route=federated
MATCH (o:Order) RETURN o.id, o.amount
```

| 提示 | 效果 |
| ------ | -------- |
| `route=federated` | 強制透過聯邦引擎聯邦化，繞過直接驅動路由 |
| `route=direct` | 強制直接驅動執行 |
| `cache=true` | 為該查詢啟用回應快取（SQL 註解形式：`-- @provisa cache=true`） |
| `cache_ttl=N` | 啟用並將快取結果保留 N 秒（`-- @provisa cache_ttl=N`） |

回應快取按請求選擇啟用：GraphQL 使用 `@cached(ttl: Int)` 指令，SQL 和 Cypher 使用 `cache`/`cache_ttl` 註解，gRPC 使用呼叫元數據 `x-provisa-cache` / `x-provisa-cache-ttl`。該提示在承載該語言的每種傳輸上都生效（Cypher 經 HTTP、Bolt 及 Arrow Flight；GraphQL 經 HTTP 及 Arrow Flight）。沒有提示的請求從不讀取或寫入快取，而任何形式都不會讀取比營運方的數據來源及表設定所容許的更新的數據。請參閱[快取](configuration.md#per-request-opt-in)。

## 變更中的寫入限制與預設 {: #write-restrictions-and-presets-in-mutations }

資料表的 `write_grants` 按角色和操作聲明：寫入可以指定哪些欄位、可以觸及哪些行，以及授權自己設定哪些值。`compiler/write_admission.py` 在治理階段准入每次寫入，因此 GraphQL、SQL、Cypher 及其他介面得到相同的答案：`write` 權利、角色對該操作的授權、欄位、加入陳述式的預設、以 AND 併入 `WHERE` 的 `rows` 謂詞，以及在任何內容到達數據來源之前對新行評估的 `check`。預設來自工作階段變數、字面值或寫入時間。陳述式不得提供預設欄位，因此預設不會出現在產生的 GraphQL 變更輸入類型中。

## GraphQL Voyager 結構描述瀏覽器 {: #graphql-voyager-schema-explorer }

管理介面（`provisa-ui/src/pages/SchemaExplorer.tsx`）內嵌了 GraphQL Voyager，作為互動式的結構描述視覺化工具。它把按角色限定的結構描述繪製成可平移、縮放及點擊瀏覽的實體關係圖，資料表是節點，關係是邊。顯示的結構描述一律按目前選取的角色篩選。

## 安全強制執行順序 {: #security-enforcement-order }

查詢沒有能力關卡；治理完全由數據層的控制實現。對於角色物件範圍以外的任何資料表，原始 SQL 請求會在治理執行之前已被拒絕（HTTP 403）。

1. **物件可視性**：逐角色結構描述會隱藏未經授權的資料表/欄位；原始 SQL 中超出範圍的資料表會被拒絕
2. **關聯強制執行**：遍歷 (traversal) 必須存在於已核准的關聯目錄中，除非該角色持有 `ignore_relationships`。在已預置的系統角色中，只有 `modeler` 具備此能力。在高安全性模式下，此能力會被忽略，沒有任何遍歷可逃離目錄範圍
3. **RLS**：逐資料表逐角色的 WHERE 子句注入
4. **欄位遮罩**：逐欄位逐角色的數據轉換
5. **資料列上限 (LIMIT)**：不具備 `full_results` 的角色所受的資料列數上限；隨機統計抽樣是另一項獨立的使用者查詢功能

所有四種查詢介面（HTTP、Flight、gRPC、pgwire）都強制執行同一套第二階段治理管線；沒有任何用戶端路徑能在不繞過伺服器的情況下繞過治理。

## 可擴展性限制 {: #scalability-limits }

Provisa 是一個很薄的編譯與路由層，只為查詢延遲增加個位數毫秒。不過，Provisa 需要序列化結果數據的路徑會受程序記憶體限制。有兩條路徑完全不受限：

| 路徑 | 是否受記憶體限制？ | 適用情境 |
| ------ | -------------- | ------------- |
| JSON 內嵌（HTTP） | 是 | 中小型結果 |
| **Arrow Flight 串流（gRPC :8815）** | **否** | **無邊界——經 Zaychik 或數據倉庫 Arrow API 串流** |
| Protobuf gRPC 內嵌（:50051） | 是 | 中型結果，服務對服務通訊 |
| 重新導向：Provisa 上傳（JSON、CSV、NDJSON、Arrow IPC） | 是 | 中型結果，檔案下載 |
| **重新導向：CTAS（Parquet、ORC）** | **否** | **無邊界——聯邦引擎寫入 S3** |

### 門檻探測 {: #threshold-probing }

對於以門檻為基礎的重新導向，Provisa 會將 `LIMIT threshold + 1` 作為一個探測注入查詢。若結果的資料列數較少，便直接內嵌傳回（完整結果，不浪費任何運算）。若結果達到該上限，該探測即被捨棄，並透過 CTAS 或 Provisa 上傳重新執行完整查詢。這避免了使用 `SELECT COUNT(*)`（部分來源對此並無優化），且適用於每一種來源。

對於大型分析工作負載，可使用以下任一方式：

- **Arrow Flight**（連接埠 8815）用於串流至數據工具，批次資料流經 Provisa 而不具體化
- **Parquet/ORC 重新導向**用於以檔案為基礎的匯出：聯邦引擎直接寫入 S3，Provisa 傳回一個預先簽署的網址

## 基礎設施 {: #infrastructure }

| 服務 | 映像 | 連接埠 | 用途 |
| --------- | ------- | ------ | --------- |
| Provisa API | (host process) | 8001 | HTTP/REST 端點 |
| Provisa Flight | (host process) | 8815 | Arrow Flight gRPC 伺服器 |
| Provisa gRPC | (host process) | 50051 | Protobuf gRPC 伺服器 |
| Federation Engine | `trinodb/trino`（預設）或外部數據倉庫 | 8080 / 依情況而定 | 查詢聯邦引擎——內嵌堆疊使用 Trino；數據倉庫目標使用 Snowflake/Databricks/BigQuery/Fabric/Synapse/DuckDB |
| Zaychik | `provisa-zaychik`（自原始碼建置） | 8480 | Trino 的 Arrow Flight SQL 代理伺服器；數據倉庫引擎不需要 |
| PostgreSQL | `pgvector/pgvector:pg16-trixie` | 5432 | 設定 metadata + Iceberg 目錄 |
| MongoDB | `mongo:7` | 27017 | 示範用 NoSQL 數據來源 |
| MinIO | `minio/minio` | 9000/9001 | 相容 S3 的物件儲存體 |
| Redis | `redis:7-alpine` | 6379 | 查詢結果快取 |
| PgBouncer | `edoburu/pgbouncer` | 6432 | PG 的連線池 |
| Kafka | `confluentinc/cp-kafka:7.6.0` | 9092 | 串流數據來源 |
| Schema Registry | `confluentinc/cp-schema-registry:7.6.0` | 8081 | Avro/Protobuf 結構描述管理 |
