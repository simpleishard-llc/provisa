# 管理 API {: #admin-api }

管理 API 是位於 `POST /admin/graphql` 的 Strawberry GraphQL 端點。它需要 superuser 或 admin 角色，且與數據用的 GraphQL 端點分開。

## 身份驗證 {: #authentication }

使用標準的 Provisa 驗證提供者，在 `Authorization` 標頭中傳入你的憑證：

```yaml
Authorization: Bearer <token>
```

管理存取由指派給角色的 `admin` 能力管束。

### 個人存取權杖 {: #personal-access-tokens }

凡是接受 bearer 權杖的地方都接受個人存取權杖，本端點亦不例外。你自己簽發及撤銷自己的權杖，因為權杖是持有者本人的憑證。所以它位於管理介面中你的使用者資料頁，與退出組織、刪除帳戶並列。管理員從不代他人簽發權杖。

| 路由 | 作用 |
| ------- | -------- |
| `POST /auth/tokens` | 為呼叫者鑄造一個權杖。主體：`name`、`scopes`（權杖可以代為行事的角色，至少一個），選填 `expires_in_days`（1–366）。回應是該密鑰唯一現身之處 |
| `GET /auth/tokens` | 呼叫者在此組織中的有效權杖——顯示前綴、名稱、生命週期時間戳記，以及撤銷時用來指認權杖的雜湊值。絕不是可用的憑證 |
| `DELETE /auth/tokens/{token_hash}` | 撤銷呼叫者的一個權杖。權杖不屬於他或已撤銷時回 404 |

權杖的 `scopes` 是角色名稱。每一個都必須是簽發時你所持有的角色；你不持有的 scope 會被拒絕並記錄為安全事件，沒有 scope 的權杖不會被簽發。權杖在每個協定上都只以你仍然持有的 scope 行事：它絕不會到達你的其他角色，而你失去其角色的 scope 會停止運作。撤銷也會隱含發生。移除某使用者的組織成員資格，即撤銷他在該組織的各個權杖。憑證本身見[安全模型](security.md#personal-access-tokens)。

## 各項能力 {: #capabilities }

### 設定管理 {: #config-management }

下載目前執行中的設定：

```http
GET /admin/config
```

以 YAML 檔案傳回完整的 `config.yaml`。上傳新的設定：

```http
PUT /admin/config
```

Provisa 會驗證該 YAML、重新載入目錄並重新生成結構描述。變更會[在傳播間隔內](environments.md#changing-the-model-of-a-running-server)到達執行中伺服器的每個 worker。在生產環境中，請[部署變更並重新啟動](environments.md#changing-a-production-model)。

### 執行階段設定 {: #runtime-settings }

毋須編輯設定檔即可讀寫執行階段的平台設定：

```http
GET  /admin/settings
PUT  /admin/settings
```

設定介面涵蓋大型結果重新導向、預設取樣與行數上限、回應快取 TTL、命名慣例、關係外部索引鍵自動追蹤、具體化儲存區 DSN、聯邦引擎記憶體（`jvm_heap_gb`、`query_max_memory`、`query_max_memory_per_node`、`query_max_total_memory`、`fault_tolerant_execution`、`fault_tolerant_task_memory`、`exchange_spool_dir`），以及完整的 OpenTelemetry 追蹤管線調校介面。遠端 GraphQL 的走訪上限與溫層／讀取快取設定亦一併公開。

**連接器伺服器**卡片為每個附有隨附伺服器的連接器（File Crawler、SharePoint、Salesforce、ServiceNow、Cloud Inventory、Splunk、AskAmerica）命名一個資料夾，其中存放為此主機建置的伺服器套件包（`connectors.<connector>.bundle_dir`，環境變數 `PROVISA_PGWIRE_BUNDLE_<CONNECTOR>`）。為空時，連接器伺服器從固定的 `simpleishard-llc/calcite` release 取得。已設定時，資料夾依原樣使用：其啟動程式必須位於 `bin/pgwire-<connector>`；沒有該啟動程式的資料夾將阻止連接器伺服器啟動，並顯示指出該設定的錯誤 — release 不會在其位置被取得。該設定在每次連接器伺服器啟動時讀取。

**JSON 中的十進位數。** Admin → Settings 的 **Responses** 卡片上的 `responses.exact_decimals` 決定十進位數在 JSON 答案中如何書寫。它預設關閉。

| `responses.exact_decimals` | 保存 12.5 的 `numeric(10,2)` | 用戶端怎樣做 |
| --- | --- | --- |
| 關閉 | `12.50` | 把它作為數字讀取。像 JavaScript 那樣以 double 讀取數字的用戶端，會在大約 15 位數字之後捨入。 |
| 開啟 | `"12.50"` | 讀取精確的數字，並在需要數字的地方轉換該字串。 |

兩種方式下的數字相同：都是 PostgreSQL 所寫的數字，帶有欄位小數位數的零，沒有指數。`NaN` 和無限大在兩種方式下都是字串。這種形式適用於 GraphQL、`/data/sql`、透過 HTTP 的 Cypher、REST、JSON:API 和事件串流，既適用於頂層，也適用於巢狀的物件和清單內部。設定關閉時，GraphQL 結構描述和 OpenAPI 文件把十進位數宣告為 `Float` 或 `number`，開啟時宣告為 `String` 或 `string`，因此更改之後需要重新產生由它們產生的用戶端。

以下內容保留自己的形式：

- OData 和 RDF 書寫其標準規定的形式。
- gRPC、Bolt、Arrow Flight 和 pgwire 不以 JSON 回答，也沒有改變。
- 由你自己的 SQL 建構的 JSON（`to_json`、`json_build_object`、`json_agg`）是 PostgreSQL 的 JSON。
- 設定關閉時，MCP 工具結果把十進位數寫成與它最接近的 double。
- Cypher 查詢整體傳回的節點或關係（`RETURN n`），在兩種方式下都把其屬性寫成數字。`RETURN n.amount` 遵循該設定。

更改適用於下一個請求，在一個值下快取的答案絕不會在另一個值下給出。Admin → Settings 會要求你確認。在沒有人登入的地方（`auth.provider: none`），請在設定檔中或用 `PROVISA_EXACT_DECIMALS` 設定它：

```yaml
server:
  responses:
    exact_decimals: true
```

安全態勢 `security.mode`（`standard` | `high`）在重新啟動時生效：

```http
GET  /admin/security
PUT  /admin/security
```

AI 模型分配、嵌入與向量模型登錄表以及 NL 速率限制從下一個請求起生效，無須重新啟動：

```http
GET  /admin/ai-models
PUT  /admin/ai-models
```

**Hugging Face hub 位址。** `embedding.hub_endpoint` 指定本機嵌入模型下載所用的 Hugging Face hub。預設為 `https://huggingface.co`。在防火牆之後，請把它設為你網絡內的鏡像。它位於 Admin → Settings 的 Network and TLS 卡片上，你也可以用 `HF_ENDPOINT` 環境變數，或設定檔中的 `embedding.hub_endpoint` 來設定它：

```yaml
embedding:
  hub_endpoint: https://hf-mirror.internal.example.com
```

在 Admin → Settings 中儲存的值優先於 `HF_ENDPOINT`，而 `HF_ENDPOINT` 又優先於設定檔。該設定在每次模型下載時讀取，所以更改會套用到下一次下載，無需重新啟動。已經下載並載入的模型，在伺服器運行期間不會再次擷取。

**缺少程式庫的模型會令啟動停止。** 每個安裝都附帶 sentence-transformers，即 `huggingface` 嵌入模型所運行的程式庫。沒有它時，在 `vector_models` 中註冊 `huggingface` 模型的設定檔會令啟動停止，錯誤會指出該模型：

```text
The embedding model sentence-transformers/all-MiniLM-L6-v2 uses the huggingface provider, which needs the vector extra (module sentence_transformers is not installed): pip install 'provisa[vector]'.
```

請安裝它所指出的 extra，在 Linux 上加上 `--extra-index-url https://download.pytorch.org/whl/cpu`，或從 `vector_models` 中移除該模型。無論模型是否啟用，這項檢查都會執行。

管理介面的加密分頁會即時從加密註冊表推導出提供者清單；不可用的提供者會顯示出來，但無法選取。

`GET`/`HEAD /health` 及 `GET /setup/status` 從不要求認證。即使設定了認證提供者，它們亦跳過 `Authorization: Bearer` 要求。

### 聯邦引擎 {: #federation-engine }

讀取或變更此部署所使用的引擎：

```http
GET  /admin/federation-engine
PUT  /admin/federation-engine
```

`GET` 傳回目前啟用的引擎索引鍵，以及它所需的設定欄位。`PUT` 接受一個帶有 `engine`（索引鍵）及任何引擎專屬欄位的主體；該選擇會保存到平台設定，並於服務下次重新啟動時繫結。

### 關係編輯器 {: #relationship-editor }

列出關係：

```graphql
query {
  relationships {
    id
    sourceTableId
    targetTableId
    sourceColumn
    targetColumn
    cardinality
    materialize
  }
}
```

建立關係。已存在的 id 會被拒絕；關係透過 `updateRelationship` 修改，其接受相同的輸入：

```graphql
mutation {
  createRelationship(input: {
    id: "orders-to-customers"
    sourceTableId: "orders"
    targetTableId: "customers"
    sourceColumn: "customer_id"
    targetColumn: "id"
    cardinality: "many_to_one"
  }) {
    success
  }
}
```

宣告一個由聯結資料表支撐的關係：

```graphql
mutation {
  createRelationship(input: {
    id: "pets-bonded-pair"
    sourceTableId: "pets"
    targetTableId: "pets"
    sourceColumn: "id"
    targetColumn: "id"
    cardinality: "one-to-many"
    viaTable: "pet_companions"
    viaSourceColumn: "pet_id"
    viaTargetColumn: "companion_pet_id"
    viaTypeColumn: "companion_type"
    viaTypeValue: "bonded pair"
    viaLabelSource: "column"
  }) {
    success
  }
}
```

關聯表由你宣告為邊，Provisa 從不自動發現。`viaTable` 指定一張已登錄的表。它的兩個鍵欄承載這條邊，其餘每一欄都成為該關係的屬性，可以像任何欄位一樣篩選。`viaTypeColumn` / `viaTypeValue` 把一張連接表拆分成多種邊類型。例如，`pet_companions` 中 `companion_type` 為 `bonded pair`、`littermate` 或 `shares enclosure` 的列，會在同一對表之間形成三個不同的關係。

`viaLabelSource` 指定對外名稱從哪裏來，Cypher 拿到的每種形式都是大寫加底線。`column` 使用 `viaTypeValue`（`BONDED_PAIR`），`table` 使用連接表自己的名稱（`PET_COMPANIONS`），`fixed` 使用宣告的 `alias`。這樣宣告的連接表是一條邊。Provisa 會把它從節點標籤中去掉，所以它永遠不會以節點標籤塊出現在圖介面中。

以代碼解析器關聯兩張表。代碼 `@query` 決定哪些資料列相符（參見[代碼解析器](code-sources.md#code-resolvers)）。Provisa 會保留相符結果的具體化檢視、經由它的一個聯結資料表關係（Cypher 的邊），以及往返於它的兩個普通關係（GraphQL 的層級），並把它們作為一個整體儲存、更改和停用：

```graphql
mutation {
  createCodeResolver(input: {
    id: "store_regions"
    resolver: "stores_in_regions"
    sourceTable: "stores"
    sourceColumn: "id"
    sourceMatch: "store_id"
    targetTable: "regions"
    targetColumn: "id"
    targetMatch: "region_id"
  }) {
    success
    message
  }
}
```

`updateCodeResolver` 接受相同的輸入並更改該組。`retireCodeResolver(id: "store_regions")` 會停用該檢視及其三個關係。`codeResolvers` 列出服務中的各組。一組中的每個關係都在 `codeResolver` 中帶有其 id，而 `updateRelationship`、`deleteRelationship`、`updateTable`、`deleteTable` 和 `setTableDraft` 會拒絕屬於某一組的物件，並指出該組。

### 關係探索 {: #relationship-discovery }

關係頁面上的探索對話框會根據你的資料表欄位名稱和外部索引鍵宣告，找出結構性的聯結候選，然後按證據強度排序。可以對一個網域、一張資料表或整個範圍執行。

一次執行會處理它在所選網域內找到的每一對欄位。每一對都會得到回答並評分。唯一被排除的，是已登記為關係的欄位對，以及先前執行中被標記為不要再推薦的欄位對。沒有其他規則會把某一對從結果中剔除。

每一行顯示四個數字。Key match 是鍵值重疊度：一個欄位的相異值中，在另一個欄位中找到的比例。這個量度對每一對經由 Provisa 的存取管線執行一次受治理的查詢。你的角色的資料列規則、遮罩和塗銷都適用。只有「聯結須遵循已批准關係」這項檢查，對這些候選查詢被豁免，因為候選欄位對尚無關係。角色無法讀取其資料表的欄位對不會被評分並會說明原因；它不會中止其餘的執行。

Confidence 是模型自己的評級，模型沒有指名該欄位對時為空。Jev 是 Jev 的重新評分，沒有設定 Jev 金鑰時為空。Score 是一對欄位所擁有的數字的幾何平均，因此模型或 Jev 給出的強烈否定會拉低很強的 key match。只有 Score 決定清單的排序，以及哪些行一開始就被勾選為接受。有兩類行一開始絕不會被勾選：僅憑 key match 評分的行，以及可能純屬巧合的行，即兩個欄位都是各自資料表的整數 id（`id` 或 `<table>_id`）、讀到的每個值都不重複，且模型沒有指名該欄位對。兩張 id 都從 1 開始遞增的資料表會以這種方式重疊，但它們之間並沒有任何關係。

結果是一個標準清單。預設顯示 Score 為 10% 或以上的欄位對，從分數、基數到對應的欄位名稱，每一欄都有自己的篩選器。更改 Score 門檻或任何其他篩選器可以調整檢視。每一行顯示證據的發現；數據管家接受候選即可把它登記為關係，或拒絕它，使它不再出現在以後的執行中。

**範圍。** 探索只在網域篩選器中目前選取的網域內進行。它檢查甚麼、提出甚麼，都限於這些網域。

**API。** 開始一次執行：

```bash
curl -X POST http://localhost:8001/admin/discover/relationships \
  -H "Content-Type: application/json" \
  -d '{"scope": "domain", "domain_id": "sales", "kinds": ["foreign_keys", "semantics"]}'
```

接受候選：

```bash
curl -X POST http://localhost:8001/admin/discover/candidates/{id}/accept \
  -H "Content-Type: application/json" \
  -d '{"name": "orders_to_customers"}'
```

### 結構描述內省 {: #schema-introspection }

瀏覽所有數據來源上已發佈的表：

```graphql
query {
  tables {
    id
    sourceId
    columns {
      columnName
      unmaskedTo
    }
    writeGrants {
      role
      operation
      columns
      rows
      check
      presets { column source name value }
    }
  }
}
```

### 欄位依賴檢查 {: #column-dependency-check }

在儲存一項會更改欄位 SQL 別名或刪除欄位的表編輯之前，先問問還有什麼引用它：

```graphql
query {
  columnDependents(tableId: "42", renamed: ["order_total"], removed: ["legacy_code"]) {
    columnName
    dependents { kind name detail breaksOn }
  }
}
```

重新命名別名會破壞所有基於對外名稱編寫的製品：視圖、MV、指標運算式、RLS 謂詞及 DQ 契約。刪除欄除了破壞這些之外，還會破壞儲存實體 `column_name` 的製品，即關係、詞彙表綁定及標籤指派。`breaksOn` 會說明是哪一種。「表」頁面在儲存時執行這項檢查，並以提示對話框顯示結果。[血緣](lineage.md) 說明了查詢涵蓋甚麼、不能涵蓋甚麼。

### 檢視管理 {: #view-management }

註冊一個具體化檢視：

```graphql
mutation {
  registerTable(input: {
    viewSql: "SELECT o.id, o.amount, c.name FROM orders o JOIN customers c ON o.customer_id = c.id"
    mvRefreshInterval: 300
    materialize: true
  }) {
    success
  }
}
```

觸發一次手動重新整理：

```graphql
mutation {
  refreshMv(mvId: "orders-with-customers") {
    success
  }
}
```

### 圖形數據來源註冊 {: #graph-source-registration }

用管理 GraphQL API 註冊 Neo4j 或 SPARQL 數據來源及其資料表，與 Sources 表單和 Register Table 表單的做法相同。每張資料表都帶有產生其行的查詢。

**Neo4j：**

```graphql
# 1. Register the Neo4j source
mutation {
  createSource(input: {
    id: "graph"
    type: "neo4j"
    host: "neo4j"
    port: 7473
    database: "neo4j"
    username: "reader"
    password: "${secret:graph_password}"
    federationHintsJson: "{\"use_https\": \"true\"}"
    cacheTtl: 300
  }) {
    success
    message
  }
}
```

`use_https` 是表單上的 HTTPS 核取方塊。省略它時，請求及其帶有的憑證會透過普通 http 傳輸。在設定中宣告的數據來源可以在 `federation_hints` 下接受它，或以 `https://` 位址作為 `base_url`，但不能兩者都用。

```graphql
# 2. Preview a Cypher query (validates scalar projections)
query {
  neo4jPreview(
    sourceId: "graph"
    cypher: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
  ) {
    rows
    columns { name dataType }
    error
  }
}
```

```graphql
# 3. Register a table
mutation {
  registerTable(input: {
    sourceId: "graph"
    domainId: "people"
    schemaName: "neo4j"
    tableName: "people"
    queryTemplate: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
    cacheTtl: 300
    columns: [
      { name: "name", dataType: "text", visibleTo: ["analyst"] }
      { name: "age", dataType: "integer", visibleTo: ["analyst"] }
    ]
  }) {
    success
    message
  }
}
```

**SPARQL：** 相同的呼叫，使用 `type: "sparql"`，以端點 URL 作為 `host`，以 `SELECT` 查詢作為資料表的 `queryTemplate`。它的預覽是 `sparqlPreview(sourceId, query)`。

更改位址或憑證的 `updateSource` 會讓該數據來源上已註冊的每張資料表隨之移動。沒有任何資料表需要重新註冊。

註冊之後，這些表便出現在 GraphQL 結構描述中，可像任何其他數據來源一樣查詢。

### Hasura／DDN 匯入 {: #hasura-ddn-import }

經管理 UI（管理介面 → 遷移）或 API 把既有的 Hasura v2 或 Hasura DDN 專案轉換成 Provisa 設定，在你批准之前不會有任何東西落地。

```http
POST /admin/import/hasura/preview
POST /admin/import/hasura/apply
```

**預覽**會轉換上傳的封存檔，並傳回建議的 `config_yaml`、一份警告清單，以及一份發現內容摘要（數據來源、網域、表、欄位、角色、關係與 RLS 的數量）。不會有任何東西寫入租用戶資料庫。請求主體：

```json
{
  "filename": "my-hasura-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` 為 `"auto"`（由封存檔結構偵測）、`"hasura_v2"` 或 `"ddn"`。

**套用** 會把你審閱過（如果願意亦可編輯過）的 YAML 載入到目前操作的組織中。它走的是與 `PUT /admin/config` 相同的熱重載路徑。請求主體：`{"config_yaml": "<yaml string>"}`。

預覽絕不在伺服器端快取轉換後的 YAML；套用取用的是你提供的 YAML，因此被套用的與被審閱的完全一致。

### Apache Ossie 互通 {: #apache-ossie-interchange }

Provisa 以匯入／匯出邊界的形式與 Apache Ossie（孵化中）互通。

```http
GET  /admin/ossie
POST /admin/ossie/import
```

**匯出**（`GET /admin/ossie`）在每次請求時都從即時的受治理模型建構 Ossie YAML 文件。不做任何快取，所以文件永遠不會過時。回應為 `text/yaml`，帶有 `Content-Disposition: attachment` 標頭。文件是一個模型，根部包含 `version`、`name`、`datasets`、`relationships` 及 `metrics`。表變為 `dataset` 物件，欄變為 `field` 物件，關係對應為 Ossie 的 `relationship` 物件。沒有任何表的模型會以 `422` 被拒絕。

**匯入**（`POST /admin/ossie/import`）接受 YAML 或 JSON 格式的 Ossie 文件，並自行識別格式。它剖析文件，以 JSON 物件傳回擬議的表、關係及指標登錄。不會登錄任何東西。它只讀取扁平的文件形態，把模型包在 `semantic_model` 中的文件會被拒絕。在管理介面中，審閱頁面讓你在發生任何變更之前接受或刪減這些提議。

### 物件儲存 {: #object-storage }

組織管理員讀取組織的儲存用量：

```http
GET  /admin/org-storage
```

`GET` 回報該組織用掉了平台儲存配額的多少。

平台管理員為組織指派它自己的儲存：

```http
GET  /admin/platform/orgs/{org_id}/storage
PUT  /admin/platform/orgs/{org_id}/storage
```

`PUT` 註冊該組織自己的儲存 DSN（靜態加密）。`GET` 絕不回傳它。一經設定，該組織的具體化便落在它自己的貯體中，不再計入平台配額。送出 `storage_url: null` 會清除設定，把該組織移回平台儲存區。

### 組織加密 {: #org-encryption }

設定或輪替該組織的靜態加密金鑰：

```http
GET  /admin/org-encryption
PUT  /admin/org-encryption
```

`GET` 傳回金鑰的指紋、id 及來源，從不傳回金鑰材料。`PUT` 設定或輪換金鑰。提供 `key_b64`（32 個原始位元組，base64 編碼）即可使用你自己的金鑰；省略它則由 Provisa 產生一個。沒有刪除操作，因為停用最後一把金鑰會令它包裹過的每個負載都無法讀取。

## GraphiQL

管理 API 隨附 GraphiQL，可在瀏覽器中經 `GET /admin/graphql` 開啟。用它可瀏覽完整的管理結構描述並試用呼叫。

## 管理儀表板 {: #admin-dashboard }

Admin 下的第一個頁面告訴你有沒有需要修復的地方，以及系統的使用情況。頂部的開關把時段設為最近 24 小時、7 天或 30 天。

**Needs attention** 只在有事需要處理時出現。它會警告審計儲存區沒有接收記錄、有記錄缺失或仍在等待寫入，或者部署只有一名平台管理員。每項警告都有一個按鈕，開啟可以修復它的頁面。

**System health** 為聯邦引擎、中繼資料資料庫、快取、重新整理具體化檢視的迴圈以及各協定各設一個圖磚。如果某個協定已停止，它的圖磚會指明是哪一個。圖磚連結到其詳情，完整的表在下方。

**Model** 統計你的數據來源、網域、資料表、檢視、關係、角色和行級安全規則。

**Use** 把該時段與前一個時段比較：

| 卡片 | 顯示的內容 |
| --- | --- |
| 查詢 | 執行了多少條陳述式，每小時一條柱 |
| 快取命中率 | 可快取的讀取中由快取回答的比例，以及最常未命中的查詢 |
| 第 95 百分位的查詢時間 | 95% 的陳述式在多長時間內完成，以及最慢的數據來源 |

這些數字來自查詢審計記錄。該記錄關閉時沒有可統計的內容，卡片會說明這一點。讀取它們需要 `observability` 權限，程式可以從 `GET /admin/dashboard/usage?period=7d` 取得它們。

## ops 網域的管理檢視 {: #ops-domain-management-views }

每次安裝都會在內置的 `ops` 領域中植入八個 SQL 視圖。它們把查詢稽核日誌以受治理表的形式公開。你可以透過 SQL（pgwire）、GraphQL 及 Cypher 查詢它們，適用的領域存取、RLS 及遮罩規則與任何業務表相同。

播種時 `org_admin` 被指定為 ops 網域的數據管家，因此該網域絕不會在 `stale_metadata` 中顯示為治理缺口。

| 檢視 | 它回答什麼 |
| --- | --- |
| `usage_ranking` | 每張已註冊表的查詢次數與不重複使用者數；零命中的表浮現為淘汰候選 |
| `deprecated_usage` | 對帶有 `deprecated` 標籤之表或欄位的每一次存取——即擋住安全移除的那些活躍消費方 |
| `pii_access` | 對帶有 `pii` 標籤之表或欄位的每一次存取：誰查的、以什麼角色、經哪個介面 |
| `policy_denials` | 所有被治理拒絕的存取嘗試（HTTP 401／403） |
| `surface_mix` | 每個傳輸協定介面的每日查詢次數與不重複使用者數（SQL、GraphQL、Cypher、gRPC 等） |
| `query_health` | 每個介面的每日錯誤次數與平均／最大延遲 |
| `stale_metadata` | 缺少說明的表與欄位；缺少數據管家的網域 |
| `join_hotspots` | 最常被一同查詢的表配對——具體化或快取的候選 |

粒度止於表級。稽核日誌記錄 `table_ids`，不記錄查詢讀取的具體欄。查詢文字經過加密，不出現在這裏的任何視圖中；只有經授權的管理員解密路徑才能讀取它。

角色須先具備 `ops` 網域存取權，這些檢視才會可見。授予方式與授予任何其他網域的存取權相同。

```sql
-- Which tables have never been queried?
SELECT table_name, domain_id
FROM ops.usage_ranking
WHERE query_count = 0;

-- Who accessed PII-tagged data in the last 7 days?
SELECT user_id, role_id, source, pii_column, logged_at
FROM ops.pii_access
WHERE logged_at >= CURRENT_DATE - INTERVAL '7 days'
ORDER BY logged_at DESC;

-- Where does traffic originate by protocol?
SELECT source, day, query_count, distinct_users
FROM ops.surface_mix
ORDER BY day DESC, query_count DESC;
```

由於這些視圖是受治理表，你亦可以用 GraphQL 或 Cypher 編寫同樣的查詢。

## 報表檢視器 {: #reports-viewer }

報表檢視器位於 `/admin/reports`。不具 `observability` 能力的角色無法進入。

左側面板列出 `ops` 網域中每一張已註冊的表，按別名排序。 那八個播種的管理檢視會自動出現在那裡。點擊任一報表，即可在右側受治理的數據檢視器中載入它。

**加入自訂報表。** 「Add report」按鈕會開啟一個對話框，你在其中填寫名稱、選填的描述及一條 SELECT 陳述式。儲存後，該視圖會作為受治理的衍生表登錄到 `ops` 領域中。它會進入目錄、受存取控制，並可透過所有介面查詢，與預置視圖並列。

**刪除。** 垃圾桶圖示只對自訂報表出現。播種的管理檢視無法從此介面刪除。

### 標籤的用途 {: #what-tags-are-for }

標籤是你套用於模型物件的具名標記，物件可以是數據來源、網域、資料表、欄位、關係、命令、命令輸出欄位、數據產品、詞彙表術語、列規則、角色、指標或智能體，也可以是資料庫文件或其中的一個章節。它記錄該物件承擔甚麼義務、誰對它負責，以及它處於甚麼狀態。每個指派都可以帶有理由、引用的政策章節、到期日和參數。

**臨時工作流程。** 工作流程標籤是一組有序的步驟，每個步驟帶有一名受派人。把標籤指派給物件，物件就停在第一步。受派人完成它，物件就移到下一步。各步驟記錄誰在何時採取了行動並附上備註，因此歷史就是該工作流程的審計軌跡。例如：一個 `pending-steward-review` 工作流程有兩個步驟，先 `open` 後 `reviewed`。把它套用於每張沒有網域擁有者的資料表。標籤報表顯示每張資料表目前所處的步驟，並標出逾期的資料表。

**政策可追溯性。** 標籤的定義可以引用證明該標籤存在理由的資料庫文件章節，每個指派也可以引用該標籤為何屬於某個特定物件。當被引用章節的文字在引用之後改變時，該引用會被標記待覆核。例如：一個 `customer-data` 治理標籤，其定義引用你資料分類政策的第 2.1 節。把它指派給 `customers.email`。當第 2.1 節被修訂時，`meta.tag_citations` 會把該引用標記為 `drifted`，而 `meta.policy_coverage` 會列出屬於該政策條款的每個欄位和資料表。

**開發狀態。** 標籤是可查詢的數據。詞彙表術語缺失的欄位上的 `needs-docs` 生命週期標籤，會與其他每個標籤指派一起顯示在 `tags_report` 中。你可以用 SQL 查詢它，向 Polly 詢問，或從 Cypher 瀏覽器中的資料表走到它。

**按標籤尋找資料表。** 在 Tables 和 Views 頁面的篩選框中輸入 `tag:NAME`，可列出帶有某個標籤的資料表：`tag:fact`、`tag:entity_links`、`tag:pii`。Provisa 推導出的標籤和人們指派的標籤都會符合，無論在資料表上還是在它的任何欄位上。在前面加上 `-` 可排除這些資料表，在兩項之間加上 `or` 可接受其中任何一項。篩選框旁邊的標籤選單會替你寫出這段文字。選擇一個標籤即可加入它，再次選擇即可移除。**Not generated** 會加入 `-tag:entity_links -tag:library`，從而排除 Provisa 產生的檢視。

### 標籤報表 {: #tags-report }

使用 `tags_report` 來監控工作流程進度、追蹤開發狀態，並找出缺少必需標籤或引用已偏移的物件。

`tags_report` 為每個物件上的每個標籤各有一行。對於標籤所適用的種類的物件，每個缺少的必需標籤也各有一行。Polly 和 MCP 用戶端從元資料表 `meta.tag_instances` 讀取相同的資料列。該報表涵蓋有人指派的標籤、欄位從其詞彙表術語繼承的標籤、Provisa 從物件已註冊狀態推導出的標籤，以及其中每一個所引用的資料庫章節。其中不包含證明、關卡和每個標籤背後的人員，並且只顯示當前狀態。

每一行帶有物件的種類、id、網域和擁有者。它的名稱來自上次模型建構的名稱表，對於該表沒有命名的種類（例如角色）則為空。這一行還帶有標籤的定義、該標籤是否為必需，以及其指派是否必須引用資料庫章節。被指派的行還有參數、理由、到期日、目的、覆核日期，以及誰在何時指派的。

`via` 欄說明標籤是如何到達物件上的。`assigned` 表示有人放上去的。`inherited` 表示欄位的詞彙表術語帶有它。`derived` 表示 Provisa 從物件已註冊的狀態計算出它，如對 `fact` 所做的那樣。`missing` 標示物件缺少的必需標籤。

Provisa 在每次你讀取報表時計算引用欄位和狀態，且不儲存其中任何一項。`citations_broken` 計算已不存在的被引用章節。`citations_drifted` 計算在被引用之後文字已改變的章節。標籤要求引用而指派沒有引用時，`citation_missing` 為 true。一旦到期日已過，`expired` 即為 true。帶有其中任何一項的行、`missing` 行，或其標籤定義引用了已改變章節的行，狀態為 `needs attention`，`status_reason` 會列出原因。其他每一行都是 `clean`。

只有在標籤管理介面會向你顯示該指派時，你才會看到一行。資料表、欄位、關係、命令、數據產品或列規則上的標籤，需要物件所涉及的每個網域。網域上的標籤需要該網域。數據來源上的標籤，如果數據來源指明了允許的網域，則需要其中一個。詞彙表術語或資料庫文件上的標籤，按該術語或文件的讀取方式來讀取。列規則上的標籤還需要 `access_config` 權利。角色上的標籤需要 `user_management`，除非該角色是你自己的。指標上的標籤需要該指標的角色清單指名你的角色。

按 `base_tag_id` 分組可以看到每個標籤的品質，按 `domain_id` 或 `object_key` 分組則可以看到那裏有甚麼需要處理。

### 資料庫文件的讀者 {: #readers-of-a-library-document }

文件的讀者是閱讀它的網域。讀取其中某個網域的角色可以讀取該文件並加以運用。「整個組織」在清單中單獨成項。

在文件的詳情頁上，讀者選擇器只提供你持有註冊資料表權利的網域。在那裏更改該集合並儲存，編輯會立即生效。

需要該集合之外的網域？請選擇 **Request a change of readers**，並選出該文件應有的完整集合。請求會送到組織管理員，並出現在 Requests 頁面上。管理員批准後，新的集合會套用到同一份文件，文件保持原來的 id。

### 標籤、資料庫章節與物件 {: #tags-library-sections-and-objects }

查詢這四個檢視，可以追蹤哪些政策章節管轄哪些物件，並在文件被修訂之後找出哪些引用需要處理。

四個 meta 資料表把參考資料庫連到模型。你可以像查詢任何其他 meta 資料表一樣，透過 SQL、GraphQL 或 Cypher 查詢它們，Polly 和 MCP 用戶端也以同樣方式讀取它們。

`meta.library_documents` 每份資料庫文件有一行：它的標題、來源、狀態，以及閱讀它的網域。

`meta.tag_citations` 對資料庫文件或章節的每次引用有一行。標籤的定義引用該處時，`citer` 為 `definition`；標籤對物件的指派引用該處時，`citer` 為 `assignment`。指派的行會像 `tag_instances` 一樣指名物件。`state` 為 `current`；章節文字在被引用之後改變時為 `drifted`；章節或文件已不存在時為 `broken`。對 `current` 以外的任何狀態，`needs_review` 都為 true。

`meta.section_tags` 對文件或文件章節上的每個標籤有一行。標籤位於整份文件上時，`section_heading` 和 `section_page` 為空。這一行帶有該指派的理由、到期日、目的和覆核日期。

`meta.policy_coverage` 對從文件或章節到物件的每條路徑有一行。`link` 欄說明路徑如何延伸：

| `link` | 路徑 |
|---|---|
| `shared tag` | 該章節帶有物件也帶有的標籤。 |
| `tag cites it` | 物件所帶標籤的定義引用該章節。 |
| `assignment cites it` | 物件對標籤的指派引用該章節。 |

每個覆蓋行都像 `tag_instances` 一樣，按種類、鍵、id、名稱、網域和資料表指名物件，`via` 說明標籤是如何到達物件上的。引用的路徑還在 `citation_state` 中帶有該引用的狀態。

只有在你可以讀取某份文件的地方，你才會看到它以及有關它的任何行。指名物件的行，還需要你按標籤報表所用的規則讀取該物件上的標籤。對標籤定義的引用，只需要文件本身。

找出與文件 12 相關的欄位：

```sql
SELECT DISTINCT object_name, column_key, link, section_heading
FROM meta.policy_coverage
WHERE document_id = 12 AND object_kind = 'column'
ORDER BY object_name, column_key;
```

找出定義引用了已改變章節的標籤：

```sql
SELECT tag_id, document_title, section_heading, section_page, state
FROM meta.tag_citations
WHERE citer = 'definition' AND state <> 'current';
```

在 GraphQL 和 Cypher 中，文件可以到達其覆蓋行、章節標籤和引用，其中每一個又可以回到該文件。覆蓋行和引用還可以到達其 `tag_instances` 行、其標籤，以及該物件是或所屬的已註冊資料表和欄位。因此你可以從文件走到它的覆蓋範圍，再走到每個欄位。帶標籤的章節可以到達從它覆蓋的物件。資料表、欄位和標籤實例可以到達覆蓋它們的路徑。

SQL 中的同一走法：

```sql
SELECT DISTINCT c.column_key, p.link
FROM meta.library_documents d
JOIN meta.policy_coverage p ON p.document_id = d.id
JOIN meta.table_columns c ON c.column_key = p.column_key
WHERE d.title = 'Privacy policy';
```

## 表預覽 {: #table-preview }

在 Tables 頁面展開任一資料表的資料列。**Identity** 部分會為資料表所開放的每個查詢介面顯示一個連結，使用你在數據產品的 Access 部分和關係詳情面板中看到的圖示。每個連結都會打開該介面的 Explore 編輯器，附帶一條針對該資料表、帶有列數上限、使用角色所見名稱、可直接執行的查詢。資料表未開放的介面不顯示連結。

**Preview** 按鈕會打開一個 90% 寬度的強制回應視窗，顯示該資料表當下受治理的數據。

以帶有必填路徑參數的 API 為底的表，在那些值填妥之前不允許預覽。首次查詢執行之前，會有一份行內表單收集每個必填參數；選填的查詢參數也出現在同一份表單中。

## 受治理的數據檢視器 {: #governed-data-viewer }

同一個檢視器元件同時驅動預覽視窗與報表檢視器。它在兩種脈絡下的行為完全一致。

**伺服器端分頁。** 每一頁都是它自己的一次受治理 `SELECT *`，帶 `LIMIT 101 OFFSET n`。每頁顯示 100 行；第 101 行用來指示是否還有更多。完整數據集絕不會載入瀏覽器。

**下推的篩選與排序。** 每個欄標題都有一個篩選輸入框。篩選詞會變成 `WHERE LOWER(CAST(col AS VARCHAR)) LIKE LOWER('%term%')` 謂詞，點擊排序會產生 `ORDER BY` 子句。兩者都在資料庫中執行。對十億列的表篩選會掃描資料來源，範圍從不局限於你眼前那一頁的 100 列。

**多層分組。** 任一欄位標頭中的圖層圖示，可把該欄位切換進分組。分組欄位排在 `ORDER BY` 最前，好讓跨頁時群組成員與其標頭落在同一頁。主索引鍵欄位會被附加在後，作為穩定的決勝依據。 群組標頭資料行可收合；收合會隱藏成員，且不會發出新的查詢。

**選擇會保留。** 篩選、排序與分組設定會以 `provisa.grid.table:<domain>.<table>` 為索引鍵保存到 `localStorage`，並在下次造訪時還原。

**匯出。** 可把目前這一頁下載為 CSV，或以定位字元分隔的文字複製到剪貼簿。匯出只涵蓋可見的那一頁。
