# 數據產品 {: #data-products }

數據產品是一組具名、有擁有者、共同發佈以供使用的資料表集合。它是目錄向使用者公開的單位，即某個網域已宣告就緒的一組整理後的資料表。欄位遵循ODPS（開放數據產品標準）詞彙，適用於Provisa已擁有真實來源之處。

## 網域擁有權規則 {: #domain-ownership-rule }

每個數據產品恰好由一個網域擁有（`domain_id` 為必填欄位）。資料表只有在與數據產品共享相同 `domain_id` 時，才可加入該數據產品。UI會將資料表選擇器限定於該產品所屬的網域；後端會在儲存產品成員時，拒絕網域不相符的成員。

若某產品需要另一網域的數據，必須先將該數據以網域檢視形式引入，再將該檢視納入為成員。

## 輸出埠 {: #output-ports }

屬於數據產品成員的資料表和命令，就是它的**輸出埠**，即使用者所見的可查詢介面。成員資格是多對多的：資料表、檢視或命令可以屬於其網域中任意數量的產品，產品也可以有任意數量的成員。成員只能在產品上新增和移除：透過 `setDataProductMembers` 變更操作（或設定中產品的 `tables` 和 `commands` 清單）。資料表自己的頁面會以唯讀方式列出它所屬的產品。

## 方案 {: #offers }

存取數據產品是透過方案進行的。產品起初有一個方案 `default`：`viewer` 角色、完整數據、附數據品質結果、不含剖析。它沒有標記為公開。任何其他方案都由擁有者新增。

每個方案有：

| 欄位 | 備註 |
| --- | --- |
| `name` | 在產品內唯一 |
| `role_id` | 接受方案所授予的角色。它必須是擁有者可以授予的角色：即其 `roles` 權利清單所涵蓋的角色，透過他們所扮演的、持有 `assign_entitlements` 或 `user_management` 的角色。儲存任何其他角色會被拒絕 |
| `data_level` | `full`（產品的數據集）、`sample`（一個或多個在數據集之上的現有檢視，列於 `sample_views`，它們合起來讀取每個數據集，且不讀取其他任何東西）或 `synthetic`（每個數據集都必須有剖析器） |
| `dq_results` | 是否包含產品的數據品質結果 |
| `profiles` | 是否包含數據集的剖析。合成方案沒有剖析 |
| `open` | 只有在數據已經公開時才允許：該角色是組織中每個角色都繼承的角色，它讀取每個數據集，並且它的任何授權都沒有遺漏某個數據集。否則把方案標為公開會被拒絕，並指出哪些不是公開的。公開方案不需要申請：API 對它回報 `query_now` |
| `duration_days` | 接受方案所授予的內容持續多久；無表示沒有終點 |

產品的數據集是它的成員資料表和檢視。產品擁有的檢查器資料表保存它的數據品質結果，它不是數據集。

### 申請 {: #bids }

已登入的申請者針對某個方案提出申請並說明目的。Provisa 不決定申請：申請會觸發對外的請求掛鉤，由接收它的一方決定。如果方案在申請之後有變更，接受會被拒絕，申請者需重新申請。拒絕需說明理由。申請者可以撤回待處理的申請，或取消已被接受的申請；兩者都是取消，經由同一個掛鉤送出。

### 請求掛鉤 {: #request-hooks }

組織的請求掛鉤是一個 URL 和一個密鑰，透過 `PUT /admin/data-products/request-hook` 設定。密鑰按你輸入的內容儲存，可以是一個值，或 `${secret:NAME}` 這類參照，並在使用時像其他任何憑證一樣解析。回應只說明密鑰是否已設定，從不傳回密鑰。每個請求都以 JSON 發送到它，並在 `X-Provisa-Signature` 中簽名（`sha256=` 加上以該密鑰對本文計算的 HMAC-SHA256 十六進位值），其 id 作為 `Idempotency-Key`：

```json
{"id": "…", "kind": "bid", "requester": "u1", "product": "c360",
 "offer": {"name": "default", "role": "viewer", "data_level": "full", "sample_views": [],
           "dq_results": true, "profiles": false, "duration_days": null},
 "contracts": {"sales.orders": "1.0.0"}, "purpose": "churn study"}
```

取消帶有該申請的條款和 `purpose`、`"kind": "cancel"`、其自身的 `reason`，以及它所取消的請求的 id（在 `cancels` 中）。

沒有設定掛鉤，也沒有身分提供者持有存取權時，請求會進入產品自己的佇列：擁有者角色在那裏接受或拒絕它，取消則立即套用。當身分提供者持有存取權（`auth.assignments_source: claims`）時，沒有設定掛鉤的請求會被拒絕。

決定透過 `POST /admin/data-products/decisions` 返回：`request_id`、`outcome`（`accepted` 或 `declined`）、`decider`、`decided_at`，拒絕時還有 `reason`。呼叫者已登入，並以自己的身分、作為產品的擁有者角色做出決定。如果決定不符合任何待處理的請求，或決定者不可以授予該方案的角色，則決定會被拒絕。再次送出的相同決定，會以請求目前的狀態回應。

由 Provisa 持有存取權時，被接受的申請是對所申請內容的普通管理員授權，歸屬於決定者。它會指派該角色，或重新授予申請者已持有的角色，並在申請者針對該角色的 `tables` 權利清單中加入項目：數據集（對於樣本，則只加入檢視，絕不加入其下的資料表），以及方案包含時的數據品質結果和剖析。原本不持有該角色的申請者，獲授的是縮窄至這些項目的角色。

有期限時，這些項目在期限之後結束，接受時所做的角色授權亦然。再次被授予的角色，會在授予它的各個到期日中最晚的一個結束，而且沒有任何終點會晚於任何一個日期。方案的摘要會說明接受它所會造成的任何延長，例如「將你的 viewer 角色從 2026 年 11 月 21 日延長至無終止日期」。

被接受的取消，會移除僅由該申請的授權所新增的內容：它的項目連同其到期日，以及如果是該授權建立的角色。它不會恢復已延長的日期。當身分提供者持有存取權時，決定只會更新請求的狀態。

數據不再公開的公開方案會被列入覆核（`review`）。接受合成方案目前會被拒絕，因為尚無任何讀取為角色提供產品的合成數據。

### 角色請求和欄位請求 {: #role-and-column-requests }

在 **Admin > Requests** 中，**Request access** 用一個表單要求新角色、讀取欄位，或兩者兼有。請求者可以指明的欄位，就是目錄向其列出的那些欄位。

- 對新角色的請求會送交 `user_management` 的持有者。接受請求會建立該角色並把它指派給請求者。在獲授予欄位之前，該角色不能讀取任何內容。
- 對欄位的請求會送交這些欄位所屬網域的數據管家，每個網域一個請求。接受請求會把該角色加入這些欄位的讀取者。沒有數據管家的網域會被拒絕。
- 與新角色一起傳送的欄位請求會被擱置，直到該角色獲接受。拒絕或撤回角色請求會使它們終止。

設定了請求掛鈎時，兩者會分別以 `"kind": "role"` 和 `"kind": "columns"` 傳送給它，其決定透過同一個決定端點傳回。被擱置的請求在解除擱置時傳送。

決定欄位請求或申購的人可以看到其角色的影響範圍：擁有該角色的人，以及指派它的規則。他們可以因為角色範圍過闊而拒絕。隨後會向請求者提供一個已填好相同欄位的角色請求。

## 合約 {: #contracts }

合約由方案衍生。對於每個方案，每個數據集有一份 ODCS 合約，即該方案的條款套用於該數據集：

- 其結構描述是該方案角色所讀取的數據集欄位：角色不讀取的欄位會被排除，被遮罩的欄位會標明為已遮罩；
- 其列規則以文字說明（每條規則的描述）；
- 其數據層級：完整數據集、方案在其上的樣本檢視，或合成數據；
- 產品的數據品質承諾一律會說明，方案則說明是否可以讀取其結果；
- 方案包含剖析時，會列出數據集的剖析資料表。

產品所有合約共有的內容，只在產品上寫一次：擁有者、描述（`purpose`、`usage`、`limitations`）、`freshness`（讀取可以落後於其數據來源的秒數；沒有它時，適用每個數據集自己的快取新鮮度）和支援。

每當方案被儲存，它的合約就會重新衍生。條款有變更的合約會取得下一個版本：重大變更（移除或遮罩欄位、新增列規則、數據減少、撤回數據品質結果或剖析、期限縮短、限制有變更）取得下一個主要版本，其他任何變更取得下一個次要版本。每個版本都會連同與前一版本的差異一併保留。

方案合約取代人手撰寫的逐表合約。

ODPS 匯出會為每個方案和數據集寫出一個輸出埠，由該方案的合約作版本管理並指名它，並在 `customProperties`（`offers`）下列出各方案。每份合約提供於 `/data-products/{id}/offers/{offer}/contracts/{source.schema.table}.yaml`，其各版本提供於 `.../versions.json`。合約的每個欄位都指名其所依據的術語，產品所涉及的術語則以 Apache Ossie 本體提供於 `/data-products/{id}/ontology.ossie.yaml`（參見[有依據的術語](metadata-export.md#grounded-terms)）。

## 方案 API {: #offers-api }

| 方法與路徑 | 誰 | 作用 |
| --- | --- | --- |
| `GET /admin/data-products/{id}/offers` | `data_product_read` | 各方案，每個方案附其合約和呼叫者的延長摘要 |
| `GET /admin/data-products/{id}/grantable-roles` | 網域中的 `data_product_rw` | 呼叫者可以放入方案的角色 |
| `POST /admin/data-products/{id}/offers`、`PUT .../offers/{offer_id}`、`DELETE .../offers/{offer_id}` | 網域中的 `data_product_rw`，以及產品的列規則 | 新增、更改或移除方案。移除方案會拒絕其待處理的申請 |
| `POST /admin/data-products/{id}/offers/{offer_id}/bids` | 已登入的申請者 | 申請，並說明 `purpose`；觸發請求掛鉤。對公開方案（`query_now`）會被拒絕 |
| `GET /admin/data-products/{id}/bids` | 擁有者角色看到每個申請，其他人只看到自己的 | 申請，最新的在前 |
| `POST /admin/data-products/{id}/bids/{bid_id}/accept`、`.../decline`（附 `reason`） | `data_product_read` 以及產品的擁有者角色 | 在本地佇列中決定申請，經由決定掛鉤 |
| `POST /admin/data-products/{id}/bids/{bid_id}/withdraw`、`.../cancel`（附 `reason`） | `data_product_read`，以申請者身分 | 取消待處理或已被接受的申請 |
| `POST /admin/data-products/decisions` | `data_product_read` 以及產品的擁有者角色 | 決定掛鉤 |
| `GET`、`PUT /admin/data-products/request-hook` | 組織設定 | 組織的請求掛鉤 |
| `GET /admin/data-products/{id}/profiles` | `data_product_read` | 每個數據集的最新剖析，並按呼叫者的角色清理：被遮罩或標有 PII 標籤的欄位只顯示其類型、空值率和相異值數量，不顯示任何值 |

## 詳情面板分節 {: #detail-panel-sections }

在管理員UI中開啟數據產品，會顯示以下面板：

| 面板 | 顯示內容 |
| --- | --- |
| 輸出埠 | 成員資料表及其欄位；成員命令；範例查詢（GraphQL、SQL、Cypher、gRPC、JSON:API、REST） |
| 合約 | 產品的各個方案，每個方案展開後是它對每個數據集給出的合約 |
| 相關詞彙 | 連結至該產品成員資料表的詞彙表術語 |
| 相關資料表 | 可透過已批准關係從成員資料表到達、但尚未成為該產品一部分的資料表 |
| 關係 | 該產品成員資料表之間已批准的關係 |
| 血緣 | 欄位血緣圖，顯示成員資料表作為已發佈端點，以及所有上游資料表。需要 `view_governance` 能力 |
| 輸入埠 | 由血緣衍生出的單跳輸入 → 轉換 → 輸出。需要 `view_governance` |
| 數據品質 | 其合約掃描此產品輸出埠的檢查器資料表；每次執行、每項檢查各一行。包含規則模態視窗及PII標籤顯示 |

## 中繼資料匯出 {: #metadata-export }

預設情況下，只有指派至某產品的資料表會發佈至外部目錄。`build_snapshot` 會套用 `data_products_only` 篩選器：該篩選器會保留未指派的資料表不發佈，連同其關係邊、血緣邊及治理標籤一併保留。數據來源及網域則一律發佈，不受此限。

沒有任何已匯出成員的產品不會發佈。空的列表會令人誤以為該產品存在卻毫無內容。

只有具備原生數據產品概念的目錄，才會將其發佈為獨立實體；其餘目錄則會發佈（已篩選的）成員資料表，而不作產品分組：

| 目錄 | 發佈形式 |
| --- | --- |
| Snowflake Horizon | SHARE + organization listing（原生數據產品）；`publish=false` 使其保持DRAFT狀態，`publish=true` 則使其上線。清單的數據字典涵蓋每個成員及其每個欄位；首五個成員會獲精選展示，遮罩欄位在預覽中會被隱藏 |
| BigQuery Analytics Hub | Analytics Hub listing（原生） |
| OpenMetadata | `DataProduct` 實體（原生） |
| DataHub | 原生 `dataProduct` URN實體，具備自身的屬性／擁有權切面 |
| Collibra | 屬於 `Data Product` 社群類型的資產，與成員資料表相關聯 |
| Apache Atlas | 盡力而為的自訂 `provisa_data_product` typedef，因為 Atlas並無原生數據產品類型 |
| Atlan | 盡力而為的自訂 `DataProduct` typedef猜測，因為 Atlan並無此項的文件化穩定類型 |
| OpenLineage | 並非listing。成員資料表會攜帶一個命名該產品的自訂 `provisa_data_product` facet |

## 欄位 {: #fields }

| 欄位 | 必填 | 備註 |
| --- | --- | --- |
| `id` | 是 | 機器可讀的穩定識別碼，例如 `customer_360` |
| `domain_id` | 是 | 擁有網域；成員資格規則依此強制執行 |
| `name` | 是 | 顯示名稱 |
| `owner_role` | 否 | 對此產品負責的角色；與網域數據管家不同。在此指名某個角色，就讓它可以編輯指名它的產品（參見[列規則](security.md#a-rules-rights)） |
| `team_role` | 否 | 擔任此角色者組成日常工作團隊；可解析至個別使用者 |
| `purpose` | 否 | 此產品發佈的內容及原因 |
| `limitations` | 否 | 已知限制、注意事項或例外情況 |
| `usage` | 否 | 如何使用此產品 |
| `version` | 否 | 例如 `1.2.0` |
| `status` | 否 | `draft`、`live`、`deprecated` 或 `retired`；預設為 `draft` |
| `support` | 否 | 自由文字支援指引 |
| `support_contact` | 否 | 電郵或URL；Snowflake Horizon Catalog organization listing manifest要求必填 |
| `publish` | 否 | `true` 表示立即發佈Horizon Catalog listing；新listing預設為DRAFT |
| `custom_properties` | 否 | 標準欄位未涵蓋的任意鍵值中繼資料 |
| `freshness` | 否 | 讀取可以落後於其數據來源的秒數，由產品的每份合約承諾 |
