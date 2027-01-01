# 管理 GraphQL API 參考 {: #admin-graphql-api-reference }

管理 GraphQL API 是 Provisa 的設定平面。管理網頁應用程式的每個管理操作都呼叫它，從建立數據來源到設定行規則。把請求傳送到 `POST /admin/graphql`。

這與 `/data/graphql` 處的數據平面 API 不同。數據平面為註冊網域上的最終使用者查詢提供服務，並由 `/data/sdl` 處的 SDL 描述。管理 API 則設定該結構描述的樣子以及誰可以看到什麼。

---

## UI 如何與該 API 通信 {: #how-the-ui-talks-to-this-api }

管理 Web 應用使用 Apollo Client，指向 `${API_BASE}/admin/graphql`。

每個請求都攜帶一個 Bearer 權杖（每次呼叫時從身分驗證提供者重新取得）、在多租戶情況下攜帶一個 `X-Org-Id` 標頭，以及在為分支環境提供服務時攜帶一個 `X-Env` 標頭。

每個變更操作都作為一次提交記錄在目前環境的分支上。

---

## 授權 {: #authorization }

**開發模式。** 未設定身分驗證時，每個請求都以匿名主體的身分到達，能力檢查會被略過，因此本機安裝毋須設定身分驗證即可運作。

**能力。** 帶有身分驗證的部署會強制執行命名能力。下面的每個欄位都指明它所需的權限。在沒有所需能力的情況下呼叫變更操作會引發 `PermissionError`。平台管理員角色可繞過所有能力檢查。

**網域。** 若干變更操作還會檢查物件所屬的網域。範圍限定為 `sales` 網域的呼叫者，不能把資料表註冊到 `finance` 中、為其排入一條 RLS 規則，或建立來源資料表位於其不持有的網域中的關係。檢視的 SQL 讀取的每張資料表也必須在呼叫者的網域之內。否則，自由編寫的 SQL 會讓成員得到其範圍之外的數據。

**角色繼承。** 父角色的能力會被子角色繼承。`createRole` 和 `deleteRole` 會拒絕形成循環，並阻止刪除有繼承者的角色。

---

## 通用傳回類型 {: #common-return-type }

大多數變更傳回 `MutationResult`。

```graphql
type MutationResult {
  success: Boolean!
  message: String!
  code: String          # stable i18n key, e.g. "schema.source_created"
  params: JSON          # key/value pairs for client-side localization
}
```

當變更失敗時，`success` 為 `false`，`message` 攜帶英文原因。`code` 是一個穩定識別符，UI 使用它來渲染本地化訊息。

---

## 查詢 {: #queries }

### 數據來源 {: #sources }

#### `sources → [SourceType!]!`

所有已註冊的數據來源。

```graphql
query {
  sources {
    id type host port database username dialect
    cacheEnabled cacheTtl replicate
    loadProtected offPeakWindow offPeakTz
    gqlNamingConvention path allowedDomains
    description mappingJson federationHintsJson
    changeSignal passwordRef
    cdc {
      bootstrapServers topicPrefix consumerGroupId
      schemaRegistryUrl schemaRegistryAuth schemaRegistryUsername schemaRegistryPassword
      schemaRegistryToken schemaRegistryClientCert schemaRegistryClientKey schemaRegistryCa
    }
  }
}
```

`passwordRef` 是指向組織保管庫的 `${secret:NAME}` 引用。憑證本身從不傳回。

#### `source(id: String!) → SourceType`

按 ID 查找單一數據來源。未找到時傳回 `null`。

#### `availableSchemas(sourceId: String!) → [String!]!`

數據來源中可見的結構描述，已過濾掉 Provisa 內部的結構描述。優先使用原生內省；當數據來源類型沒有直接連線池時，退回到引擎目錄。

#### `availableTables(sourceId: String!, schemaName: String = "public") → [AvailableTableType!]!`

數據來源某個結構描述中的資料表及其註釋。對於 OpenAPI 數據來源，傳回回應為陣列或分頁包裝器的 GET 操作。對於 GraphQL 數據來源，傳回傳回清單的查詢欄位。對於 gRPC，傳回伺服器串流 RPC。

#### `availableColumns(sourceId: String!, schemaName: String!, tableName: String!) → [String!]!`

引擎目錄中某張資料表的欄位名。對於 govdata 數據來源，使用單獨的解析器。

#### `availableColumnsMetadata(sourceId: String!, schemaName: String!, tableName: String!) → [AvailableColumnType!]!`

帶有數據類型、註釋、原生過濾器類型和主鍵旗標的欄位名。對於 OpenAPI 數據來源，會根據操作的回應結構描述和參數推匯出結構。

#### `availableFunctions(sourceId: String!, schemaName: String = "openapi") → [AvailableTableType!]!`

OpenAPI 數據來源的非 GET 操作（POST、PUT、PATCH、DELETE）。對於非 OpenAPI 數據來源傳回空清單。

#### `crawlSource(path, depth, pattern, recursive, simpleLinks, sameDomain, excludePattern) → CrawlResultType`

在建立數據來源之前，預覽檔案連接器爬取將會發現的內容：檔案、資料表和欄位。僅限 HTTP 的設定（`simpleLinks`、`sameDomain`、`excludePattern`）在本機、S3、FTP 和 SFTP 根目錄下會被忽略。

#### `suggestTableAlias(tableName: String!, domainId: String!, sourceId: String!) → String!`

傳回在 `domainId` 中從 `sourceId` 註冊 `tableName` 時應使用的別名。當不存在衝突時傳回一個普通的 snake-case 別名，當有效名稱已被同一網域中的另一數據來源佔用時傳回一個帶數據來源前綴的別名（`sqlite_b_orders`）。

---

### 資料表 {: #tables }

#### `tables → [RegisteredTableType!]!`

所有已註冊的資料表，各自帶有完整的欄位清單。回應中的欄位可見性遵從呼叫者的 `table_registration` 能力：`canDeployToDb` 取決於呼叫者是否持有該權限。

每個 `RegisteredTableType` 都暴露計算得出的子欄位：

- **`refreshPolicySummary → RefreshPolicySummaryType`** —— 以純文字形式呈現的有效重新整理/服務策略，由伺服器端從引擎所使用的同一個規劃器解析派生。啟動期間傳回 `null`。
- **`graphqlFieldName → String`** —— 該資料表在已編譯的數據平面結構描述中的欄位名稱，使數據產品面板無需重新實作命名演算法即可建構可執行的範例。
- **`dqDataset → String`** —— 該資料表作為一個數據品質契約數據集，採用檢查器所掃描的形式。
- **`productId → String`** —— 該資料表所屬的數據產品。DQ 檢查器資料表繼承其契約所掃描資料表的產品。

#### `refreshPolicyPreview(...) → RefreshPolicySummaryType`

為*草稿*（尚未儲存）的資料表設定項預覽有效的重新整理/服務摘要，使表單頂部的摘要隨欄位變化而更新，而不持久化任何內容。派生方式與上面的 `refreshPolicySummary` 相同。

參數：`sourceId`、`domainId`、`schemaName`、`tableName`、`cacheTtl`、`replicate`、`loadProtected`、`offPeakWindow`、`offPeakTz`、`changeSignal`。

#### `columnDependents(tableId: String!, renamed: [String!], removed: [String!]) → [ColumnDependentsType!]!`

待處理的別名重命名或欄位刪除將破壞的構件。僅供參考：管理 UI 會在儲存前顯示此資訊，由管理員決定。必須在*儲存之前*呼叫，因為依賴項是針對該欄位目前所持有的暴露名稱編寫的。

#### `embeddingEstimate(sourceId: String!, schemaName: String!, tableName: String!, columns: [String!]!) → EmbeddingEstimateType!`

為這些欄位的文字建立嵌入需要多少開銷。每個欄位都給出其文字數量和大致的權杖數。答案還給出模型的處理速度、設定了價格時的價格，以及文字所送往的服務。`status` 說明這些行是已計數、已估算還是未讀取。需要 `table_registration`。

#### `tableAccess(tableId: Int!, role: String!) → TableAccessType!`

`role` 到達已註冊資料表的各種方式，每一種都可直接複製：`graphql`（查詢其前幾列的查詢）、`sql`（SQL 用戶端執行的語句）、`pgwire`（該用戶端的連線字串）、`rest`（REST 讀取）和 `mcp`（`run_sql` 工具呼叫），以及 `draft`（資料表為草稿時為 true）。每個名稱都來自該角色已編譯的結構描述。pgwire 監聽器未啟動時 `pgwire` 為 null，REST 介面未掛載時 `rest` 為 null。當部署沒有指定公開來源（`mail.base_url`）時，兩者都為 null。呼叫者必須持有 `role`，或持有 `access_config`。以逗號分隔的一組角色會被視為它們的元角色，與 `compileQuery` 的讀法相同。該角色的結構描述不提供的資料表會被拒絕。草稿只提供給在草稿所屬網域中持有資料表註冊權的角色（由角色本身、其繼承的角色，或元角色的成員持有，與權利的持有方式相同）；org_admin 在每個網域中都持有該權。對任何其他角色，草稿會像其他任何不提供的資料表一樣被拒絕。

---

### 關係 {: #relationships }

#### `relationships → [RelationshipType!]!`

所有使用者定義的關係（不包括自動產生的 `gql_auto__` 條目以及 ERD 使用的合成 `meta:%` 條目）。

#### `allRelationships → [RelationshipType!]!`

與 `relationships` 相同，但包含 `meta:%` 合成條目。供圖形 ERD 使用，它需要顯示每一條邊，包括資料表與中繼資料註冊資料表之間的隱式 `HAS_TABLE` 連結。

每個 `RelationshipType` 暴露：

- **`autoSuggested → Boolean`** —— 該關係是否由外鍵分析建議（`id` 以 `fk__` 開頭）。
- **`physicalName → String`** —— 該關係的 API 名稱，在介面中顯示為 API 名稱：REST 和 JSON:API 的 `?include=` 以及 gRPC 的 include 所接受的名稱。普通 SQL 不使用關係名稱。由伺服器端派生；用戶端不得音譯 GraphQL 別名。

---

### 網域、角色與使用者 {: #domains-roles-users }

#### `domains → [DomainType!]!`

目前組織租戶資料庫中的所有網域。租戶資料庫在結構描述層面是隔離的，因此某個組織管理員的網域清單只包含其組織的行。

#### `roles → [RoleType!]!`

呼叫者可見的角色。管理員可以看到每個角色；非管理員只能看到沒有 `org_id` 的角色，或屬於其組織的角色。

#### `resolveOwners(refs: [String!]!) → [UserSummaryType!]!`

將角色 ID 或使用者 ID 解析為具體使用者。用於將 `DataProduct.ownerRole`、`Domain.steward` 和 `Column.visibleTo` 展開為人類可讀的清單。未知引用會原樣回顯，以便 UI 顯示原始 ID 而不是空白。

---

### RLS 規則 {: #rls-rules }

#### `rlsRules → [RLSRuleType!]!`

所有行層級安全規則。底層儲存庫會在邊界處解密 `filterExpr`。

---

### 數據產品 {: #data-products }

#### `dataProducts → [DataProductType!]!`

所有數據產品。需要 `data_product_read` 能力。

---

### 標籤 {: #tags }

#### `tags → [TagType!]!`

所有標籤定義，包括每個標籤允許的參數值。

#### `tagAssignments → [TagAssignmentType!]!`

跨數據來源、資料表、欄位和關係的所有標籤分配。

---

### 具體化檢視 {: #materialized-views }

#### `mvList → [MVType!]!`

所有具體化檢視及其執行時狀態：啟用/停用、上次重新整理時間戳記、資料欄位數和上次錯誤。

---

### 快取 {: #cache }

#### `cacheStats → CacheStatsType`

快取統計資訊。設定了 Redis 時傳回帶有完整執行指標的 `storeType: "redis"`，其中包括 `skippedWrites`，即因 Redis [沒有空間](configuration.md#size-redis-for-large-graphql-answers)而略過的快取寫入；使用內嵌 fakeredis 儲存時傳回 `storeType: "memory"`；未設定快取時傳回 `storeType: "noop"`。

#### `cacheTableStats → [CacheTableStatType!]!`

每張資料表已快取條目的計數。未設定快取儲存時為空。

#### `hotTables → [HotTableStatType!]!`

Provisa 正在保留副本的資料表，分為兩個層級：`hot`（鏡像到回應儲存中以供 JOIN 內聯）和 `warm`（作為 Iceberg 副本落地）。一張資料表最多處於一個層級中。

#### `materializeStoreInfo → MaterializeStoreInfoType`

持久化物化儲存的身份資訊：引擎名稱、儲存 DSN 引用、具體化檢視數量，以及該儲存是否為執行個體本機儲存（如 DuckDB 或 SQLite 這類本機檔案，意味著負載平衡器背後的每個執行個體都保留自己的副本）。

---

### 系統健康狀態 {: #system-health }

#### `systemHealth → SystemHealthType`

引擎連線狀態、工作程序池計數、中繼資料資料庫連線池狀態、快取模式，以及每個協定監聽器（pgwire、gRPC、Arrow Flight、Bolt）的存活狀態。

```graphql
query {
  systemHealth {
    engineConnected engineWorkerCount engineActiveWorkers
    metadataPoolSize metadataPoolFree metadataDialect
    cacheMode cacheConnected mvRefreshLoopRunning
    protocols { name status port }
  }
}
```

---

### 排程工作 {: #scheduled-tasks }

#### `scheduledTasks → [ScheduledTaskType!]!`

來自設定的排程觸發器及其執行時狀態。每個條目攜帶其 cron 運算式、`kind`（`webhook` 或 `sql`）、目前是否啟用、上次執行時間戳記（始終為 `null`；由排程器追蹤），以及來自 APScheduler 的下次計劃執行時間。

#### `textEmbeddings(tableId: Int) → [TextEmbeddingType!]!`

提供給呼叫者的每個 `natural_language` 欄位的嵌入，或一張資料表中這些欄位的嵌入：狀態、已處理的文字數與總數、服務拒絕的文字、速度、剩餘時間、最近一次完成的執行及其加入、更改和移除的內容、模型、服務，以及失敗執行的錯誤。`canManage` 說明呼叫者是否可以執行或暫停它們。

---

### 數據品質 {: #data-quality }

#### `dqContractParse(checker: String!, contractText: String!) → DqContractType`

將原始契約文字解析為建構面板中可編輯的行。每次編輯都會呼叫；解析失敗會以 `error` 形式傳回，而不是作為 GraphQL 錯誤傳回，因為操作員輸入過程中出現半成品文字是正常情況。

#### `dqCheckCatalog(checker: String!, dataset: String!) → DqCheckCatalogType`

`checker` 提供的檢查項，限定在 `dataset` 的欄位範圍內。該數據集是契約的觀測目標，其解析方式與掃描器的解析方式相同，因此所提供的檢查項與檢查器實際會看到的欄位相匹配。

#### `dqCheckDefinition(checker: String!, check: DqCheckBuildInput!) → DqCheckDefinitionType`

來自面板編輯器的某一項檢查的文字。放在伺服器端是因為該方言只有一種實作；透過建構器建立的檢查和手工輸入的檢查必須無法區分。

#### `dqContractBuild(checker: String!, dataset: String!, checks: [DqCheckInput!]!) → DqContractTextType`

將編輯後的檢查行序列化回契約文字。是 `dqContractParse` 的逆操作。放在伺服器端出於同樣的原因：面板不能產生檢查器會拒絕的文字。

---

### 數據來源預覽 {: #source-previews }

#### `neo4jPreview(sourceId: String!, cypher: String!) → QueryPreviewType`

預覽 Neo4j 數據來源上的 Cypher 投影：最多五行以及註冊將攜帶的欄位類型。失敗會以 `error` 形式傳回。

#### `sparqlPreview(sourceId: String!, query: String!) → QueryPreviewType`

預覽 SPARQL 數據來源上的 SPARQL SELECT：最多五行，所有欄位均為文字形式。

---

### Kaggle

#### `kaggleTokenValid(token: String!) → Boolean!`

針對 Kaggle API 的即時檢查。只有當權杖透過身分驗證時才傳回 `true`。為 Kaggle 數據來源表單中的權杖關卡步驟提供支援。

#### `kaggleDatasets(token: String!, query: String = "", page: Int = 1) → [KaggleDatasetType!]!`

搜尋 Kaggle 完整的公共數據集目錄。受權杖限制。

---

### 日曆 {: #calendars }

#### `calendars → [CalendarType!]!`

所有已註冊的快照邊界日曆版本。為快照計劃設定選擇器提供數據，並確認週期性具體化檢視可以引用哪些日曆。

---

### 指標 {: #metrics }

#### `metrics → [MetricType!]!`

所有受治理的指標定義。源自事實資料表的指標攜帶 `fromFact`。

---

### 結構描述版本 {: #schema-version }

#### `schemaVersion → String!`

目前結構描述狀態（網域、資料表 ID、關係 ID）的 SHA-256 雜湊值。Apollo 用戶端從 `X-Schema-Version` 回應標頭中讀取此值，並在其推進時重新取得所有使用中的查詢。

---

### AI 助手 {: #ai-helpers }

#### `generateTableDescription(tableId: String, sourceId: String, schemaName: String, tableName: String, columns: [String!], domainId: String, domains: [String!]) → String!`

使用設定的 LLM 為資料表產生一到兩句話的描述。以兩種方式之一指名資料表：

- 只給 `tableId`，用於已註冊的資料表。
- 一併給出 `sourceId`、`schemaName`、`tableName` 和 `columns`，用於尚未註冊的資料表。建立資料表期間，註冊資料表表單和資料表編輯器會送出這些。

任何其他參數組合都會被拒絕，訊息會指出所給出或缺少的參數。呼叫者需要 `table_registration`，並且必須能讀取數據來源：向指定網域開放的數據來源，可由能到達其中一個網域的呼叫者讀取。與任何已註冊資料表都不符的 `tableId` 會傳回說明性訊息。

`domains` 是網域篩選器的選擇；當選中部分網域而未選中其他網域時，UI 會傳送它。資料表所在的網域必須是其中之一，並且是呼叫者可以存取的網域，否則請求會被拒絕，不會向模型傳送任何內容。對於尚未註冊的資料表，`domainId` 指明它將註冊到的網域；給出 `domains` 時必須提供它。

#### `generateColumnDescription(columnName: String!, tableId: String, sourceId: String, schemaName: String, tableName: String, columns: [String!], domainId: String, domains: [String!]) → String!`

使用設定的 LLM 為單一欄位產生一句話的描述。資料表的指名方式與 `generateTableDescription` 相同，適用同樣的權限。提示會列出資料表的其他欄位，取自 `columns`，或在給出 `tableId` 時取自已註冊資料表的欄位。

---

### 建立請求 {: #creation-requests }

#### `creationRequests → [CreationRequestType!]!`

待處理的建立請求，對持有相應建立能力的呼叫者可見。當沒有 `create_relationship` 或 `create_view` 的成員提交一項需要權利持有者批准的請求時使用。關係請求向其 `create_relationship` 權利覆蓋其源資料表或目標資料表所在網域的使用者顯示，也向提出請求的使用者顯示。

### 審批掛鈎 {: #approval-hook }

#### `approvalHook → ApprovalHookStatusType!`

[審批掛鈎](security.md#abac-approval-hook)是否生效（`configured`），以及其範圍是否為每張已註冊的資料表（`coversAll`）。資料表和數據來源的表單會在審批旗標旁邊顯示這一點。需要 `table_registration` 或 `source_registration`。

---

## 變更 {: #mutations }

### 數據來源 {: #sources_1 }

#### `createSource(input: SourceInput!) → MutationResult`

註冊新的數據來源。已存在的 id 會在定義檢查之後、準備或寫入任何內容之前被拒絕（`schema.source_id_taken`）；數據來源透過 `updateSource` 修改。儲存前測試連線。被拒絕的數據來源不會在儲存中留下記錄。將憑證存入組織的密鑰庫並記錄引用；明文從不進入資料庫。 需要 `source_registration` 能力。

#### `updateSource(input: SourceInput!) → MutationResult`

更新已有數據來源的連線參數、描述和設定，然後在其綁定的引擎上重新準備它、重建 schema 並協調其已載入的資料表，使在一個引擎下儲存的數據來源能由之後切換到的引擎提供服務。對檔案/SharePoint 數據來源斷開並重新掛載 pgwire 端點，使路徑變更立即生效。省略的 `approvalHook` 保留已儲存的旗標；null 會被拒絕（`schema.source_setting_null`）。需要 `source_registration`。

#### `deleteSource(id: String!) → MutationResult`

移除一個數據來源及其保管庫條目。刪除引擎目錄並重建結構描述。

#### `renameSource(oldId: String!, newId: String!) → MutationResult`

重命名數據來源 id。由另一個數據來源擁有的新 id 會被拒絕（`schema.source_id_taken`），且不寫入任何內容；將數據來源重命名為其自身的 id 不會改變任何內容。

#### `updateSourceCache(sourceId: String!, cacheEnabled: Boolean!, cacheTtl: Int) → MutationResult`

為一個數據來源啟用或停用查詢結果快取，並以秒為單位設定 TTL。

#### `updateSourceReplicate(sourceId: String!, replicate: Int) → MutationResult`

設定數據來源的資料表何時從其副本提供服務：`null` Default、`-1` Never、大於 0 的 `N`：一旦資料表在一個間隔內超過 N 條受治理語句、`0` Always。沒有自身值的資料表繼承它。如果會把 `load_protected` 與 `-1` 組合，或讓它所複製的 `ttl` 資料表沒有 `cache_ttl`，則被拒絕。需要 `source_registration`。

#### `updateSourceLoadProtection(sourceId, loadProtected, offPeakWindow, offPeakTz) → MutationResult`

將一個數據來源標記為受負載保護（僅按計劃重新整理）。至少需要一個關卡——非高峰時段窗口、快取 TTL 節奏，或探測式變更信號——否則呼叫失敗。

#### `updateSourceNaming(sourceId: String!, gqlNamingConvention: String) → MutationResult`

設定按數據來源的 GraphQL 命名約定。

#### `updateSourceAllowedDomains(sourceId: String!, allowedDomains: [String!]!, approvalHook: Boolean) → MutationResult`

設定哪些網域可以使用該數據來源（空清單 = 不受限制），並在給出 `approvalHook` 時，設定其資料表是否需要[審批掛鈎](security.md#abac-approval-hook)的批准。需要 `source_registration`。

#### `stageKaggleDataset(token, owner, ref, idPrefix) → KaggleStageResultType`

下載並解壓一個 Kaggle 數據集到本機磁碟。傳回暫存目錄路徑；呼叫者隨後建立一個指向該目錄的 `files` 類型數據來源。攜帶 SQLite 的壓縮包會被整體拒絕。需要 `source_registration`。

#### `refreshKaggleSource(sourceId: String!, token: String!) → MutationResult`

原地重新取得一個源自 Kaggle 的數據來源的數據集。如果 Kaggle 上沒有比磁碟上更新的內容，則跳過下載。需要 `source_registration`。

#### `refreshSourceStatistics(sourceId: String!) → MutationResult`

對某數據來源的所有已註冊資料表執行 `ANALYZE`。改善聯邦查詢的連線順序和廣播決策。

---

### 資料表 {: #tables_1 }

#### `registerTable(input: TableInput!) → MutationResult`

將一張新資料表（或檢視）註冊到某個網域中，並在一個交易中套用輸入攜帶的每項設定，其中包括 `gqlNamingConvention`、`roleTtl`、`replicate`、`writeGrants`、`cacheTtl`、`pagination`、`region`、`rowRules` 和 `draft`：任何一項被拒絕，就不會註冊任何內容。需要 `table_registration` 能力以及目標網域的成員身份；攜帶 `writeGrants` 亦需要該網域的 `masking_config`。缺少 `create_relationship` 能力而提交檢視的呼叫者，會被加入待權限持有者批准的建立請求佇列。

#### `registerTables(inputs: [TableInput!]!) → [TableRegistrationOutcome!]!`

一次操作註冊多張資料表。每個輸入都由 `registerTable` 註冊，權限和檢查與單獨註冊相同。每個結果會指出它的資料表（`tableName`），並帶有該資料表註冊的回應（`result`）。被某項檢查拒絕的資料表，其結果就是該拒絕，而 `registerTables` 仍會註冊其他資料表。

#### `updateTable(input: TableInput!) → MutationResult`

更新一張現有資料表的別名、描述、欄位中繼資料、具體化檢視設定、即時投遞設定，以及輸入攜帶的設定（`gqlNamingConvention`、`roleTtl`、`replicate`、`writeGrants`、`cacheTtl`、`pagination`、`region`、`rowRules`、`approvalHook`、`draft`），在一個交易中完成，因此任何一項被拒絕，就不會儲存任何內容。資料表或其某個欄位省略的設定保留其已儲存的值。null 或空清單會清除它；對不能為空的設定（`enableAggregates`、`materialize`、`approvalHook`）使用 null 會被拒絕（`schema.table_setting_null`）。需要 `table_registration`。

輸入帶有讀取該資料表時的 `version`（`tables` 的 `version` 欄位）。如果更新沒有指明版本（`schema.version_missing`），或該資料表自那個版本以來已有變更（`schema.version_stale`，其 `params.changed` 指明變更的內容），更新會被拒絕，不儲存任何內容。資料表的寫入授權有變更時，只會拒絕帶有 `writeGrants` 的更新。答案的 `params.version` 是下一次更新要傳送的版本。

#### `deleteTable(id: Int!) → MutationResult`

刪除一張已註冊的資料表。在刪除前查找該資料表所屬的網域以進行網域關卡檢查。

#### `updateTableCache(tableId: Int!, cacheTtl: Int) → MutationResult`

覆蓋單張資料表的快取 TTL。

#### `updateTableReplicate(tableId: Int!, replicate: Int) → MutationResult`

設定單張資料表何時從其副本提供服務。`null` = 繼承數據來源的值。取值與拒絕情形同 `updateSourceReplicate`。需要 `table_registration`。

#### `updateTableLoadProtection(tableId, loadProtected, offPeakWindow, offPeakTz) → MutationResult`

覆蓋單張資料表的負載保護設定。`loadProtected` 為 `null` 時繼承數據來源預設值。驗證有效的（資料表 → 數據來源）關卡組合。

#### `updateTableNaming(tableId: Int!, gqlNamingConvention: String) → MutationResult`

設定按資料表的 GraphQL 命名約定。

#### `deployViewToDb(tableId: Int!) → MutationResult`

將一個虛擬 Provisa 檢視提升為其底層原生數據來源上的真實資料庫檢視。

#### `forceRegen(tableId: Int!, reason: String!) → MutationResult`

按需重新計算一張資料表的落地行，繞過正常的變更關卡。`reason` 是必需的審計註釋。對於即時聯邦資料表（沒有落地行）會被拒絕。

#### `invalidateFileSource(tableId: Int!) → MutationResult`

強制一張 SQLite 檔案連接器資料表在下一次存取時從磁碟重新同步。

#### `registerEntity(input: EntityInput!) → MutationResult`

註冊維度/中心實體的語法糖。降級為一個（在歷史化時為雙時態的）具體化檢視，並呼叫 `registerTable`。

#### `registerFact(input: FactInput!) → MutationResult`

註冊星型結構描述事實資料表的語法糖。降級為一個聚合具體化檢視，建立維度關係，並將事實度量自動註冊為受治理的指標。

---

### 關係 {: #relationships_1 }

#### `createRelationship(input: RelationshipInput!) → MutationResult`

建立關係。檢查看的是源資料表所在的網域（而非目標資料表）。跨網域的邊以 `needsReview: true` 儲存。沒有 `create_relationship` 的呼叫者會作為建立請求排隊。junction（多對多）邊要求鍵清單長度相同。在寫入任何內容之前拒絕：已存在的 id（`schema.relationship_id_taken`）；無法解析到任何已註冊資料表或解析到多張資料表的資料表名稱（`schema.relationship_unknown_source`、`_target`、`_junction`、`schema.relationship_ambiguous_table`）；已被同一源資料表的另一個關係佔用的 Cypher 或 GraphQL 別名（`schema.relationship_alias_taken`、`schema.relationship_graphql_alias_taken`）。資料表以其虛擬名稱指定：有別名時即為其別名。

#### `updateRelationship(input: RelationshipInput!) → MutationResult`

以與 `createRelationship` 相同的檢查修改已有關係。不屬於任何關係的 id 會被拒絕（`schema.relationship_not_found`）。修改需要該權利本身；它從不作為請求排隊。

在屬性和類之間重新安置鍵欄位的儲存操作可能會去掉這些欄位上的 `pii`。這時它會以 `tag.move_loses` 被拒絕，`params.columns` 會列出每個欄位失去（`loses`）和獲得（`gains`）的標籤。重新儲存時用 `confirmTagLoss` 列出每個遺失的標籤，或用 `carryTags: true` 把它們放到每個欄位要去的術語上。

#### `deleteRelationship(id: String!, confirmTagLoss: [String!], carryTags: Boolean) → MutationResult`

按 ID 刪除一個關係並重建結構描述。會重新安置鍵欄位的刪除操作接受與儲存相同的 `confirmTagLoss` 和 `carryTags`。

---

### 網域 {: #domains }

#### `createDomain(input: DomainInput!) → MutationResult`

建立網域。已存在的 id 會被拒絕（`schema.domain_id_taken`）。保留的段名（`tables`、`relationships` 及其他 URI 路徑段）會被拒絕，通配符字面量 `*` 也會被拒絕。需要 `org_settings` 能力。

#### `deleteDomain(id: String!) → MutationResult`

刪除一個網域。需要 `org_settings`。

#### `updateGqlNamingConvention(convention: String!) → MutationResult`

設定全局 GraphQL 命名約定，併為所有角色重建結構描述。只接受已識別的約定名稱。

---

### 角色 {: #roles }

#### `createRole(input: RoleInput!) → MutationResult`

建立一個角色，帶有能力、網域存取、可選的請求限制和可選的父角色。驗證父角色存在且父鏈中沒有環。定義檢查之後，已存在的 id 會被拒絕（`schema.role_id_taken`）。需要 `user_management`。

#### `updateRole(input: RoleInput!) → MutationResult`

以與 `createRole` 相同的檢查修改已有角色。不屬於任何角色的 id 會被拒絕（`schema.role_not_found`）。重新定義角色是在它所覆蓋的每個網域中的操作。

#### `deleteRole(id: String!) → MutationResult`

刪除一個角色。如果其他角色繼承自它則失敗；請先重新指定它們的父級。需要 `user_management`。

---

### RLS 規則 {: #rls-rules_1 }

#### `upsertRlsRule(input: RLSRuleInput!) → MutationResult`

建立或更新一條行層級安全規則。過濾運算式會在儲存時針對目標資料表或網域的欄位進行驗證，因此管理員無法查詢的規則會連同原因一起被拒絕，而不是在查詢時悄然失敗。需要 `masking_config`。

目標是互斥的：為資料表級規則設定 `tableId`，為網域級規則設定 `domainId`，或為追蹤的函數/webhook 設定 `actionName`。

#### `deleteRlsRule(roleId, tableId, domainId, actionName) → MutationResult`

刪除一條 RLS 規則。需要 `masking_config`。

---

### 數據產品 {: #data-products_1 }

#### `createDataProduct(input: DataProductInput!) → MutationResult`

建立數據產品。已存在的 id 會被拒絕（`schema.data_product_id_taken`）。需要 `data_product_rw` 能力。

#### `updateDataProduct(input: DataProductInput!) → MutationResult`

修改已有數據產品。不屬於任何產品的 id 會被拒絕（`schema.data_product_not_found`）。需要 `data_product_rw`。

#### `deleteDataProduct(id: String!) → MutationResult`

刪除一個數據產品。需要 `data_product_rw`。

---

### 標籤 {: #tags_1 }

#### `createTag(input: TagInput!) → MutationResult`

建立標籤定義。已存在的 id 會被拒絕（`schema.tag_id_taken`）。系統標籤和派生標籤不能被重新定義。`appliesTo` 必須是 `["source", "domain", "table", "column", "relationship", "command", "command_column", "product", "term", "rls_rule", "role", "metric", "agent", "document", "section"]` 的非空子集。

#### `updateTag(input: TagInput!) → MutationResult`

以與 `createTag` 相同的檢查修改已有標籤定義。不屬於任何標籤的 id 會被拒絕（`schema.tag_not_found`）。

#### `deleteTag(id: String!) → MutationResult`

刪除一個標籤。拒絕刪除系統標籤和派生標籤。

#### `assignTag(input: TagAssignmentInput!) → MutationResult`

將一個標籤分配給數據來源、資料表、欄位、關係或命令。強制執行該標籤的欄位策略（`reason_policy`、`expires_policy`），對於參數化標籤，還會根據標籤允許的清單檢查參數值。

`pii` 亦可以加在詞彙表的術語上，這樣具有該含義的每個欄位都會帶上這個標籤，包括日後登記的欄位。設定 `objectType: "term"` 和 `termId`：

```graphql
mutation { assignTag(input: {tagId: "pii", objectType: "term", termId: 12}) { success code params } }
```

在欄位上，`alsoTerm: true` 會改為把標籤加在該欄位的術語上。結果中的 `params.covers` 說明標籤涵蓋多少欄位：對於欄位，是它的術語持有的其他欄位數；對於術語，是它持有的欄位數。以下情況會被拒絕：術語上的非 `pii` 標籤（`tag.not_on_terms`）、不是屬性的術語（`tag.term_not_property`）、草稿術語（`tag.term_not_live`，「定義 *術語* 後才能標記」），以及使用 `alsoTerm` 時的鍵欄位（`tag.key_column`）或沒有術語的欄位（`tag.column_has_no_term`）。直接標記的欄位需要提供原因。

#### `unassignTag(input: TagAssignmentInput!) → MutationResult`

移除一個標籤分配，亦可從術語上移除（`objectType: "term"`、`termId`）。從一個透過其術語帶有 `pii` 的欄位上移除該標籤會被拒絕（`tag.inherited_from_term`）。請取消該術語的標記，或者把該欄位移到與其內容相符的術語上。

#### `upsertTagParamValue(input: TagParamValueInput!) → MutationResult`

為一個參數化標籤添加或重新描述一個允許的參數值。允許值清單是封閉的：每次分配都必須命名其中的一個值。

#### `deleteTagParamValue(tagId: String!, value: String!) → MutationResult`

移除一個允許的值。只要仍有分配攜帶該值，就會被拒絕，因為那些分配將命名一個該清單已不再接受的類型。

---

### 指標 {: #metrics_1 }

#### `createMetric(input: MetricInput!) → MutationResult`

建立受治理的指標定義。已存在的名稱會被拒絕（`schema.metric_name_taken`）。運算式必須能被 sqlglot 解析，且至少包含一個聚合函數。會重新建立所有引用此指標的、由指標組成的檢視。需要 `table_registration`。

#### `updateMetric(input: MetricInput!) → MutationResult`

以與 `createMetric` 相同的檢查替換已有指標的定義。不屬於任何指標的名稱會被拒絕（`schema.metric_not_found`）。儲存需要新運算式和被替換定義的網域。

#### `deleteMetric(name: String!) → MutationResult`

刪除一個受治理的指標。重建結構描述。需要 `table_registration`。

---

### 日曆 {: #calendars_1 }

#### `createCalendar(input: CalendarInput!) → MutationResult`

建立或替換一個帶版本的快照邊界日曆。透過在持久化之前構造記憶體中的 `Calendar` 來驗證。在未知的基礎系統、錯誤的時區或錯誤的財年錨點上會失敗。

#### `deleteCalendar(name: String!) → MutationResult`

刪除一個日曆（所有版本）。當任何具體化檢視引用它時會被拒絕。

---

### 具體化檢視 {: #materialized-views_1 }

#### `refreshMv(mvId: String!) → MutationResult`

觸發一次具體化檢視的手動重新整理。當具體化檢視一致性模式為 `shared` 時會在整個叢集範圍內協調。

#### `toggleMv(mvId: String!, enabled: Boolean!) → MutationResult`

啟用或停用一個具體化檢視。

---

### 快取 {: #cache_1 }

#### `purgeCache → MutationResult`

清除所有快取的查詢結果。

#### `purgeCacheByTable(tableId: Int!) → MutationResult`

清除單張資料表的快取結果。

---

### 排程工作 {: #scheduled-tasks_1 }

#### `createScheduledTask(id, name, cron, kind, webhookName, argsJson, sql) → MutationResult`

建立一個排程觸發器——webhook 呼叫或 SQL 語句——並在 APScheduler 中即時註冊它。`kind` 為 `"webhook"` 或 `"sql"`。

#### `deleteScheduledTask(taskId: String!) → MutationResult`

從設定和即時排程器中移除一個排程觸發器。

#### `toggleScheduledTask(taskId: String!, enabled: Boolean!) → MutationResult`

在設定檔中啟用或停用一個排程工作。

#### `runTextEmbedding(tableId: Int!, columnName: String!) → MutationResult`

在背景啟動該欄位嵌入的重新整理。該欄位暫停時會被拒絕。需要在資料表所在的網域中擁有 `table_registration`。

#### `pauseTextEmbedding(tableId: Int!, columnName: String!) → MutationResult`

暫停該欄位的嵌入，並停止正在進行的執行。暫停狀態在重新啟動之後仍然保留。需要在資料表所在的網域中擁有 `table_registration`。

#### `resumeTextEmbedding(tableId: Int!, columnName: String!) → MutationResult`

恢復該欄位已暫停的嵌入並執行它們。需要在資料表所在的網域中擁有 `table_registration`。

---

### 數據品質 {: #data-quality_1 }

#### `dryRunDqContract(sourceId: String!, contractText: String!) → DqDryRunType`

針對即時表執行一個契約，並傳回結果而不落地任何內容。之所以是一個變更而不是查詢，是因為它會產生一次真實的掃描成本。它所驗證的是數據集識別符是否能解析為操作員所指的受治理的資料表。

#### `runDqCheckNow(schemaName: String!, tableName: String!) → MutationResult`

立即觸發某個檢查器資料表的輪詢任務。以正常方式落地行，因此結果會持久化，並且 DQ 歷史會顯示新的掃描。

---

### 結構描述維護 {: #schema-maintenance }

#### `rebuildSchemas → MutationResult`

從資料庫狀態重建記憶體中的結構描述。在外部資料庫發生變更後很有用。

---

### 建立請求 {: #creation-requests_1 }

#### `approveCreationRequest(requestId: Int!) → MutationResult`

批准一項建立請求：規則、拒絕情形和管理記錄記錄與 `POST /admin/creation-requests/{id}/approve` 相同。請求者不能批准自己的請求，同一使用者的批准只計一次。使請求計數完成的批准會建立請求所要求的內容；若由它完成建立，`params.status` 為 `executed`，否則為 `pending`，`params.waitingOn` 列出關係請求仍在等待的網域。

#### `executeCreationRequest(requestId: Int!) → MutationResult`

透過直接變更所用的同一程式碼，執行已獲得批准的建立請求：關係、檢視、資料表、數據來源或 webhook。在請求所需的批准（一個，關係為兩個）由請求者以外的使用者給出之前，以 `requests.approvals_incomplete` 拒絕；關係請求在其涉及的每個網域都有批准者之前，還會以 `requests.waiting_on_domains` 拒絕。批准透過 `POST /admin/creation-requests/{id}/approve` 給出，使計數完成的批准會執行建立，因此此變更用於重試失敗的建立。失敗的建立會讓請求保持待處理，並以其自身的錯誤代碼應答。

#### `rejectCreationRequest(requestId: Int!, reason: String!) → MutationResult`

以可操作的原因從佇列中拒絕一項請求。`reason` 為必填。關係請求可由任何本可以批准它的使用者拒絕。其他任何類型的請求，其請求者可以撤回；這會作為撤回記入管理記錄。

---

### 查詢編譯 {: #query-compilation }

#### `compileQuery(input: CompileQueryInput!) → [CompileQueryResult!]!`

針對某個角色的結構描述編譯一個數據平面 GraphQL 查詢，並傳回完整的路由決策：語義 SQL、引擎 SQL、直接 SQL、路由、強制執行中繼資料（已應用的 RLS 過濾器、被排除的欄位、已應用的遮罩），以及編譯後的 Cypher。查詢中每個根欄位傳回一個結果。

```graphql
mutation {
  compileQuery(input: {
    role: "analyst"
    query: "{ orders { id customer_id total } }"
  }) {
    sql
    semanticSql
    engineSql
    route
    routeReason
    enforcement {
      rlsFiltersApplied
      columnsExcluded
      maskingApplied
    }
  }
}
```

`CompileQueryInput` 欄位：

| 欄位 | 類型 | 說明 |
|-------|------|-------------|
| `query` | `String!` | 要編譯的數據平面 GraphQL 查詢 |
| `role` | `String!` | 要針對哪個角色的結構描述編譯 |
| `variables` | `JSON` | 變數綁定 |
| `flatSql` | `Boolean` | 傳回單一扁平化的 SQL 字串，而不是語義/引擎一對 |
| `flatCypher` | `Boolean` | 扁平化 Cypher 輸出 |
| `nodeOnlyCypher` | `Boolean` | 產生僅含節點的 Cypher（不含邊模式） |

---

## 關鍵輸入類型 {: #key-input-types }

### `SourceInput`

| 欄位 | 類型 | 說明 |
|-------|------|-------|
| `id` | `String!` | 數據來源識別符 |
| `type` | `String!` | 連接器類型（例如 `postgres`、`files`、`openapi`） |
| `host` | `String` | |
| `port` | `Int` | |
| `database` | `String` | |
| `username` | `String` | |
| `password` | `String` | 明文或 `${secret:NAME}` 引用 |
| `path` | `String` | 檔案/CSV 數據來源的檔案系統路徑 |
| `federationHintsJson` | `String` | 用於數據儲存庫附加項的 JSON 物件（Snowflake 儲存庫/角色、Databricks http_path） |
| `changeSignal` | `String` | `ttl` \| `probe` \| `ttl_probe` |
| `loadProtected` | `Boolean` | 僅按計劃重新整理 |
| `offPeakWindow` | `String` | `HH:MM-HH:MM` 維護窗口 |
| `offPeakTz` | `String` | IANA 時區 |
| `cdc` | `SourceCdcConfigInput` | Kafka CDC 傳輸設定，包括如何存取其 schema registry（參見 [Schema registry 身分驗證](subscriptions.md#schema-registry-authentication)）。`schemaRegistryPassword` 和 `schemaRegistryToken` 以密鑰庫引用傳回，從不以憑證傳回。 |

### `TableInput`

核心的資料表註冊輸入。基礎欄位之外的關鍵欄位：

| 欄位 | 說明 |
|-------|-------|
| `materialize` | 在物化儲存中落地一份副本 |
| `mvRefreshInterval` | 重新整理間隔（秒） |
| `mvPersist` | `replace` \| `append` \| `upsert` |
| `mvIncremental` | 增量維護 |
| `mvHoldOnFailingChecks` | 檢查失敗時暫停：只要掃描其某個輸入的檢查表最近一次執行失敗，重新整理就會中止，視圖保留上一份副本 |
| `businessKey` | 喺各個版本之間標識同一事物嘅欄；同 `validTime`、`recordedTime` 一齊宣告，三者全有或全無 |
| `validTime` | 儲存業務賦予該記錄嘅日期嘅欄 |
| `recordedTime` | 儲存該版本幾時輸入或修改嘅欄 |
| `mvCalendar` | 快照日曆名稱 |
| `mvGrain` | 快照粒度：`daily`、`weekly`、`monthly`、`annual`，或自定義的 `3WE` / `LFR` |
| `viewSql` | 派生檢視的 SQL |
| `viewMetrics` | 聲明式的、由指標組成的檢視規範——與 `viewSql` 互斥 |
| `computedColumns` | 資料表的[計算欄位](modeling.md#computed-columns)，`[{ name, expression }]`，在儲存時檢查 |
| `freshnessGate` | 每次讀取是否先檢查複本是最新的；`null` 繼承數據來源的值 |
| `dqContract` | YAML/JSON 數據品質契約文字 |
| `queryTemplate` | Neo4j 資料表的 Cypher |
| `live` | SSE/Kafka 推送的即時投遞設定 |
| `discover` | 在註冊時從即時數據來源推斷欄位 |
| `gqlNamingConvention` | 資料表的 GraphQL 命名慣例；`null` 表示繼承。省略時，新資料表繼承，更新則保留已儲存的值 |
| `roleTtl` | 完整的角色對 TTL 清單，`[{ role, ttl }]` |
| `replicate` | 資料表幾時由其副本提供；`null` 繼承數據來源的值 |
| `mdmMapping` | 該資料表是[規範 MDM 對照表](entity-resolution.md#the-canonical-mdm-crosswalk-table)，它指明的每個實體都會讀取它。欠缺其中任何一個欄位的儲存會被拒絕，並指明該欄位 |
| `writeGrants` | 資料表完整的寫入限制集合；需要 `masking_config` |
| `draft` | `false` 發佈該資料表；否則註冊後為草稿 |
| `cacheTtl` | 資料表自身的 Cache TTL；`null` 表示冇自身的 |
| `pagination` | 資料表聲明的分頁；`null` 表示唔聲明 |
| `region` | 資料表數據所在位置；更新時畀出另一個區域會遷移該資料表，檢查方式同 `setTableRegion` 一樣 |
| `rowRules` | 資料表的行規則（`RLSRuleInput`），隨資料表一齊儲存；需要 `masking_config` |

### `RelationshipInput`

| 欄位 | 說明 |
|-------|-------|
| `id` | 關係識別符 |
| `sourceTableId` | 虛擬資料表名稱（若已設定則為別名，否則為資料表名稱） |
| `targetTableId` | 虛擬資料表名稱；對於計算得出的關係為空 |
| `sourceColumn` | 源端的連線欄位 |
| `targetColumn` | 目標端的連線欄位 |
| `cardinality` | `one-to-one` \| `one-to-many` \| `many-to-one` \| `many-to-many` |
| `alias` | Cypher 邊標籤（例如 `WORKS_FOR`） |
| `graphqlAlias` | 源類型上的 GraphQL 欄位名稱 |
| `viaTable` | 多對多邊的聯結資料表名稱 |
| `recordCandidate` | 同時寫入一條 `accepted` 狀態的 relationship_candidates 行 |

---

## 範例：註冊一張資料表 {: #example-registering-a-table }

```graphql
mutation {
  registerTable(input: {
    sourceId: "sales-pg"
    domainId: "sales"
    schemaName: "public"
    tableName: "orders"
    alias: "orders"
    columns: [
      { name: "id", visibleTo: ["public"], isPrimaryKey: true }
      { name: "customer_id", visibleTo: ["public"] }
      { name: "total", visibleTo: ["public"] }
    ]
  }) {
    success
    message
    code
  }
}
```

## 範例：建立一條 RLS 規則 {: #example-creating-an-rls-rule }

```graphql
mutation {
  upsertRlsRule(input: {
    tableId: "orders"
    roleId: "regional-analyst"
    filterExpr: "region = '{{user.region}}'"
  }) {
    success
    message
  }
}
```
