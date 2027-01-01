# 如何擴展 Provisa {: #how-to-scale-provisa }

Provisa 設定是對企業全部數據資產的一份統一宣告，所有 Provisa 執行個體都依據它協調工作。每個程序都從同一個控制平面讀取同一個模型。

要在生產環境中變更模型，請[部署變更並重新啟動](environments.md#changing-a-production-model)每個節點，包括協調器。在節點執行期間所作的變更[會在傳播間隔內到達每個節點](environments.md#changing-the-model-of-a-running-server)。

---

## 程序模式 {: #process-modes }

每個 Provisa 程序都以三種模式之一啟動。模式在啟動時設定，在程序的整個生命週期內不變。

### `every`（預設） {: #every-the-default }

`every` 模式的程序處理數據請求、執行後台工作並提供管理介面。單節點部署執行一個 `every` 程序。

```bash
provisa run
# same as:
provisa run --mode every
```

### `query` {: #query }

`query` 程序處理數據請求並提供管理介面。它不執行後台工作。

```bash
provisa run --mode query
```

### `coordinator` {: #coordinator }

`coordinator` 程序執行後台工作並提供管理介面。到達 `/data` 或經由 Arrow Flight 到達的數據請求，會在進入路由之前以 HTTP 503 拒絕；拒絕訊息會指明所用的傳輸方式，並告知呼叫方改用 `query` 或 `every` 節點。

```bash
provisa run --mode coordinator
```

---

## 擴展後的拓撲 {: #scaled-topology }

由一個 `every` 程序開始。查詢負載增長後，再拆分角色。

```
  clients ───► load balancer ─────► query node
                               ├──► query node
                               └──► query node (or direct)

  background work ────────────────► coordinator node
```

**協調器節點。** 協調器執行管理介面、排程器和所有後台工作。請先縱向擴展它。更多的 CPU 和記憶體能讓它承擔更多並行後台作業，之後才有必要增加第二個節點。

後台工作按作業逐個領取。複本建構使用控制平面上的工作階段級諮詢鎖（advisory lock），每個區域的每個複本同時只有一次建構，並受引擎和主機的槽位上限約束。檢視重新整理透過原子的條件 UPDATE 為每個檢視取得一份租約。這兩種機制都不需要全域領導者，因此新增的協調器節點無需額外設定即可並行領取不同的作業。當後台負載超出一個協調器的能力時，請增加更多協調器。

**查詢節點。** 查詢節點受 CPU 限制。每個節點對請求施加管治並進行路由，然後編譯請求，並在引擎以串流傳回結果時分批編碼結果列。對於大型結果集，編碼會把成本轉移到網絡上。由於結果始終以串流傳送，每個請求佔用的記憶體保持有界。請透過增加數量來擴展查詢節點。

**Redis。** 一個區域的所有節點共用一個 Redis。每個經 HTTP 傳送的 GraphQL 清單在送往用戶端的途中都會經過它，已快取的回應會保留在其中直到 TTL 到期。請按你希望快取的最大回應以及同時傳送的回應來決定它的記憶體大小。請透過換用更大的節點來縱向擴展它。計算方法請參閱[為大型 GraphQL 回應設定 Redis 大小](configuration.md#size-redis-for-large-graphql-answers)。

---

## 忙碌的 worker 程序 {: #a-busy-worker-process }

一個節點可以在相同的連接埠上執行多個 worker 程序。監管程序大約每秒兩次詢問每個 worker 是否有回應。未及時回應的 worker 會被終止並替換，該 worker 持有的所有連線都會遺失。

Provisa 自帶的啟動方式等待 120 秒：`docker-compose.app.yml` 的容器，以及設定了 `PROVISA_WORKERS` 的 `start-ui-install.sh`。uvicorn 預設的 5 秒太短，因為當某個耗時較長的步驟佔用 Python 直譯器時，worker 無法回應。記憶體中有一個包含 3,000,000 個關係的圖投影時，一次垃圾回收用了 5.2 秒。

如果您自行使用 `--workers` 啟動 uvicorn，請為它設定相同的上限：

```bash
uvicorn main:app --workers 8 --timeout-worker-healthcheck 120
```

卡住的 worker 仍會在 120 秒後被替換。在此之前，它的用戶端會等待，監管程序亦不會檢查其他 worker。

---

## 到數據來源的連線 {: #connections-to-a-source }

每個 worker 程序為每個數據來源維護自己的連線集區。一個集區最多開啟 `pool_max` 個連線，預設為 10 個。當所有連線都被佔用時，下一個請求會等待空閒的連線。

因此，一個數據來源最多可能收到「worker 程序數 × `pool_max`」個連線，按所有處理數據請求的節點合計。PostgreSQL 預設接受 100 個連線，並為超級用戶保留其中 3 個。在預設的集區大小下，九個 worker 程序（90 個連線）在該上限之內，十個則超出。

這個計數只針對一個數據來源。同一數據庫伺服器上的兩個數據來源各有自己的集區，聯邦引擎本身的連線以及該伺服器的所有其他用戶端亦都計入同一上限。

如果 worker 更多，請採取以下其中一項做法：

- **調低數據來源的 `pool_max`。** 用你可以分給 Provisa 的連線數除以 worker 程序數。若有 16 個 worker 和 80 個可用連線，請設定 `pool_max: 5`。較多的 worker 配較小的集區，能讓數據庫與較少的 worker 配較大的集區時同樣繁忙。
- **調高 PostgreSQL 伺服器上的 `max_connections`。** 這需要重新啟動伺服器，而且每個連線都會佔用伺服器的記憶體。
- **在數據來源前面放置 PgBouncer。** 設定 `use_pgbouncer: true` 和 `pgbouncer_port`。此後 Provisa 的集區會連線到 PgBouncer，由它在這些集區之間共用數量較少的伺服器連線。

```yaml
sources:
  - id: sales-pg
    type: postgresql
    host: postgres
    port: 5432
    pool_max: 5   # 16 workers x 5 = 80 connections
```

你在數據來源上設定的大小會保持你所設定的值。

---

## 用戶端定址 {: #client-addressing }

最簡單的設定是把查詢節點放在負載平衡器之後，使用一個位址。所有用戶端都使用它。

擁有自己位址的節點或節點集區可以與共用集區並存。給它一個 DNS 名稱，並讓特定用戶端直接指向它。亦可以設定多個集區，每個集區有自己的位址。增加集區可以帶來更大的容量和更靈活的定址。工作負載的分隔由區域負責，詳見下一節。

協調器在自己的位址上回應 HTTP。請把管理介面的流量指向那裡，使其不佔用查詢集區。

---

## 工作負載分隔：區域 {: #workload-separation-regions }

區域是一個 Provisa 執行個體，擁有專用引擎和自己的位址，並與所有其他區域共用同一個模型和控制平面。

宣告一個 `provisioning` 區域，以隔離複本建構和檢視重新整理。給它一個大型引擎和自己的位址。佈建工作在該區域中作為協調器的後台工作執行；該區域中的其他節點各自獨立領取建構和重新整理。

```yaml
platform:
  regions:
    - id: main
      address: provisa.example.com
    - id: provisioning
      address: provisioning.provisa.example.com
```

```bash
# main region: query nodes for user-facing requests
provisa run --mode query --region main

# provisioning region: coordinator nodes for replica builds and view refreshes
provisa run --mode coordinator --region provisioning
```

組織的設定會選擇其區域，並為每個區域分配一套儲存設定：引擎、複本儲存、快取、狀態儲存和請求記錄。一張資料表可以固定到某個區域；未固定到任何區域的資料表可以在每個區域中複製。

在用戶看來，`provisioning.provisa.example.com` 只是一個位址。部署時可以按團隊的用語為它命名，例如 `refresh.internal` 或 `etl.provisa.example.com`。

當引擎是 Trino 時，引擎內部的隔離使用 Trino 按組織劃分的資源群組。設定請參閱[部署](deployment.md#kubernetes-helm)。

---

## 規模設定摘要 {: #sizing-summary }

| 節點類型 | 擴展方式 | 大小依據 |
|---|---|---|
| 查詢節點 | 數量 | CPU（大型結果時為網絡） |
| 聯邦引擎 | — | 記憶體 |
| 來源數據庫 | 每個數據來源的 `pool_max` | worker 程序數 × `pool_max`，低於伺服器的連線上限 |
| Redis | 更大的節點 | 記憶體（已快取的 GraphQL 回應加上正在傳送的回應） |
| 協調器節點 | 數量（作業逐個領取） | 後台作業量 |
