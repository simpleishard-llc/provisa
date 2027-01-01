# CLI 參考 {: #cli-reference }

`provisa` 指令是透過 pip 安裝的嵌入式層級的唯一入口。它啟動執行環境、管理授權、觸發中繼資料發佈、部署模型、以實例支援的任何語言查詢它，並控制維護橫幅。你不需要 Docker、Node 或任何外部服務。

Provisa 已發佈在 PyPI 上。使用 `embedded` extra 安裝它，該 extra 還會引入離線 DuckDB 擴充套件和內嵌 PostgreSQL 模型儲存庫：

```bash
pip install 'provisa[embedded]'
```

在 Linux 上，還需加入 PyTorch 的 CPU 索引：

```bash
pip install 'provisa[embedded]' \
  --extra-index-url https://download.pytorch.org/whl/cpu
```

使用 uv 或 Poetry 時，像加入其他 PyPI 套件一樣加入 `provisa[embedded]`（`uv add 'provisa[embedded]'`、
`poetry add 'provisa[embedded]'`）。在 Linux 上，從 PyTorch 的 CPU 索引取得 torch。使用 uv 時，還要將
`torch` 加入為直接依賴，因為 uv 只對直接依賴套用來源設定：

```toml
[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true

[tool.uv.sources]
torch = [{ index = "pytorch-cpu", marker = "sys_platform == 'linux'" }]
```

該 extra 帶有預設嵌入模型所用的嵌入程式庫（基於純 CPU 版 PyTorch 的 sentence-transformers），每個安裝程式都是如此。PyPI 上的 Linux 版 PyTorch wheel 是 CUDA 建置，會引入約 2.5 GB Provisa 從不載入的 GPU 程式庫；CPU 索引可避免這一點。PyPI 上的 macOS 及 Windows wheel 本來就是純 CPU 版，所以那裡用普通指令即可。

嵌入程式庫會使安裝增加約 700 MB，其中大部分是 PyTorch。預設模型本身（約 180 MB）在首次使用時從 Hugging Face hub 下載。在防火牆之後，請用 `embedding.hub_endpoint` 設定將該下載指向鏡像；參見 [Runtime Settings](admin.md#runtime-settings)。

**平台要求。** `provisa run` 需要 Python 3.12 以及具有 pgserver wheel 的平台：
linux x86_64、macOS 或 Windows x86_64。Linux aarch64 既沒有 pgserver wheel 也沒有原始碼分發包，
因此內嵌層無法在該平台上執行。在 aarch64 上請使用容器層級。

---

## 共享選項 {: #shared-options }

多個子命令會呼叫 Provisa HTTP API。它們共享三個旗標和兩個環境
變數。

| 旗標 | 預設值 | 環境變數退回 |
| --- | --- | --- |
| `--api <url>` | `http://127.0.0.1:8000` | `PROVISA_API_URL` |
| `--token <token>` | _（無）_ | `PROVISA_API_TOKEN` |
| `--timeout <seconds>` | 300（`maintenance` 為 30） | _（無）_ |

`--api` 是正在運行的 Provisa 實例的基底 URL。在多租用戶模式下，主機名稱指明組織，因此 `https://acme.provisa.org` 會路由到 acme 的租用戶。`--token` 是 Bearer 權杖。它為空時不會傳送 `Authorization` 標頭，這正是沒有身分驗證的部署所預期的。

在你的 CI 環境中設定這兩個變數，就毋須在每次呼叫時重複輸入：

```bash
export PROVISA_API_URL=https://acme.provisa.org
export PROVISA_API_TOKEN=<token>
```

接受這些旗標的子命令：`api`、`query`、`explain`、`metadata export`、每個 `env` 子命令（`list`、`show`、 `create`、`delete`、`bind`、`diff`、`merge`、`deploy`、`revert`、`redo`、`fetch`、`push`、`pull`）、 `maintenance on`、`maintenance off`、`maintenance status`。

---

## start-ui-install.sh --faulthandler {: #start-ui-installsh-faulthandler }

`./start-ui-install.sh --faulthandler` 會以 `PYTHONFAULTHANDLER=1` 運行後端，並在後端程序及其重新載入的子程序中註冊 `SIGUSR1`。後端卡住時，`kill -USR1 <pid>` 會把每個執行緒的堆疊寫入後端記錄（記錄目錄中的 `backend.log`），而程序會繼續運行。啟動時，指令碼會印出後端的 pid 和該指令。重新載入的子程序在啟動時會把自己的 pid 印到記錄中。沒有這個旗標時，一切不變。它可以與其他旗標組合，例如 `--demo --faulthandler`。

---

## provisa run

在單一程序中啟動嵌入式 Provisa 系統：API 伺服器，以及提供介面靜態檔案及代理的伺服器。不涉及 Docker、Node 或外部服務。

```
provisa run [--demo] [--host HOST] [--api-port PORT] [--ui-port PORT]
            [--no-browser] [--reset] [--data-dir DIR]
```

### 旗標 {: #flags }

| 旗標 | 預設值 | 說明 |
| --- | --- | --- |
| `--demo` | 關閉 | 載入內建示範，附帶透過內嵌 SQLite 提供的 pet-store 和 shelter 範例網域 |
| `--host` | `127.0.0.1` | 兩個伺服器的綁定位址 |
| `--api-port` | `8000` | API 伺服器連接埠 |
| `--ui-port` | `3000` | UI 靜態/代理伺服器連接埠 |
| `--no-browser` | 關閉 | UI 就緒時跳過開啟瀏覽器；仍會印出 URL |
| `--reset` | 關閉 | 在啟動前刪除並重建內嵌模型儲存庫；在 Provisa 升級後如果啟動報告結構描述不匹配，請使用此選項 |
| `--data-dir` | `~/.provisa/native` | 儲存內嵌 PostgreSQL 叢集和 DuckDB 擴充快取的目錄 |
| `--mode` | `every` | 程序模式：`every` 處理請求並執行後台工作；`query` 只處理請求；`coordinator` 只執行後台工作。參見[如何擴展](how-to-scale.md) |
| `--region` | _（無）_ | 該節點所服務的平台區域。平台宣告了區域時必填；沒有宣告時會被拒絕。透過 `PROVISA_REGION` 設定 |

### 環境變數 {: #environment-variables }

`provisa run` 在啟動 HTTP 伺服器之前會讀取若干附加變數。
設定它們可覆蓋 `load_profile("native", ...)` 原本會應用的預設值。

| 變數 | 作用 |
| --- | --- |
| `TRINO_HOST` / `TRINO_PORT` | 用客戶提供的 Trino 協調器替換內嵌 DuckDB 引擎 |
| `PROVISA_ENGINE_URL` | 指向外部聯邦引擎的另一種方式 |
| `PROVISA_CONFIG` | 要載入的設定檔；`--demo` 會將其設定為內建示範設定 |
| `PROVISA_DEMO` | 由 `--demo` 設定為 `1`；將工作階段標記為示範執行 |
| `PROVISA_DEMO_DIR` | 示範範例數據目錄的路徑；由 `--demo` 設定 |
| `PROVISA_DUCKDB_EXT_DIR` | 預先準備好的 DuckDB 擴充目錄；首次啟動時由 `python -m provisa.runtime_deps.stage_assets` 填入一次；在原始碼檢出中，不存在表示使用 DuckDB 的每使用者目錄，由 `scripts/stage_duckdb_extensions.py` 填入。執行時不會下載任何內容 |
| `PROVISA_MODE` | 該節點的程序模式：`every`、`query` 或 `coordinator`。由 `--mode` 自動設定；對於繞過 CLI 的容器或虛擬機啟動，請直接設定它 |
| `PROVISA_REGION` | 該節點的平台區域。由 `--region` 自動設定；規則與其相同 |

### 啟動順序 {: #startup-sequence }

1. 平台檢查——如果 Python 不受支援或缺少 pgserver，則以明確的訊息中止。
2. `--reset`（如果請求）——刪除內嵌 PostgreSQL 叢集；它會在下一步重建。
3. 示範設定（如果指定 `--demo`）——設定 `PROVISA_CONFIG` 和 `PROVISA_DEMO_DIR`。
4. 內嵌環境——啟動 PostgreSQL 模型儲存庫，解析其socket URL，並在安裝了
   `provisa-duckdb-ext` 時預先準備離線 DuckDB 擴充。
5. 結構描述漂移檢查——掃描即時模型儲存庫以查找缺失的欄位。如果發現任何缺失，
   會印出 `--reset` 提示並以結束代碼 1 結束。V1 沒有遷移；較新版本中新增的欄位
   需要重設。
6. 兩個伺服器同時啟動。就緒通知器輪詢 `GET /ready`（而不是 `/health`，因為 `/ready` 端點確認儲存已連線且引擎已預熱），並在其傳回 200 時開啟瀏覽器。

### 結束代碼 {: #exit-codes }

| 代碼 | 含義 |
| --- | --- |
| 0 | 正常關閉（Ctrl-C） |
| 1 | 啟動錯誤（平台檢查失敗、示範設定缺失、偵測到結構描述漂移） |

### 範例 {: #example }

```bash
# Start with the demo data
provisa run --demo

# Start on non-default ports, no browser
provisa run --api-port 8080 --ui-port 4000 --no-browser

# Upgrade: reset the model store first, then start
provisa run --reset

# Point at an external Trino cluster instead of the embedded DuckDB engine
TRINO_HOST=trino.internal TRINO_PORT=8080 provisa run

# Run as a query node in a scaled deployment
provisa run --mode query

# Run as a coordinator node
provisa run --mode coordinator

# Query node in a regional deployment
provisa run --mode query --region us-east-1
```

---

## provisa license apply

離線驗證並安裝授權檔案。該檔案是由
provisa.dev 頒發的 `license.json`。

```
provisa license apply <file>
```

| 參數 | 說明 |
| --- | --- |
| `file` | 授權檔案的路徑；會應用 `~` 展開 |

結束代碼 0 表示授權有效且已安裝。結束代碼 1 表示授權被拒絕；
原因會印出到 stderr。

```bash
provisa license apply ~/Downloads/license.json
```

---

## provisa license status

顯示機器 ID、試用狀態、經過天數以及授權有效性。

```
provisa license status
```

沒有旗標。列印五行（機器 ID、首次記錄日期、已過天數、試用狀態及授權狀態），並以 0 結束。

```
Machine ID:   a1b2c3d4e5f6...
First seen:   2026-07-01
Elapsed:      83.0 days
Trial:        active
Licensed:     no (no license installed)
```

---

## provisa metadata export

觸發正在執行的伺服器按需發佈中繼資料。該指令向 `POST /admin/syncing/publish` 傳送請求，也就是 Context Sync 頁面上 **Publish now** 所執行的發佈，發送到方向包含匯出的每個項目，所以兩條路徑傳送的是同一份完整快照。

```
provisa metadata export [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| 旗標 | 預設值 | 說明 |
| --- | --- | --- |
| `--api` | `$PROVISA_API_URL`，其次是 `http://127.0.0.1:8000` | 在多租戶模式下，主機名稱識別組織 |
| `--token` | `$PROVISA_API_TOKEN` | 持有 `org_settings` 的身份的 Bearer 權杖；在未啟用身分驗證的部署中可省略 |
| `--timeout` | `300` | 放棄 HTTP 呼叫前等待的秒數 |

| 結束代碼 | 含義 |
| --- | --- |
| 0 | 每項資產都已發佈 |
| 1 | 部分發佈或連線失敗；逐項資產的錯誤會印出到 stderr |

```bash
provisa metadata export \
  --api  https://acme.provisa.org \
  --token "$PROVISA_API_TOKEN"

# Cron example — daily at 06:00
# 0 6 * * *  provisa metadata export --api https://acme.provisa.org >> /var/log/provisa-export.log 2>&1
```

完整的設定參考見 [中繼資料匯出](metadata-export.md#from-the-command-line)，涵蓋提供者、憑證、`reconcile_cron` 以及快照內容。

---

## provisa api {: #provisa-api }

呼叫正在運行的實例上的任何端點。一個通用指令涵蓋 API 提供的每條路由，無需為每項功能寫程式碼。伺服器的檢查與對任何其他呼叫者一樣適用。

```
provisa api METHOD PATH [--data BODY] [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| 參數／旗標 | 說明 |
| --- | --- |
| `METHOD` | `GET`、`POST`、`PUT`、`PATCH`、`DELETE` 之一 |
| `PATH` | 實例上的路徑，包括任何查詢字串；實例的基礎 URL 會加在前面 |
| `--data` | JSON 請求本文。直接傳入文字，傳入 `@file` 以讀取檔案，或傳入 `@-` 以讀取 stdin |
| `--api` | 參見[共享選項](#shared-options) |
| `--token` | Bearer 權杖；預設為 `$PROVISA_API_TOKEN` |
| `--timeout` | 預設 30 秒 |

標準輸出是逐位元組的回應本文，被拒絕和成功時皆然，因此可以讀到拒絕的錯誤代碼。除非是錯誤，否則不會回顯 HTTP 狀態；錯誤時會把 `HTTP <status>` 印到標準錯誤。

| 結束代碼 | 含義 |
| --- | --- |
| 0 | 實例以成功狀態回應 |
| 1 | 實例以錯誤狀態回應，或無法連到 |
| 2 | 用法錯誤；沒有進行任何呼叫 |

```bash
# Read the acting org's settings
provisa api GET /admin/settings \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# Apply a config update from a file
provisa api PUT /admin/config \
  --data @./config/provisa.yaml \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# Trigger a metadata publish and pipe the JSON response through jq
provisa api POST /admin/syncing/publish \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN" | jq .
```

---

## provisa query {: #provisa-query }

把任何語言的陳述式送到正在運行的實例並讀取答案。它經由用戶端所用的同一個端點（透過 HTTP 或 pgwire 的 SQL、GraphQL、透過 Bolt 的 Cypher、SPARQL、Arrow Flight、gRPC、REST 或 MCP），所以角色的權利、資料列規則、遮罩和拒絕都由伺服器決定。

沒有互動模式。SQL 請透過 pgwire 使用 psql，Cypher 請透過 Bolt 使用 cypher-shell。

```
provisa query LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
              --role ROLE [--org ORG] [--expect-refused CODE]
              [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

| 參數／旗標 | 說明 |
| --- | --- |
| `LANGUAGE` | `sql`、`graphql`、`cypher`、`sparql`、`grpc`、`rest`、`mcp` 之一 |
| `STATEMENT` | 陳述式文字（`sql`、`graphql`、`cypher`、`sparql`）、gRPC 類型名稱（`grpc`）、路徑和查詢字串（`rest`），或工具名稱（`mcp`）。傳入 `-` 以從 stdin 讀取 |
| `--file` | 改為從這個檔案讀取陳述式 |
| `--arguments` | 一個 JSON 物件：GraphQL 變數、Cypher 參數、gRPC 請求本文，或 MCP 工具引數 |
| `--role` | 必填。陳述式所用的角色；設定 `X-Provisa-Role` |
| `--org` | 組織；設定 `X-Org-Provisa` |
| `--expect-refused CODE` | 只有當陳述式以這個確切的錯誤代碼被拒絕時，才以 0 結束 |
| `--api` | 參見[共享選項](#shared-options) |
| `--token` | Bearer 權杖；預設為 `$PROVISA_API_TOKEN` |
| `--mcp-url` | MCP 端點；預設為 `$PROVISA_MCP_URL` |
| `--timeout` | 預設 300 秒 |

標準輸出是一份 JSON 文件，鍵已排序。標準錯誤帶有狀態行（`refused: <code>: <detail>` 或 `failed: <code>: <detail>`）。

| 結束代碼 | 含義 |
| --- | --- |
| 0 | 已回應，或以 `--expect-refused` 指名的代碼被拒絕 |
| 1 | 被拒絕：實例拒絕了該陳述式（HTTP 4xx） |
| 2 | 用法錯誤 |
| 3 | 未滿足 `--expect-refused`：陳述式已被回應，或以另一個代碼被拒絕 |
| 4 | 失敗：無法連到實例，或實例回應 5xx |

`--expect-refused` 請一律傳入完整的錯誤代碼。有拼寫錯誤的陳述式同樣會被拒絕，而不帶代碼的斷言會因此通過。

```bash
# Run a SQL query as the analyst role
provisa query sql "SELECT id, name FROM customers LIMIT 5" \
  --role analyst --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# GraphQL query with variables
provisa query graphql 'query GetOrders($limit: Int) { orders(limit: {value: $limit}) { id } }' \
  --arguments '{"limit": 10}' \
  --role analyst

# Cypher query from a file
provisa query cypher --file queries/find_account.cypher \
  --arguments '{"id": "acct_42"}' \
  --role analyst

# Assert that a restricted role is refused on a column it cannot see
provisa query sql "SELECT ssn FROM customers LIMIT 1" \
  --role viewer \
  --expect-refused governance.column_not_visible

# MCP tool call
provisa query mcp list_tables \
  --role analyst --mcp-url "$PROVISA_MCP_URL"
```

---

## provisa explain {: #provisa-explain }

顯示任何語言的陳述式所產生的 SQL。`query` 的所有旗標都適用；伺服器執行每個編譯和治理步驟，然後傳回計劃而不是執行它。

```
provisa explain LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
                --role ROLE [--org ORG]
                [--analyze] [--expect-refused CODE]
                [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

`--analyze` 旗標會執行陳述式，並在計劃之外報告真實的計時。沒有它時，不會執行任何內容。

標準輸出是一份 JSON 文件，包含：

| 鍵 | 內容 |
| --- | --- |
| `semantic` | 編譯器剖析後的陳述式，檢視已展開 |
| `governed` | 套用治理規則之後的陳述式 |
| `optimized` | 最佳化器處理之後的陳述式，連同被觸發的規則 |
| `route` | 由哪個引擎執行，以及原因 |
| `native` | 以目標引擎 SQL 方言寫成的陳述式 |
| `engine_plan` | 引擎自己的查詢計劃（如有） |
| `timings` | 真實的執行計時（僅限 `--analyze`） |

角色不得執行的陳述式，會印出拒絕訊息並以 1 結束。

結束代碼與 `provisa query` 相同。

```bash
# See the SQL an analyst's GraphQL query becomes
provisa explain graphql \
  'query { orders { id customer { name } } }' \
  --role analyst

# Check what SQL a Cypher path produces, then run it and time it
provisa explain cypher \
  "MATCH (c:Customer)-[:PLACED]->(o:Order) RETURN c.name, count(o)" \
  --role analyst --analyze
```

---

## provisa env

針對正在執行的 Provisa 執行環境生命週期。每個子命令都是介面所發起的同一個管理 API
呼叫；CLI 不做任何決定。副本攜帶內容的清單、合併與移除規則、綁定、保護以及呼叫方的權利
都屬於伺服器，因此無論以何種方式呼叫該操作，它們都同樣適用。

```
provisa env {list,show,create,delete,bind,diff,merge,deploy,revert,redo,fetch,push,pull} --org ORG ...
```

### 每個子命令都接受的旗標 {: #flags-every-subcommand-takes }

| 旗標 | 必填 | 說明 |
| --- | --- | --- |
| `--org` | 是 | 環境所屬的組織 |
| `--json` | 否 | 以 JSON 印出 API 回應，供指令碼使用 |
| `--api` | 否 | 參見[共享選項](#shared-options) |
| `--token` | 否 | 獲准執行該操作的身份的 Bearer 權杖 |
| `--timeout` | 否 | 秒；預設 300 |

作用於單一環境的子命令還接受 `--env ENV`（必填）。`list`、`diff`、
`merge` 和 `fetch` 不接受；`diff` 和 `merge` 用 `--from` 和 `--into` 指定它們的環境。

### 結束代碼 {: #exit-codes_1 }

| 代碼 | 含義 |
| --- | --- |
| 0 | 完成，或未應用任何內容的試執行 |
| 1 | 被拒絕。拒絕規則的代碼以 `refused (<code>): <detail>` 印出到 stderr；使用 `--json` 時為 stdout 上的 `{"refused": {...}}` |
| 2 | 已提議，未應用：目標環境受保護，變更正在等待批准 |

結束代碼 2 是有意為之。把等待中的批准當作已發出的部署的管線
會出錯。

### provisa env list

列出組織的各個環境，以及每個環境的狀態和所在的建構。狀態為 `absent`、`present, inert`（模型已存在，但沒有繫結任何數據來源）或 `ready`，後者附有已繫結的數據來源數量。除共用旗標外沒有其他旗標。

```
provisa env list --org ORG [--json]
```

### provisa env show

顯示一個環境、它的狀態及其目前建構。如果 環境不存在，以 1 和 `environments.unknown` 結束。

```
provisa env show --org ORG --env ENV [--json]
```

### provisa env create

建立一個持有另一個環境模型的環境，其數據在建立時選定。由 API
決定呼叫方可以做出哪些選擇。

```
provisa env create --org ORG --env NAME --data-mode MODE
                   [--from SOURCE] [--mutation-handling HANDLING] [--expires-at ISO8601]
```

| 旗標 | 必填 | 說明 |
| --- | --- | --- |
| `--env` | 是 | 新環境的名稱 |
| `--from` | 否 | 作為起點的環境；預設 `prod` |
| `--data-mode` | 是 | `inherit`、`unbound`、`test_fake` 或 `test_synthetic`：按原樣複製 `--from` 環境中的連線、在綁定自己的連線之前沒有連線，或測試數據 |
| `--mutation-handling` | 否 | `refused`、`reversible` 或 `direct`；預設 `refused` |
| `--expires-at` | 否 | ISO-8601 時刻，此後環境被移除 |

```bash
provisa env create --org acme --env feature-x --from prod --data-mode test_fake
```

### provisa env delete

停用一個環境。只有點名時才刪除其分支。

```
provisa env delete --org ORG --env ENV [--delete-branch] [--delete-remote-branch]
```

| 旗標 | 說明 |
| --- | --- |
| `--delete-branch` | 同時刪除其分支 |
| `--delete-remote-branch` | 同時刪除其在遠端儲存庫上的分支 |

### provisa env bind

設定環境的某個數據來源連線到哪裡。繫結立即生效，該身分需要 `environment_data` 能力。

```
provisa env bind --org ORG --env ENV --source SOURCE --binding {own,copied,unbound}
                 [--host HOST] [--port PORT] [--database DATABASE] [--username USERNAME]
                 [--path PATH] [--password-env VAR]
```

| 旗標 | 必需 | 備註 |
| --- | --- | --- |
| `--env` | 是 | 要繫結其數據來源的環境。`prod` 會被拒絕，代碼為 `environments.prod_immutable` |
| `--source` | 是 | 要繫結的數據來源的 id |
| `--binding` | 是 | `own` 給環境自己的連線，`copied` 再次複製父環境的連線，`unbound` 讓該數據來源沒有連線 |
| `--host` | 否 | 環境自己的連線的主機 |
| `--port` | 否 | 環境自己的連線的連接埠，為整數 |
| `--database` | 否 | 環境自己的連線的資料庫 |
| `--username` | 否 | 環境自己的連線的使用者 |
| `--path` | 否 | 環境自己的連線的檔案路徑，用於檔案數據來源 |
| `--password-env VAR` | 否 | 保存密碼的環境變數的名稱 |

連線旗標和 `--password-env` 與 `--binding own` 一起使用。請給出完整的連線：不會從該數據來源原有的連線中取用任何內容，因此省略的旗標會儲存為空。如果連線欠缺該數據來源類型所需的內容，會以 `environments.data_refused` 被拒絕並指明欠缺甚麼，數據來源則保留原有的繫結。例如，PostgreSQL 數據來源需要 `--host`、`--port` 和 `--database`。有些類型需要這裡沒有旗標的設定，例如 Databricks 倉庫的 HTTP 路徑或 REST API 的註冊。請在環境的 Sources 頁面編輯這些數據來源。

在 `copied` 或 `unbound` 時傳送連線旗標或 `--password-env`，會以 `environments.data_refused` 被拒絕。由於 `copied` 會顯示父環境的真實行，該身分還必須獲准在那裡讀取它們。

沒有 `--password` 旗標，因為主機上的任何行程都可以讀取命令的引數。請把密碼放入環境變數，並傳入該變數的名稱。如果該變數未設定或為空，命令會在呼叫 API 之前以 1 結束。每次 `own` 繫結都會取代已儲存的密碼，因此每當連線需要密碼時都要傳入 `--password-env`；不傳入時，儲存的密碼為空。

| 結束代碼 | 含義 |
| --- | --- |
| 0 | 已繫結 |
| 1 | 被 API 拒絕，或 `--password-env` 所指的變數未設定或為空 |
| 2 | 用法錯誤，例如欠缺旗標或未知的 `--binding`；沒有進行呼叫 |

```bash
# STAGING_DB_PASSWORD is set by the CI secret store
provisa env bind --org acme --env staging --source orders --binding own \
  --host db.staging.internal --port 5432 --database orders --username app \
  --password-env STAGING_DB_PASSWORD

# Copy the parent's connection again
provisa env bind --org acme --env staging --source orders --binding copied
```

### provisa env diff

報告將一個環境合併到另一個環境會做什麼。它是 `merge-preview` 的 GET，因此
它不能寫入；把它交給不應更改任何內容的執行器。

```
provisa env diff --org ORG --from SOURCE --into TARGET [--removals] [--select PATH ...]
```

| 旗標 | 必填 | 說明 |
| --- | --- | --- |
| `--from` | 是 | 合併來源環境 |
| `--into` | 是 | 合併目標環境 |
| `--removals` | 否 | 同時從目標中移除來源已不再持有的內容 |
| `--select PATH` | 否 | 將合併限制為該物件，按其在模型中的路徑（`metrics/revenue.yaml`）；重複以添加其他物件。它所需而目標缺少的內容隨之帶入並列出 |

### provisa env merge

按身份將一個環境合併到另一個環境。

```
provisa env merge --org ORG --from SOURCE --into TARGET
                  [--removals] [--select PATH ...] [--dry-run] [--message MSG]
                  [--retire-source] [--retire-remote]
```

| 旗標 | 必填 | 說明 |
| --- | --- | --- |
| `--from` | 是 | 合併來源環境 |
| `--into` | 是 | 合併目標環境 |
| `--removals` | 否 | 同時從目標中移除來源已不再持有的內容 |
| `--select PATH` | 否 | 將合併限制為該物件，按其在模型中的路徑（`metrics/revenue.yaml`）；重複以添加其他物件。它所需而目標缺少的內容隨之帶入並列出 |
| `--dry-run` | 否 | 印出合併報告，不應用任何內容 |
| `--message` | 否 | 合併做了什麼；應用時必填 |
| `--retire-source` | 否 | 當來源的工作已進入目標時移除來源 |
| `--retire-remote` | 否 | 配合 `--retire-source`，同時刪除來源在遠端儲存庫上的分支 |

### provisa env deploy

將某個 git 引用處的模型部署到環境中，使該樹成為環境的目前模型
。這是部署管線執行的命令；部署始終是
針對指定控制平面、帶身份的呼叫。

```
provisa env deploy --org ORG --env ENV --ref REF [--dry-run] [--message MSG]
```

| 旗標 | 必填 | 說明 |
| --- | --- | --- |
| `--env` | 是 | 將持有所部署模型的環境 |
| `--ref` | 是 | 組織儲存庫中的分支或提交 |
| `--dry-run` | 否 | 報告部署會做什麼；不應用任何內容 |
| `--message` | 否 | 目標受保護時隨批准請求攜帶的說明 |

載入到已有環境中時絕不應用角色。沒有 `--seed`：API 以
`environments.seed_only_at_creation` 拒絕 seed。

```bash
# Fetch remote branches, then deploy
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

provisa env deploy \
  --org acme --env prod --ref "origin/main" \
  --message "release: $GIT_COMMIT_MSG" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

### provisa env revert

將環境退回到之前的建構。不帶 `--to` 時，它在環境自己的歷史中
後退一個提交。帶 `--to` 時，它就是對該建構的普通部署。

```
provisa env revert --org ORG --env ENV [--to BUILD] [--message MSG]
```

| 旗標 | 必填 | 說明 |
| --- | --- | --- |
| `--env` | 是 | 要退回的環境 |
| `--to` | 否 | 要部署的建構；預設為目前建構之前的那個 |
| `--message` | 否 | 隨批准請求攜帶的說明 |

### provisa env redo

再次前進到退回所離開的建構。

```
provisa env redo --org ORG --env ENV
```

### provisa env fetch

將組織的遠端分支拉取到其 Provisa 儲存庫中。當你想指定 `origin/<branch>` 時，
在部署之前執行它。Provisa 從不按計時器執行它。

```
provisa env fetch --org ORG
```

每拉取一個分支印出一行，`origin/<name>  <sha12>`。

```bash
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# origin/main  a1b2c3d4e5f6
# origin/dev   9f8e7d6c5b4a
```

### provisa env push

將環境的分支發送到組織的遠端儲存庫。沒有可發送的內容時
印出 `nothing to send`。

```
provisa env push --org ORG --env ENV
```

### provisa env pull

應用遠端儲存庫為某個環境持有的內容。沒有可應用的內容時印出
`<env> already holds what the remote does`。結束代碼 2 的含義與
deploy 相同。

```
provisa env pull --org ORG --env ENV
```

關於環境類別、保護規則、合併報告以及
批准生命週期的完整說明，請參閱[環境](environments.md#the-env-cli-commands)。

---

## provisa maintenance on

在部署上升起計劃維護橫幅。在會令資料平面停機的計劃工作之前執行它。切換 `var.engine_cluster_mode` 就是一例，因為它會取代引擎叢集及其上的每個分片。

```
provisa maintenance on [--message MSG] [--ends-at ISO8601]
                       [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| 旗標 | 說明 |
| --- | --- |
| `--message` | 覆蓋部署環境的標準措辭；預設使用伺服器的標準資訊 |
| `--ends-at` | 預計工作結束的 ISO-8601 時間點，例如 `2026-08-14T22:30:00Z`；預設無預估值 |
| `--api` | 參見[共享選項](#shared-options) |
| `--token` | 持有 `platform_settings` 的身份的 Bearer 權杖 |
| `--timeout` | 預設 30 秒 |

印出結果橫幅狀態並以結束代碼 0 結束。在 HTTP 或連線失敗時擲回 `SystemExit`。

```bash
provisa maintenance on \
  --message "Engine cluster rolling upgrade" \
  --ends-at "2026-09-22T03:00:00Z" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

---

## provisa maintenance off

在工作完成後清除維護橫幅。

```
provisa maintenance off [--api URL] [--token TOKEN] [--timeout SECONDS]
```

印出結果橫幅狀態（active: false）並以結束代碼 0 結束。

```bash
provisa maintenance off --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# Maintenance notice: OFF
```

---

## provisa maintenance status

在不改變維護橫幅的情況下顯示其目前狀態。

```
provisa maintenance status [--api URL] [--token TOKEN] [--timeout SECONDS]
```

印出橫幅狀態並以結束代碼 0 結束。

```
Maintenance notice: ON
  Message:  Engine cluster rolling upgrade
  Since:    2026-09-22T01:15:00Z
  Ends at:  2026-09-22T03:00:00Z
```

---

## 快速參考 {: #quick-reference }

| 命令 | 作用 |
|---|---|
| `provisa run` | 啟動內嵌 API + UI |
| `provisa run --demo` | 使用 pet-store / shelter 範例數據啟動 |
| `provisa run --reset` | 在啟動前重建模型儲存庫 |
| `provisa run --mode query` | 以僅處理查詢的節點啟動（擴展部署） |
| `provisa run --mode coordinator` | 以僅執行後台工作的節點啟動（擴展部署） |
| `provisa run --mode query --region REGION` | 在指定區域中以查詢節點啟動 |
| `provisa license apply <file>` | 離線安裝授權檔案 |
| `provisa license status` | 顯示機器 ID 及試用/授權狀態 |
| `provisa metadata export` | 按需發佈中繼資料快照 |
| `provisa api METHOD PATH` | 呼叫正在運行的實例上的任何端點 |
| `provisa query LANG STATEMENT --role ROLE` | 像用戶端那樣執行陳述式 |
| `provisa explain LANG STATEMENT --role ROLE` | 顯示陳述式所產生的 SQL |
| `provisa explain LANG STATEMENT --role ROLE --analyze` | 顯示計劃並計時 |
| `provisa env list --org ORG` | 列出組織的環境及其建構 |
| `provisa env show --org ORG --env ENV` | 顯示一個環境 |
| `provisa env create --org ORG --env ENV --data-mode MODE` | 從另一個環境建立環境 |
| `provisa env delete --org ORG --env ENV` | 停用一個環境 |
| `provisa env bind --org ORG --env ENV --source SOURCE --binding BINDING` | 繫結環境的某個數據來源 |
| `provisa env diff --org ORG --from A --into B` | 預覽合併（唯讀） |
| `provisa env merge --org ORG --from A --into B` | 將一個環境合併到另一個環境 |
| `provisa env deploy --org ORG --env ENV --ref REF` | 將引用部署到環境中 |
| `provisa env revert --org ORG --env ENV [--to BUILD]` | 後退一個提交，或部署某個建構 |
| `provisa env redo --org ORG --env ENV` | 再次前進 |
| `provisa env fetch --org ORG` | 將遠端分支拉取到 Provisa 儲存庫 |
| `provisa env push --org ORG --env ENV` | 將環境的分支發送到遠端儲存庫 |
| `provisa env pull --org ORG --env ENV` | 應用遠端儲存庫持有的內容 |
| `provisa maintenance on` | 升起維護橫幅 |
| `provisa maintenance off` | 清除維護橫幅 |
| `provisa maintenance status` | 顯示目前橫幅狀態 |

## 另請參閱 {: #see-also }

- [環境](environments.md) —— 環境模型、受保護環境、部署審批生命週期
- [中繼資料匯出](metadata-export.md) —— 目錄提供者、設定，以及快照包含的內容
- [部署](deployment.md) —— 容器層級和雲端部署
- [如何擴展](how-to-scale.md) —— 程序模式、查詢節點、協調器和區域
