=== "Docstring"

=== "SDK"

    # 代碼解析器

以 Python、Node、Go 或 Rust 編寫的業務邏輯。

如果你寫過 GraphQL 伺服器，就會熟悉這種模式。代碼解析器是為一種物件類型作答的函數：在 GraphQL 中，標記了 `@table` 的函數*就是*其表類型的 resolver。Provisa 以查詢的參數呼叫它，並對返回的內容進行治理。

與手寫 resolver 的不同之處：

- **受治理。** 可見性、遮罩和行規則作用於函數返回的行，與任何表一樣。
- **批次處理。** 標記為 `@loader` 的函數在一次呼叫中取得一個 join 的所有鍵，即 DataLoader 模式。
- **知道讀取要求甚麼。** 讀取的篩選條件、排序、上限和欄會作為讀取上下文傳給你的函數，由它選擇使用或忽略。
- **隨處可用。** 同一個函數回答 GraphQL、SQL（透過 HTTP、pgwire 和 Arrow Flight）、Cypher（透過 HTTP 和 Bolt）、gRPC、REST、JSON:API 和 MCP。

代碼解析器是在 Provisa 中編寫業務邏輯的三種方式之一。見 [Provisa 中的業務邏輯](business-logic.md)。

## 第一個 resolver {: #an-example }

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Region:
        code: str
        name: str


    def regions() -> list[Region]:
        """Sales regions.

        @table
        """
        return [
            Region(code="emea", name="Europe, Middle East and Africa"),
            Region(code="amer", name="Americas"),
            Region(code="apac", name="Asia Pacific"),
        ]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Region:
        code: str
        name: str


    @table
    def regions() -> list[Region]:
        """Sales regions."""
        return [
            Region(code="emea", name="Europe, Middle East and Africa"),
            Region(code="amer", name="Americas"),
            Region(code="apac", name="Asia Pacific"),
        ]
    ```

提供服務的步驟：

1. 新增一個 `python` 數據來源並指向程式碼：PyPI 套件、Git 提交、上載檔案或資料夾（見[程式碼從哪裡來](#where-the-code-comes-from)）。
2. 儲存。Provisa 安裝並讀取程式碼，把 `regions` 作為一張表提供出來，包含 `code` 和 `name` 兩欄。
3. 數據管家在一個網域（這裡是 `sales`）中註冊該表，並像其他表一樣授予存取權限。

然後在 GraphQL 中讀取它：

```graphql
{
  regions {
    code
    name
  }
}
```

或者在 SQL 中：

```sql
SELECT code, name
FROM sales.regions
```

Node 的用法相同，使用 JSDoc 標籤和 TypeScript 類型：見 [Node](#node)。

每個範例先顯示 docstring 或 JSDoc 中的標籤。它的 **SDK** 分頁顯示用 Provisa 選用的 SDK 寫成的同一個函數：Python 是 `provisa-sdk`，TypeScript 是 `@provisa/sdk`，Go 是 `provisa.dev/sdk/go`，其中每個標籤是一個裝飾器、一個包裝函數或一次註冊。Provisa 把兩者讀作同一個函數。SDK 只多做一件事：你的類型檢查器在你撰寫函數時，就按其標籤的規則約束它，所以返回單一物件的 `@table` 或沒有讀取上下文的 `@loader`，會在你的編輯器中失敗，而不是等到 Provisa 讀取程式碼時才失敗。不匯入任何 Provisa 內容的程式碼照常運作，docstring 形式也保持不變。

## 構建 {: #build }

### 函數會變成甚麼 {: #what-a-function-becomes }

Provisa 讀取程式碼本身的宣告：Python 中的 docstring 和類型提示，Node 中的 JSDoc 標籤和 TypeScript 類型。

| 標籤 | 變成 |
|---|---|
| `@table` | 一張表。函數返回清單或可迭代物件，每個元素是一行。 |
| `@command` | 一個指令，按請求執行。 |
| `@stream` | 一張即時表。函數是產生器，每產出一行就傳送一行。 |
| `@columns` | 一個欄位轉換：輸入一批資料列，每行輸出一個結果。見[欄位轉換](#column-transforms)。 |

- 沒有標籤的函數會被忽略。
- Provisa 不認識的標籤會被拒絕，無法對應的類型也會被拒絕。拒絕訊息會一次列出所有問題，方便你一次改完。

行類型決定欄：

- 文字、數字、布林值、日期和時間戳記對應到相應的欄類型。清單保持為清單，巢狀物件變為具名類型。
- 在 Python 中，行類型可以是 dataclass、`TypedDict`、`NamedTuple`、Pydantic 模型或任何帶註解欄位的類別。Pydantic 模型的行按 `model_dump(by_alias=True)` 的結果傳送，因此帶別名的欄位會成為以別名命名的欄。
- 在 TypeScript 中，行類型可以是介面、類型別名或類別。
- `@table` 函數也可以返回或產出 Arrow 而不是行：Python 中是 pyarrow 的 `Table`、`RecordBatch` 或 `RecordBatchReader`，Node 中是 apache-arrow 的 `Table` 或 `RecordBatch`。Arrow 原樣傳送，其欄按名稱與行類型的欄對應，行類型沒有宣告的欄會被丟棄。Python 會把每一欄轉換成它宣告的類型；Node 中每一欄必須已經是該類型。
- decimal 欄最多容納 29 位整數位和 9 位小數位。位數更多的值會被拒絕並指明名稱，絕不會被四捨五入。
- 註冊表時，欄位本身的文件會成為其欄的描述：Pydantic 的 `Field(description=...)`，或 TypeScript 屬性上的文件註解。
- 寬鬆的行類型（Python 中的 `Any` 或 `dict`，TypeScript 中的 `any`、`unknown` 或 `Record`）沒有可讀取的欄，因此會被拒絕，並指明函數。請宣告一個有型別的行，其欄位就是欄。有型別的行中的單一欄位可以是寬鬆的；它會成為 JSON 欄。

### 表上的標籤 {: #table-tags }

`@table` 一行可以帶有表的標籤：`@table tags=a,b,c`。Provisa 在表首次註冊時套用它們，作為其數據來源所提供的標籤。語法在每種語言中都相同。每個 SDK 都從名稱清單寫出同樣的一行：Python 中是 `@table(tags=["a", "b"])`，TypeScript 中是 `table(fn, { tags: ["a", "b"] })`，Go 中是給 `provisa.Table` 的 `provisa.Tags("a", "b")`，Rust 中是 `table!(f, tags = ["a", "b"])`。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran.

        @table tags=technical
        """
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    @table(tags=["technical"])
    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran."""
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

- 每個名稱都是已存在的標籤，內置的或你所在組織建立的，並且適用於表。註冊會拒絕任何其他標籤，並指明數據來源和該標籤。
- 它們只在表首次註冊時套用一次。之後程式碼的同步不會再次套用或移除它們，所以被人移除的標籤保持移除。
- 每個函數只寫一次 `tags=`，名稱以逗號分隔，沒有空格。第二個 `tags=`、空名稱、重複寫了兩次的名稱，或 `@table` 之後的其他文字，都會被拒絕，並指明函數。
- 標籤屬於表。欄不會以這種方式得到標籤。

### 參數 {: #parameters }

`@table` 或 `@stream` 函數最多接收兩個參數，順序如下：

- **它的輸入**：一個物件，其欄位就是表的參數。在 Python 中是 dataclass、`TypedDict`、`NamedTuple` 或 Pydantic 模型；在 TypeScript 中是介面或類型別名。
- **它的讀取上下文**：一個 `ReadContext`，即讀取對資料列提出的要求（見[讀取上下文](#read-context)）。

兩者都可以省略。任何其他簽名都會被拒絕，並指明函數。這個函數為一個帳戶評分：

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Risk:
        score: float
        reasons: list[str]


    @dataclass
    class RiskInputs:
        account_id: str


    def churn_risk(inputs: RiskInputs) -> list[Risk]:
        """Churn risk of one account.

        @table
        """
        return [Risk(score=0.82, reasons=["no logins in 30 days"])]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Risk:
        score: float
        reasons: list[str]


    @dataclass
    class RiskInputs:
        account_id: str


    @table
    def churn_risk(inputs: RiskInputs) -> list[Risk]:
        """Churn risk of one account."""
        return [Risk(score=0.82, reasons=["no logins in 30 days"])]
    ```

輸入物件的每個欄位都是一個參數。在 GraphQL 中，參數是欄位參數：

```graphql
{
  churnRisk(account_id: "A-1042") {
    score
    reasons
  }
}
```

在 SQL 中，它是一個 `_nf_` 條件：

```sql
SELECT score, reasons
FROM accounts.churn_risk
WHERE _nf_account_id = 'A-1042'
```

- 沒有預設值的欄位是必填的。省略它的讀取會在程式碼執行前被拒絕。
- 有預設值的欄位是選填的。省略時使用你的預設值。
- 欄位本身的文件（Pydantic 的 `Field(description=...)`，或 TypeScript 屬性上的文件註解）會成為其參數的描述。
- 數據管家仍可把選填參數設為必填。
- 參數是輸入，從不是篩選條件。名稱與返回欄相同的欄位，例如 `region`，是 `_nf_region` 輸入。針對 `region` 欄的條件則透過讀取上下文到達你的函數。

命令和 `@columns` 函數保留各自的參數，每個參數是一個獨立的引數。

### 函數能收到甚麼 {: #what-reaches-your-function }

一次呼叫得到讀取的輸入及其讀取上下文，請求的其他內容一概得不到。你的函數永遠看不到是誰在提問。呼叫者的身份和角色留在 Provisa，由它管治函數傳回的列。

### 讀取上下文 {: #read-context }

宣告了 `ReadContext` 參數的函數會被告知，讀取對它的資料列提出了甚麼要求：

| 欄位 | 內容 |
|---|---|
| `filters` | 讀取對某個返回欄設下的每個條件：`column`、`op`（`eq`、`ne`、`gt`、`gte`、`lt`、`lte`、`in`、`like`）和 `value` |
| `order_by` | 讀取的排序鍵：`column`、`descending`、`nulls_first` |
| `limit` | 讀取最多保留的行數，已加上其偏移；每一行都計入時為 none |
| `columns` | 讀取指名的返回欄 |
| `keys` | `@loader` 的 join 鍵（見[批次鍵](#batched-keys)）；其他情況為 none |

=== "Docstring"

    ```python
    from collections.abc import Iterator
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderInputs:
        region: str = "EU"


    def orders(inputs: OrderInputs, context: ReadContext) -> Iterator[Order]:
        """Orders of one region.

        @table
        """
        query = api.orders(region=inputs.region)
        for f in context.filters:
            if f.column == "status" and f.op == "eq":
                query = query.where(status=f.value)  # fetch only what the read keeps
        yield from query
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Stream, table
    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderInputs:
        region: str = "EU"


    @table
    def orders(inputs: OrderInputs, context: ReadContext) -> Stream[Order]:
        """Orders of one region."""
        query = api.orders(region=inputs.region)
        for f in context.filters:
            if f.column == "status" and f.op == "eq":
                query = query.where(status=f.value)  # fetch only what the read keeps
        yield from query
    ```

在 TypeScript 中，用 `import type { ReadContext } from "@provisa/services"`。在 Go 中，輸入結構之後的參數是 `provisa_services.ReadContext`，其欄位為 `Filters`、`OrderBy`、`Limit`（每一行都計入時為 nil）、`Columns` 和 `Keys`。

上下文中的一切都只是提示。Provisa 會把整個語句應用到你的函數返回的行上，因此函數可以忽略其中任何部分，或放寬某個篩選條件，仍然能返回正確的答案。對上限有一條規則成立：

- **如果你應用上限，請先應用每個篩選條件和排序。** 否則就忽略它。在篩選之前就截到上限的函數，會讓 Provisa 得到的行數太少。

只有當讀取限制的是表自己的行時，Provisa 才會給出上限：只讀取這張表，沒有分組、聚合、視窗或 `DISTINCT`，每個條件都是篩選條件之一，每個排序鍵都是欄。當篩選條件把返回欄與一個值比較，並且與其他條件以 `AND` 相連時，才會給出該篩選條件。`OR` 或 `NOT` 之下的條件，或針對運算式的條件，不會給出，其後的上限也不會給出。

上下文適用於直接交給你的函數的讀取，也適用於引擎送往已構建數據來源主機的讀取。落地你的表的讀取給出空的上下文，你的函數會針對其輸入返回整張表（見[讀取一張表](#reading-a-table)）。

### 批次鍵：`@loader` {: #batched-keys }

join 可以連到程式碼表，由另一張表的行提供其參數：例如把客戶與其流失評分關聯起來。預設情況下，Provisa 會為 join 行給出的每組不同參數呼叫一次函數，並把所有這些呼叫放在一個請求裡發給 worker。

標記為 `@loader` 的函數則改為每批呼叫一次，這是 GraphQL 的 DataLoader 推廣開來的模式。

- **接收甚麼。** 該批的鍵會出現在它的讀取上下文 `context.keys` 中：一個雜湊，即一個 dict（TypeScript 中是物件），從每個鍵的穩定雜湊對應到鍵本身。鍵是一個 JSON 物件，包含 join 行為函數各輸入給出的值。輸入物件本身保持預設值。
- **去重。** 每種不同的取值組合只出現一次。
- **稀疏。** 沒有值的欄位不會出現在鍵中，因此會使用函數本身的預設值，與單次呼叫一樣。
- **返回甚麼。** 一個從收到的每個鍵對應到該鍵對應行的雜湊：表的普通行，可以沒有也可以很多。Provisa 把每個鍵的行交給共用該鍵的每個 join 行。
- **按雜湊比對。** 函數會用預設值填補稀疏鍵缺少的欄位，因此它看到的值與 join 行的值不同。雜湊由 Provisa 計算，函數只需原樣返回收到的鍵。
- **類型照常。** 函數仍只宣告其行類型，即行的清單。Go 沒有清單與雜湊的聯合類型，所以 Go 的 loader 宣告 `map[string][]T`（見 [Go](#go)）。
- **批次大小。** 像 DataLoader 的 `maxBatchSize` 一樣設上限，用 `@loader 100` 取代 `@loader`。Provisa 隨後把鍵按該大小分批，並按雜湊合併答案。不設大小時，一批包含所有鍵。
- **拒絕。** 沒有 `ReadContext` 參數的 `@loader`、不是正整數的大小、一個函數上有兩個大小，以及不是 `@table` 的任何東西上的 `@loader`。

當一次處理多個鍵的呼叫比多次處理一個鍵的呼叫更好時，使用 `@loader`：

- 在一次向量化運算中對整批數據執行模型評分。
- 把請求批次發給一次能接收多個輸入的 API 或語言模型。
- 每批只做一次準備工作，例如載入模型或開啟連線。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None
        plan: str = "basic"
        region: str = "US"


    @dataclass
    class Score:
        customer_id: str
        score: float


    def churn_score(
        inputs: ScoreInputs, context: ReadContext
    ) -> list[Score] | dict[str, list[Score]]:
        """Churn score of each customer in the batch.

        @table
        @loader
        """
        given = {"customer_id": inputs.customer_id, "plan": inputs.plan, "region": inputs.region}
        keys = context.keys or {"": given}
        rows = {h: {"plan": "basic", "region": "US", **key} for h, key in keys.items()}
        scores = MODEL.predict(features(list(rows.values())))  # one vectorized call for the batch
        out = {h: [Score(r["customer_id"], s)] for (h, r), s in zip(rows.items(), scores)}
        return out if context.keys else out[""]  # a loader call returns the hash of key to rows
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table
    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None
        plan: str = "basic"
        region: str = "US"


    @dataclass
    class Score:
        customer_id: str
        score: float


    @table(loader=True)
    def churn_score(
        inputs: ScoreInputs, context: ReadContext
    ) -> list[Score] | dict[str, list[Score]]:
        """Churn score of each customer in the batch."""
        given = {"customer_id": inputs.customer_id, "plan": inputs.plan, "region": inputs.region}
        keys = context.keys or {"": given}
        rows = {h: {"plan": "basic", "region": "US", **key} for h, key in keys.items()}
        scores = MODEL.predict(features(list(rows.values())))  # one vectorized call for the batch
        out = {h: [Score(r["customer_id"], s)] for (h, r), s in zip(rows.items(), scores)}
        # A loader call returns the hash of each key to its rows; a single call returns the rows.
        return out if context.keys else out[""]
    ```

    `@table(loader=100)` 即 `@loader 100`。

與客戶表 join 時，它的上下文會帶有類似 `{"9f2c...": {"customer_id": "637", "plan": "pro", "region": "EU"}, "41ab...": {"customer_id": "638"}, ...}` 的鍵。第二個鍵只帶 `customer_id`，因此其方案和區域取預設值。函數返回 `{"9f2c...": [...], "41ab...": [...], ...}`。

### 欄位轉換：`@columns` {: #column-transforms }

標記為 `@columns` 的函數會根據你已有資料列的欄位計算出新欄位：把地址拆分成各個部分、對描述進行分類，或豐富一個名稱。它接收一批資料列，並按相同順序為每行傳回一個結果。

每個參數是一個輸入欄位，以該批次按行順序排列的值清單形式傳入。函數傳回一個清單，每個輸入行對應一個物件，物件的欄位就是輸出欄位。用 Python 寫：

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Address:
        street: str
        city: str
        country: str


    def clean_address(raw_address: list[str]) -> list[Address]:
        """Each raw address of the batch, as its parts.

        @columns
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Batch, Results, columns


    @dataclass
    class Address:
        street: str
        city: str
        country: str


    @columns
    def clean_address(raw_address: Batch[str]) -> Results[Address]:
        """Each raw address of the batch, as its parts."""
        ...
    ```

在 TypeScript 中，把它宣告為 `clean_address(raw_address: string[]): Promise<Address[]>`，並在其 JSDoc 中加上 `@columns`。

你把它登記為指令，像其他指令一樣一次登記一個：在 **Commands** 頁面上選擇數據來源，它的 `@columns` 函數就會出現在可選清單中。函數的宣告提供輸入欄位和輸出欄位。把它登記到一個網域，並指定可以使用它的角色。

在 select 清單中套用它，它的輸出欄位會取代這次呼叫：

```sql
SELECT id, clean_address(raw_address) FROM suppliers
```

這會傳回 `id, street, city, country`。如果需要其他名稱，請在外層查詢中重新命名輸出。呼叫必須是陳述式自身 select 清單中的一項：Provisa 在資料列讀取之後才對其執行函數，因此出現在 `WHERE`、`JOIN`、`GROUP BY` 中或嵌在其他運算式裏的呼叫都會被拒絕，為呼叫加別名亦會被拒絕。每個輸出欄位都是投影血緣中一個具名的步驟。

**串流。** 欄位轉換以串流方式進行。語句以 Arrow 記錄批次讀取其輸入；每批在送往 worker 之前被切成 1,000 行，worker 的輸出欄在該批得到答覆後立即傳遞下去。結果從不整體具體化，所以無論行數多少，記憶體都保持平穩，而且最早的行在最後的行被讀取之前就已到達呼叫者。順序保持不變。

當你在數據來源表單上設定多於一個 worker 時（其 mapping 中的 `workers`，見 [dev 模式與 worker](#workers)），各 worker 會並行執行批次；每增加一個 worker 就增加一份吞吐量。在兩次呼叫之間不保留狀態的函數受益最大。如果某批傳回的結果數與它收到的行數不同，就會被拒絕，並指明是哪個函數。

函數可以呼叫 Provisa 的服務，其中包括 LLM 服務，因此一次模型呼叫就能清理、分類或豐富整批資料。每次呼叫都會像數據來源的其他呼叫一樣被計量並受數據來源的上限約束（[呼叫模型](#calling-a-model)）。

套用了欄位轉換的檢視表會被落地，無論你是否把它宣告為具體化檢視表：Provisa 會像建置具體化檢視表那樣建置它，按批對檢視表的資料列呼叫函數並儲存結果，檢視表隨後從這張儲存的資料表中讀取。之後陳述式就可以像對待其他欄位一樣，對輸出欄位進行篩選、連接或分組。每次檢視表重新整理時，輸出都會按其新鮮度宣告重新計算。它們沒有自己的排程。

#### CTE 中的欄位轉換 {: #column-transforms-in-ctes }

欄位轉換也可以出現在公用表運算式（CTE）中。該 CTE 會成為一個暫存步驟。Provisa 先單獨執行它：讀取其輸入、以每批 1,000 行把資料列送給函數，並把豐富後的資料列落地到工作階段的暫存表中。語句的其餘部分隨後針對該表執行。

```sql
WITH enriched AS (
    SELECT id, region, clean_address(raw_address) FROM suppliers
)
SELECT region, COUNT(*) AS n
FROM enriched
WHERE country = 'DE'
GROUP BY region
```

`WHERE country = 'DE'` 篩選條件無法下推越過轉換（該欄是計算出來的），所以它在 CTE 暫存之後才執行。但針對輸入欄的條件可以下推到 CTE 的讀取中，語句其他部分的 join 鍵也可以在呼叫函數之前限制 CTE 的行，因此只有語句真正用到的行才會被豐富。

適用兩條下推規則：

- 針對輸入欄的條件，如果其值在語句執行前已知（字面值、綁定參數、工作階段變數），會立即下推到 CTE 的讀取中。
- 當 CTE 在其輸入欄上與另一個關係做內連接時，那一方先執行，它的鍵會限制 CTE 的讀取。

每條規則只在不改變答案的地方套用。針對計算出的輸出欄的條件、`OR` 之下的條件，以及外連接，都不會觸發下推。

沒有欄位轉換的語句，其編譯和執行方式與以往完全相同；只有在呼叫了轉換時才會進入暫存邏輯。

### 寫入表：命令 {: #writes }

對程式碼表的 SQL 和 GraphQL 寫入會交給其數據來源的命令。`@command` 按其輸入類型綁定到表的某個操作：

| 操作 | 命令接收 |
|---|---|
| `INSERT` | `rows`：表的行類型的清單 |
| `UPDATE` | `keys` 和 `changes`：表的主鍵值清單，然後是一個帶有行類型部分欄位的物件，每個欄位都是選填 |
| `DELETE` | `keys` |

鍵值是由表的鍵欄組成的物件；當鍵只有一欄時，就是該值本身。更新或刪除需要表有主鍵。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderChanges:
        status: str | None = None
        total: float | None = None


    def add_orders(rows: list[Order]) -> int:
        """@command"""
        return api.create(rows)


    def set_orders(keys: list[int], changes: OrderChanges) -> int:
        """@command"""
        return api.update(keys, changes)


    def remove_orders(keys: list[int]) -> int:
        """@command"""
        return api.delete(keys)
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderChanges:
        status: str | None = None
        total: float | None = None


    @command
    def add_orders(rows: list[Order]) -> int:
        return api.create(rows)


    @command
    def set_orders(keys: list[int], changes: OrderChanges) -> int:
        return api.update(keys, changes)


    @command
    def remove_orders(keys: list[int]) -> int:
        return api.delete(keys)
    ```

寫入的方式與任何表相同：

- 寫入像任何寫入一樣受治理：角色的寫入限制指明它可以設定的欄，它的行規則會加到更新或刪除的 `WHERE` 中。
- `INSERT` 的行分批到達插入命令。
- `UPDATE` 或 `DELETE` 先讀取它所涉及的行：對表的鍵欄做一次普通讀取，範圍是語句自己的 `FROM` 和 `WHERE`（包括 join），按任何讀取的方式路由。然後以這些鍵呼叫命令。`SET` 按行計算的更新（`SET total = total * 2`）會對每組不同的變更呼叫一次。
- 受影響的數目是寫入的行數或給出的鍵數。
- 對該表的 GraphQL 變更按同樣的方式進行。
- 讀取和呼叫不屬於同一個事務，所以兩者之間某一行可能已經改變。

當兩個命令都符合同一個操作時，用 `@insert <table>`、`@update <table>` 或 `@delete <table>` 標記哪一個是，其中 `<table>` 是該表的 `@table` 函數。兩個都符合而沒有標籤時，註冊該表時會被拒絕，標籤標在不符合的命令上時也一樣。寫入沒有綁定命令的表會被拒絕，並指明該操作。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    def import_orders(rows: list[Order]) -> int:
        """The insert of orders.

        @command
        @insert orders
        """
        return api.create(rows)
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @command(insert="orders")
    def import_orders(rows: list[Order]) -> int:
        """The insert of orders."""
        return api.create(rows)
    ```

    `@command(update="orders")` 和 `@command(delete="orders")` 是另外兩種。

### 關聯兩張表：代碼解析器 {: #code-resolvers }

有時候，相等的欄值並不能告訴你兩張表的哪些行屬於一起。一家店位於某個區域之內，一份文件與另一份相似，或者一個名稱幾乎相符。代碼解析器用你自己的演算法來決定。它是一個 `@query`，以來源表和目標表作為它的兩個表參數，按此順序，並為每個匹配返回一行。每一行帶有兩邊各自的鍵，以及你計算出的任何其他欄，例如分數。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int
        lat: float
        lon: float


    @dataclass
    class Region:
        id: int
        polygon: str


    @dataclass
    class Match:
        store_id: int
        region_id: int
        score: float


    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        """@query"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int
        lat: float
        lon: float


    @dataclass
    class Region:
        id: int
        polygon: str


    @dataclass
    class Match:
        store_id: int
        region_id: int
        score: float


    @query
    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        ...
    ```

把函數登記為命令。然後在 Relationships 頁面上新增一個目標類型為 **Code resolver** 的關係。選擇來源表及其鍵、目標表及其鍵、解析器，以及它的行中保存各個鍵的欄。Provisa 把這個選擇保存為它已有種類的物件：

- 一個建立在解析器呼叫之上的具體化檢視表，`SELECT * FROM stores_in_regions('retail.stores', 'geo.regions') AS m`，以你給定的 id 命名；
- `<id>`，一個從來源表經由該檢視表連到目標表的連接關係。Cypher 把它作為一條以 id 的大寫命名的邊提供，匹配的其他欄是它的屬性：`MATCH (s)-[m:STORE_REGIONS]->(r) RETURN s.id, m.score, r.name`。GraphQL 把它作為一個以 id 命名的欄位提供，連到匹配的目標行：`stores { store_regions { name } }`。分數不是 GraphQL 欄位；請在 Cypher 中讀取。該檢視表不是 Cypher 節點。

- **已落地。** 匹配被保存為一張表。當任一張表變更時，Provisa 會重新計算，最遲在重新整理間隔之後。針對命令呼叫的檢視表，會把呼叫所給的表算作它的輸入。匹配無法在每次讀取時計算：Provisa 在展開語句所讀取的檢視表之前就執行命令呼叫，所以只以 SQL 保存的檢視表永遠不會呼叫它的解析器。
- **受治理。** 構建以組織管理員的身份讀取兩張表，與任何具體化檢視表的構建相同。檢視表的欄對能看見兩個鍵的角色可見。沿著 `<id>` 走，是在讀者自己的行規則和欄可見性之下讀取檢視表和目標表。
- **拒絕。** 不是代碼 `@query` 的命令、不是剛好接收兩張表的命令、接收任何其他引數的命令，或其行缺少任一個鍵的命令，在你儲存關係時會被拒絕，並說明原因。
- **一個整體。** 檢視表和關係帶有同一組的 id，你只能把它們作為一組來更改或停用。Relationships 頁面在關係上提供 **Change code resolver** 和 **Retire code resolver**。在它們各自的頁面上單獨編輯或刪除任何一個都會被拒絕，並指明該組。停用該組會同時停用兩者，它們的名稱仍被佔用。

#### 以增量方式保持匹配：`@change` {: #code-resolver-change }

預設情況下，每次重新整理都會重新執行解析器並取代全部匹配。當這樣代價太高時，在同一個數據來源上再加一個函數，標記為 `@change`。Provisa 隨後只向它詢問自上次執行以來發生變化的匹配。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int


    @dataclass
    class Region:
        id: int


    @dataclass
    class Changed:
        store_id: int
        region_id: int
        removed: bool
        seq: int


    def store_regions_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``.

        @change table=store_regions
        @change key=store_id,region_id
        @change removed=removed
        @change cursor=seq
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import change
    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int


    @dataclass
    class Region:
        id: int


    @dataclass
    class Changed:
        store_id: int
        region_id: int
        removed: bool
        seq: int


    @change(table="store_regions", key=["store_id", "region_id"], removed="removed", cursor="seq")
    def store_regions_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``."""
        ...
    ```

函數自己的 `Store` 和 `Region` 只指明它讀取的鍵欄。

四行標籤說明只有你才知道的事情。

| 行 | 說明 |
|---|---|
| `table=` | 這個函數負責保持最新的落地表。對代碼解析器而言，就是你給該組的 id。 |
| `key=` | 識別一個匹配的欄，以逗號分隔。 |
| `removed=` | 當某個匹配不再成立時為 true 的欄。 |
| `cursor=` | 其值決定變更順序的欄。 |

函數接收解析器的兩張表，以及多一個參數：游標。Provisa 傳入上一次成功執行之後它所儲存的最大游標值。你的函數返回在它之後發生變化的匹配。Provisa 按鍵對每個返回的行做 upsert，並刪除其 removed 欄為 true 的行的鍵。函數永遠不需要知道匹配儲存在哪裏。

首次執行以及每次完整重建時，Provisa 不傳游標，你的函數返回每一個匹配。同一個函數同時服務這兩種情況，所以請讓沒有游標的分支返回完整結果。

在 Relationships 頁面的代碼解析器表單中開啟它。勾選 **Keep matches incrementally**，然後設定 **Whole rebuild every (seconds)**。間隔是必填的。完整重建會糾正變更所遺漏的任何東西，沒有間隔 Provisa 不會儲存該設定。管理員對檢視表做的完整重新整理也是一次完整重建。

你自己針對代碼命令定義的檢視表，在它的 **Load** 分頁上有同樣的設定，名為 **Incremental maintenance**，並有自己的 **Whole rebuild every (seconds)**。

- **沒有 `@change` 就不可用。** 當解析器的數據來源沒有為該表宣告 `@change` 函數時，該勾選框被停用，它的說明圖示會這樣說。經由其他途徑（例如 API）開啟它的儲存會以同樣的原因被拒絕。
- **關閉即完整。** 設定關閉時，每次重新整理都執行解析器自己的函數，`@change` 從不被呼叫。
- **被拒絕的結果。** 當返回的行缺少鍵欄、同一個結果中同一個鍵出現兩次，或返回的游標早於已儲存的游標時，重新整理會失敗、不套用任何東西並保留舊游標。檢視表的最後一個錯誤會指明函數和該行的問題。

### 程式碼從哪裡來 {: #where-the-code-comes-from }

- **一個套件。** Node 用 npm 套件，Python 用 PyPI 套件，Go 用 Go 模組，固定到確切版本（Go 模組的版本形如 `v1.2.0`）。
- **一個 Git 儲存庫。** 完整的 40 字元提交，如果程式碼不在頂層則指定子目錄。
- **一次上載。** 程式碼的 `.zip`、`.tgz` 或 `.tar.gz`。
- **你電腦上的資料夾。** **選擇資料夾**會在瀏覽器中把資料夾壓縮成 zip（排除 `node_modules`、`.venv`、`__pycache__` 和 `.git`），並作為數據來源的封存檔上載。在能保留資料夾的瀏覽器（Chrome、Edge）中，**儲存**會重新壓縮並再次傳送；其他瀏覽器會再次要求你選擇資料夾。
- **伺服器上的目錄。** 在單一組織的安裝中，可以是營運人員允許的目錄之下的某個目錄。它在原處被讀取，因此修改會被下一次查詢讀到。多組織的伺服器會拒絕它。

除伺服器目錄外，每種來源都是固定的，因此數據來源執行的正是儲存時的程式碼。

- **入口模組。** 當 Python 程式碼有多個頂層模組時，指明從哪個進入。
- **套件。** Go 程式碼是一個模組；它的函數屬於一個套件，即模組的根套件，除非你以目錄指定另一個（`feeds`）。
- **在 VS Code 中開啟。** 伺服器目錄會在你安裝的 VS Code 中開啟；Git 來源會在 vscode.dev 上按其提交開啟。套件或上載沒有此連結。

### 安裝依賴項 {: #installing-dependencies }

有依賴項的程式碼需要鎖定檔，每次安裝都嚴格按它進行。沒有鎖定檔時，宣告了依賴項的套件會被拒絕，拒絕訊息會提示你加入一個。

| 執行環境 | 鎖定檔 |
|---|---|
| Node.js | `package-lock.json` 或 `npm-shrinkwrap.json` |
| Bun | `bun.lock` 或 `bun.lockb` |
| Deno | `deno.lock` |
| Python | `uv.lock`（及其 `pyproject.toml`）、`pylock.toml`，或每行都帶 `--hash` 的 `requirements.txt` |
| Go | `go.sum` |

- **自帶或另給。** 自帶鎖定檔的程式碼從它安裝：帶鎖定檔的 Git 儲存庫、上載或資料夾，或作者發佈了 `npm-shrinkwrap.json` 的 npm 套件（npm 從不發佈 `package-lock.json`）。大多數 npm 套件和 PyPI 上的 Python 套件都不自帶，因此請在旁邊另給一個。
- **為甚麼重要。** 沒有鎖定檔時，同一份程式碼的兩次安裝可能不同，今天通過的測試明天可能因新的依賴項版本而失敗。
- **構建好的映像本身就是固定的。** 一旦你[構建數據來源的映像](#running-on-a-remote-host)，依賴項就在映像裡。鎖定檔對 dev 模式和每次新構建都有意義。
- **不執行安裝腳本。** npm 使用 `--ignore-scripts` 安裝，Python 只安裝 wheel，從不從原始碼發行版構建。Go 在取得模組時不執行任何程式碼，每個模組都會對照程式碼的 `go.sum` 檢查；沒有被它涵蓋的模組會被拒絕並指明名稱。
- **你的登錄庫。** 套件來自你所在組織自己的 npm 登錄庫、PyPI 索引、Go 模組代理和 Git 主機，只需在 **Admin → Package registries** 下填寫一次。公共 npm 登錄庫、PyPI 和 Go 模組代理無需填寫。見 [Package Registries](package-registries.md)。
- **快取。** 安裝按程式碼的內容雜湊快取，同一份程式碼只安裝一次。

數據來源表單會顯示一個連結，指向你所選語言的參考章節：Python、Node、Go、Rust 或 Spark。該連結在應用內的 Docs 頁面中開啟到該章節。

### Node {: #node }

- Node 程式碼可運行在 Node.js、Bun 或 Deno 上，由你選擇。
- 標籤寫在 JSDoc 中，類型來自 TypeScript。

TypeScript 版的評分帳戶：

=== "JSDoc"

    ```typescript
    export interface Risk {
      score: number;
      reasons: string[];
    }

    export interface RiskInputs {
      account_id: string;
    }

    /** Churn risk of one account.
     * @table
     */
    export async function churnRisk(inputs: RiskInputs): Promise<Risk[]> {
      return [{ score: 0.82, reasons: ["no logins in 30 days"] }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Risk {
      score: number;
      reasons: string[];
    }

    export interface RiskInputs {
      account_id: string;
    }

    /** Churn risk of one account. */
    export const churnRisk = table(async function churnRisk(inputs: RiskInputs): Promise<Risk[]> {
      return [{ score: 0.82, reasons: ["no logins in 30 days"] }];
    });
    ```

    每個包裝函數都返回傳入的函數。它的類型帶有標籤，這是宣告所保留的一切，所以匯出是一個 `const`。

TypeScript 版的批次 `churnScore`：

=== "JSDoc"

    ```typescript
    import type { ReadContext } from "@provisa/services";

    declare function predict(rows: object[]): Promise<number[]>; // your model client

    export interface ScoreInputs {
      customer_id?: string;
      plan?: string;
      region?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch.
     * @table
     * @loader
     */
    export async function churnScore(
      { customer_id = "", plan = "basic", region = "US" }: ScoreInputs,
      context: ReadContext,
    ): Promise<Score[] | Record<string, Score[]>> {
      const keys = context.keys ?? { "": { customer_id, plan, region } };
      const rows = Object.entries(keys).map(([h, key]) => ({
        h,
        customer_id: String(key.customer_id),
        plan: String(key.plan ?? "basic"),
        region: String(key.region ?? "US"),
      }));
      const scores = await predict(rows); // one call for the whole batch
      const out: Record<string, Score[]> = Object.fromEntries(
        rows.map((row, i) => [row.h, [{ customer_id: row.customer_id, score: scores[i] }]]),
      );
      // A loader call returns the hash of each key to its rows; a single call returns the rows.
      return context.keys ? out : out[""];
    }
    ```

=== "SDK"

    ```typescript
    import { table, type ReadContext } from "@provisa/sdk";

    declare function predict(rows: object[]): Promise<number[]>; // your model client

    export interface ScoreInputs {
      customer_id?: string;
      plan?: string;
      region?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch. */
    export const churnScore = table(
      async function churnScore(
        { customer_id = "", plan = "basic", region = "US" }: ScoreInputs,
        context: ReadContext,
      ): Promise<Score[] | Record<string, Score[]>> {
        const keys = context.keys ?? { "": { customer_id, plan, region } };
        const rows = Object.entries(keys).map(([h, key]) => ({
          h,
          customer_id: String(key.customer_id),
          plan: String(key.plan ?? "basic"),
          region: String(key.region ?? "US"),
        }));
        const scores = await predict(rows); // one call for the whole batch
        const out: Record<string, Score[]> = Object.fromEntries(
          rows.map((row, i) => [row.h, [{ customer_id: row.customer_id, score: scores[i] }]]),
        );
        // A loader call returns the hash of each key to its rows; a single call returns the rows.
        return context.keys ? out : out[""];
      },
      { loader: true },
    );
    ```

    `{ loader: 100 }` 即 `@loader 100`。

### Go {: #go }

- Go 程式碼作為一個程式運行：Provisa 針對程式碼的每個版本，用固定的 Go 工具鏈（1.27.3）把你的套件一次性編譯進它的主機。要求更新 Go 版本的 `go.mod` 會被拒絕。
- 標籤寫在文件註解中，每個標籤各佔一行，類型來自函數的簽名。匯出的函數會被提供；方法或未匯出的函數不會。
- 函數可選地先接收一個 `context.Context`，在讀取停止時被取消，然後是一個包含其輸入的結構，再然後是讀取上下文，即 `provisa_services.ReadContext`。三者每一個都可以省略。輸入的指標欄位是選填輸入；任何其他欄位是必填。
- 欄位按 `encoding/json` 的命名方式命名：它的 `json` 標籤，否則是它的 Go 名稱。
- `@table` 返回 `[]T`、`([]T, error)`、`iter.Seq[T]` 或 `iter.Seq2[T, error]`。`@stream` 返回 `iter.Seq2[T, error]`；產出帶有錯誤的行會以該錯誤結束串流。
- 帶有自己常數的 `string` 類型是由這些常數構成的列舉；`time.Time` 是時間戳記。
- `@loader` 接收讀取上下文並返回 `map[string][]T`，即從它收到的每個鍵的雜湊對應到該鍵的行，可帶或不帶 error。Go 沒有清單與映射的聯合類型，所以不是 join 發出的讀取不會給出鍵，loader 的行就是它所回答的每個鍵的行。
- Go 不提供 `@discover`：它只從 Python 代碼數據來源讀取。

Go 版本的評分帳戶：

=== "Doc comment"

    ```go
    package scoring

    import "context"

    type Risk struct {
    	Score   float64  `json:"score"`
    	Reasons []string `json:"reasons"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    //
    // @table
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82, Reasons: []string{"no logins in 30 days"}}}, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Risk struct {
    	Score   float64  `json:"score"`
    	Reasons []string `json:"reasons"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82, Reasons: []string{"no logins in 30 days"}}}, nil
    }

    var _ = provisa.Table[RiskInputs, Risk](ChurnRisk)
    ```

SDK 分頁以 `provisa.dev/sdk/go` 註冊函數，這是一個普通模組，由你的 `go.mod` 要求、`go.sum` 固定。註冊是一個套件層級的 `var _ =`，其值指明套件中一個匯出的頂層函數；Provisa 把它讀作它所代表的標籤，無論匯入時用了甚麼名稱：

| 註冊 | 標籤 |
|---|---|
| `provisa.Table[I, R](F)`, `provisa.Stream[I, R](F)` | `@table`, `@stream` |
| `provisa.Command(F)`, `provisa.Query(F)`, `provisa.Columns(F)` | `@command`, `@query`, `@columns` |
| `provisa.OnStart(F)`, `provisa.OnStop(F)`, `provisa.Health(F)` | `@on-start`, `@on-stop`, `@health` |
| `provisa.Change(F, "t", []string{"k"}, "removed", "seq")` | `@change table=t`, `key=k`, `removed=removed`, `cursor=seq` |
| 選項 `provisa.Requires("NAME")`, `provisa.Requires("NAME", provisa.Secret)` | `@requires NAME`, `@requires NAME:secret` |
| 表選項 `provisa.Loader()`, `provisa.Loader(N)` | `@loader`, `@loader N` |
| 命令選項 `provisa.Insert("t")`, `provisa.Update("t")`, `provisa.Delete("t")` | `@insert t`, `@update t`, `@delete t` |

- `I` 是輸入結構，函數沒有輸入時用 `provisa.NoInputs`，`R` 是行。Go 不會透過 SDK 的約束推斷這兩者，所以由你寫出。
- 編譯器會對照標籤的規則，檢查 `Table`、`Stream`、`OnStart`、`OnStop` 或 `Health` 函數的簽名。命令、查詢、欄位轉換或變更函數可以接收任何參數，所以 Provisa 在讀取程式碼時檢查它們。
- 每個選項的引數都是常數。指名閉包、方法或變數的註冊、不是常數的選項，以及套件層級註冊之外的 SDK 呼叫，都會被拒絕，並分別指明。
- `provisa.TableRef[Row]` 是命令或查詢接收的表。以 doc-comment 寫的來源則自行宣告泛型 `TableRef` 類型；Provisa 按名稱認得兩者。
- 欄別名 `provisa.Text`、`BigInt`、`Double`、`Boolean`、`Timestamp` 和 `Json` 就是它們所指名的 Go 類型。
- `provisa.ReadContext` 是 SDK 寫法所接收的讀取上下文，與 `provisa_services.ReadContext` 相同；Provisa 兩者都接受。

### Rust {: #rust }

- Rust 程式碼是一個函式庫 crate。Provisa 針對程式碼的每個版本，用固定的 Rust 工具鏈把你的 crate 一次性編譯進它的主機。比該工具鏈更新的 `rust-version` 會被拒絕。
- 標籤寫在 `///` 文件註解中，每個標籤各佔一行，類型來自函數的簽名。crate 根部的 `pub fn` 會被提供；模組中的函數或不是 `pub` 的函數不會。
- `@table` 或 `@stream` 函數可以不接收任何參數、接收一個包含其輸入的結構、接收其讀取上下文，或先接收輸入再接收讀取上下文。`Option` 欄位是選填輸入；任何其他欄位是必填。命令按值接收參數，從不借用。
- 讀取上下文是你宣告並命名為 `ReadContext` 的結構，帶有你讀取的[讀取上下文](#read-context)的欄位。Provisa 按名稱認得它，並給它 serde 對上下文產生的內容。
- 欄位按 serde 的命名方式命名：`rename`、`rename_all`、`skip`、`flatten` 和 `default` 都會被讀取。
- `@table` 返回 `Vec<T>` 或 `impl Iterator<Item = T>`。`@stream` 返回迭代器；是 `Result` 的項目會以其錯誤結束串流。結尾的 `Result<T, E>` 是函數失敗的方式。
- 由單元變體組成的列舉是由它們的名稱構成的列舉。chrono 的 `DateTime` 是時間戳記，`NaiveDate` 是日期，rust_decimal 的 `Decimal` 是 numeric，serde_json 的 `Value` 是 json。
- 函數既不是 `async` 也不是泛型。
- `@loader` 返回一個從每個鍵的雜湊對應到該鍵的行的映射，即 `HashMap<String, Vec<T>>` 或 `BTreeMap`。不是 join 發出的表讀取不會給出鍵，Provisa 取函數所回答的每個鍵的行。
- `@discover` 只從 Python 代碼數據來源讀取。

Rust 版本的評分帳戶：

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize)]
    pub struct Risk {
        pub score: f64,
        pub reasons: Vec<String>,
    }

    #[derive(Deserialize)]
    pub struct RiskInputs {
        pub account_id: String,
    }

    /// The churn risk of one account.
    ///
    /// @table
    pub fn churn_risk(inputs: RiskInputs) -> Result<Vec<Risk>, String> {
        let _ = inputs.account_id;
        Ok(vec![Risk { score: 0.82, reasons: vec!["no logins in 30 days".into()] }])
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize)]
    pub struct Risk {
        pub score: f64,
        pub reasons: Vec<String>,
    }

    #[derive(Deserialize)]
    pub struct RiskInputs {
        pub account_id: String,
    }

    /// The churn risk of one account.
    pub fn churn_risk(inputs: RiskInputs) -> Result<Vec<Risk>, String> {
        let _ = inputs.account_id;
        Ok(vec![Risk { score: 0.82, reasons: vec!["no logins in 30 days".into()] }])
    }

    provisa_sdk::table!(churn_risk);
    ```

SDK 分頁以 `provisa-sdk` crate 註冊函數，這是你的 `Cargo.toml` 中的一個普通依賴項，本身沒有任何依賴項。註冊是在 crate 根部呼叫的巨集，指名 crate 根部的一個 `pub fn`。Provisa 把它讀作它所代表的標籤：

| 註冊 | 標籤 |
|---|---|
| `table!(f)`, `stream!(f)` | `@table`, `@stream` |
| `command!(f)`, `query!(f)`, `columns!(f)` | `@command`, `@query`, `@columns` |
| `on_start!(f)`, `on_stop!(f)`, `health!(f)` | `@on-start`, `@on-stop`, `@health` |
| `change!(f, table = "t", key = ["k"], removed = "r", cursor = "c")` | `@change table=t`, `key=k`, `removed=r`, `cursor=c` |
| 選項 `requires = "NAME"`, `secret = "NAME"` | `@requires NAME`, `@requires NAME:secret` |
| 命令選項 `insert = "t"`, `update = "t"`, `delete = "t"` | `@insert t`, `@update t`, `@delete t` |
| 表選項 `loader = true`, `loader = N` | `@loader`, `@loader N` |

- Provisa 按路徑認得註冊：`provisa_sdk::table!`、你的 `Cargo.toml` 給依賴項的名稱（`p = { package = "provisa-sdk", ... }` 使它成為 `p::table!`）、根部的 `use provisa_sdk as p;`，或根部的 `use provisa_sdk::{table}` 或 `use provisa_sdk::*` 帶入的名稱。模組自己的 `use` 不會被跟蹤。
- 編譯器會對照標籤的規則檢查 `table!`、`stream!`、`columns!`、`on_start!`、`on_stop!` 或 `health!` 函數的簽名，並檢查每個選項是否是其註冊所接受的。你的 `ReadContext` 是你自己的類型，所以 Provisa 在讀取程式碼時檢查讀取函數是否在輸入之後接收它。命令、查詢或變更函數可以接收任何參數，所以 Provisa 在讀取程式碼時檢查它們。
- 每個選項的值都是字面值。指名的不是函數名稱的註冊、不是字面值的選項，以及在模組或函數內呼叫的 SDK 巨集，都會被拒絕，並分別指明。
- 別名 `Rows<T>`、`Batch<T>` 和 `Results<T>` 是 `Vec<T>`，`Stream<T>` 是 `Box<dyn Iterator<Item = T>>`。欄別名 `Text`、`BigInt`、`Double` 和 `Boolean` 分別是 `String`、`i64`、`f64` 和 `bool`。
- SDK 沒有 `TableRef` 或 `ReadContext`：主機用 serde 解碼每個引數和讀取上下文，而 SDK 沒有 serde 依賴。請像 doc-comment 來源一樣，宣告你自己的泛型 `TableRef` 類型和你自己的 `ReadContext`；Provisa 按名稱認得它們。

## 部署 {: #deployment }

### dev 模式與 worker {: #workers }

數據來源預設運行在 Provisa 伺服器上；這就是 dev 模式。

- 你的程式碼運行在自己的 worker 程序中，每個 Provisa 程序裡每個數據來源及其程式碼版本各一個，在首次呼叫時啟動。
- 當機的 worker 會令進行中的呼叫失敗，並指明數據來源和函數。下一次呼叫會啟動新的 worker。
- 請求的截止時間一到，呼叫就會被取消：worker 會被告知停止該呼叫，等待中的請求會立即釋放。

### 讀取一張表 {: #reading-a-table }

讀取如何到達你的函數，取決於它還讀取甚麼：

- **只讀取一個代碼數據來源的表時**，直接交給你的函數。不會落地任何數據。Provisa 以讀取的輸入及其讀取上下文呼叫它，並把整個語句應用到它返回的行上。
- **與其他表 join 的讀取**交給聯邦引擎。dev 模式數據來源的表會為此落地。你的函數得到讀取的輸入和空的上下文，並針對它們返回整張表，該表按這些輸入保留，時長為表的快取 TTL。
- **已構建數據來源的表**在這種 join 中，會從其遠端主機即時讀取，引擎把該主機作為 Postgres 目錄掛接。主機把引擎送來的那部分語句的讀取上下文交給你的函數。以下情況則改為落地：其數據來源被複製或設了下限、該表被永久保留、它宣告了大於 0 的落地 TTL，或引擎無法掛接主機。

無論哪種情況，可見性、遮罩和行規則都作用於這些行，與任何表一樣。傳參方式與任何表參數相同：SQL 中用 `_nf_` 條件，GraphQL 中用欄位參數。

### 在遠端主機上運行 {: #running-on-a-remote-host }

當你的程式碼需要伺服器以外的機器，例如 GPU 主機或另一網絡中的主機時，構建它的映像並在那裡運行。數據來源隨即以構建模式運行，其表、授權和讀者保持不變。

**構建映像。**

- 先在 dev 模式下儲存數據來源，讓其程式碼被讀取並固定。
- 在表單的 **Remote host** 下，選擇架構（Linux x86-64 或 ARM64）以及映像的去處：你所在組織的某個容器登錄庫（**Admin → Container registries**），或下載。
- Provisa 自行在最小基礎映像上組裝映像，不需要 Docker 守護程序：固定雜湊的程式碼、透過你的套件登錄庫按其鎖定檔為該平台安裝的依賴項、固定的執行環境，以及遠端主機程式。構建期間映像中的任何東西都不會執行。
- 映像標籤包含程式碼雜湊和 Provisa 版本，其標籤說明了執行環境、程式碼雜湊和匯出項。

**運行它。** 表單會顯示該映像的 compose 服務。下載的映像需先用 `docker load -i <file>` 載入。容器在 7443 監聽，並把身份儲存在其卷上。主機連接埠用 `PROVISA_HOST_PORT` 選擇；沒有它服務不會啟動。

```yaml
services:
  provisa-code-rates:
    image: ghcr.io/example/provisa-code-rates:3f9a1c2e7b40-0.1.0
    restart: unless-stopped
    ports:
      - "${PROVISA_HOST_PORT:?set PROVISA_HOST_PORT to a free port on this host}:7443"
    volumes:
      - provisa-code-rates-state:/var/lib/provisa
      - provisa-code-rates-spill:/var/lib/provisa-spill
volumes:
  provisa-code-rates-state: {}
  # Size this volume to codesource.duckdb_spill_cap_mb with the platform's quota
  # (Kubernetes ephemeral-storage or an emptyDir sizeLimit, an xfs project quota, or a
  # volume driver's size option). Without a quota the disk the image spills to is not
  # bounded.
  provisa-code-rates-spill: {}
```

首次啟動時，容器會在日誌中列印一行以 `pairing code:` 開頭的內容。

**它的記憶體和磁碟。** 容器用內嵌的 DuckDB 回答每條語句，並受三項設定約束：`codesource.duckdb_memory_mb`、`codesource.duckdb_threads` 和 `codesource.duckdb_spill_cap_mb`。Provisa 在配對時以及每次呼叫時都會把它們交給容器，容器把最近一次的設定保存在它的狀態卷上，因此重新啟動後仍受約束。需要更多記憶體的語句會溢出到溢出卷。只有當你按平台的配額把該卷設為相應大小時，上限才有效。填滿該卷的語句會被拒絕，拒絕訊息會指明 `codesource.duckdb_spill_cap_mb`。dev 模式的數據來源在 Provisa 自己的 DuckDB 中執行語句，使用同樣的記憶體和執行緒設定，並無限制地溢出到資料目錄中。

**連接它。**

- 在表單中填寫 Provisa 存取容器所用的主機、你發佈的連接埠和配對碼。在共用的 Docker 網絡或 Kubernetes 中，填寫容器名稱或 Service 名稱以及 7443，無需發佈連接埠。
- Provisa 透過雙向 TLS 與容器配對。配對碼只用一次；之後雙方只接受對方。
- Provisa 檢查容器運行的是該數據來源的程式碼並提供其匯出項，然後把數據來源切換到構建模式。
- 每個 Provisa 程序都與主機保持 8 條獨立連線，每條對應它同時執行的一次呼叫，主機不再回應時會重新連線。在它不回應期間，對該數據來源表的讀取會失敗並指明主機。

**如果程式碼變了。**

- 回來時運行的是其他程式碼的容器會被拒絕，直到數據管家審核程式碼並在表單中重新固定。
- 要修改程式碼本身，把數據來源切回 dev，儲存新程式碼，再重新構建。

### Provisa 的服務 {: #provisas-services }

你的程式碼可以匯入一個 Provisa 在伺服器上一直提供的模組：Python 和 Go 中是 `provisa_services`，Node.js、Bun 和 Deno 中是 `@provisa/services`。無需安裝，它也不在任何套件登錄庫中。在 Provisa 之外它不存在，因此你的測試需要模擬它。

```python
import provisa_services as ps

region = ps.settings.get("region")
rates = ps.cache.get("rates") or fetch_rates()
ps.cache.set("rates", rates, ttl=3600)
```

```typescript
import { settings, cache } from "@provisa/services";

const region = await settings.get("region");
const rates = (await cache.get("rates")) ?? (await fetchRates());
await cache.set("rates", rates, 3600);
```

```go
import ps "provisa_services"

func Rates(ctx context.Context, in RatesInputs) ([]Rate, error) {
	region, err := ps.Settings.Get(ctx, "region")
	if err != nil {
		return nil, err
	}
	cached, err := ps.Cache.Get(ctx, "rates")
	// ...
	err = ps.Cache.Set(ctx, "rates", rates, 3600)
	// ...
}
```

在 Go 中，各項呼叫的名稱相同，只是首字母大寫（`ps.Cache.Set`、`ps.HTTP.Get`、`ps.LLM.BaseURL`、`ps.DQ.Dataset`、`ps.Log`、`ps.Audit`），並且每個都以 `error` 作為最後一個返回值。除 `ps.LLM.BaseURL` 之外的每個呼叫都先接收一個 `context.Context`：請讓你的函數以 `context.Context` 開頭並把它傳下去，因為它把呼叫與你的程式碼正在服務的請求聯繫在一起。你的 `go.mod` 不需要指名該模組。要在 Provisa 之外編譯，請用 `replace provisa_services => ./mock` 把它指向你自己的模擬；在伺服器上，Provisa 的模組會取代它。

| 呼叫 | 作用 |
|---|---|
| `secrets.get(name)` | 數據來源宣告的某個密鑰，當下從保管庫讀取。見[密鑰](#secrets)。 |
| `settings.get(name, default)`、`settings.all()` | 數據來源的設定，來自表單上的 **Settings**，數據管家無需改程式碼即可修改。缺少且無預設值時會拋出錯誤。 |
| `cache.get(key, default)`、`cache.set(key, value, ttl)`、`cache.delete(key)` | 數據來源自己的快取，由它的所有 worker 共用。值可以是 JSON 能容納的任何內容，最大 1 MB，保留 `ttl` 秒或直到被取代。 |
| `vectors.upsert(items, model)`、`vectors.search(query, k, model)`、`vectors.embed(texts, model)`、`vectors.delete(ids)` | 數據來源自己的向量集合，用於它自己的參考數據。一個項目有 `id` 以及 `text` 或 `vector`；文字由你所在組織的某個向量模型嵌入。它無法搜尋你受治理的表，那些數據只以參數形式到達程式碼。 |
| `http.get(url)`、`http.post(url, ...)` | Provisa 代表程式碼發出的請求，經過部署的出站代理和憑證機構。主機必須在出站允許清單中，每次請求都會記入稽核記錄。 |
| `llm.chat(model, messages)`、`llm.embeddings(model, input)`、`llm.base_url()`（JavaScript 中為 `llm.baseUrl()`） | Provisa 的 LLM 服務。見[呼叫模型](#calling-a-model)。 |
| `dq.dataset(name)`, `dq.product(id)` | 資料集（`domain.table` 或其資料表 id）或數據產品的數據質素，按元網域向您的程式碼所服務請求的角色所顯示的那樣傳回。對資料集：掃描它的檢查表，每個附帶描述、合約、所指派的數據產品和最近一次執行（結果、時間和失敗的檢查），以及它的剖析及每個剖析的最近一次執行。對數據產品：它的承諾、期望、合作方檢查和孤立檢查。 |
| `log(message, level, fields)`、`metric(name, value, kind, attributes)` | 一行日誌，以及名為 `code_source.<name>` 的指標點，附加到你的程式碼正在處理的請求上。 |

- 服務拒絕的呼叫會拋出 `ServiceError`，指明服務並說明原因。
- 這些服務只回應運行在 Provisa 伺服器上的程式碼。在遠端主機上，每次呼叫都會拋出錯誤。

#### 密鑰 {: #secrets }

付費 API 的密鑰應放在你所在組織的保管庫裡，而不是程式碼中。

- 在數據來源表單的 **Secrets** 下，選擇程式碼可以讀取的組織密鑰。在設定檔中，把它們列在數據來源的 mapping 裡：

    ```yaml
    mapping:
      secrets: [openrouter]
    ```

- 單獨的名稱指同名的組織密鑰。若要改為讀取部署的環境變數，請給出引用：`secrets: {openrouter: "${env:OPENROUTER_API_KEY}"}`。
- 該清單引用保管庫，從不複製值，因此即使設定中命名的密鑰尚無人儲存，設定仍能載入。

你的程式碼用 `secrets.get(name)` 讀取密鑰，或直接從 `$PROVISA_SERVICES/secrets/<name>` 讀取：

```python
import os, urllib.request
key = urllib.request.urlopen(f"{os.environ['PROVISA_SERVICES']}/secrets/openrouter").read().decode()
```

```typescript
const key = await (await fetch(`${process.env.PROVISA_SERVICES}/secrets/openrouter`)).text();
```

- `PROVISA_SERVICES` 是你的程式碼得到的唯一環境變數。該請求與程式碼的其他流量走同一個出站代理，由代理自行應答；Provisa 的其他部分都無法這樣存取。
- 該位址帶有只有該數據來源的 worker 持有的權杖。它只能讀取數據來源列出的名稱，worker 停止後即失效。
- 每次讀取都在當時從保管庫解析密鑰，因此輪換後的密鑰在下一次讀取時生效。
- 數據來源未列出的名稱會被拒絕，無法解析的密鑰也會被拒絕。拒絕訊息會指明密鑰，但絕不包含其值。
- 每次讀取都會連同數據來源、名稱和時間記入組織的稽核記錄。任何值都不會寫入日誌。
- API 所在的主機仍須在出站允許清單中。

#### 呼叫模型 {: #calling-a-model }

你的程式碼可以透過 Provisa 呼叫語言模型，而無需持有供應商密鑰。`$PROVISA_SERVICES/llm/v1` 是相容 OpenAI 的端點，因此任何 OpenAI SDK 只要把基礎 URL 指向這裡即可使用。該位址就是憑證，所以 SDK 要求的密鑰可以是任意文字。

```python
import os
from openai import OpenAI

client = OpenAI(base_url=f"{os.environ['PROVISA_SERVICES']}/llm/v1", api_key="unused")
reply = client.chat.completions.create(
    model="provisa:sql_generation",
    messages=[{"role": "user", "content": "Summarise this account's last quarter."}],
)
```

```typescript
import OpenAI from "openai";

const client = new OpenAI({ baseURL: `${process.env.PROVISA_SERVICES}/llm/v1`, apiKey: "unused" });
const reply = await client.chat.completions.create({
  model: "provisa:sql_generation",
  messages: [{ role: "user", content: "Summarise this account's last quarter." }],
});
```

- **按角色。** 把模型寫成 `provisa:<role>`，你會得到組織在 **Admin → AI Models** 下為該角色指定的模型；管理員更改選擇後它會隨之改變。當某個模型被指定了角色時，你也可以直接寫出該模型。
- **嵌入。** `$PROVISA_SERVICES/llm/v1/embeddings` 接受你所在組織的任何向量模型。
- 其他任何模型都會被拒絕。
- 呼叫透過你所在組織自己的供應商、端點和密鑰發出，傳送的內容會先經過 Provisa 的遮蔽規則。
- 不提供串流輸出。請傳送 `stream: false`，這也是預設值。

## 安全保障 {: #safeguards }

### 沙盒 {: #the-sandbox }

- 你的程式碼在自己的 worker 程序中、在沙盒裡運行。它能讀取自己已安裝的程式碼，磁碟上的其他內容一概不能讀取。
- 它只能透過 Provisa 運行的代理存取部署出站允許清單中的主機，且永遠無法存取 Provisa 自己的連接埠。
- 無法提供沙盒的主機會拒絕啟動 worker 並指明缺少甚麼；程式碼絕不會在無約束狀態下運行。在 Windows 上，程式碼數據來源會被拒絕。
- 在遠端主機上，容器的網絡政策就是程式碼的出站邊界。伺服器的出站允許清單適用於 dev 模式。

### 拒絕 {: #refusals }

以下每種情況都會被拒絕，能在程式碼執行前拒絕的都會在執行前拒絕：

- 未知標籤或 Provisa 無法對應的類型，一次列出一個函數的所有問題。
- 省略必填參數的讀取。
- 參數不是 `(inputs, context)` 的 `@table` 或 `@stream` 函數，以及它無法接受的 `@loader` 宣告。
- 寫入沒有綁定命令的程式碼表、更新或刪除沒有主鍵的程式碼表，以及兩個符合同一操作而又沒有標籤區分的命令。
- 有依賴項但沒有鎖定檔的套件。
- 不在允許範圍內的伺服器目錄，或在多組織伺服器上的伺服器目錄。
- 運行的程式碼與數據來源固定的程式碼不同的遠端主機。
- 數據來源未列出的密鑰、不允許的模型、服務不予回應的服務呼叫。

### 計量與上限 {: #metering }

- 每次模型呼叫都會為數據來源記錄模型、token 數，以及按 **Polly model prices** 中該模型條目計算的費用，並寫入組織的稽核記錄。
- 要限制數據來源的花費，在其表單上設定 **LLM monthly cap**，單位為美元。在設定檔中，它寫在 mapping 裡：

    ```yaml
    mapping:
      llm: {cap_usd: 20}
    ```

- 設了上限的數據來源只能呼叫在那裡有價格的模型。
- 一旦當月（UTC）花費達到上限，其呼叫會被拒絕，直到進入下個月。達到上限時已在進行的呼叫仍會完成，因此當月可能略為超出上限。

### 結果治理 {: #governance }

- 函數返回的行會按表的欄進行校驗。
- 隨後，可見性、遮罩和行規則會針對每個讀者生效，與任何表一樣。
- 你的程式碼只能以讀取所給參數的形式看到受治理表的數據。

### 追蹤 {: #tracing }

- 每次對你程式碼的呼叫都作為觸發它的請求的一部分被追蹤：函數、類型、收到的參數個數（從不記錄參數值）、返回的行數和批次數、耗時以及 worker 的 CPU。
- 每次服務呼叫也以同樣方式追蹤。
- 在一般追蹤級別下，這些資料記錄在請求的 span 上；在除錯級別下，每次呼叫是一個獨立的 span。
- 如果你的程式碼使用 OpenTelemetry，它的 span 會加入同一個 trace。

## 語言參考 {: #language-reference }

每種語言的參考列出其解析器可以使用的每個註解、裝飾器、巨集和類型，並附有範例。

### Python 參考 {: #python-reference }

Python 解析器是一個模組，其函數帶有 docstring 標籤。除非你需要讀取上下文、`TableRef` 或選用的 SDK，否則不要匯入任何 Provisa 的東西。

#### 標籤 {: #tags }

把每個標籤寫在函數 docstring 內獨立的一行，或使用 `provisa_sdk` 裝飾器，它會替你把同一行附加到 docstring。

**`@table`**

函數以任何可迭代物件返回表的行：清單、產生器或非同步可迭代物件。欄來自返回類型的欄位。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Region:
        code: str
        name: str


    def regions() -> list[Region]:
        """Sales regions.

        @table
        """
        return [Region(code="emea", name="Europe, Middle East and Africa")]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Region:
        code: str
        name: str


    @table
    def regions() -> list[Region]:
        """Sales regions."""
        return [Region(code="emea", name="Europe, Middle East and Africa")]
    ```

**`@table tags=a,b,c`**

`@table` 的表以標籤 `a`、`b` 和 `c` 註冊（見[表上的標籤](#table-tags)）。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran.

        @table tags=technical
        """
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    @table(tags=["technical"])
    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran."""
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

**`@loader` / `@loader N`**

把 `@table` 函數標記為批次 loader。Provisa 對每批 join 鍵呼叫它一次，並在讀取上下文中傳入這些鍵。使用 `@loader N` 時，每批最多 `N` 個鍵。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None


    @dataclass
    class Score:
        customer_id: str
        score: float


    def churn_score(inputs: ScoreInputs, context: ReadContext) -> list[Score] | dict[str, list[Score]]:
        """@table
        @loader
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table
    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None


    @dataclass
    class Score:
        customer_id: str
        score: float


    @table(loader=True)   # or loader=50 for a batch of fifty
    def churn_score(inputs: ScoreInputs, context: ReadContext) -> list[Score] | dict[str, list[Score]]:
        ...
    ```

**`@stream`**

函數是產生器。在提供訂閱的介面上，每一行在產出時就被送出。

=== "Docstring"

    ```python
    from collections.abc import Iterator
    from dataclasses import dataclass


    @dataclass
    class AuditInputs:
        actor: str | None = None


    @dataclass
    class AuditEvent:
        actor: str
        action: str


    def audit_events(inputs: AuditInputs) -> Iterator[AuditEvent]:
        """@stream"""
        for event in tail_log():
            yield event
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Stream, stream


    @dataclass
    class AuditInputs:
        actor: str | None = None


    @dataclass
    class AuditEvent:
        actor: str
        action: str


    @stream
    def audit_events(inputs: AuditInputs) -> Stream[AuditEvent]:
        for event in tail_log():
            yield event
    ```

**`@command`**

函數作為變更操作運行。

=== "Docstring"

    ```python
    def cancel_order(order_id: int) -> bool:
        """@command"""
        return api.cancel(order_id)
    ```

=== "SDK"

    ```python
    from provisa_sdk import command


    @command
    def cancel_order(order_id: int) -> bool:
        return api.cancel(order_id)
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

把命令綁定到 `TABLE` 上的某一種 SQL 寫入。當兩個命令符合同一種寫入簽名，而 Provisa 需要知道哪個是哪個時使用。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        order_id: int
        amount: float


    def add_orders(rows: list[Order]) -> int:
        """@command
        @insert orders
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        order_id: int
        amount: float


    @command(insert="orders")
    def add_orders(rows: list[Order]) -> int:
        ...
    ```

**`@query`**

種類為 `query` 的命令。用於代碼解析器，以及返回行的命令。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Match:
        store_id: str
        region_id: str


    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        """@query"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Match:
        store_id: str
        region_id: str


    @query
    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        ...
    ```

**`@columns`**

批次欄位轉換。每個參數是一個輸入欄——按行順序排列的值清單——函數為每個輸入行返回一個結果物件。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Address:
        street: str
        city: str


    def parse_address(raw: list[str]) -> list[Address]:
        """@columns"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Batch, Results, columns


    @dataclass
    class Address:
        street: str
        city: str


    @columns
    def parse_address(raw: Batch[str]) -> Results[Address]:
        ...
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

標記讓代碼解析器的落地表以增量方式保持最新的函數。每個引數各佔一行標籤。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Changed:
        store_id: str
        region_id: str
        removed: bool
        seq: int


    def store_region_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``.

        @change table=store_regions
        @change key=store_id,region_id
        @change removed=removed
        @change cursor=seq
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import change
    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Changed:
        store_id: str
        region_id: str
        removed: bool
        seq: int


    @change(table="store_regions", key=["store_id", "region_id"], removed="removed", cursor="seq")
    def store_region_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``."""
        ...
    ```

**`@on-start`**

程式碼啟動時呼叫一次。不接收任何參數，或接收數據來源設定值的映射。

=== "Docstring"

    ```python
    def setup(values: dict) -> None:
        """@on-start"""
        ...
    ```

=== "SDK"

    ```python
    from provisa_sdk import on_start


    @on_start
    def setup(values: dict) -> None:
        ...
    ```

**`@on-stop`**

程式碼停止時呼叫一次。不接收任何參數。

=== "Docstring"

    ```python
    def teardown() -> None:
        """@on-stop"""
        ...
    ```

=== "SDK"

    ```python
    from provisa_sdk import on_stop


    @on_stop
    def teardown() -> None:
        ...
    ```

**`@health`**

以文字返回程式碼的狀態。定期呼叫以檢查 worker。

=== "Docstring"

    ```python
    def status() -> str:
        """@health"""
        return "ok"
    ```

=== "SDK"

    ```python
    from provisa_sdk import health


    @health
    def status() -> str:
        return "ok"
    ```

**`@requires NAME` / `@requires NAME:secret`**

宣告程式碼需要的設定值。加入數據來源的人負責填寫。每個值寫一個。使用 `:secret` 時，該值會被視為憑證，永遠不會顯示在 UI 中。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Inputs:
        account: str


    @dataclass
    class Row:
        account: str
        balance: float


    def fetch(inputs: Inputs) -> list[Row]:
        """@table
        @requires REGION
        @requires API_KEY:secret
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import requires, table


    @dataclass
    class Inputs:
        account: str


    @dataclass
    class Row:
        account: str
        balance: float


    @requires("API_KEY", secret=True)
    @requires("REGION")
    @table
    def fetch(inputs: Inputs) -> list[Row]:
        ...
    ```

**`@discover`**

單一函數，其返回值——一個 `provisa_services.Discovered`——在讀取時產生表、查詢和命令。產生的項目按種類共用一個處理函數。

SDK 沒有 `@discover` 裝飾器：請把它寫在 docstring 中。`@discover` 僅適用於 Python。

```python
from provisa_services import Discovered


def discover_feeds() -> Discovered:
    """@discover"""
    ...
```

#### 參數類型 {: #parameter-types }

| 參數 | 類型 | 說明 |
|---|---|---|
| 輸入 | dataclass、`TypedDict`、`NamedTuple`、Pydantic 模型，或任何帶註解欄位的類別 | 每個欄位是一個表參數。沒有預設值的欄位是必填的。 |
| 讀取上下文 | `provisa_services.ReadContext` | 帶有 `filters`、`order_by`、`limit`、`columns` 和 `keys`。 |
| 表參數 | `provisa_services.TableRef[Row]` | 僅用於 `@command` 和 `@query`。行類型的欄位宣告輸入欄。 |

#### 欄類型 {: #column-types }

| Python 類型 | 欄類型 |
|---|---|
| `str` | text |
| `int` | bigint |
| `float` | double |
| `decimal.Decimal` | numeric |
| `datetime.datetime` | timestamp |
| `datetime.date` | date |
| `bool` | boolean |
| `Any`（僅限單一欄位） | json |

#### 結果類型別名 {: #result-type-aliases }

這些來自 `provisa_sdk`；每個都是對應標準 Python 類型的別名。

| 別名 | 展開為 | 用途 |
|---|---|---|
| `Rows[R]` | `Iterable[R]` | `@table` 返回類型 |
| `AsyncRows[R]` | `AsyncIterable[R]` | `@table` 非同步返回類型 |
| `Stream[R]` | `Iterator[R]` | `@stream` 返回類型 |
| `AsyncStream[R]` | `AsyncIterator[R]` | `@stream` 非同步返回類型 |
| `Batch[T]` | `list[T]` | `@columns` 參數類型 |
| `Results[R]` | `list[R]` | `@columns` 返回類型 |

---

### Node 參考 {: #node-reference }

Node 解析器是一個 TypeScript 套組。標籤寫在 JSDoc 註解中；類型來自 TypeScript。選用的 `@provisa/sdk` 套件用一個品牌類型包裝每個函數，因此你的類型檢查器可以在 Provisa 讀取程式碼之前，就按其標籤的規則約束它。

#### 標籤 {: #tags_1 }

**`@table`**

=== "JSDoc"

    ```typescript
    export interface Region {
      code: string;
      name: string;
    }

    /** Sales regions.
     * @table
     */
    export async function regions(): Promise<Region[]> {
      return [{ code: "emea", name: "Europe, Middle East and Africa" }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Region {
      code: string;
      name: string;
    }

    /** Sales regions. */
    export const regions = table(async function regions(): Promise<Region[]> {
      return [{ code: "emea", name: "Europe, Middle East and Africa" }];
    });
    ```

**`@loader` / `@loader N`**

=== "JSDoc"

    ```typescript
    import type { ReadContext } from "@provisa/services";

    export interface ScoreInputs {
      customer_id?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch.
     * @table
     * @loader
     */
    export async function churnScore(
      inputs: ScoreInputs,
      context: ReadContext,
    ): Promise<Score[] | Record<string, Score[]>> {
      const keys = context.keys ?? { "": { customer_id: inputs.customer_id } };
      const out: Record<string, Score[]> = {};
      for (const [h, key] of Object.entries(keys)) {
        out[h] = [{ customer_id: String(key.customer_id), score: 0.5 }];
      }
      return context.keys ? out : out[""];
    }
    ```

=== "SDK"

    ```typescript
    import { table, type ReadContext } from "@provisa/sdk";

    export interface ScoreInputs {
      customer_id?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch. */
    export const churnScore = table(
      async function churnScore(
        inputs: ScoreInputs,
        context: ReadContext,
      ): Promise<Score[] | Record<string, Score[]>> {
        const keys = context.keys ?? { "": { customer_id: inputs.customer_id } };
        const out: Record<string, Score[]> = {};
        for (const [h, key] of Object.entries(keys)) {
          out[h] = [{ customer_id: String(key.customer_id), score: 0.5 }];
        }
        return context.keys ? out : out[""];
      },
      { loader: true },
    );
    ```

`{ loader: 50 }` 即 `@loader 50`。

**`@stream`**

函數是非同步產生器。

=== "JSDoc"

    ```typescript
    export interface AuditInputs {
      user?: string;
    }

    export interface AuditEvent {
      user: string;
      action: string;
    }

    /** Audit events as they happen.
     * @stream
     */
    export async function* auditEvents(inputs: AuditInputs): AsyncGenerator<AuditEvent> {
      yield { user: inputs.user ?? "admin", action: "login" };
    }
    ```

=== "SDK"

    ```typescript
    import { stream } from "@provisa/sdk";

    export interface AuditInputs {
      user?: string;
    }

    export interface AuditEvent {
      user: string;
      action: string;
    }

    /** Audit events as they happen. */
    export const auditEvents = stream(async function* auditEvents(
      inputs: AuditInputs,
    ): AsyncGenerator<AuditEvent> {
      yield { user: inputs.user ?? "admin", action: "login" };
    });
    ```

**`@command`**

=== "JSDoc"

    ```typescript
    /** Cancels an order.
     * @command
     */
    export async function cancelOrder(orderId: number): Promise<boolean> {
      return orderId > 0;
    }
    ```

=== "SDK"

    ```typescript
    import { command } from "@provisa/sdk";

    /** Cancels an order. */
    export const cancelOrder = command(async function cancelOrder(orderId: number): Promise<boolean> {
      return orderId > 0;
    });
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

=== "JSDoc"

    ```typescript
    export interface Order {
      id: number;
      status: string;
    }

    /** Adds orders.
     * @command
     * @insert orders
     */
    export async function addOrders(rows: Order[]): Promise<number> {
      return rows.length;
    }
    ```

=== "SDK"

    ```typescript
    import { command } from "@provisa/sdk";

    export interface Order {
      id: number;
      status: string;
    }

    /** Adds orders. */
    export const addOrders = command(
      async function addOrders(rows: Order[]): Promise<number> {
        return rows.length;
      },
      { insert: "orders" },
    );
    ```

**`@query`**

=== "JSDoc"

    ```typescript
    import type { TableRef } from "@provisa/services";

    export interface Store {
      id: number;
      region: string;
    }

    export interface Match {
      store_id: number;
      region: string;
    }

    /** The stores in one region.
     * @query
     */
    export async function storesInRegion(stores: TableRef<Store>, region: string): Promise<Match[]> {
      return [{ store_id: stores.columns.length, region }];
    }
    ```

=== "SDK"

    ```typescript
    import { query, type TableRef } from "@provisa/sdk";

    export interface Store {
      id: number;
      region: string;
    }

    export interface Match {
      store_id: number;
      region: string;
    }

    /** The stores in one region. */
    export const storesInRegion = query(async function storesInRegion(
      stores: TableRef<Store>,
      region: string,
    ): Promise<Match[]> {
      return [{ store_id: stores.columns.length, region }];
    });
    ```

**`@columns`**

=== "JSDoc"

    ```typescript
    export interface Address {
      street: string;
      city: string;
    }

    /** Splits a raw address.
     * @columns
     */
    export async function parseAddress(raw: string[]): Promise<Address[]> {
      return raw.map((r) => ({ street: r.split(",")[0], city: r.split(",")[1] ?? "" }));
    }
    ```

=== "SDK"

    ```typescript
    import { columns } from "@provisa/sdk";

    export interface Address {
      street: string;
      city: string;
    }

    /** Splits a raw address. */
    export const parseAddress = columns(async function parseAddress(raw: string[]): Promise<Address[]> {
      return raw.map((r) => ({ street: r.split(",")[0], city: r.split(",")[1] ?? "" }));
    });
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

把每一行寫在 JSDoc 註解中。沒有 SDK 包裝函數。

```typescript
import type { TableRef } from "@provisa/services";

export interface Store {
  id: number;
}

export interface Region {
  code: string;
}

export interface Changed {
  store_id: number;
  region_id: string;
  removed: boolean;
  seq: number;
}

/** Store-region matches changed since `since`.
 * @change table=store_regions
 * @change key=store_id,region_id
 * @change removed=removed
 * @change cursor=seq
 */
export async function storeRegionChanges(
  stores: TableRef<Store>,
  regions: TableRef<Region>,
  since?: number,
): Promise<Changed[]> {
  return [];
}
```

**`@on-start`**

函數不接收任何參數，或接收設定值：其 `@requires` 標籤所指名的值。

=== "JSDoc"

    ```typescript
    /** Connects.
     * @on-start
     */
    export async function setup(values: Record<string, string>): Promise<void> {}
    ```

=== "SDK"

    ```typescript
    import { onStart } from "@provisa/sdk";

    /** Connects. */
    export const setup = onStart(async function setup(values: Record<string, string>): Promise<void> {});
    ```

**`@on-stop`**

=== "JSDoc"

    ```typescript
    /** Disconnects.
     * @on-stop
     */
    export async function teardown(): Promise<void> {}
    ```

=== "SDK"

    ```typescript
    import { onStop } from "@provisa/sdk";

    /** Disconnects. */
    export const teardown = onStop(async function teardown(): Promise<void> {});
    ```

**`@health`**

=== "JSDoc"

    ```typescript
    /** Returns the code's status.
     * @health
     */
    export function status(): string {
      return "ok";
    }
    ```

=== "SDK"

    ```typescript
    import { health } from "@provisa/sdk";

    /** Returns the code's status. */
    export const status = health(function status(): string {
      return "ok";
    });
    ```

**`@requires NAME` / `@requires NAME:secret`**

=== "JSDoc"

    ```typescript
    export interface Inputs {
      account: string;
    }

    export interface Row {
      account: string;
      balance: number;
    }

    /** Balances.
     * @table
     * @requires REGION
     * @requires API_KEY:secret
     */
    export async function balances(inputs: Inputs): Promise<Row[]> {
      return [{ account: inputs.account, balance: 0 }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Inputs {
      account: string;
    }

    export interface Row {
      account: string;
      balance: number;
    }

    /** Balances. */
    export const balances = table(
      async function balances(inputs: Inputs): Promise<Row[]> {
        return [{ account: inputs.account, balance: 0 }];
      },
      { requires: ["REGION", "API_KEY:secret"] },
    );
    ```

**`@discover`**

Node 讀取 Python 所讀取的每個標籤，只有 `@discover` 例外，它只從 Python 代碼數據來源讀取。

#### 參數類型 {: #parameter-types_1 }

| 參數 | 類型 | 說明 |
|---|---|---|
| 輸入 | 任何 TypeScript 介面或類型別名 | 每個屬性是一個表參數。選填屬性（`?`）或帶有預設值的屬性可以省略。 |
| 讀取上下文 | 來自 `@provisa/services` 的 `ReadContext` | 帶有 `filters`、`order_by`、`limit`、`columns` 和 `keys`。 |
| 表參數 | 來自 `@provisa/services` 的 `TableRef<Row>` | 僅用於 `@command` 和 `@query`。 |

#### 欄類型別名 {: #column-type-aliases }

這些來自 `@provisa/sdk`；每個都是對應 TypeScript 類型的別名。

| 別名 | TypeScript 類型 | 欄類型 |
|---|---|---|
| `Text` | `string` | text |
| `Double` | `number` | double |
| `BigInt` | `bigint` | bigint |
| `Boolean` | `boolean` | boolean |
| `Timestamp` | `Date` | timestamp |
| `Json` | `unknown` | json |

#### 結果類型別名 {: #result-type-aliases_1 }

| 別名 | 展開為 | 用途 |
|---|---|---|
| `Rows<R>` | `Iterable<R>` | `@table` 返回類型 |
| `AsyncRows<R>` | `AsyncIterable<R>` | `@table` 非同步返回類型 |
| `Batch<T>` | `T[]` | `@columns` 參數類型 |

---

### Go 參考 {: #go-reference }

Go 解析器是一個套件。標籤寫在文件註解中；類型來自函數的簽名。匯出的頂層函數會被提供；方法和未匯出的函數不會。選用的 `provisa.dev/sdk/go` 模組以它們的標籤註冊函數，讓編譯器能在構建時檢查簽名。

在輸入結構之後接收 `provisa_services.ReadContext`（或 SDK 的 `provisa.ReadContext`）的函數會得到讀取上下文。Go 不提供 `@discover`。

#### 標籤 {: #tags_2 }

**`@table`**

`@table` 函數可選地先接收一個 `context.Context`，然後是它的輸入結構和讀取上下文，每個都可以省略；它返回 `[]T`、`([]T, error)`、`iter.Seq[T]` 或 `iter.Seq2[T, error]`。

=== "Doc comment"

    ```go
    package scoring

    import "context"

    type Risk struct {
    	Score float64 `json:"score"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    //
    // @table
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82}}, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Risk struct {
    	Score float64 `json:"score"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82}}, nil
    }

    var _ = provisa.Table[RiskInputs, Risk](ChurnRisk)
    ```

**`@table tags=a,b,c`**

`@table` 的表以標籤 `a`、`b` 和 `c` 註冊（見[表上的標籤](#table-tags)）。

=== "Doc comment"

    ```go
    package audit

    type AuditRow struct {
    	LoadID string `json:"load_id"`
    	Rows   int64  `json:"rows"`
    }

    // LoadAudit is each load the pipeline ran.
    //
    // @table tags=technical
    func LoadAudit() []AuditRow {
    	return []AuditRow{{LoadID: "2026-12-01", Rows: 1200}}
    }
    ```

=== "SDK"

    ```go
    package audit

    import provisa "provisa.dev/sdk/go"

    type AuditRow struct {
    	LoadID string `json:"load_id"`
    	Rows   int64  `json:"rows"`
    }

    // LoadAudit is each load the pipeline ran.
    func LoadAudit() []AuditRow {
    	return []AuditRow{{LoadID: "2026-12-01", Rows: 1200}}
    }

    var _ = provisa.Table[provisa.NoInputs, AuditRow](LoadAudit, provisa.Tags("technical"))
    ```

**`@loader` / `@loader N`**

`@loader` 是接收讀取上下文的 `@table`，其 `Keys` 是 join 的鍵，即每個鍵的雜湊對應到它的輸入。它返回 `map[string][]T`，即每個雜湊對應到該鍵的行。使用 `@loader N` 時，每批最多 `N` 個鍵。

=== "Doc comment"

    ```go
    package scoring

    import ps "provisa_services"

    type Score struct {
        CustomerID string  `json:"customer_id"`
        Score      float64 `json:"score"`
    }

    type ScoreInputs struct {
        CustomerID *string `json:"customer_id"`
    }

    // ChurnScore scores every key of a batch at once.
    //
    // @table
    // @loader
    func ChurnScore(in ScoreInputs, read ps.ReadContext) (map[string][]Score, error) {
        out := map[string][]Score{}
        for hash, key := range read.Keys {
            id, _ := key["customer_id"].(string)
            out[hash] = []Score{{CustomerID: id, Score: 0.5}}
        }
        return out, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import provisa "provisa.dev/sdk/go"

    type Score struct {
        CustomerID string  `json:"customer_id"`
        Score      float64 `json:"score"`
    }

    type ScoreInputs struct {
        CustomerID *string `json:"customer_id"`
    }

    // ChurnScore scores every key of a batch at once.
    func ChurnScore(in ScoreInputs, read provisa.ReadContext) (map[string][]Score, error) {
        out := map[string][]Score{}
        for hash, key := range read.Keys {
            id, _ := key["customer_id"].(string)
            out[hash] = []Score{{CustomerID: id, Score: 0.5}}
        }
        return out, nil
    }

    var _ = provisa.Table[ScoreInputs, Score](ChurnScore, provisa.Loader()) // or provisa.Loader(50)
    ```

**`@stream`**

`@stream` 函數返回 `iter.Seq2[T, error]`。產出帶有非 nil 錯誤的項目會結束串流。

=== "Doc comment"

    ```go
    package audit

    import (
    	"context"
    	"iter"
    )

    type AuditEvent struct {
    	ID     int64  `json:"id"`
    	Action string `json:"action"`
    }

    type AuditInputs struct {
    	System string `json:"system"`
    }

    // AuditEvents streams audit events.
    //
    // @stream
    func AuditEvents(ctx context.Context, in AuditInputs) iter.Seq2[AuditEvent, error] {
    	return func(yield func(AuditEvent, error) bool) {
    		yield(AuditEvent{ID: 1, Action: "login"}, nil)
    	}
    }
    ```

=== "SDK"

    ```go
    package audit

    import (
    	"context"
    	"iter"

    	provisa "provisa.dev/sdk/go"
    )

    type AuditEvent struct {
    	ID     int64  `json:"id"`
    	Action string `json:"action"`
    }

    type AuditInputs struct {
    	System string `json:"system"`
    }

    // AuditEvents streams audit events.
    func AuditEvents(ctx context.Context, in AuditInputs) iter.Seq2[AuditEvent, error] {
    	return func(yield func(AuditEvent, error) bool) {
    		yield(AuditEvent{ID: 1, Action: "login"}, nil)
    	}
    }

    var _ = provisa.Stream[AuditInputs, AuditEvent](AuditEvents)
    ```

**`@command`**

=== "Doc comment"

    ```go
    package orders

    // CancelOrder cancels one order.
    //
    // @command
    func CancelOrder(orderID int) (bool, error) {
    	return true, nil
    }
    ```

=== "SDK"

    ```go
    package orders

    import provisa "provisa.dev/sdk/go"

    // CancelOrder cancels one order.
    func CancelOrder(orderID int) (bool, error) {
    	return true, nil
    }

    var _ = provisa.Command(CancelOrder)
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

`@update` 和 `@delete` 的寫法相同，分別用 `provisa.Update` 和 `provisa.Delete`。

=== "Doc comment"

    ```go
    package orders

    type Order struct {
    	ID    int64   `json:"id"`
    	Total float64 `json:"total"`
    }

    // AddOrders inserts orders.
    //
    // @command
    // @insert orders
    func AddOrders(rows []Order) (int, error) {
    	return len(rows), nil
    }
    ```

=== "SDK"

    ```go
    package orders

    import provisa "provisa.dev/sdk/go"

    type Order struct {
    	ID    int64   `json:"id"`
    	Total float64 `json:"total"`
    }

    // AddOrders inserts orders.
    func AddOrders(rows []Order) (int, error) {
    	return len(rows), nil
    }

    var _ = provisa.Command(AddOrders, provisa.Insert("orders"))
    ```

**`@query`**

=== "Doc comment"

    ```go
    package stores

    // TableRef is a governed table the function takes; Provisa knows it by its name.
    type TableRef[Row any] struct {
    	Ref string `json:"ref"`
    }

    type Store struct {
    	ID     int64  `json:"id"`
    	Region string `json:"region"`
    }

    type Region struct {
    	Code string `json:"code"`
    }

    type Match struct {
    	StoreID int64  `json:"store_id"`
    	Region  string `json:"region"`
    }

    // StoresInRegions matches stores to regions.
    //
    // @query
    func StoresInRegions(stores TableRef[Store], regions TableRef[Region]) ([]Match, error) {
    	return nil, nil
    }
    ```

=== "SDK"

    ```go
    package stores

    import provisa "provisa.dev/sdk/go"

    type Store struct {
    	ID     int64  `json:"id"`
    	Region string `json:"region"`
    }

    type Region struct {
    	Code string `json:"code"`
    }

    type Match struct {
    	StoreID int64  `json:"store_id"`
    	Region  string `json:"region"`
    }

    // StoresInRegions matches stores to regions.
    func StoresInRegions(stores provisa.TableRef[Store], regions provisa.TableRef[Region]) ([]Match, error) {
    	return nil, nil
    }

    var _ = provisa.Query(StoresInRegions)
    ```

**`@columns`**

=== "Doc comment"

    ```go
    package addresses

    import "strings"

    type Address struct {
    	Street string `json:"street"`
    	City   string `json:"city"`
    }

    // ParseAddress parses raw addresses.
    //
    // @columns
    func ParseAddress(raw []string) ([]Address, error) {
    	out := make([]Address, len(raw))
    	for i, line := range raw {
    		street, city, _ := strings.Cut(line, ",")
    		out[i] = Address{Street: street, City: strings.TrimSpace(city)}
    	}
    	return out, nil
    }
    ```

=== "SDK"

    ```go
    package addresses

    import (
    	"strings"

    	provisa "provisa.dev/sdk/go"
    )

    type Address struct {
    	Street string `json:"street"`
    	City   string `json:"city"`
    }

    // ParseAddress parses raw addresses.
    func ParseAddress(raw []string) ([]Address, error) {
    	out := make([]Address, len(raw))
    	for i, line := range raw {
    		street, city, _ := strings.Cut(line, ",")
    		out[i] = Address{Street: street, City: strings.TrimSpace(city)}
    	}
    	return out, nil
    }

    var _ = provisa.Columns(ParseAddress)
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

=== "Doc comment"

    ```go
    package stores

    // TableRef is a governed table the function takes; Provisa knows it by its name.
    type TableRef[Row any] struct {
    	Ref string `json:"ref"`
    }

    type Store struct {
    	ID int64 `json:"id"`
    }

    type Region struct {
    	ID int64 `json:"id"`
    }

    type Changed struct {
    	StoreID  int64 `json:"store_id"`
    	RegionID int64 `json:"region_id"`
    	Removed  bool  `json:"removed"`
    	Seq      int64 `json:"seq"`
    }

    // StoreRegionChanges returns matches changed since the cursor.
    //
    // @change table=store_regions
    // @change key=store_id,region_id
    // @change removed=removed
    // @change cursor=seq
    func StoreRegionChanges(stores TableRef[Store], regions TableRef[Region], since *int64) ([]Changed, error) {
    	return nil, nil
    }
    ```

=== "SDK"

    ```go
    package stores

    import provisa "provisa.dev/sdk/go"

    type Store struct {
    	ID int64 `json:"id"`
    }

    type Region struct {
    	ID int64 `json:"id"`
    }

    type Changed struct {
    	StoreID  int64 `json:"store_id"`
    	RegionID int64 `json:"region_id"`
    	Removed  bool  `json:"removed"`
    	Seq      int64 `json:"seq"`
    }

    // StoreRegionChanges returns matches changed since the cursor.
    func StoreRegionChanges(stores provisa.TableRef[Store], regions provisa.TableRef[Region], since *int64) ([]Changed, error) {
    	return nil, nil
    }

    var _ = provisa.Change(StoreRegionChanges, "store_regions", []string{"store_id", "region_id"}, "removed", "seq")
    ```

**`@on-start`**

=== "Doc comment"

    ```go
    package life

    import "context"

    var region string

    // Setup runs once on start.
    //
    // @on-start
    func Setup(ctx context.Context, values map[string]string) error {
    	region = values["region"]
    	return nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    var region string

    // Setup runs once on start.
    func Setup(ctx context.Context, values map[string]string) error {
    	region = values["region"]
    	return nil
    }

    var _ = provisa.OnStart(Setup)
    ```

**`@on-stop`**

=== "Doc comment"

    ```go
    package life

    import "context"

    // Teardown runs once on stop.
    //
    // @on-stop
    func Teardown(ctx context.Context) error {
    	return nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    // Teardown runs once on stop.
    func Teardown(ctx context.Context) error {
    	return nil
    }

    var _ = provisa.OnStop(Teardown)
    ```

**`@health`**

=== "Doc comment"

    ```go
    package life

    import "context"

    // Status returns the code's health.
    //
    // @health
    func Status(ctx context.Context) (string, error) {
    	return "ok", nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    // Status returns the code's health.
    func Status(ctx context.Context) (string, error) {
    	return "ok", nil
    }

    var _ = provisa.Health(Status)
    ```

**`@requires NAME` / `@requires NAME:secret`**

=== "Doc comment"

    ```go
    package feeds

    import "context"

    type Row struct {
    	ID int64 `json:"id"`
    }

    type Inputs struct {
    	AccountID string `json:"account_id"`
    }

    // Fetch fetches rows.
    //
    // @table
    // @requires REGION
    // @requires API_KEY:secret
    func Fetch(ctx context.Context, in Inputs) ([]Row, error) {
    	return []Row{{ID: 1}}, nil
    }
    ```

=== "SDK"

    ```go
    package feeds

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Row struct {
    	ID int64 `json:"id"`
    }

    type Inputs struct {
    	AccountID string `json:"account_id"`
    }

    // Fetch fetches rows.
    func Fetch(ctx context.Context, in Inputs) ([]Row, error) {
    	return []Row{{ID: 1}}, nil
    }

    var _ = provisa.Table[Inputs, Row](Fetch, provisa.Requires("REGION"), provisa.Requires("API_KEY", provisa.Secret))
    ```

**`@discover`**

Go 不提供：`@discover` 只從 Python 代碼數據來源讀取，標記了它的 Go 函數會被拒絕並指明名稱。

#### 欄位命名 {: #field-naming }

欄位按 `encoding/json` 的命名方式命名：`json` 結構標籤，沒有時則用 Go 欄位名稱。帶有具名常數的 `string` 類型是由這些值構成的列舉。`time.Time` 是時間戳記。

#### 欄類型別名 {: #column-type-aliases_1 }

這些來自 `provisa.dev/sdk/go`。

| 別名 | Go 類型 | 欄類型 |
|---|---|---|
| `Text` | `string` | text |
| `BigInt` | `int64` | bigint |
| `Double` | `float64` | double |
| `Boolean` | `bool` | boolean |
| `Timestamp` | `time.Time` | timestamp |
| `Json` | `any` | json |

#### 特殊類型 {: #special-types }

`provisa.NoInputs` 在 `Table` 或 `Stream` 函數沒有輸入結構時代表 `I`。`provisa_services.ReadContext`，或 SDK 寫法中的 `provisa.ReadContext`，是讀取上下文。`provisa.TableRef[Row]` 是受治理的表參數的類型；以 doc-comment 寫的來源則自行宣告泛型 `TableRef` 類型，Provisa 同樣按名稱認得它。

---

### Rust 參考 {: #rust-reference }

Rust 解析器是一個函式庫 crate。標籤寫在 `///` 文件註解中；類型來自函數的簽名。只有 crate 根部的 `pub fn` 項目會被提供。選用的 `provisa-sdk` crate 以編譯期常數的形式註冊函數及其標籤，編譯器會按其標籤的形狀約束每個函數。

Rust 函數既不是 `async` 也不是泛型。Rust 讀取 Python 所讀取的每個標籤，只有 `@discover` 例外，它只從 Python 代碼數據來源讀取。

#### 標籤 {: #tags_3 }

把每個標籤寫在函數文件註解中獨立的一行，或在 crate 根部以 SDK 巨集註冊函數。

**`@table`**

函數返回表的行：`Vec<T>`、`impl Iterator<Item = T>`，或兩者包在 `Result` 之內。它可以不接收任何參數、接收其輸入結構、接收其讀取上下文，或先接收輸入結構再接收讀取上下文。

=== "Doc comment"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Region {
        pub code: String,
        pub name: String,
    }

    /// Sales regions.
    ///
    /// @table
    pub fn regions() -> Vec<Region> {
        vec![Region { code: "emea".into(), name: "Europe, Middle East and Africa".into() }]
    }
    ```

=== "SDK"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Region {
        pub code: String,
        pub name: String,
    }

    /// Sales regions.
    pub fn regions() -> Vec<Region> {
        vec![Region { code: "emea".into(), name: "Europe, Middle East and Africa".into() }]
    }

    provisa_sdk::table!(regions);
    ```

**`@loader` / `@loader N`**

把 `@table` 函數標記為批次 loader。Provisa 對每批 join 鍵呼叫它一次，並在讀取上下文的 `keys` 中傳入這些鍵，即每個鍵的雜湊對應到該鍵。使用 `@loader N` 時，每批最多 `N` 個鍵。

Rust 的 loader 返回一個從每個鍵的雜湊對應到該鍵的行的映射，即 `HashMap<String, Vec<T>>` 或 `BTreeMap`。不是 join 發出的表讀取不會給出鍵；函數在任意一個鍵之下回答它自己的輸入，Provisa 取每個鍵的行。

=== "Doc comment"

    ```rust
    use std::collections::HashMap;

    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct ScoreInputs {
        pub customer_id: Option<String>,
    }

    #[derive(Serialize)]
    pub struct Score {
        pub customer_id: String,
        pub score: f64,
    }

    /// The read context, as much of it as this code reads.
    #[derive(Deserialize)]
    pub struct ReadContext {
        pub keys: Option<HashMap<String, HashMap<String, String>>>,
    }

    /// Churn score of each customer in the batch.
    ///
    /// @table
    /// @loader
    pub fn churn_score(inputs: ScoreInputs, context: ReadContext) -> HashMap<String, Vec<Score>> {
        let keys = match context.keys {
            Some(keys) => keys,
            None => HashMap::from([(String::new(), inputs.customer_id.map(|id| ("customer_id".to_string(), id)).into_iter().collect())]),
        };
        keys.into_iter()
            .filter_map(|(hash, key)| {
                let id = key.get("customer_id")?.clone();
                Some((hash, vec![Score { customer_id: id, score: 0.82 }]))
            })
            .collect()
    }
    ```

=== "SDK"

    ```rust
    use std::collections::HashMap;

    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct ScoreInputs {
        pub customer_id: Option<String>,
    }

    #[derive(Serialize)]
    pub struct Score {
        pub customer_id: String,
        pub score: f64,
    }

    /// The read context, as much of it as this code reads.
    #[derive(Deserialize)]
    pub struct ReadContext {
        pub keys: Option<HashMap<String, HashMap<String, String>>>,
    }

    /// Churn score of each customer in the batch.
    pub fn churn_score(inputs: ScoreInputs, context: ReadContext) -> HashMap<String, Vec<Score>> {
        let keys = match context.keys {
            Some(keys) => keys,
            None => HashMap::from([(String::new(), inputs.customer_id.map(|id| ("customer_id".to_string(), id)).into_iter().collect())]),
        };
        keys.into_iter()
            .filter_map(|(hash, key)| {
                let id = key.get("customer_id")?.clone();
                Some((hash, vec![Score { customer_id: id, score: 0.82 }]))
            })
            .collect()
    }

    provisa_sdk::table!(churn_score, loader = true); // or loader = 50 for a batch of fifty
    ```

**`@stream`**

函數返回迭代器，在提供訂閱的介面上，每一行在產出時就被送出。`Result<T, E>` 項目會以其錯誤結束串流。它接收 `@table` 函數所接收的內容。

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct AuditInputs {
        pub since: i64,
    }

    #[derive(Serialize)]
    pub struct AuditEvent {
        pub seq: i64,
        pub action: String,
    }

    /// Audit events, each as it happens.
    ///
    /// @stream
    pub fn audit_events(inputs: AuditInputs) -> impl Iterator<Item = Result<AuditEvent, String>> {
        (inputs.since..).map(|seq| Ok(AuditEvent { seq, action: "login".into() }))
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct AuditInputs {
        pub since: i64,
    }

    #[derive(Serialize)]
    pub struct AuditEvent {
        pub seq: i64,
        pub action: String,
    }

    /// Audit events, each as it happens.
    pub fn audit_events(inputs: AuditInputs) -> impl Iterator<Item = Result<AuditEvent, String>> {
        (inputs.since..).map(|seq| Ok(AuditEvent { seq, action: "login".into() }))
    }

    provisa_sdk::stream!(audit_events);
    ```

**`@command`**

命令按值接收參數，每個都用 serde 解碼。結尾的 `Result` 是它失敗的方式。

=== "Doc comment"

    ```rust
    /// Cancel one order.
    ///
    /// @command
    pub fn cancel_order(order_id: i64) -> Result<bool, String> {
        if order_id < 0 {
            return Err(format!("there is no order {order_id}"));
        }
        Ok(true)
    }
    ```

=== "SDK"

    ```rust
    /// Cancel one order.
    pub fn cancel_order(order_id: i64) -> Result<bool, String> {
        if order_id < 0 {
            return Err(format!("there is no order {order_id}"));
        }
        Ok(true)
    }

    provisa_sdk::command!(cancel_order);
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

把 `@command` 綁定到程式碼中的一張表，作為該表的插入、更新或刪除。

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize, Deserialize)]
    pub struct Order {
        pub id: i64,
        pub total: f64,
    }

    /// Every order.
    ///
    /// @table
    pub fn orders() -> Vec<Order> {
        Vec::new()
    }

    /// Insert orders.
    ///
    /// @command
    /// @insert orders
    pub fn add_orders(rows: Vec<Order>) -> Result<i64, String> {
        Ok(rows.len() as i64)
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize, Deserialize)]
    pub struct Order {
        pub id: i64,
        pub total: f64,
    }

    /// Every order.
    pub fn orders() -> Vec<Order> {
        Vec::new()
    }

    /// Insert orders.
    pub fn add_orders(rows: Vec<Order>) -> Result<i64, String> {
        Ok(rows.len() as i64)
    }

    provisa_sdk::table!(orders);
    provisa_sdk::command!(add_orders, insert = "orders");
    ```

**`@query`**

種類為查詢的命令。類型為 `TableRef<Row>` 的參數接收一張受治理的表，其欄是 `Row` 的欄位。請在你的 crate 中宣告 `TableRef`；Provisa 按名稱認得它。

=== "Doc comment"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
        pub region: String,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Match {
        pub store_id: i64,
        pub region: String,
    }

    /// Match stores to regions.
    ///
    /// @query
    pub fn stores_in_regions(stores: TableRef<Store>, regions: TableRef<Region>) -> Result<Vec<Match>, String> {
        let _ = (stores.name, regions.name);
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
        pub region: String,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Match {
        pub store_id: i64,
        pub region: String,
    }

    /// Match stores to regions.
    pub fn stores_in_regions(stores: TableRef<Store>, regions: TableRef<Region>) -> Result<Vec<Match>, String> {
        let _ = (stores.name, regions.name);
        Ok(Vec::new())
    }

    provisa_sdk::query!(stores_in_regions);
    ```

**`@columns`**

批次欄位轉換：每個參數是一個輸入欄的值，即一個 `Vec`，結果為每個輸入行包含一行。

=== "Doc comment"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Address {
        pub street: String,
        pub city: String,
    }

    /// Parse raw addresses.
    ///
    /// @columns
    pub fn parse_address(raw: Vec<String>) -> Result<Vec<Address>, String> {
        raw.iter()
            .map(|line| match line.split_once(',') {
                Some((street, city)) => Ok(Address { street: street.trim().into(), city: city.trim().into() }),
                None => Err(format!("{line} has no city")),
            })
            .collect()
    }
    ```

=== "SDK"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Address {
        pub street: String,
        pub city: String,
    }

    /// Parse raw addresses.
    pub fn parse_address(raw: Vec<String>) -> Result<Vec<Address>, String> {
        raw.iter()
            .map(|line| match line.split_once(',') {
                Some((street, city)) => Ok(Address { street: street.trim().into(), city: city.trim().into() }),
                None => Err(format!("{line} has no city")),
            })
            .collect()
    }

    provisa_sdk::columns!(parse_address);
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

保持落地表 `T` 最新的函數，接收它上一次執行的游標。每個引數各佔一行 `@change`。

=== "Doc comment"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Changed {
        pub store_id: i64,
        pub region_id: String,
        pub removed: bool,
        pub seq: i64,
    }

    /// Matches changed since the cursor.
    ///
    /// @change table=store_regions
    /// @change key=store_id,region_id
    /// @change removed=removed
    /// @change cursor=seq
    pub fn store_region_changes(
        stores: TableRef<Store>,
        regions: TableRef<Region>,
        since: Option<i64>,
    ) -> Result<Vec<Changed>, String> {
        let _ = (stores.name, regions.name, since);
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Changed {
        pub store_id: i64,
        pub region_id: String,
        pub removed: bool,
        pub seq: i64,
    }

    /// Matches changed since the cursor.
    pub fn store_region_changes(
        stores: TableRef<Store>,
        regions: TableRef<Region>,
        since: Option<i64>,
    ) -> Result<Vec<Changed>, String> {
        let _ = (stores.name, regions.name, since);
        Ok(Vec::new())
    }

    provisa_sdk::change!(
        store_region_changes,
        table = "store_regions",
        key = ["store_id", "region_id"],
        removed = "removed",
        cursor = "seq",
    );
    ```

**`@on-start`**

程式碼啟動時呼叫一次，不接收任何東西，或接收設定值，作為一個從名稱對應到值的映射。

=== "Doc comment"

    ```rust
    use std::collections::HashMap;

    /// Called once on start.
    ///
    /// @on-start
    pub fn setup(values: HashMap<String, String>) -> Result<(), String> {
        match values.get("REGION") {
            Some(_) => Ok(()),
            None => Err("no REGION is set up".into()),
        }
    }
    ```

=== "SDK"

    ```rust
    use std::collections::HashMap;

    /// Called once on start.
    pub fn setup(values: HashMap<String, String>) -> Result<(), String> {
        match values.get("REGION") {
            Some(_) => Ok(()),
            None => Err("no REGION is set up".into()),
        }
    }

    provisa_sdk::on_start!(setup);
    ```

**`@on-stop`**

程式碼停止時呼叫一次。它不接收任何東西。

=== "Doc comment"

    ```rust
    /// Called once on stop.
    ///
    /// @on-stop
    pub fn teardown() {}
    ```

=== "SDK"

    ```rust
    /// Called once on stop.
    pub fn teardown() {}

    provisa_sdk::on_stop!(teardown);
    ```

**`@health`**

以文字返回程式碼的狀態。`ok` 或 `healthy` 表示健康；任何其他文字說明哪裏有問題。

=== "Doc comment"

    ```rust
    /// Returns the code's status.
    ///
    /// @health
    pub fn status() -> &'static str {
        "ok"
    }
    ```

=== "SDK"

    ```rust
    /// Returns the code's status.
    pub fn status() -> &'static str {
        "ok"
    }

    provisa_sdk::health!(status);
    ```

**`@requires NAME` / `@requires NAME:secret`**

宣告程式碼需要的設定值，或一個密鑰。在 SDK 中，`requires` 和 `secret` 是除 `on_stop!` 和 `health!` 之外任何註冊的選項。

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct Inputs {
        pub region: String,
    }

    #[derive(Serialize)]
    pub struct Row {
        pub id: i64,
    }

    /// Fetch rows.
    ///
    /// @table
    /// @requires REGION
    /// @requires API_KEY:secret
    pub fn fetch(inputs: Inputs) -> Result<Vec<Row>, String> {
        let _ = inputs.region;
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct Inputs {
        pub region: String,
    }

    #[derive(Serialize)]
    pub struct Row {
        pub id: i64,
    }

    /// Fetch rows.
    pub fn fetch(inputs: Inputs) -> Result<Vec<Row>, String> {
        let _ = inputs.region;
        Ok(Vec::new())
    }

    provisa_sdk::table!(fetch, requires = "REGION", secret = "API_KEY");
    ```

#### 參數類型 {: #parameter-types_2 }

| 參數 | 類型 | 說明 |
|---|---|---|
| 輸入 | 衍生 `Deserialize` 的結構 | 用於 `@table` 和 `@stream`。每個欄位是一個表參數；`Option` 欄位是選填的。 |
| 讀取上下文 | 程式碼宣告並命名為 `ReadContext` 的結構 | 用於 `@table` 和 `@stream`，位於輸入之後。宣告你讀取的 `filters`、`order_by`、`limit`、`columns` 和 `keys` 欄位。 |
| 表參數 | 程式碼宣告並命名為 `TableRef<Row>` 的泛型結構 | 僅用於 `@command` 和 `@query`。行類型的欄位宣告輸入欄。 |
| 命令參數 | serde 能解碼的任何類型，按值接收 | 從不借用。 |

#### 欄位命名 {: #field-naming_1 }

欄位按 serde 的命名方式命名：`rename`、`rename_all`、`skip`、`flatten` 和 `default` 都會被讀取。由單元變體組成的列舉會成為由其變體名稱（或其 `rename` 值）構成的列舉。

#### 欄類型別名 {: #column-type-aliases_2 }

這些來自 `provisa-sdk`。

| 別名 | Rust 類型 | 欄類型 |
|---|---|---|
| `Text` | `String` | text |
| `BigInt` | `i64` | bigint |
| `Double` | `f64` | double |
| `Boolean` | `bool` | boolean |

對於 timestamp、date、numeric 和 json 欄，請直接使用 `chrono::DateTime`、`chrono::NaiveDate`、`rust_decimal::Decimal` 和 `serde_json::Value`。

#### 結果與串流類型別名 {: #result-and-stream-type-aliases }

| 別名 | 展開為 | 用途 |
|---|---|---|
| `Rows<T>` | `Vec<T>` | `@table` 返回類型 |
| `Stream<T>` | `Box<dyn Iterator<Item = T>>` | `@stream` 返回類型 |
| `Batch<T>` | `Vec<T>` | `@columns` 參數類型 |
| `Results<T>` | `Vec<T>` | `@columns` 返回類型 |

SDK 沒有 serde 依賴，所以它既不宣告 `TableRef` 也不宣告 `ReadContext`。請在你的 crate 中各自宣告；Provisa 按名稱認得它們。

---

### Spark 參考 {: #spark-reference }

Spark 數據來源沒有指令碼。它是與叢集的連線，叢集所持有的內容從它的目錄提供。叢集不持有的邏輯是一個普通的 Python 代碼數據來源：它的函數按數據來源的名稱開啟 Spark 數據來源的工作階段，並在該數據來源的叢集上運行。

Python 代碼數據來源需要在它自己的依賴項中包含 Spark Connect 用戶端：`pyspark-client`，版本與叢集的 Spark 一致。PyPI 只以 sdist 提供它，而代碼數據來源只安裝 wheel，所以請把它的 wheel 隨程式碼一起提供，在程式碼的 `requirements.txt` 中以路徑和雜湊指名，或由組織的套件索引提供該 wheel。worker 經由它的出站代理連到叢集，因此叢集的主機必須在出站允許清單中（[沙盒](#the-sandbox)），與程式碼呼叫的任何位址一樣。

#### 開啟工作階段 {: #opening-a-session }

`provisa_services.spark.session(name)` 返回名為 `name` 的 Spark 數據來源叢集上的 `SparkSession`：該數據來源自己的叢集，或當數據來源沒有指名時為組織的預設 Spark 叢集，並使用它儲存的憑證。Provisa 會把每個開啟的工作階段記入組織的稽核記錄。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps


    @dataclass
    class SalesRow:
        region: str
        amount: float


    def sales() -> list[SalesRow]:
        """Daily sales by region.

        @table
        """
        spark = ps.spark.session("lakehouse")
        df = spark.sql("SELECT region, SUM(amount) AS amount FROM delta.sales GROUP BY region")
        return [SalesRow(r.region, r.amount) for r in df.collect()]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_sdk import table


    @dataclass
    class SalesRow:
        region: str
        amount: float


    @table
    def sales() -> list[SalesRow]:
        """Daily sales by region."""
        spark = ps.spark.session("lakehouse")
        df = spark.sql("SELECT region, SUM(amount) AS amount FROM delta.sales GROUP BY region")
        return [SalesRow(r.region, r.amount) for r in df.collect()]
    ```

#### 叢集上的受治理表 {: #governed-tables-on-the-cluster }

`@query` 可以接收受治理的 Provisa 表作為 `TableRef` 參數。`provisa_services.spark.dataframe(session, table)` 以呼叫角色的身份經由 Arrow Flight SQL 讀取該表，並把它的行以 `DataFrame` 交給該工作階段，所以叢集只看到該角色可以讀取的行和欄。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_services import TableRef


    @dataclass
    class Order:
        region: str
        amount: float


    @dataclass
    class Total:
        region: str
        amount: float


    def regional_totals(orders: TableRef[Order]) -> list[Total]:
        """Totals of governed orders by region.

        @query
        """
        spark = ps.spark.session("lakehouse")
        frame = ps.spark.dataframe(spark, orders).groupBy("region").sum("amount")
        return [Total(r[0], r[1]) for r in frame.collect()]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Order:
        region: str
        amount: float


    @dataclass
    class Total:
        region: str
        amount: float


    @query
    def regional_totals(orders: TableRef[Order]) -> list[Total]:
        """Totals of governed orders by region."""
        spark = ps.spark.session("lakehouse")
        frame = ps.spark.dataframe(spark, orders).groupBy("region").sum("amount")
        return [Total(r[0], r[1]) for r in frame.collect()]
    ```

#### 呼叫 {: #calls }

| 呼叫 | 它給你甚麼 |
|---|---|
| `provisa_services.spark.session(name)` | 名為 `name` 的 Spark 數據來源叢集上的 `SparkSession`，使用它儲存的憑證。 |
| `provisa_services.spark.dataframe(session, table)` | 把受治理的 `TableRef` 引數作為該工作階段上的 `DataFrame`，以呼叫角色的身份經由 Arrow Flight SQL 讀取。 |

#### 欄類型 {: #column-types_1 }

套用與任何 Python 解析器相同的 Python 類型對應。見 [Python 參考](#python-reference)的欄類型表。
