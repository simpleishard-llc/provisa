# 数据产品 {: #data-products }

数据产品是一组具名的、有归属方的表束，被一起发布以供消费。这是目录向消费者暴露的单位：某个域已声明就绪的一组经过整理的表。字段遵循 ODPS（Open Data Product Standard）词汇体系，前提是 Provisa 已经拥有相应的权威来源。

## 域归属规则 {: #domain-ownership-rule }

每个数据产品都恰好归属于一个域（`domain_id` 是必填字段）。只有当一张表与某个数据产品共享相同的 `domain_id` 时，该表才能加入该数据产品。UI 会将表选择器限定在该产品所属的域内；保存产品成员时，如果成员所属的域与该产品所属的域不匹配，后端会拒绝。

需要来自另一个域的数据的产品，必须先将该数据以域视图的形式引入，然后再将该视图作为成员纳入。

## 输出端口 {: #output-ports }

被分配为某个数据产品成员的表和命令是它的**输出端口**，也就是消费者所看到的可查询界面。成员关系是多对多的：一张表、视图或命令可以属于其域中任意数量的产品，一个产品也可以有任意数量的成员。成员只能在产品上添加和移除：通过 `setDataProductMembers` 变更（或配置中产品的 `tables` 和 `commands` 列表）。表自己的页面以只读方式列出它所属的产品。

## 供应方案（Offer） {: #offers }

对数据产品的访问通过 offer（供应方案）进行。产品从一个 offer 开始，即 `default`：`viewer` 角色、完整数据、附带数据质量结果、不含画像。它没有标记为开放。其他任何 offer 都由所有者添加。

每个 offer 包含：

| 字段 | 说明 |
| --- | --- |
| `name` | 在产品内唯一 |
| `role_id` | 接受该 offer 所授予的角色。它必须是所有者可以授予的角色：所有者的 `roles` 权利列表可达的角色，通过其所扮演的、持有 `assign_entitlements` 或 `user_management` 的角色得到。保存任何其他角色都会被拒绝 |
| `data_level` | `full`（产品的数据集）、`sample`（在 `sample_views` 中命名的一个或多个现有数据集视图，它们合起来读取每个数据集，且不读取其他任何内容）或 `synthetic`（每个数据集都必须有画像器） |
| `dq_results` | 是否包含产品的数据质量结果 |
| `profiles` | 是否包含数据集的画像。synthetic offer 没有画像 |
| `open` | 仅当数据本来就是公开的才允许：该角色是组织中每个角色都继承的角色，它读取每个数据集，并且它的任何授权都没有遗漏数据集。否则把 offer 标记为开放会被拒绝，并指明哪些内容不是公开的。开放的 offer 不需要申请：API 为它报告 `query_now` |
| `duration_days` | 接受后所授予内容的持续时间；无则表示没有结束时间 |

产品的数据集是它的成员表和视图。产品拥有的检查器表保存其数据质量结果，它不是数据集。

### 申请（Bid） {: #bids }

已登录的申请者针对某个 offer 提出申请（bid）并说明目的。Provisa 不决定该申请：申请会触发出站请求钩子，由接收它的一方决定。如果申请之后 offer 发生了变化，接受会被拒绝，申请者需重新提出申请。拒绝时须说明理由。申请者可以撤回待处理的申请，或取消已被接受的申请；二者都属于取消，通过同一个钩子发送。

### 请求钩子 {: #request-hooks }

组织的请求钩子由一个 URL 和一个密钥组成，通过 `PUT /admin/data-products/request-hook` 设置。密钥按您输入的方式存储，可以是一个值，也可以是 `${secret:NAME}` 这样的引用，并在使用时解析，与任何其他凭据相同。响应只说明密钥是否已设置，从不返回密钥。每个请求都以 JSON 形式发送到它，在 `X-Provisa-Signature` 中签名（`sha256=` 加上以该密钥对请求体计算的 HMAC-SHA256 十六进制值），并以其 id 作为 `Idempotency-Key`：

```json
{"id": "…", "kind": "bid", "requester": "u1", "product": "c360",
 "offer": {"name": "default", "role": "viewer", "data_level": "full", "sample_views": [],
           "dq_results": true, "profiles": false, "duration_days": null},
 "contracts": {"sales.orders": "1.0.0"}, "purpose": "churn study"}
```

取消请求会带有该申请的条款和 `purpose`、`"kind": "cancel"`、其自身的 `reason`，以及在 `cancels` 中它所取消的请求的 id。

未配置钩子、也没有标识提供程序持有访问权限时，请求会进入产品自己的队列：所有者角色在那里接受或拒绝它，取消则立即生效。当标识提供程序持有访问权限（`auth.assignments_source: claims`）时，未配置钩子的请求会被拒绝。

决定通过 `POST /admin/data-products/decisions` 返回：`request_id`、`outcome`（`accepted` 或 `declined`）、`decider`、`decided_at`，拒绝时还有 `reason`。调用方已登录，并以其自身身份、作为产品的所有者角色做出决定。当决定与任何待处理请求都不匹配，或决定者不能授予该 offer 的角色时，决定会被拒绝。同一个决定再次发送时，会以请求当前的状态应答。

当由 Provisa 持有访问权限时，被接受的申请就是对所申请内容的一次普通管理员授权，归属于决定者。它会分配该角色，或重新授予申请者已持有的角色，并为该角色在申请者的 `tables` 权利列表中添加条目：各数据集（对于 sample，只是视图，绝不是其下的表），以及 offer 包含时的数据质量结果和画像。原本不持有该角色的申请者获授的是缩小到这些条目的角色。

带有期限时，这些条目在期限之后结束，接受所产生的角色授权也一样。再次授予的角色，在授予它的各个到期时间中以最晚者为准结束，且没有哪个结束时间晚于任何日期。offer 的摘要会说明接受它会造成的任何延长，例如“将您的 viewer 角色从 2026 年 11 月 21 日延长至无结束日期”。

被接受的取消会移除仅由该申请的授权所添加的内容：其条目及其到期时间，以及授权所创建的角色。它不会恢复被延长的日期。当标识提供程序持有访问权限时，决定只会更新请求的状态。

数据不再公开的开放 offer 会被列出以供审查（`review`）。目前接受 synthetic offer 会被拒绝，因为还没有任何读取为角色提供产品的合成数据。

### 角色请求和列请求 {: #role-and-column-requests }

在 **Admin > Requests** 中，**Request access** 用一个表单请求新角色、读取列，或两者兼有。请求者可以指定的列，就是目录向其列出的那些列。

- 对新角色的请求会发给 `user_management` 的持有者。接受请求会创建该角色并把它分配给请求者。在被授予列之前，该角色不能读取任何内容。
- 对列的请求会发给这些列所属域的数据管家，每个域一个请求。接受请求会把该角色加入这些列的读取者。没有数据管家的域会被拒绝。
- 与新角色一起发送的列请求会被搁置，直到该角色被接受。拒绝或撤回角色请求会使它们终止。

配置了请求钩子时，两者会分别以 `"kind": "role"` 和 `"kind": "columns"` 发送给它，其决定通过同一个决定终结点返回。被搁置的请求在解除搁置时发送。

决定列请求或申购的人可以看到其角色的影响范围：拥有该角色的人，以及分配它的规则。他们可以因为角色范围过宽而拒绝。随后会向请求者提供一个已填好相同列的角色请求。

## 合约 {: #contracts }

合约由 offer 派生。对于每个 offer，每个数据集有一份 ODCS 合约，即应用于该数据集的 offer 条款：

- 其架构是该 offer 的角色所读到的数据集的列：角色不读取的列被省略，被脱敏的列会注明为已脱敏；
- 其行规则以文字陈述（每条规则的描述）；
- 其数据级别：完整数据集、offer 在其上的 sample 视图，或合成数据；
- 产品的数据质量承诺始终会陈述，并由 offer 说明其结果是否可读；
- 当 offer 包含画像时，会列出数据集的画像表。

一个产品所有合约共有的内容在产品上只写一次：其所有者、描述（`purpose`、`usage`、`limitations`）、`freshness`（读取可以落后于其数据源的秒数；没有它时，适用每个数据集自身的缓存新鲜度）和支持。

offer 每次保存时，其合约都会重新派生。条款发生变化的合约会取得其下一个版本：破坏性变更（移除或脱敏某列、添加行规则、数据减少、撤回数据质量结果或画像、期限缩短、限制发生更改）取下一个主版本，任何其他变更取下一个次版本。每个版本都与其前一个版本的差异一起保存。

offer 合约取代了手工编写的按表合约。

ODPS 导出为每个 offer 和数据集写出一个输出端口，由该 offer 的合约确定版本并指明它，并在 `customProperties`（`offers`）下列出各个 offer。每份合约在 `/data-products/{id}/offers/{offer}/contracts/{source.schema.table}.yaml` 提供，其版本在 `.../versions.json`。合约的每个字段都指明其落地的术语，产品触及的术语则作为 Apache Ossie 本体在 `/data-products/{id}/ontology.ossie.yaml` 提供（参见[落地术语](metadata-export.md#grounded-terms)）。

## Offer API {: #offers-api }

| 方法和路径 | 谁 | 作用 |
| --- | --- | --- |
| `GET /admin/data-products/{id}/offers` | `data_product_read` | offer 列表，每个都带有其合约和调用者的延长摘要 |
| `GET /admin/data-products/{id}/grantable-roles` | 该域中的 `data_product_rw` | 调用者可以放入 offer 的角色 |
| `POST /admin/data-products/{id}/offers`、`PUT .../offers/{offer_id}`、`DELETE .../offers/{offer_id}` | 该域中的 `data_product_rw`，以及产品的行规则 | 添加、修改或移除 offer。移除某个 offer 会拒绝其待处理的申请 |
| `POST /admin/data-products/{id}/offers/{offer_id}/bids` | 已登录的申请者 | 提出申请并说明 `purpose`；触发请求钩子。对开放的 offer 会被拒绝（`query_now`） |
| `GET /admin/data-products/{id}/bids` | 所有者角色可看到每一个申请，其他人只能看到自己的 | 申请列表，最新的在前 |
| `POST /admin/data-products/{id}/bids/{bid_id}/accept`、`.../decline`（带 `reason`） | `data_product_read` 以及产品的所有者角色 | 在本地队列中通过决定钩子对申请做出决定 |
| `POST /admin/data-products/{id}/bids/{bid_id}/withdraw`、`.../cancel`（带 `reason`） | `data_product_read`，作为申请者 | 取消待处理或已被接受的申请 |
| `POST /admin/data-products/decisions` | `data_product_read` 以及产品的所有者角色 | 决定钩子 |
| `GET`、`PUT /admin/data-products/request-hook` | 组织设置 | 组织的请求钩子 |
| `GET /admin/data-products/{id}/profiles` | `data_product_read` | 每个数据集的最新画像，已按调用者的角色清理：被脱敏或带 PII 标签的列只显示其类型、空值率和不同值数量，不显示任何值 |

## 详情面板各部分 {: #detail-panel-sections }

在管理 UI 中打开一个数据产品会显示以下面板：

| 面板 | 显示内容 |
| --- | --- |
| 输出端口 | 成员表及其列；成员命令；示例查询（GraphQL、SQL、Cypher、gRPC、JSON:API、REST） |
| 合约 | 产品的 offer，每个都可展开为它对每个数据集给出的合约 |
| 相关术语 | 与该产品成员表关联的术语表条目 |
| 相关表 | 通过已批准关系可从成员表触达、但尚未成为该产品一部分的表 |
| 关系 | 该产品成员表之间已批准的关系 |
| 血缘 | 列血缘图，将成员表显示为已发布的端点，外加所有上游表。需要 `view_governance` 能力 |
| 输入端口 | 从血缘派生出的“单跳输入 → 转换 → 输出”。需要 `view_governance` |
| 数据质量 | 其合约会扫描该产品输出端口的检查器表；每次运行的每项检查各占一行。包含规则弹窗和 PII 标签展示 |

## 元数据导出 {: #metadata-export }

默认情况下，只有被分配给某个产品的表才会发布到外部目录。`build_snapshot` 会应用一个 `data_products_only` 过滤器：未分配的表会被扣留，连同它们的关系边、血缘边和治理标签一起。数据源和域始终会发布，不受此过滤器影响。

一个没有任何已导出成员的产品不会被发布。一份空清单会误导性地宣称某个产品存在，却背后空无一物。

只有具备原生数据产品概念的目录会将其作为独立实体发布；其余目录则发布（已经过滤的）成员表，不带产品分组：

| 目录 | 发布方式 |
| --- | --- |
| Snowflake Horizon | SHARE + 组织清单（原生 Data Product）；`publish=false` 使其保持 DRAFT 状态，`publish=true` 使其上线。该清单的数据字典覆盖每个成员及其列；前五个成员会被精选展示，脱敏列在预览中被隐藏 |
| BigQuery Analytics Hub | Analytics Hub 清单（原生） |
| OpenMetadata | `DataProduct` 实体（原生） |
| DataHub | 原生 `dataProduct` URN 实体，具有自己的属性/所有权切面 |
| Collibra | `Data Product` 社区类型的资产，与成员表相关联 |
| Apache Atlas | 尽力而为的自定义 `provisa_data_product` typedef —— Atlas 没有原生的数据产品类型 |
| Atlan | 尽力而为的自定义 `DataProduct` typedef 推测 —— Atlan 对此没有文档记录的稳定类型 |
| OpenLineage | 不是一份清单 —— 成员表携带一个命名该产品的 `provisa_data_product` 自定义 facet |

## 字段 {: #fields }

| 字段 | 是否必填 | 说明 |
| --- | --- | --- |
| `id` | 是 | 机器可读的稳定标识符，例如 `customer_360` |
| `domain_id` | 是 | 所属域；成员关系规则依据此字段强制执行 |
| `name` | 是 | 显示名称 |
| `owner_role` | 否 | 对该产品负责的角色；不同于域管家。在此指定角色后，它可以编辑以其命名的产品（参见[行规则](security.md#a-rules-rights)） |
| `team_role` | 否 | 其持有者构成日常工作团队的角色；解析为具体个人 |
| `purpose` | 否 | 该产品发布的内容及原因 |
| `limitations` | 否 | 已知的约束、注意事项或排除项 |
| `usage` | 否 | 如何消费该产品 |
| `version` | 否 | 例如 `1.2.0` |
| `status` | 否 | `draft`、`live`、`deprecated` 或 `retired`；默认为 `draft` |
| `support` | 否 | 自由文本形式的支持说明 |
| `support_contact` | 否 | 电子邮件或 URL；Snowflake Horizon Catalog 组织清单文件要求提供此字段 |
| `publish` | 否 | `true` 表示立即发布 Horizon Catalog 清单；新清单默认是 DRAFT 状态 |
| `custom_properties` | 否 | 标准字段未覆盖的任意键值元数据 |
| `freshness` | 否 | 读取可以落后于其数据源的秒数，由产品的每份合约承诺 |
