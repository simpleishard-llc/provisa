<!-- markdownlint-disable MD046 -->
<!-- MD046 off: mkdocs-material `===` content-tab bodies are indented, which the linter
     misreads as indented code blocks; the fenced code blocks below are required for rendering. -->

# 數據建模（Entities 與 Facts） {: #data-modeling-entities-facts }

Provisa 提供兩個宣告式原語 `entity` 及 `fact`，涵蓋了構成每個星型模型及每個 Data Vault 的基本構件。宣告規格，Provisa 就會把它精確轉換為您原本需要人手編寫的具體化檢視、雙時態及關係定義。

## Entity 同 Fact 係咩 {: #what-entities-and-facts-are }

**entity** 係源關係嘅一個帶鍵、去重複、可選歷史化嘅投影。你為佢命名、指向一個數據來源、
宣告 entity key 同要保留嘅屬性，並選擇一個歷史模式。Provisa 會撰寫檢視嘅 SQL 並登記該具體化
檢視。當歷史啟用時，該具體化檢視為雙時態。
此時佢將 entity key 宣告為 `business_key`，並附上你指定嘅有效時間欄同記錄時間欄。

**fact** 是一個連到實體鍵的聯結，歸約到宣告的粒度，並帶有彙總量度。Provisa 會寫出一個彙總 MV 查詢（`GROUP BY` 粒度 + 外鍵資料行），並為每個宣告的維度連結註冊一個關係。沒有量度的 fact 是純鍵集合，亦即 Data Vault 的 link 模式。

這兩種構造都是 IR。產生的定義可以在引擎之間遷移而毋須重新建模：在 Oracle 或 Databricks 中具體化，或在 MPP 引擎上保持虛擬。

## 歷史模式 {: #history-modes }

entity 有三種可用模式：

| 模式 | 含義 |
| --- | --- |
| `none` | 僅當前狀態，無歷史。 |
| `scd2` | 追蹤每次變更，以 entity key 為鍵。 |
| `snapshot` | 追蹤每次刷新，以 entity key 為鍵。 |

`scd2` 同 `snapshot` 都保留每個版本，由 Provisa 決定點樣儲存。兩者都需要一個有效時間欄同一個記錄時間欄（`validTime`、`recordedTime`）：業務賦予該記錄嘅日期，以及該版本幾時輸入或修改。[帶歷史的檢視](configuration.md#views-with-history-time-travel)解釋呢兩種時間。

fact 沒有自己的歷史模式；它們在時間上的覆蓋來自下層實體的歷史。

## 度量同匯總 {: #measures-and-aggregations }

度量以 `column:agg` 對嘅形式宣告。支援嘅匯總方式：

`sum` &nbsp;`avg` &nbsp;`min` &nbsp;`max` &nbsp;`count`

預設匯總方式係 `sum`。

## 實例演練：Customer entity + Sales fact {: #worked-example-customer-entity-sales-fact }

### 源表 {: #the-source-tables }

- `raw.customers` —— id、name、region、tier、effective_date、updated_at
- `raw.orders` —— order_id、customer_id、amount、quantity

### 登記 Customer entity {: #register-the-customer-entity }

=== "Admin UI"

    1. 打開 **Tables**，然後按 **+ Model**。
    2. 選擇 **Entity (dimension)**。
    3. 填寫表格：
       - **Name：** `Customer`
       - **Source relation：** `raw.customers`
       - **Domain：** *（你嘅 domain）*
       - **Business key：** `id`
       - **Attributes：** `name, region, tier`
       - **Keep history：** `Bitemporal`
       - **Valid time：** `effective_date`
       - **Recorded time：** `updated_at`
    4. 按 **Create**。

=== "GraphQL API"

    ```graphql
    mutation {
      registerEntity(input: {
        name: "Customer"
        source: "raw.customers"
        domainId: "sales"
        key: ["id"]
        attributes: ["name", "region", "tier"]
        history: "scd2"
        validTime: "effective_date"
        recordedTime: "updated_at"
      }) {
        success
        message
      }
    }
    ```

Provisa 會生成並登記呢個雙時態具體化檢視：

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- registered as a bitemporal MV: business_key ["id"], valid_time effective_date,
-- recorded_time updated_at
```

### 登記 Sales fact {: #register-the-sales-fact }

=== "Admin UI"

    1. 再次按 **+ Model**。
    2. 選擇 **Fact**。
    3. 填寫表格：
       - **Name：** `Sales`
       - **Source relation：** `raw.orders`
       - **Domain：** *（你嘅 domain）*
       - **Grain：** `order_id`
       - **Measures：** `amount:sum, quantity:sum`
       - **Dimensions：** `Customer:customer_id`
    4. 按 **Create**。

=== "GraphQL API"

    ```graphql
    mutation {
      registerFact(input: {
        name: "Sales"
        source: "raw.orders"
        domainId: "sales"
        grain: ["order_id"]
        measures: [
          { column: "amount", agg: "sum" }
          { column: "quantity", agg: "sum" }
        ]
        dimensions: [
          { entity: "Customer", via: "customer_id" }
        ]
      }) {
        success
        message
      }
    }
    ```

Provisa 會生成並登記：

```sql
SELECT "order_id", "customer_id",
       SUM("amount") AS "amount",
       SUM("quantity") AS "quantity"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id"
```

另外仲會登記一個關係：`Sales.customer_id → Customer`（基數：many-to-one）。

## Model 表格（管理介面） {: #the-model-form-admin-ui }

**+ Model** 按鈕出現喺 **Tables** 頁面（提示文字："Model an entity or fact (star schema / Data Vault)"）。㩒佢可以打開 entity/fact 表單。旁邊嘅箭咀會打開一個有三個選項嘅選單：

| 選單項目 | 打開 |
| --- | --- |
| **Entity/Fact** | entity/fact 表單，與㩒 **+ Model** 一樣 |
| **Star Schema** | [星型模型精靈](#the-modeling-wizards) |
| **Data Vault** | [Data Vault 精靈](#the-modeling-wizards) |

每個選項都會喺表列表旁邊嘅詳情面板中打開。

entity/fact 表單頂部嘅分段控制項可以喺 **Entity (dimension)** 同 **Fact** 之間切換。

### Entity 欄位 {: #entity-fields }

| 欄位 | 必填 | 備註 |
| --- | --- | --- |
| Name | 是 | 目錄中嘅具體化檢視名稱 |
| Source relation | 是 | 以點分隔嘅關係，例如 `raw.customers` |
| Domain | 是 | 具體化檢視所屬嘅 domain |
| Entity key | 是 | 以逗號分隔嘅鍵欄位，例如 `id` |
| Attributes | 否 | 以逗號分隔嘅屬性欄位，例如 `name, region, tier` |
| Keep history (Time Travel) | 否 | `Off` 或 `Bitemporal`；預設為 `Off` |
| Valid time | 啟用歷史時 | 儲存業務賦予該記錄嘅日期嘅欄 |
| Recorded time | 啟用歷史時 | 儲存該版本幾時輸入或修改嘅欄 |

### Fact 欄位 {: #fact-fields }

| 欄位 | 必填 | 備註 |
| --- | --- | --- |
| Name | 是 | 目錄中嘅具體化檢視名稱 |
| Source relation | 是 | 以點分隔嘅關係，例如 `raw.orders` |
| Domain | 是 | 具體化檢視所屬嘅 domain |
| Grain | 是 | 以逗號分隔嘅粒度欄位，例如 `order_id` |
| Measures | 否 | 以逗號分隔嘅 `col:agg` 對，例如 `amount:sum, quantity:sum` |
| Dimensions | 否 | 以逗號分隔嘅 `Entity:fk_column` 對，例如 `Customer:customer_id` |

若度量中省略咗 `agg`（例如寫 `amount` 而唔係 `amount:sum`），預設為 `sum`。

## 建模精靈 {: #the-modeling-wizards }

如果你習慣用星型模型或 Data Vault 思考，就毋須自己將設計轉換成 entity 同 fact。**+ Model** 選單中嘅 **Star Schema** 同 **Data Vault** 各自打開一個精靈，用嗰種方法嘅術語提問，然後按答案建立所需嘅 entity、fact 同關係。精靈經由同表單一樣嘅 `registerEntity` 同 `registerFact` 降階建立資料表，所以佢哋建立嘅就係普通嘅 entity 同 fact。

未完成嘅步驟會說明仲欠啲咩。喺第一步揀 domain。精靈建立嘅每張資料表都會登記喺呢個 domain 之中。

### 星型模型精靈 {: #star-schema-wizard }

| 步驟 | 詢問內容 |
| --- | --- |
| Business process | fact 記錄嘅流程（用佢為 fact 表命名）、記錄其事件嘅已登記資料表，以及 fact 類型：transaction、periodic snapshot 或 accumulating snapshot |
| Grain | fact 嘅一列代表咩，以文字說明，同埋標識它嘅欄位 |
| Dimensions | 每個維度：名稱、指向它嘅 fact 欄位，以及一個可共用嘅現有維度（conformed dimension），或者它自己嘅資料表、鍵同屬性。還有佢點樣處理變更：type 1（覆寫）、type 2（保留每個版本）或 snapshot。type 2 同 snapshot 需要一個有效時間欄同一個記錄時間欄 |
| Measures | 數值欄位，每個都有其匯總方式，以及佢係 additive、semi-additive 定 non-additive |

每個新維度都會成為以業務鍵為鍵嘅 entity；type 2 或 snapshot 會分別帶 `scd2` 或 `snapshot` 歷史。fact 會成為所宣告粒度嘅 fact，並帶有指向每個維度嘅維度連結。

### Data Vault 精靈 {: #data-vault-wizard }

| 步驟 | 詢問內容 |
| --- | --- |
| Hubs and business keys | 每個核心業務概念：名稱、載入它嘅記錄來源、業務鍵，以及一個可選嘅 same-as 表（將主鍵同重複鍵配對） |
| Links | 每個工作單元：link 表、它關聯嘅兩個或以上 hub 連同每個 hub 嘅鍵欄位，以及該關係係咪可以終止 |
| Satellites | 每個 satellite：它描述嘅 hub 或 link、它嘅資料表、存放該 hub 或 link 鍵嘅欄位、它嘅屬性、將佢哋分組嘅原因（來源、變更速率或敏感度），以及一個可選嘅 multi-active 鍵。歷史深度（每個版本，或只係當前值）適用於所有 satellite |
| Business vault | 可選嘅規則，由 raw vault 推導出數值，例如 `lifetime value = sum of order totals` |

每個答案會變成咩：

| Data Vault 構件 | 建立為 |
| --- | --- |
| Hub | 以業務鍵為鍵、冇歷史嘅 entity |
| Same-as link | 冇度量嘅 fact，將 hub 同自己關聯 |
| Link | 冇度量、粒度為參與鍵嘅 fact，與每個 hub 相關聯 |
| Effectivity satellite（可以終止嘅 link） | 以 link 嘅鍵為鍵、帶有效時間同記錄時間嘅 entity，與其 link 相關聯 |
| Satellite | 以其 hub 嘅業務鍵（加上 multi-active 鍵，如有）為鍵嘅 entity，與其 hub 相關聯 |
| Link satellite | 以 link 嘅鍵為鍵嘅 entity，與其 link 相關聯 |
| Business vault 規則 | 唔會建立。佢會寫入所推導自嘅資料表嘅描述，由你建成檢視 |

每個 satellite 同 effectivity satellite 都以 many-to-one 關聯到佢嘅 hub 或 link，所以查詢可以由 hub 行到佢嘅描述性歷史。揀咗 **Every version** 時，satellite 會保留 `scd2` 歷史，並需要有效時間同記錄時間欄。

### 檢視並建立 {: #review-and-create }

喺建立任何嘢之前，最後一步會顯示每個答案喺 Provisa 中會變成咩。每張資料表都列為 entity 或 fact，連同佢嘅鍵或粒度、歷史、度量、關係同一份描述草稿。名稱已按該方法嘅慣例預先填好，你可以喺嗰度編輯。

| 方法 | 前綴 |
| --- | --- |
| 星型模型 | `dim_`、`fact_` |
| Data Vault | `hub_`、`lnk_`、`sat_` |

例如，概念 "Customer" 嘅 hub 會建議為 `hub_customer`，link "places order" 嘅 effectivity satellite 會建議為 `sat_places_order_effectivity`。如果查詢資料表嘅人唔應該見到前綴，請清除它。

**Create** 會先登記 entity，再登記 fact，最後登記關係。第一個被拒絕嘅項目會令流程停止。已建立嘅資料表保持已建立，結果會將每張資料表列為已建立、被拒絕（連同原因）或未建立。

精靈只負責建立。佢從不編輯或重新產生自己建立嘅內容。請喺 **Registered Tables** 或 entity/fact 表單中更改呢啲資料表，並喺嗰度修訂佢哋嘅描述草稿。

## GraphQL API {: #the-graphql-api }

兩個 mutation 都喺管理 schema 入面。

### `registerEntity`

```graphql
mutation RegisterEntity($input: EntityInput!) {
  registerEntity(input: $input) {
    success
    message
  }
}
```

`EntityInput` 欄位：

| 欄位 | 類型 | 預設值 | 說明 |
| --- | --- | --- | --- |
| `name` | String | — | entity 具體化檢視喺目錄中嘅名稱 |
| `source` | String | — | 數據來源關係（`schema.table` 或加引號） |
| `domainId` | String | — | Domain id |
| `key` | [String] | — | Entity key 欄位 |
| `attributes` | [String] | `[]` | 要投影嘅屬性欄位 |
| `history` | String | `"none"` | `"none"` \| `"scd2"` \| `"snapshot"` |
| `validTime` | String | `null` | 有效時間欄；`history` 唔係 `"none"` 時必填 |
| `recordedTime` | String | `null` | 記錄時間欄；`history` 唔係 `"none"` 時必填 |
| `visibleTo` | [String] | `["public"]` | 角色可見性列表 |
| `description` | String | `null` | 已登記資料表的描述 |

### `registerFact`

```graphql
mutation RegisterFact($input: FactInput!) {
  registerFact(input: $input) {
    success
    message
  }
}
```

`FactInput` 欄位：

| 欄位 | 類型 | 預設值 | 說明 |
| --- | --- | --- | --- |
| `name` | String | — | fact 具體化檢視喺目錄中嘅名稱 |
| `source` | String | — | 數據來源關係 |
| `domainId` | String | — | Domain id |
| `grain` | [String] | — | 用於 GROUP BY 嘅粒度欄位 |
| `measures` | [MeasureInput] | `[]` | `{ column, agg }` 對 |
| `dimensions` | [DimRefInput] | `[]` | `{ entity, via }` 對 |
| `visibleTo` | [String] | `["public"]` | 角色可見性列表 |
| `description` | String | `null` | 已登記資料表的描述 |

`MeasureInput`：`{ column: String, agg: String }`；agg 預設為 `"sum"`。

`DimRefInput`：`{ entity: String, via: String }`；`entity` 係被引用嘅 entity 名稱； `via` 係 fact 數據來源上嘅 FK 欄位。

成功時，`registerFact` 會傳返以下形式嘅訊息：
`Fact 'Sales' registered with 1 dimension link(s)`。

## Kimball 星型結構同 Data Vault {: #kimball-star-schema-and-data-vault }

呢兩種模式都唔需要獨立嘅工具。同一組基元可以組合成兩者。

[建模精靈](#the-modeling-wizards)會按該方法本身嘅術語提問，建立其中任何一種。下面嘅演練展示底層嘅基元，以人手編寫。

### Kimball 星型結構 {: #kimball-star-schema }

呢個示範會建立一個三維度嘅星型結構。有兩張新嘅源表：

- `raw.products` —— `product_id`、`name`、`category`、`list_price`
- `raw.date_spine` —— `date_key`、`year`、`quarter`、`month`

呢度 `raw.orders` 亦增加咗 `product_id` 同 `order_date` 欄位。

#### 選擇 SCD 類型 {: #choosing-scd-type }

歷史模式係 SCD Type 1 同 Type 2 之間唯一嘅開關：

| SCD 類型 | 歷史模式 | 效果 |
| --- | --- | --- |
| Type 1（僅當前） | `none` | 每次刷新時重建具體化檢視；冇行歷史 |
| Type 2（版本化） | `scd2` | 雙時態具體化檢視；每次變更都新增一個版本，以 entity key 為鍵 |

當下游查詢需要按交易發生時的狀態聯結維度時，使用 `scd2`，例如購買時客戶所在的等級，而不是目前等級。穩定的查找表用 `none`。日期軸永遠不變；只需要目前價格的產品目錄可以在每次重新整理時重建。

#### 粒度決策 {: #grain-decision }

粒度是 fact 所能回答的最細明細層級。`order_id` 表示每張訂單一列，保留了統計不同訂單數、以及在訂單層級聯結任意維度的能力。更粗的粒度，例如 `["customer_id", "order_date"]`，會在訂單之間預先彙總，並永久丟掉這些明細。請宣告業務所需的最細粒度；更粗的彙總以後很容易推導。

#### 登記維度 {: #register-the-dimensions }

**Customer**（SCD Type 2，因為 tier 變更必須保留）：

```graphql
mutation {
  registerEntity(input: {
    name: "Customer"
    source: "raw.customers"
    domainId: "sales"
    key: ["id"]
    attributes: ["name", "region", "tier"]
    history: "scd2"
    validTime: "effective_date"
    recordedTime: "updated_at"
  }) { success message }
}
```

生成一個以 `id` 為鍵嘅雙時態具體化檢視：

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- bitemporal MV: business_key ["id"], valid_time effective_date, recorded_time updated_at
```

**Product**（SCD Type 1，因為只需要當前目錄）：

```graphql
mutation {
  registerEntity(input: {
    name: "Product"
    source: "raw.products"
    domainId: "sales"
    key: ["product_id"]
    attributes: ["name", "category", "list_price"]
    history: "none"
  }) { success message }
}
```

生成一個每次刷新都重建嘅普通具體化檢視：

```sql
SELECT "product_id", "name", "category", "list_price" FROM "raw"."products"
```

**DateDim**（冇歷史，因為日期係不可變嘅）：

```graphql
mutation {
  registerEntity(input: {
    name: "DateDim"
    source: "raw.date_spine"
    domainId: "sales"
    key: ["date_key"]
    attributes: ["year", "quarter", "month"]
    history: "none"
  }) { success message }
}
```

生成：

```sql
SELECT "date_key", "year", "quarter", "month" FROM "raw"."date_spine"
```

#### 喺三個維度上登記 Sales fact {: #register-the-sales-fact-across-three-dimensions }

粒度：`order_id`。三個維度參照，每個各有一個外鍵資料行。兩個量度都是可加的求和。

```graphql
mutation {
  registerFact(input: {
    name: "Sales"
    source: "raw.orders"
    domainId: "sales"
    grain: ["order_id"]
    measures: [
      { column: "amount",   agg: "sum" }
      { column: "quantity", agg: "sum" }
    ]
    dimensions: [
      { entity: "Customer", via: "customer_id" }
      { entity: "Product",  via: "product_id"  }
      { entity: "DateDim",  via: "order_date"  }
    ]
  }) { success message }
}
```

Provisa 會計算 `group_cols = dedup([grain] + [dim FKs])` = `["order_id", "customer_id", "product_id", "order_date"]`，並生成：

```sql
SELECT "order_id", "customer_id", "product_id", "order_date",
       SUM("amount")   AS "amount",
       SUM("quantity") AS "quantity"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id", "product_id", "order_date"
```

系統會自動登記三個關係：

| 關係 | 基數 |
| --- | --- |
| `Sales.customer_id → Customer` | many-to-one |
| `Sales.product_id → Product` | many-to-one |
| `Sales.order_date → DateDim` | many-to-one |

#### 一致性維度（Conformed dimensions） {: #conformed-dimensions }

一致性維度只需登記一次，之後可以喺任意數量嘅 fact 中以名稱引用。假設 `raw.returns`
包含 `return_id`、`customer_id`、`product_id` 同 `amount`。Returns fact 可以直接重用
Customer 同 Product，唔使重新登記：

```graphql
mutation {
  registerFact(input: {
    name: "Returns"
    source: "raw.returns"
    domainId: "sales"
    grain: ["return_id"]
    measures: [{ column: "amount", agg: "sum" }]
    dimensions: [
      { entity: "Customer", via: "customer_id" }
      { entity: "Product",  via: "product_id"  }
    ]
  }) { success message }
}
```

`Sales` 同 `Returns` 都指向同一組 `Customer` 同 `Product` entity。Provisa 嘅連接路徑
保證透過任何一個 fact 嘅查詢都會經過同一個維度定義。

---

### Data Vault

同一組基元可以直接映射到 Data Vault 詞彙：

| DV 構件 | 基元 | 歷史 |
| --- | --- | --- |
| Hub | `entity` | `none` —— 只有 entity key |
| Satellite | `entity` | `scd2` 或 `snapshot` —— hub key 旁邊嘅屬性歷史 |
| Link | 無度量嘅 `fact` | — |
| Bridge / 匯總 link | 有度量嘅 `fact` | — |

呢個例子喺 `raw.customers` 同 `raw.orders` 之上建立一個最小化嘅 vault。

#### Hub {: #hubs }

Hub 只包含 entity key，冇其他嘢。`attributes: []` 配合 `history: "none"` 會產生一個去重複
嘅當前鍵集合；屬性歷史完全存喺 satellite 入面。

```graphql
mutation {
  registerEntity(input: {
    name: "CustomerHub"
    source: "raw.customers"
    domainId: "vault"
    key: ["id"]
    attributes: []
    history: "none"
  }) { success message }
}
```

生成：

```sql
SELECT "id" FROM "raw"."customers"
```

```graphql
mutation {
  registerEntity(input: {
    name: "OrderHub"
    source: "raw.orders"
    domainId: "vault"
    key: ["order_id"]
    attributes: []
    history: "none"
  }) { success message }
}
```

生成：

```sql
SELECT "order_id" FROM "raw"."orders"
```

#### Satellite

Satellite 位於 hub key 旁邊，攜帶完整嘅屬性歷史。用 `scd2` 追蹤每次變更，或用 `snapshot` 追蹤每次刷新。

```graphql
mutation {
  registerEntity(input: {
    name: "CustomerSat"
    source: "raw.customers"
    domainId: "vault"
    key: ["id"]
    attributes: ["name", "region", "tier"]
    history: "scd2"
    validTime: "effective_date"
    recordedTime: "updated_at"
  }) { success message }
}
```

生成：

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- bitemporal MV: business_key ["id"], valid_time effective_date, recorded_time updated_at
```

`CustomerSat` 同 `CustomerHub` 都以 `id` 為鍵。Hub 係穩定嘅連接目標；satellite 透過雙時態層
提供某一時間點嘅屬性存取。

#### Link（無度量嘅 fact） {: #link-measureless-fact }

link 記錄哪些 hub 鍵一起出現過。它只保存鍵，沒有量度；`measures` 為空時，Provisa 會省略 `GROUP BY`。

```graphql
mutation {
  registerFact(input: {
    name: "OrderCustomerLink"
    source: "raw.orders"
    domainId: "vault"
    grain: ["order_id"]
    measures: []
    dimensions: [
      { entity: "CustomerHub", via: "customer_id" }
      { entity: "OrderHub",    via: "order_id"    }
    ]
  }) { success message }
}
```

`group_cols = dedup(["order_id"] + ["customer_id", "order_id"])` = `["order_id", "customer_id"]`。
冇度量，所以冇 `GROUP BY`。生成：

```sql
SELECT "order_id", "customer_id" FROM "raw"."orders"
```

系統會登記兩個關係：`OrderCustomerLink.customer_id → CustomerHub` 同 `OrderCustomerLink.order_id → OrderHub`，兩者都係 many-to-one。

#### Bridge / 匯總 link {: #bridge-aggregate-link }

為 link 加上度量，Provisa 就會發出 `GROUP BY`，產生一個預先匯總嘅 bridge。喺 `order_id`
粒度、每張訂單一個客戶嘅情況下，結果係每張訂單一行匯總記錄：

```graphql
mutation {
  registerFact(input: {
    name: "OrderSummary"
    source: "raw.orders"
    domainId: "vault"
    grain: ["order_id"]
    measures: [{ column: "amount", agg: "sum" }]
    dimensions: [
      { entity: "CustomerHub", via: "customer_id" }
      { entity: "OrderHub",    via: "order_id"    }
    ]
  }) { success message }
}
```

`group_cols = dedup(["order_id"] + ["customer_id", "order_id"])` = `["order_id", "customer_id"]`（維度列表入面重複嘅 `order_id` 會被 `_dedup` 剔除）。生成：

```sql
SELECT "order_id", "customer_id", SUM("amount") AS "amount"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id"
```

模型本身唔會決定方法論。粒度、一致性、SCD 選擇同 hub/satellite 拆分依然係建模者嘅決定。
Provisa 只負責執行。

## 計算欄位 {: #computed-columns }

**計算欄位**是由同一行的其他欄位得出的值，例如全名或淨額。你在資料表上寫一次，每個讀取它的查詢都得到同樣的定義。

在 Tables 頁面開啟該資料表，編輯它，然後在其 Columns 部分選擇 **Computed column**。給欄位一個名稱和一個運算式，然後儲存該資料表。在設定檔中，把它列在資料表之下：

```yaml
tables:
  - source_id: sales-pg
    domain_id: sales
    schema: public
    table: orders
    columns:
      - name: amount
      - name: discount
    computed_columns:
      - name: net_amount
        expression: "amount - coalesce(discount, 0)"
      - name: is_large
        expression: "net_amount > 10000"
```

無論資料表由哪個資料庫保存，運算式都是 PostgreSQL SQL。它可以使用另一個計算欄位，就像這裡的 `is_large`。彙總、視窗函數、子查詢以及其他資料表的欄位在儲存時會被拒絕，互相依賴的兩個欄位也是如此。跨多行的彙總應放在[指標](#metrics)中。

在 SQL 中，計算欄位像任何已儲存的欄位一樣按名稱讀取：可用於選取清單、篩選、聯結、分組或排序。它是唯讀的。

```sql
SELECT is_large, sum(net_amount)
FROM sales.orders
GROUP BY is_large;
```

該值由你的角色可以讀取的內容算出。如果它使用的某個欄位對你遮罩，運算式看到的就是遮罩後的值。如果那個欄位對你隱藏，計算欄位也會隱藏。規則也可以對計算欄位本身進行遮罩或隱藏。

當數據來源能夠精確計算運算式時，Provisa 會把它傳送給數據來源。否則由引擎根據它讀取的欄位計算。`EXPLAIN` 會說明每個計算欄位屬於哪種情況。在[血緣](lineage.md)中，計算欄位作為獨立的一步，位於已儲存的欄位與讀取它的物件之間，其運算式標在連線上。

## 指標（Metrics） {: #metrics }

**指標**是一個具名、受治理的彙總定義，本身沒有粒度。粒度，即彙總按哪些維度拆分，由呼叫方在查詢時繫結，而不是在定義時確定。這正是指標與檢視的分別：檢視在建立時已固定了粒度，指標則在被查詢之前一直保持開放。

### Metric 物件 {: #the-metric-object }

| 欄位 | 必填 | 備註 |
| --- | --- | --- |
| `name` | 是 | snake_case，例如 `net_revenue`。驗證規則：`[a-z][a-z0-9_]*` |
| `expression` | 是 | 匯總型 ANSI-SQL；必須包含至少一個匯總函數 |
| `datatype` | 否 | 結果類型提示，例如 `number`、`integer` |
| `description` | 否 | 人類可讀嘅業務定義 |
| `ai_context` | 否 | 供 AI 消費方使用嘅文字 —— 投影到 MCP 工具、pg_description、GraphQL 文檔同 Ossie 匯出 |
| `visible_to` | 否 | 角色列表；預設為 `["*"]`（所有角色） |
| `public` | 否 | `true` 會在每個網域中列出該指標，而不只是在其資料表所屬的網域中。它不授予任何權限：誰能讀取它仍由 `visible_to` 決定。預設為 `false` |
| `from_fact` | — | 當指標係由 fact 度量自動生成時，會自動設置 |

運算式中的資料行參照必須帶上資料表名稱限定（`orders.amount`）。未限定的資料行在展開指標時會直接報錯，不會只給警告就放行。

指標儲存庫喺每次寫入時都會驗證表達式。無法解析或唔包含任何匯總函數嘅表達式會被拒絕，
永遠唔會被儲存。

配置條目示例：

```yaml
metrics:
  - name: net_revenue
    expression: "SUM(orders.amount) - SUM(orders.refunds)"
    datatype: number
    description: "Order revenue after refunds"
    ai_context: "Net revenue: total order amounts minus approved refunds. Use for P&L."
```

### 查詢一個指標 {: #querying-a-metric }

編譯器保留了 `metrics` 結構描述，每個指標都可以作為其中的虛擬關係來存取。像查詢資料表一樣查詢它，您選擇的資料行就成為維度集合及 GROUP BY：

```sql
-- Scalar total (no dimension)
SELECT value FROM metrics.net_revenue;

-- Broken out by region and month
SELECT region, month, value FROM metrics.net_revenue GROUP BY region, month;
```

編譯器會喺治理（governance）執行之前，將呢個查詢重寫成一個針對底層語義表嘅真正分組匯總，
令 RLS 同遮罩得以套用喺真實嘅欄位之上。

對指標關係執行 `SELECT *` 會被拒絕。請明確列出維度資料行及 `value`。

當一個指標嘅表達式橫跨多張表時，編譯器會透過已登記嘅關係將佢哋連接埋一齊。若一個維度係
直接被引用嘅表嘅一個欄位，就會解析到嗰張表。若一個維度距離一步關係之遙，就會自動連接。
兩步以上或者含糊嘅維度，就係一個會指名責任方嘅硬性錯誤。

### 由 fact 規格生成嘅指標 {: #metrics-from-fact-specs }

當你登記一個 fact 時，每個宣告嘅度量都會自動登記一個對應嘅 Metric 物件。指標嘅
`from_fact` 欄位記錄咗來源 fact 表嘅名稱，而有效嘅分組維度就係透過該 fact 嘅 FK 關係
可以到達嘅 entity 屬性。

自動登記嘅指標會喺 Metrics 頁面上顯示一個 **fact** 標記。你可以好似編輯其他指標一樣去
編輯佢哋。

### 由指標組成嘅檢視（view_metrics） {: #metric-composed-views-view_metrics }

`view_metrics` 檢視會喺定義時鎖定一個指標嘅粒度。宣告指標名稱、維度欄位同可選嘅篩選條件；
編譯器就會生成對應嘅 SELECT。

```yaml
tables:
  - source_id: pg1
    domain_id: sales
    schema: public
    table: monthly_revenue
    view_metrics:
      metrics: [net_revenue]
      dimensions: [region, month]
      filters: ["orders.status = 'completed'"]
```

編譯器（以呢個例子嚟講）會生成：

```sql
SELECT orders.region AS region, orders.month AS month,
       SUM(orders.amount) - SUM(orders.refunds) AS net_revenue
FROM orders
WHERE orders.status = 'completed'
GROUP BY orders.region, orders.month
```

`view_metrics` 同 `view_sql` 喺同一張表上互相排斥。

**指標變更時嘅自動重新生成。** 當一個指標嘅表達式被更新時，每一個引用佢嘅 `view_metrics`
檢視都會重新編譯，並且新嘅 SQL 會立即被持久化。從結構上嚟講，檢視唔可能同指標定義出現
偏差。

**手寫檢視 SQL 入面嘅內嵌 `metric()` 調用。** 手寫嘅 `view_sql` 都可以透過 `metric('name')`
引用指標。編譯器會用指標嘅表達式取代每個調用，並記錄一條血緣邊（lineage edge）。呢樣令
手寫檢視喺引用指標而唔係複製其公式時，都享有同樣嘅變更即重新編譯特性。

注意：設定檔中使用內嵌 `metric()` 呼叫的檢視會在設定重新載入時重新產生，指標 upsert 不會令它們重新產生。

### Metrics 管理頁面 {: #the-metrics-admin-page }

打開 **Metrics** 導覽項目以管理受治理嘅指標。按一行以展開一個唯讀嘅詳情面板；喺面板入面
按 **Edit** 即可切換到內嵌編輯（冇彈出視窗）。**New Metric** 會喺表格上方打開一張內嵌建立
卡片。刪除確認係呢個頁面上唯一嘅彈出視窗。

建立／編輯表單為源自 fact 的指標提供一個三步選擇器建構工具：選擇來源 fact 資料表（已按 `modelingRole=fact` 篩選）、一個量度欄位，以及一個彙總函數（`SUM`、`AVG`、`COUNT`、`MIN`、`MAX`）。數據類型會自動推導：`COUNT → bigint`、`AVG → numeric`、`SUM/MIN/MAX → the measure column's type`（量度欄位本身的類型）。其他情況請自己輸入運算式。

## 引擎之間遷移 {: #moving-between-engines }

每次註冊呼叫都與人手編寫的 MV 走同一條路徑。entity 及 fact 規格是一種中間表示，不是範本，亦不是巨集。它面向哪個數據倉庫是部署的屬性，模型本身不指定。更換目標引擎後，同樣的 `entity` / `fact` 宣告會在那裏具體化，因為產生的 SQL 及雙時態歷史在設計上就與引擎無關。
