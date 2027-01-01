# 命令 {: #commands }

命令是一個已登錄、受治理的函數，它把外部運算納入 Provisa 的治理、稽核與血緣之中。聯邦引擎原生處理 SQL。命令涵蓋 SQL 無法表達的運算，例如資料增強微服務、Python 模型、shell 指令碼或資料庫原生預存程序。你只需登錄一次，每個用戶端介面（GraphQL、pgwire SQL、REST、Arrow Flight、gRPC、Bolt/Cypher）都能在完全相同的治理下呼叫它。

命令是在 Provisa 中編寫業務邏輯的方式之一。見 [Provisa 中的業務邏輯](business-logic.md)。

命令是一次**受治理的 RPC**。它的輸入及輸出都經過宣告、定型、驗證、追蹤，並接入血緣。臨時拼湊的 ETL 步驟、不受治理的 curl 呼叫或子程序，這些都不具備。

每個命令都傳回一個數據集，即一列列有型別的資料行。變更操作傳回的資料行描述了甚麼被更改。沒有宣告輸出欄位的命令傳回空數據集。

## 實作種類 {: #implementation-kinds }

以下是最常登錄的 `impl_kind` 值：

| `impl_kind` | 傳輸方式 |
| --- | --- |
| `source_procedure` | 已註冊數據來源上的原生預存程序 |
| `source_operation` | OpenAPI、遠端 GraphQL 或 gRPC 來源的寫入操作，原樣傳遞（見[遠端來源的寫入操作](#a-remote-sources-write-operation)） |
| `source_query` | 數據來源自己的查詢語言：MongoDB 聚合管線，或關聯式來源上的原生 SQL（見[關聯式來源上的原生 SQL](#native-sql-on-a-relational-source)） |
| `script` | 本機子行程，由 stdin 餵入 JSON，自 stdout 讀取 JSON |
| `http` | HTTP/S 端點；JSON 請求主體，JSON 回應 |
| `grpc` | gRPC 一元呼叫；免 proto 的 JSON 橋接 |
| `python` | 行程內的 Python 可呼叫物件（`module:attr`） |

`script` 與 `python` 屬於主機程式碼：它們在伺服器自身的主機上執行，只有當部署的營運方開啟主機程式碼時才允許（參閱[主機程式碼](#host-code)）。

定址（目錄中的 `name` 與 `function_name`）與 `binding`（傳輸方式與位置）是解耦的。換掉 binding，命令的治理、血緣與呼叫方合約都維持不變。

## 引數種類 {: #argument-kinds }

每個引數都要宣告一個 `arg_kind`：

| `arg_kind` | 行為 |
| --- | --- |
| `column_value` | 純量；直接放進請求負載傳遞 |
| `table_ref` | 延遲式；Provisa 傳遞資料表的名稱，由服務自行取數 |
| `result_set` | 積極式；Provisa 讀取該關聯並送出其資料行 |

`http` 與 `grpc` 命令**必須**至少宣告一個 `table_ref` 或 `result_set` 引數。

以資料表給出的關聯引數，用它的邏輯名稱來指明，即 SQL 語句讀取它時所用的 `schema.table`（例如 `pet_store.pets`）。`result_set` 資料表會經由受治理的管線，以呼叫者的角色讀取，因此該角色的行篩選、遮罩及欄位可見性都會生效，而且只讀取引數所宣告的欄位。實體的 `source.schema.table` 參照，或 SQL 不以其提供任何資料表的名稱，都會以 HTTP 400 拒絕，並指明應有的形式。`result_set` 亦可以查詢（以相同方式執行）或 JSON 資料行陣列給出。

代碼數據來源的 `@command` 或 `@query` 自行讀取 `table_ref`。交給它的參照包含資料表的名稱、其已宣告的欄位、`connection`（PostgreSQL 連線：`host`、`port`、`user`、`password`、`database`、`sslmode`）以及 `sql`，即讀取這些欄位的語句。密碼是為這一次呼叫鑄造、並綁定呼叫角色的權杖，所以資料表會經由受治理的管線以該角色讀取，角色看不到的欄位不可用。連線送往鑄造權杖的監聽器 `server.minted_pgwire_port`，它不接受其他任何連線；那是 Provisa 唯一一個代碼數據來源沙盒可以連到的連接埠，而遠端主機（例如 Spark 叢集）會得到位址 `server.hostname`。Go 數據來源在自己的 `TableRef` 結構上宣告這些欄位。
只收到純量引數的外部命令會被逐行呼叫一次，那就破壞了批次處理。派送器會在呼叫時拒絕這種設定（422）。

引數可以宣告 `default`。任何介面上的呼叫都可以省略該引數，它就取預設值；沒有預設值的引數是必填，缺少它的呼叫會被拒絕並指明該引數。預設值在命令儲存時會依引數的型別檢查。

```yaml
    arguments:
      - name: config
        type: json
        default: {}
```

會傳回集合的命令（經 `output_columns` 與 `return_schema` 宣告）是一個表值函式。可用於 `FROM` 子句或 `JOIN`。

## 呼叫命令 {: #calling-commands }

以下範例使用 `label_pets` 和 `random_python_set`，這是示範中的兩個 `python` 命令。`random_python_set` 接受原始型別引數並傳回虛構的資料行。`label_pets` 接受一個 `result_set` 引數（寵物關聯）加上選填的純量引數，並傳回衍生欄位。

### 1. 只有原始型別引數 {: #1-primitive-arguments-only }

在命令預期純量的地方傳入 SQL 字面值。Provisa 像 PostgreSQL 讀取未定型字面值那樣讀取它：使用已宣告參數自己的輸入函式。`random_python_set('10')` 把 `'10'` 讀成整數，這就是 `SELECT '10'::integer` 所做的轉換。傳給 `double` 參數的字面值 `'5.5'` 成為浮點數 `5.5`。

```sql
-- random_python_set(rows integer, seed integer)
SELECT * FROM random_python_set('5');
SELECT * FROM random_python_set('5', '42');  -- seed for reproducible output
```

無法轉換的字面值會以 PostgreSQL 的錯誤碼引發錯誤：

| SQLSTATE | 意義 | 範例 |
| --- | --- | --- |
| `22P02` | 該型別的輸入語法無效 | `random_python_set('abc')`：不是整數 |
| `22003` | 值超出該型別的範圍 | `random_python_set('99999999999')`：超出 `integer` 的範圍 |
| `22008` | 日期／時間欄位值超出範圍 | 以 `'2026-13-01'` 呼叫的日期命令 |

不是字面值的值，例如 Cypher 字串或 SQL 的 `TRUE`，會按原樣對照所宣告的類型檢查。

### 2. 一個數據集引數 {: #2-one-dataset-argument }

`result_set` 引數接受三種形式，全部只讀取引數所宣告的欄位，並套用呼叫角色的列級安全與欄位遮罩。

Provisa 把關聯整個讀入，上限為呼叫者的硬性資料行上限。有 `max_rows` 限制的角色適用該上限；沒有的角色則適用伺服器的預設限制。超出上限的關聯會在命令執行之前被拒絕。

**邏輯供應名稱。** 名稱必須是 `schema.table`，即 SQL 在供應的模型中讀取它所用的名稱。實體的三段式名稱（`source.schema.table`）會被拒絕。

```sql
SELECT * FROM label_pets('pet_store.pets');
```

**查詢文字。** 任何 `SELECT`、`WITH` 或 `VALUES` 運算式都可以。查詢經由同一條受治理的管線，以呼叫角色執行。如果呼叫沒有綁定角色，傳入查詢會以 `functions.relation_query_no_role` 失敗。

```sql
SELECT * FROM label_pets(
  'SELECT id, name FROM pet_store.pets WHERE available = TRUE'
);
```

**JSON 資料行。** 當數據已在記憶體中或來自外部來源時，傳入由資料行物件組成的 JSON 陣列。

```sql
SELECT * FROM label_pets(
  '[{"id": 1, "name": "Buddy"}, {"id": 2, "name": "Luna"}]'
);
```

這三種形式在 GraphQL、pgwire、REST、gRPC、Bolt、Arrow Flight 和 MCP 上同樣適用。以字串形式在引數名稱下傳入值。

`table_ref` 引數的運作不同：它只接受 `schema.table` 名稱。Provisa 把該名稱（加上鑄造的權杖和連線詳情）傳給可呼叫物件，由它自行取數。對 `table_ref` 引數傳入查詢字串或 JSON 陣列，會以 `functions.table_ref_not_a_table` 失敗。

### 把查詢組合成數據集引數 {: #composing-a-query-as-a-dataset-argument }

命令呼叫也可以作為 `result_set` 引數的查詢形式值。內層查詢先執行；它的資料行以具體化的 `result_set` 傳給外層命令。

```sql
-- Feed a filtered query result directly into label_pets.
SELECT * FROM label_pets(
  (SELECT id, name FROM pet_store.pets WHERE available = TRUE)
);
```

每個命令都經過自己的 I/O 合約檢查。內層查詢的結果成為一個 `{"kind": "result_set", "columns": [...], "rows": [...]}` 字典，外層命令把它當作 `input` 引數接收。

### 3. 多個數據集引數 {: #3-multiple-dataset-arguments }

當命令宣告多於一個 `result_set` 引數時，每個引數以自己的名稱出現在 Python 負載中。函式獨立讀取它們，並可按需要聯結或合併。

```python
def match_pets_to_vets(payload, session):
    pets = payload["pets"]     # {"kind": "result_set", "columns": [...], "rows": [...]}
    vets = payload["vets"]

    vet_map = {v["specialty"]: v for v in vets["rows"]}
    result = []
    for row in pets["rows"]:
        vet = vet_map.get(row["species"], {})
        result.append({**row, "vet_name": vet.get("name")})
    return result
```

以兩個 `result_set` 引數登錄：

```yaml
arguments:
  - name: pets
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
      - {name: species, type: text}
  - name: vets
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
      - {name: specialty, type: text}
```

以兩個資料表參照呼叫它，每個引數一個：

```sql
SELECT * FROM match_pets_to_vets('pet_store.pets', 'pet_store.vets');
```

在 GraphQL 和 REST 上，按名稱傳入每個引數：

```json
{ "pets": "pet_store.pets", "vets": "pet_store.vets" }
```

### 4. 一個數據集加上原始型別引數 {: #4-a-dataset-plus-primitive-arguments }

可以自由混用 `result_set` 和 `column_value` 引數。Provisa 對每個關聯類引數，以具體化或參照所指名的資料表來準備，再把純量原樣傳遞。

```yaml
arguments:
  - name: input
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
  - name: prefix
    type: text
    default: "P-"
  - name: min_score
    type: integer
    default: 0
```

SQL 呼叫把資料表作為第一個引數，其後是帶型別的字面值純量：

```sql
SELECT * FROM label_pets('pet_store.pets', 'PET-', '30');
```

省略有預設值的引數，它們會取其宣告的值：

```sql
SELECT * FROM label_pets('pet_store.pets');  -- prefix = 'P-', min_score = 0
```

### 5. 工作階段引數 {: #5-the-session-argument }

Python 命令在負載之外還會收到第二個引數：一個承載呼叫脈絡的工作階段物件。用它來在輸出資料行上標記追蹤 id、依呼叫角色分支，或寫入可連回呼叫追蹤的稽核資訊。

```python
def label_pets(payload, session):
    rows = []
    for row in payload["input"]["rows"]:
        score_pct = (int(row["id"]) * 37) % 100
        rows.append({
            "id": int(row["id"]),
            "score": round(score_pct / 100.0, 2),
            "label": f"{payload.get('prefix', 'P-')}{row['name']}",
            # Tag each output row with the trace id.
            # Audit rows written during this call carry the same id,
            # so they join back to this invocation in the trace log.
            "trace_id": session.correlation_id,
        })

    # Restrict output for roles without full access.
    if session.role_id not in ("data_steward", "org_admin"):
        rows = [r for r in rows if r["score"] > 0.3]

    return rows
```

工作階段物件有四個欄位：

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `correlation_id` | `str` | 呼叫追蹤 id。稽核資料行可據此連回。 |
| `identity` | `str` | `"definer"` 或 `"invoker"`：呼叫以哪一種身分執行。 |
| `role_id` | `str \| None` | 呼叫角色的 id。 |
| `token` | `str` | 供鑄造的 pgwire 工作階段使用的短期權杖。 |

工作階段是唯讀的。你無法從命令內部更改它的角色或權杖。

## 數據集合約 {: #the-dataset-contract }

每個 `table_ref` 或 `result_set` 引數都可宣告一份**輸入欄位合約**：`FunctionArgument.columns` 中一份有序、以 IR 定型的欄位清單。命令本身則在 `Function.output_columns` 中宣告一份**輸出欄位合約**。

兩份合約在每次呼叫時都以失敗即報錯的方式驗證：

- **輸入（僅限 result_set）：** 具體化之後，Provisa 會依所宣告的欄位驗證資料行。多出的欄位、缺少的欄位與類型不符，一律引發 HTTP 422。

- **輸出：** 命令傳回的資料行在抵達呼叫方之前，會先依 `output_columns` 驗證。
- **窄投影：** 宣告了輸入合約之後，讀取資料表時只會投影**那些欄位**（`SELECT "pets"."id", "pets"."name" FROM "pet_store"."pets"`），而不是 `SELECT *`。

### IR 類型詞彙 {: #the-ir-type-vocabulary }

合約中的欄類型使用規範的 IR 類型名稱：

`smallint` `integer` `bigint` `text` `boolean` `float` `double` `numeric`
`date` `timestamp` `time` `uuid` `bytea` `json`

常見別名會自動解析（`varchar` → `text`、`int4` → `integer`、`jsonb` → `json` 等）。

`return_schema` 是 `output_columns` 的 **GraphQL 投影**。真正的依據是 `output_columns`，所以請為驗證及血緣宣告它，再為產生 GraphQL 類型加入 `return_schema`。

## 撰寫一個命令 {: #authoring-a-command }

### 設定檔 {: #config-file }

這個範例是一個 `python` 命令，所以只有在允許主機程式碼的地方才會載入（參閱[主機程式碼](#host-code)）。

```yaml
functions:
  - name: label_pets
    description: Label pets with a prefix and score threshold
    domain_id: pet-store
    kind: query
    impl_kind: python
    source_id: ""
    function_name: label_pets
    returns: ""
    binding:
      callable: demo.py_functions:label_pets
    arguments:
      - name: input
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}   # narrow input contract
          - {name: name, type: text}
      - name: prefix
        type: text
        default: "P-"
      - name: min_score
        type: integer
        default: 0
    visible_to: [data_steward]
    output_columns:
      - {name: id, type: integer}
      - {name: score, type: double}
      - {name: label, type: text}
    return_schema:
      type: array
      items:
        type: object
        properties:
          id: {type: integer}
          score: {type: number}
          label: {type: string}
```

gRPC 變體（`enrich_grpc_set`）沿用同一套寫法，只是指定 `impl_kind: grpc`，並在 `binding` 中以 `target` 與 `method` 索引鍵取代 `callable`：

```yaml
  - name: enrich_grpc_set
    impl_kind: grpc
    binding:
      target: ${env:DEMO_GRPC_TARGET:-localhost:50071}
      method: /provisa.demo.Enrich/EnrichRows
    arguments:
      - name: input
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}
          - {name: region, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: embedding, type: text}
      - {name: geo, type: text}
```

### 命令對自身的說明 {: #command-hints }

呼叫者往往想在呼叫命令之前知道它是怎樣的，當呼叫者是 AI 模型時尤其如此。你可以宣告四件事，每件為 `true` 或 `false`：

| 提示 | 為真時的含義 |
|---|---|
| `deterministic` | 相同的輸入給出相同的答案 |
| `idempotent` | 呼叫兩次的效果不超過呼叫一次 |
| `reversible` | 它所做的更改可以復原 |
| `reaches_outside` | 它呼叫不由 Provisa 執行的服務 |

```yaml
functions:
  - name: label_pets
    hints:
      deterministic: true
      reaches_outside: false
```

省略的提示讀作未宣告。提示只是告知呼叫者。沒有任何權限或審批依賴它們。MCP 用戶端以工具註解的形式收到 `idempotent`、`reversible` 和 `reaches_outside`。在 SQL 中，這四項都是 `meta.tracked_functions` 和 `meta.tracked_webhooks` 的欄位。

作為命令呼叫的[智能體](define-an-agent.md)從不宣告 `deterministic`。Provisa 根據該智能體的步驟推斷出來。

Provisa 會補充它自己能看到的內容。它知道命令是否寫入、是否使用了模型，過去的呼叫則給出通常的時間和費用。你可以在 Commands 頁面同時看到這兩類資訊。

### 管理 UI {: #admin-ui }

**設定 → 命令** 中的命令表單包含一個逐數據集的輸入欄位編輯器（每個已宣告欄位一行，附 IR 類型選擇器）與一個輸出欄位編輯器。儲存表單即可註冊或更新命令，毋須重新載入設定。

## 內嵌組合 {: #inline-composition }

指令可以出現在更大的 SQL 陳述式**內部**，你可以對它做連接、子查詢或投影；`SELECT * FROM fn(args)` 只是最簡單的形式。例外是遠端資料來源的寫入操作，因為它只能單獨呼叫（見[為何不能被組合](#why-it-cannot-be-composed)）。

```sql
-- Label pets inline and join the result back to the source table.
SELECT p.id, p.name, lp.score, lp.label
FROM   pet_store.pets p
JOIN   label_pets('pet_store.pets') lp ON p.id = lp.id
WHERE  lp.score > 0.8;
```

在治理、驗證或路由執行之前，管線會偵測出已註冊的命令呼叫，讓每一個都經由共用的受治理執行器執行（因此 I/O 合約與身分模型的套用方式，與直接呼叫時完全一致），再把呼叫點改寫為一個已定型的本機關聯。

替換方式會依大小自適應：一千行以內，結果會以已定型的 `VALUES` 清單內嵌；超過該門檻，則在引擎中註冊為一個具名的本機關聯。

在地化之後的陳述式照常路由。單一數據來源的查詢留在該數據來源上；只有真正跨數據來源的查詢才進聯邦引擎。

## 遠端來源的寫入操作 {: #a-remote-sources-write-operation }

OpenAPI、遠端 GraphQL 或 gRPC 來源會提供寫入操作。將其中一個註冊為命令後，便可從所有介面呼叫，並受治理、被稽核。新增來源不會註冊其中任何一個；你要逐一註冊所需的操作，方式與註冊資料表相同。

來源提供的內容：

| 來源類型 | 提供的操作 | 操作名稱 |
| --- | --- | --- |
| `openapi` | 規格中的每個非 GET 操作 | `operationId` |
| `graphql_remote` | 遠端 `Mutation` 類型的每個欄位 | 欄位名稱 |
| `grpc_remote` | 每個被歸類為 mutation 的方法 | `Service.Method` |

### 註冊一個 {: #register-one }

1. 開啟 **模型 → 命令** 並新增一個命令。
2. 選擇遠端來源。表單會切換為操作選擇器，列出該來源所提供的操作。
3. 選擇操作、一個網域，以及可以呼叫它的角色。
4. 可選：開啟 **需要審批**，並填寫 **寫入表** 欄位。

透過管理 GraphQL API，`availableFunctions(sourceId, schemaName)` 會列出這些操作。結構描述名稱依來源類型而定，為 `openapi`、`graphql` 或 `grpc_remote`。

其餘一切都由該操作決定，與表單傳送的內容無關。Provisa 會覆寫以下欄位：

```python
body.implKind = "source_operation"
body.kind = "mutation"
body.schemaName = OPERATION_SCHEMA[source_type]
body.returns = ""
body.binding = {}
body.materialize = False
body.arguments = [{"name": a, "type": "json"} for a in operation.arguments]
```

每個引數的類型均為 `json`。操作的引數即其 OpenAPI 路徑參數（操作帶請求本文時另加 `body`）、其 GraphQL mutation 引數，或其 gRPC 請求欄位。 來源未提供的操作會被拒絕，傳回 422，`functions.operation_not_offered`。

### 呼叫 {: #calling-it }

Provisa 不會對輸入進行整形、類型化或檢查。每個引數都原樣連同來源的憑證送往遠端服務，遠端服務的回應也原樣傳回。Provisa 負責治理誰可以呼叫、在哪個網域中呼叫、是否需要批准，並記錄該呼叫。

遠端服務如何接收引數：

- **OpenAPI.** 路徑參數填入路徑範本。`body` 是 JSON 請求本文。其餘每個引數都放在查詢字串中。
- **GraphQL.** 引數以類型化變數傳送，每個變數均按遠端結構描述給定的類型宣告。mutation 會回取回應中的純量欄位和列舉欄位，以及其內部物件的這類欄位，最多深入兩層。
- **gRPC.** 這些引數成為 `Service.Method` 的請求訊息。

回應即命令的列：一個物件是一列，物件清單即其各列，其他任何內容都是一列 `{"result": ...}`。

在 GraphQL 中，命令是一個 mutation 欄位，其回應是 JSON 純量。

```graphql
mutation {
  createIssue(input: {repositoryId: "R_kgDO...", title: "Crash on save"})
}
```

在 SQL 介面（pgwire 及其他傳遞 SQL 的介面）上，將每個引數寫成字串中的 JSON 字面值。`'{"title": "x"}'` 是物件，`'"text"'` 是字串，`'3'` 是數字。不是有效 JSON 的字面值會失敗，傳回 422，`functions.json_argument_invalid`。

```sql
SELECT * FROM create_issue('{"repositoryId": "R_kgDO...", "title": "Crash on save"}');
```

在 REST 上，向 `/data/rest/{domain}/commands/{command}` 以 POST 傳送由引數組成的 JSON 物件。`json` 引數在產生的規格中被記載為任意值。

```bash
curl -X POST https://acme.provisa.org/data/rest/engineering/commands/create_issue \
  -H "Content-Type: application/json" \
  -d '{"input": {"repositoryId": "R_kgDO...", "title": "Crash on save"}}'
```

### 拒絕 {: #refusals }

遠端服務的拒絕按其原樣傳回。

| 遠端服務 | Provisa 回應 |
| --- | --- |
| 拒絕該呼叫（HTTP 4xx、GraphQL `errors`、被拒絕的 gRPC 呼叫） | 422，`functions.remote_refused`，附帶 `remote_status` 和 `answer` |
| 失敗（HTTP 5xx） | 502, `functions.remote_refused` |

來源的憑證能否執行該操作，由遠端服務在呼叫該操作時決定。Provisa 無法在註冊時試寫而不真正執行它。

### 批准 {: #approval }

開啟 **需要審批** 後，每次呼叫在執行前都會提交給部署的批准掛鉤。僅當掛鉤批准時才會執行。

- 未設定掛鉤：403，`functions.approval_unavailable`。
- 掛鉤拒絕：403，`functions.approval_denied`，附帶掛鉤給出的原因。

掛鉤會收到呼叫者、角色、命令名稱及其引數。參見 [ABAC 批准掛鉤](security.md#abac-approval-hook)。該旗標儲存為 `Function.requires_approval`，該檢查適用於任何設定了它的命令。

### 寫入表 {: #writes-table }

在 **寫入表** 欄位中填寫該操作所寫入的資料表，格式為 `schema.table`。它必須是該命令自身來源下的已註冊資料表，否則儲存會被拒絕，傳回 422，`actions.written_table_not_registered`。該設定為選用。

遠端服務每接受一次呼叫，Provisa 就將其視為對該資料表的一次寫入。它會捨棄該表的快取回應，將基於它的具體化檢視標記為過期，發出變更事件，執行該表變更時所執行的命令，並在該表被保持為熱狀態時重新載入它。

當該表從其整表複本讀取時（營運方的設定將其置於複本上，或引擎無法就地讀取其資料來源），呼叫之後會請求建置該複本，原因為 `write`。讀取方在新複本取代之前繼續使用舊複本。逐行複製的表或帶有參數欄的表沒有可重建的整表複本。

### 為何不能被組合 {: #why-it-cannot-be-composed }

寫入操作是一個動作，它不轉換資料；包含寫入操作的視圖或具體化視圖會在每次讀取或重新整理時執行一次寫入。因此這個呼叫只能單獨出現。單獨的 `SELECT * FROM create_issue(...)` 會執行它，而同一呼叫放在更大的陳述式中，無論位於連接、子查詢還是投影中，都會被拒絕。

若檢視或具體化檢視的定義呼叫了它，儲存時會被拒絕。只要註冊了任何寫入操作，無法剖析的定義也會被拒絕，因為無法證明它沒有呼叫任何一個。

```text
command 'create_issue' writes to its source and is called on its own: it cannot be composed in a query, a view or a materialized view
```

來源操作亦不是血緣節點。血緣是從視圖及查詢的 SQL 中讀取的，指令在其中作為節點出現，而任何已儲存的定義都不能呼叫來源操作。

## 關聯式來源上的原生 SQL {: #native-sql-on-a-relational-source }

關聯式來源上的 `source_query` 命令，存放以該來源自己的方言編寫的 SQL。它直接在來源上執行，使用 Provisa 已為該來源持有的連線。聯邦引擎和語意層都看不到這段文字。當工作屬於來源自己的 SQL 範疇時使用它，例如多步驟寫入或廠商擴充功能。

binding 以 `sql` 存放文字。它可以是一條語句，也可以是以分號分隔的多條語句：

```yaml
functions:
  - name: add_pair
    source_id: sales-pg
    function_name: add_pair
    returns: ""
    kind: mutation
    impl_kind: source_query
    domain_id: sales
    visible_to: [writer]
    writes_table: public.orders
    arguments:
      - {name: a, type: integer}
      - {name: b, type: integer}
      - {name: r, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: region, type: text}
    binding:
      sql: |
        INSERT INTO public.orders (id, region) VALUES ({{a}}, {{r}});
        INSERT INTO public.orders (id, region) VALUES ({{b}}, {{r}});
        SELECT id, region FROM public.orders WHERE id IN ({{a}}, {{b}}) ORDER BY id
```

在管理 UI 中，選擇 **Native SQL (relational source)** 作為實作，然後選擇數據來源和 SQL。

### 引數 {: #arguments }

以 `{{name}}` 寫引數，與管線命令和語句命令一樣。每次呼叫都會把值轉換為引數所宣告的型別，並作為繫結參數送往資料庫。值絕不會被寫入 SQL 文字，所以 `it's; DROP TABLE public.orders; --` 會被當作那個字串儲存。同一個引數可以隨意使用多次；每次出現都繫結同一個值。

### 一個交易 {: #one-transaction }

語句依序在來源上的同一個交易中執行。任何一條語句失敗，全部都不會提交。全部成功時，全部提交。呼叫回應最後一條語句的資料行，並像任何命令一樣依命令所宣告的輸出欄位檢查。沒有宣告輸出欄位（`output_columns: []`）的命令不回應任何東西。

命令自行開啟並提交它的交易。用戶端在呼叫前後送出的 `BEGIN` 或 `COMMIT` 沒有任何作用，每個命令都是如此。一次呼叫只到達一個數據來源。

### 種類與寫入的資料表 {: #kind-and-written-table }

Provisa 不解析原生 SQL 來判斷它做甚麼。命令是查詢還是變更，取決於你的宣告，而它寫入的資料表就是你在 `writes_table` 中指名的那張。對指名了資料表的命令呼叫之後，Provisa 把該呼叫視為對該資料表的寫入，與[遠端來源的寫入操作](#writes-table)相同：該資料表的快取回應會被丟棄，建立在它之上的具體化檢視會被標記為過期。

### 查詢讀取，變更寫入 {: #a-query-reads-and-a-mutation-writes }

宣告為查詢的命令在唯讀交易中執行，所以資料庫本身會阻止它寫入。如果其文字包含 `INSERT`、`UPDATE`、`DELETE` 或任何其他寫入，PostgreSQL 會以 `read_only_sql_transaction`（SQLSTATE 25006）拒絕。呼叫以該錯誤失敗，且不會提交任何東西。唯讀設定隨交易結束而結束，所以同一連線上的下一次呼叫以讀寫方式開始。宣告為變更的命令以讀寫方式執行。

### 寫入型命令必須單獨呼叫 {: #a-writing-command-is-called-on-its-own }

宣告為變更的原生 SQL 命令不能組合在更大的 SQL 語句中，例如聯結或子查詢，也不能組合在檢視或具體化檢視的定義中。它會在每次讀取該語句或重新整理檢視時寫入，所以 Provisa 會拒絕該語句或定義，並指名該命令。請單獨呼叫它，如 `SELECT * FROM add_pair(10, 11, 'north')`。宣告為查詢的原生 SQL 命令仍可組合。

### 治理 {: #governance }

呼叫的治理方式與預存程序呼叫相同。角色必須持有 `command_execution`、被指派該命令並能到達其網域。開啟 **Requires approval** 時，由部署的批准掛鉤決定每次呼叫。Provisa 不會逐條檢查語句。

### 儲存時會拒絕甚麼 {: #what-is-refused-when-you-save-it }

文字由來源方言自己的分詞器切分為語句。引號字串、以錢號引用的本體或註解內的分號不會結束一條語句。在下列情況，命令會以 422、`actions.native_sql_invalid` 被拒絕：

| 文字 | 原因 |
| --- | --- |
| 指名了 `{{x}}`，而命令沒有宣告引數 `x` | 每個名稱都必須是引數 |
| 從未指名任何已宣告的引數 | 每個引數都必須被使用 |
| 在引號字串中包含 `{{x}}` | 只能靠把值寫入文字來填充它 |
| 包含 `$1` 之類的驅動程式參數 | 請把引數寫成 `{{name}}` |
| 有一條語句以 `BEGIN`、`START`、`COMMIT`、`ROLLBACK`、`END` 或 `ABORT` 開頭 | 命令自行執行交易 |
| 分詞器無法讀取，例如未結束的字串 | 無法切分為語句 |
| 位於非關聯式的數據來源上 | 原生 SQL 在關聯式來源上執行 |
| 位於原生 SQL 命令尚不支援的關聯式來源類型上 | 訊息會指名該類型 |

原生 SQL 命令在 PostgreSQL 數據來源上執行。

## 命令與血緣 {: #commands-and-lineage }

由於每個命令都宣告了自己的輸入與輸出欄位，欄位層級血緣得以**跨越不透明的命令邊界而閉合**。血緣引擎會套用一次污染閉合：每個已宣告的輸出欄位，都推導自每個已宣告的輸入欄位。

**由此而來的實際後果：**輸入合約的寬度決定了這一閉包的精度。窄的輸入只包含命令真正需要的欄，會得到緊湊、易讀的血緣錐。宣告來源關係中的每一欄，則會在每個輸出上大面積扇入。這樣依然正確，因為不會遺失血緣，但會模糊可追溯性。

經驗法則：只傳入命令所需的最小投影，只傳回衍生欄。原樣回傳的輸入會擴大污染錐，所以不要傳回它們。

命令節點在 DAG 中如何呈現、又該怎麼閱讀，見 [血緣](lineage.md)。

## 外連允許清單 {: #egress-allowlist }

`http` 及 `grpc` 指令會呼叫外部端點。每個目標主機都必須出現在部署的 `udf_egress_allowlist` 中。回送位址（`localhost`、`127.0.0.1`、`::1`）一律允許。沒有允許清單時，所有外部輸出都會以 HTTP 403 拒絕，不存在靜默的預設值。

## 主機程式碼 {: #host-code }

`python` 指令在伺服器程序內呼叫一個 `module:attr`，`script` 指令在伺服器主機上執行一個子程序。兩者執行時都能觸及伺服器能觸及的一切：它的記憶體、憑證、檔案和網絡。惡意、有缺陷或貪婪的程式碼可以讀取其中任何東西，耗盡伺服器資源，或令它停機。指令的模型項目只保存對程式碼的參照（`module:attr` 或指令碼路徑），因此當模型被提升到另一個環境時，程式碼本身不會隨模型一起遷移。

部署設定 `commands.allow_host_code` 同時管控這兩種類型。它預設為關閉。在關閉期間：

- 登記任一類型的指令都會被拒絕，無論來自管理 API 還是設定檔；
- 把指令更新為任一類型都會被拒絕；
- 呼叫任一類型的現有指令都會被拒絕，傳回 HTTP 403 及代碼
  `functions.host_code_refused`。

只有營運方可以更改該設定。它位於「部署設定」頁面的「安全」之下，亦可在設定檔或環境中設定：

```yaml
server:
  commands:
    allow_host_code: true
```

```bash
PROVISA_COMMANDS_ALLOW_HOST_CODE=true
```

[程式碼數據來源](code-sources.md) 是受治理的替代方案：它們的程式碼在沙盒中執行，固定在某個版本上，並隨模型一起提升。

### 代碼數據來源沙盒與行程內 python {: #code-source-sandbox-vs-python-in-process }

代碼數據來源的工作處理程序在作業系統的行程沙盒下運行。在 macOS 上，`sandbox-exec` 套用全部拒絕的設定檔，只允許讀取已宣告目錄，以及經由外連代理的網絡存取。在 Linux 上，Landlock 限制檔案系統存取，seccomp 過濾器則阻止建立新的 socket（TCP 除外）。無論哪一種，工作處理程序都不能讀取任意檔案、寫入檔案系統，或連到外連代理允許清單之外的位址。

`python` 命令（`impl_kind: python`）的運作不同。它在伺服器上以行程內方式執行，沒有工作處理程序，也沒有沙盒，擁有與伺服器行程本身相同的存取權。只有在你掌控並信任該可呼叫物件時才使用 `python` 命令。使用者提供的代碼，或任何你希望沙盒化、版本化並隨模型一同升級的代碼，應選用代碼數據來源。

## 呼叫追蹤 {: #invocation-tracing }

每次呼叫都會產生一條追蹤，無論結果如何。追蹤包含指令名稱、傳輸類型、身分模型（DEFINER 或 INVOKER）、輸入關係參照、角色 id 及輸出基數。它由分派器產生，所以任何 `impl_kind` 都無法繞過。

## 在探索器中開啟 {: #opening-in-the-explorers }

當你從命令頁面或資料表的命令清單點擊命令的 Cypher 或 SPARQL 連結時，查詢會立即執行。你馬上看到結果，無需額外的 Run 步驟。

變更命令在 Cypher 探索器中開啟時不會執行。探索器讓它保持未執行，因為立即執行會進行寫入。填好任何參數，然後再刻意運行它。

## 代碼數據來源宣告 {: #code-source-declarations }

代碼數據來源的匯出項，經由其文件註解中的標籤成為命令和資料表。標記為 `@command` 的匯出項是變更；`@query` 是讀取。

在 Node.js 中，標籤是函式上方的 JSDoc 註解行：

```typescript
/**
 * @command Refund an order.
 * @param order_id - The order to refund.
 */
export async function refundOrder(inputs: { order_id: number }): Promise<{ ok: boolean }> {
  // ...
}

/**
 * @query Score orders for a region.
 */
export function scoreOrders(
  inputs: { factor: number },
  orders: TableRef<{ id: number; region: string }>
): Array<{ id: number; score: number }> {
  // ...
}
```

在 Python、Go 和 Rust 中，標籤是 docstring 或文件註解內的行：

```python
def label_pets(payload, session):
    """@query Label pets with a prefix and score."""
    ...

def refund_order(payload, session):
    """@command Refund an order and return the updated row."""
    ...
```

無法識別的標籤是在讀取套件時的錯誤。該數據來源會被拒絕，並按名稱列出每個未知標籤。Node.js 數據來源中，標準的 JSDoc 標籤（`@param`、`@returns` 等）可與 Provisa 的標籤一併使用；Python、Go 和 Rust 只接受 Provisa 的標籤。

你在 docstring 或 JSDoc 註解中寫的說明，會成為命令在 UI 和產生的 API 文件中的說明。

## CLI：provisa metadata export {: #cli-provisa-metadata-export }

`provisa metadata export` 是 shell 層的作業，執行於受治理的 RPC 路徑之外。它向 `/admin/syncing/publish` 傳送請求，觸發正在執行的伺服器按需發佈中繼資料，也就是 Context Sync 頁面上 **Publish now** 所執行的發佈，對象是每個方向包含 Export 的項目。

當設定的 `reconcile_cron` 排程粒度不夠細時，可用它從 cron 或 CI 驅動定時匯出：

```bash
provisa metadata export --api https://acme.provisa.org --token "$PROVISA_API_TOKEN"
```

結束碼 0 = 完整發佈。結束碼 1 = 部分發佈或連線失敗。

完整的旗標參考、驗證選項、多租用戶主機命名以及 cron 範例，見[中繼資料匯出：從命令列](metadata-export.md#from-the-command-line)。

命令會出現在每個環境的 git 投影中。命令及其標籤指派如何在合併與拉取中存續，見 [環境](environments.md)。

## 為你已在使用的程式庫建立命令綁定 {: #creating-command-bindings-for-a-library-you-already-use }

### 命令綁定是甚麼 {: #what-a-command-binding-is }

命令綁定是命令或函式在某一特定語言中使用的名稱。每個命令在 Provisa 開放的每個介面（SQL、Cypher、GraphQL、REST、MCP、SPARQL 等）中，都有一個產生的預設綁定。在某一語言中重新命名綁定，或把命令完全排除在某一語言之外，就是一個明確的宣告。宣告中省略的語言，命令會以產生的名稱出現在那裏。

SPARQL 透過指明命令的 SPARQL 繫結的 `SERVICE` 子句來呼叫命令：

```sparql
SELECT ?step ?label ?key ?relationship WHERE {
  SERVICE <urn:provisa:command:provisa.shortest_path> {
    [] provisa:start_label "Customers" ; provisa:start_key "1" ;
       provisa:end_label "Products" ; provisa:end_key "7"
  }
} ORDER BY ?step
```

每個三元組為一個引數給出字面值，有預設值的引數可以省略。命令宣告的每個輸出欄位都會繫結與它同名的變數，null 則讓該變數保持未繫結。會更改數據或沒有宣告輸出欄位的命令會被拒絕，任何其他服務也是如此。

SQL 是唯一不能排除的語言。其他每個介面都編譯為 SQL，所以只以 Cypher 為目標的命令仍有 SQL 綁定。

傳回不同結果形狀的變體是它自己的命令。APOC 的 `apoc.text.join` 傳回純字串，而你的通用 `text_join` 命令傳回資料行集，這是兩個各有實作的命令。產生符合呼叫方預期形狀的結果，是命令開發者的責任。命令綁定只是一個名稱。引數、治理和授權在命令上只宣告一次，每個綁定共用它們。

有一個詞要分開：詞彙綁定是把本體詞彙附加到欄位上，可在該欄位的 **Bound columns** 分頁中看到。那是另一種機制。請一律完整寫成「命令綁定」。

### 結果的範本 {: #a-template-for-the-result }

命令的 MCP 繫結可以指明一個範本：用來顯示命令結果的 HTML 檔案，以及它需要的輸出欄位。在命令的 Bindings 分頁或設定檔中設定它：

```yaml
functions:
  - name: change_map
    # ...
    output_columns:
      - {name: initiative, type: text}
      - {name: group, type: text}
      - {name: severity, type: integer}
    language_bindings:
      mcp:
        template:
          name: change_map.html
          columns: [initiative, group, severity]
          html: |
            <ul id="map"></ul>
            <script>
              window.addEventListener("message", (event) => {
                if (event.data.method !== "ui/notifications/tool-result") return;
                for (const row of event.data.params.structuredContent.rows) {
                  const item = document.createElement("li");
                  item.textContent = `${row.initiative}: ${row.severity}`;
                  document.getElementById("map").append(item);
                }
              });
            </script>
```

如果命令不傳回範本所需的某個欄位，儲存會被拒絕並指明該欄位。有別名的欄位要按其別名要求，也就是行所帶有的名稱。

支援 MCP Apps 的用戶端會用呼叫者可以讀取的行開啟範本，Provisa 自己的聊天也是如此。每個用戶端還會在工具的答案中以表格形式收到這些行。帶有範本的命令在精簡工具清單和完整工具清單中都會作為工具列出。

範本顯示命令傳回的內容。它的指令碼和樣式必須在檔案之內：頁面以封鎖所有外部位址的內容原則提供，它向用戶端發出的請求會被拒絕。

### 要花多少功夫？ {: #how-much-work-is-it }

這取決於程式庫在哪裏運行。

| 程式庫 | 命令種類 | 工作量 |
| --- | --- | --- |
| 純 SQL 純量運算式 | SQL 運算式範本 | 數分鐘 |
| Python 程式庫 | `python` 命令 | 小 |
| 任何可從命令列呼叫的東西 | `script` 命令 | 小 |
| 以另一種語言寫成的既有服務 | `http` 或 `grpc` 命令 | 中等；服務由你運行 |
| 綁定於另一種運行環境的外掛（例如 Java 寫的 Neo4j 擴充功能） | 把該系統註冊為 Provisa 數據來源並就地查詢 | 視情況而定 |

每一列各有一個實例。

**SQL 運算式範本。** APOC 的 `apoc.text.join(list, sep)` 把清單連接成字串。SQL 的對應是 `array_to_string`。把它宣告為帶 SQL 運算式範本的函式，給 Cypher 命令綁定指定它的 APOC 名稱，其餘交給轉譯器處理：

```yaml
functions:
  - name: text_join
    kind: query
    impl_kind: sql_expression
    binding:
      sql: "array_to_string({list}, {sep})"
    arguments:
      - name: list
        type: String
      - name: sep
        type: String
    language_bindings:
      cypher:
        name: apoc.text.join
```

函式儲存時，轉譯器會把 `{list}` 和 `{sep}` 改寫為每個引擎的方言。壞掉的範本在儲存時就失敗。

**Python 程式庫。** 假設你想讓 `langdetect` 成為受治理的函式。把 `python` 命令指向你程式碼中的可呼叫物件：

```yaml
functions:
  - name: detect_language
    kind: query
    impl_kind: python
    binding:
      callable: myapp.text_functions:detect_language
    arguments:
      - name: text
        type: String
    output_columns:
      - {name: language, type: text}
      - {name: confidence, type: double}
```

`python` 命令在伺服器主機上以行程內方式執行。營運方必須先開啟主機程式碼（參閱[主機程式碼](#host-code)）。

**Script 命令。** `pdfinfo` 是命令列工具。`script` 命令把它包起來：

```yaml
functions:
  - name: pdf_info
    kind: query
    impl_kind: script
    binding:
      argv: ["pdfinfo", "/mnt/files/{file_path}"]
    arguments:
      - name: file_path
        type: String
    output_columns:
      - {name: pages, type: integer}
      - {name: title, type: text}
```

與 `python` 一樣，`script` 命令需要營運方的 `allow_host_code` 設定。

**HTTP 或 gRPC 服務。** 情感評分模型位於 HTTP 端點之後。把它登錄為 `http` 命令，並把它的主機加入外連允許清單：

```yaml
functions:
  - name: score_sentiment
    kind: query
    impl_kind: http
    binding:
      url: https://ml.internal/sentiment
      method: POST
    arguments:
      - name: reviews
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}
          - {name: body, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: sentiment, type: text}
      - {name: score, type: double}
```

**另一種運行環境。** 當程序嵌入在另一個系統中，例如以 Java 寫成的 Neo4j 擴充功能的圖遍歷，直接的做法是把該系統註冊為 Provisa 數據來源並就地查詢。Provisa 把結果與你模型的其餘部分聯邦，無需複製數據。

### 治理 {: #governance_1 }

每個命令都在自己的授權下運行。呼叫者必須同時持有網域和命令的權利。宣告為 SQL 運算式範本的函式不同：它在受治理的查詢內部運行，而不是作為單獨的呼叫，帶有與語句其餘部分完全相同的列級安全。無論哪種方式，呼叫被模擬函式的第三方程式庫，都不會讀到呼叫者角色看不到的資料行。

### Provisa 附帶的 APOC 集 {: #the-apoc-set-provisa-ships }

Cypher 工具和代理框架在撰寫 Cypher 之前會先呼叫 APOC。例如 LangChain 的 Neo4j 整合以 `apoc.meta.data` 讀取圖的結構描述。Provisa 把這些工具所做的 APOC 呼叫，以同一機制的命令宣告形式隨附，位於 `provisa/core/apoc_commands.yaml`。每一個在 Cypher 中綁定其 APOC 名稱，在 SQL 中以自己的名稱提供，並被排除於 GraphQL、REST、MCP 和 SPARQL 之外。

| 種類 | APOC 名稱 | 如何運行 |
| --- | --- | --- |
| 內省 | `apoc.meta.data`、`apoc.meta.schema`、`apoc.schema.nodes` | `builtin` 命令，由執行角色的標籤對照表回答 |
| 函式 | `apoc.text.join`、`capitalize`、`decapitalize`、`lpad`、`rpad`、`indexOf`；`apoc.coll.sum`、`max`、`min`、`contains`、`toSet`、`union`、`flatten`；`apoc.map.fromLists`；`apoc.date.currentTimestamp`；`apoc.convert.toString`、`toInteger`、`toFloat`、`toBoolean`、`toJson` | `sql_expression` 函式，隨查詢下推 |
| 遍歷 | `apoc.path.expand`、`apoc.path.subgraphNodes` | 編譯為它們所走的變長模式，同樣的遞迴 SQL |
| 路徑 | `apoc.path.spanningTree`, `apoc.algo.dijkstra`, `apoc.algo.allSimplePaths` | 一個 `builtin` 命令，以目前的角色逐步讀取關係 |
| 虛擬節點和關係 | `apoc.create.vNode`, `apoc.create.vNodes`, `apoc.create.vRelationship`, `apoc.create.virtual.fromNode`, `apoc.path.elements` | Cypher 語言的一部分，編譯進陳述式的 SQL |

`builtin` 命令運行 Provisa 隨附的代碼，在它的 binding 中指名：

```yaml
functions:
  - name: apoc_meta_data
    kind: query
    impl_kind: builtin
    binding:
      callable: apoc.meta.data
    arguments:
      - name: config
        type: json
    language_bindings:
      cypher:
        name: apoc.meta.data
      graphql:
        exclude: true
      rest:
        exclude: true
      mcp:
        exclude: true
      sparql:
        exclude: true
```

引數可以宣告預設值，所以呼叫可以省略它：不帶引數的 `apoc.meta.data()` 取其預設設定，較舊版本的 LangChain 就是這樣呼叫的。

在較大的 Cypher 語句內呼叫的命令，會指名它產出的欄位，語句的其餘部分讀取這些欄位。這是 LangChain 送出的語句：

```cypher
CALL apoc.meta.data({sample: $SAMPLE})
YIELD label, other, elementType, type, property
WHERE NOT type = 'RELATIONSHIP' AND elementType = 'node'
  AND NOT label IN $EXCLUDED_LABELS
WITH label AS nodeLabel, collect({property: property, type: type}) AS properties
RETURN {label: nodeLabel, properties: properties} AS output
```

由治理模型負責篩選。能讀取 `Employees` 但不能讀取 `Payroll` 的角色，在結果中看到 `Employees` 及其關係。`Payroll` 不存在，LangChain 接著產生的任何 Cypher 都無法引用它。答案中的計數為 null，因為讀取結構描述從不掃描數據。

路徑程序接受語句已用標籤匹配的起始節點、遍歷終止的標籤，以及有界的深度。關係類型可向外走（`TYPE>`）、向內走（`<TYPE`），或在遍歷終止於起點自己的標籤時雙向走：

```cypher
MATCH (p:Person {name: 'Ada'})
CALL apoc.path.subgraphNodes(p, {relationshipFilter: 'KNOWS>', labelFilter: '+Person', maxLevel: 3})
YIELD node
RETURN DISTINCT node.name
```

虛擬節點或關係只存在於建立它的陳述式的答案中。用它把一條路徑畫成一條邊：

```cypher
MATCH (p:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()-[:ASSIGNMENT_EMPLOYEE]->(e:Employees)
RETURN p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e) AS r
```

不會向模型或圖形工作階段寫入任何內容，因此該陳述式不需要寫入權限。你給出的屬性是你的角色讀取到的值，並已套用遮罩。兩端可以是模型節點、你圖形工作階段中的節點或其他虛擬節點。Graph 頁面像繪製其他元素一樣繪製虛擬元素，其詳情會說明它是虛擬的。

| 名稱 | 引數 | 形式 |
| --- | --- | --- |
| `apoc.create.vNode` | `labels`, `props` | 函數，以及產出 `node` 的程序 |
| `apoc.create.vNodes` | `labels`，`props` 的清單 | 為每個映射產出一個 `node` 的程序 |
| `apoc.create.vRelationship` | `from`, `relType`, `props`, `to` | 函數，以及產出 `rel` 的程序 |
| `apoc.create.virtual.fromNode` | `node`, `propertyNames` | 函數：節點的虛擬複製本，帶有你指明的屬性 |
| `apoc.path.elements` | `path` | 函數：路徑的節點和關係，按順序放在一個清單中 |

每個虛擬元素都有自己的 id，是一個任何已儲存的節點或關係都沒有的負數。類型、兩端和屬性都相同的兩個元素是同一個元素。在 Neo4j 中每次呼叫都會建立新的元素，而 `apoc.create.virtual.fromNode` 會保留所複製節點的 id。

沒有繫結任何函數的帶命名空間的函數，例如 `apoc.util.sleep`，會被拒絕。在模型之外操作的程序及其替代方案列在 Cypher 一致性頁面上。它們包括設定標籤和儲存節點的其餘 `apoc.create.*`、`apoc.periodic.iterate` 以及 `apoc.load.*`。
