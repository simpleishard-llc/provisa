# 實體解析與主數據 {: #entity-resolution-and-master-data }

Salesforce 把一家公司叫作 Acme Corp，你的 ERP 把它叫作 ACME Holdings。實體解析判定它們是同一家公司，並給這兩條記錄同一個鍵，讓查詢可以從一個系統走到另一個系統。

Provisa 內置基於規則的實體解析，並為數據管家提供有限的控制。它可以獨立使用：解析實體、查詢實體或發佈黃金記錄，都不需要外部主數據管理（MDM）系統。如果你已經有 MDM，就把它的決定轉換成[一張資料表](#the-canonical-mdm-crosswalk-table)，Provisa 會優先套用這些決定。

實體從詞彙表術語建立。[本體](ontology.md#entity-settings)頁面是它的設定參考，[GLEIF 與 Wikidata](entities-gleif-wikidata.md) 則從公共註冊庫建立一個實體。

## Provisa 建立的資料表 {: #the-tables-provisa-builds }

假設有一個名為 `company` 的實體，由 `crm` 網域中的 `accounts` 資料表和 `erp` 網域中的 `vendors` 資料表提供數據。`sales` 網域已採用它的黃金記錄。

![實體模型：accounts 和 vendors 資料表各自為所在網域的連結表提供數據，兩張連結表透過 hub_key 連接到 company 中心表，值表透過 hub_key 連接到中心表，連結表再透過同一個 hub_key 連接到黃金記錄以及從它採用的檢視。選用的規範 MDM 對照表以虛線表示，為連結表提供數據](images/entity-model.svg)

| 資料表 | 名稱 | 內容 |
| --- | --- | --- |
| 來源資料表 | 它們自己的名稱 | 你的記錄。Provisa 讀取它們，不作任何修改。 |
| 連結表，每個網域一張 | `<domain>_entity_links`，位於該網域 | 來源記錄據以配對的每個名稱、識別碼或鍵各佔一列，並帶有其記錄的 `hub_key` |
| 中心表，每個實體一張 | 實體名稱，位於實體網域 | 每個真實事物一列、一個 `hub_key` |
| 值表，每個實體一張 | `<entity>__values`，位於實體網域 | 為每個中心表列保留的名稱、識別碼和屬性值，以及有行與它相符的來源資料表 |
| 黃金記錄，每個實體一個 | `<entity>__golden`，位於實體網域 | 每條使用中的記錄一列，包含其來源，每種識別碼類型和每個屬性各一欄。它是基於中心表和值表的檢視，不儲存任何內容 |
| 被採用的黃金記錄 | 你為它們取的名稱，位於採用它們的網域 | 相同的列，儲存在由該網域擁有的實體化檢視中 |
| 規範 MDM 對照表，僅在使用外部 MDM 時 | 你的檢視或資料表，位於你的網域 | MDM 的決定：哪些來源記錄是同一個事物 |

中心表和黃金記錄不是同一回事。中心表對每個真實事物有一列，說明它存在。黃金記錄是為這個事物選定的值。

如果某個網域的[關係](ontology.md#relationship-kinds)把一個實體的記錄連接到另一個實體的記錄，該網域還會得到 `<domain>_entity_edges`。它的每一列連接兩個中心表鍵。

連結表是你的記錄與其他一切之間的連接點。它的 `hub_key` 通向中心表，同一個鍵也通向黃金記錄：

```sql
SELECT a.id, a.name, g.display_name
FROM "crm"."accounts" AS a
JOIN "crm"."crm_entity_links" AS l
  ON l.entity = 'company'
  AND l.source_ref = 'accounts.name'
  AND l.raw_value = a.name
  AND l.match IN ('exact', 'name')
JOIN "entities"."company__golden" AS g ON g.hub_key = l.hub_key
ORDER BY a.id
```

`source_ref` 指出連結是從哪一欄讀取的。`match` 上的條件保留那些使記錄成為實體一部分的連結，因為該表也會列出沒有達到這一點的相近配對。

連接是按值進行的。如果兩個帳戶同名但屬於不同的記錄，按名稱連接會為每個帳戶傳回兩條記錄。當資料表有為實體提供數據的識別碼欄時，請按該欄連接，就像 Provisa 自己從該資料表到中心表的關係那樣。

它們都是普通的受治理資料表。它們遵循你的網域和資料表權限，從你無法完整查看的來源讀取的值會對你隱藏。

### 與黃金記錄的關係 {: #relationships-to-the-golden-record }

Provisa 透過連結表把每張來源資料表關聯到中心表和黃金記錄，並把中心表關聯到黃金記錄。每個關係都有反向關係。GraphQL、Cypher 和 SPARQL 會像對待其他關係一樣沿着它們走：

```cypher
MATCH (a:Crm:Accounts)-[:IS_COMPANY_GOLDEN]->(g) RETURN a.name, g.displayName
```

從來源資料表到中心表或黃金記錄的關係開啟的 SQL 查詢，會列出它的各欄：

- 來源列的各欄；
- 來自連結表的 `rung`、`match`、`score` 和 `seen_at`，說明該列是如何配對的；
- 黃金記錄的各欄，每欄都帶 `golden_` 前綴，例如 `golden_email`；
- 來自中心表的 `first_seen`、`last_seen` 和 `retired`。

對於記錄已停用或已排除的列，黃金記錄各欄為空。中心表各欄仍顯示它的日期以及它是否已停用。

黃金記錄的 `sources` 欄位列出有行與該記錄相符的資料表，例如 `accounts, vendors`。即使某張資料表的值一個也沒有被選中，它也會列出。只是提到該實體的文件不會列出。在 `<entity>__golden` 中，每個讀取者只看到自己能夠讀取其連結欄位的資料表。被採用的檢視儲存完整的清單，因此由其擁有者決定誰可以讀取該欄位。

只有當角色能讀取關係的兩端以及連結表時，才能看到該關係；透過黃金記錄，它只能讀取它在中心表和值表中能讀取的名稱和值。

## 記錄如何配對 {: #how-records-match }

Provisa 先嘗試最強的證據。後面的步驟可以把未配對的記錄加入某個組，但永遠不會合併前面步驟形成的兩個組。

1. **身分關係。** 由已確認的[身分關係](ontology.md#relationship-kinds)連接的兩列是同一條記錄。[規範 MDM 對照表](#the-canonical-mdm-crosswalk-table)的列也在這裏套用。
2. **識別碼。** 同一類型的相等值（例如 LEI 或電郵地址）精確配對。
3. **名稱和別名。** 名稱在去除大小寫、標點、重音符號和法律後綴後進行比較。「Acme Corp」和「ACME, Inc.」都變成 `acme`。別名按它所代表的名稱進行配對。

有些證據太弱，不足以合併。設定模糊配對門檻後，相似的名稱會被評分並列出；設定常見名稱門檻後，被太多列共用的名稱也會被列出。沒有人確認過的身分關係同樣只產生帶分數的候選。它們都不會被合併。數據管家可以在**別名審核**分頁中看到相似的名稱，接受某個名稱就會把它設為別名。

不同的識別碼會讓記錄保持分開。當一個網域中的兩條記錄對同一種識別碼類型有不同的值時，無論它們還有甚麼相同之處（包括主 ID），都會保持分開。**上下文健康狀況**在**識別碼衝突**下列出每一對。

每個連結都在它的 `rung` 欄中保存放置它的證據：

| `rung` | 連結的放置依據 |
| --- | --- |
| `locator` | 身分關係或規範 MDM 對照表 |
| `identifier` | 相等的識別碼 |
| `key` | [有鍵的實體](ontology.md#resolved-and-keyed-entities)的權威鍵 |
| `name` | 名稱或別名 |
| `probabilistic` | 只有分數。該連結是候選，沒有合併任何內容 |
| `unresolved` | 沒有依據。該記錄單獨存在，或在封閉實體中未配對 |

## 數據管家能控制甚麼 {: #what-a-steward-controls }

Provisa 的實體治理是有限的。它涵蓋決定配對的規則，達不到人們對 MDM 的期望。

| 數據管家可以 | 效果 |
| --- | --- |
| 確認哪些欄是名稱和[識別碼](ontology.md#identifier-kinds-and-foreign-keys) | 只有已確認的欄參與配對 |
| 確認[身分關係](ontology.md#relationship-kinds) | 它們連接的列成為同一條記錄 |
| 為[規範來源](ontology.md#closed-entities-and-canonical-sources)排序 | 與記錄連結的排名最高的來源為它命名 |
| 封閉實體 | 只有規範來源建立記錄。其他列連結到其中之一，或保持未配對 |
| 加入[別名](ontology.md#alias-columns)，以及永遠不配對的名稱 | 下一次重新整理會套用它們 |
| 排除一個連結或整條記錄 | 在撤銷排除之前，它在每次重新整理中都被排除在外 |

實體的**配對**分頁列出它的排除項並可撤銷它們。你可以透過管理 API 建立排除項，或者批准 AI 用戶端透過 MCP 提出的請求來建立。

**從 0.1.0-alpha.521 或更早版本升級。** 這些版本根據記錄自身的值產生 `hub_key`。現在鍵是隨機的，因此針對舊鍵儲存的決定不配對任何記錄，Provisa 會在升級後第一次啟動時刪除它。你會失去已排除的連結和記錄、已排除的記錄間關係，以及關於文字在何處提到某條記錄的決定。你排除過的內容會在下一次重新整理時回來。升級前，請記下每個實體**配對**分頁中的排除項，升級後再重新建立。

一些你可能期望 MDM 提供的功能並不存在：

- 配對不會逐條批准。規則在每次重新整理時作用於每條記錄。
- 沒有人手寫主記錄。黃金記錄中的每個值都從來源讀取，並由規則選出。
- `hub_key` 不是帶有合併歷史的主 ID。它是 Provisa 為記錄產生並在重新整理之間保留的隨機值。當記錄與另一條記錄合併或取得某個值時，它仍可能得到另一個鍵。可以用它連接，但不要把它作為永久 ID 儲存到其他系統中。當兩條記錄合為一條時，不再使用的中心表列會被標記為 `retired`。
- 不會向你的來源系統寫回任何內容。

如果你需要這些功能，請使用 MDM，並讓 Provisa 讀取它。

## 使用外部 MDM {: #with-an-external-mdm }

整合外部 MDM，就是把它的對照表轉換成 Provisa 的規範對照表。Provisa 用它來建立連結表，把每條來源記錄連接到它的中心表記錄。這樣你就得到一個跨所有來源的關聯模型。Provisa 可以協助編寫這種轉換，但並非總能做到。

像註冊其他資料庫一樣，把 MDM 的資料庫註冊為來源。Provisa 讀取它，永遠不向它寫入。

### 規範 MDM 對照表 {: #the-canonical-mdm-crosswalk-table }

規範 MDM 對照表為 MDM 所知的每條來源記錄提供一列。`entity` 和 `master_id` 相同的列是同一條記錄。

| 欄 | 內容 |
| --- | --- |
| `entity` | 實體名稱，例如 `company` |
| `master_id` | MDM 為該真實事物分配的 ID |
| `source` | 記錄所在來源的 ID；對於檢視中的記錄則為 `__derived__` |
| `table` | 資料表名稱，按你在 SQL 中的寫法 |
| `columns` | 識別該列的欄，形式為名稱的 JSON 陣列 |
| `keys` | 這些欄的值，順序相同，形式為 JSON 陣列 |

通常你會把它寫成基於 MDM 自身對照表的檢視。在**表格**頁面上，開啟該檢視並編輯它，然後在它的 **API** 部分中開啟 **MDM 對應**。在 `config.yaml` 中，在該檢視上設定 `mdm_mapping: true`。Provisa 會在儲存時檢查各欄，並指出缺少的欄。

你可以標記多張資料表，例如每個 MDM 一張。實體上不需要宣告任何內容：每張被標記的資料表都會為它的列所指出的每個實體讀取。

`columns` 可以指出任何能識別一列的欄，不限於資料表的鍵。每個鍵按其欄的類型進行比較，因此 `1007` 和 `"1007"` 會在整數欄中找到同一列。為 `null` 的鍵不配對任何內容。

文字鍵請直接寫出字元本身。在字串中，只有 `\"`、`\\` 和 `\/` 會被當作跳脫字元讀取，使用 `\n` 或 `\u00e9` 的列不會被套用。

### 讓發現功能編寫檢視 {: #let-discovery-write-the-view }

先建立實體，並讓兩張或更多張資料表為它提供數據，然後註冊 MDM 的對照表。接着開啟**關係**，按下**發現**，並對包含它們的網域執行發現。

在本次執行的建議上方，Provisa 會列出每張看起來像外部 MDM 對照表的資料表。它依據的是資料表中的鍵，而不是資料表名稱。必須符合三點：

- 它的鍵至少屬於兩張為實體提供數據的資料表
- 每個鍵大約出現一次
- 它配對的記錄在名稱或識別碼上一致

訂單清單，或者公司及其母公司的清單，不符合條件。鍵經過雜湊或隨機產生的資料表也不符合，因為這些鍵不配對任何記錄。

按下**檢查檢視**可以看到：

- 每個系統的鍵如何讀取，並附有範例。Provisa 能處理前導零、前面的固定文字、一段文字中的多個鍵欄，以及寫在鍵中的系統名稱
- SQL，你可以編輯它
- 有多少列找到了它們的記錄，以及沒找到的列的範例
- MDM 中沒有對應到實體任何資料表的系統

如果某個系統的鍵同樣適合兩張資料表，Provisa 會把兩者都顯示出來，由你選擇。如果你編輯了 SQL，請在建立檢視前按下**重新計數**。**建立檢視**會把它儲存在 MDM 資料表所在的網域中，並開啟 **MDM 對應**。實體的下一次建置會讀取它。

### 未套用的列 {: #rows-that-are-not-applied }

Provisa 從不猜測。**上下文健康狀況**會在**未套用的 MDM 對照列**下列出它無法套用的每一列，並提供以下原因之一：

| 原因 | 需要修正甚麼 |
| --- | --- |
| 未指出使用中的實體 | `entity` 為空，或沒有指出使用中的實體，例如拼寫錯誤 |
| 沒有主 ID | `master_id` 為空 |
| 沒有這樣的資料表為該實體提供數據 | 該來源中沒有這個名稱的資料表為實體提供數據 |
| 資料表中沒有這些欄 | `columns` 不是該資料表欄名的陣列 |
| 無法讀取它的鍵 | `keys` 不是每欄一個值的陣列 |
| 沒有列具有這些鍵 | 資料表中沒有這樣的記錄 |
| 有多列具有這些鍵 | 這些欄不能識別唯一的一列 |
| 各 MDM 對這條記錄意見不一 | 兩張被標記的資料表都知道兩條記錄，只有一張說它們是同一條。這兩張表都不會套用到這些記錄上 |

一列屬於它指出的實體。如果 `entity` 為空或拼寫錯誤，該列不屬於任何實體，也不會被套用。它只列出一次：列在它指出的實體下，或者在 `entity` 為空時列在**無實體**下。只有在某個實體重新整理之後才會列出列，因此沒有使用中的實體時不會列出任何內容。

### 實例示範 {: #a-worked-example }

Salesforce 中有帳戶 1007，Acme Corp。NetSuite 中有美國供應商 88，ACME Holdings。它們分別是來源 `crm` 和 `erp`。它們的名稱規範化後為 `acme` 和 `acme holdings`，因此沒有規則能把它們連起來。兩個系統中都還有 Globex，它按名稱配對。

```yaml
glossary_terms:
- name: company
  definition: A company we sell to or buy from.
  approve: true
  domains: [crm, erp]
  entity:
    groundings:
    - { table: accounts, column: name, role: name }
    - { table: vendors, column: name, role: name }
    canonical:
    - { table: accounts, column: name }
```

MDM 知道得更多。它自己的對照表 `mdm.customer_xref` 給兩條 Acme 記錄分配了同一個主 ID。它把供應商的兩個鍵欄寫成一段文字，中間以 `|` 分隔：

| master_id | system | record_key |
| --- | --- | --- |
| M-1 | salesforce | 1007 |
| M-1 | netsuite | US\|88 |

#### 編碼的鍵 {: #an-encoded-key }

以下檢視拆分該文字並命名各欄：

```sql
SELECT 'company' AS entity, x.master_id,
       'crm' AS source, 'accounts' AS "table",
       '["id"]' AS "columns",
       '[' || x.record_key || ']' AS "keys"
FROM "mdm"."customer_xref" AS x
WHERE x.system = 'salesforce'
UNION ALL
SELECT 'company', x.master_id,
       'erp', 'vendors',
       '["country","vendor_no"]',
       '["' || split_part(x.record_key, '|', 1) || '",'
            || split_part(x.record_key, '|', 2) || ']'
FROM "mdm"."customer_xref" AS x
WHERE x.system = 'netsuite'
```

它產生規範 MDM 對照表：

| entity | master_id | source | table | columns | keys |
| --- | --- | --- | --- | --- | --- |
| company | M-1 | crm | accounts | ["id"] | [1007] |
| company | M-1 | erp | vendors | ["country","vendor_no"] | ["US",88] |

#### 雜湊的鍵 {: #a-hashed-key }

有些 MDM 儲存的是鍵的雜湊，這裏位於 `mdm.customer_xref_hashed`：

| master_id | system | record_hash |
| --- | --- | --- |
| M-1 | netsuite | c507080a1d6b28c7ce037b30381ca208 |

雜湊無法還原為鍵。如果你知道 MDM 如何計算它，就從你自己的列計算出同樣的雜湊，並按它配對。先在 `erp` 網域中加入一個檢視 `vendor_hashes`：

```sql
SELECT v.country, v.vendor_no,
       md5(v.country || '|' || v.vendor_no) AS record_hash
FROM "erp"."vendors" AS v
```

然後註冊一個從 `customer_xref_hashed.record_hash` 到 `vendor_hashes.record_hash` 的關係，因為 Provisa 只沿着[已註冊的關係](admin.md#relationship-editor)連接資料表。你標記的檢視從 `vendor_hashes` 讀取每個鍵：

```sql
SELECT 'company' AS entity, x.master_id,
       'erp' AS source, 'vendors' AS "table",
       '["country","vendor_no"]' AS "columns",
       '["' || v.country || '",' || v.vendor_no || ']' AS "keys"
FROM "mdm"."customer_xref_hashed" AS x
JOIN "erp"."vendor_hashes" AS v ON v.record_hash = x.record_hash
WHERE x.system = 'netsuite'
```

如果你不知道雜湊是如何計算的，就必須由 MDM 提供鍵。這是 Provisa 無法協助編寫轉換的情況。

#### 有甚麼變化 {: #what-changes }

這個查詢列出每條來源記錄及其鍵，這裏截短為八個字元。中心表鍵是隨機的，因此下面顯示的只是範例，你的會不同：

```sql
SELECT l.source_ref, l.raw_value AS name, l.rung,
       substring(l.hub_key, 1, 8) AS hub_key, h.display_name
FROM (
  SELECT * FROM "crm"."crm_entity_links"
  UNION ALL
  SELECT * FROM "erp"."erp_entity_links"
) AS l
JOIN "entities"."company" AS h ON h.hub_key = l.hub_key
WHERE l.entity = 'company' AND l.match IN ('exact', 'name')
ORDER BY l.source_ref, l.raw_value
```

在標記該檢視之前，兩條 Acme 記錄各有一個中心表列：

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | unresolved | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | unresolved | 4de7ab9c | ACME Holdings |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

之後，它們共用一個：

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | locator | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | locator | 0a5fee2c | Acme Corp |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

兩個中心表列合為一個。`acme holdings` 的列仍在中心表中，被標記為 `retired`，黃金記錄檢視不包含它。Salesforce 是規範來源，因此這條記錄被命名為 Acme Corp。

沒有變化的部分同樣重要：

- `accounts` 和 `vendors` 的內容與之前相同。
- 模型中的資料表類型相同。`mdm` 網域像每個為實體提供數據的網域一樣得到一張連結表，它保持為空，因為對照列是關於其他記錄的證據。
- `M-1` 不是 `hub_key`。它只說明哪些記錄屬於一起。
- Globex 不在對照表中，仍按名稱配對。

### 使用 MDM 的名稱 {: #use-the-mdms-names }

MDM 的主表保存着它的數據管家選定的名稱。要把這些名稱帶入你的黃金記錄，請把主表也設為實體的來源：

1. 把它的名稱欄錨定到實體，並在[規範來源](ontology.md#closed-entities-and-canonical-sources)中把它排在第一位。
2. 在規範 MDM 對照表中為每條主記錄加入一列，以 MDM 作為 `source`，主表作為 `table`，主 ID 同時作為 `master_id` 和鍵。

這樣，主記錄就會連結到它所代表的那些記錄所在的同一條中心表記錄，並為它們提供名稱。它的[別名欄](ontology.md#alias-columns)與其他來源中的一樣起作用。

## 尋找和檢查記錄 {: #find-and-check-a-record }

開啟**上下文**，然後開啟**實體**，並選擇一個實體。它的面板在**記錄**處開啟，統計實體的記錄以及它們背後的來源列。數據管家還能看到有多少別名在等待審核。**尋找記錄**按名稱、別名或識別碼進行搜尋。

記錄檢視由上往下閱讀：

- **黃金記錄**顯示保留的每個值、它來自的欄，以及保留它的規則。
- **來源記錄**顯示與它配對的每一列，包括所在的系統、資料表和鍵，以及配對它的證據。按規範 MDM 對照表配對的列會顯示主 ID 和鍵。
- **血緣**繪製這些列經過中心表、到達每個黃金記錄檢視的路徑。
- **相關記錄**繪製它所連接的其他實體的記錄。

你只能看到你的角色能讀取的列和欄。每條記錄都有自己的地址，因此你可以把它的連結發給別人。

### 採用黃金記錄 {: #adopt-golden-records }

中心表屬於實體網域。要對它的記錄做報表，網域可以用**採用為黃金記錄**採用它們，Provisa 會建立一個由該網域擁有的實體化檢視。它還會在檢視與實體的來源資料表和中心表之間建立雙向關係，實體頁面會列出這些關係。當檢視被移除或不再是實體化檢視時，這些關係會消失。檢視的欄以及你需要的權限見[黃金記錄](ontology.md#golden-records)。

### 實體地圖 {: #the-entity-map }

實體頁面上的**檢視 ERD**會繪製你的實體以及連接它們的關係。每個實體都是一個框，裝着為它提供數據的資料表，框上的按鈕可以把它展開成這些資料表。只是引用實體的資料表（例如包含客戶鍵的訂單）留在框外，只畫輪廓，並以虛線連接。選擇一個實體，即可在圖旁開啟它的記錄和來源。參見[實體地圖](ontology.md#entity-map)。

### 供 AI 用戶端使用的實體工具 {: #entity-tools-for-ai-clients }

AI 用戶端透過 [MCP 伺服器](integrations.md#mcp-ai-agents)存取實體，使用呼叫者自己的角色。

| 工具 | 作用 |
| --- | --- |
| `list_entities` | 列出實體及其來源和規則 |
| `describe_entity` | 提供某個實體的定義、來源、別名和排除項 |
| `resolve_entity` | 找出某個名稱或識別碼解析至的中心表鍵，並附上分數和原因 |
| `entity_references` | 列出某個中心表鍵背後的每個來源值和文字提及 |
| `entity_neighbors` | 走訪相連的記錄，並為每條提供信心度 |
| `request_entity_exclusion` | 請求實體的數據管家排除某個連結或某條記錄 |
| `request_entity_grounding` | 請求某欄的數據管家把它設為實體的來源 |

AI 用戶端不能更改實體。最後兩個工具會提出請求，由數據管家決定。
