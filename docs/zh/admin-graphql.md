# 管理 GraphQL API 参考 {: #admin-graphql-api-reference }

管理 GraphQL API 是 Provisa 的配置平面。管理 Web 应用的每个管理操作都调用它，从创建数据源到设置行规则。把请求发送到 `POST /admin/graphql`。

这与 `/data/graphql` 处的数据平面 API 不同。数据平面为注册域上的最终用户查询提供服务，并由 `/data/sdl` 处的 SDL 描述。管理 API 则配置该架构的样子以及谁可以看到什么。

---

## UI 如何与该 API 通信 {: #how-the-ui-talks-to-this-api }

管理 Web 应用使用 Apollo Client，指向 `${API_BASE}/admin/graphql`。

每个请求都携带一个 Bearer 令牌（每次调用时从身份验证提供程序重新获取）、在多租户情况下携带一个 `X-Org-Id` 头，以及在为分支环境提供服务时携带一个 `X-Env` 头。

每个变更都作为一次提交记录在当前环境的分支上。

---

## 授权 {: #authorization }

**开发模式。** 未配置身份验证时，每个请求都以匿名主体的身份到达，能力检查会被跳过，因此本地安装无需设置身份验证即可工作。

**能力。** 带有身份验证的部署会强制执行命名能力。下面的每个字段都指明它所需的权限。在没有所需能力的情况下调用变更会引发 `PermissionError`。平台管理员角色可绕过所有能力检查。

**域。** 若干变更还会检查对象所属的域。范围限定为 `sales` 域的调用方，不能把表注册到 `finance` 中、为其排队一条 RLS 规则，或创建源表位于其不持有的域中的关系。视图的 SQL 读取的每张表也必须在调用方的域之内。否则，自由编写的 SQL 会让成员得到其范围之外的数据。

**角色继承。** 父角色的能力会被子角色继承。`createRole` 和 `deleteRole` 会拒绝形成循环，并阻止删除有继承者的角色。

---

## 通用返回类型 {: #common-return-type }

大多数变更返回 `MutationResult`。

```graphql
type MutationResult {
  success: Boolean!
  message: String!
  code: String          # stable i18n key, e.g. "schema.source_created"
  params: JSON          # key/value pairs for client-side localization
}
```

当变更失败时，`success` 为 `false`，`message` 携带英文原因。`code` 是一个稳定标识符，UI 使用它来渲染本地化消息。

---

## 查询 {: #queries }

### 数据源 {: #sources }

#### `sources → [SourceType!]!`

所有已注册的数据源。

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

`passwordRef` 是指向组织保管库的 `${secret:NAME}` 引用。凭据本身从不返回。

#### `source(id: String!) → SourceType`

按 ID 查找单个数据源。未找到时返回 `null`。

#### `availableSchemas(sourceId: String!) → [String!]!`

数据源中可见的架构，已过滤掉 Provisa 内部的架构。优先使用原生内省；当数据源类型没有直接连接池时，回退到引擎目录。

#### `availableTables(sourceId: String!, schemaName: String = "public") → [AvailableTableType!]!`

数据源某个架构中的表及其注释。对于 OpenAPI 数据源，返回响应为数组或分页包装器的 GET 操作。对于 GraphQL 数据源，返回返回列表的查询字段。对于 gRPC，返回服务器流式 RPC。

#### `availableColumns(sourceId: String!, schemaName: String!, tableName: String!) → [String!]!`

引擎目录中某张表的列名。对于 govdata 数据源，使用单独的解析器。

#### `availableColumnsMetadata(sourceId: String!, schemaName: String!, tableName: String!) → [AvailableColumnType!]!`

带有数据类型、注释、原生过滤器类型和主键标志的列名。对于 OpenAPI 数据源，会根据操作的响应架构和参数推导出结构。

#### `availableFunctions(sourceId: String!, schemaName: String = "openapi") → [AvailableTableType!]!`

OpenAPI 数据源的非 GET 操作（POST、PUT、PATCH、DELETE）。对于非 OpenAPI 数据源返回空列表。

#### `crawlSource(path, depth, pattern, recursive, simpleLinks, sameDomain, excludePattern) → CrawlResultType`

在创建数据源之前，预览文件连接器爬取将会发现的内容：文件、表和列。仅限 HTTP 的设置（`simpleLinks`、`sameDomain`、`excludePattern`）在本地、S3、FTP 和 SFTP 根目录下会被忽略。

#### `suggestTableAlias(tableName: String!, domainId: String!, sourceId: String!) → String!`

返回在 `domainId` 中从 `sourceId` 注册 `tableName` 时应使用的别名。当不存在冲突时返回一个普通的 snake-case 别名，当有效名称已被同一域中的另一数据源占用时返回一个带数据源前缀的别名（`sqlite_b_orders`）。

---

### 表 {: #tables }

#### `tables → [RegisteredTableType!]!`

所有已注册的表，各自带有完整的列列表。响应中的列可见性遵从调用者的 `table_registration` 能力：`canDeployToDb` 取决于调用者是否持有该权限。

每个 `RegisteredTableType` 都暴露计算得出的子字段：

- **`refreshPolicySummary → RefreshPolicySummaryType`** —— 以纯文本形式呈现的有效刷新/服务策略，由服务器端从引擎所使用的同一个规划器解析派生。启动期间返回 `null`。
- **`graphqlFieldName → String`** —— 该表在已编译的数据平面架构中的字段名称，使数据产品面板无需重新实现命名算法即可构建可运行的示例。
- **`dqDataset → String`** —— 该表作为一个数据质量契约数据集，采用检查器所扫描的形式。
- **`productId → String`** —— 该表所属的数据产品。DQ 检查器表继承其契约所扫描表的产品。

#### `refreshPolicyPreview(...) → RefreshPolicySummaryType`

为*草稿*（尚未保存）的表配置项预览有效的刷新/服务摘要，使表单顶部的摘要随字段变化而更新，而不持久化任何内容。派生方式与上面的 `refreshPolicySummary` 相同。

参数：`sourceId`、`domainId`、`schemaName`、`tableName`、`cacheTtl`、`replicate`、`loadProtected`、`offPeakWindow`、`offPeakTz`、`changeSignal`。

#### `columnDependents(tableId: String!, renamed: [String!], removed: [String!]) → [ColumnDependentsType!]!`

待处理的别名重命名或列删除将破坏的构件。仅供参考：管理 UI 会在保存前显示此信息，由管理员决定。必须在*保存之前*调用，因为依赖项是针对该列当前所持有的暴露名称编写的。

#### `embeddingEstimate(sourceId: String!, schemaName: String!, tableName: String!, columns: [String!]!) → EmbeddingEstimateType!`

为这些列的文本创建嵌入需要多少开销。每一列都给出其文本数量和大致的令牌数。应答还给出模型的处理速度、设置了价格时的价格，以及文本所发往的服务。`status` 说明这些行是已计数、已估算还是未读取。需要 `table_registration`。

#### `tableAccess(tableId: Int!, role: String!) → TableAccessType!` {: #tableaccesstableid-int-role-string-tableaccesstype }

`role` 访问已注册表的各种方式，每种都可直接复制：`graphql`（读取其前几行的查询）、`sql`（SQL 客户端运行的语句）、`pgwire`（该客户端的连接字符串）、`rest`（REST 读取）和 `mcp`（`run_sql` 工具调用），以及 `draft`，当该表是草稿时为 true。每个名称都来自该角色已编译的架构。pgwire 监听器未启动时 `pgwire` 为 null，REST 接口未挂载时 `rest` 为 null。当部署没有指定公共来源（`mail.base_url`）时，两者都为 null。调用者必须持有 `role`，或持有 `access_config`。以逗号分隔的角色集合会被当作它们的元角色读取，与 `compileQuery` 的读取方式相同。该角色架构不提供的表会被拒绝。草稿只提供给在该草稿所在域持有表注册权限的角色（由角色本身持有，或由其继承的角色、元角色的成员持有，与权利的持有方式相同）；org_admin 在每个域中都持有它。对于任何其他角色，草稿会像它不提供的任何表一样被拒绝。

---

### 关系 {: #relationships }

#### `relationships → [RelationshipType!]!`

所有用户定义的关系（不包括自动生成的 `gql_auto__` 条目以及 ERD 使用的合成 `meta:%` 条目）。

#### `allRelationships → [RelationshipType!]!`

与 `relationships` 相同，但包含 `meta:%` 合成条目。供图形 ERD 使用，它需要显示每一条边，包括数据表与元数据注册表之间的隐式 `HAS_TABLE` 链接。

每个 `RelationshipType` 暴露：

- **`autoSuggested → Boolean`** —— 该关系是否由外键分析建议（`id` 以 `fk__` 开头）。
- **`physicalName → String`** —— 该关系的 API 名称，在界面中显示为 API 名称：REST 和 JSON:API 的 `?include=` 以及 gRPC 的 include 所接受的名称。普通 SQL 不使用关系名称。由服务器端派生；客户端不得音译 GraphQL 别名。

---

### 域、角色与用户 {: #domains-roles-users }

#### `domains → [DomainType!]!`

活动组织租户数据库中的所有域。租户数据库在架构层面是隔离的，因此某个组织管理员的域列表只包含其组织的行。

#### `roles → [RoleType!]!`

调用者可见的角色。管理员可以看到每个角色；非管理员只能看到没有 `org_id` 的角色，或属于其组织的角色。

#### `resolveOwners(refs: [String!]!) → [UserSummaryType!]!`

将角色 ID 或用户 ID 解析为具体用户。用于将 `DataProduct.ownerRole`、`Domain.steward` 和 `Column.visibleTo` 展开为人类可读的列表。未知引用会原样回显，以便 UI 显示原始 ID 而不是空白。

---

### RLS 规则 {: #rls-rules }

#### `rlsRules → [RLSRuleType!]!`

所有行级安全规则。底层仓储会在边界处解密 `filterExpr`。

---

### 数据产品 {: #data-products }

#### `dataProducts → [DataProductType!]!`

所有数据产品。需要 `data_product_read` 能力。

---

### 标签 {: #tags }

#### `tags → [TagType!]!`

所有标签定义，包括每个标签允许的参数值。

#### `tagAssignments → [TagAssignmentType!]!`

跨数据源、表、列和关系的所有标签分配。

---

### 物化视图 {: #materialized-views }

#### `mvList → [MVType!]!`

所有物化视图及其运行时状态：启用/禁用、上次刷新时间戳、行数和上次错误。

---

### 缓存 {: #cache }

#### `cacheStats → CacheStatsType`

缓存统计信息。配置了 Redis 时返回带有完整运行指标的 `storeType: "redis"`，其中包括 `skippedWrites`，即因 Redis [没有空间](configuration.md#size-redis-for-large-graphql-answers)而跳过的缓存写入；使用内嵌 fakeredis 存储时返回 `storeType: "memory"`；未配置缓存时返回 `storeType: "noop"`。

#### `cacheTableStats → [CacheTableStatType!]!`

每张表已缓存条目的计数。未配置缓存存储时为空。

#### `hotTables → [HotTableStatType!]!`

Provisa 正在保留副本的表，分为两个层级：`hot`（镜像到响应存储中以供 JOIN 内联）和 `warm`（作为 Iceberg 副本落地）。一张表最多处于一个层级中。

#### `materializeStoreInfo → MaterializeStoreInfoType`

持久化物化存储的身份信息：引擎名称、存储 DSN 引用、物化视图数量，以及该存储是否为实例本地存储（如 DuckDB 或 SQLite 这类本地文件，意味着负载均衡器背后的每个实例都保留自己的副本）。

---

### 系统健康状态 {: #system-health }

#### `systemHealth → SystemHealthType`

引擎连接状态、工作进程池计数、元数据数据库连接池状态、缓存模式，以及每个协议监听器（pgwire、gRPC、Arrow Flight、Bolt）的存活状态。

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

### 计划任务 {: #scheduled-tasks }

#### `scheduledTasks → [ScheduledTaskType!]!`

来自配置的计划触发器及其运行时状态。每个条目携带其 cron 表达式、`kind`（`webhook` 或 `sql`）、当前是否启用、上次运行时间戳（始终为 `null`；由调度器跟踪），以及来自 APScheduler 的下次计划运行时间。

#### `textEmbeddings(tableId: Int) → [TextEmbeddingType!]!`

提供给调用方的每个 `natural_language` 列的嵌入，或一张表中这些列的嵌入：状态、已处理的文本数与总数、服务拒绝的文本、速度、剩余时间、最近一次完成的运行及其添加、更改和移除的内容、模型、服务，以及失败运行的错误。`canManage` 说明调用方是否可以运行或暂停它们。

---

### 数据质量 {: #data-quality }

#### `dqContractParse(checker: String!, contractText: String!) → DqContractType`

将原始契约文本解析为构建面板中可编辑的行。每次编辑都会调用；解析失败会以 `error` 形式返回，而不是作为 GraphQL 错误返回，因为操作员输入过程中出现半成品文本是正常情况。

#### `dqCheckCatalog(checker: String!, dataset: String!) → DqCheckCatalogType`

`checker` 提供的检查项，限定在 `dataset` 的列范围内。该数据集是契约的观测目标，其解析方式与扫描器的解析方式相同，因此所提供的检查项与检查器实际会看到的列相匹配。

#### `dqCheckDefinition(checker: String!, check: DqCheckBuildInput!) → DqCheckDefinitionType`

来自面板编辑器的某一项检查的文本。放在服务器端是因为该方言只有一种实现；通过构建器创建的检查和手工输入的检查必须无法区分。

#### `dqContractBuild(checker: String!, dataset: String!, checks: [DqCheckInput!]!) → DqContractTextType`

将编辑后的检查行序列化回契约文本。是 `dqContractParse` 的逆操作。放在服务器端出于同样的原因：面板不能生成检查器会拒绝的文本。

---

### 数据源预览 {: #source-previews }

#### `neo4jPreview(sourceId: String!, cypher: String!) → QueryPreviewType`

预览 Neo4j 数据源上的 Cypher 投影：最多五行以及注册将携带的列类型。失败会以 `error` 形式返回。

#### `sparqlPreview(sourceId: String!, query: String!) → QueryPreviewType`

预览 SPARQL 数据源上的 SPARQL SELECT：最多五行，所有列均为文本形式。

---

### Kaggle

#### `kaggleTokenValid(token: String!) → Boolean!`

针对 Kaggle API 的实时检查。只有当令牌通过身份验证时才返回 `true`。为 Kaggle 数据源表单中的令牌关卡步骤提供支持。

#### `kaggleDatasets(token: String!, query: String = "", page: Int = 1) → [KaggleDatasetType!]!`

搜索 Kaggle 完整的公共数据集目录。受令牌限制。

---

### 日历 {: #calendars }

#### `calendars → [CalendarType!]!`

所有已注册的快照边界日历版本。为快照计划配置选择器提供数据，并确认周期性物化视图可以引用哪些日历。

---

### 指标 {: #metrics }

#### `metrics → [MetricType!]!`

所有受治理的指标定义。源自事实表的指标携带 `fromFact`。

---

### 架构版本 {: #schema-version }

#### `schemaVersion → String!`

当前架构状态（域、表 ID、关系 ID）的 SHA-256 哈希值。Apollo 客户端从 `X-Schema-Version` 响应头中读取此值，并在其推进时重新获取所有活动查询。

---

### AI 助手 {: #ai-helpers }

#### `generateTableDescription(tableId: String, sourceId: String, schemaName: String, tableName: String, columns: [String!], domainId: String, domains: [String!]) → String!`

使用配置的 LLM 为一张表生成一到两句话的描述。以两种方式之一指定该表：

- 仅 `tableId`，用于已注册的表。
- `sourceId`、`schemaName`、`tableName` 和 `columns` 一起，用于尚未注册的表。注册表单和表编辑器在创建表的过程中会发送这些参数。

任何其他参数组合都会被拒绝，并附带一条指明所给出或缺失参数的消息。调用者需要 `table_registration`，并且必须能够读取该数据源：对指定域开放的数据源，由能触及其中某个域的调用者读取。与任何已注册表都不匹配的 `tableId` 会返回一条说明性消息。

`domains` 是域过滤器的选择；当选中部分域而未选中其他域时，UI 会发送它。表所在的域必须是其中之一，并且是调用方可以访问的域，否则请求会被拒绝，不会向模型发送任何内容。对于尚未注册的表，`domainId` 指明它将注册到的域；给出 `domains` 时必须提供它。

#### `generateColumnDescription(columnName: String!, tableId: String, sourceId: String, schemaName: String, tableName: String, columns: [String!], domainId: String, domains: [String!]) → String!`

使用配置的 LLM 为单个列生成一句话的描述。表的指定方式与 `generateTableDescription` 相同，适用同样的权利。提示词会从 `columns` 列出该表的其他列；给出 `tableId` 时，则从已注册表的列列出。

---

### 创建请求 {: #creation-requests }

#### `creationRequests → [CreationRequestType!]!`

待处理的创建请求，对持有相应创建能力的调用者可见。当没有 `create_relationship` 或 `create_view` 的成员提交一项需要权利持有者批准的请求时使用。关系请求向其 `create_relationship` 权利覆盖其源表或目标表所在域的用户显示，也向提出请求的用户显示。

### 审批钩子 {: #approval-hook }

#### `approvalHook → ApprovalHookStatusType!`

[审批钩子](security.md#abac-approval-hook)是否生效（`configured`），以及其范围是否为每张已注册的表（`coversAll`）。表和数据源的表单会在审批标志旁边显示这一点。需要 `table_registration` 或 `source_registration`。

---

## 变更 {: #mutations }

### 数据源 {: #sources_1 }

#### `createSource(input: SourceInput!) → MutationResult`

注册新的数据源。已存在的 id 会在定义检查之后、准备或写入任何内容之前被拒绝（`schema.source_id_taken`）；数据源通过 `updateSource` 修改。保存前测试连接。被拒绝的数据源不会在存储中留下记录。将凭据存入组织的密钥库并记录引用；明文从不进入数据库。 需要 `source_registration` 能力。

#### `updateSource(input: SourceInput!) → MutationResult`

更新已有数据源的连接参数、描述和配置，然后在其绑定的引擎上重新准备它、重建 schema 并协调其已加载的表，使在一个引擎下保存的数据源能由之后切换到的引擎提供服务。对文件/SharePoint 数据源断开并重新挂载 pgwire 端点，使路径变更立即生效。省略的 `approvalHook` 保留已存储的标志；null 会被拒绝（`schema.source_setting_null`）。需要 `source_registration`。

#### `deleteSource(id: String!) → MutationResult`

移除一个数据源及其保管库条目。删除引擎目录并重建架构。

#### `renameSource(oldId: String!, newId: String!) → MutationResult`

重命名数据源 id。由另一个数据源拥有的新 id 会被拒绝（`schema.source_id_taken`），且不写入任何内容；将数据源重命名为其自身的 id 不会改变任何内容。

#### `updateSourceCache(sourceId: String!, cacheEnabled: Boolean!, cacheTtl: Int) → MutationResult`

为一个数据源启用或禁用查询结果缓存，并以秒为单位设置 TTL。

#### `updateSourceReplicate(sourceId: String!, replicate: Int) → MutationResult`

设置数据源的表何时从其副本提供服务：`null` Default、`-1` Never、大于 0 的 `N`：一旦表在一个间隔内超过 N 条受治理语句、`0` Always。没有自身值的表继承它。如果会把 `load_protected` 与 `-1` 组合，或让它所复制的 `ttl` 表没有 `cache_ttl`，则被拒绝。需要 `source_registration`。

#### `updateSourceLoadProtection(sourceId, loadProtected, offPeakWindow, offPeakTz) → MutationResult`

将一个数据源标记为受负载保护（仅按计划刷新）。至少需要一个关卡——非高峰时段窗口、缓存 TTL 节奏，或探测式变更信号——否则调用失败。

#### `updateSourceNaming(sourceId: String!, gqlNamingConvention: String) → MutationResult`

设置按数据源的 GraphQL 命名约定。

#### `updateSourceAllowedDomains(sourceId: String!, allowedDomains: [String!]!, approvalHook: Boolean) → MutationResult`

设置哪些域可以使用该数据源（空列表 = 不受限制），并在给出 `approvalHook` 时，设置其表是否需要[审批钩子](security.md#abac-approval-hook)的批准。需要 `source_registration`。

#### `stageKaggleDataset(token, owner, ref, idPrefix) → KaggleStageResultType`

下载并解压一个 Kaggle 数据集到本地磁盘。返回暂存目录路径；调用者随后创建一个指向该目录的 `files` 类型数据源。携带 SQLite 的压缩包会被整体拒绝。需要 `source_registration`。

#### `refreshKaggleSource(sourceId: String!, token: String!) → MutationResult`

原地重新获取一个源自 Kaggle 的数据源的数据集。如果 Kaggle 上没有比磁盘上更新的内容，则跳过下载。需要 `source_registration`。

#### `refreshSourceStatistics(sourceId: String!) → MutationResult`

对某数据源的所有已注册表运行 `ANALYZE`。改善联邦查询的连接顺序和广播决策。

---

### 表 {: #tables_1 }

#### `registerTable(input: TableInput!) → MutationResult`

将一张新表（或视图）注册到某个 domain，并在一个事务中应用输入携带的每项设置，其中包括 `gqlNamingConvention`、`roleTtl`、`replicate`、`writeGrants`、`cacheTtl`、`pagination`、`region`、`rowRules` 和 `draft`：任何一项被拒绝，就不注册任何内容。需要 `table_registration` 能力和目标 domain 的成员身份；携带 `writeGrants` 还需要该 domain 的 `masking_config`。缺少 `create_relationship` 而提交视图的调用者，会作为创建请求排队，等待权限持有者批准。

#### `registerTables(inputs: [TableInput!]!) → [TableRegistrationOutcome!]!` {: #registertablesinputs-tableinput-tableregistrationoutcome }

一次操作注册多张表。每个输入都由 `registerTable` 注册，权利和检查与单独注册相同。每个结果会指明它的表（`tableName`），并携带该表注册的应答（`result`）。被某项检查拒绝的表，其拒绝信息会作为它的结果，`registerTables` 仍会注册其他的表。

#### `updateTable(input: TableInput!) → MutationResult`

更新现有表的别名、描述、列元数据、MV 设置、实时投递配置，以及输入携带的设置（`gqlNamingConvention`、`roleTtl`、`replicate`、`writeGrants`、`cacheTtl`、`pagination`、`region`、`rowRules`、`approvalHook`、`draft`），在一个事务中完成：任何一项被拒绝，就不保存任何内容。表或其某一列省略的设置保留其已存储的值。null 或空列表会清除它；对不能为空的设置（`enableAggregates`、`materialize`、`approvalHook`）使用 null 会被拒绝（`schema.table_setting_null`）。需要 `table_registration`。

输入携带读取该表时的 `version`（`tables` 的 `version` 字段）。如果更新没有指明版本（`schema.version_missing`），或该表自那个版本以来已发生变化（`schema.version_stale`，其 `params.changed` 指明变化的内容），更新会被拒绝，不保存任何内容。表的写入授权发生变化时，只会拒绝携带 `writeGrants` 的更新。应答的 `params.version` 是下一次更新要发送的版本。

#### `deleteTable(id: Int!) → MutationResult`

删除一张已注册的表。在删除前查找该表所属的域以进行域关卡检查。

#### `updateTableCache(tableId: Int!, cacheTtl: Int) → MutationResult`

覆盖单张表的缓存 TTL。

#### `updateTableReplicate(tableId: Int!, replicate: Int) → MutationResult`

设置单张表何时从其副本提供服务。`null` = 继承数据源的值。取值与拒绝情形同 `updateSourceReplicate`。需要 `table_registration`。

#### `updateTableLoadProtection(tableId, loadProtected, offPeakWindow, offPeakTz) → MutationResult`

覆盖单张表的负载保护设置。`loadProtected` 为 `null` 时继承数据源默认值。验证有效的（表 → 数据源）关卡组合。

#### `updateTableNaming(tableId: Int!, gqlNamingConvention: String) → MutationResult`

设置按表的 GraphQL 命名约定。

#### `deployViewToDb(tableId: Int!) → MutationResult`

将一个虚拟 Provisa 视图提升为其底层原生数据源上的真实数据库视图。

#### `forceRegen(tableId: Int!, reason: String!) → MutationResult`

按需重新计算一张表的落地行，绕过正常的变更关卡。`reason` 是必需的审计注释。对于实时联邦表（没有落地行）会被拒绝。

#### `invalidateFileSource(tableId: Int!) → MutationResult`

强制一张 SQLite 文件连接器表在下一次访问时从磁盘重新同步。

#### `registerEntity(input: EntityInput!) → MutationResult`

注册维度/中心实体的语法糖。降级为一个（在历史化时为双时态的）物化视图，并调用 `registerTable`。

#### `registerFact(input: FactInput!) → MutationResult`

注册星型架构事实表的语法糖。降级为一个聚合物化视图，创建维度关系，并将事实度量自动注册为受治理的指标。

---

### 关系 {: #relationships_1 }

#### `createRelationship(input: RelationshipInput!) → MutationResult`

创建关系。检查看的是源表所在的域（而非目标表）。跨域的边以 `needsReview: true` 保存。没有 `create_relationship` 的调用者会作为创建请求排队。junction（多对多）边要求键列表长度相同。在写入任何内容之前拒绝：已存在的 id（`schema.relationship_id_taken`）；无法解析到任何已注册表或解析到多张表的表名（`schema.relationship_unknown_source`、`_target`、`_junction`、`schema.relationship_ambiguous_table`）；已被同一源表的另一个关系占用的 Cypher 或 GraphQL 别名（`schema.relationship_alias_taken`、`schema.relationship_graphql_alias_taken`）。表以其虚拟名称指定：有别名时即为其别名。

#### `updateRelationship(input: RelationshipInput!) → MutationResult`

以与 `createRelationship` 相同的检查修改已有关系。不属于任何关系的 id 会被拒绝（`schema.relationship_not_found`）。修改需要该权利本身；它从不作为请求排队。

在属性和类之间重新安置键列的保存操作可能会去掉这些列上的 `pii`。这时它会以 `tag.move_loses` 被拒绝，`params.columns` 会列出每一列失去（`loses`）和获得（`gains`）的标签。重新保存时用 `confirmTagLoss` 列出每个丢失的标签，或用 `carryTags: true` 把它们放到每一列要去的术语上。

#### `deleteRelationship(id: String!, confirmTagLoss: [String!], carryTags: Boolean) → MutationResult`

按 ID 删除一个关系并重建架构。会重新安置键列的删除操作接受与保存相同的 `confirmTagLoss` 和 `carryTags`。

---

### 域 {: #domains }

#### `createDomain(input: DomainInput!) → MutationResult`

创建域。已存在的 id 会被拒绝（`schema.domain_id_taken`）。保留的段名（`tables`、`relationships` 及其他 URI 路径段）会被拒绝，通配符字面量 `*` 也会被拒绝。需要 `org_settings` 能力。

#### `deleteDomain(id: String!) → MutationResult`

删除一个域。需要 `org_settings`。

#### `updateGqlNamingConvention(convention: String!) → MutationResult`

设置全局 GraphQL 命名约定，并为所有角色重建架构。只接受已识别的约定名称。

---

### 角色 {: #roles }

#### `createRole(input: RoleInput!) → MutationResult`

创建一个角色，带有能力、域访问、可选的请求限制和可选的父角色。验证父角色存在且父链中没有环。定义检查之后，已存在的 id 会被拒绝（`schema.role_id_taken`）。需要 `user_management`。

#### `updateRole(input: RoleInput!) → MutationResult`

以与 `createRole` 相同的检查修改已有角色。不属于任何角色的 id 会被拒绝（`schema.role_not_found`）。重新定义角色是在它所覆盖的每个域中的操作。

#### `deleteRole(id: String!) → MutationResult`

删除一个角色。如果其他角色继承自它则失败；请先重新指定它们的父级。需要 `user_management`。

---

### RLS 规则 {: #rls-rules_1 }

#### `upsertRlsRule(input: RLSRuleInput!) → MutationResult`

创建或更新一条行级安全规则。过滤表达式会在保存时针对目标表或域的列进行验证，因此管理员无法查询的规则会连同原因一起被拒绝，而不是在查询时悄然失败。需要 `masking_config`。

目标是互斥的：为表级规则设置 `tableId`，为域级规则设置 `domainId`，或为跟踪的函数/webhook 设置 `actionName`。

#### `deleteRlsRule(roleId, tableId, domainId, actionName) → MutationResult`

删除一条 RLS 规则。需要 `masking_config`。

---

### 数据产品 {: #data-products_1 }

#### `createDataProduct(input: DataProductInput!) → MutationResult`

创建数据产品。已存在的 id 会被拒绝（`schema.data_product_id_taken`）。需要 `data_product_rw` 能力。

#### `updateDataProduct(input: DataProductInput!) → MutationResult`

修改已有数据产品。不属于任何产品的 id 会被拒绝（`schema.data_product_not_found`）。需要 `data_product_rw`。

#### `deleteDataProduct(id: String!) → MutationResult`

删除一个数据产品。需要 `data_product_rw`。

---

### 标签 {: #tags_1 }

#### `createTag(input: TagInput!) → MutationResult`

创建标签定义。已存在的 id 会被拒绝（`schema.tag_id_taken`）。系统标签和派生标签不能被重新定义。`appliesTo` 必须是 `["source", "domain", "table", "column", "relationship", "command", "command_column", "product", "term", "rls_rule", "role", "metric", "agent", "document", "section"]` 的非空子集。

#### `updateTag(input: TagInput!) → MutationResult`

以与 `createTag` 相同的检查修改已有标签定义。不属于任何标签的 id 会被拒绝（`schema.tag_not_found`）。

#### `deleteTag(id: String!) → MutationResult`

删除一个标签。拒绝删除系统标签和派生标签。

#### `assignTag(input: TagAssignmentInput!) → MutationResult`

将一个标签分配给数据源、表、列、关系或命令。强制执行该标签的字段策略（`reason_policy`、`expires_policy`），对于参数化标签，还会根据标签允许的列表检查参数值。

`pii` 也可以加在术语表的术语上，这样具有该含义的每一列都会带上这个标签，包括以后注册的列。设置 `objectType: "term"` 和 `termId`：

```graphql
mutation { assignTag(input: {tagId: "pii", objectType: "term", termId: 12}) { success code params } }
```

在列上，`alsoTerm: true` 会改为把标签加在该列的术语上。结果中的 `params.covers` 说明标签覆盖多少列：对于列，是它的术语持有的其他列数；对于术语，是它持有的列数。以下情况会被拒绝：术语上的非 `pii` 标签（`tag.not_on_terms`）、不是属性的术语（`tag.term_not_property`）、草稿术语（`tag.term_not_live`，“定义 *术语* 后才能标记”），以及在使用 `alsoTerm` 时的键列（`tag.key_column`）或没有术语的列（`tag.column_has_no_term`）。直接标记的列需要提供原因。

#### `unassignTag(input: TagAssignmentInput!) → MutationResult`

移除一个标签分配，也可以从术语上移除（`objectType: "term"`、`termId`）。从一个通过其术语带有 `pii` 的列上移除该标签会被拒绝（`tag.inherited_from_term`）：请取消该术语的标记，或者把该列移到与其内容相符的术语上。

#### `upsertTagParamValue(input: TagParamValueInput!) → MutationResult`

为一个参数化标签添加或重新描述一个允许的参数值。允许值列表是封闭的：每次分配都必须命名其中的一个值。

#### `deleteTagParamValue(tagId: String!, value: String!) → MutationResult`

移除一个允许的值。只要仍有分配携带该值，就会被拒绝，因为那些分配将命名一个该列表已不再接受的类型。

---

### 指标 {: #metrics_1 }

#### `createMetric(input: MetricInput!) → MutationResult`

创建受治理的指标定义。已存在的名称会被拒绝（`schema.metric_name_taken`）。表达式必须能被 sqlglot 解析，且至少包含一个聚合函数。会重新创建所有引用此指标的、由指标组成的视图。需要 `table_registration`。

#### `updateMetric(input: MetricInput!) → MutationResult`

以与 `createMetric` 相同的检查替换已有指标的定义。不属于任何指标的名称会被拒绝（`schema.metric_not_found`）。保存需要新表达式和被替换定义的域。

#### `deleteMetric(name: String!) → MutationResult`

删除一个受治理的指标。重建架构。需要 `table_registration`。

---

### 日历 {: #calendars_1 }

#### `createCalendar(input: CalendarInput!) → MutationResult`

创建或替换一个带版本的快照边界日历。通过在持久化之前构造内存中的 `Calendar` 来验证。在未知的基础系统、错误的时区或错误的财年锚点上会失败。

#### `deleteCalendar(name: String!) → MutationResult`

删除一个日历（所有版本）。当任何物化视图引用它时会被拒绝。

---

### 物化视图 {: #materialized-views_1 }

#### `refreshMv(mvId: String!) → MutationResult`

触发一次物化视图的手动刷新。当物化视图一致性模式为 `shared` 时会在整个集群范围内协调。

#### `toggleMv(mvId: String!, enabled: Boolean!) → MutationResult`

启用或禁用一个物化视图。

---

### 缓存 {: #cache_1 }

#### `purgeCache → MutationResult`

清除所有缓存的查询结果。

#### `purgeCacheByTable(tableId: Int!) → MutationResult`

清除单张表的缓存结果。

---

### 计划任务 {: #scheduled-tasks_1 }

#### `createScheduledTask(id, name, cron, kind, webhookName, argsJson, sql) → MutationResult`

创建一个计划触发器——webhook 调用或 SQL 语句——并在 APScheduler 中实时注册它。`kind` 为 `"webhook"` 或 `"sql"`。

#### `deleteScheduledTask(taskId: String!) → MutationResult`

从配置和实时调度器中移除一个计划触发器。

#### `toggleScheduledTask(taskId: String!, enabled: Boolean!) → MutationResult`

在配置文件中启用或禁用一个计划任务。

#### `runTextEmbedding(tableId: Int!, columnName: String!) → MutationResult`

在后台启动该列嵌入的刷新。该列暂停时会被拒绝。需要在表所在的域中拥有 `table_registration`。

#### `pauseTextEmbedding(tableId: Int!, columnName: String!) → MutationResult`

暂停该列的嵌入，并停止正在进行的运行。暂停状态在重启之后仍然保留。需要在表所在的域中拥有 `table_registration`。

#### `resumeTextEmbedding(tableId: Int!, columnName: String!) → MutationResult`

恢复该列已暂停的嵌入并运行它们。需要在表所在的域中拥有 `table_registration`。

---

### 数据质量 {: #data-quality_1 }

#### `dryRunDqContract(sourceId: String!, contractText: String!) → DqDryRunType`

针对实时表运行一个契约，并返回结果而不落地任何内容。之所以是一个变更而不是查询，是因为它会产生一次真实的扫描成本。它所验证的是数据集标识符是否能解析为操作员所指的受治理的表。

#### `runDqCheckNow(schemaName: String!, tableName: String!) → MutationResult`

立即触发某个检查器表的轮询任务。以正常方式落地行，因此结果会持久化，并且 DQ 历史会显示新的扫描。

---

### 架构维护 {: #schema-maintenance }

#### `rebuildSchemas → MutationResult`

从数据库状态重建内存中的架构。在外部数据库发生变更后很有用。

---

### 创建请求 {: #creation-requests_1 }

#### `approveCreationRequest(requestId: Int!) → MutationResult`

批准一项创建请求：规则、拒绝情形和管理日志记录与 `POST /admin/creation-requests/{id}/approve` 相同。请求者不能批准自己的请求，同一用户的批准只计一次。使请求计数完成的批准会创建请求所要求的内容；若由它完成创建，`params.status` 为 `executed`，否则为 `pending`，`params.waitingOn` 列出关系请求仍在等待的域。

#### `executeCreationRequest(requestId: Int!) → MutationResult`

通过直接变更所用的同一代码，执行已获得批准的创建请求：关系、视图、表、数据源或 webhook。在请求所需的批准（一个，关系为两个）由请求者以外的用户给出之前，以 `requests.approvals_incomplete` 拒绝；关系请求在其涉及的每个域都有批准者之前，还会以 `requests.waiting_on_domains` 拒绝。批准通过 `POST /admin/creation-requests/{id}/approve` 给出，使计数完成的批准会执行创建，因此此变更用于重试失败的创建。失败的创建会让请求保持待处理，并以其自身的错误代码应答。

#### `rejectCreationRequest(requestId: Int!, reason: String!) → MutationResult`

以可操作的原因从队列中拒绝一项请求。`reason` 为必填。关系请求可由任何本可以批准它的用户拒绝。其他任何类型的请求，其请求者可以撤回；这会作为撤回记入管理日志。

---

### 查询编译 {: #query-compilation }

#### `compileQuery(input: CompileQueryInput!) → [CompileQueryResult!]!`

针对某个角色的架构编译一个数据平面 GraphQL 查询，并返回完整的路由决策：语义 SQL、引擎 SQL、直接 SQL、路由、强制执行元数据（已应用的 RLS 过滤器、被排除的列、已应用的脱敏），以及编译后的 Cypher。查询中每个根字段返回一个结果。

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

`CompileQueryInput` 字段：

| 字段 | 类型 | 说明 |
|-------|------|-------------|
| `query` | `String!` | 要编译的数据平面 GraphQL 查询 |
| `role` | `String!` | 要针对哪个角色的架构编译 |
| `variables` | `JSON` | 变量绑定 |
| `flatSql` | `Boolean` | 返回单个扁平化的 SQL 字符串，而不是语义/引擎一对 |
| `flatCypher` | `Boolean` | 扁平化 Cypher 输出 |
| `nodeOnlyCypher` | `Boolean` | 生成仅含节点的 Cypher（不含边模式） |

---

## 关键输入类型 {: #key-input-types }

### `SourceInput`

| 字段 | 类型 | 说明 |
|-------|------|-------|
| `id` | `String!` | 数据源标识符 |
| `type` | `String!` | 连接器类型（例如 `postgres`、`files`、`openapi`） |
| `host` | `String` | |
| `port` | `Int` | |
| `database` | `String` | |
| `username` | `String` | |
| `password` | `String` | 明文或 `${secret:NAME}` 引用 |
| `path` | `String` | 文件/CSV 数据源的文件系统路径 |
| `federationHintsJson` | `String` | 用于数据仓库附加项的 JSON 对象（Snowflake 仓库/角色、Databricks http_path） |
| `changeSignal` | `String` | `ttl` \| `probe` \| `ttl_probe` |
| `loadProtected` | `Boolean` | 仅按计划刷新 |
| `offPeakWindow` | `String` | `HH:MM-HH:MM` 维护窗口 |
| `offPeakTz` | `String` | IANA 时区 |
| `cdc` | `SourceCdcConfigInput` | Kafka CDC 传输配置，包括如何访问其 schema registry（参见 [Schema registry 身份验证](subscriptions.md#schema-registry-authentication)）。`schemaRegistryPassword` 和 `schemaRegistryToken` 以密钥库引用返回，从不以凭据返回。 |

### `TableInput`

核心的表注册输入。基础字段之外的关键字段：

| 字段 | 说明 |
|-------|-------|
| `materialize` | 在物化存储中落地一份副本 |
| `mvRefreshInterval` | 刷新间隔（秒） |
| `mvPersist` | `replace` \| `append` \| `upsert` |
| `mvIncremental` | 增量维护 |
| `mvHoldOnFailingChecks` | 检查失败时暂停：只要扫描其某个输入的检查表最近一次运行失败，刷新就会中止，视图保留上一份副本 |
| `businessKey` | 在各个版本之间标识同一事物的列；与 `validTime`、`recordedTime` 一起声明，三者全有或全无 |
| `validTime` | 保存业务赋予该记录的日期的列 |
| `recordedTime` | 保存该版本何时录入或修改的列 |
| `mvCalendar` | 快照日历名称 |
| `mvGrain` | 快照粒度：`daily`、`weekly`、`monthly`、`annual`，或自定义的 `3WE` / `LFR` |
| `viewSql` | 派生视图的 SQL |
| `viewMetrics` | 声明式的、由指标组成的视图规范——与 `viewSql` 互斥 |
| `computedColumns` | 表的[计算列](modeling.md#computed-columns)，`[{ name, expression }]`，在保存时检查 |
| `freshnessGate` | 每次读取是否先检查副本是最新的；`null` 继承数据源的值 |
| `dqContract` | YAML/JSON 数据质量契约文本 |
| `queryTemplate` | Neo4j 表的 Cypher |
| `live` | SSE/Kafka 推送的实时投递配置 |
| `discover` | 在注册时从实时数据源推断列 |
| `gqlNamingConvention` | 表的 GraphQL 命名约定；`null` 表示继承。省略时，新表继承，更新保留已存储的值 |
| `roleTtl` | 完整的角色到 TTL 列表，`[{ role, ttl }]` |
| `replicate` | 表何时由其副本提供；`null` 继承数据源的值 |
| `mdmMapping` | 该表是[规范 MDM 对照表](entity-resolution.md#the-canonical-mdm-crosswalk-table)，它指明的每个实体都会读取它。缺少其中任何一列的保存会被拒绝，并指明该列 |
| `writeGrants` | 表的完整写入限制集合；需要 `masking_config` |
| `draft` | `false` 发布该表；否则注册后为草稿 |
| `cacheTtl` | 表自身的 Cache TTL；`null` 表示没有自身的 |
| `pagination` | 表声明的分页；`null` 表示不声明 |
| `region` | 表数据所在的位置；更新时给出另一个区域会迁移该表，检查方式与 `setTableRegion` 相同 |
| `rowRules` | 表的行规则（`RLSRuleInput`），随表一起保存；需要 `masking_config` |

### `RelationshipInput`

| 字段 | 说明 |
|-------|-------|
| `id` | 关系标识符 |
| `sourceTableId` | 虚拟表名称（若已设置则为别名，否则为表名） |
| `targetTableId` | 虚拟表名称；对于计算得出的关系为空 |
| `sourceColumn` | 源端的连接列 |
| `targetColumn` | 目标端的连接列 |
| `cardinality` | `one-to-one` \| `one-to-many` \| `many-to-one` \| `many-to-many` |
| `alias` | Cypher 边标签（例如 `WORKS_FOR`） |
| `graphqlAlias` | 源类型上的 GraphQL 字段名称 |
| `viaTable` | 多对多边的联结表名称 |
| `recordCandidate` | 同时写入一条 `accepted` 状态的 relationship_candidates 行 |

---

## 示例：注册一张表 {: #example-registering-a-table }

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

## 示例：创建一条 RLS 规则 {: #example-creating-an-rls-rule }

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
