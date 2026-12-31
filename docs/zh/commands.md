# 命令 {: #commands }

命令是一个已注册、受治理的函数，它把外部计算纳入 Provisa 的治理、审计与血缘之中。联邦引擎原生处理 SQL。命令涵盖 SQL 无法表达的计算，例如数据增强微服务、Python 模型、shell 脚本或数据库原生存储过程。你只需注册一次，每个客户端接口（GraphQL、pgwire SQL、REST、Arrow Flight、gRPC、Bolt/Cypher）都能在完全相同的治理下调用它。

命令是在 Provisa 中编写业务逻辑的方式之一。见 [Provisa 中的业务逻辑](business-logic.md)。

命令是一次**受治理的 RPC**。它的输入和输出都经过声明、定型、校验、追踪，并接入血缘。临时拼凑的 ETL 步骤、不受治理的 curl 调用或子进程，这些都不具备。

每个命令都返回一个数据集，即带类型的行列表。变更返回的行描述了发生了什么变化。没有声明输出列的命令返回空数据集。

## 实现种类 {: #implementation-kinds }

以下是最常注册的 `impl_kind` 取值：

| `impl_kind` | 传输方式 |
| --- | --- |
| `source_procedure` | 已注册数据源上的原生存储过程 |
| `source_operation` | OpenAPI、远程 GraphQL 或 gRPC 来源的写入操作，原样透传（见[远程来源的写入操作](#a-remote-sources-write-operation)） |
| `source_query` | 来源自己的查询语言：MongoDB 聚合管道，或关系型来源上的原生 SQL（见[关系型来源上的原生 SQL](#native-sql-on-a-relational-source)） |
| `script` | 本地子进程，从 stdin 喂入 JSON，从 stdout 读取 JSON |
| `http` | HTTP/S 终结点；JSON 请求体，JSON 响应 |
| `grpc` | gRPC 一元调用；无 proto 的 JSON 桥接 |
| `python` | 进程内的 Python 可调用对象（`module:attr`） |

`script` 和 `python` 属于宿主代码：它们运行在服务器自身的主机上，只有当部署的运维方开启宿主代码时才允许（参见 [宿主代码](#host-code)）。

寻址（目录中的 `name` 与 `function_name`）与 `binding`（传输方式与位置）是解耦的。换掉 binding，命令的治理、血缘和调用方契约都保持不变。

## 参数种类 {: #argument-kinds }

每个参数都声明一个 `arg_kind`：

| `arg_kind` | 行为 |
| --- | --- |
| `column_value` | 标量；直接在请求负载中传递 |
| `table_ref` | 惰性；Provisa 传递数据表的名称，由服务自行取数 |
| `result_set` | 急切；Provisa 读取该关系并发送其行 |

`http` 和 `grpc` 命令**必须**至少声明一个 `table_ref` 或 `result_set` 参数。

以表给出的关系参数用它的逻辑名称指称，即 SQL 语句读取它所用的 `schema.table`（例如 `pet_store.pets`）。`result_set` 表以调用角色的身份通过受治理的管道读取，因此该角色的行过滤器、脱敏和列可见性都适用，并且只读取参数声明的列。物理的 `source.schema.table` 引用，或任何 SQL 不提供对应表的名称，会以 HTTP 400 拒绝，并指明它所采用的形式。`result_set` 也可以以查询的形式给出，其运行方式相同，或以行的 JSON 数组给出。

代码来源的 `@command` 或 `@query` 自行读取 `table_ref`。交给它的引用包含表的名称、它声明的列、`connection`（一个 PostgreSQL 连接：`host`、`port`、`user`、`password`、`database`、`sslmode`）以及 `sql`，即读取这些列的语句。密码是为这一次调用签发并绑定到调用角色的令牌，因此表是以该角色的身份通过受治理的管道读取的，该角色看不到的列不可用。连接进入签发令牌的监听器 `server.minted_pgwire_port`，它不接受其他任何东西；它是代码来源沙箱可以访问的 Provisa 的唯一端口，而远程主机（例如 Spark 集群）会得到地址 `server.hostname`。Go 来源在它自己的 `TableRef` 结构体上声明这些字段。只收到标量参数的外部命令会被逐行调用一次，那就毁掉了批处理。分发器在调用时拒绝这种配置（422）。

参数可以声明 `default`。任何界面上的调用都可以省略该参数，它会采用默认值；没有默认值的参数是必需的，缺少它的调用会被拒绝并指明它。默认值在命令保存时依据参数的类型检查。

```yaml
    arguments:
      - name: config
        type: json
        default: {}
```

返回集合的命令（通过 `output_columns` 和 `return_schema` 声明）是表值函数。可在 `FROM` 子句或 `JOIN` 中使用它。

## 调用命令 {: #calling-commands }

下面的示例使用 `label_pets` 和 `random_python_set`，它们是演示中的两个 `python` 命令。`random_python_set` 接受原始类型参数并返回虚构的行。`label_pets` 接受一个 `result_set` 参数（一个宠物关系）外加可选的标量参数，并返回派生列。

### 1. 仅原始类型参数 {: #1-primitive-arguments-only }

在命令需要标量的位置传入 SQL 字面量。Provisa 读取它的方式与 PostgreSQL 读取未指定类型字面量的方式相同：通过所声明参数自己的输入函数。`random_python_set('10')` 把 `'10'` 读作整数，这就是 `SELECT '10'::integer` 所做的转换。传给 `double` 参数的字面量 `'5.5'` 变成浮点数 `5.5`。

```sql
-- random_python_set(rows integer, seed integer)
SELECT * FROM random_python_set('5');
SELECT * FROM random_python_set('5', '42');  -- seed for reproducible output
```

无法转换的字面量会以 PostgreSQL 的错误码抛出：

| SQLSTATE | 含义 | 示例 |
| --- | --- | --- |
| `22P02` | 该类型的输入语法无效 | `random_python_set('abc')` → 不是整数 |
| `22003` | 值超出该类型的范围 | `random_python_set('99999999999')` → 对 `integer` 来说太大 |
| `22008` | 日期/时间字段值超出范围 | 以 `'2026-13-01'` 调用的日期命令 |

不是字面量的值，例如 Cypher 字符串或 SQL 的 `TRUE`，会按原样对照所声明的类型检查。

### 2. 一个数据集参数 {: #2-one-dataset-argument }

`result_set` 参数接受三种形式，它们都只读取该参数声明的列，并应用调用角色的行级安全和列脱敏。

Provisa 完整读取该关系，上限为调用方的硬性行数上限。对于有 `max_rows` 限制的角色，适用该上限；对于没有的角色，适用服务器的默认限制。超出上限的关系会在命令运行之前被拒绝。

**逻辑服务名称。** 名称必须是 `schema.table`，即 SQL 在已提供的模型中读取它所用的名称。物理的三段式名称（`source.schema.table`）会被拒绝。

```sql
SELECT * FROM label_pets('pet_store.pets');
```

**查询文本。** 任何 `SELECT`、`WITH` 或 `VALUES` 表达式都可以。查询以调用角色的身份通过同一条受治理的管道运行。如果调用没有绑定角色，传入查询会以 `functions.relation_query_no_role` 失败。

```sql
SELECT * FROM label_pets(
  'SELECT id, name FROM pet_store.pets WHERE available = TRUE'
);
```

**JSON 行。** 当数据已在内存中或来自外部来源时，传入行对象的 JSON 数组。

```sql
SELECT * FROM label_pets(
  '[{"id": 1, "name": "Buddy"}, {"id": 2, "name": "Luna"}]'
);
```

这三种形式在 GraphQL、pgwire、REST、gRPC、Bolt、Arrow Flight 和 MCP 上同样有效。把值作为字符串以参数名传入。

`table_ref` 参数的工作方式不同：它只接受 `schema.table` 名称。Provisa 把该名称（外加签发的令牌和连接详情）传给可调用对象，由它自行取数。向 `table_ref` 参数传入查询字符串或 JSON 数组会以 `functions.table_ref_not_a_table` 失败。

### 把查询作为数据集参数来组合 {: #composing-a-query-as-a-dataset-argument }

命令调用也可以作为 `result_set` 参数的查询形式值。内部查询先运行；它的行作为物化的 `result_set` 传给外部命令。

```sql
-- Feed a filtered query result directly into label_pets.
SELECT * FROM label_pets(
  (SELECT id, name FROM pet_store.pets WHERE available = TRUE)
);
```

每个命令都要通过自己的 I/O 契约检查。内部查询的结果会变成一个 `{"kind": "result_set", "columns": [...], "rows": [...]}` 字典，外部命令把它作为 `input` 参数接收。

### 3. 多个数据集参数 {: #3-multiple-dataset-arguments }

当命令声明了多个 `result_set` 参数时，每一个都以自己的名称出现在 Python 负载中。函数独立读取它们，并可以按需要连接或合并它们。

```python
def match_pets_to_vets(payload, session):
    pets = payload["pets"]     # {"kind": "result_set", "columns": [...], "rows": [...]}
    vets = payload["vets"]

    vet_map = {v["specialty"]: v for v in vets["rows"]}
    result = []
    for row in pets["rows"]:
        vet = vet_map.get(row["species"], {})
        result.append({**row, "vet_name": vet.get("name")})
    return result
```

以两个 `result_set` 参数注册：

```yaml
arguments:
  - name: pets
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
      - {name: species, type: text}
  - name: vets
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
      - {name: specialty, type: text}
```

用两个表引用调用它，每个参数一个：

```sql
SELECT * FROM match_pets_to_vets('pet_store.pets', 'pet_store.vets');
```

在 GraphQL 和 REST 上，按名称传递每个参数：

```json
{ "pets": "pet_store.pets", "vets": "pet_store.vets" }
```

### 4. 一个数据集加原始类型参数 {: #4-a-dataset-plus-primitive-arguments }

可以自由混合 `result_set` 和 `column_value` 参数。Provisa 通过物化或引用指名的表来准备每个关系类参数，然后原样传递标量。

```yaml
arguments:
  - name: input
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
  - name: prefix
    type: text
    default: "P-"
  - name: min_score
    type: integer
    default: 0
```

SQL 调用把表作为第一个参数传入，其后是带类型的字面量标量：

```sql
SELECT * FROM label_pets('pet_store.pets', 'PET-', '30');
```

省略有默认值的参数，它们会采用所声明的值：

```sql
SELECT * FROM label_pets('pet_store.pets');  -- prefix = 'P-', min_score = 0
```

### 5. 会话参数 {: #5-the-session-argument }

Python 命令除负载之外还会收到第二个参数：一个携带调用上下文的会话对象。用它为输出行标上追踪 id、根据调用角色分支，或写入能与调用追踪关联回来的审计信息。

```python
def label_pets(payload, session):
    rows = []
    for row in payload["input"]["rows"]:
        score_pct = (int(row["id"]) * 37) % 100
        rows.append({
            "id": int(row["id"]),
            "score": round(score_pct / 100.0, 2),
            "label": f"{payload.get('prefix', 'P-')}{row['name']}",
            # Tag each output row with the trace id.
            # Audit rows written during this call carry the same id,
            # so they join back to this invocation in the trace log.
            "trace_id": session.correlation_id,
        })

    # Restrict output for roles without full access.
    if session.role_id not in ("data_steward", "org_admin"):
        rows = [r for r in rows if r["score"] > 0.3]

    return rows
```

会话对象有四个字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `correlation_id` | `str` | 调用追踪 id。审计行会连接回它。 |
| `identity` | `str` | `"definer"` 或 `"invoker"`，即调用以哪种身份运行。 |
| `role_id` | `str \| None` | 调用角色的 id。 |
| `token` | `str` | 为签发的 pgwire 会话生成的短期令牌。 |

会话是只读的。您无法在命令内部更改它的角色或令牌。

## 数据集契约 {: #the-dataset-contract }

每个 `table_ref` 或 `result_set` 参数都可以声明一份**输入列契约**：`FunctionArgument.columns` 中一份有序的、按 IR 定型的列清单。命令自身则在 `Function.output_columns` 中声明一份**输出列契约**。

两份契约在每一次调用时都会以失败即报的方式校验：

- **输入（仅 result_set）：** 物化之后，Provisa 会依据所声明的列校验这些行。多出的字段、缺失的字段和类型不符都会引发 HTTP 422。

- **输出：** 命令返回的行在到达调用方之前，会依据 `output_columns` 校验。
- **窄投影：** 声明了输入契约后，表的读取查询**只投影那些列**（`SELECT "pets"."id", "pets"."name" FROM "pet_store"."pets"`），而不是 `SELECT *`。

### IR 类型词汇表 {: #the-ir-type-vocabulary }

契约中的列类型使用规范的 IR 类型名称：

`smallint` `integer` `bigint` `text` `boolean` `float` `double` `numeric`
`date` `timestamp` `time` `uuid` `bytea` `json`

常见别名会自动解析（`varchar` → `text`、`int4` → `integer`、`jsonb` → `json` 等）。

`return_schema` 是 `output_columns` 的 **GraphQL 投影**。真正的依据是 `output_columns`，所以请为校验和血缘声明它，再为生成 GraphQL 类型添加 `return_schema`。

## 编写命令 {: #authoring-a-command }

### 配置文件 {: #config-file }

这个示例是一个 `python` 命令，所以只有在允许宿主代码的地方才会加载（参见 [宿主代码](#host-code)）。

```yaml
functions:
  - name: label_pets
    description: Label pets with a prefix and score threshold
    domain_id: pet-store
    kind: query
    impl_kind: python
    source_id: ""
    function_name: label_pets
    returns: ""
    binding:
      callable: demo.py_functions:label_pets
    arguments:
      - name: input
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}   # narrow input contract
          - {name: name, type: text}
      - name: prefix
        type: text
        default: "P-"
      - name: min_score
        type: integer
        default: 0
    visible_to: [data_steward]
    output_columns:
      - {name: id, type: integer}
      - {name: score, type: double}
      - {name: label, type: text}
    return_schema:
      type: array
      items:
        type: object
        properties:
          id: {type: integer}
          score: {type: number}
          label: {type: string}
```

gRPC 变体（`enrich_grpc_set`）遵循同样的模式，只是指定 `impl_kind: grpc`，并且 `binding` 用 `target` 和 `method` 键代替 `callable`：

```yaml
  - name: enrich_grpc_set
    impl_kind: grpc
    binding:
      target: ${env:DEMO_GRPC_TARGET:-localhost:50071}
      method: /provisa.demo.Enrich/EnrichRows
    arguments:
      - name: input
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}
          - {name: region, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: embedding, type: text}
      - {name: geo, type: text}
```

### 命令对自身的说明 {: #command-hints }

调用方往往想在调用命令之前知道它是什么样的，当调用方是 AI 模型时尤其如此。您可以声明四件事，每件为 `true` 或 `false`：

| 提示 | 为真时的含义 |
|---|---|
| `deterministic` | 相同的输入给出相同的应答 |
| `idempotent` | 调用两次的效果不超过调用一次 |
| `reversible` | 它所做的更改可以撤销 |
| `reaches_outside` | 它调用不由 Provisa 运行的服务 |

```yaml
functions:
  - name: label_pets
    hints:
      deterministic: true
      reaches_outside: false
```

省略的提示读作未声明。提示只是告知调用方。没有任何权限或审批依赖它们。MCP 客户端以工具注解的形式收到 `idempotent`、`reversible` 和 `reaches_outside`。在 SQL 中，这四项都是 `meta.tracked_functions` 和 `meta.tracked_webhooks` 的列。

作为命令调用的[智能体](define-an-agent.md)从不声明 `deterministic`。Provisa 根据该智能体的步骤推断出来。

Provisa 会补充它自己能看到的内容。它知道命令是否写入、是否使用了模型，过去的调用则给出通常的时间和费用。您可以在 Commands 页面同时看到这两类信息。

### 管理 UI {: #admin-ui }

**设置 → 命令**中的命令表单包含一个按数据集划分的输入列编辑器（每个已声明的列一行，配有 IR 类型选择器）和一个输出列编辑器。保存表单即可注册或更新命令，无需重新加载配置。

## 内联组合 {: #inline-composition }

命令可以出现在更大的 SQL 语句**内部**，你可以对它做连接、子查询或投影；`SELECT * FROM fn(args)` 只是最简单的形式。例外是远程数据源的写操作，因为它只能单独调用（见[为何不能被组合](#why-it-cannot-be-composed)）。

```sql
-- Label pets inline and join the result back to the source table.
SELECT p.id, p.name, lp.score, lp.label
FROM   pet_store.pets p
JOIN   label_pets('pet_store.pets') lp ON p.id = lp.id
WHERE  lp.score > 0.8;
```

在治理、校验或路由运行之前，管道会检测出已注册的命令调用，经由共享的受治理执行器逐一执行（因此 I/O 契约和身份模型的适用方式与直接调用完全一致），并把调用点改写为一个已定型的本地关系。

替换是随规模自适应的：不超过 1,000 行时，结果以已定型的 `VALUES` 列表内联；超过该阈值则在引擎中注册为具名的本地关系。

本地化后的语句照常路由。单源查询留在数据源上；只有真正的跨源查询才会走联邦引擎。

## 远程来源的写入操作 {: #a-remote-sources-write-operation }

OpenAPI、远程 GraphQL 或 gRPC 来源会提供写入操作。将其中一个注册为命令后，便可从所有界面调用，并受治理、被审计。添加来源不会注册其中任何一个；你要逐个注册所需的操作，方式与注册数据表相同。

来源提供的内容：

| 来源类型 | 提供的操作 | 操作名称 |
| --- | --- | --- |
| `openapi` | 规范中的每个非 GET 操作 | `operationId` |
| `graphql_remote` | 远程 `Mutation` 类型的每个字段 | 字段名称 |
| `grpc_remote` | 每个被归类为 mutation 的方法 | `Service.Method` |

### 注册一个 {: #register-one }

1. 打开 **建模 → 命令** 并添加一个命令。
2. 选择远程来源。表单会切换为操作选择器，列出该来源所提供的操作。
3. 选择操作、一个域，以及可以调用它的角色。
4. 可选：开启 **需要审批**，并填写 **写入表** 字段。

通过管理 GraphQL API，`availableFunctions(sourceId, schemaName)` 会列出这些操作。模式名称依来源类型而定，为 `openapi`、`graphql` 或 `grpc_remote`。

其余一切都由该操作决定，与表单发送的内容无关。Provisa 会覆盖以下字段：

```python
body.implKind = "source_operation"
body.kind = "mutation"
body.schemaName = OPERATION_SCHEMA[source_type]
body.returns = ""
body.binding = {}
body.materialize = False
body.arguments = [{"name": a, "type": "json"} for a in operation.arguments]
```

每个参数的类型均为 `json`。操作的参数即其 OpenAPI 路径参数（操作带请求体时另加 `body`）、其 GraphQL mutation 参数，或其 gRPC 请求字段。 来源未提供的操作会被拒绝，返回 422，`functions.operation_not_offered`。

### 调用 {: #calling-it }

Provisa 不会对输入进行整形、类型化或检查。每个参数都原样连同来源的凭据发往远程服务，远程服务的应答也原样返回。Provisa 负责治理谁可以调用、在哪个域中调用、是否需要审批，并记录该调用。

远程服务如何接收参数：

- **OpenAPI.** 路径参数填入路径模板。`body` 是 JSON 请求体。其余每个参数都放在查询字符串中。
- **GraphQL.** 参数以类型化变量发送，每个变量均按远程模式给定的类型声明。mutation 会回取应答中的标量字段和枚举字段，以及其内部对象的这类字段，最多深入两层。
- **gRPC.** 这些参数成为 `Service.Method` 的请求消息。

应答即命令的行：一个对象是一行，对象列表即其各行，其他任何内容都是一行 `{"result": ...}`。

在 GraphQL 中，命令是一个 mutation 字段，其应答是 JSON 标量。

```graphql
mutation {
  createIssue(input: {repositoryId: "R_kgDO...", title: "Crash on save"})
}
```

在 SQL 界面（pgwire 及其他传递 SQL 的界面）上，将每个参数写成字符串中的 JSON 字面量。`'{"title": "x"}'` 是对象，`'"text"'` 是字符串，`'3'` 是数字。不是有效 JSON 的字面量会失败，返回 422，`functions.json_argument_invalid`。

```sql
SELECT * FROM create_issue('{"repositoryId": "R_kgDO...", "title": "Crash on save"}');
```

在 REST 上，向 `/data/rest/{domain}/commands/{command}` 以 POST 发送由参数组成的 JSON 对象。`json` 参数在生成的规范中被记录为任意值。

```bash
curl -X POST https://acme.provisa.org/data/rest/engineering/commands/create_issue \
  -H "Content-Type: application/json" \
  -d '{"input": {"repositoryId": "R_kgDO...", "title": "Crash on save"}}'
```

### 拒绝 {: #refusals }

远程服务的拒绝按其原样返回。

| 远程服务 | Provisa 应答 |
| --- | --- |
| 拒绝该调用（HTTP 4xx、GraphQL `errors`、被拒绝的 gRPC 调用） | 422，`functions.remote_refused`，附带 `remote_status` 和 `answer` |
| 失败（HTTP 5xx） | 502, `functions.remote_refused` |

来源的凭据能否执行该操作，由远程服务在调用该操作时决定。Provisa 无法在注册时试写而不真正执行它。

### 审批 {: #approval }

开启 **需要审批** 后，每次调用在运行前都会提交给部署的审批钩子。仅当钩子批准时才会运行。

- 未配置钩子：403，`functions.approval_unavailable`。
- 钩子拒绝：403，`functions.approval_denied`，附带钩子给出的原因。

钩子会收到调用者、角色、命令名称及其参数。参见[ABAC批准钩子](security.md#abac-approval-hook)。该标志存储为 `Function.requires_approval`，该检查适用于任何设置了它的命令。

### 写入表 {: #writes-table }

在 **写入表** 字段中填写该操作所写入的数据表，格式为 `schema.table`。它必须是该命令自身来源下的已注册数据表，否则保存会被拒绝，返回 422，`actions.written_table_not_registered`。该设置可选。

远程服务每接受一次调用，Provisa 就将其视为对该数据表的一次写入。它会丢弃该表的缓存应答，将基于它的物化视图标记为过期，发出变更事件，运行该表变更时运行的命令，并在该表被保持为热状态时重新加载它。

当该表从其整表副本读取时（运营方的设置将其置于副本上，或引擎无法就地读取其数据源），调用之后会请求构建该副本，原因为 `write`。读取方在新副本替换之前继续使用旧副本。逐行复制的表或带有参数列的表没有可重建的整表副本。

### 为何不能被组合 {: #why-it-cannot-be-composed }

写操作是一个动作，它不转换数据；包含写操作的视图或物化视图会在每次读取或刷新时执行一次写入。因此这个调用只能单独出现。单独的 `SELECT * FROM create_issue(...)` 会执行它，而同一调用放在更大的语句中，无论位于连接、子查询还是投影中，都会被拒绝。

若视图或物化视图的定义调用了它，保存时会被拒绝。只要注册了任何写入操作，无法解析的定义也会被拒绝，因为无法证明它没有调用任何一个。

```text
command 'create_issue' writes to its source and is called on its own: it cannot be composed in a query, a view or a materialized view
```

源操作也不是血缘节点。血缘是从视图和查询的 SQL 中读取的，命令在其中作为节点出现，而任何已保存的定义都不能调用源操作。

## 关系型来源上的原生 SQL {: #native-sql-on-a-relational-source }

关系型来源上的 `source_query` 命令保存以该来源自己的方言编写的 SQL。它通过 Provisa 已经为该来源持有的连接直接在来源上运行。联邦引擎从不看到这段文本，语义层也不会。当工作属于来源自己的 SQL 时使用它，例如多步写入或供应商扩展。

绑定把文本保存为 `sql`。它可以是一条语句，也可以是以分号分隔的多条：

```yaml
functions:
  - name: add_pair
    source_id: sales-pg
    function_name: add_pair
    returns: ""
    kind: mutation
    impl_kind: source_query
    domain_id: sales
    visible_to: [writer]
    writes_table: public.orders
    arguments:
      - {name: a, type: integer}
      - {name: b, type: integer}
      - {name: r, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: region, type: text}
    binding:
      sql: |
        INSERT INTO public.orders (id, region) VALUES ({{a}}, {{r}});
        INSERT INTO public.orders (id, region) VALUES ({{b}}, {{r}});
        SELECT id, region FROM public.orders WHERE id IN ({{a}}, {{b}}) ORDER BY id
```

在管理界面中，选择 **Native SQL (relational source)** 作为实现，然后选择来源和 SQL。

### 参数 {: #arguments }

像管道命令和语句命令那样，把参数写成 `{{name}}`。每次调用都会把值转换为参数声明的类型，并作为绑定参数发送给数据库。值从不会被写入 SQL 文本，因此 `it's; DROP TABLE public.orders; --` 会作为该字符串存储。您可以随意多次使用一个参数；每次出现都绑定同一个值。

### 一个事务 {: #one-transaction }

语句按顺序在来源上的一个事务中运行。如果任何一条语句失败，则都不会提交。当它们全部成功时，则全部提交。调用返回最后一条语句的行，并像任何命令一样依据命令声明的输出列检查。没有声明输出列的命令（`output_columns: []`）不返回任何内容。

命令自己开启并提交自己的事务。客户端在调用前后发送的 `BEGIN` 或 `COMMIT` 不起任何作用，对每个命令都是如此。一次调用只能触及一个来源。

### 类型和被写入的表 {: #kind-and-written-table }

Provisa 不会解析原生 SQL 来判断它做什么。命令是查询还是变更，取决于您的声明，它所写的表就是您在 `writes_table` 中指名的那张。在调用了指名该表的命令之后，Provisa 把这次调用视为对该表的写入，与对待[远程来源的写入操作](#writes-table)一样。该表缓存的响应会被丢弃，基于它的物化视图会被标记为过期。

### 查询读取，变更写入 {: #a-query-reads-and-a-mutation-writes }

声明为查询的命令在只读事务中运行，因此数据库本身会阻止它写入。如果它的文本包含 `INSERT`、`UPDATE`、`DELETE` 或任何其他写入，PostgreSQL 会以 `read_only_sql_transaction`（SQLSTATE 25006）拒绝它。调用以该错误失败，不会提交任何内容。只读设置随事务结束，因此同一连接上的下一次调用以读写方式开始。声明为变更的命令以读写方式运行。

### 写入类命令要单独调用 {: #a-writing-command-is-called-on-its-own }

声明为变更的原生 SQL 命令不能组合进更大的 SQL 语句（例如连接或子查询），也不能出现在视图或物化视图的定义中。每次读取该语句或刷新该视图时它都会写入，因此 Provisa 会拒绝该语句或定义并指明该命令。请单独调用它，例如 `SELECT * FROM add_pair(10, 11, 'north')`。声明为查询的原生 SQL 命令仍然可以组合。

### 治理 {: #governance }

该调用的治理方式与存储过程调用相同。角色必须持有 `command_execution`、被分配该命令并能到达它的域。开启 **Requires approval** 时，由部署的审批钩子决定每次调用。Provisa 不会逐条检查这些语句。

### 保存时会被拒绝的情形 {: #what-is-refused-when-you-save-it }

文本由来源方言自己的分词器拆分为语句。引号字符串、美元引号正文或注释中的分号不会结束一条语句。在以下情况下，命令会以 422 和 `actions.native_sql_invalid` 被拒绝：

| 文本 | 原因 |
| --- | --- |
| 指名了 `{{x}}`，而命令没有声明参数 `x` | 每个名称都必须是参数 |
| 从未指名任何已声明的参数 | 每个参数都必须被使用 |
| 在引号字符串内含有 `{{x}}` | 它只能通过把值写入文本来填充 |
| 含有 `$1` 之类的驱动参数 | 请把参数写成 `{{name}}` |
| 有一条以 `BEGIN`、`START`、`COMMIT`、`ROLLBACK`、`END` 或 `ABORT` 开头的语句 | 命令运行它自己的事务 |
| 分词器无法读取，例如未终止的字符串 | 它无法拆分为语句 |
| 位于非关系型来源上 | 原生 SQL 运行在关系型来源上 |
| 位于原生 SQL 命令尚不支持的关系型来源类型上 | 消息会指明该类型 |

原生 SQL 命令运行在 PostgreSQL 来源上。

## 命令与血缘 {: #commands-and-lineage }

由于每个命令都声明了自己的输入列和输出列，列级血缘得以**跨越不透明的命令边界闭合**。血缘引擎会施加一次污点闭包：每个已声明的输出列都派生自每个已声明的输入列。

输入契约的宽度决定了这一闭包的精度。窄的输入只包含命令真正需要的列，会得到紧凑、易读的血缘锥。声明源关系中的每一列，则会在每个输出上大面积扇入。这样依然正确，因为不会丢失血缘，但会模糊可追溯性。

作为经验法则，只传入命令所需的最小投影，只返回派生列。原样回传的输入会扩大污染锥，所以不要返回它们。

命令节点如何出现在 DAG 中以及如何解读它们，参见[血缘](lineage.md)。

## 出口允许列表 {: #egress-allowlist }

`http` 和 `grpc` 命令会调用外部端点。每个目标主机都必须出现在部署的 `udf_egress_allowlist` 中。回环地址（`localhost`、`127.0.0.1`、`::1`）始终允许。没有允许列表时，所有外部出站都会以 HTTP 403 拒绝，不存在静默的默认值。

## 宿主代码 {: #host-code }

`python` 命令在服务器进程内调用一个 `module:attr`，`script` 命令在服务器主机上运行一个子进程。两者运行时都能触及服务器能触及的一切：它的内存、凭据、文件和网络。恶意、有缺陷或贪婪的代码可以读取其中任何东西，耗尽服务器资源，或让它宕机。命令的模型条目只保存对代码的引用（`module:attr` 或脚本路径），因此当模型被提升到另一个环境时，代码本身不会随模型一起迁移。

部署设置 `commands.allow_host_code` 同时管控这两种类型。它默认关闭。在关闭期间：

- 注册任一类型的命令都会被拒绝，无论来自管理 API 还是配置文件；
- 把命令更新为任一类型都会被拒绝；
- 调用任一类型的现有命令都会被拒绝，返回 HTTP 403 和代码
  `functions.host_code_refused`。

只有运维方可以更改该设置。它位于“部署设置”页面的“安全”下，也可以在配置文件或环境中设置：

```yaml
server:
  commands:
    allow_host_code: true
```

```bash
PROVISA_COMMANDS_ALLOW_HOST_CODE=true
```

[代码数据源](code-sources.md) 是受治理的替代方案：它们的代码在沙箱中运行，固定在某个版本上，并随模型一起提升。

### 代码来源沙箱与进程内 python {: #code-source-sandbox-vs-python-in-process }

代码来源的工作进程在操作系统的进程沙箱下运行。在 macOS 上，`sandbox-exec` 应用一个全部拒绝的配置，只允许读取已声明的目录，并只允许通过出口代理访问网络。在 Linux 上，Landlock 限制文件系统访问，seccomp 过滤器阻止创建新的套接字（TCP 除外）。无论哪种方式，工作进程都不能读取任意文件、写入文件系统，或拨向出口代理允许列表之外的地址。

`python` 命令（`impl_kind: python`）的工作方式不同。它在服务器上以进程内方式运行，没有工作进程，也没有沙箱。它拥有与服务器进程本身相同的访问权限。只有当您控制并信任该可调用对象时才使用 `python` 命令。对于用户提供的代码，或您希望沙箱化、版本化并随模型一起晋升的任何代码，代码来源才是正确的选择。

## 调用追踪 {: #invocation-tracing }

每次调用都会产生一条追踪，无论结果如何。追踪包含命令名称、传输类型、身份模型（DEFINER 或 INVOKER）、输入关系引用、角色 id 和输出基数。它由分发器产生，所以任何 `impl_kind` 都无法绕过。

## 在浏览器中打开 {: #opening-in-the-explorers }

当您从 Commands 页面或表的命令列表中点击命令的 Cypher 或 SPARQL 链接时，查询会立即运行。您无需额外的运行步骤就能立即看到结果。

变更命令在 Cypher 浏览器中打开但不会运行。浏览器让它保持未运行，因为立即执行它会执行写入。填写任何参数，然后有意地运行它。

## 代码来源声明 {: #code-source-declarations }

代码来源的导出通过其文档注释中的标签成为命令和表。带有 `@command` 标签的导出是变更；`@query` 是读取。

在 Node.js 中，标签是函数上方的 JSDoc 注释行：

```typescript
/**
 * @command Refund an order.
 * @param order_id - The order to refund.
 */
export async function refundOrder(inputs: { order_id: number }): Promise<{ ok: boolean }> {
  // ...
}

/**
 * @query Score orders for a region.
 */
export function scoreOrders(
  inputs: { factor: number },
  orders: TableRef<{ id: number; region: string }>
): Array<{ id: number; score: number }> {
  // ...
}
```

在 Python、Go 和 Rust 中，标签是 docstring 或文档注释内的行：

```python
def label_pets(payload, session):
    """@query Label pets with a prefix and score."""
    ...

def refund_order(payload, session):
    """@command Refund an order and return the updated row."""
    ...
```

无法识别的标签会在读取捆绑包时出错。该来源会被拒绝，并按名称列出每个未知标签。在 Node.js 来源中，标准 JSDoc 标签（`@param`、`@returns` 等）与 Provisa 的标签一起被接受；Python、Go 和 Rust 只接受 Provisa 的标签。

您在 docstring 或 JSDoc 注释中写的描述，会成为命令在 UI 和生成的 API 文档中的描述。

## CLI：provisa metadata export {: #cli-provisa-metadata-export }

`provisa metadata export` 是 shell 层的作业，运行在受治理的 RPC 路径之外。它向 `/admin/syncing/publish` 发送请求，触发正在运行的服务器按需发布元数据，也就是 Context 同步页面上 **Publish now** 所运行的发布，面向其方向包含导出的每个条目。

当配置的 `reconcile_cron` 计划粒度不够时，可用它从 cron 或 CI 驱动定时导出：

```bash
provisa metadata export --api https://acme.provisa.org --token "$PROVISA_API_TOKEN"
```

退出码 0 = 完整发布。退出码 1 = 部分发布或连接失败。

完整的标志参考、认证选项、多租户主机命名以及一个 cron 示例，参见[元数据导出——从命令行](metadata-export.md#from-the-command-line)。

命令会出现在每个环境的 git 投影中。命令及其标签分配如何在合并与拉取中留存，参见[环境](environments.md)。

## 为您已在使用的库创建命令绑定 {: #creating-command-bindings-for-a-library-you-already-use }

### 什么是命令绑定 {: #what-a-command-binding-is }

命令绑定是命令或函数在某种特定语言中使用的名称。每个命令在 Provisa 公开的每个界面（SQL、Cypher、GraphQL、REST、MCP、SPARQL 等）中都有一个生成的默认绑定。在一种语言中重命名绑定，或把命令从某种语言中完全排除，就是在做显式声明。在声明中省略某种语言，该命令就会以生成的名称出现在那里。

SPARQL 通过指明命令的 SPARQL 绑定的 `SERVICE` 子句来调用命令：

```sparql
SELECT ?step ?label ?key ?relationship WHERE {
  SERVICE <urn:provisa:command:provisa.shortest_path> {
    [] provisa:start_label "Customers" ; provisa:start_key "1" ;
       provisa:end_label "Products" ; provisa:end_key "7"
  }
} ORDER BY ?step
```

每个三元组为一个参数给出字面量值，有默认值的参数可以省略。命令声明的每个输出列都会绑定与它同名的变量，null 则让该变量保持未绑定。会更改数据或没有声明输出列的命令会被拒绝，任何其他服务也是如此。

SQL 是唯一不能排除的语言。其他每个界面都编译为 SQL，因此只面向 Cypher 的命令仍然有 SQL 绑定。

返回不同结果形状的变体是它自己的命令。当 APOC 的 `apoc.text.join` 返回纯字符串，而您通用的 `text_join` 命令返回行集时，它们就是有两种实现的两个命令。以调用方期望的形状产生结果，是命令开发者的责任。命令绑定就是一个名称。参数、治理和授权在命令上只声明一次，每个绑定都共享它们。

有一个术语要区分开：术语绑定把本体术语附加到列上，在列的 **Bound columns** 选项卡上可见。那是另一种机制。请始终完整写出“命令绑定”。

### 结果的模板 {: #a-template-for-the-result }

命令的 MCP 绑定可以指定一个模板：用来显示命令结果的 HTML 文件，以及它需要的输出列。在命令的 Bindings 标签页或配置文件中设置它：

```yaml
functions:
  - name: change_map
    # ...
    output_columns:
      - {name: initiative, type: text}
      - {name: group, type: text}
      - {name: severity, type: integer}
    language_bindings:
      mcp:
        template:
          name: change_map.html
          columns: [initiative, group, severity]
          html: |
            <ul id="map"></ul>
            <script>
              window.addEventListener("message", (event) => {
                if (event.data.method !== "ui/notifications/tool-result") return;
                for (const row of event.data.params.structuredContent.rows) {
                  const item = document.createElement("li");
                  item.textContent = `${row.initiative}: ${row.severity}`;
                  document.getElementById("map").append(item);
                }
              });
            </script>
```

如果命令不返回模板所需的某一列，保存会被拒绝并指明该列。有别名的列要按其别名请求，也就是行所携带的名称。

支持 MCP Apps 的客户端会用调用方可以读取的行打开模板，Provisa 自己的聊天也是如此。每个客户端还会在工具的应答中以表格形式收到这些行。带有模板的命令在精简工具列表和完整工具列表中都会作为工具列出。

模板显示命令返回的内容。它的脚本和样式必须在文件之内：页面以阻止所有外部地址的内容策略提供，它向客户端发出的请求会被拒绝。

### 工作量有多大？ {: #how-much-work-is-it }

这取决于库在哪里运行。

| 库 | 命令类型 | 工作量 |
| --- | --- | --- |
| 纯 SQL 标量表达式 | SQL 表达式模板 | 几分钟 |
| Python 库 | `python` 命令 | 小 |
| 任何可从命令行调用的东西 | `script` 命令 | 小 |
| 另一种语言中的现有服务 | `http` 或 `grpc` 命令 | 中等；您要运行该服务 |
| 与另一种运行时绑定的插件（例如 Java 中的 Neo4j 扩展） | 把该系统注册为 Provisa 来源并就地查询 | 视情况而定 |

每一行各有一个完整示例。

**SQL 表达式模板。** APOC 的 `apoc.text.join(list, sep)` 把列表连接成字符串。SQL 中的等价物是 `array_to_string`。把它声明为带 SQL 表达式模板的函数，给 Cypher 命令绑定起它的 APOC 名称，其余交给转译器处理：

```yaml
functions:
  - name: text_join
    kind: query
    impl_kind: sql_expression
    binding:
      sql: "array_to_string({list}, {sep})"
    arguments:
      - name: list
        type: String
      - name: sep
        type: String
    language_bindings:
      cypher:
        name: apoc.text.join
```

保存函数时，转译器会把 `{list}` 和 `{sep}` 改写为各引擎的方言。有问题的模板在保存时失败。

**Python 库。** 假设您想让 `langdetect` 作为受治理的函数可用。把 `python` 命令指向您代码库中的可调用对象：

```yaml
functions:
  - name: detect_language
    kind: query
    impl_kind: python
    binding:
      callable: myapp.text_functions:detect_language
    arguments:
      - name: text
        type: String
    output_columns:
      - {name: language, type: text}
      - {name: confidence, type: double}
```

`python` 命令在服务器主机上以进程内方式运行。运维方必须先开启宿主代码（参见[宿主代码](#host-code)）。

**脚本命令。** `pdfinfo` 是一个命令行工具。`script` 命令可以包装它：

```yaml
functions:
  - name: pdf_info
    kind: query
    impl_kind: script
    binding:
      argv: ["pdfinfo", "/mnt/files/{file_path}"]
    arguments:
      - name: file_path
        type: String
    output_columns:
      - {name: pages, type: integer}
      - {name: title, type: text}
```

与 `python` 一样，`script` 命令需要运维方的 `allow_host_code` 设置。

**HTTP 或 gRPC 服务。** 情感评分模型位于一个 HTTP 终结点之后。把它注册为 `http` 命令，并把它的主机加入出口允许列表：

```yaml
functions:
  - name: score_sentiment
    kind: query
    impl_kind: http
    binding:
      url: https://ml.internal/sentiment
      method: POST
    arguments:
      - name: reviews
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}
          - {name: body, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: sentiment, type: text}
      - {name: score, type: double}
```

**另一种运行时。** 当某个过程嵌入在另一个系统中，例如用 Java 写成的 Neo4j 扩展形式的图遍历，直接的办法是把该系统注册为 Provisa 来源并就地查询。Provisa 把结果与模型的其余部分联邦起来，无需复制数据。

### 治理 {: #governance_1 }

每个命令都在它自己的授权下运行。调用方必须同时持有域和命令的权利。声明为 SQL 表达式模板的函数则不同：它在受治理的查询内部运行，而不是作为单独的调用，携带与语句其余部分完全相同的行级安全。无论哪种方式，调用被模拟函数的第三方库都不会读取调用方角色看不到的行。

### Provisa 随附的 APOC 集合 {: #the-apoc-set-provisa-ships }

Cypher 工具和智能体框架在编写 Cypher 之前会调用 APOC。例如 LangChain 的 Neo4j 集成用 `apoc.meta.data` 读取图的架构。Provisa 把这些工具发出的 APOC 调用，作为同一机制上的命令声明随附在 `provisa/core/apoc_commands.yaml` 中。每一个在 Cypher 中绑定到它的 APOC 名称，在 SQL 中以它自己的名称提供，并被排除在 GraphQL、REST、MCP 和 SPARQL 之外。

| 类型 | APOC 名称 | 如何运行 |
| --- | --- | --- |
| 内省 | `apoc.meta.data`、`apoc.meta.schema`、`apoc.schema.nodes` | `builtin` 命令，由执行角色的标签映射应答 |
| 函数 | `apoc.text.join`、`capitalize`、`decapitalize`、`lpad`、`rpad`、`indexOf`；`apoc.coll.sum`、`max`、`min`、`contains`、`toSet`、`union`、`flatten`；`apoc.map.fromLists`；`apoc.date.currentTimestamp`；`apoc.convert.toString`、`toInteger`、`toFloat`、`toBoolean`、`toJson` | `sql_expression` 函数，随查询下推 |
| 遍历 | `apoc.path.expand`、`apoc.path.subgraphNodes` | 编译为它们所遍历的变长模式，也就是同样的递归 SQL |
| 路径 | `apoc.path.spanningTree`, `apoc.algo.dijkstra`, `apoc.algo.allSimplePaths` | 一个 `builtin` 命令，以当前角色逐步读取关系 |
| 虚拟节点和关系 | `apoc.create.vNode`, `apoc.create.vNodes`, `apoc.create.vRelationship`, `apoc.create.virtual.fromNode`, `apoc.path.elements` | Cypher 语言的一部分，编译进语句的 SQL |

`builtin` 命令运行随 Provisa 一起提供的代码，在它的绑定中指名：

```yaml
functions:
  - name: apoc_meta_data
    kind: query
    impl_kind: builtin
    binding:
      callable: apoc.meta.data
    arguments:
      - name: config
        type: json
    language_bindings:
      cypher:
        name: apoc.meta.data
      graphql:
        exclude: true
      rest:
        exclude: true
      mcp:
        exclude: true
      sparql:
        exclude: true
```

参数可以声明默认值，这样调用可以省略它：不带参数的 `apoc.meta.data()` 采用其默认配置，旧版 LangChain 就是这样调用它的。

在更大的 Cypher 语句内部调用的命令会指明它产出的列，语句的其余部分读取它们。这是 LangChain 发送的语句：

```cypher
CALL apoc.meta.data({sample: $SAMPLE})
YIELD label, other, elementType, type, property
WHERE NOT type = 'RELATIONSHIP' AND elementType = 'node'
  AND NOT label IN $EXCLUDED_LABELS
WITH label AS nodeLabel, collect({property: property, type: type}) AS properties
RETURN {label: nodeLabel, properties: properties} AS output
```

由治理模型完成过滤。能读取 `Employees` 但不能读取 `Payroll` 的角色，在结果中看到 `Employees` 及其关系。`Payroll` 不会出现，LangChain 接下来生成的任何 Cypher 都不能引用它。答案中的计数为 null，因为读取架构从不扫描数据。

路径过程接受语句以标签匹配的起始节点、遍历终止的标签和有界的深度。关系类型向外（`TYPE>`）、向内（`<TYPE`）遍历，当遍历终止于起点自己的标签时则任一方向均可：

```cypher
MATCH (p:Person {name: 'Ada'})
CALL apoc.path.subgraphNodes(p, {relationshipFilter: 'KNOWS>', labelFilter: '+Person', maxLevel: 3})
YIELD node
RETURN DISTINCT node.name
```

虚拟节点或关系只存在于创建它的语句的应答中。用它把一条路径画成一条边：

```cypher
MATCH (p:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()-[:ASSIGNMENT_EMPLOYEE]->(e:Employees)
RETURN p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e) AS r
```

不会向模型或图会话写入任何内容，因此该语句不需要写入权限。您给出的属性是您的角色读取到的值，并已应用脱敏。两端可以是模型节点、您图会话中的节点或其他虚拟节点。Graph 页面像绘制其他元素一样绘制虚拟元素，其详情会说明它是虚拟的。

| 名称 | 参数 | 形式 |
| --- | --- | --- |
| `apoc.create.vNode` | `labels`, `props` | 函数，以及产出 `node` 的过程 |
| `apoc.create.vNodes` | `labels`，`props` 的列表 | 为每个映射产出一个 `node` 的过程 |
| `apoc.create.vRelationship` | `from`, `relType`, `props`, `to` | 函数，以及产出 `rel` 的过程 |
| `apoc.create.virtual.fromNode` | `node`, `propertyNames` | 函数：节点的虚拟副本，带有您指定的属性 |
| `apoc.path.elements` | `path` | 函数：路径的节点和关系，按顺序放在一个列表中 |

每个虚拟元素都有自己的 id，是一个任何已存储的节点或关系都没有的负数。类型、两端和属性都相同的两个元素是同一个元素。在 Neo4j 中每次调用都会创建新的元素，而 `apoc.create.virtual.fromNode` 会保留所复制节点的 id。

没有绑定任何函数的带命名空间的函数，例如 `apoc.util.sleep`，会被拒绝。在模型之外操作的过程及其替代方案列在 Cypher 一致性页面上。它们包括设置标签和存储节点的其余 `apoc.create.*`、`apoc.periodic.iterate` 以及 `apoc.load.*`。
