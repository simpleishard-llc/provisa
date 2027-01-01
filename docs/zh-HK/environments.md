# 環境 {: #environments }

環境是機構受治理模型的一個具名副本。實體上，這個副本是一個獨立的 PostgreSQL 結構描述：真正的結構描述，沒有判別資料行，亦沒有前綴。所以現有的每個儲存庫查詢在環境內毋須改寫就是正確的，漏寫的述詞亦無法令一個環境的資料列被另一個環境讀到。

每個組織一開始都有一個名為 `prod` 的環境。它不能刪除，也不能改名。未指名環境的請求由 `prod` 服務；指名了不存在環境的請求則遭拒。

環境功能提供給採用付費方案的組織。

要為非正式環境填入可安全使用的數據，請參閱[建構測試環境](test-data.md)。

## 環境名稱 {: #environment-names }

名稱必須符合 `[a-z][a-z0-9_]{1,31}`：2 至 32 個小寫字母、數字及底線，以字母開頭。`prod` 以及以 `pg_` 開頭的名稱會被拒絕。某個機構的最大長度取決於該機構自身的 id。PostgreSQL 會悄悄截斷超過 63 位元組的識別碼，這個上限防止的就是環境推導出的最長結構描述名稱被截斷。

## 階段 {: #stages }

每個環境都宣告四個階段之一：production（生產）、preprod（預生產）、test（測試）和 development（開發）。`prod` 起初是 production，新環境起初是 development。任意數量的環境可以共用同一個階段，因此你可以運行多個生產環境，例如每個區域一個。

對於鏡像生產的環境，請使用 preprod。它持有相同的模型，其數據來源通常綁定到生產的鏡像。請在那裏除錯生產事故。

階段是用於報告和顯示的標籤，它從不改變任何人可以做甚麼，那只來自在環境中指派的角色。你會在環境切換器中每個環境名稱旁邊看到階段。用量、查詢健康、原則拒絕和成本報告都可以按它篩選和分組。審計記錄以及目錄和血緣匯出也帶有它，因此下游目錄可以把生產資產與其他資產區分開。

在環境頁面的 Stage 欄中更改階段，或透過 API：

```bash
curl -X PATCH https://provisa.example.com/admin/orgs/acme/environments/eu_prod \
  -H 'Content-Type: application/json' \
  -d '{"stage": "production"}'
```

環境的建立者可以更改其階段，機構管理員也可以。每次更改都會連同被取代的階段記錄在審計記錄中。

## 狀態 {: #status }

環境的狀態說明其模型能否回答查詢：

| 狀態 | 含義 |
| --- | --- |
| `absent` | 環境中沒有任何數據來源，因此沒有東西可繫結。 |
| `inert` | 模型存在，但其數據來源全都未繫結。在你繫結其中一個之前，資料表不會傳回數據。 |
| `ready` | 至少有一個數據來源已繫結。旁邊會顯示未繫結數據來源的數目。 |

環境頁面會顯示每個環境的狀態，環境切換器則會標示處於 `inert` 的環境。`provisa env list` 和 `provisa env show` 會列印狀態。API 會為每個環境傳回 `status`、`source_count` 和 `unbound_source_count`：

```bash
curl https://provisa.example.com/admin/orgs/acme/environments
```

要讓處於 `inert` 的環境變為 `ready`，請繫結其數據來源（請參閱[繫結](#bindings)）。

## 副本帶走什麼 {: #what-a-copy-carries }

機構結構描述中的每個資料表都恰好屬於一個類別。這種分類是白名單式的：後來新增的資料表在有人於此處指定其類別之前不會隨副本遷移，所以遺漏一個資料表會表現為測試變紅。

| 類別 | 表 | 複製時會發生什麼 |
| --- | --- | --- |
| CARRIED | domains, naming_rules, registered_tables, table_columns, relationships, metrics, roles, rls_rules, tags, tag_param_values, tag_assignments, glossary terms, materialized_views, calendars, api_endpoints, tracked_functions, tracked_webhooks, table_meta_links | 整份複製 |
| IDENTITY_ONLY | sources, api_sources, kafka_sources | 身分與治理欄位隨行；連線值留在原處（見「繫結」） |
| SEEDED_AT_CREATION | roles, user_role_assignments | 只在環境首次建立時複製；日後的合併不動它們 |
| PARTIAL | org_settings | 逐索引鍵複製：治理設定隨行，而指名外部目標或逐環境執行階段的索引鍵留在原處 |
| NEVER_SENSITIVE | org_secrets, user_directory | 永不複製 |
| NEVER_RUNTIME | mv_refresh_log, relationship_candidates, admin_audit_log 及其他 | 永不複製 |

`SEEDED_AT_CREATION` 的存在，是因為新環境需要角色與指派，否則它一開張就沒有人能動手。所以角色與指派只在建立時隨行一次，此後各環境保留自己的。日後的合併絕不會把 `prod` 的指派帶進分支，也不會把分支的指派帶進 `prod`。環境中誰持有哪個角色，仍由該環境自己決定。

## 繫結 {: #bindings }

繫結是指明數據來源實際指向何處的那些資料行：`host`、`port`、`database`、`username` 等。它們從不隨副本遷移。尚未繫結的環境會標記為 `unbound`，而不是留空，因為空主機不等於沒有主機，連線建構器會把空主機讀成 `localhost:5432`。

以 Unbound 以外任何方式建立的環境，會按其父環境所寫的原樣複製每個數據來源的連線。
`${secret:...}` 或 `${env:...}` 參照會被複製為同一個參照，從不解析。建立之後，副本便是該環境
自己的資料列，可於數據來源頁面編輯；建構環境的執行階段時，不會經由父環境解析任何內容。
每個數據來源的 `binding` 欄位說明其連線來自何處：`copied`、`own`（於此環境中提供）
或 `unbound`。編輯複製而來的連線會使其成為 `own`。**從父環境重新複製**
（`POST /admin/orgs/{org}/environments/{name}/sources/recopy`）會再次複製父環境的連線。
合併或部署不會攜帶連線，因此它們帶入的數據來源以 `unbound` 狀態到達。

## git 投影 {: #the-git-projection }

對模型的每次寫入都會把結果提交到該環境的 git 分支。部署一棵樹需要明確呼叫。在 git 託管平台上合併的 pull request 不會自行部署。

每個實體對應一個檔案。路徑是實體的 `provisa://` 位址去掉協定及機構部分：`provisa://acme/sales/tables/Order` 變成 `sales/tables/Order.yaml`。數據來源放在 `sources/`，命令放在 `commands/`，指標放在 `metrics/`。依附於父物件的子列（資料行、關係、RLS 規則）寫在父物件的檔案中，不獨立成檔。

命令及其標籤指派能撐過整趟來回。命令上的標籤會被導向該命令自己的檔案（`commands/<name>.yaml`）；不屬於任何檔案的標籤會從投影中消失，並在該樹的下一次部署時被刪除。

任何代理鍵都不會寫進檔案。`registered_tables.id` 是自動遞增整數，所以同一個模型在兩個環境中會得到不同的整數，簡單匯出的結果會與自己產生差異。所有代理鍵都被去掉，對它們的每個參照都寫成目標的路徑。

序列化是決定性的。索引鍵按字母序輸出，子集合按其位址排序，YAML 樣式固定。兩個持有相同模型的環境，產出的樹在位元組層面完全一致。

## 合併 {: #merge }

把一個環境的模型合併到另一個環境時，按識別更新：來源中有的每個物件都會在目標中建立或更新。來源中已不存在的物件，只有在呼叫方明確要求刪除時才會被刪除。一次合併就是一個交易，所以中途失敗時目標保持原樣。

套用之前，請呼叫預覽端點（`GET /admin/orgs/{org_id}/environments/{name}/merge-preview`）或傳入 `dry_run: true`。預覽走的是合併所用的同一條程式碼路徑；它是一個 `GET` 端點，因此把旗標寫錯的 CI 指令碼不會誤把它本想查看的合併給套用下去。

合併會讓目標的繫結、角色與密鑰維持原封不動。開發環境不會因為從 prod 取得較新的模型而失去自己的資料庫連線；prod 也不會因此取得開發環境的授權。

### 報告點名了什麼 {: #what-the-report-names }

合併報告按路徑列出新增、修改、刪除及未變的內容。它亦會列出**衝突**：自上次共用某個提交以來，雙方都修改過的物件。衝突只作報告，由來源方勝出，因為合併到目標本來就是這個意思。Provisa 不提供衝突解決、合併標記或逐物件選擇。衝突清單的價值在於提醒：有兩個人在不知情的情況下改了同一個物件。

如果雙方把某個物件改成了相同的值，那就是一致，不算衝突。如果兩個環境完全沒有共同祖先，報告中的基線為 `None`，空的衝突清單表示根本沒有作比較，而不是沒有衝突。

合併以一個壓縮提交的形式落到目標分支上。提交訊息是必填的，不能為空，因為它是這個壓縮提交所代表的那段工作的唯一說明。來源方的提交保留在原處，之後仍可按 SHA 部署。

## 拉取 {: #pull }

拉取會取來遠端為某環境所持有的內容，並讓它成為模型。它不會直接快轉本機分支；它把取回的樹經由一般的部署路徑套用，因此管束手動部署的那一套驗證與審計，同樣管束拉取。

與合併一樣，pull 會報告它覆寫了甚麼：傳入的樹修改過、而本機環境自兩條線最後一次共用提交以來亦修改過的物件。從未提交的本機變更會令環境處於偏離狀態（見下文「歷史」），pull 會在報告中把它列為一般變更。

當兩條線已經**分叉**，即雙方都有對方沒有的提交時，pull 會被拒絕。拒絕訊息會列出雙方都改動過的物件，令需要決定保留誰的工作的人知道該看哪些物件。

## 歷程 {: #history }

每次部署都會令環境的遊標沿着它自己的提交線向前移動。復原後退一個提交，重做再朝復原開始的位置前進。兩者都不會刪除提交。後退只是增加一個位置，歷史保持不變。

分支的種子是它所由建立的那個環境的頂端，因此復原會停在那個播種點，不會走進母環境的提交裡。

`can_undo` 及 `can_redo` 標記隨環境清單回應一併傳回。當投影中沒有模型儲存庫所指的提交時，兩者都為 `false`，這種狀態是設計所容許的，稱為**偏離**。如果某個節點的儲存庫儲存從未收到某個提交，它仍會列出自己的環境，只有歷史相關的答案會變化。

## 變更生產模型 {: #changing-a-production-model }

請以部署方式變更生產模型：

1. 在開發環境中作出變更，並在那裏測試。
2. 晉升變更。將環境合併到下一個環境，或推送其分支並在你的 git 託管平台上合併 pull request。
3. 部署到生產。合併到 `prod`，或執行 `provisa env deploy`。如果 `prod` [受保護](#protected-environments)，須先由另一人批准請求。
4. 重新啟動每個提供該模型的 Provisa 執行個體。

這是生產環境受支援的做法。重新啟動可確保變更對一切生效：每個程序都以已部署的模型重新開始，不保留在舊模型下建立的任何東西。

```bash
provisa env merge --org acme --from dev --into prod --message "Mask customer email" --dry-run
provisa env merge --org acme --from dev --into prod --message "Mask customer email"
```

請使用適合你安裝方式的命令重新啟動：

| 安裝方式 | 重新啟動 |
| --- | --- |
| [Linux 主機](install-host.md#operate) | `sudo systemctl restart provisa` |
| [Kubernetes](deployment.md#kubernetes-helm) | `kubectl rollout restart deployment/provisa-provisa --namespace provisa` |
| macOS 安裝程式、Windows 安裝程式、Linux AppImage 或 `install.sh` | [`provisa restart`](deployment.md#cli-commands) |
| pip | 沒有重新啟動命令。請按 Ctrl+C，然後再次執行 [`provisa run`](cli.md) |

### 變更執行中伺服器的模型 {: #changing-the-model-of-a-running-server }

你也可以在伺服器執行期間，於管理介面或透過管理 API 變更模型。這是受支援的做法。適用於開發、評估，以及直接就地編輯模型的站點。合併或部署會以同樣的方式到達執行中的伺服器。

每個執行個體的每個 worker 都會在傳播間隔內取得變更，預設為 2 秒。變更到達時已在執行的請求，可能會以其開始時的模型完成。

更改數據來源的連線會等待每個 worker。每個 worker 都停止透過舊地址回應後，才會讀取新地址，這大約需要一秒。當機的 worker 無法告知這一點：在當機後 90 秒內作出的更改會等待剩下的 worker，無論重試多少次；之後的更改則不等待任何 worker。無法連接控制平面的 worker 會在 80 至 90 秒後拒絕聯邦讀取，直到能夠連接為止，因此大約一分鐘的控制平面容錯移轉不會拒絕任何請求。

要確保變更對一切生效，請重新啟動。收窄角色或其列篩選器後，務必重新啟動。收回授予、成員資格、帳戶或權杖無需重新啟動：它[在 5 秒內](security.md#when-a-change-takes-hold)生效。

請在「部署設定」頁面的「並行」之下，以**設定重新載入間隔**設定此間隔。在設定檔中，它是 `server.config_reload_interval`：

```yaml
server:
  config_reload_interval: 2
```

## 授權 {: #authorization }

你在環境中可以做甚麼，只來自在那裏指派給你的角色。角色及其指派存放在每個環境自己的結構描述中，因此在 `dev` 中指派某人為 Developer，不會給他在 `prod` 中任何權限。沒有任何環境會新增、移除或覆寫權利。標準角色在任何地方的含義都相同。

透過指派來塑造 `prod`。不得在生產中寫入數據或更改模型的成員，在那裏持有 Analyst，並在自己的環境中持有 Developer。寫入生產的管線只在 `prod` 中持有 Data writer。在 `prod` 中，成員、角色與權利指派、連線、憑證和業務中繼資料，由持有該權利的人直接更改。模型結構和存取原則通常以合併或部署的方式到達，但權利的持有者也可以在 `prod` 中更改它們。

四項權利管束環境本身。

| 權利 | 誰持有（標準角色） | 它管束什麼 |
| --- | --- | --- |
| `environment_switch` | Viewer，以及建基於它的每個標準角色 | 由 `prod` 以外的環境提供服務 |
| `environment_owned_management` | Developer | 建立環境，以及刪除或更改自己所建環境的階段 |
| `environment_management` | Org admin | 建立、刪除和保護任何環境 |
| `environment_data` | Org admin | 環境的數據選擇，例如其數據模式和數據來源綁定 |

對環境的更改查詢的是你在它所更改的環境中獲指派的角色，無論哪個環境在服務你的請求。部署到 `prod`、在那裏撤銷更改或批准合併到它，需要在 `prod` 中持有 `environment_management`，即使你是從 `dev` 工作。立即生效的合併需要在其目標中持有該權利，或擁有該目標。等待批准的合併在其目標中不需要任何權利。建立環境和儲存庫整合查詢的是你在 `prod` 中的角色。

個人存取權杖只在簽發它的環境中起作用，無論你在別處持有甚麼。部署到 `prod` 需要在 `prod` 中簽發的權杖，建立環境、從遠端擷取以及儲存庫整合的其餘操作亦然。權杖可以提議從它自己的環境合併或合併到它自己的環境，但只能把合併落到它自己的環境。只有來源環境的權杖才能要求退役該來源環境。示範沙盒的權杖在其沙盒的每個環境中都起作用。

如果部署的 `ref` 指名另一個環境的分支，還需要瀏覽該分支的權利：在那裏持有 `environment_management`，或擁有那個環境。

`prod` 不需要任何權利。沒有指定環境的請求都由它來服務，拒絕它就等於拒絕所有請求。

檢查發生在選擇環境的地方，在到達任何路由之前。由於環境是在中介軟體中繫結的，一次檢查就同時涵蓋 HTTP、GraphQL、SQL 和各線路協定。在其所指名環境中不持有任何角色的登入會在那裏被拒絕，因此你可以切換進入的環境，就是你在其中獲指派角色的環境。

### 由哪個環境服務一個工作階段 {: #which-environment-a-session-is-served-by }

HTTP 請求在 `x-provisa-env` 標頭中指名其環境。pgwire、Bolt、Flight SQL、gRPC 和 MCP 不帶這樣的標頭。對於其中任何一個上的工作階段，Provisa 選擇環境的方式與處理不帶該標頭的 HTTP 請求完全相同。

1. Provisa 從個人存取權杖簽發所在的環境服務該權杖。
2. 沒有這樣的權杖時，Provisa 從某成員被固定到的環境服務該成員（沙盒訪客）。
3. 其他所有人獲得 `prod`。

Provisa 為工作階段建立該環境的執行階段，工作階段執行的每條陳述式都讀取該環境的模型。當環境已不存在或已過期時，Provisa 拒絕登入。它從不退回到 `prod`。

### 環境擁有者的權柄 {: #environment-owner-authority }

在你建立的環境內，無論你在那裏被指派甚麼角色，你都持有 Developer 角色的能力，但不含 `usage`。這讓你可以在自己的分支中建構模型。查詢、寫入和完整結果只來自在該環境中指派給你的角色。

這項授予是在授權當下由 `environments.created_by` 推導而來，絕不寫進任何授權表。刪除該環境，在同一個動作中就把它一併移除。

模型檔案以文字形式保存每個實體的數據管家別名。作為擁有者，你可以在那裏讀取它們，即使你無權讀取某個別名所來自的來源欄位。其他地方沒有任何改變：只有當你能讀取某個實體的所有數據來源時，該實體的頁面和你的查詢才會顯示它的別名。

網域成員資格仍然限制擁有者能改動什麼。開分支改變的是成員可以做什麼；它從不改變他們可以對哪些網域去做。

## 受保護的環境 {: #protected-environments }

環境可以設為受保護。合併或部署進受保護的環境時，不會在提出當下就套用；它會被提為一項提案，並且必須由請求者以外的人批准。

一旦機構成員多於一人，`prod` 會自動受保護。只有一個成員的機構無法滿足「申請人以外的另一個人」，所以規則在那裏不適用，否則就永遠無法合併到 `prod`。org_admin 可以把任何環境標記為受保護。

合併請求是一條儲存下來的記錄，不能用確認對話框代替。批准人按定義不是申請人本人，提出請求時亦不在場。一次性的確認框會迫使批准在申請人的工作階段中完成，而這恰恰是規則所禁止的。

請求資料行帶著合併報告，連同請求者的訊息。是否過時是在讀取時推導出來的，絕不儲存，因為在讀取時重新規劃並與儲存的報告比對，是唯一不會出錯的做法。過時的請求必須重新提出。請求者不能批准自己的請求。

請求的生命週期狀態：`requested` → `approved`／`rejected` → `applied`。`stale` 是推導而來的。

從儲存庫 ref 部署亦走同一道門，請求會在提出時鎖定 SHA。如果 ref 在提出及決定之間移動了，批准人看到的是鎖定提交的報告，而不是新提交的報告。

!!! note
    合併請求的 UI 在環境面板的**合併請求**分頁下。**報告**欄以計數顯示會有什麼變動；展開該資料行可看到逐物件的細節。

## `env` CLI 命令 {: #the-env-cli-commands }

`provisa env deploy` 把某個 ref 上的模型傳送到一個環境。部署已套用或是一次試行時，它以 0 結束；環境受保護、部署只是被提出時，它以 2 結束。把待批准當成已發佈部署的管線就錯了，結束代碼正好能區分這兩種情況。

```
provisa env deploy --org acme --env prod --ref main --token <token> --api <url>
```

`provisa env fetch` 把組織的遠端分支帶進本機存放庫。之後部署便可指名 `origin/<branch>`。

```
provisa env fetch --org acme --api <url> --token <token>
```

兩個命令都接受 `--api`（Provisa API URL）與 `--token`（bearer 權杖）。在環境中設定 `PROVISA_API_URL` 與 `PROVISA_API_TOKEN`，即可免去每次呼叫都要傳。

以存放庫為底的工作流程，典型的 CI 管線如下：

```bash
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
provisa env deploy --org acme --env prod --ref "origin/main" \
  --message "release: $GIT_COMMIT_MSG" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

---

## 另見 {: #see-also }

- [部署](deployment.md)——如何架起環境所連接的控制平面
- [命令](commands.md)——出現在每個環境樹中的追蹤函式與 webhook
- [建構測試環境](test-data.md) — 為正式環境做剖析、宣告偽造數據、為非正式環境產生合成數據
- [偽造數據方法](fake-methods.md) — 每一種偽造數據，以及欄位可以宣告的每一種方法
