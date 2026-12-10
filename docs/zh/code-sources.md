=== "Docstring"



=== "SDK"

    # Code Resolvers

用 Python、Node、Go 或 Rust 编写的业务逻辑。

如果您写过 GraphQL 服务器，就熟悉这种模式。代码解析器是为一种对象类型作答的函数。在 GraphQL 中，标记了 `@table` 的函数*就是*其表类型的 resolver。Provisa 用查询的参数调用它，并对返回内容进行治理。

与手写 resolver 的不同之处：

- **受治理。** 可见性、掩码和行规则作用于函数返回的行，与任何表一样。
- **批量。** 带有 `@loader` 的函数在一次调用中拿到一个 join 的全部键，即 DataLoader 模式。
- **被告知读取的要求。** 读取的过滤、排序、限制和列会作为读取上下文传给您的函数，供它使用或忽略。
- **处处可用。** 同一个函数回答 GraphQL、SQL（通过 HTTP、pgwire 和 Arrow Flight）、Cypher（通过 HTTP 和 Bolt）、gRPC、REST、JSON:API 和 MCP。


代码解析器是在 Provisa 中编写业务逻辑的三种方式之一。见 [Provisa 中的业务逻辑](business-logic.md)。

## 第一个 resolver {: #an-example }

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Region:
        code: str
        name: str


    def regions() -> list[Region]:
        """Sales regions.

        @table
        """
        return [
            Region(code="emea", name="Europe, Middle East and Africa"),
            Region(code="amer", name="Americas"),
            Region(code="apac", name="Asia Pacific"),
        ]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Region:
        code: str
        name: str


    @table
    def regions() -> list[Region]:
        """Sales regions."""
        return [
            Region(code="emea", name="Europe, Middle East and Africa"),
            Region(code="amer", name="Americas"),
            Region(code="apac", name="Asia Pacific"),
        ]
    ```

提供服务的步骤：

1. 添加一个 `python` 数据源并指向代码：PyPI 包、Git 提交、上传文件或文件夹（见[代码从哪里来](#where-the-code-comes-from)）。
2. 保存。Provisa 安装并读取代码，把 `regions` 作为一张表提供出来，包含 `code` 和 `name` 两列。
3. 数据管家在一个域（这里是 `sales`）中注册该表，并像其他表一样授予访问权限。

然后在 GraphQL 中读取它：

```graphql
{
  regions {
    code
    name
  }
}
```

或者在 SQL 中：

```sql
SELECT code, name
FROM sales.regions
```

Node 的用法相同，使用 JSDoc 标签和 TypeScript 类型；参见 [Node](#node)。

每个示例先展示 docstring 或 JSDoc 中的标签。它的 **SDK** 标签页展示用 Provisa 可选 SDK 编写的同一个函数：Python 用 `provisa-sdk`，TypeScript 用 `@provisa/sdk`，Go 用 `provisa.dev/sdk/go`，其中每个标签是装饰器、包装器或注册。Provisa 把两者读作同一个函数。SDK 只增加一件事：您的类型检查器在您编写时让函数遵守其标签的规则，因此返回单个对象的 `@table` 或没有读取上下文的 `@loader`，会在您的编辑器中失败，而不是在 Provisa 读取代码时才失败。不导入任何 Provisa 内容的代码照常工作，docstring 形式也保持不变。

## 构建 {: #build }

### 函数会变成什么 {: #what-a-function-becomes }

Provisa 读取代码自身的声明：Python 中的 docstring 和类型提示，Node 中的 JSDoc 标签和 TypeScript 类型。

| 标签 | 变成 |
|---|---|
| `@table` | 一张表。函数返回列表或可迭代对象，每个元素是一行。 |
| `@command` | 一个命令，按请求运行。 |
| `@stream` | 一张实时表。函数是生成器，每产出一行就发送一行。 |
| `@columns` | 一个列转换：输入一批行，每行输出一个结果。见[列转换](#column-transforms)。 |

- 没有标签的函数会被忽略。
- Provisa 不认识的标签会被拒绝，无法映射的类型也会被拒绝。拒绝信息会一次列出所有问题，方便你一次改完。

行类型决定列：

- 文本、数字、布尔值、日期和时间戳映射为对应的列类型。列表保持为列表，嵌套对象变为具名类型。
- 在 Python 中，行类型可以是 dataclass、`TypedDict`、`NamedTuple`、Pydantic 模型或任何带注解字段的类。Pydantic 模型的行按 `model_dump(by_alias=True)` 的结果发送，因此带别名的字段会成为以别名命名的列。
- 在 TypeScript 中，行类型可以是接口、类型别名或类。
- `@table` 函数也可以返回或产出 Arrow 而不是行：Python 中的 pyarrow `Table`、`RecordBatch` 或 `RecordBatchReader`，或 Node 中的 apache-arrow `Table` 或 `RecordBatch`。Arrow 按原样发送，其列按名称与行类型的列匹配，行类型没有声明的任何列会被丢弃。Python 把每一列转换为其声明的类型；在 Node 中每一列必须已经是该类型。
- 十进制列最多容纳 29 位整数位和 9 位小数。超出的值会按名称被拒绝，绝不会被舍入。
- 注册表时，字段自身的文档会成为其列的描述：Pydantic 的 `Field(description=...)`，或 TypeScript 属性上的文档注释。
- 宽松的行类型（Python 中的 `Any` 或 `dict`，TypeScript 中的 `any`、`unknown` 或 `Record`）没有可读取的列，因此会被拒绝并指明函数。请声明字段即为列的带类型行。带类型行的单个字段可以是宽松的；它会成为 JSON 列。

### 表上的标签 {: #table-tags }

`@table` 行可以携带表的标签：`@table tags=a,b,c`。Provisa 在表首次注册时应用它们，作为其数据源提供的标签。每种语言的语法相同。每个 SDK 都根据名称列表写出同一行：Python 中是 `@table(tags=["a", "b"])`，TypeScript 中是 `table(fn, { tags: ["a", "b"] })`，Go 中是把 `provisa.Tags("a", "b")` 传给 `provisa.Table`，Rust 中是 `table!(f, tags = ["a", "b"])`。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran.

        @table tags=technical
        """
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    @table(tags=["technical"])
    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran."""
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

- 每个名称都是已存在的标签，内置的或您的组织创建的，并且适用于表。注册会拒绝任何其他标签，并指明数据源和标签。
- 它们只在表首次注册时应用一次。之后同步代码不会再次应用或移除它们，因此被某人移除的标签会保持被移除。
- 每个函数只写一次 `tags=`，名称之间用逗号分隔，没有空格。第二个 `tags=`、空名称、写了两次的名称，或 `@table` 之后的其他文本，会被拒绝并指明函数。
- 标签属于表。列不能以这种方式带标签。

### 参数 {: #parameters }

`@table` 或 `@stream` 函数最多接受两个参数，按以下顺序：

- **它的输入**：一个对象，其字段是表的参数。在 Python 中是 dataclass、`TypedDict`、`NamedTuple` 或 Pydantic 模型；在 TypeScript 中是接口或类型别名。
- **它的读取上下文**：一个 `ReadContext`，即读取对行提出的要求（参见[读取上下文](#read-context)）。

两者都可以省略。任何其他签名都会被拒绝，并指明函数。下面这个为一个账户打分：

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Risk:
        score: float
        reasons: list[str]


    @dataclass
    class RiskInputs:
        account_id: str


    def churn_risk(inputs: RiskInputs) -> list[Risk]:
        """Churn risk of one account.

        @table
        """
        return [Risk(score=0.82, reasons=["no logins in 30 days"])]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Risk:
        score: float
        reasons: list[str]


    @dataclass
    class RiskInputs:
        account_id: str


    @table
    def churn_risk(inputs: RiskInputs) -> list[Risk]:
        """Churn risk of one account."""
        return [Risk(score=0.82, reasons=["no logins in 30 days"])]
    ```

输入对象的每个字段都是一个参数。在 GraphQL 中，参数是字段参数：

```graphql
{
  churnRisk(account_id: "A-1042") {
    score
    reasons
  }
}
```

在 SQL 中，它是一个 `_nf_` 条件：

```sql
SELECT score, reasons
FROM accounts.churn_risk
WHERE _nf_account_id = 'A-1042'
```

- 没有默认值的字段是必填的。省略它的读取会在代码运行前被拒绝。
- 有默认值的字段是可选的。省略时使用您的默认值。
- 字段自身的文档（Pydantic 的 `Field(description=...)`、TypeScript 属性上的文档注释）会成为其参数的描述。
- 数据管家仍可以把可选参数设为必填。
- 参数是输入，从不是过滤器。与返回列同名的字段（例如 `region`）是 `_nf_region` 输入。对 `region` 列的条件则通过读取上下文到达您的函数。

命令和 `@columns` 函数保留它们自己的参数，每个都是各自的参数。

### 函数能收到什么 {: #what-reaches-your-function }

一次调用只得到读取的输入及其读取上下文，请求的其他内容一概没有。您的函数永远看不到是谁在提问。调用方的身份和角色留在 Provisa，由它治理您的函数返回的行。

### 读取上下文 {: #read-context }

声明了 `ReadContext` 参数的函数会被告知读取对它的行提出了什么要求：

| 字段 | 内容 |
|---|---|
| `filters` | 读取对返回列设置的每个条件：`column`、`op`（`eq`、`ne`、`gt`、`gte`、`lt`、`lte`、`in`、`like`）和 `value` |
| `order_by` | 读取的排序键：`column`、`descending`、`nulls_first` |
| `limit` | 读取保留的最多行数，已加上它的偏移量；当每一行都计入时为无 |
| `columns` | 读取指名的返回列 |
| `keys` | `@loader` 的 join 键（参见[批量键](#batched-keys)）；否则为无 |

=== "Docstring"

    ```python
    from collections.abc import Iterator
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderInputs:
        region: str = "EU"


    def orders(inputs: OrderInputs, context: ReadContext) -> Iterator[Order]:
        """Orders of one region.

        @table
        """
        query = api.orders(region=inputs.region)
        for f in context.filters:
            if f.column == "status" and f.op == "eq":
                query = query.where(status=f.value)  # fetch only what the read keeps
        yield from query
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Stream, table
    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderInputs:
        region: str = "EU"


    @table
    def orders(inputs: OrderInputs, context: ReadContext) -> Stream[Order]:
        """Orders of one region."""
        query = api.orders(region=inputs.region)
        for f in context.filters:
            if f.column == "status" and f.op == "eq":
                query = query.where(status=f.value)  # fetch only what the read keeps
        yield from query
    ```

在 TypeScript 中，使用 `import type { ReadContext } from "@provisa/services"`。在 Go 中，输入结构体之后的参数是 `provisa_services.ReadContext`，其字段为 `Filters`、`OrderBy`、`Limit`（每一行都计入时为 nil）、`Columns` 和 `Keys`。

上下文中的一切都只是提示。Provisa 会把整条语句应用于您的函数返回的行，因此函数可以忽略其中任何部分，或放宽过滤条件，仍然返回正确的答案。对于限制，有一条规则成立：

- **如果您应用限制，请先应用每个过滤条件和排序。** 否则请忽略它。在过滤条件之前就截断到限制的函数，会让 Provisa 得到太少的行。

只有当读取限制的是表自己的行时，Provisa 才给出限制：只读取该表本身，没有分组、聚合、窗口或 `DISTINCT`，每个条件都是过滤条件之一，且每个排序键都是列。当过滤条件把返回列与一个值比较，并且是以 `AND` 与其他条件连接的条件时，才会给出。`OR` 或 `NOT` 之下的条件，或针对表达式的条件，不会给出，其后的限制也不会给出。

上下文适用于直接到达您的函数的读取，也适用于引擎发送给已构建数据源主机的读取。落地您的表的读取给出空的上下文，您的函数会按其输入返回整张表（参见[读取表](#reading-a-table)）。

### 批量键：`@loader` {: #batched-keys }

join 可以连到代码表，由另一张表的行提供其参数：比如把客户与其流失评分关联起来。默认情况下，Provisa 会为 join 行给出的每组不同参数调用一次函数，并把所有这些调用放在一个请求里发给 worker。

带有 `@loader` 的函数则改为每批调用一次，这是 GraphQL 的 DataLoader 推广开的模式。

- **接收什么。** 这一批的键出现在它的读取上下文 `context.keys` 中：一个哈希，即 dict（TypeScript 中是对象），从每个键的稳定哈希映射到键本身。键是一个 JSON 对象，包含 join 行为函数的输入给出的值。输入对象本身保持其默认值。
- **去重。** 每种不同的取值组合只出现一次。
- **稀疏。** 没有值的字段不会出现在键中，因此会使用函数自己的默认值，与单次调用一样。
- **返回什么。** 一个从收到的每个键映射到该键对应行的哈希：表的普通行，可以没有也可以很多。Provisa 把每个键的行交给共享该键的每个 join 行。
- **按哈希匹配。** 函数会用默认值填补稀疏键缺失的字段，因此它看到的值与 join 行的值不同。哈希由 Provisa 计算，函数只需原样返回收到的键。
- **类型照常。** 函数仍只声明其行类型，即行的列表。Go 没有列表与哈希的联合类型，因此 Go 的 loader 声明 `map[string][]T`（参见 [Go](#go)）。
- **批大小。** 像 DataLoader 的 `maxBatchSize` 一样设上限，用 `@loader 100` 代替 `@loader`。Provisa 随后把键按该大小分批，并按哈希合并结果。不设大小时，一批包含所有键。
- **拒绝。** 没有 `ReadContext` 参数的 `@loader`、不是正整数的大小、一个函数上有两个大小，以及用在 `@table` 之外任何东西上的 `@loader`。

当一次处理多个键的调用比多次处理一个键的调用更好时，使用 `@loader`：

- 在一次向量化计算中对整批数据运行模型评分。
- 把请求批量发给一次能接收多个输入的 API 或语言模型。
- 每批只做一次准备工作，例如加载模型或打开连接。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None
        plan: str = "basic"
        region: str = "US"


    @dataclass
    class Score:
        customer_id: str
        score: float


    def churn_score(
        inputs: ScoreInputs, context: ReadContext
    ) -> list[Score] | dict[str, list[Score]]:
        """Churn score of each customer in the batch.

        @table
        @loader
        """
        given = {"customer_id": inputs.customer_id, "plan": inputs.plan, "region": inputs.region}
        keys = context.keys or {"": given}
        rows = {h: {"plan": "basic", "region": "US", **key} for h, key in keys.items()}
        scores = MODEL.predict(features(list(rows.values())))  # one vectorized call for the batch
        out = {h: [Score(r["customer_id"], s)] for (h, r), s in zip(rows.items(), scores)}
        return out if context.keys else out[""]  # a loader call returns the hash of key to rows
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table
    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None
        plan: str = "basic"
        region: str = "US"


    @dataclass
    class Score:
        customer_id: str
        score: float


    @table(loader=True)
    def churn_score(
        inputs: ScoreInputs, context: ReadContext
    ) -> list[Score] | dict[str, list[Score]]:
        """Churn score of each customer in the batch."""
        given = {"customer_id": inputs.customer_id, "plan": inputs.plan, "region": inputs.region}
        keys = context.keys or {"": given}
        rows = {h: {"plan": "basic", "region": "US", **key} for h, key in keys.items()}
        scores = MODEL.predict(features(list(rows.values())))  # one vectorized call for the batch
        out = {h: [Score(r["customer_id"], s)] for (h, r), s in zip(rows.items(), scores)}
        # A loader call returns the hash of each key to its rows; a single call returns the rows.
        return out if context.keys else out[""]
    ```

    `@table(loader=100)` 就是 `@loader 100`。

与客户表连接时，它的上下文包含这样的键：`{"9f2c...": {"customer_id": "637", "plan": "pro", "region": "EU"}, "41ab...": {"customer_id": "638"}, ...}`。第二个键只带有 `customer_id`，所以它的 plan 和 region 采用默认值。函数返回 `{"9f2c...": [...], "41ab...": [...], ...}`。

### 列转换：`@columns` {: #column-transforms }

标记为 `@columns` 的函数会根据你已有行的列计算出新列：把地址拆分成各个部分、对描述进行分类，或丰富一个名称。它接收一批行，并按相同顺序为每行返回一个结果。

每个参数是一个输入列，以该批值按行顺序的列表给出。函数返回一个列表，每个输入行对应一个对象，对象的字段就是输出列。在 Python 中：

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Address:
        street: str
        city: str
        country: str


    def clean_address(raw_address: list[str]) -> list[Address]:
        """Each raw address of the batch, as its parts.

        @columns
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Batch, Results, columns


    @dataclass
    class Address:
        street: str
        city: str
        country: str


    @columns
    def clean_address(raw_address: Batch[str]) -> Results[Address]:
        """Each raw address of the batch, as its parts."""
        ...
    ```

在 TypeScript 中，把它声明为 `clean_address(raw_address: string[]): Promise<Address[]>`，并在其 JSDoc 中加上 `@columns`。

您把它注册为命令，像其他命令一样一次注册一个。在 **Commands** 页面上选择数据源，它的 `@columns` 函数就会出现在可选列表中。函数的声明提供输入列和输出列。把它注册到一个域，并指定可以使用它的角色。

在 select 列表中应用它，它的输出列会取代这次调用：

```sql
SELECT id, clean_address(raw_address) FROM suppliers
```

这会得到 `id, street, city, country`。如果需要其他名称，请在外层查询中重命名输出。该调用必须是语句自己的 select 列表中的一项，或某个 CTE 的 select 列表中的一项（参见下面的 [CTE 中的列转换](#column-transforms-in-ctes)）。位于 `WHERE`、`JOIN`、`GROUP BY` 或另一个表达式之内的调用会被拒绝，调用上带别名同样会被拒绝。每个输出列都是投影血缘中的一个具名步骤。

**流式处理。** 列转换以流的方式运行。语句以 Arrow record batch 读取其输入；每个批在发送给 worker 之前被切成 1,000 行，worker 的输出列在该批得到应答后立即传递下去。结果从不会被整体物化，因此无论行数多少，内存都保持平稳，并且第一批行会在最后一批行被读取之前到达调用方。顺序得到保持。

当您在数据源的表单上设置多个 worker 时（其 mapping 中的 `workers`，参见 [dev 模式与 worker](#workers)），这些 worker 会并行运行各批；每增加一个 worker 就增加吞吐量。在两次调用之间不保留状态的函数受益最大。如果某批返回的结果数与它收到的行数不同，就会被拒绝，并指明是哪个函数。

函数可以调用 Provisa 的服务，其中包括 LLM 服务，因此一次模型调用就能清洗、分类或丰富整批数据。每次调用都会像数据源的其他调用一样被计量并受数据源的上限约束（[调用模型](#calling-a-model)）。

应用了列转换的视图会被落地，无论你是否把它声明为物化视图：Provisa 会像构建物化视图那样构建它，按批对视图的行调用函数并存储结果，视图随后从这张存储表中读取。之后语句就可以像对待其他列一样，对输出列进行过滤、连接或分组。每次视图刷新时，输出都会按其新鲜度声明重新计算。它们没有自己的调度。

#### CTE 中的列转换 {: #column-transforms-in-ctes }

列转换也可以出现在公共表表达式（CTE）中。该 CTE 成为一个暂存步骤。Provisa 先单独运行它：读取它的输入，把行以 1,000 行为一批发送给函数，并把丰富后的行落地到会话临时表中。语句的其余部分随后针对该表运行。

```sql
WITH enriched AS (
    SELECT id, region, clean_address(raw_address) FROM suppliers
)
SELECT region, COUNT(*) AS n
FROM enriched
WHERE country = 'DE'
GROUP BY region
```

`WHERE country = 'DE'` 过滤条件不能下推越过该转换（该列是计算出来的），因此它在 CTE 暂存之后运行。但针对输入列的条件可以下推到 CTE 的读取中，语句其他部分的 join 键也可以在调用函数之前限制 CTE 的行，这样只有语句真正用到的行才会被丰富。

适用两条下推规则：

- 针对输入列、其值在语句运行之前就已知的条件（字面量、绑定参数、会话变量）会立即下推到 CTE 的读取中。
- 当 CTE 按其输入列与另一个关系做内连接时，那一侧先运行，它的键会限制 CTE 的读取。

每条规则只在不改变答案的情况下才应用。针对计算出的输出列的条件、`OR` 之下的条件以及外连接不会触发下推。

没有列转换的语句，其编译和运行方式与以往完全一样；只有在调用转换时才会进入暂存逻辑。

### 写入表：命令 {: #writes }

对代码表的 SQL 和 GraphQL 写入会交给其数据源的命令。`@command` 按其输入类型绑定到表的某个操作：

| 操作 | 命令接受 |
|---|---|
| `INSERT` | `rows`：表的行类型的列表 |
| `UPDATE` | `keys` 和 `changes`：表的主键值列表，以及一个带有行类型部分字段的对象，每个字段都是可选的 |
| `DELETE` | `keys` |

键值是由表的键列组成的对象，当键只有一列时就是该值本身。更新或删除要求表有主键。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderChanges:
        status: str | None = None
        total: float | None = None


    def add_orders(rows: list[Order]) -> int:
        """@command"""
        return api.create(rows)


    def set_orders(keys: list[int], changes: OrderChanges) -> int:
        """@command"""
        return api.update(keys, changes)


    def remove_orders(keys: list[int]) -> int:
        """@command"""
        return api.delete(keys)
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderChanges:
        status: str | None = None
        total: float | None = None


    @command
    def add_orders(rows: list[Order]) -> int:
        return api.create(rows)


    @command
    def set_orders(keys: list[int], changes: OrderChanges) -> int:
        return api.update(keys, changes)


    @command
    def remove_orders(keys: list[int]) -> int:
        return api.delete(keys)
    ```

写入的工作方式与任何表相同：

- 写入的治理方式与任何写入相同：角色的写入限制指名它可以设置的列，它的行规则会被加到更新或删除的 `WHERE` 中。
- `INSERT` 的行分批到达插入命令。
- `UPDATE` 或 `DELETE` 先读取它触及的行：对表的键列做一次普通读取，基于语句自己的 `FROM` 和 `WHERE`（包括连接），路由方式与任何读取相同。然后用这些键调用命令。对于 `SET` 按行计算的更新（`SET total = total * 2`），每一组不同的更改调用一次。
- 受影响的行数是被写入的行数或给出的键数。
- 对该表的 GraphQL 变更走同样的路径。
- 读取和调用不属于同一个事务，因此一行可能在两者之间发生变化。

当两个命令都适用于同一个操作时，请用 `@insert <table>`、`@update <table>` 或 `@delete <table>` 标明是哪一个，其中 `<table>` 是该表的 `@table` 函数。两个都适用而没有标签时，注册表时会被拒绝，给不适用的命令加标签同样会被拒绝。写入没有绑定命令的表会被拒绝，并指明该操作。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    def import_orders(rows: list[Order]) -> int:
        """The insert of orders.

        @command
        @insert orders
        """
        return api.create(rows)
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @command(insert="orders")
    def import_orders(rows: list[Order]) -> int:
        """The insert of orders."""
        return api.create(rows)
    ```

    `@command(update="orders")` 和 `@command(delete="orders")` 是另外两个。

### 关联两张表：代码解析器 {: #code-resolvers }

有时，相等的列值并不能告诉您两张表的哪些行属于一起。一家门店位于某个区域内，一份文档与另一份相似，或者名称几乎匹配。代码解析器用您自己的算法来决定。它是一个 `@query`，把源表和目标表作为它的两个表参数（按此顺序），并为每个匹配返回一行。每行带有两侧的键以及您计算的任何其他列，例如分数。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int
        lat: float
        lon: float


    @dataclass
    class Region:
        id: int
        polygon: str


    @dataclass
    class Match:
        store_id: int
        region_id: int
        score: float


    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        """@query"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int
        lat: float
        lon: float


    @dataclass
    class Region:
        id: int
        polygon: str


    @dataclass
    class Match:
        store_id: int
        region_id: int
        score: float


    @query
    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        ...
    ```

把该函数注册为命令。然后在 Relationships 页面添加一个目标类型为 **Code resolver** 的关系。选择源表及其键、目标表及其键、解析器，以及它的行中保存每个键的列。Provisa 把所做的选择保存为它已有的各种对象：

- 一个基于解析器调用的物化视图，`SELECT * FROM stores_in_regions('retail.stores', 'geo.regions') AS m`，以您给出的 id 命名；
- `<id>`，从源表经该视图到目标表的联结关系。Cypher 把它提供为一条以大写 id 命名的边，匹配的其他列作为它的属性：`MATCH (s)-[m:STORE_REGIONS]->(r) RETURN s.id, m.score, r.name`。GraphQL 把它提供为一个以该 id 命名、到达匹配的目标行的字段：`stores { store_regions { name } }`。分数不是 GraphQL 字段；请在 Cypher 中读取它。该视图不是 Cypher 节点。

- **已落地。** 匹配结果作为一张表保存。当任一张表变化时，Provisa 会重新计算它们，最迟在刷新间隔之后。基于命令调用的视图，把调用所接收的表算作它的输入。匹配结果不能在每次读取时计算：Provisa 在展开语句所读取的视图之前就运行命令调用，因此仅以 SQL 形式保存的视图永远不会调用它的解析器。
- **受治理。** 构建以组织管理员的身份读取两张表，与任何物化视图的构建一样。视图的列对能看到两个键的角色可见。沿 `<id>` 读取视图和目标表时，采用读取者自己的行规则和列可见性。
- **被拒绝。** 不是代码 `@query`、没有恰好接受两张表、接受任何其他参数，或其行缺少任一个键的命令，会在保存关系时被拒绝，并给出原因。
- **一个整体。** 视图和关系带有该集合的 id，您只能把它们作为一个集合来更改或撤销。Relationships 页面在关系上提供 **Change code resolver** 和 **Retire code resolver**。在各自的页面上单独编辑或删除任何一个都会被拒绝，并指明该集合。撤销该集合会同时撤销两者，它们的名称仍然被占用。

#### 增量保持匹配：`@change` {: #code-resolver-change }

默认情况下，每次刷新都会重新运行解析器并替换所有匹配。当这代价过高时，请给同一个数据源添加第二个函数，标记为 `@change`。Provisa 此后只向它请求自上次运行以来发生变化的匹配。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int


    @dataclass
    class Region:
        id: int


    @dataclass
    class Changed:
        store_id: int
        region_id: int
        removed: bool
        seq: int


    def store_regions_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``.

        @change table=store_regions
        @change key=store_id,region_id
        @change removed=removed
        @change cursor=seq
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import change
    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int


    @dataclass
    class Region:
        id: int


    @dataclass
    class Changed:
        store_id: int
        region_id: int
        removed: bool
        seq: int


    @change(table="store_regions", key=["store_id", "region_id"], removed="removed", cursor="seq")
    def store_regions_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``."""
        ...
    ```

该函数自己的 `Store` 和 `Region` 只指名它所读取的键列。

这四行标签说明只有您才知道的内容。

| 行 | 说明 |
|---|---|
| `table=` | 此函数保持更新的落地表。对于代码解析器，它就是您给该集合的 id。 |
| `key=` | 标识一个匹配的列，以逗号分隔。 |
| `removed=` | 当匹配不再成立时为真的列。 |
| `cursor=` | 其值决定变更顺序的列。 |

该函数接受解析器的两张表和另一个参数，即游标。Provisa 传入上次成功运行之后它存储的最大游标值。您的函数返回在此之后发生变化的匹配。Provisa 按键对每个返回的行做更新插入，并删除其 removed 列为真的行的键。函数永远不知道匹配存放在哪里。

在第一次运行以及每次整体重建时，Provisa 不传游标，您的函数返回每一个匹配。同一个函数同时服务这两种情况，因此请把无游标分支写成返回完整结果。

在 Relationships 页面上代码解析器的表单中打开它。勾选 **Keep matches incrementally**，然后设置 **Whole rebuild every (seconds)**。该间隔是必需的。整体重建会纠正变更所遗漏的任何内容，没有它 Provisa 不会保存该设置。管理员对视图的完整刷新也是一次整体重建。

您自己在代码命令之上定义的视图，在它的 **Load** 标签页上有相同的设置，名为 **Incremental maintenance**，带有它自己的 **Whole rebuild every (seconds)**。

- **没有 `@change` 时不可用。** 当解析器的数据源没有为该表声明 `@change` 函数时，该勾选框被禁用，其帮助图标会说明这一点。通过其他途径（例如 API）打开它的保存会因同样的原因被拒绝。
- **关闭即整体。** 该设置关闭时，每次刷新都运行解析器自己的函数，从不调用 `@change`。
- **被拒绝的结果。** 当返回的行缺少键列、同一结果中某个键出现两次，或返回的游标早于已存储的游标时，刷新会失败，不应用任何内容，并保留旧游标。视图的最后一个错误会指明该函数和该行的问题。

### 代码来自哪里 {: #where-the-code-comes-from }

- **包。** Node 的 npm 包、Python 的 PyPI 包或 Go 的 Go 模块，指定确切版本（Go 模块的版本形如 `v1.2.0`）。
- **Git 仓库。** 完整的 40 位提交，如果代码不在顶层，则附带子目录。
- **上传。** 代码的 `.zip`、`.tgz` 或 `.tar.gz`。
- **您机器上的文件夹。** **Choose folder** 会在您的浏览器中压缩该文件夹，排除 `node_modules`、`.venv`、`__pycache__` 和 `.git`，并作为数据源的归档上传。在可以保留该文件夹的浏览器（Chrome、Edge）中，**Save** 会再次压缩并发送；其他浏览器会再次要求您选择该文件夹。
- **服务器上的目录。** 在单组织安装上，是运维人员允许的目录之下的某个目录。它在原位读取，因此编辑后的内容会被下一次查询读到。多组织服务器会拒绝它。

除服务器目录外，每种来源都是固定的，因此数据源运行的正是保存时的代码。

- **入口模块。** 当 Python 代码有多个顶层模块时，指明从哪个进入。
- **包。** Go 代码是一个模块；它的函数属于一个包，即模块的根包，除非您按目录（`feeds`）指名另一个。
- **在 VS Code 中打开。** 服务器目录会在您安装的 VS Code 中打开；Git 来源会在 vscode.dev 上按其提交打开。包或上传没有此链接。

### 安装依赖 {: #installing-dependencies }

有依赖的代码需要锁文件，每次安装都严格按它进行。没有锁文件时，声明了依赖的包会被拒绝，拒绝信息会提示你添加一个。

| 运行时 | 锁文件 |
|---|---|
| Node.js | `package-lock.json` 或 `npm-shrinkwrap.json` |
| Bun | `bun.lock` 或 `bun.lockb` |
| Deno | `deno.lock` |
| Python | `uv.lock`（及其 `pyproject.toml`）、`pylock.toml`，或每行都带 `--hash` 的 `requirements.txt` |
| Go | `go.sum` |

- **自带或另给。** 自带锁文件的代码从它安装：带锁文件的 Git 仓库、上传或文件夹，或作者发布了 `npm-shrinkwrap.json` 的 npm 包（npm 从不发布 `package-lock.json`）。大多数 npm 包和 PyPI 上的 Python 包都不自带，因此请在旁边另给一个。
- **为什么重要。** 没有锁文件时，同一份代码的两次安装可能不同，今天通过的测试明天可能因新的依赖版本而失败。
- **构建好的镜像本身就是固定的。** 一旦您[构建数据源的镜像](#running-on-a-remote-host)，依赖就在镜像里。锁文件对 dev 模式和每次新构建都有意义。
- **不运行安装脚本。** npm 使用 `--ignore-scripts` 安装，Python 只安装 wheel，从不从源码分发构建。Go 在获取模块时不运行任何代码，并且每个模块都会对照代码的 `go.sum` 检查；未被其覆盖的模块会按名称被拒绝。
- **您的仓库。** 包来自您所在组织自己的 npm 仓库、PyPI 索引、Go 模块代理和 Git 主机，只需在 **Admin → Package registries** 下填写一次。公共 npm 仓库、PyPI 和 Go 模块代理无需填写。参见 [Package Registries](package-registries.md)。
- **缓存。** 安装按代码的内容哈希缓存，同一份代码只安装一次。

数据源表单会显示一个链接，指向您所选语言的参考部分：Python、Node、Go、Rust 或 Spark。该链接在应用内的 Docs 页面中打开相应部分。

### Node {: #node }

- Node 代码可运行在 Node.js、Bun 或 Deno 上，由你选择。
- 标签写在 JSDoc 中，类型来自 TypeScript。

TypeScript 版的评分账户：

=== "JSDoc"

    ```typescript
    export interface Risk {
      score: number;
      reasons: string[];
    }

    export interface RiskInputs {
      account_id: string;
    }

    /** Churn risk of one account.
     * @table
     */
    export async function churnRisk(inputs: RiskInputs): Promise<Risk[]> {
      return [{ score: 0.82, reasons: ["no logins in 30 days"] }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Risk {
      score: number;
      reasons: string[];
    }

    export interface RiskInputs {
      account_id: string;
    }

    /** Churn risk of one account. */
    export const churnRisk = table(async function churnRisk(inputs: RiskInputs): Promise<Risk[]> {
      return [{ score: 0.82, reasons: ["no logins in 30 days"] }];
    });
    ```

    每个包装器都返回传给它的函数。它的类型携带标签，这是声明保留的全部内容，所以导出是一个 `const`。

TypeScript 版的批量 `churnScore`：

=== "JSDoc"

    ```typescript
    import type { ReadContext } from "@provisa/services";

    declare function predict(rows: object[]): Promise<number[]>; // your model client

    export interface ScoreInputs {
      customer_id?: string;
      plan?: string;
      region?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch.
     * @table
     * @loader
     */
    export async function churnScore(
      { customer_id = "", plan = "basic", region = "US" }: ScoreInputs,
      context: ReadContext,
    ): Promise<Score[] | Record<string, Score[]>> {
      const keys = context.keys ?? { "": { customer_id, plan, region } };
      const rows = Object.entries(keys).map(([h, key]) => ({
        h,
        customer_id: String(key.customer_id),
        plan: String(key.plan ?? "basic"),
        region: String(key.region ?? "US"),
      }));
      const scores = await predict(rows); // one call for the whole batch
      const out: Record<string, Score[]> = Object.fromEntries(
        rows.map((row, i) => [row.h, [{ customer_id: row.customer_id, score: scores[i] }]]),
      );
      // A loader call returns the hash of each key to its rows; a single call returns the rows.
      return context.keys ? out : out[""];
    }
    ```

=== "SDK"

    ```typescript
    import { table, type ReadContext } from "@provisa/sdk";

    declare function predict(rows: object[]): Promise<number[]>; // your model client

    export interface ScoreInputs {
      customer_id?: string;
      plan?: string;
      region?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch. */
    export const churnScore = table(
      async function churnScore(
        { customer_id = "", plan = "basic", region = "US" }: ScoreInputs,
        context: ReadContext,
      ): Promise<Score[] | Record<string, Score[]>> {
        const keys = context.keys ?? { "": { customer_id, plan, region } };
        const rows = Object.entries(keys).map(([h, key]) => ({
          h,
          customer_id: String(key.customer_id),
          plan: String(key.plan ?? "basic"),
          region: String(key.region ?? "US"),
        }));
        const scores = await predict(rows); // one call for the whole batch
        const out: Record<string, Score[]> = Object.fromEntries(
          rows.map((row, i) => [row.h, [{ customer_id: row.customer_id, score: scores[i] }]]),
        );
        // A loader call returns the hash of each key to its rows; a single call returns the rows.
        return context.keys ? out : out[""];
      },
      { loader: true },
    );
    ```

    `{ loader: 100 }` 就是 `@loader 100`。

### Go {: #go }

- Go 代码作为一个程序运行：Provisa 对代码的每个版本，用固定的 Go 工具链（1.27.3）把您的包编译进它的主机一次。要求更新 Go 版本的 `go.mod` 会被拒绝。
- 标签写在文档注释中，每个标签单独一行，类型来自函数的签名。导出的函数会被提供；方法或未导出的函数不会。
- 函数首先可带一个可选的 `context.Context`，在读取停止时被取消，然后是一个包含其输入的结构体，再然后是读取上下文，即 `provisa_services.ReadContext`。三者都可以省略。输入的指针字段是可选输入；其他字段是必填的。
- 字段的命名方式与 `encoding/json` 一致：用它的 `json` 标签，否则用它的 Go 名称。
- `@table` 返回 `[]T`、`([]T, error)`、`iter.Seq[T]` 或 `iter.Seq2[T, error]`。`@stream` 返回 `iter.Seq2[T, error]`；它产出的带错误的行会以该错误结束流。
- 带有自己常量的 `string` 类型是这些常量的枚举；`time.Time` 是时间戳。
- `@loader` 接受读取上下文并返回 `map[string][]T`，即从它收到的每个键到该键的行的哈希，带或不带 error 均可。Go 没有列表与映射的联合类型，因此不属于 join 的读取不给出键，loader 的行是它所应答的每个键的行。
- Go 不提供 `@discover`：它只从 Python 代码源读取。

Go 版的评分账户：

=== "Doc comment"

    ```go
    package scoring

    import "context"

    type Risk struct {
    	Score   float64  `json:"score"`
    	Reasons []string `json:"reasons"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    //
    // @table
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82, Reasons: []string{"no logins in 30 days"}}}, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Risk struct {
    	Score   float64  `json:"score"`
    	Reasons []string `json:"reasons"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82, Reasons: []string{"no logins in 30 days"}}}, nil
    }

    var _ = provisa.Table[RiskInputs, Risk](ChurnRisk)
    ```

SDK 标签页用 `provisa.dev/sdk/go` 注册函数，这是一个普通模块，由您的 `go.mod` 要求、`go.sum` 固定。注册是一个包级别的 `var _ =`，其值指名包中一个导出的顶层函数；无论导入使用什么名称，Provisa 都把它读作它所代表的标签：

| 注册 | 标签 |
|---|---|
| `provisa.Table[I, R](F)`, `provisa.Stream[I, R](F)` | `@table`, `@stream` |
| `provisa.Command(F)`, `provisa.Query(F)`, `provisa.Columns(F)` | `@command`, `@query`, `@columns` |
| `provisa.OnStart(F)`, `provisa.OnStop(F)`, `provisa.Health(F)` | `@on-start`, `@on-stop`, `@health` |
| `provisa.Change(F, "t", []string{"k"}, "removed", "seq")` | `@change table=t`, `key=k`, `removed=removed`, `cursor=seq` |
| 选项 `provisa.Requires("NAME")`, `provisa.Requires("NAME", provisa.Secret)` | `@requires NAME`, `@requires NAME:secret` |
| 表选项 `provisa.Loader()`, `provisa.Loader(N)` | `@loader`, `@loader N` |
| 命令选项 `provisa.Insert("t")`, `provisa.Update("t")`, `provisa.Delete("t")` | `@insert t`, `@update t`, `@delete t` |

- `I` 是输入结构体，函数没有输入时用 `provisa.NoInputs`，`R` 是行。Go 无法通过 SDK 的约束推断这两者，所以需要您自己写出。
- 编译器会对照其标签的规则检查 `Table`、`Stream`、`OnStart`、`OnStop` 或 `Health` 函数的签名。命令、查询、列转换或变更函数可以接受任何参数，因此 Provisa 在读取代码时检查这些。
- 每个选项的参数都是常量。指名闭包、方法或变量的注册、不是常量的选项，以及包级别注册之外的 SDK 调用，都会被拒绝，并逐一指明。
- `provisa.TableRef[Row]` 是命令或查询接受的表。文档注释来源则声明它自己的泛型 `TableRef` 类型；Provisa 按名称识别两者。
- 列别名 `provisa.Text`、`BigInt`、`Double`、`Boolean`、`Timestamp` 和 `Json` 就是它们所指名的 Go 类型。
- `provisa.ReadContext` 是 SDK 写法所接受的读取上下文，与 `provisa_services.ReadContext` 相同；Provisa 对函数两者都接受。

### Rust {: #rust }

- Rust 代码是一个库 crate。Provisa 对代码的每个版本，用固定的 Rust 工具链把您的 crate 编译进它的主机一次。比该工具链更新的 `rust-version` 会被拒绝。
- 标签写在 `///` 文档注释中，每个标签单独一行，类型来自函数的签名。crate 根部的 `pub fn` 会被提供；模块中的函数或不是 `pub` 的函数不会。
- `@table` 或 `@stream` 函数可以不接受任何参数、接受一个包含其输入的结构体、接受它的读取上下文，或先接受输入再接受读取上下文。`Option` 字段是可选输入；其他字段是必填的。命令按值接受参数，从不借用。
- 读取上下文是您声明并命名为 `ReadContext` 的结构体，带有您读取的[读取上下文](#read-context)中的字段。Provisa 按名称识别它，并给它 serde 所构成的上下文。
- 字段的命名方式与 serde 一致：`rename`、`rename_all`、`skip`、`flatten` 和 `default` 会被读取。
- `@table` 返回 `Vec<T>` 或 `impl Iterator<Item = T>`。`@stream` 返回迭代器；作为 `Result` 的条目会以其错误结束流。末尾的 `Result<T, E>` 是函数失败的方式。
- 由单元变体组成的枚举就是它们名称的枚举。chrono 的 `DateTime` 是时间戳，`NaiveDate` 是日期，rust_decimal 的 `Decimal` 是数值，serde_json 的 `Value` 是 json。
- 函数既不是 `async` 也不是泛型。
- `@loader` 返回从每个键的哈希到该键的行的映射，即 `HashMap<String, Vec<T>>` 或 `BTreeMap`。不属于 join 的表读取不给出键，Provisa 会采用函数所应答的每个键的行。
- `@discover` 只从 Python 代码源读取。

Rust 版的评分账户：

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize)]
    pub struct Risk {
        pub score: f64,
        pub reasons: Vec<String>,
    }

    #[derive(Deserialize)]
    pub struct RiskInputs {
        pub account_id: String,
    }

    /// The churn risk of one account.
    ///
    /// @table
    pub fn churn_risk(inputs: RiskInputs) -> Result<Vec<Risk>, String> {
        let _ = inputs.account_id;
        Ok(vec![Risk { score: 0.82, reasons: vec!["no logins in 30 days".into()] }])
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize)]
    pub struct Risk {
        pub score: f64,
        pub reasons: Vec<String>,
    }

    #[derive(Deserialize)]
    pub struct RiskInputs {
        pub account_id: String,
    }

    /// The churn risk of one account.
    pub fn churn_risk(inputs: RiskInputs) -> Result<Vec<Risk>, String> {
        let _ = inputs.account_id;
        Ok(vec![Risk { score: 0.82, reasons: vec!["no logins in 30 days".into()] }])
    }

    provisa_sdk::table!(churn_risk);
    ```

SDK 标签页用 `provisa-sdk` crate 注册函数，它是您 `Cargo.toml` 中的普通依赖，自身没有任何依赖。注册是在 crate 根部调用的宏，指名 crate 根部的一个 `pub fn`。Provisa 把它读作它所代表的标签：

| 注册 | 标签 |
|---|---|
| `table!(f)`, `stream!(f)` | `@table`, `@stream` |
| `command!(f)`, `query!(f)`, `columns!(f)` | `@command`, `@query`, `@columns` |
| `on_start!(f)`, `on_stop!(f)`, `health!(f)` | `@on-start`, `@on-stop`, `@health` |
| `change!(f, table = "t", key = ["k"], removed = "r", cursor = "c")` | `@change table=t`, `key=k`, `removed=r`, `cursor=c` |
| 选项 `requires = "NAME"`, `secret = "NAME"` | `@requires NAME`, `@requires NAME:secret` |
| 命令选项 `insert = "t"`, `update = "t"`, `delete = "t"` | `@insert t`, `@update t`, `@delete t` |
| 表选项 `loader = true`, `loader = N` | `@loader`, `@loader N` |

- Provisa 按路径识别注册：`provisa_sdk::table!`、您的 `Cargo.toml` 给依赖起的名称（`p = { package = "provisa-sdk", ... }` 使其成为 `p::table!`）、根部的 `use provisa_sdk as p;`，或根部的 `use provisa_sdk::{table}` 或 `use provisa_sdk::*` 引入的名称。模块自己的 `use` 不会被跟随。
- 编译器会对照其标签的规则检查 `table!`、`stream!`、`columns!`、`on_start!`、`on_stop!` 或 `health!` 函数的签名，并检查每个选项是否是其注册所接受的。您的 `ReadContext` 是您自己的类型，因此 Provisa 在读取代码时检查读取函数是否在输入之后接受它。命令、查询或变更函数可以接受任何参数，因此 Provisa 在读取代码时检查这些。
- 每个选项的值都是字面量。指名的不是函数名的注册、不是字面量的选项，以及在模块或函数内部调用的 SDK 宏，都会被拒绝，并逐一指明。
- 别名 `Rows<T>`、`Batch<T>` 和 `Results<T>` 就是 `Vec<T>`，`Stream<T>` 是 `Box<dyn Iterator<Item = T>>`。列别名 `Text`、`BigInt`、`Double` 和 `Boolean` 分别是 `String`、`i64`、`f64` 和 `bool`。
- SDK 没有 `TableRef` 或 `ReadContext`：主机用 serde 解码每个参数和读取上下文，而 SDK 没有 serde 依赖。请像文档注释来源那样，声明您自己的泛型 `TableRef` 类型和您自己的 `ReadContext`；Provisa 按名称识别它们。

## 部署 {: #deployment }

### dev 模式与 worker {: #workers }

数据源默认运行在 Provisa 服务器上，这就是 dev 模式。

- 您的代码运行在自己的 worker 进程中，每个 Provisa 进程里每个数据源及其代码版本各一个，在首次调用时启动。
- 崩溃的 worker 会让正在进行的调用失败，并指明数据源和函数。下一次调用会启动新的 worker。
- 请求的截止时间一到，调用就会被取消：worker 会被告知停止该调用，等待中的请求会立即释放。

### 读取表 {: #reading-a-table }

读取如何到达您的函数，取决于它还读取什么：

- **只读取一个代码源的表**时，直接交给您的函数。不会落地任何数据。Provisa 用读取的输入及其读取上下文调用它，并把整条语句应用到它返回的行上。
- **与其他表 join 的读取**交给联邦引擎。dev 模式数据源的表会为此落地。您的函数得到读取的输入和一个空的上下文，并针对这些输入返回整张表，该表在其缓存 TTL 内按这些输入保留。
- **已构建数据源的表**在这种 join 中，会从其远程主机实时读取，引擎把该主机作为 Postgres 目录挂接。主机会把引擎发送给它的那部分语句的读取上下文交给您的函数。以下情况则改为落地：其数据源被复制或设了下限、该表被永久保留、它声明了大于 0 的落地 TTL，或引擎无法挂接主机。

无论哪种情况，可见性、掩码和行规则都作用于这些行，与任何表一样。传参方式与任何表参数相同：SQL 中用 `_nf_` 条件，GraphQL 中用字段参数。

### 在远程主机上运行 {: #running-on-a-remote-host }

当你的代码需要服务器以外的机器，例如 GPU 主机或另一网络中的主机时，构建它的镜像并在那里运行。数据源随即以构建模式运行，其表、授权和读者保持不变。

**构建镜像。**

- 先在 dev 模式下保存数据源，让其代码被读取并固定。
- 在表单的 **Remote host** 下，选择架构（Linux x86-64 或 ARM64）以及镜像的去处：你所在组织的某个容器仓库（**Admin → Container registries**），或下载。
- Provisa 自己在最小基础镜像上组装镜像，不需要 Docker 守护进程：固定哈希的代码、通过你的包仓库按其锁文件为该平台安装的依赖、固定的运行时，以及远程主机程序。构建期间镜像中的任何东西都不会运行。
- 镜像标签包含代码哈希和 Provisa 版本，其标签说明了运行时、代码哈希和导出项。

**运行它。** 表单会显示该镜像的 compose 服务。下载的镜像需先用 `docker load -i <file>` 加载。容器在 7443 监听，并把身份保存在其卷上。主机端口用 `PROVISA_HOST_PORT` 选择；没有它服务不会启动。

```yaml
services:
  provisa-code-rates:
    image: ghcr.io/example/provisa-code-rates:3f9a1c2e7b40-0.1.0
    restart: unless-stopped
    ports:
      - "${PROVISA_HOST_PORT:?set PROVISA_HOST_PORT to a free port on this host}:7443"
    volumes:
      - provisa-code-rates-state:/var/lib/provisa
      - provisa-code-rates-spill:/var/lib/provisa-spill
volumes:
  provisa-code-rates-state: {}
  # Size this volume to codesource.duckdb_spill_cap_mb with the platform's quota
  # (Kubernetes ephemeral-storage or an emptyDir sizeLimit, an xfs project quota, or a
  # volume driver's size option). Without a quota the disk the image spills to is not
  # bounded.
  provisa-code-rates-spill: {}
```

首次启动时，容器会在日志中打印一行以 `pairing code:` 开头的内容。

**它的内存和磁盘。** 容器用嵌入式 DuckDB 应答每条语句，受三项设置约束：`codesource.duckdb_memory_mb`、`codesource.duckdb_threads` 和 `codesource.duckdb_spill_cap_mb`。Provisa 在配对时和每次调用时把它们交给容器，容器把最近的设置保存在其状态卷上，因此重启后仍然受约束。需要更多内存的语句会溢出到溢出卷。只有当您用平台的配额把该卷设置到相应大小时，该上限才会生效。填满该卷的语句会被拒绝，拒绝信息会指明 `codesource.duckdb_spill_cap_mb`。dev 模式的数据源在 Provisa 自己的 DuckDB 中运行其语句，使用相同的内存和线程，并溢出到数据目录，没有上限。

**连接它。**

- 在表单中填写 Provisa 访问容器所用的主机、您发布的端口和配对码。在共享的 Docker 网络或 Kubernetes 中，填写容器名或 Service 名以及 7443，无需发布端口。
- Provisa 通过双向 TLS 与容器配对。配对码只用一次；之后双方只接受对方。
- Provisa 检查容器运行的是该数据源的代码并提供其导出项，然后把数据源切换到构建模式。
- 每个 Provisa 进程都保持与主机的 8 个独立连接，每个同时运行的调用占用一个，主机不再响应时会重新连接。在它不响应期间，对该数据源表的读取会失败并指明主机。

**如果代码变了。**

- 回来时运行的是其他代码的容器会被拒绝，直到数据管家审核代码并在表单中重新固定。
- 要修改代码本身，把数据源切回 dev，保存新代码，再重新构建。

### Provisa 的服务 {: #provisas-services }

您的代码可以导入一个 Provisa 在服务器上始终提供的模块：Python 和 Go 中是 `provisa_services`，Node.js、Bun 和 Deno 中是 `@provisa/services`。无需安装，它也不在任何包仓库中。在 Provisa 之外它不存在，因此您的测试需要模拟它。

```python
import provisa_services as ps

region = ps.settings.get("region")
rates = ps.cache.get("rates") or fetch_rates()
ps.cache.set("rates", rates, ttl=3600)
```

```typescript
import { settings, cache } from "@provisa/services";

const region = await settings.get("region");
const rates = (await cache.get("rates")) ?? (await fetchRates());
await cache.set("rates", rates, 3600);
```

```go
import ps "provisa_services"

func Rates(ctx context.Context, in RatesInputs) ([]Rate, error) {
	region, err := ps.Settings.Get(ctx, "region")
	if err != nil {
		return nil, err
	}
	cached, err := ps.Cache.Get(ctx, "rates")
	// ...
	err = ps.Cache.Set(ctx, "rates", rates, 3600)
	// ...
}
```

在 Go 中，这些调用的名称相同但首字母大写（`ps.Cache.Set`、`ps.HTTP.Get`、`ps.LLM.BaseURL`、`ps.DQ.Dataset`、`ps.Log`、`ps.Audit`），并且每个都最后返回一个 `error`。除 `ps.LLM.BaseURL` 外，每个调用都先接受一个 `context.Context`：请给您的函数一个开头的 `context.Context` 并把它传下去，因为正是它把调用与您的代码正在服务的请求联系起来。您的 `go.mod` 不需要指名该模块。要在 Provisa 之外编译，请用 `replace provisa_services => ./mock` 把它指向您自己的模拟；在服务器上则由 Provisa 的模块取而代之。

| 调用 | 作用 |
|---|---|
| `secrets.get(name)` | 数据源声明的某个密钥，当下从保管库读取。见[密钥](#secrets)。 |
| `settings.get(name, default)`、`settings.all()` | 数据源的设置，来自表单上的 **Settings**，数据管家无需改代码即可修改。缺失且无默认值时会抛出错误。 |
| `cache.get(key, default)`、`cache.set(key, value, ttl)`、`cache.delete(key)` | 数据源自己的缓存，由它的所有 worker 共享。值可以是 JSON 能容纳的任何内容，最大 1 MB，保留 `ttl` 秒或直到被替换。 |
| `vectors.upsert(items, model)`、`vectors.search(query, k, model)`、`vectors.embed(texts, model)`、`vectors.delete(ids)` | 数据源自己的向量集合，用于它自己的参考数据。一个条目有 `id` 以及 `text` 或 `vector`；文本由你所在组织的某个向量模型嵌入。它无法搜索你受治理的表，那些数据只以参数形式到达代码。 |
| `http.get(url)`、`http.post(url, ...)` | Provisa 代表代码发起的请求，经过部署的出站代理和证书颁发机构。主机必须在出站允许列表中，每次请求都会记入审计记录。 |
| `llm.chat(model, messages)`、`llm.embeddings(model, input)`、`llm.base_url()`（JavaScript 中为 `llm.baseUrl()`） | Provisa 的 LLM 服务。见[调用模型](#calling-a-model)。 |
| `dq.dataset(name)`, `dq.product(id)` | 数据集（`domain.table` 或其表 id）或数据产品的数据质量，按元域向你的代码所服务请求的角色所展示的那样返回。对数据集：扫描它的检查表，每个附带描述、契约、所分配的数据产品和最近一次运行（结果、时间和失败的检查），以及它的画像及每个画像的最近一次运行。对数据产品：它的承诺、期望、合作方检查和孤立检查。 |
| `log(message, level, fields)`、`metric(name, value, kind, attributes)` | 一行日志，以及名为 `code_source.<name>` 的指标点，附加到你的代码正在处理的请求上。 |

- 服务拒绝的调用会抛出 `ServiceError`，指明服务并说明原因。
- 这些服务只响应运行在 Provisa 服务器上的代码。在远程主机上，每次调用都会抛出错误。

#### 密钥 {: #secrets }

付费 API 的密钥应放在你所在组织的保管库里，而不是代码中。

- 在数据源表单的 **Secrets** 下，选择代码可以读取的组织密钥。在配置文件中，把它们列在数据源的 mapping 里：

    ```yaml
    mapping:
      secrets: [openrouter]
    ```

- 单独的名称指同名的组织密钥。若要改为读取部署的环境变量，请给出引用：`secrets: {openrouter: "${env:OPENROUTER_API_KEY}"}`。
- 该列表引用保管库，从不复制值，因此即使配置中命名的密钥尚无人存储，配置仍能加载。

你的代码用 `secrets.get(name)` 读取密钥，或直接从 `$PROVISA_SERVICES/secrets/<name>` 读取：

```python
import os, urllib.request
key = urllib.request.urlopen(f"{os.environ['PROVISA_SERVICES']}/secrets/openrouter").read().decode()
```

```typescript
const key = await (await fetch(`${process.env.PROVISA_SERVICES}/secrets/openrouter`)).text();
```

- `PROVISA_SERVICES` 是你的代码得到的唯一环境变量。该请求与代码的其他流量走同一个出站代理，由代理自己应答；Provisa 的其他部分都无法这样访问。
- 该地址带有只有该数据源的 worker 持有的令牌。它只能读取数据源列出的名称，worker 停止后即失效。
- 每次读取都在当时从保管库解析密钥，因此轮换后的密钥在下一次读取时生效。
- 数据源未列出的名称会被拒绝，无法解析的密钥也会被拒绝。拒绝信息会指明密钥，但绝不包含其值。
- 每次读取都会连同数据源、名称和时间记入组织的审计记录。任何值都不会写入日志。
- API 所在的主机仍须在出站允许列表中。

#### 调用模型 {: #calling-a-model }

你的代码可以通过 Provisa 调用语言模型，而无需持有供应商密钥。`$PROVISA_SERVICES/llm/v1` 是兼容 OpenAI 的端点，因此任何 OpenAI SDK 只要把基础 URL 指向这里即可使用。该地址就是凭证，所以 SDK 要求的密钥可以是任意文本。

```python
import os
from openai import OpenAI

client = OpenAI(base_url=f"{os.environ['PROVISA_SERVICES']}/llm/v1", api_key="unused")
reply = client.chat.completions.create(
    model="provisa:sql_generation",
    messages=[{"role": "user", "content": "Summarise this account's last quarter."}],
)
```

```typescript
import OpenAI from "openai";

const client = new OpenAI({ baseURL: `${process.env.PROVISA_SERVICES}/llm/v1`, apiKey: "unused" });
const reply = await client.chat.completions.create({
  model: "provisa:sql_generation",
  messages: [{ role: "user", content: "Summarise this account's last quarter." }],
});
```

- **按角色。** 把模型写成 `provisa:<role>`，你会得到组织在 **Admin → AI Models** 下为该角色指定的模型；管理员更改选择后它会随之改变。当某个模型被指定了角色时，你也可以直接写出该模型。
- **嵌入。** `$PROVISA_SERVICES/llm/v1/embeddings` 接受你所在组织的任何向量模型。
- 其他任何模型都会被拒绝。
- 调用通过你所在组织自己的供应商、端点和密钥发出，发送的内容会先经过 Provisa 的脱敏规则。
- 不提供流式输出。请发送 `stream: false`，这也是默认值。

## 安全保障 {: #safeguards }

### 沙箱 {: #the-sandbox }

- 你的代码在自己的 worker 进程中、在沙箱里运行。它能读取自己已安装的代码，磁盘上的其他内容一概不能读取。
- 它只能通过 Provisa 运行的代理访问部署出站允许列表中的主机，且永远无法访问 Provisa 自己的端口。
- 无法提供沙箱的主机会拒绝启动 worker 并指明缺少什么；代码绝不会在无约束状态下运行。在 Windows 上，代码数据源会被拒绝。
- 在远程主机上，容器的网络策略就是代码的出站边界。服务器的出站允许列表适用于 dev 模式。

### 拒绝 {: #refusals }

以下每种情况都会被拒绝，能在代码运行前拒绝的都会在运行前拒绝：

- 未知标签或 Provisa 无法映射的类型，一次列出一个函数的所有问题。
- 省略必填参数的读取。
- 参数不是 `(inputs, context)` 的 `@table` 或 `@stream` 函数，以及它无法接受的 `@loader` 声明。
- 写入没有绑定命令的代码表、更新或删除没有主键的代码表，以及适用于同一个操作而它们之间没有标签的两个命令。
- 有依赖但没有锁文件的包。
- 不在允许范围内的服务器目录，或在多组织服务器上的服务器目录。
- 运行的代码与数据源固定的代码不同的远程主机。
- 数据源未列出的密钥、不允许的模型、服务不予响应的服务调用。

### 计量与上限 {: #metering }

- 每次模型调用都会为数据源记录模型、token 数，以及按 **Polly model prices** 中该模型条目计算的费用，并写入组织的审计记录。
- 要限制数据源的花费，在其表单上设置 **LLM monthly cap**，单位为美元。在配置文件中，它写在 mapping 里：

    ```yaml
    mapping:
      llm: {cap_usd: 20}
    ```

- 设了上限的数据源只能调用在那里有价格的模型。
- 一旦当月（UTC）花费达到上限，其调用会被拒绝，直到进入下个月。达到上限时已在进行的调用仍会完成，因此当月可能略超上限。

### 结果治理 {: #governance }

- 函数返回的行会按表的列进行校验。
- 随后，可见性、掩码和行规则会针对每个读者生效，与任何表一样。
- 你的代码只能以读取所给参数的形式看到受治理表的数据。

### 追踪 {: #tracing }

- 每次对你代码的调用都作为触发它的请求的一部分被追踪：函数、类型、收到的参数个数（从不记录参数值）、返回的行数和批数、耗时以及 worker 的 CPU。
- 每次服务调用也以同样方式追踪。
- 在普通追踪级别下，这些信息记录在请求的 span 上；在调试级别下，每次调用是一个独立的 span。
- 如果你的代码使用 OpenTelemetry，它的 span 会加入同一个 trace。

## 语言参考 {: #language-reference }

每种语言的参考列出其解析器可以使用的每个注解、装饰器、宏和类型，并附带示例。

### Python 参考 {: #python-reference }

Python 解析器是一个模块，其函数带有 docstring 标签。除非您需要读取上下文、`TableRef` 或可选的 SDK，否则不要导入任何 Provisa 的内容。

#### 标签 {: #tags }

把每个标签单独写在函数的 docstring 内一行，或者使用 `provisa_sdk` 装饰器，它会替您把同样的一行追加到 docstring 中。

**`@table`**

函数以任意可迭代对象返回表的行：列表、生成器或异步可迭代对象。列来自返回类型的字段。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Region:
        code: str
        name: str


    def regions() -> list[Region]:
        """Sales regions.

        @table
        """
        return [Region(code="emea", name="Europe, Middle East and Africa")]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Region:
        code: str
        name: str


    @table
    def regions() -> list[Region]:
        """Sales regions."""
        return [Region(code="emea", name="Europe, Middle East and Africa")]
    ```

**`@table tags=a,b,c`**

一个 `@table`，其表以标签 `a`、`b` 和 `c` 注册（参见[表上的标签](#table-tags)）。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran.

        @table tags=technical
        """
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    @table(tags=["technical"])
    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran."""
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

**`@loader` / `@loader N`**

把 `@table` 函数标记为批量加载器。Provisa 对每批 join 键调用它一次，并在读取上下文中传入这些键。使用 `@loader N` 时，每批最多 `N` 个键。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None


    @dataclass
    class Score:
        customer_id: str
        score: float


    def churn_score(inputs: ScoreInputs, context: ReadContext) -> list[Score] | dict[str, list[Score]]:
        """@table
        @loader
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table
    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None


    @dataclass
    class Score:
        customer_id: str
        score: float


    @table(loader=True)   # or loader=50 for a batch of fifty
    def churn_score(inputs: ScoreInputs, context: ReadContext) -> list[Score] | dict[str, list[Score]]:
        ...
    ```

**`@stream`**

该函数是一个生成器。在提供订阅的接口上，每一行在产出时即被交付。

=== "Docstring"

    ```python
    from collections.abc import Iterator
    from dataclasses import dataclass


    @dataclass
    class AuditInputs:
        actor: str | None = None


    @dataclass
    class AuditEvent:
        actor: str
        action: str


    def audit_events(inputs: AuditInputs) -> Iterator[AuditEvent]:
        """@stream"""
        for event in tail_log():
            yield event
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Stream, stream


    @dataclass
    class AuditInputs:
        actor: str | None = None


    @dataclass
    class AuditEvent:
        actor: str
        action: str


    @stream
    def audit_events(inputs: AuditInputs) -> Stream[AuditEvent]:
        for event in tail_log():
            yield event
    ```

**`@command`**

该函数作为变更运行。

=== "Docstring"

    ```python
    def cancel_order(order_id: int) -> bool:
        """@command"""
        return api.cancel(order_id)
    ```

=== "SDK"

    ```python
    from provisa_sdk import command


    @command
    def cancel_order(order_id: int) -> bool:
        return api.cancel(order_id)
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

把命令绑定到 `TABLE` 上的某一种 SQL 写入。当两个命令适用于同一个写入签名、Provisa 需要知道哪个是哪个时使用。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        order_id: int
        amount: float


    def add_orders(rows: list[Order]) -> int:
        """@command
        @insert orders
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        order_id: int
        amount: float


    @command(insert="orders")
    def add_orders(rows: list[Order]) -> int:
        ...
    ```

**`@query`**

类型为 `query` 的命令。用于代码解析器和返回行的命令。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Match:
        store_id: str
        region_id: str


    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        """@query"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Match:
        store_id: str
        region_id: str


    @query
    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        ...
    ```

**`@columns`**

批量列转换。每个参数是一个输入列（按行顺序的值列表），函数为每个输入行返回一个结果对象。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Address:
        street: str
        city: str


    def parse_address(raw: list[str]) -> list[Address]:
        """@columns"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Batch, Results, columns


    @dataclass
    class Address:
        street: str
        city: str


    @columns
    def parse_address(raw: Batch[str]) -> Results[Address]:
        ...
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

标记增量保持代码解析器落地表新鲜的函数。每个参数各占一行标签。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Changed:
        store_id: str
        region_id: str
        removed: bool
        seq: int


    def store_region_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``.

        @change table=store_regions
        @change key=store_id,region_id
        @change removed=removed
        @change cursor=seq
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import change
    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Changed:
        store_id: str
        region_id: str
        removed: bool
        seq: int


    @change(table="store_regions", key=["store_id", "region_id"], removed="removed", cursor="seq")
    def store_region_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``."""
        ...
    ```

**`@on-start`**

代码启动时调用一次。不接受任何参数，或接受数据源设置值的映射。

=== "Docstring"

    ```python
    def setup(values: dict) -> None:
        """@on-start"""
        ...
    ```

=== "SDK"

    ```python
    from provisa_sdk import on_start


    @on_start
    def setup(values: dict) -> None:
        ...
    ```

**`@on-stop`**

代码停止时调用一次。不接受任何参数。

=== "Docstring"

    ```python
    def teardown() -> None:
        """@on-stop"""
        ...
    ```

=== "SDK"

    ```python
    from provisa_sdk import on_stop


    @on_stop
    def teardown() -> None:
        ...
    ```

**`@health`**

以文本形式返回代码的状态。定期调用以检查 worker。

=== "Docstring"

    ```python
    def status() -> str:
        """@health"""
        return "ok"
    ```

=== "SDK"

    ```python
    from provisa_sdk import health


    @health
    def status() -> str:
        return "ok"
    ```

**`@requires NAME` / `@requires NAME:secret`**

声明代码需要的一个设置值。添加数据源的人填写它。每个值叠加一个。带 `:secret` 时，该值被视为凭据，从不在 UI 中显示。

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Inputs:
        account: str


    @dataclass
    class Row:
        account: str
        balance: float


    def fetch(inputs: Inputs) -> list[Row]:
        """@table
        @requires REGION
        @requires API_KEY:secret
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import requires, table


    @dataclass
    class Inputs:
        account: str


    @dataclass
    class Row:
        account: str
        balance: float


    @requires("API_KEY", secret=True)
    @requires("REGION")
    @table
    def fetch(inputs: Inputs) -> list[Row]:
        ...
    ```

**`@discover`**

单个函数，其返回值（一个 `provisa_services.Discovered`）在读取时生成表、查询和命令。生成的条目对每种类型共用一个处理函数。

SDK 没有 `@discover` 装饰器：请把它写在 docstring 中。`@discover` 仅在 Python 中可用。

```python
from provisa_services import Discovered


def discover_feeds() -> Discovered:
    """@discover"""
    ...
```

#### 参数类型 {: #parameter-types }

| 参数 | 类型 | 说明 |
|---|---|---|
| 输入 | dataclass、`TypedDict`、`NamedTuple`、Pydantic 模型，或任何带注解字段的类 | 每个字段是一个表参数。没有默认值的字段是必填的。 |
| 读取上下文 | `provisa_services.ReadContext` | 携带 `filters`、`order_by`、`limit`、`columns` 和 `keys`。 |
| 表参数 | `provisa_services.TableRef[Row]` | 仅用于 `@command` 和 `@query`。行类型的字段声明输入列。 |

#### 列类型 {: #column-types }

| Python 类型 | 列类型 |
|---|---|
| `str` | text |
| `int` | bigint |
| `float` | double |
| `decimal.Decimal` | numeric |
| `datetime.datetime` | timestamp |
| `datetime.date` | date |
| `bool` | boolean |
| `Any`（仅限单个字段） | json |

#### 结果类型别名 {: #result-type-aliases }

它们来自 `provisa_sdk`；每个都是对应标准 Python 类型的别名。

| 别名 | 展开为 | 用途 |
|---|---|---|
| `Rows[R]` | `Iterable[R]` | `@table` 返回类型 |
| `AsyncRows[R]` | `AsyncIterable[R]` | `@table` 异步返回类型 |
| `Stream[R]` | `Iterator[R]` | `@stream` 返回类型 |
| `AsyncStream[R]` | `AsyncIterator[R]` | `@stream` 异步返回类型 |
| `Batch[T]` | `list[T]` | `@columns` 参数类型 |
| `Results[R]` | `list[R]` | `@columns` 返回类型 |

---

### Node 参考 {: #node-reference }

Node 解析器是一个 TypeScript 包。标签写在 JSDoc 注释中；类型来自 TypeScript。可选的 `@provisa/sdk` 包用带品牌的类型包装每个函数，这样您的类型检查器可以在 Provisa 读取代码之前让它遵守其标签的规则。

#### 标签 {: #tags }

**`@table`**

=== "JSDoc"

    ```typescript
    export interface Region {
      code: string;
      name: string;
    }

    /** Sales regions.
     * @table
     */
    export async function regions(): Promise<Region[]> {
      return [{ code: "emea", name: "Europe, Middle East and Africa" }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Region {
      code: string;
      name: string;
    }

    /** Sales regions. */
    export const regions = table(async function regions(): Promise<Region[]> {
      return [{ code: "emea", name: "Europe, Middle East and Africa" }];
    });
    ```

**`@loader` / `@loader N`**

=== "JSDoc"

    ```typescript
    import type { ReadContext } from "@provisa/services";

    export interface ScoreInputs {
      customer_id?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch.
     * @table
     * @loader
     */
    export async function churnScore(
      inputs: ScoreInputs,
      context: ReadContext,
    ): Promise<Score[] | Record<string, Score[]>> {
      const keys = context.keys ?? { "": { customer_id: inputs.customer_id } };
      const out: Record<string, Score[]> = {};
      for (const [h, key] of Object.entries(keys)) {
        out[h] = [{ customer_id: String(key.customer_id), score: 0.5 }];
      }
      return context.keys ? out : out[""];
    }
    ```

=== "SDK"

    ```typescript
    import { table, type ReadContext } from "@provisa/sdk";

    export interface ScoreInputs {
      customer_id?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch. */
    export const churnScore = table(
      async function churnScore(
        inputs: ScoreInputs,
        context: ReadContext,
      ): Promise<Score[] | Record<string, Score[]>> {
        const keys = context.keys ?? { "": { customer_id: inputs.customer_id } };
        const out: Record<string, Score[]> = {};
        for (const [h, key] of Object.entries(keys)) {
          out[h] = [{ customer_id: String(key.customer_id), score: 0.5 }];
        }
        return context.keys ? out : out[""];
      },
      { loader: true },
    );
    ```

`{ loader: 50 }` 就是 `@loader 50`。

**`@stream`**

该函数是异步生成器。

=== "JSDoc"

    ```typescript
    export interface AuditInputs {
      user?: string;
    }

    export interface AuditEvent {
      user: string;
      action: string;
    }

    /** Audit events as they happen.
     * @stream
     */
    export async function* auditEvents(inputs: AuditInputs): AsyncGenerator<AuditEvent> {
      yield { user: inputs.user ?? "admin", action: "login" };
    }
    ```

=== "SDK"

    ```typescript
    import { stream } from "@provisa/sdk";

    export interface AuditInputs {
      user?: string;
    }

    export interface AuditEvent {
      user: string;
      action: string;
    }

    /** Audit events as they happen. */
    export const auditEvents = stream(async function* auditEvents(
      inputs: AuditInputs,
    ): AsyncGenerator<AuditEvent> {
      yield { user: inputs.user ?? "admin", action: "login" };
    });
    ```

**`@command`**

=== "JSDoc"

    ```typescript
    /** Cancels an order.
     * @command
     */
    export async function cancelOrder(orderId: number): Promise<boolean> {
      return orderId > 0;
    }
    ```

=== "SDK"

    ```typescript
    import { command } from "@provisa/sdk";

    /** Cancels an order. */
    export const cancelOrder = command(async function cancelOrder(orderId: number): Promise<boolean> {
      return orderId > 0;
    });
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

=== "JSDoc"

    ```typescript
    export interface Order {
      id: number;
      status: string;
    }

    /** Adds orders.
     * @command
     * @insert orders
     */
    export async function addOrders(rows: Order[]): Promise<number> {
      return rows.length;
    }
    ```

=== "SDK"

    ```typescript
    import { command } from "@provisa/sdk";

    export interface Order {
      id: number;
      status: string;
    }

    /** Adds orders. */
    export const addOrders = command(
      async function addOrders(rows: Order[]): Promise<number> {
        return rows.length;
      },
      { insert: "orders" },
    );
    ```

**`@query`**

=== "JSDoc"

    ```typescript
    import type { TableRef } from "@provisa/services";

    export interface Store {
      id: number;
      region: string;
    }

    export interface Match {
      store_id: number;
      region: string;
    }

    /** The stores in one region.
     * @query
     */
    export async function storesInRegion(stores: TableRef<Store>, region: string): Promise<Match[]> {
      return [{ store_id: stores.columns.length, region }];
    }
    ```

=== "SDK"

    ```typescript
    import { query, type TableRef } from "@provisa/sdk";

    export interface Store {
      id: number;
      region: string;
    }

    export interface Match {
      store_id: number;
      region: string;
    }

    /** The stores in one region. */
    export const storesInRegion = query(async function storesInRegion(
      stores: TableRef<Store>,
      region: string,
    ): Promise<Match[]> {
      return [{ store_id: stores.columns.length, region }];
    });
    ```

**`@columns`**

=== "JSDoc"

    ```typescript
    export interface Address {
      street: string;
      city: string;
    }

    /** Splits a raw address.
     * @columns
     */
    export async function parseAddress(raw: string[]): Promise<Address[]> {
      return raw.map((r) => ({ street: r.split(",")[0], city: r.split(",")[1] ?? "" }));
    }
    ```

=== "SDK"

    ```typescript
    import { columns } from "@provisa/sdk";

    export interface Address {
      street: string;
      city: string;
    }

    /** Splits a raw address. */
    export const parseAddress = columns(async function parseAddress(raw: string[]): Promise<Address[]> {
      return raw.map((r) => ({ street: r.split(",")[0], city: r.split(",")[1] ?? "" }));
    });
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

把每一行写在 JSDoc 注释中。没有 SDK 包装器。

```typescript
import type { TableRef } from "@provisa/services";

export interface Store {
  id: number;
}

export interface Region {
  code: string;
}

export interface Changed {
  store_id: number;
  region_id: string;
  removed: boolean;
  seq: number;
}

/** Store-region matches changed since `since`.
 * @change table=store_regions
 * @change key=store_id,region_id
 * @change removed=removed
 * @change cursor=seq
 */
export async function storeRegionChanges(
  stores: TableRef<Store>,
  regions: TableRef<Region>,
  since?: number,
): Promise<Changed[]> {
  return [];
}
```

**`@on-start`**

该函数不接受任何参数，或接受设置值：其 `@requires` 标签所指名的值。

=== "JSDoc"

    ```typescript
    /** Connects.
     * @on-start
     */
    export async function setup(values: Record<string, string>): Promise<void> {}
    ```

=== "SDK"

    ```typescript
    import { onStart } from "@provisa/sdk";

    /** Connects. */
    export const setup = onStart(async function setup(values: Record<string, string>): Promise<void> {});
    ```

**`@on-stop`**

=== "JSDoc"

    ```typescript
    /** Disconnects.
     * @on-stop
     */
    export async function teardown(): Promise<void> {}
    ```

=== "SDK"

    ```typescript
    import { onStop } from "@provisa/sdk";

    /** Disconnects. */
    export const teardown = onStop(async function teardown(): Promise<void> {});
    ```

**`@health`**

=== "JSDoc"

    ```typescript
    /** Returns the code's status.
     * @health
     */
    export function status(): string {
      return "ok";
    }
    ```

=== "SDK"

    ```typescript
    import { health } from "@provisa/sdk";

    /** Returns the code's status. */
    export const status = health(function status(): string {
      return "ok";
    });
    ```

**`@requires NAME` / `@requires NAME:secret`**

=== "JSDoc"

    ```typescript
    export interface Inputs {
      account: string;
    }

    export interface Row {
      account: string;
      balance: number;
    }

    /** Balances.
     * @table
     * @requires REGION
     * @requires API_KEY:secret
     */
    export async function balances(inputs: Inputs): Promise<Row[]> {
      return [{ account: inputs.account, balance: 0 }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Inputs {
      account: string;
    }

    export interface Row {
      account: string;
      balance: number;
    }

    /** Balances. */
    export const balances = table(
      async function balances(inputs: Inputs): Promise<Row[]> {
        return [{ account: inputs.account, balance: 0 }];
      },
      { requires: ["REGION", "API_KEY:secret"] },
    );
    ```

**`@discover`**

Node 读取 Python 读取的每个标签，但 `@discover` 除外，它只从 Python 代码源读取。

#### 参数类型 {: #parameter-types }

| 参数 | 类型 | 说明 |
|---|---|---|
| 输入 | 任何 TypeScript 接口或类型别名 | 每个属性是一个表参数。可选属性（`?`）或带默认值的属性可以省略。 |
| 读取上下文 | 来自 `@provisa/services` 的 `ReadContext` | 携带 `filters`、`order_by`、`limit`、`columns` 和 `keys`。 |
| 表参数 | 来自 `@provisa/services` 的 `TableRef<Row>` | 仅用于 `@command` 和 `@query`。 |

#### 列类型别名 {: #column-type-aliases }

它们来自 `@provisa/sdk`；每个都是对应 TypeScript 类型的别名。

| 别名 | TypeScript 类型 | 列类型 |
|---|---|---|
| `Text` | `string` | text |
| `Double` | `number` | double |
| `BigInt` | `bigint` | bigint |
| `Boolean` | `boolean` | boolean |
| `Timestamp` | `Date` | timestamp |
| `Json` | `unknown` | json |

#### 结果类型别名 {: #result-type-aliases }

| 别名 | 展开为 | 用途 |
|---|---|---|
| `Rows<R>` | `Iterable<R>` | `@table` 返回类型 |
| `AsyncRows<R>` | `AsyncIterable<R>` | `@table` 异步返回类型 |
| `Batch<T>` | `T[]` | `@columns` 参数类型 |

---

### Go 参考 {: #go-reference }

Go 解析器是一个包。标签写在文档注释中；类型来自函数的签名。导出的顶层函数会被提供；方法和未导出的函数不会。可选的 `provisa.dev/sdk/go` 模块用标签注册函数，使编译器能在构建时检查签名。

在输入结构体之后接受 `provisa_services.ReadContext`（或 SDK 的 `provisa.ReadContext`）的函数会得到读取上下文。Go 不提供 `@discover`。

#### 标签 {: #tags }

**`@table`**

`@table` 函数首先可接受一个可选的 `context.Context`，然后是它的输入结构体和读取上下文，各自可省略；它返回 `[]T`、`([]T, error)`、`iter.Seq[T]` 或 `iter.Seq2[T, error]`。

=== "Doc comment"

    ```go
    package scoring

    import "context"

    type Risk struct {
    	Score float64 `json:"score"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    //
    // @table
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82}}, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Risk struct {
    	Score float64 `json:"score"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82}}, nil
    }

    var _ = provisa.Table[RiskInputs, Risk](ChurnRisk)
    ```

**`@table tags=a,b,c`**

一个 `@table`，其表以标签 `a`、`b` 和 `c` 注册（参见[表上的标签](#table-tags)）。

=== "Doc comment"

    ```go
    package audit

    type AuditRow struct {
    	LoadID string `json:"load_id"`
    	Rows   int64  `json:"rows"`
    }

    // LoadAudit is each load the pipeline ran.
    //
    // @table tags=technical
    func LoadAudit() []AuditRow {
    	return []AuditRow{{LoadID: "2026-12-01", Rows: 1200}}
    }
    ```

=== "SDK"

    ```go
    package audit

    import provisa "provisa.dev/sdk/go"

    type AuditRow struct {
    	LoadID string `json:"load_id"`
    	Rows   int64  `json:"rows"`
    }

    // LoadAudit is each load the pipeline ran.
    func LoadAudit() []AuditRow {
    	return []AuditRow{{LoadID: "2026-12-01", Rows: 1200}}
    }

    var _ = provisa.Table[provisa.NoInputs, AuditRow](LoadAudit, provisa.Tags("technical"))
    ```

**`@loader` / `@loader N`**

`@loader` 是接受读取上下文的 `@table`，其 `Keys` 是 join 的键，即每个键的哈希对应其输入。它返回 `map[string][]T`，即每个哈希对应该键的行。使用 `@loader N` 时，每批最多 `N` 个键。

=== "Doc comment"

    ```go
    package scoring

    import ps "provisa_services"

    type Score struct {
        CustomerID string  `json:"customer_id"`
        Score      float64 `json:"score"`
    }

    type ScoreInputs struct {
        CustomerID *string `json:"customer_id"`
    }

    // ChurnScore scores every key of a batch at once.
    //
    // @table
    // @loader
    func ChurnScore(in ScoreInputs, read ps.ReadContext) (map[string][]Score, error) {
        out := map[string][]Score{}
        for hash, key := range read.Keys {
            id, _ := key["customer_id"].(string)
            out[hash] = []Score{{CustomerID: id, Score: 0.5}}
        }
        return out, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import provisa "provisa.dev/sdk/go"

    type Score struct {
        CustomerID string  `json:"customer_id"`
        Score      float64 `json:"score"`
    }

    type ScoreInputs struct {
        CustomerID *string `json:"customer_id"`
    }

    // ChurnScore scores every key of a batch at once.
    func ChurnScore(in ScoreInputs, read provisa.ReadContext) (map[string][]Score, error) {
        out := map[string][]Score{}
        for hash, key := range read.Keys {
            id, _ := key["customer_id"].(string)
            out[hash] = []Score{{CustomerID: id, Score: 0.5}}
        }
        return out, nil
    }

    var _ = provisa.Table[ScoreInputs, Score](ChurnScore, provisa.Loader()) // or provisa.Loader(50)
    ```

**`@stream`**

`@stream` 函数返回 `iter.Seq2[T, error]`。产出时带有非 nil 错误的条目会结束流。

=== "Doc comment"

    ```go
    package audit

    import (
    	"context"
    	"iter"
    )

    type AuditEvent struct {
    	ID     int64  `json:"id"`
    	Action string `json:"action"`
    }

    type AuditInputs struct {
    	System string `json:"system"`
    }

    // AuditEvents streams audit events.
    //
    // @stream
    func AuditEvents(ctx context.Context, in AuditInputs) iter.Seq2[AuditEvent, error] {
    	return func(yield func(AuditEvent, error) bool) {
    		yield(AuditEvent{ID: 1, Action: "login"}, nil)
    	}
    }
    ```

=== "SDK"

    ```go
    package audit

    import (
    	"context"
    	"iter"

    	provisa "provisa.dev/sdk/go"
    )

    type AuditEvent struct {
    	ID     int64  `json:"id"`
    	Action string `json:"action"`
    }

    type AuditInputs struct {
    	System string `json:"system"`
    }

    // AuditEvents streams audit events.
    func AuditEvents(ctx context.Context, in AuditInputs) iter.Seq2[AuditEvent, error] {
    	return func(yield func(AuditEvent, error) bool) {
    		yield(AuditEvent{ID: 1, Action: "login"}, nil)
    	}
    }

    var _ = provisa.Stream[AuditInputs, AuditEvent](AuditEvents)
    ```

**`@command`**

=== "Doc comment"

    ```go
    package orders

    // CancelOrder cancels one order.
    //
    // @command
    func CancelOrder(orderID int) (bool, error) {
    	return true, nil
    }
    ```

=== "SDK"

    ```go
    package orders

    import provisa "provisa.dev/sdk/go"

    // CancelOrder cancels one order.
    func CancelOrder(orderID int) (bool, error) {
    	return true, nil
    }

    var _ = provisa.Command(CancelOrder)
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

`@update` 和 `@delete` 的写法相同，使用 `provisa.Update` 和 `provisa.Delete`。

=== "Doc comment"

    ```go
    package orders

    type Order struct {
    	ID    int64   `json:"id"`
    	Total float64 `json:"total"`
    }

    // AddOrders inserts orders.
    //
    // @command
    // @insert orders
    func AddOrders(rows []Order) (int, error) {
    	return len(rows), nil
    }
    ```

=== "SDK"

    ```go
    package orders

    import provisa "provisa.dev/sdk/go"

    type Order struct {
    	ID    int64   `json:"id"`
    	Total float64 `json:"total"`
    }

    // AddOrders inserts orders.
    func AddOrders(rows []Order) (int, error) {
    	return len(rows), nil
    }

    var _ = provisa.Command(AddOrders, provisa.Insert("orders"))
    ```

**`@query`**

=== "Doc comment"

    ```go
    package stores

    // TableRef is a governed table the function takes; Provisa knows it by its name.
    type TableRef[Row any] struct {
    	Ref string `json:"ref"`
    }

    type Store struct {
    	ID     int64  `json:"id"`
    	Region string `json:"region"`
    }

    type Region struct {
    	Code string `json:"code"`
    }

    type Match struct {
    	StoreID int64  `json:"store_id"`
    	Region  string `json:"region"`
    }

    // StoresInRegions matches stores to regions.
    //
    // @query
    func StoresInRegions(stores TableRef[Store], regions TableRef[Region]) ([]Match, error) {
    	return nil, nil
    }
    ```

=== "SDK"

    ```go
    package stores

    import provisa "provisa.dev/sdk/go"

    type Store struct {
    	ID     int64  `json:"id"`
    	Region string `json:"region"`
    }

    type Region struct {
    	Code string `json:"code"`
    }

    type Match struct {
    	StoreID int64  `json:"store_id"`
    	Region  string `json:"region"`
    }

    // StoresInRegions matches stores to regions.
    func StoresInRegions(stores provisa.TableRef[Store], regions provisa.TableRef[Region]) ([]Match, error) {
    	return nil, nil
    }

    var _ = provisa.Query(StoresInRegions)
    ```

**`@columns`**

=== "Doc comment"

    ```go
    package addresses

    import "strings"

    type Address struct {
    	Street string `json:"street"`
    	City   string `json:"city"`
    }

    // ParseAddress parses raw addresses.
    //
    // @columns
    func ParseAddress(raw []string) ([]Address, error) {
    	out := make([]Address, len(raw))
    	for i, line := range raw {
    		street, city, _ := strings.Cut(line, ",")
    		out[i] = Address{Street: street, City: strings.TrimSpace(city)}
    	}
    	return out, nil
    }
    ```

=== "SDK"

    ```go
    package addresses

    import (
    	"strings"

    	provisa "provisa.dev/sdk/go"
    )

    type Address struct {
    	Street string `json:"street"`
    	City   string `json:"city"`
    }

    // ParseAddress parses raw addresses.
    func ParseAddress(raw []string) ([]Address, error) {
    	out := make([]Address, len(raw))
    	for i, line := range raw {
    		street, city, _ := strings.Cut(line, ",")
    		out[i] = Address{Street: street, City: strings.TrimSpace(city)}
    	}
    	return out, nil
    }

    var _ = provisa.Columns(ParseAddress)
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

=== "Doc comment"

    ```go
    package stores

    // TableRef is a governed table the function takes; Provisa knows it by its name.
    type TableRef[Row any] struct {
    	Ref string `json:"ref"`
    }

    type Store struct {
    	ID int64 `json:"id"`
    }

    type Region struct {
    	ID int64 `json:"id"`
    }

    type Changed struct {
    	StoreID  int64 `json:"store_id"`
    	RegionID int64 `json:"region_id"`
    	Removed  bool  `json:"removed"`
    	Seq      int64 `json:"seq"`
    }

    // StoreRegionChanges returns matches changed since the cursor.
    //
    // @change table=store_regions
    // @change key=store_id,region_id
    // @change removed=removed
    // @change cursor=seq
    func StoreRegionChanges(stores TableRef[Store], regions TableRef[Region], since *int64) ([]Changed, error) {
    	return nil, nil
    }
    ```

=== "SDK"

    ```go
    package stores

    import provisa "provisa.dev/sdk/go"

    type Store struct {
    	ID int64 `json:"id"`
    }

    type Region struct {
    	ID int64 `json:"id"`
    }

    type Changed struct {
    	StoreID  int64 `json:"store_id"`
    	RegionID int64 `json:"region_id"`
    	Removed  bool  `json:"removed"`
    	Seq      int64 `json:"seq"`
    }

    // StoreRegionChanges returns matches changed since the cursor.
    func StoreRegionChanges(stores provisa.TableRef[Store], regions provisa.TableRef[Region], since *int64) ([]Changed, error) {
    	return nil, nil
    }

    var _ = provisa.Change(StoreRegionChanges, "store_regions", []string{"store_id", "region_id"}, "removed", "seq")
    ```

**`@on-start`**

=== "Doc comment"

    ```go
    package life

    import "context"

    var region string

    // Setup runs once on start.
    //
    // @on-start
    func Setup(ctx context.Context, values map[string]string) error {
    	region = values["region"]
    	return nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    var region string

    // Setup runs once on start.
    func Setup(ctx context.Context, values map[string]string) error {
    	region = values["region"]
    	return nil
    }

    var _ = provisa.OnStart(Setup)
    ```

**`@on-stop`**

=== "Doc comment"

    ```go
    package life

    import "context"

    // Teardown runs once on stop.
    //
    // @on-stop
    func Teardown(ctx context.Context) error {
    	return nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    // Teardown runs once on stop.
    func Teardown(ctx context.Context) error {
    	return nil
    }

    var _ = provisa.OnStop(Teardown)
    ```

**`@health`**

=== "Doc comment"

    ```go
    package life

    import "context"

    // Status returns the code's health.
    //
    // @health
    func Status(ctx context.Context) (string, error) {
    	return "ok", nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    // Status returns the code's health.
    func Status(ctx context.Context) (string, error) {
    	return "ok", nil
    }

    var _ = provisa.Health(Status)
    ```

**`@requires NAME` / `@requires NAME:secret`**

=== "Doc comment"

    ```go
    package feeds

    import "context"

    type Row struct {
    	ID int64 `json:"id"`
    }

    type Inputs struct {
    	AccountID string `json:"account_id"`
    }

    // Fetch fetches rows.
    //
    // @table
    // @requires REGION
    // @requires API_KEY:secret
    func Fetch(ctx context.Context, in Inputs) ([]Row, error) {
    	return []Row{{ID: 1}}, nil
    }
    ```

=== "SDK"

    ```go
    package feeds

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Row struct {
    	ID int64 `json:"id"`
    }

    type Inputs struct {
    	AccountID string `json:"account_id"`
    }

    // Fetch fetches rows.
    func Fetch(ctx context.Context, in Inputs) ([]Row, error) {
    	return []Row{{ID: 1}}, nil
    }

    var _ = provisa.Table[Inputs, Row](Fetch, provisa.Requires("REGION"), provisa.Requires("API_KEY", provisa.Secret))
    ```

**`@discover`**

Go 不提供：`@discover` 只从 Python 代码源读取，带有它的 Go 函数会按名称被拒绝。

#### 字段命名 {: #field-naming }

字段的命名方式与 `encoding/json` 一致：用 `json` 结构体标签，没有标签时用 Go 字段名。带有具名常量的 `string` 类型是这些值的枚举。`time.Time` 是时间戳。

#### 列类型别名 {: #column-type-aliases }

它们来自 `provisa.dev/sdk/go`。

| 别名 | Go 类型 | 列类型 |
|---|---|---|
| `Text` | `string` | text |
| `BigInt` | `int64` | bigint |
| `Double` | `float64` | double |
| `Boolean` | `bool` | boolean |
| `Timestamp` | `time.Time` | timestamp |
| `Json` | `any` | json |

#### 特殊类型 {: #special-types }

当 `Table` 或 `Stream` 函数不接受输入结构体时，`provisa.NoInputs` 代表 `I`。`provisa_services.ReadContext`（SDK 写法中是 `provisa.ReadContext`）是读取上下文。`provisa.TableRef[Row]` 是受治理表参数的类型；文档注释来源则声明它自己的泛型 `TableRef` 类型，Provisa 同样按名称识别它。

---

### Rust 参考 {: #rust-reference }

Rust 解析器是一个库 crate。标签写在 `///` 文档注释中；类型来自函数的签名。只有 crate 根部的 `pub fn` 条目会被提供。可选的 `provisa-sdk` crate 把函数及其标签注册为编译期常量，编译器会让每个函数遵守其标签的形态。

Rust 函数既不是 `async` 也不是泛型。Rust 读取 Python 读取的每个标签，但 `@discover` 除外，它只从 Python 代码源读取。

#### 标签 {: #tags }

把每个标签单独写在函数文档注释的一行，或者在 crate 根部用 SDK 宏注册函数。

**`@table`**

函数返回表的行：`Vec<T>`、`impl Iterator<Item = T>`，或二者包在 `Result` 内。它可以不接受任何参数，或接受它的输入结构体、它的读取上下文，或先接受输入结构体再接受读取上下文。

=== "Doc comment"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Region {
        pub code: String,
        pub name: String,
    }

    /// Sales regions.
    ///
    /// @table
    pub fn regions() -> Vec<Region> {
        vec![Region { code: "emea".into(), name: "Europe, Middle East and Africa".into() }]
    }
    ```

=== "SDK"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Region {
        pub code: String,
        pub name: String,
    }

    /// Sales regions.
    pub fn regions() -> Vec<Region> {
        vec![Region { code: "emea".into(), name: "Europe, Middle East and Africa".into() }]
    }

    provisa_sdk::table!(regions);
    ```

**`@loader` / `@loader N`**

把 `@table` 函数标记为批量加载器。Provisa 对每批 join 键调用它一次，并在读取上下文的 `keys` 中传入这些键，即每个键的哈希对应该键。使用 `@loader N` 时，每批最多 `N` 个键。

Rust 的 loader 返回从每个键的哈希到该键的行的映射，即 `HashMap<String, Vec<T>>` 或 `BTreeMap`。不属于 join 的表读取不给出键；函数在任意一个键下应答它自己的输入，Provisa 会采用每个键的行。

=== "Doc comment"

    ```rust
    use std::collections::HashMap;

    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct ScoreInputs {
        pub customer_id: Option<String>,
    }

    #[derive(Serialize)]
    pub struct Score {
        pub customer_id: String,
        pub score: f64,
    }

    /// The read context, as much of it as this code reads.
    #[derive(Deserialize)]
    pub struct ReadContext {
        pub keys: Option<HashMap<String, HashMap<String, String>>>,
    }

    /// Churn score of each customer in the batch.
    ///
    /// @table
    /// @loader
    pub fn churn_score(inputs: ScoreInputs, context: ReadContext) -> HashMap<String, Vec<Score>> {
        let keys = match context.keys {
            Some(keys) => keys,
            None => HashMap::from([(String::new(), inputs.customer_id.map(|id| ("customer_id".to_string(), id)).into_iter().collect())]),
        };
        keys.into_iter()
            .filter_map(|(hash, key)| {
                let id = key.get("customer_id")?.clone();
                Some((hash, vec![Score { customer_id: id, score: 0.82 }]))
            })
            .collect()
    }
    ```

=== "SDK"

    ```rust
    use std::collections::HashMap;

    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct ScoreInputs {
        pub customer_id: Option<String>,
    }

    #[derive(Serialize)]
    pub struct Score {
        pub customer_id: String,
        pub score: f64,
    }

    /// The read context, as much of it as this code reads.
    #[derive(Deserialize)]
    pub struct ReadContext {
        pub keys: Option<HashMap<String, HashMap<String, String>>>,
    }

    /// Churn score of each customer in the batch.
    pub fn churn_score(inputs: ScoreInputs, context: ReadContext) -> HashMap<String, Vec<Score>> {
        let keys = match context.keys {
            Some(keys) => keys,
            None => HashMap::from([(String::new(), inputs.customer_id.map(|id| ("customer_id".to_string(), id)).into_iter().collect())]),
        };
        keys.into_iter()
            .filter_map(|(hash, key)| {
                let id = key.get("customer_id")?.clone();
                Some((hash, vec![Score { customer_id: id, score: 0.82 }]))
            })
            .collect()
    }

    provisa_sdk::table!(churn_score, loader = true); // or loader = 50 for a batch of fifty
    ```

**`@stream`**

函数返回迭代器，在提供订阅的接口上，每一行在产出时即被交付。`Result<T, E>` 类型的条目会以其错误结束流。它接受 `@table` 函数所接受的内容。

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct AuditInputs {
        pub since: i64,
    }

    #[derive(Serialize)]
    pub struct AuditEvent {
        pub seq: i64,
        pub action: String,
    }

    /// Audit events, each as it happens.
    ///
    /// @stream
    pub fn audit_events(inputs: AuditInputs) -> impl Iterator<Item = Result<AuditEvent, String>> {
        (inputs.since..).map(|seq| Ok(AuditEvent { seq, action: "login".into() }))
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct AuditInputs {
        pub since: i64,
    }

    #[derive(Serialize)]
    pub struct AuditEvent {
        pub seq: i64,
        pub action: String,
    }

    /// Audit events, each as it happens.
    pub fn audit_events(inputs: AuditInputs) -> impl Iterator<Item = Result<AuditEvent, String>> {
        (inputs.since..).map(|seq| Ok(AuditEvent { seq, action: "login".into() }))
    }

    provisa_sdk::stream!(audit_events);
    ```

**`@command`**

命令按值接受其参数，每个都用 serde 解码。末尾的 `Result` 是它失败的方式。

=== "Doc comment"

    ```rust
    /// Cancel one order.
    ///
    /// @command
    pub fn cancel_order(order_id: i64) -> Result<bool, String> {
        if order_id < 0 {
            return Err(format!("there is no order {order_id}"));
        }
        Ok(true)
    }
    ```

=== "SDK"

    ```rust
    /// Cancel one order.
    pub fn cancel_order(order_id: i64) -> Result<bool, String> {
        if order_id < 0 {
            return Err(format!("there is no order {order_id}"));
        }
        Ok(true)
    }

    provisa_sdk::command!(cancel_order);
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

把 `@command` 绑定到代码中某张表，作为该表的插入、更新或删除。

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize, Deserialize)]
    pub struct Order {
        pub id: i64,
        pub total: f64,
    }

    /// Every order.
    ///
    /// @table
    pub fn orders() -> Vec<Order> {
        Vec::new()
    }

    /// Insert orders.
    ///
    /// @command
    /// @insert orders
    pub fn add_orders(rows: Vec<Order>) -> Result<i64, String> {
        Ok(rows.len() as i64)
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize, Deserialize)]
    pub struct Order {
        pub id: i64,
        pub total: f64,
    }

    /// Every order.
    pub fn orders() -> Vec<Order> {
        Vec::new()
    }

    /// Insert orders.
    pub fn add_orders(rows: Vec<Order>) -> Result<i64, String> {
        Ok(rows.len() as i64)
    }

    provisa_sdk::table!(orders);
    provisa_sdk::command!(add_orders, insert = "orders");
    ```

**`@query`**

类型为查询的命令。类型为 `TableRef<Row>` 的参数接受一张受治理的表，其列就是 `Row` 的字段。请在您的 crate 中声明 `TableRef`；Provisa 按名称识别它。

=== "Doc comment"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
        pub region: String,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Match {
        pub store_id: i64,
        pub region: String,
    }

    /// Match stores to regions.
    ///
    /// @query
    pub fn stores_in_regions(stores: TableRef<Store>, regions: TableRef<Region>) -> Result<Vec<Match>, String> {
        let _ = (stores.name, regions.name);
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
        pub region: String,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Match {
        pub store_id: i64,
        pub region: String,
    }

    /// Match stores to regions.
    pub fn stores_in_regions(stores: TableRef<Store>, regions: TableRef<Region>) -> Result<Vec<Match>, String> {
        let _ = (stores.name, regions.name);
        Ok(Vec::new())
    }

    provisa_sdk::query!(stores_in_regions);
    ```

**`@columns`**

批量列转换：每个参数是一个输入列的值（一个 `Vec`），结果为每个输入行包含一行。

=== "Doc comment"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Address {
        pub street: String,
        pub city: String,
    }

    /// Parse raw addresses.
    ///
    /// @columns
    pub fn parse_address(raw: Vec<String>) -> Result<Vec<Address>, String> {
        raw.iter()
            .map(|line| match line.split_once(',') {
                Some((street, city)) => Ok(Address { street: street.trim().into(), city: city.trim().into() }),
                None => Err(format!("{line} has no city")),
            })
            .collect()
    }
    ```

=== "SDK"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Address {
        pub street: String,
        pub city: String,
    }

    /// Parse raw addresses.
    pub fn parse_address(raw: Vec<String>) -> Result<Vec<Address>, String> {
        raw.iter()
            .map(|line| match line.split_once(',') {
                Some((street, city)) => Ok(Address { street: street.trim().into(), city: city.trim().into() }),
                None => Err(format!("{line} has no city")),
            })
            .collect()
    }

    provisa_sdk::columns!(parse_address);
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

保持落地表 `T` 新鲜的函数，会得到它上次运行的游标。每个参数各占一行 `@change`。

=== "Doc comment"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Changed {
        pub store_id: i64,
        pub region_id: String,
        pub removed: bool,
        pub seq: i64,
    }

    /// Matches changed since the cursor.
    ///
    /// @change table=store_regions
    /// @change key=store_id,region_id
    /// @change removed=removed
    /// @change cursor=seq
    pub fn store_region_changes(
        stores: TableRef<Store>,
        regions: TableRef<Region>,
        since: Option<i64>,
    ) -> Result<Vec<Changed>, String> {
        let _ = (stores.name, regions.name, since);
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Changed {
        pub store_id: i64,
        pub region_id: String,
        pub removed: bool,
        pub seq: i64,
    }

    /// Matches changed since the cursor.
    pub fn store_region_changes(
        stores: TableRef<Store>,
        regions: TableRef<Region>,
        since: Option<i64>,
    ) -> Result<Vec<Changed>, String> {
        let _ = (stores.name, regions.name, since);
        Ok(Vec::new())
    }

    provisa_sdk::change!(
        store_region_changes,
        table = "store_regions",
        key = ["store_id", "region_id"],
        removed = "removed",
        cursor = "seq",
    );
    ```

**`@on-start`**

代码启动时调用一次，不带参数，或带设置值，作为一个从名称到值的映射。

=== "Doc comment"

    ```rust
    use std::collections::HashMap;

    /// Called once on start.
    ///
    /// @on-start
    pub fn setup(values: HashMap<String, String>) -> Result<(), String> {
        match values.get("REGION") {
            Some(_) => Ok(()),
            None => Err("no REGION is set up".into()),
        }
    }
    ```

=== "SDK"

    ```rust
    use std::collections::HashMap;

    /// Called once on start.
    pub fn setup(values: HashMap<String, String>) -> Result<(), String> {
        match values.get("REGION") {
            Some(_) => Ok(()),
            None => Err("no REGION is set up".into()),
        }
    }

    provisa_sdk::on_start!(setup);
    ```

**`@on-stop`**

代码停止时调用一次。不接受任何参数。

=== "Doc comment"

    ```rust
    /// Called once on stop.
    ///
    /// @on-stop
    pub fn teardown() {}
    ```

=== "SDK"

    ```rust
    /// Called once on stop.
    pub fn teardown() {}

    provisa_sdk::on_stop!(teardown);
    ```

**`@health`**

以文本形式返回代码的状态。`ok` 或 `healthy` 表示健康；其他任何文本说明哪里出了问题。

=== "Doc comment"

    ```rust
    /// Returns the code's status.
    ///
    /// @health
    pub fn status() -> &'static str {
        "ok"
    }
    ```

=== "SDK"

    ```rust
    /// Returns the code's status.
    pub fn status() -> &'static str {
        "ok"
    }

    provisa_sdk::health!(status);
    ```

**`@requires NAME` / `@requires NAME:secret`**

声明代码需要的设置值或密钥。在 SDK 中，`requires` 和 `secret` 是除 `on_stop!` 和 `health!` 之外任何注册的选项。

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct Inputs {
        pub region: String,
    }

    #[derive(Serialize)]
    pub struct Row {
        pub id: i64,
    }

    /// Fetch rows.
    ///
    /// @table
    /// @requires REGION
    /// @requires API_KEY:secret
    pub fn fetch(inputs: Inputs) -> Result<Vec<Row>, String> {
        let _ = inputs.region;
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct Inputs {
        pub region: String,
    }

    #[derive(Serialize)]
    pub struct Row {
        pub id: i64,
    }

    /// Fetch rows.
    pub fn fetch(inputs: Inputs) -> Result<Vec<Row>, String> {
        let _ = inputs.region;
        Ok(Vec::new())
    }

    provisa_sdk::table!(fetch, requires = "REGION", secret = "API_KEY");
    ```

#### 参数类型 {: #parameter-types }

| 参数 | 类型 | 说明 |
|---|---|---|
| 输入 | 派生 `Deserialize` 的结构体 | 用于 `@table` 和 `@stream`。每个字段是一个表参数；`Option` 字段是可选的。 |
| 读取上下文 | 代码声明并命名为 `ReadContext` 的结构体 | 用于 `@table` 和 `@stream`，位于输入之后。声明您读取的 `filters`、`order_by`、`limit`、`columns` 和 `keys` 字段。 |
| 表参数 | 代码声明并命名为 `TableRef<Row>` 的泛型结构体 | 仅用于 `@command` 和 `@query`。行类型的字段声明输入列。 |
| 命令参数 | serde 可解码的任何类型，按值接受 | 从不借用。 |

#### 字段命名 {: #field-naming }

字段的命名方式与 serde 一致：`rename`、`rename_all`、`skip`、`flatten` 和 `default` 都会被读取。由单元变体组成的枚举成为其变体名称（或它们的 `rename` 值）的枚举。

#### 列类型别名 {: #column-type-aliases }

它们来自 `provisa-sdk`。

| 别名 | Rust 类型 | 列类型 |
|---|---|---|
| `Text` | `String` | text |
| `BigInt` | `i64` | bigint |
| `Double` | `f64` | double |
| `Boolean` | `bool` | boolean |

对于 timestamp、date、numeric 和 json 列：请直接使用 `chrono::DateTime`、`chrono::NaiveDate`、`rust_decimal::Decimal` 和 `serde_json::Value`。

#### 结果和流类型别名 {: #result-and-stream-type-aliases }

| 别名 | 展开为 | 用途 |
|---|---|---|
| `Rows<T>` | `Vec<T>` | `@table` 返回类型 |
| `Stream<T>` | `Box<dyn Iterator<Item = T>>` | `@stream` 返回类型 |
| `Batch<T>` | `Vec<T>` | `@columns` 参数类型 |
| `Results<T>` | `Vec<T>` | `@columns` 返回类型 |

SDK 没有 serde 依赖，因此它既不声明 `TableRef` 也不声明 `ReadContext`。请在您的 crate 中各自声明；Provisa 按名称识别它们。

---

### Spark 参考 {: #spark-reference }

Spark 数据源没有脚本。它是到集群的连接，集群所持有的内容由其目录提供。集群不持有的逻辑是普通的 Python 代码源：其函数按数据源的名称打开 Spark 数据源的会话，并在该数据源的集群上运行。

该 Python 代码源需要在它自己的依赖中包含 Spark Connect 客户端：`pyspark-client`，版本与集群的 Spark 一致。PyPI 仅提供它的 sdist，而代码源只安装 wheel，因此请随代码一起提供它的 wheel，在代码的 `requirements.txt` 中按路径和哈希指明，或者从组织的包索引提供该 wheel。worker 通过其出口代理访问集群，因此集群的主机必须在出口允许列表中（[沙箱](#the-sandbox)），与代码调用的任何地址一样。

#### 打开会话 {: #opening-a-session }

`provisa_services.spark.session(name)` 返回名为 `name` 的 Spark 数据源所在集群上的 `SparkSession`：即数据源自己的集群，或者当数据源没有指定集群时为组织的默认 Spark 集群，并使用其存储的凭据。Provisa 会把打开的每个会话记录到组织的审计记录中。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps


    @dataclass
    class SalesRow:
        region: str
        amount: float


    def sales() -> list[SalesRow]:
        """Daily sales by region.

        @table
        """
        spark = ps.spark.session("lakehouse")
        df = spark.sql("SELECT region, SUM(amount) AS amount FROM delta.sales GROUP BY region")
        return [SalesRow(r.region, r.amount) for r in df.collect()]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_sdk import table


    @dataclass
    class SalesRow:
        region: str
        amount: float


    @table
    def sales() -> list[SalesRow]:
        """Daily sales by region."""
        spark = ps.spark.session("lakehouse")
        df = spark.sql("SELECT region, SUM(amount) AS amount FROM delta.sales GROUP BY region")
        return [SalesRow(r.region, r.amount) for r in df.collect()]
    ```

#### 集群上的受治理表 {: #governed-tables-on-the-cluster }

`@query` 可以把受治理的 Provisa 表作为 `TableRef` 参数。`provisa_services.spark.dataframe(session, table)` 以调用角色的身份通过 Arrow Flight SQL 读取该表，并把它的行作为 `DataFrame` 交给会话，因此集群只看到该角色可以读取的行和列。

=== "Docstring"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_services import TableRef


    @dataclass
    class Order:
        region: str
        amount: float


    @dataclass
    class Total:
        region: str
        amount: float


    def regional_totals(orders: TableRef[Order]) -> list[Total]:
        """Totals of governed orders by region.

        @query
        """
        spark = ps.spark.session("lakehouse")
        frame = ps.spark.dataframe(spark, orders).groupBy("region").sum("amount")
        return [Total(r[0], r[1]) for r in frame.collect()]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Order:
        region: str
        amount: float


    @dataclass
    class Total:
        region: str
        amount: float


    @query
    def regional_totals(orders: TableRef[Order]) -> list[Total]:
        """Totals of governed orders by region."""
        spark = ps.spark.session("lakehouse")
        frame = ps.spark.dataframe(spark, orders).groupBy("region").sum("amount")
        return [Total(r[0], r[1]) for r in frame.collect()]
    ```

#### 调用 {: #calls }

| 调用 | 它给您什么 |
|---|---|
| `provisa_services.spark.session(name)` | 名为 `name` 的 Spark 数据源所在集群上的 `SparkSession`，使用其存储的凭据。 |
| `provisa_services.spark.dataframe(session, table)` | 把受治理的 `TableRef` 参数作为该会话上的 `DataFrame`，以调用角色的身份通过 Arrow Flight SQL 读取。 |

#### 列类型 {: #column-types }

适用与任何 Python 解析器相同的 Python 类型映射。参见 [Python 参考](#python-reference)中的列类型表。

