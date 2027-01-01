# 环境 {: #environments }

环境是组织受治理模型的一个具名副本。物理上，这个副本是一个独立的 PostgreSQL 模式：真正的模式，没有判别列，也没有前缀。所以现有的每个仓库查询在环境内无需改写就是正确的，漏写的谓词也无法让一个环境的行被另一个环境读到。

每个组织起步时都有一个名为 `prod` 的环境。它不能被删除或重命名。未指名环境的请求由 `prod` 服务；指名了不存在环境的请求会被拒绝。

环境功能面向付费套餐的组织提供。

要为非生产环境填充可安全使用的数据，请参阅[构建测试环境](test-data.md)。

## 环境名称 {: #environment-names }

名称必须匹配 `[a-z][a-z0-9_]{1,31}`：2 到 32 个小写字母、数字和下划线，以字母开头。`prod` 以及以 `pg_` 开头的名称会被拒绝。某个组织的最大长度取决于该组织自身的 id。PostgreSQL 会悄悄截断超过 63 字节的标识符，这个上限防止的就是环境推导出的最长模式名被截断。

## 阶段 {: #stages }

每个环境声明四个阶段之一：production、preprod、test 和 development。`prod` 起始为 production，新环境起始为 development。任意数量的环境可以共用同一个阶段，因此您可以运行多个 production 环境，例如每个区域一个。

对于镜像生产的环境，请使用 preprod。它持有相同的模型，其数据源通常绑定到生产镜像。请在那里调试生产事故。

阶段是用于报告和显示的标签。它从不改变任何人可以做什么，那只来自在该环境中分配的角色。您会在环境切换器中看到每个环境名称旁边的阶段。使用情况、查询健康、策略拒绝和成本报告都可以按它过滤和分组。审计日志以及目录和血缘导出也带有它，因此下游目录可以把生产资产与其他资产区分开。

请在 Environments 页面的 Stage 列中更改阶段，或通过 API：

```bash
curl -X PATCH https://provisa.example.com/admin/orgs/acme/environments/eu_prod \
  -H 'Content-Type: application/json' \
  -d '{"stage": "production"}'
```

环境的创建者可以更改其阶段，组织管理员也可以。每次更改都会记录在审计日志中，并附上被替换的阶段。

## 状态 {: #status }

环境的状态说明其模型能否回答查询：

| 状态 | 含义 |
| --- | --- |
| `absent` | 环境中没有任何数据源，因此没有可绑定的内容。 |
| `inert` | 模型存在，但其数据源全都未绑定。在您绑定其中一个之前，表不会返回数据。 |
| `ready` | 至少有一个数据源已绑定。旁边会显示未绑定数据源的数量。 |

环境页面会显示每个环境的状态，环境切换器会标记处于 `inert` 的环境。`provisa env list` 和 `provisa env show` 会打印状态。API 会为每个环境返回 `status`、`source_count` 和 `unbound_source_count`：

```bash
curl https://provisa.example.com/admin/orgs/acme/environments
```

要让处于 `inert` 的环境变为 `ready`，请绑定其数据源（请参阅[绑定](#bindings)）。

## 副本带走什么 {: #what-a-copy-carries }

组织模式中的每张表都恰好属于一个类别。这种分类是白名单式的：后来新增的表在有人于此处指定其类别之前不会随副本迁移，所以遗漏一张表会表现为测试变红。

| 类别 | 表 | 复制时会发生什么 |
| --- | --- | --- |
| CARRIED | domains, naming_rules, registered_tables, table_columns, relationships, metrics, roles, rls_rules, tags, tag_param_values, tag_assignments, glossary terms, materialized_views, calendars, api_endpoints, tracked_functions, tracked_webhooks, table_meta_links | 整体复制 |
| IDENTITY_ONLY | sources, api_sources, kafka_sources | 身份与治理字段随行；连接值留在原处（见"绑定"） |
| SEEDED_AT_CREATION | roles, user_role_assignments | 仅在环境首次创建时复制；之后的合并不会碰它们 |
| PARTIAL | org_settings | 按键复制：治理设置随行，指向外部目标或按环境运行时的键留在原处 |
| NEVER_SENSITIVE | org_secrets, user_directory | 从不复制 |
| NEVER_RUNTIME | mv_refresh_log, relationship_candidates, admin_audit_log 等 | 从不复制 |

`SEEDED_AT_CREATION` 的存在，是因为新环境需要角色和分配，否则它一开张就没人能做任何事。因此角色和分配只在创建时随行一次，此后每个环境保留自己的。之后的合并从不会把 `prod` 的分配带入某个分支，也不会把某个分支的分配带入 `prod`。谁在环境中持有哪个角色，始终由该环境自己决定。

## 绑定 {: #bindings }

绑定是指明数据源实际指向何处的那些列：`host`、`port`、`database`、`username` 等。它们从不随副本迁移。尚未绑定的环境会标记为 `unbound`，而不是留空，因为空主机不等于没有主机，连接构建器会把空主机读成 `localhost:5432`。

以 Unbound 之外的任何方式创建的环境，会按其父环境写入的原样复制每个数据源的连接：
`${secret:...}` 或 `${env:...}` 引用被复制为同一个引用，从不解析。创建之后，副本就是该环境
自己的行，可在数据源页面编辑；构建环境的运行时时，不会经由父环境解析任何内容。
每个数据源的 `binding` 字段说明其连接来自何处：`copied`、`own`（在此环境中提供）
或 `unbound`。编辑复制来的连接会使其变为 `own`。**从父环境重新复制**
（`POST /admin/orgs/{org}/environments/{name}/sources/recopy`）会再次复制父环境的连接。
合并或部署不携带连接，因此它们带入的数据源以 `unbound` 状态到达。

## git 投影 {: #the-git-projection }

对模型的每次写入都会把结果提交到该环境的 git 分支。部署一棵树需要显式调用：在 git 托管平台上合并的 pull request 不会自行部署。

每个实体对应一个文件。路径是实体的 `provisa://` 地址去掉协议和组织部分：`provisa://acme/sales/tables/Order` 变成 `sales/tables/Order.yaml`。数据源放在 `sources/`，命令放在 `commands/`，指标放在 `metrics/`。依附于父对象的子行（列、关系、RLS 规则）写在父对象的文件中，不单独成文件。

命令及其标签分配能完整往返。命令上的标签会被路由到该命令自己的文件（`commands/<name>.yaml`）；不属于任何文件的标签会从投影中消失，并会在该树的下一次部署时被删除。

任何代理键都不会写进文件。`registered_tables.id` 是自增整数，所以同一个模型在两个环境中会得到不同的整数，简单导出的结果会和自己产生差异。所有代理键都被去掉，对它们的每个引用都写成目标的路径。

序列化是确定性的。键按字母序输出，子集合按各自的地址排序，YAML 样式固定。持有同一模型的两个环境会产出逐字节相同的树。

## 合并 {: #merge }

把一个环境的模型合并到另一个环境时，按标识更新：源中有的每个对象都会在目标中创建或更新。源中已不存在的对象，只有在调用方明确要求删除时才会被删除。一次合并就是一个事务，所以中途失败时目标保持原样。

在应用之前，先调用预览终结点（`GET /admin/orgs/{org_id}/environments/{name}/merge-preview`）或传入 `dry_run: true`。预览走的是合并所用的同一条代码路径；它是一个 `GET` 终结点，因此把标志写错的 CI 脚本不会误把它本想查看的合并给应用了。

合并会让目标的绑定、角色和密钥保持原封不动。开发环境不会因为从 prod 取来一份更新的模型而丢掉自己的数据库连接。prod 也不会获得 dev 的授权。

### 报告点名了什么 {: #what-the-report-names }

合并报告按路径列出新增、修改、删除和未变的内容。它还会列出**冲突**：自上次共享某个提交以来，双方都修改过的对象。冲突只做报告，由源方胜出，因为合并到目标本来就是这个意思。Provisa 不提供冲突解决、合并标记或逐对象选择。冲突列表的价值在于提醒：有两个人在不知情的情况下改了同一个对象。

如果双方把某个对象改成了相同的值，那就是一致，不算冲突。如果两个环境完全没有共同祖先，报告中的基线为 `None`，空的冲突列表表示根本没有做比较，而不是没有冲突。

合并以一个压缩提交的形式落到目标分支上。提交信息是必填的，不能为空，因为它是这个压缩提交所代表的那段工作的唯一说明。源方的提交保留在原处，之后仍可按 SHA 部署。

## 拉取 {: #pull }

拉取会取来远端为某个环境所持有的内容，并使其成为模型。它不会直接快进本地分支；它把取来的树经由普通的部署路径应用，因此管辖手动部署的那套校验和审计也同样管辖拉取。

与合并一样，pull 会报告它覆盖了什么：传入的树修改过、而本地环境自两条线最后一次共享提交以来也修改过的对象。从未提交的本地更改会使环境处于偏离状态（见下文“历史”），pull 会在报告中把它列为普通更改。

当两条线已经**分叉**，即双方都有对方没有的提交时，pull 会被拒绝。拒绝信息会列出双方都改动过的对象，让需要决定保留谁的工作的人知道该看哪些对象。

## 历史 {: #history }

每次部署都会让环境的游标沿着它自己的提交线向前移动。撤销后退一个提交，重做再朝撤销开始的位置前进。两者都不会删除提交：后退只是增加一个位置，历史保持不变。

分支是在其创建来源环境的顶端播种的，因此撤销会停在那个播种点，不会走到父环境的提交上。

`can_undo` 和 `can_redo` 标志随环境列表响应一起返回。当投影中没有控制平面所指的提交时，两者都为 `false`，这种状态是设计所允许的，称为**偏离**。如果某个节点的仓库存储从未收到某个提交，它仍会列出自己的环境，只有历史相关的答案会变化。

## 更改生产模型 {: #changing-a-production-model }

请通过部署来更改生产模型：

1. 在开发环境中进行更改，并在那里测试。
2. 晋升更改。将环境合并到下一个环境，或推送其分支并在您的 git 托管平台上合并 pull request。
3. 部署到生产。合并到 `prod`，或运行 `provisa env deploy`。如果 `prod` [受保护](#protected-environments)，须先由另一人批准请求。
4. 重启每个提供该模型的 Provisa 实例。

这是生产环境受支持的做法。重启可确保更改对一切生效：每个进程都以已部署的模型重新开始，不保留在旧模型下构建的任何内容。

```bash
provisa env merge --org acme --from dev --into prod --message "Mask customer email" --dry-run
provisa env merge --org acme --from dev --into prod --message "Mask customer email"
```

请使用适合您安装方式的命令重启：

| 安装方式 | 重启 |
| --- | --- |
| [Linux 主机](install-host.md#operate) | `sudo systemctl restart provisa` |
| [Kubernetes](deployment.md#kubernetes-helm) | `kubectl rollout restart deployment/provisa-provisa --namespace provisa` |
| macOS 安装程序、Windows 安装程序、Linux AppImage 或 `install.sh` | [`provisa restart`](deployment.md#cli-commands) |
| pip | 没有重启命令。请按 Ctrl+C，然后再次运行 [`provisa run`](cli.md) |

### 更改正在运行的服务器的模型 {: #changing-the-model-of-a-running-server }

您也可以在服务器运行期间，在管理界面中或通过管理 API 更改模型。这是受支持的做法。适用于开发、评估，以及直接就地编辑模型的站点。合并或部署会以同样的方式到达正在运行的服务器。

每个实例的每个 worker 都会在传播间隔内获得更改，默认为 2 秒。更改到达时已在运行的请求，可能会以其开始时的模型完成。

更改数据源的连接会等待每个 worker。每个 worker 都停止通过旧地址应答后，才会读取新地址，这大约需要一秒。崩溃的 worker 无法告知这一点：在崩溃后 90 秒内做出的更改会等待剩下的 worker，无论重试多少次；之后的更改则不等待任何 worker。无法连接控制平面的 worker 会在 80 到 90 秒后拒绝联邦读取，直到能够连接为止，因此大约一分钟的控制平面故障转移不会拒绝任何请求。

要确保更改对一切生效，请重启。收窄角色或其行过滤器后，务必重启。收回授予、成员资格、账户或令牌无需重启：它[在 5 秒内](security.md#when-a-change-takes-hold)生效。

请在“部署设置”页面的“并发”之下，通过**设置重新加载间隔**设置此间隔。在配置文件中，它是 `server.config_reload_interval`：

```yaml
server:
  config_reload_interval: 2
```

## 授权 {: #authorization }

您在某个环境中可以做什么，只来自在那里分配给您的角色。角色及其分配存在于每个环境自己的架构中，因此在 `dev` 中给某人分配 Developer，并不会在 `prod` 中给他任何权限。没有任何环境会添加、移除或覆盖权利。标准角色在任何地方含义都相同。

通过分配来塑造 `prod`。不得在生产中写入数据或更改模型的成员，在那里持有 Analyst，在自己的环境中持有 Developer。向生产写入的管道只在 `prod` 中持有 Data writer。在 `prod` 中，成员、角色和权利分配、连接、凭据和业务元数据由持有该权利的人直接更改。模型结构和访问策略通常通过合并或部署到达，但权利持有者也可以在 `prod` 中更改它们。

有四项权利管辖环境本身。

| 权利 | 谁持有（标准角色） | 它管辖什么 |
| --- | --- | --- |
| `environment_switch` | Viewer，以及因此所有基于它的标准角色 | 由 `prod` 之外的环境提供服务 |
| `environment_owned_management` | Developer | 创建环境，以及删除或更改您所创建环境的阶段 |
| `environment_management` | Org admin | 创建、删除和保护任何环境 |
| `environment_data` | Org admin | 环境的数据选择，例如其数据模式和数据源绑定 |

对环境的更改查询的是您在它所更改的环境中被分配的角色，无论哪个环境在服务您的请求。部署到 `prod`、在那里撤销更改或批准合并到它，需要在 `prod` 中持有 `environment_management`，即使您是从 `dev` 工作。立即生效的合并需要在其目标中持有该权利，或拥有该目标。等待批准的合并在其目标中不需要任何权利。创建环境和仓库集成查询的是您在 `prod` 中的角色。

个人访问令牌只在签发它的环境中起作用，无论您在别处持有什么。部署到 `prod` 需要在 `prod` 中签发的令牌，创建环境、从远程获取以及仓库集成的其余操作也是如此。令牌可以提议从它自己的环境合并或合并到它自己的环境，但只能把合并落到它自己的环境。只有源环境的令牌才能请求退役该源环境。演示沙箱的令牌在其沙箱的每个环境中都起作用。

如果部署的 `ref` 指名另一个环境的分支，还需要浏览该分支的权利：在那里持有 `environment_management`，或拥有那个环境。

`prod` 不需要任何权利。没有指定环境的请求都由它来服务，拒绝它就等于拒绝所有请求。

检查发生在选择环境的位置，在到达任何路由之前。由于环境是在中间件中绑定的，一次检查就同时覆盖 HTTP、GraphQL、SQL 和各线路协议。在其所指名的环境中不持有任何角色的登录会在那里被拒绝，因此您可以切换进入的环境，就是您在其中被分配了角色的环境。

### 由哪个环境服务一个会话 {: #which-environment-a-session-is-served-by }

HTTP 请求在 `x-provisa-env` 请求头中指名其环境。pgwire、Bolt、Flight SQL、gRPC 和 MCP 不携带这样的请求头。对于其中任何一个上的会话，Provisa 选择环境的方式与处理不带该请求头的 HTTP 请求完全相同。

1. Provisa 从个人访问令牌签发所在的环境服务该令牌。
2. 没有这样的令牌时，Provisa 从某成员被固定到的环境服务该成员（沙盒访客）。
3. 其他所有人获得 `prod`。

Provisa 为会话构建该环境的运行时，会话执行的每条语句都读取该环境的模型。当环境已不存在或已过期时，Provisa 拒绝登录。它从不回退到 `prod`。

### 环境所有者的权限 {: #environment-owner-authority }

在您创建的环境中，无论在那里被分配了什么角色，您都持有 Developer 角色的能力，但不含 `usage`。这让您可以在自己的分支中构建模型。查询、写入和完整结果只来自在该环境中分配给您的角色。

该授予是在授权时从 `environments.created_by` 推导出来的，绝不写入任何授权表。删除该环境的同一个动作就把它一并撤除。

模型文件以文本形式保存每个实体的数据管家别名。作为所有者，您可以在那里读取它们，即使您无权读取某个别名所来自的源列。其他地方没有任何变化：只有当您能读取某个实体的所有数据源时，该实体的页面和您的查询才会显示它的别名。

域成员资格仍然限制所有者可以改动什么。开分支改变的是成员可以做什么；它绝不改变他们可以对哪些域去做。

## 受保护的环境 {: #protected-environments }

环境可以被设为受保护。向受保护环境的合并或部署不会在请求时被应用；它会被提出为一项提案，且必须由请求者之外的人批准。

一旦组织成员超过一人，`prod` 会自动受保护。只有一个成员的组织无法满足“申请人以外的另一个人”，所以规则在那里不适用，否则就永远无法合并到 `prod`。org_admin 可以把任何环境标记为受保护。

合并请求是一条保存下来的记录，不能用确认对话框代替。批准人按定义不是申请人本人，提出请求时也不在场。一次性的确认框会迫使批准在申请人的会话中完成，而这恰恰是规则所禁止的。

请求行携带合并报告以及请求者的留言。是否过期是在读取时推导的，从不存储：在读取时重新规划并与已存报告比对，是唯一不会出错的做法。过期的请求必须重新发起。请求者不能批准自己的请求。

请求的生命周期状态：`requested` → `approved`/`rejected` → `applied`。`stale` 是推导出来的。

从仓库 ref 部署也走同一道门，请求会在提出时锁定 SHA。如果 ref 在提出和决定之间移动了，批准人看到的是锁定提交的报告，而不是新提交的报告。

!!! note
    合并请求的 UI 位于环境面板的**合并请求**选项卡下。
    **报告**列按数量展示会有什么变化；展开该行可查看逐对象的详情。

## `env` CLI 命令 {: #the-env-cli-commands }

`provisa env deploy` 把某个 ref 上的模型发送到一个环境。部署已应用或是一次试运行时，它以 0 退出；环境受保护、部署只是被提出时，它以 2 退出。把待批准当成已发布部署的流水线就错了，退出码正好能区分这两种情况。

```
provisa env deploy --org acme --env prod --ref main --token <token> --api <url>
```

`provisa env fetch` 把组织的远端分支取到本地仓库。之后部署就可以指名 `origin/<branch>`。

```
provisa env fetch --org acme --api <url> --token <token>
```

两个命令都接受 `--api`（Provisa API 的 URL）和 `--token`（bearer 令牌）。在环境中设置 `PROVISA_API_URL` 和 `PROVISA_API_TOKEN`，即可免去每次调用都传它们。

仓库驱动工作流的典型 CI 流水线：

```bash
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
provisa env deploy --org acme --env prod --ref "origin/main" \
  --message "release: $GIT_COMMIT_MSG" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

---

## 另请参阅 {: #see-also }

- [部署](deployment.md) —— 如何搭起环境所连接的控制平面
- [命令](commands.md) —— 出现在每个环境树中的受跟踪函数与 webhook
- [构建测试环境](test-data.md) — 对生产环境做画像、声明伪造数据、为非生产环境生成合成数据
- [伪造数据方法](fake-methods.md) — 每一种伪造数据以及列可以声明的每一种方法
