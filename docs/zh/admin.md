# Admin API

Admin API 是一个 Strawberry GraphQL 终结点，位于 `POST /admin/graphql`。它需要超级用户或管理员角色，并且与数据 GraphQL 终结点是分开的。

## 身份验证 {: #authentication }

使用 Provisa 的标准身份验证提供程序，在 `Authorization` 标头中传递您的凭据：

```yaml
Authorization: Bearer <token>
```

管理员访问权限由分配给角色的 `admin` 功能所控制。

### 个人访问令牌 {: #personal-access-tokens }

凡是接受 bearer 令牌的地方都接受个人访问令牌，本端点也不例外。你自己签发和吊销自己的令牌，因为令牌是持有者本人的凭据。所以它位于管理界面中你的用户资料页，与退出组织、删除账户并列。管理员从不代他人签发令牌。

| 路由 | 作用 |
| ------- | -------- |
| `POST /auth/tokens` | 为调用者签发一个令牌。请求体：`name`、`scopes`（令牌可以代为行事的角色，至少一个），以及可选的 `expires_in_days`（1–366）。响应是密钥唯一一次出现的地方 |
| `GET /auth/tokens` | 调用者在本组织中的有效令牌：显示前缀、名称、生命周期时间戳，以及用于吊销的令牌标识哈希。绝不返回可用凭据 |
| `DELETE /auth/tokens/{token_hash}` | 吊销调用者的某个令牌。若不属于调用者或已被吊销则返回 404 |

令牌的 `scopes` 是角色名称。每一个都必须是您在签发时持有的角色；您不持有的范围会被拒绝并记录为安全事件，没有任何范围的令牌不会被签发。令牌只能以您仍持有的范围行事，在每种协议上都是如此：它永远不会触及您的其他角色，而您失去角色所对应的范围，则该范围会停止生效。吊销也会隐式发生：移除用户在某组织中的成员资格会吊销其针对该组织的所有令牌。凭据本身参见[安全模型](security.md#personal-access-tokens)。

## 功能 {: #capabilities }

### 配置管理 {: #config-management }

下载当前正在运行的配置：

```http
GET /admin/config
```

以 YAML 文件形式返回完整的 `config.yaml`。上传新配置：

```http
PUT /admin/config
```

Provisa 会验证 YAML、重新加载目录，并重新生成架构 (Schema)。更改会[在传播间隔内](environments.md#changing-the-model-of-a-running-server)到达正在运行的服务器的每个 worker。在生产环境中，请[部署更改并重启](environments.md#changing-a-production-model)。

### 运行时设置 {: #runtime-settings }

在不编辑配置文件的情况下读取和写入运行时平台设置：

```http
GET  /admin/settings
PUT  /admin/settings
```

设置范围涵盖大结果重定向、默认采样和行数限制、响应缓存的 TTL、命名约定、关联外键的自动追踪、物化存储的 DSN、联邦引擎内存（`jvm_heap_gb`、`query_max_memory`、`query_max_memory_per_node`、`query_max_total_memory`、`fault_tolerant_execution`、`fault_tolerant_task_memory`、`exchange_spool_dir`），以及整个 OpenTelemetry 追踪管道的调优范围。远程 GraphQL 遍历限制以及暖层/读取缓存设置也已提供。

**连接器服务器**卡片为每个有随附服务器的连接器（File Crawler、SharePoint、Salesforce、ServiceNow、Cloud Inventory、Splunk、AskAmerica）命名一个文件夹，其中存放为该主机构建的服务器程序包（`connectors.<connector>.bundle_dir`，环境变量 `PROVISA_PGWIRE_BUNDLE_<CONNECTOR>`）。为空时，连接器服务器从固定的 `simpleishard-llc/calcite` release 获取。已设置时，文件夹按原样使用：其启动程序必须位于 `bin/pgwire-<connector>`；没有该启动程序的文件夹会阻止连接器服务器启动，并报错指出该设置 — release 不会在其位置被获取。该设置在每次连接器服务器启动时读取。

**JSON 中的十进制数。** Admin → Settings 的 **Responses** 卡片上的 `responses.exact_decimals` 决定十进制数在 JSON 应答中如何书写。它默认关闭。

| `responses.exact_decimals` | 保存 12.5 的 `numeric(10,2)` | 客户端怎么做 |
| --- | --- | --- |
| 关闭 | `12.50` | 把它作为数字读取。像 JavaScript 那样以 double 读取数字的客户端，会在大约 15 位数字之后舍入。 |
| 开启 | `"12.50"` | 读取精确的数字，并在需要数字的地方转换该字符串。 |

两种方式下的数字相同：都是 PostgreSQL 所写的数字，带有列标度的零，没有指数。`NaN` 和无穷大在两种方式下都是字符串。这种形式适用于 GraphQL、`/data/sql`、通过 HTTP 的 Cypher、REST、JSON:API 和事件流，既适用于顶层，也适用于嵌套的对象和列表内部。设置关闭时，GraphQL 模式和 OpenAPI 文档把十进制数声明为 `Float` 或 `number`，开启时声明为 `String` 或 `string`，因此更改之后需要重新生成由它们生成的客户端。

以下内容保留自己的形式：

- OData 和 RDF 书写其标准规定的形式。
- gRPC、Bolt、Arrow Flight 和 pgwire 不以 JSON 应答，也没有变化。
- 由您自己的 SQL 构建的 JSON（`to_json`、`json_build_object`、`json_agg`）是 PostgreSQL 的 JSON。
- 设置关闭时，MCP 工具结果把十进制数写成与它最接近的 double。
- Cypher 查询整体返回的节点或关系（`RETURN n`），在两种方式下都把其属性写成数字。`RETURN n.amount` 遵循该设置。

更改适用于下一个请求，在一种值下缓存的应答绝不会在另一种值下给出。Admin → Settings 会要求您确认。在没有人登录的地方（`auth.provider: none`），请在配置文件中或用 `PROVISA_EXACT_DECIMALS` 设置它：

```yaml
server:
  responses:
    exact_decimals: true
```

安全姿态 `security.mode`（`standard` | `high`）在重启时生效：

```http
GET  /admin/security
PUT  /admin/security
```

AI 模型分配、嵌入与向量模型注册表以及 NL 速率限制从下一个请求起生效，无需重启：

```http
GET  /admin/ai-models
PUT  /admin/ai-models
```

**Hugging Face hub 地址。** `embedding.hub_endpoint` 指定下载本地嵌入模型所用的 Hugging Face hub。它的默认值是 `https://huggingface.co`。在防火墙之后，请把它设置为您网络内部的镜像。它位于 Admin → Settings 的 Network and TLS 卡片上，您也可以用 `HF_ENDPOINT` 环境变量，或在配置文件的 `embedding.hub_endpoint` 下设置它：

```yaml
embedding:
  hub_endpoint: https://hf-mirror.internal.example.com
```

在 Admin → Settings 中保存的值优先于 `HF_ENDPOINT`，后者优先于配置文件。该设置在每次下载模型时读取，因此更改会在下一次下载时生效，无需重启。已下载并加载的模型在服务器运行期间不会再次获取。

**缺少其库的模型会使启动停止。** 每个安装都带有 sentence-transformers，即 `huggingface` 嵌入模型所运行的库。没有它时，在 `vector_models` 中注册了 `huggingface` 模型的配置文件会使启动停止，错误会指明该模型：

```text
The embedding model sentence-transformers/all-MiniLM-L6-v2 uses the huggingface provider, which needs the vector extra (module sentence_transformers is not installed): pip install 'provisa[vector]'.
```

请安装它所指明的 extra，在 Linux 上加上 `--extra-index-url https://download.pytorch.org/whl/cpu`，或者从 `vector_models` 中移除该模型。无论该模型是否启用，这项检查都会运行。

管理员加密选项卡会实时从加密注册表获取其提供程序列表；不可用的提供程序会显示，但不可选择。

`GET`/`HEAD /health` 和 `GET /setup/status` 从不要求认证。即使配置了认证提供方，它们也跳过 `Authorization: Bearer` 要求。

### 联邦引擎 {: #federation-engine }

读取或更改本部署所使用的引擎：

```http
GET  /admin/federation-engine
PUT  /admin/federation-engine
```

`GET` 返回当前生效的引擎键，以及它所需的配置字段。`PUT` 接受包含 `engine`（引擎键）及任意引擎专属字段的请求体；该选择会持久化到平台配置，并在下次服务重启时绑定。

### 关联编辑器 {: #relationship-editor }

列出关联：

```graphql
query {
  relationships {
    id
    sourceTableId
    targetTableId
    sourceColumn
    targetColumn
    cardinality
    materialize
  }
}
```

创建关系。已存在的 id 会被拒绝；关系通过 `updateRelationship` 修改，它接受相同的输入：

```graphql
mutation {
  createRelationship(input: {
    id: "orders-to-customers"
    sourceTableId: "orders"
    targetTableId: "customers"
    sourceColumn: "customer_id"
    targetColumn: "id"
    cardinality: "many_to_one"
  }) {
    success
  }
}
```

声明一个由联结表支撑的关系：

```graphql
mutation {
  createRelationship(input: {
    id: "pets-bonded-pair"
    sourceTableId: "pets"
    targetTableId: "pets"
    sourceColumn: "id"
    targetColumn: "id"
    cardinality: "one-to-many"
    viaTable: "pet_companions"
    viaSourceColumn: "pet_id"
    viaTargetColumn: "companion_pet_id"
    viaTypeColumn: "companion_type"
    viaTypeValue: "bonded pair"
    viaLabelSource: "column"
  }) {
    success
  }
}
```

关联表由你声明为边，Provisa 从不自动发现。`viaTable` 指定一张已注册的表。它的两个键列承载这条边，其余每一列都成为该关系的属性，可以像任何字段一样过滤。`viaTypeColumn` / `viaTypeValue` 把一张连接表拆分成多种边类型。例如，`pet_companions` 中 `companion_type` 为 `bonded pair`、`littermate` 或 `shares enclosure` 的行，会在同一对表之间形成三个不同的关系。

`viaLabelSource` 指定对外名称从哪里来，Cypher 拿到的每种形式都是大写加下划线。`column` 使用 `viaTypeValue`（`BONDED_PAIR`），`table` 使用连接表自己的名称（`PET_COMPANIONS`），`fixed` 使用声明的 `alias`。这样声明的连接表是一条边。Provisa 会把它从节点标签中去掉，所以它永远不会以节点标签块出现在图界面中。

用代码解析器关联两张表。代码 `@query` 决定哪些行匹配（参见[代码解析器](code-sources.md#code-resolvers)）。Provisa 保留匹配结果的物化视图、通过它的联结关系（Cypher 的边），以及进出它的两个普通关系（GraphQL 的层级），并把它们作为一个整体保存、更改和停用：

```graphql
mutation {
  createCodeResolver(input: {
    id: "store_regions"
    resolver: "stores_in_regions"
    sourceTable: "stores"
    sourceColumn: "id"
    sourceMatch: "store_id"
    targetTable: "regions"
    targetColumn: "id"
    targetMatch: "region_id"
  }) {
    success
    message
  }
}
```

`updateCodeResolver` 接受相同的输入并更改该集合。`retireCodeResolver(id: "store_regions")` 会停用该视图及其三个关系。`codeResolvers` 列出正在使用的集合。集合中的每个关系都在 `codeResolver` 中带有其 id，而 `updateRelationship`、`deleteRelationship`、`updateTable`、`deleteTable` 和 `setTableDraft` 会拒绝集合中的对象，并指明它。

### 关系发现 {: #relationship-discovery }

Relationships 页面上的发现对话框会根据您的表的列名和外键声明找出结构上的联结候选项，然后按证据强度对它们排序。可以在某个域、某张表或整个资产范围内运行。

一次运行会处理它在所选域内找到的每一对列。每一对都会得到应答并被评分。唯一被排除的是已经注册为关系的列对，以及先前某次运行标记为不再推荐的列对。没有其他规则会把一对列从结果中剔除。

每一行显示四个数字。键匹配是键值重叠：一个列的不同值中，在另一个列中找到的比例。这一度量对每一对运行一次受治理的查询，经由 Provisa 的访问管道。您的角色的行规则、脱敏和涂黑都会适用。对于这些候选查询，只有“联结必须遵循已批准关系”的检查被免除，因为候选列对还没有关系。其表您的角色无法读取的列对不会被评分，并会说明原因；它不会中止其余的运行。

置信度是模型自己的评分，当模型没有指明该列对时为空。Jev 是 Jev 的重新评分，未配置 Jev 密钥时为空。得分是一个列对所拥有的各数字的几何平均值，因此来自模型或 Jev 的强烈否定会拉低很强的键匹配。仅得分就决定列表顺序，并决定哪些行一开始被勾选为接受。有两类行从不一开始被勾选：仅凭键匹配评分的行，以及很可能是巧合的行（两个列都是各自表的整数 id（`id` 或 `<table>_id`）、读取到的每个值都不同，且模型没有指明该列对）。两张 id 都从 1 开始递增的表会以这种方式重叠，而它们之间并无任何关系。

结果是一个标准列表。默认情况下，它显示得分为 10% 或以上的列对，并且从得分、基数到匹配的列名，每一列都有自己的过滤器。更改得分阈值或任何其他过滤器即可细化视图。每一行显示证据所发现的内容；数据管家接受候选项以将其注册为关系，或拒绝它，使其不再出现在以后的运行中。

**范围。** 发现在域过滤器中当前选中的域内进行。它检查什么、提议什么，都限于这些域。

**API。** 启动一次运行：

```bash
curl -X POST http://localhost:8001/admin/discover/relationships \
  -H "Content-Type: application/json" \
  -d '{"scope": "domain", "domain_id": "sales", "kinds": ["foreign_keys", "semantics"]}'
```

接受候选项：

```bash
curl -X POST http://localhost:8001/admin/discover/candidates/{id}/accept \
  -H "Content-Type: application/json" \
  -d '{"name": "orders_to_customers"}'
```

### 架构内省 {: #schema-introspection }

浏览所有数据源中已发布的表：

```graphql
query {
  tables {
    id
    sourceId
    columns {
      columnName
      unmaskedTo
    }
    writeGrants {
      role
      operation
      columns
      rows
      check
      presets { column source name value }
    }
  }
}
```

### 列依赖检查 {: #column-dependency-check }

在保存会重命名某列的 SQL 别名或删除某列的表编辑之前，先查询还有哪些内容引用了它：

```graphql
query {
  columnDependents(tableId: "42", renamed: ["order_total"], removed: ["legacy_code"]) {
    columnName
    dependents { kind name detail breaksOn }
  }
}
```

重命名别名会破坏所有基于对外名称编写的制品：视图、MV、指标表达式、RLS 谓词和 DQ 契约。删除列除了破坏这些之外，还会破坏存储物理 `column_name` 的制品，即关系、术语表绑定和标签分配。`breaksOn` 会说明是哪一种。“表”页面在保存时运行这项检查，并以提示对话框显示结果。[血缘](lineage.md) 说明了查询覆盖什么、不能覆盖什么。

### 视图管理 {: #view-management }

注册物化视图：

```graphql
mutation {
  registerTable(input: {
    viewSql: "SELECT o.id, o.amount, c.name FROM orders o JOIN customers c ON o.customer_id = c.id"
    mvRefreshInterval: 300
    materialize: true
  }) {
    success
  }
}
```

触发手动刷新：

```graphql
mutation {
  refreshMv(mvId: "orders-with-customers") {
    success
  }
}
```

### 图数据源注册 {: #graph-source-registration }

用管理 GraphQL API 注册 Neo4j 或 SPARQL 数据源及其表，与 Sources 表单和 Register Table 表单的做法相同。每张表都带有产生其行的查询。

**Neo4j：**

```graphql
# 1. Register the Neo4j source
mutation {
  createSource(input: {
    id: "graph"
    type: "neo4j"
    host: "neo4j"
    port: 7473
    database: "neo4j"
    username: "reader"
    password: "${secret:graph_password}"
    federationHintsJson: "{\"use_https\": \"true\"}"
    cacheTtl: 300
  }) {
    success
    message
  }
}
```

`use_https` 是表单上的 HTTPS 复选框。省略它时，请求及其携带的凭据会通过普通 http 传输。在配置中声明的数据源可以在 `federation_hints` 下接受它，或以 `https://` 地址作为 `base_url`，但不能两者都用。

```graphql
# 2. Preview a Cypher query (validates scalar projections)
query {
  neo4jPreview(
    sourceId: "graph"
    cypher: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
  ) {
    rows
    columns { name dataType }
    error
  }
}
```

```graphql
# 3. Register a table
mutation {
  registerTable(input: {
    sourceId: "graph"
    domainId: "people"
    schemaName: "neo4j"
    tableName: "people"
    queryTemplate: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
    cacheTtl: 300
    columns: [
      { name: "name", dataType: "text", visibleTo: ["analyst"] }
      { name: "age", dataType: "integer", visibleTo: ["analyst"] }
    ]
  }) {
    success
    message
  }
}
```

**SPARQL：** 相同的调用，使用 `type: "sparql"`，以终结点 URL 作为 `host`，以 `SELECT` 查询作为表的 `queryTemplate`。它的预览是 `sparqlPreview(sourceId, query)`。

更改地址或凭据的 `updateSource` 会让该数据源上已注册的每张表随之移动。没有任何表需要重新注册。

注册完成后，表会出现在 GraphQL 架构中，并可像任何其他数据源一样进行查询。

### Hasura / DDN 导入 {: #hasura-ddn-import }

通过管理界面（管理 → 迁移）或 API 把现有的 Hasura v2 或 Hasura DDN 项目转换为 Provisa 配置，在你批准之前不会有任何内容落库。

```http
POST /admin/import/hasura/preview
POST /admin/import/hasura/apply
```

**预览**会转换上传的归档文件，并返回建议的 `config_yaml`、一份警告列表，以及所发现内容的摘要（数据源、域、表、列、角色、关联和 RLS 的数量）。不会向租户数据库写入任何内容。请求体：

```json
{
  "filename": "my-hasura-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` 可为 `"auto"`（从归档结构中检测）、`"hasura_v2"` 或 `"ddn"`。

**应用** 会把你审阅过（如果愿意也可编辑过）的 YAML 加载到当前操作的组织中。它走的是与 `PUT /admin/config` 相同的热重载路径。请求体：`{"config_yaml": "<yaml string>"}`。

预览绝不在服务端缓存转换后的 YAML；应用取用的是你提交的 YAML，因此所应用的内容与所审阅的完全一致。

### Apache Ossie 互通 {: #apache-ossie-interchange }

Provisa 以导入/导出边界的形式与 Apache Ossie（孵化中）互通。

```http
GET  /admin/ossie
POST /admin/ossie/import
```

**导出**（`GET /admin/ossie`）在每次请求时都从实时的受治理模型构建 Ossie YAML 文档。不做任何缓存，所以文档永远不会过时。响应为 `text/yaml`，带有 `Content-Disposition: attachment` 请求头。文档是一个模型，根部包含 `version`、`name`、`datasets`、`relationships` 和 `metrics`。表变为 `dataset` 对象，列变为 `field` 对象，关系映射为 Ossie 的 `relationship` 对象。没有任何表的模型会以 `422` 被拒绝。

**导入**（`POST /admin/ossie/import`）接受 YAML 或 JSON 格式的 Ossie 文档，并自行识别格式。它解析文档，以 JSON 对象返回拟议的表、关系和指标注册。不会注册任何东西。它只读取扁平的文档形态，把模型包在 `semantic_model` 中的文档会被拒绝。在管理界面中，审阅页面让你在发生任何更改之前接受或删减这些提议。

### 对象存储 {: #object-storage }

组织管理员读取组织的存储占用：

```http
GET  /admin/org-storage
```

`GET` 报告该组织使用了多少平台存储额度。

平台管理员为某个组织分配它自己的存储：

```http
GET  /admin/platform/orgs/{org_id}/storage
PUT  /admin/platform/orgs/{org_id}/storage
```

`PUT` 注册该组织自己的存储 DSN（静态加密）。`GET` 从不返回它。设置之后，该组织的物化会落入它自己的存储桶，不再计入平台额度。发送 `storage_url: null` 会清除它，并让该组织回到平台存储。

### 组织加密 {: #org-encryption }

设置或轮换组织的静态加密密钥：

```http
GET  /admin/org-encryption
PUT  /admin/org-encryption
```

`GET` 返回密钥的指纹、id 和来源，从不返回密钥材料。`PUT` 设置或轮换密钥。提供 `key_b64`（32 个原始字节，base64 编码）即可使用你自己的密钥；省略它则由 Provisa 生成一个。没有删除操作，因为停用最后一把密钥会让它包裹过的每个负载都无法读取。

## GraphiQL

Admin API 在浏览器中的 `GET /admin/graphql` 附带 GraphiQL。可用它浏览完整的管理员架构并试用调用。

## 管理仪表板 {: #admin-dashboard }

Admin 下的第一个页面告诉您是否有需要修复的地方，以及系统的使用情况。顶部的开关把时间段设为最近 24 小时、7 天或 30 天。

**Needs attention** 只在有事需要处理时出现。它会警告审计存储没有接收记录、有记录缺失或仍在等待写入，或者部署只有一名平台管理员。每条警告都有一个按钮，打开可以修复它的页面。

**System health** 为联邦引擎、元数据数据库、缓存、刷新物化视图的循环以及各协议各设一个磁贴。如果某个协议已停止，它的磁贴会指明是哪一个。磁贴链接到其详情，完整的表在下方。

**Model** 统计您的数据源、域、表、视图、关系、角色和行级安全规则。

**Use** 把该时间段与前一个时间段比较：

| 卡片 | 显示的内容 |
| --- | --- |
| 查询 | 运行了多少条语句，每小时一根柱 |
| 缓存命中率 | 可缓存的读取中由缓存应答的比例，以及最常未命中的查询 |
| 第 95 百分位的查询时间 | 95% 的语句在多长时间内完成，以及最慢的数据源 |

这些数字来自查询审计日志。该日志关闭时没有可统计的内容，卡片会说明这一点。读取它们需要 `observability` 权限，程序可以从 `GET /admin/dashboard/usage?period=7d` 获取它们。

## ops 域管理视图 {: #ops-domain-management-views }

每次安装都会在内置的 `ops` 领域中植入八个 SQL 视图。它们把查询审计日志以受治理表的形式公开。你可以通过 SQL（pgwire）、GraphQL 和 Cypher 查询它们，适用的领域访问、RLS 和脱敏规则与任何业务表相同。

植入时会把 `org_admin` 设为 ops 域的管家，因此该域绝不会在 `stale_metadata` 中显示为治理缺口。

| 视图 | 回答什么问题 |
| --- | --- |
| `usage_ranking` | 每个已注册表的查询次数与去重用户数；无人访问的表会浮现为退役候选 |
| `deprecated_usage` | 对带 `deprecated` 标签的表或列的每一次访问——阻碍安全移除的活跃消费方 |
| `pii_access` | 对带 `pii` 标签的表或列的每一次访问：谁查询的、以何角色、经由哪个接口 |
| `policy_denials` | 治理拒绝的所有访问尝试（HTTP 401/403） |
| `surface_mix` | 按协议接口（SQL、GraphQL、Cypher、gRPC 等）统计的每日查询次数与去重用户数 |
| `query_health` | 按接口统计的每日错误数与平均/最大延迟 |
| `stale_metadata` | 缺少描述的表与列；缺少管家的域 |
| `join_hotspots` | 最常被一起查询的表对——物化或缓存的候选 |

粒度止于表级。审计日志记录 `table_ids`，不记录查询读取的具体列。查询文本经过加密，不出现在这里的任何视图中；只有经授权的管理员解密路径才能读取它。

角色需要 `ops` 域的访问权限，这些视图才可见。授予方式与授予任何其他域的访问权限相同。

```sql
-- Which tables have never been queried?
SELECT table_name, domain_id
FROM ops.usage_ranking
WHERE query_count = 0;

-- Who accessed PII-tagged data in the last 7 days?
SELECT user_id, role_id, source, pii_column, logged_at
FROM ops.pii_access
WHERE logged_at >= CURRENT_DATE - INTERVAL '7 days'
ORDER BY logged_at DESC;

-- Where does traffic originate by protocol?
SELECT source, day, query_count, distinct_users
FROM ops.surface_mix
ORDER BY day DESC, query_count DESC;
```

由于这些视图是受治理表，你也可以用 GraphQL 或 Cypher 编写同样的查询。

## 报表查看器 {: #reports-viewer }

报表查看器位于 `/admin/reports`。没有 `observability` 功能的角色无法访问它。

左侧面板列出 `ops` 域中每个已注册的表，按别名排序。 八个植入的管理视图会自动出现在那里。点击任一报表即可在右侧的受治理数据查看器中加载它。

**添加自定义报表。** “Add report”按钮会打开一个对话框，你在其中填写名称、可选的描述和一条 SELECT 语句。保存后，该视图会作为受治理的派生表注册到 `ops` 领域中。它会进入目录、受访问控制，并可通过所有接口查询，与预置视图并列。

**删除。**垃圾桶图标仅对自定义报表显示。植入的管理视图无法从此接口删除。

### 标签的用途 {: #what-tags-are-for }

标签是应用到模型对象上的命名标记，对象可以是数据源、域、表、列、关系、命令、命令输出列、数据产品、术语表条目、行规则、角色、指标或智能体，也可以是库文档或其中的一个章节。它记录该对象承担什么义务、由谁负责以及处于什么状态。每次分配都可以带有原因、所引用的政策章节、到期时间和参数。

**临时工作流。** 工作流标签是一组有序的步骤，每个步骤带有一个负责人。把标签分配给对象会使该对象处于第一步。负责人完成它后，对象移到下一步。各步骤会记录谁在何时执行以及一条备注，因此历史就是该工作流的审计轨迹。例如：一个 `pending-steward-review` 工作流有两个步骤，先 `open` 后 `reviewed`。把它应用到每张缺少域所有者的表上。Tags 报告会显示每张表所处的当前步骤，并标出逾期的表。

**政策可追溯性。** 标签的定义可以引用证明该标签存在理由的库文档章节，每次分配也可以引用该标签为何属于某个特定对象。当被引用章节的文本在引用之后发生变化时，该引用会被标记为需要审查。例如：一个 `customer-data` 治理标签，其定义引用了您的数据分类政策的 2.1 节。把它分配给 `customers.email`。当 2.1 节被修订时，`meta.tag_citations` 会把该引用标记为 `drifted`，而 `meta.policy_coverage` 会列出属于该政策条款的每个列和表。

**开发状态。** 标签是可查询的数据。在其术语表条目缺失的列上，一个 `needs-docs` 生命周期标签会与其他每个标签分配一起出现在 `tags_report` 中。可以用 SQL 查询它，询问 Polly，或在 Cypher 浏览器中从表出发走到它。

**按标签查找表。** 在 Tables 和 Views 页面的过滤框中输入 `tag:NAME`，可列出带有某个标签的表：`tag:fact`、`tag:entity_links`、`tag:pii`。Provisa 派生的标签和人们分配的标签都会匹配，无论在表上还是在它的任意列上。在前面加上 `-` 可排除这些表，在两项之间加上 `or` 可接受其中任意一项。过滤框旁边的标签菜单会替您写出这段文本。选择一个标签即可添加它，再次选择即可移除。**Not generated** 会添加 `-tag:entity_links -tag:library`，从而排除 Provisa 生成的视图。

### Tags 报告 {: #tags-report }

使用 `tags_report` 监控工作流进度、跟踪开发状态，并找出缺少必需标签或引用已漂移的对象。

`tags_report` 为每个对象上的每个标签提供一行。对于标签所适用类型的对象，缺少的每个必需标签也各有一行。Polly 和 MCP 客户端从元表 `meta.tag_instances` 读取同样的行。该报告涵盖有人分配的标签、列从其术语表条目继承的标签、Provisa 根据对象注册状态派生的标签，以及它们每一个所引用的库章节。其中不包含证明、关卡和每个标签背后的人，并且只显示当前状态。

每一行带有对象的类型、id、域和所有者。它的名称来自最近一次模型构建的名称表，对于该表不命名的类型（例如角色）则为空。这一行还带有标签的定义、标签是否必需，以及其分配是否必须引用库章节。已分配的行还会加上参数、原因、到期时间、用途、审查日期，以及谁在何时分配了它。

`via` 列说明标签是如何到达对象上的。`assigned` 表示有人把它放在那里。`inherited` 表示该列的术语表条目带有它。`derived` 表示 Provisa 根据对象的注册状态计算出它，就像对 `fact` 那样。`missing` 标记对象缺少的必需标签。

Provisa 在您每次读取报告时计算引用列和状态，并不存储其中任何一项。`citations_broken` 统计已不存在的被引用章节。`citations_drifted` 统计文本在被引用之后发生变化的章节。当标签要求引用而分配没有引用时，`citation_missing` 为 true。到期日期过去后，`expired` 为 true。带有其中任何一项的行、`missing` 行，或其标签定义引用了已变化章节的行，状态为 `needs attention`，`status_reason` 列出原因。其他每一行都是 `clean`。

只有当标签管理页面会向您显示该分配时，您才会看到一行。表、列、关系、命令、数据产品或行规则上的标签，需要该对象所涉及的每个域。域上的标签需要该域。数据源上的标签，如果数据源指定了允许的域，则需要其中一个。术语表条目或库文档上的标签，按该条目或文档的读取方式读取。行规则上的标签还需要 `access_config` 权利。角色上的标签需要 `user_management`，除非该角色是您自己的。指标上的标签需要指标的角色列表中包含您的角色。

按 `base_tag_id` 分组可查看每个标签的质量，按 `domain_id` 或 `object_key` 分组可查看那里有什么需要关注。

### 库文档的读取者 {: #readers-of-a-library-document }

文档的读取者是读取它的域。读取其中某个域的角色会读取该文档并从中取用。“整个组织”单独列出。

在文档的详情页上，Readers 选择器只提供您持有表注册权利的域。在那里更改集合并保存，编辑会立即生效。

需要该集合之外的域？选择 **Request a change of readers**，并选出文档应有的完整集合。该请求会发送给组织管理员，并出现在 Requests 页面上。管理员批准后，新的集合会应用到同一份文档，其 id 保持不变。

### 标签、库章节与对象 {: #tags-library-sections-and-objects }

查询这四个视图，可追溯哪些政策章节管辖哪些对象，并在文档被修订之后找出哪些引用需要关注。

四张元表把参考库连接到模型。您可以像查询任何其他元表一样通过 SQL、GraphQL 或 Cypher 查询它们，Polly 和 MCP 客户端也以同样的方式读取它们。

`meta.library_documents` 每份库文档一行：其标题、来源、状态以及读取它的域。

`meta.tag_citations` 对库文档或章节的每次引用一行。当标签的定义引用该处时，`citer` 为 `definition`；当标签对某个对象的分配引用它时，则为 `assignment`。分配的行会像 `tag_instances` 那样指明对象。`state` 为 `current`、章节文本在被引用之后发生变化时的 `drifted`，或章节或文档已不存在时的 `broken`。除 `current` 之外的任何状态，`needs_review` 都为 true。

`meta.section_tags` 对文档上或其某个章节上的每个标签一行。当标签在整份文档上时，`section_heading` 和 `section_page` 为空。该行带有分配的原因、到期时间、用途和审查日期。

`meta.policy_coverage` 对从文档或章节到对象的每条路径一行。`link` 列说明路径如何延伸：

| `link` | 路径 |
|---|---|
| `shared tag` | 章节带有对象也带有的某个标签。 |
| `tag cites it` | 对象所带标签的定义引用了该章节。 |
| `assignment cites it` | 对象对该标签的分配引用了该章节。 |

每个覆盖行都会像 `tag_instances` 那样，按类型、键、id、名称、域和表来指明对象，并用 `via` 说明标签是如何到达对象上的。引用的路径还会在 `citation_state` 中带有该引用的状态。

只有在您读取该文档的地方，您才会看到该文档及与它有关的任何行。指明对象的行还要求您按 tags 报告所用的规则读取该对象上的标签。对标签定义的引用，只需要该文档。

找出与文档 12 相关的列：

```sql
SELECT DISTINCT object_name, column_key, link, section_heading
FROM meta.policy_coverage
WHERE document_id = 12 AND object_kind = 'column'
ORDER BY object_name, column_key;
```

找出其定义引用了已变化章节的标签：

```sql
SELECT tag_id, document_title, section_heading, section_page, state
FROM meta.tag_citations
WHERE citer = 'definition' AND state <> 'current';
```

在 GraphQL 和 Cypher 中，文档可以到达其覆盖行、章节标签和引用，而其中每一个都可以回到该文档。覆盖行和引用还可以到达其 `tag_instances` 行、其标签，以及该对象所是或所属的已注册表和列。因此您可以从文档走到它的覆盖，再走到每个列。带标签的章节可以到达从它覆盖的对象。表、列和标签实例可以到达覆盖它们的路径。

SQL 中同样的遍历：

```sql
SELECT DISTINCT c.column_key, p.link
FROM meta.library_documents d
JOIN meta.policy_coverage p ON p.document_id = d.id
JOIN meta.table_columns c ON c.column_key = p.column_key
WHERE d.title = 'Privacy policy';
```

## 表预览 {: #table-preview }

展开 Tables 页面上的任意表行。**Identity** 部分会为该表所暴露的每个查询接口显示一个链接，使用您在数据产品的 Access 部分和关系详情面板中看到的图标。每个链接都会打开该接口的 Explore 编辑器，其中带有一个针对该表的、可直接运行的查询，带行数上限，并使用该角色所见的名称。表未暴露的接口不显示链接。

**预览**按钮会打开一个宽度为 90% 的模态框，显示该表的实时受治理数据。

以 API 为后端且带有必填路径参数的表会阻止预览，直到提供这些值。内嵌表单会在首次查询运行前收集每个必填参数；可选查询参数出现在同一表单中。

## 受治理数据查看器 {: #governed-data-viewer }

同一个查看器组件同时驱动预览模态框和报表查看器。两种场景下行为一致。

**服务端分页。**每一页都是独立的受治理 `SELECT *`，带 `LIMIT 101 OFFSET n`。每页显示 100 行；第 101 行用于判断是否还有更多。完整数据集绝不会加载到浏览器中。

**筛选与排序下推到数据源。** 每个列标题都有一个筛选输入框。筛选词会变成 `WHERE LOWER(CAST(col AS VARCHAR)) LIKE LOWER('%term%')` 谓词，点击排序会生成 `ORDER BY` 子句。两者都在数据库中执行。对十亿行的表筛选会扫描数据源，范围从不局限于你眼前那一页的 100 行。

**多级分组。**每个列标题上的图层图标会把该列加入分组。分组列排在 `ORDER BY` 最前，因此即使跨页，组成员也会与其组标题落在同一页。主键列会追加在末尾，作为稳定的决胜条件。 组标题行可折叠；折叠会隐藏成员而不发出新查询。

**选择会保留。**筛选、排序和分组设置保存在 `localStorage` 的 `provisa.grid.table:<domain>.<table>` 下，下次访问时恢复。

**导出。**把当前页下载为 CSV，或以制表符分隔的文本复制到剪贴板。导出仅覆盖可见页。
