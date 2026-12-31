# SQL

Provisa 讀取 PostgreSQL 的 SQL，使用你模型中的名稱。本頁介紹在瀏覽器中編寫它的工具，以及 Provisa 為 PostgreSQL 增加的兩個子句。無論由哪個引擎執行，同一條陳述式都給出同樣的答案；無論怎樣寫，適用的權限也都相同。

## 在瀏覽器中編寫 SQL {: #writing-sql-in-the-browser }

SQL 頁面有一個編輯器和一個 **Canvas**。Canvas 把同一條陳述式畫成資料表和聯結，因此在其中一處所做的更改會顯示在另一處。從側邊欄把資料表拖到上面即可開始查詢。

### 找出資料表之間如何連接 {: #find-how-tables-connect }

你不需要事先知道聯結。在 Canvas 上按住 Shift 點擊兩張或以上資料表，然後選擇 **How do these connect?** Provisa 會列出經由已批准的關係從一張資料表到另一張的最短路線，並用一句話描述每條路線：

> orders 的每一行對應 customers 的一行。

把指標移到某條路線上即可預覽。**Add these tables** 會把它連同所經過的資料表一起放入查詢。沒有與其他任何資料表聯結的資料表會標為 **Not connected**，你可以只針對它提出同樣的問題。

Canvas 加入的聯結會保留沒有相符的行。開啟 **Keep only matches** 可以去掉它們，也可以點擊某個聯結來單獨設定它的類型。

### 在你工作的地方詢問 Polly {: #ask-polly-where-you-are-working }

選取陳述式的一部分，然後按 Ctrl+'（Mac 上為 ⌘'）。所選內容下方會開啟一個小框，Polly 可以在其中解釋 SQL、修正它、優化它，或按你輸入的內容去做。錯誤訊息和結果欄位的標題也可以開啟同樣的框。

在你選擇 **Replace selection** 或 **Insert below** 之前，你的陳述式保持不變。如果你在此期間編輯了文字，就不會寫入任何內容，框中會說明原因。**Continue in Polly** 會把這段對話移到 Polly 的面板。

在你輸入時，SQL 編輯器會建議你的網域、網域中的資料表和欄位，以及此處可用的關鍵字、函數和類型。Provisa 不執行的陳述式（例如 `COPY`、`GRANT` 和 `VACUUM`）不會被建議。向數據來源傳送原生 SQL 的命令是例外：它的編輯器會建議 PostgreSQL 自身的詞。

## PIVOT 和 UNPIVOT {: #pivot-and-unpivot }

PostgreSQL 沒有這兩個子句。Provisa 增加了它們，採用 SQL Server 的 T-SQL 所用的形式，在 T-SQL 使用方括號的地方用雙引號括住名稱。它們可用於 SQL 瀏覽器、pgwire 和 Flight SQL，以及檢視的定義。

每個子句都作用於 `FROM` 中的一項：資料表、檢視或子查詢。

### PIVOT：行變成欄位 {: #pivot-rows-into-columns }

```sql
FROM source PIVOT (aggregate(value) FOR column IN ("email", "phone")) AS name
```

假設有一張資料表，客戶的每個值佔一行：

| hub_key | key_space | value |
| --- | --- | --- |
| 1 | email | `a@example.com` |
| 1 | phone | 555-0100 |
| 2 | email | `b@example.com` |

這會為每個 `hub_key` 給出一行，並為列出的每個名稱給出一個欄位：

```sql
SELECT *
FROM (SELECT hub_key, key_space, value FROM entities.customer__values) AS v
PIVOT (MAX(value) FOR key_space IN ("email", "phone")) AS g
```

| hub_key | email | phone |
| --- | --- | --- |
| 1 | `a@example.com` | 555-0100 |
| 2 | `b@example.com` | null |

- **按甚麼分組。** 數據來源中該子句沒有提到的每個欄位。像上面那樣，在子查詢中只選擇你想要的欄位。
- **列出的名稱。** 每個名稱既是要尋找的值，也是所產生欄位的名稱。它會被轉換為與之比較的欄位的類型，因此 `FOR year IN ("2024", "2025")` 可用於整數。要給欄位另起名稱，請在 `SELECT` 清單中進行。
- **必須列出各個值。** `FOR key_space IN (ANY)` 和子查詢會被拒絕，因為答案的欄位在執行之前就要確定。
- **一個彙總**，而且 `AS` 之後的名稱是必需的。

### UNPIVOT：欄位變成行 {: #unpivot-columns-into-rows }

```sql
FROM source UNPIVOT (value FOR column IN ("email", "phone")) AS name
```

這會為每一行中列出的每個欄位給出一行。`value` 和 `column` 是所產生的兩個欄位的名稱：

```sql
SELECT id, kind, value
FROM crm.people
UNPIVOT (value FOR kind IN ("email", "phone")) AS u
```

為 null 的欄位不產生行。列出的各欄位必須有共同的類型。如果沒有，請在子查詢中把它們轉換為同一類型。

### 各自代表甚麼 {: #what-each-stands-for }

兩者都是書寫你本可以手寫的 SQL 的更短方式。在其他任何元件讀取陳述式之前，Provisa 就用那段 SQL 取代它們，沒有任何引擎會收到這兩個子句。第一個示例的含義是：

```sql
SELECT hub_key,
       MAX(CASE WHEN key_space = 'email' THEN value END) AS email,
       MAX(CASE WHEN key_space = 'phone' THEN value END) AS phone
FROM entities.customer__values
GROUP BY hub_key
```

因此，權限的作用與對那條陳述式相同。行規則和遮罩先套用到數據來源，當 `value` 對你的角色遮罩時，`email` 和 `phone` 保存的是遮罩後的值。PIVOT 只按你的角色可以看到的欄位分組，提到它看不到的欄位會被拒絕。

用這兩個子句之一儲存的檢視，會儲存為它所代表的 SQL，再次開啟時其定義也是那樣顯示。直接作用於資料表的 PIVOT，按儲存檢視時該資料表擁有的欄位分組。要按之後加入的欄位分組，請重新儲存檢視。

Provisa 無法取代的子句會被拒絕並附上原因，絕不會從陳述式中丟掉。三個常見原因：

| 訊息內容 | 處理方法 |
| --- | --- |
| The columns of the source are not known here | 在子查詢中寫出它們：`FROM (SELECT a, b FROM ...) AS source PIVOT (...)` |
| Its result would have two columns of one name | 不要把另一個欄位放入子查詢，或在那裡給它另起名稱 |
| It stands on a join | 把聯結放進寫明其欄位的子查詢 |

## PostgreSQL 沒有的星號 {: #stars-postgresql-doesnt-have }

有些引擎接受代表按模式選出的欄位的星號，或接受 PostgreSQL 不允許出現星號的位置上的星號。Provisa 在每個引擎上都拒絕它們，無論是在查詢中還是在儲存檢視時：

- `COLUMNS(...)`
- 帶有模式的星號，如 `* LIKE 'a%'`，或與 `ILIKE`、`SIMILAR TO` 或 `GLOB` 一起使用
- `ORDER BY *`、`(*)`、`ROW(*)` 和 `* AS name`

訊息會指明該形式，並要求你寫出欄位名稱。PostgreSQL 自己的星號照常可用，其中包括 `t.*`、`count(*)` 和 `ROW(t.*)`。
