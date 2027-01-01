<!-- markdownlint-disable MD046 -->
<!-- MD046 off: mkdocs-material `===` content-tab bodies are indented, which the linter
     misreads as indented code blocks; the fenced code blocks below are required for rendering. -->

# 数据建模（Entities 与 Facts） {: #data-modeling-entities-facts }

Provisa 提供两个声明式原语 `entity` 和 `fact`，涵盖了构成每个星型模型和每个 Data Vault 的基本构件。声明规格，Provisa 就会把它精确转换为您原本需要手写的物化视图、双时态和关系定义。

## Entity 与 Fact 是什么 {: #what-entities-and-facts-are }

**entity** 是源关系的一个带键、去重、可选历史化的投影。你为其命名、指向一个数据源、
声明 entity key 和要保留的属性，并选择一种历史模式。Provisa 会编写视图的 SQL 并注册该
物化视图。启用历史时，该物化视图为双时态。
此时它将 entity key 声明为 `business_key`，并附上你指定的有效时间列和记录时间列。

**fact** 是一个连到实体键的联接，归约到声明的粒度，并带有聚合度量。Provisa 会写出一个聚合 MV 查询（`GROUP BY` 粒度 + 外键列），并为每个声明的维度链接注册一个关系。没有度量的 fact 是纯键集合，也就是 Data Vault 的 link 模式。

这两种构造都是 IR。生成的定义可以在引擎之间迁移而无需重新建模：在 Oracle 或 Databricks 中物化，或在 MPP 引擎上保持虚拟。

## 历史模式 {: #history-modes }

entity 有三种可用模式：

| 模式 | 含义 |
| --- | --- |
| `none` | 仅当前状态，无历史。 |
| `scd2` | 追踪每次变更，以 entity key 为键。 |
| `snapshot` | 追踪每次刷新，以 entity key 为键。 |

`scd2` 和 `snapshot` 都保留每个版本，由 Provisa 决定如何存储。两者都需要一个有效时间列和一个记录时间列（`validTime`、`recordedTime`）：业务赋予该记录的日期，以及该版本何时录入或修改。[带历史的视图](configuration.md#views-with-history-time-travel)解释这两种时间。

fact 没有自己的历史模式；它们在时间上的覆盖来自下层实体的历史。

## 度量与聚合 {: #measures-and-aggregations }

度量以 `column:agg` 对的形式声明。支持的聚合方式：

`sum` &nbsp;`avg` &nbsp;`min` &nbsp;`max` &nbsp;`count`

默认聚合方式为 `sum`。

## 实例演练：Customer entity + Sales fact {: #worked-example-customer-entity-sales-fact }

### 源表 {: #the-source-tables }

- `raw.customers`——id、name、region、tier, effective_date, updated_at
- `raw.orders`——order_id、customer_id、amount、quantity

### 注册 Customer entity {: #register-the-customer-entity }

=== "Admin UI"

    1. 打开 **Tables**，点击 **+ Model**。
    2. 选择 **Entity (dimension)**。
    3. 填写表单：
       - **Name：** `Customer`
       - **Source relation：** `raw.customers`
       - **Domain：** *（你的 domain）*
       - **Business key：** `id`
       - **Attributes：** `name, region, tier`
       - **Keep history：** `Bitemporal`
       - **Valid time：** `effective_date`
       - **Recorded time：** `updated_at`
    4. 点击 **Create**。

=== "GraphQL API"

    ```graphql
    mutation {
      registerEntity(input: {
        name: "Customer"
        source: "raw.customers"
        domainId: "sales"
        key: ["id"]
        attributes: ["name", "region", "tier"]
        history: "scd2"
        validTime: "effective_date"
        recordedTime: "updated_at"
      }) {
        success
        message
      }
    }
    ```

Provisa 会生成并注册这个双时态物化视图：

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- registered as a bitemporal MV: business_key ["id"], valid_time effective_date,
-- recorded_time updated_at
```

### 注册 Sales fact {: #register-the-sales-fact }

=== "Admin UI"

    1. 再次点击 **+ Model**。
    2. 选择 **Fact**。
    3. 填写表单：
       - **Name：** `Sales`
       - **Source relation：** `raw.orders`
       - **Domain：** *（你的 domain）*
       - **Grain：** `order_id`
       - **Measures：** `amount:sum, quantity:sum`
       - **Dimensions：** `Customer:customer_id`
    4. 点击 **Create**。

=== "GraphQL API"

    ```graphql
    mutation {
      registerFact(input: {
        name: "Sales"
        source: "raw.orders"
        domainId: "sales"
        grain: ["order_id"]
        measures: [
          { column: "amount", agg: "sum" }
          { column: "quantity", agg: "sum" }
        ]
        dimensions: [
          { entity: "Customer", via: "customer_id" }
        ]
      }) {
        success
        message
      }
    }
    ```

Provisa 会生成并注册：

```sql
SELECT "order_id", "customer_id",
       SUM("amount") AS "amount",
       SUM("quantity") AS "quantity"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id"
```

外加一个注册的关系：`Sales.customer_id → Customer`（基数：many-to-one）。

## Model 表单（管理界面） {: #the-model-form-admin-ui }

**+ Model** 按钮出现在 **Tables** 页面（提示："Model an entity or fact (star schema / Data Vault)"）。点击它会打开实体/事实表单。按钮旁边的箭头会打开一个菜单，有三个选项：

| 菜单项 | 打开内容 |
| --- | --- |
| **Entity/Fact** | 实体/事实表单，与点击 **+ Model** 相同 |
| **Star Schema** | [星型模式向导](#the-modeling-wizards) |
| **Data Vault** | [Data Vault 向导](#the-modeling-wizards) |

每个选项都会在表列表旁边的详情面板中打开。

实体/事实表单顶部的分段控件在 **Entity (dimension)** 和 **Fact** 之间切换。

### Entity 字段 {: #entity-fields }

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| Name | 是 | 目录中的物化视图名称 |
| Source relation | 是 | 点分关系，例如 `raw.customers` |
| Domain | 是 | 物化视图所属的 domain |
| Business key | 是 | 逗号分隔的键列，例如 `id` |
| Attributes | 否 | 逗号分隔的属性列，例如 `name, region, tier` |
| Keep history (Time Travel) | 否 | `Off` 或 `Bitemporal`；默认为 `Off` |
| Valid time | 启用历史时 | 保存业务赋予该记录的日期的列 |
| Recorded time | 启用历史时 | 保存该版本何时录入或修改的列 |

### Fact 字段 {: #fact-fields }

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| Name | 是 | 目录中的物化视图名称 |
| Source relation | 是 | 点分关系，例如 `raw.orders` |
| Domain | 是 | 物化视图所属的 domain |
| Grain | 是 | 逗号分隔的粒度列，例如 `order_id` |
| Measures | 否 | 逗号分隔的 `col:agg` 对，例如 `amount:sum, quantity:sum` |
| Dimensions | 否 | 逗号分隔的 `Entity:fk_column` 对，例如 `Customer:customer_id` |

当度量中省略 `agg`（写 `amount` 而非 `amount:sum`）时，默认值为 `sum`。

## 建模向导 {: #the-modeling-wizards }

如果您习惯用星型模式或 Data Vault 思考，就不必自己把设计转换成实体和事实。**+ Model** 菜单上的 **Star Schema** 和 **Data Vault** 项各自打开一个向导，用该方法自己的术语提问，然后创建答案所需的实体、事实和关系。向导通过与表单相同的 `registerEntity` 和 `registerFact` 降级流程创建表，因此它们生成的就是普通的实体和事实。

尚未完成的步骤会说明它还缺什么。请在第一步选择域；向导创建的每张表都注册在该域中。

### 星型模式向导 {: #star-schema-wizard }

| 步骤 | 询问内容 |
| --- | --- |
| Business process | 事实所记录的流程（它为事实表命名）、记录其事件的已注册表，以及事实类型：事务型、周期快照型或累积快照型 |
| Grain | 事实的一行代表什么，用文字描述，并给出标识它的列 |
| Dimensions | 对每个维度：其名称、指向它的事实列，以及要共享的现有维度（一致性维度）或它自己的表、键和属性。它如何处理变化：类型 1（覆盖）、类型 2（保留每个版本）或快照。类型 2 和快照需要有效时间列和记录时间列 |
| Measures | 数值列，每列带有其聚合方式，以及它是可加、半可加还是不可加 |

每个新维度都会成为以其业务键为键的实体；类型 2 或快照对应 `scd2` 或 `snapshot` 历史。事实则成为按所声明粒度的事实，并带有指向每个维度的维度链接。

### Data Vault 向导 {: #data-vault-wizard }

| 步骤 | 询问内容 |
| --- | --- |
| Hubs and business keys | 对每个核心业务概念：其名称、加载它的记录源、其业务键，以及一张可选的 same-as 表，用于把主键与重复键配对 |
| Links | 对每个工作单元：链接表、它所关联的两个或更多枢纽及每个枢纽的键列，以及该关系是否可以终止 |
| Satellites | 对每个卫星：它所描述的枢纽或链接、其表、保存该枢纽或链接键的列、其属性、为何将它们分组（来源、变化速率或敏感度），以及一个可选的多活动键。历史深度（每个版本，或仅当前值）适用于所有卫星 |
| Business vault | 可选规则，用于从原始保险库派生值，例如 `lifetime value = sum of order totals` |

每个答案会变成什么：

| Data Vault 构件 | 创建为 |
| --- | --- |
| Hub | 以业务键为键、没有历史的实体 |
| Same-as link | 没有度量的事实，把该枢纽与自身相关联 |
| Link | 没有度量的事实，其粒度是参与方的键，并与每个枢纽相关联 |
| Effectivity satellite（可以终止的链接） | 以链接的键为键、带有效时间和记录时间的实体，并与其链接相关联 |
| Satellite | 以其枢纽的业务键（加上多活动键，如果有）为键的实体，并与其枢纽相关联 |
| Link satellite | 以链接的键为键的实体，并与其链接相关联 |
| Business vault rule | 不创建。它会写入其所派生自的表的描述中，供您构建为视图 |

每个卫星和 effectivity satellite 都以多对一与其枢纽或链接相关联，因此查询可以从枢纽走到它的描述性历史。选择 **Every version** 时，卫星保留 `scd2` 历史，并需要有效时间列和记录时间列。

### 审核并创建 {: #review-and-create }

在创建任何内容之前，最后一步会显示每个答案在 Provisa 中会变成什么。每张表都列为实体或事实，附带其键或粒度、历史、度量、关系以及描述草稿。其名称已按该方法的约定预填，您可以在那里编辑。

| 方法 | 前缀 |
| --- | --- |
| 星型模式 | `dim_`、`fact_` |
| Data Vault | `hub_`、`lnk_`、`sat_` |

例如，概念“Customer”的枢纽会被建议命名为 `hub_customer`，而链接“places order”的 effectivity satellite 会被建议命名为 `sat_places_order_effectivity`。如果查询这些表的人不应看到前缀，请清除它。

**Create** 会先注册实体，再注册事实，最后注册关系。第一次拒绝就会停止。已创建的表保持已创建状态，结果会把每张表列为已创建、被拒绝（附原因）或未创建。

向导只负责创建。它从不编辑或重新生成它创建的内容。请在 **Registered Tables** 或实体/事实表单中修改这些表，并在那里修订其描述草稿。

## GraphQL API {: #the-graphql-api }

两个 mutation 都位于管理 schema 中。

### `registerEntity`

```graphql
mutation RegisterEntity($input: EntityInput!) {
  registerEntity(input: $input) {
    success
    message
  }
}
```

`EntityInput` 字段：

| 字段 | 类型 | 默认值 | 描述 |
| --- | --- | --- | --- |
| `name` | String | — | entity 物化视图在目录中的名称 |
| `source` | String | — | 数据源关系（`schema.table` 或加引号） |
| `domainId` | String | — | Domain id |
| `key` | [String] | — | Entity key 列 |
| `attributes` | [String] | `[]` | 要投影的属性列 |
| `history` | String | `"none"` | `"none"` \| `"scd2"` \| `"snapshot"` |
| `validTime` | String | `null` | 有效时间列；`history` 不是 `"none"` 时必填 |
| `recordedTime` | String | `null` | 记录时间列；`history` 不是 `"none"` 时必填 |
| `visibleTo` | [String] | `["public"]` | 角色可见性列表 |
| `description` | String | `null` | 已注册表的描述 |

### `registerFact`

```graphql
mutation RegisterFact($input: FactInput!) {
  registerFact(input: $input) {
    success
    message
  }
}
```

`FactInput` 字段：

| 字段 | 类型 | 默认值 | 描述 |
| --- | --- | --- | --- |
| `name` | String | — | fact 物化视图在目录中的名称 |
| `source` | String | — | 数据源关系 |
| `domainId` | String | — | Domain id |
| `grain` | [String] | — | 用于 GROUP BY 的粒度列 |
| `measures` | [MeasureInput] | `[]` | `{ column, agg }` 对 |
| `dimensions` | [DimRefInput] | `[]` | `{ entity, via }` 对 |
| `visibleTo` | [String] | `["public"]` | 角色可见性列表 |
| `description` | String | `null` | 已注册表的描述 |

`MeasureInput`：`{ column: String, agg: String }`；agg 默认为 `"sum"`。

`DimRefInput`：`{ entity: String, via: String }`；`entity` 是被引用的 entity 名称； `via` 是 fact 数据源上的 FK 列。

成功时，`registerFact` 返回如下形式的消息：
`Fact 'Sales' registered with 1 dimension link(s)`。

## Kimball 星型模式与 Data Vault {: #kimball-star-schema-and-data-vault }

这两种模式都不需要独立的工具。同一组基元可以组合成两者。

[建模向导](#the-modeling-wizards)通过用方法自己的术语提问来构建其中任何一种。下面的演练展示了底层的原语，是手工编写的。

### Kimball 星型模式 {: #kimball-star-schema }

本演练构建一个三维度的星型模式。新增两张源表：

- `raw.products`——`product_id`、`name`、`category`、`list_price`
- `raw.date_spine`——`date_key`、`year`、`quarter`、`month`

此处 `raw.orders` 也新增了 `product_id` 和 `order_date` 列。

#### 选择 SCD 类型 {: #choosing-scd-type }

历史模式是 SCD Type 1 与 Type 2 之间唯一的开关：

| SCD 类型 | 历史模式 | 效果 |
| --- | --- | --- |
| Type 1（仅当前） | `none` | 每次刷新时重建物化视图；无行历史 |
| Type 2（版本化） | `scd2` | 双时态物化视图；每次变更都新增一个版本，以 entity key 为键 |

当下游查询需要按交易发生时的状态联接维度时，使用 `scd2`，例如购买时客户所在的等级，而不是当前等级。稳定的查找表用 `none`。日期轴永远不变；只需要当前价格的产品目录可以在每次刷新时重建。

#### 粒度决策 {: #grain-decision }

粒度是 fact 所能回答的最细明细层级。`order_id` 表示每个订单一行，保留了统计不同订单数、以及在订单层级联接任意维度的能力。更粗的粒度，例如 `["customer_id", "order_date"]`，会在订单之间预先聚合，并永久丢掉这些明细。请声明业务所需的最细粒度；更粗的汇总以后很容易推导。

#### 注册维度 {: #register-the-dimensions }

**Customer**（SCD Type 2——tier 变更必须保留）：

```graphql
mutation {
  registerEntity(input: {
    name: "Customer"
    source: "raw.customers"
    domainId: "sales"
    key: ["id"]
    attributes: ["name", "region", "tier"]
    history: "scd2"
    validTime: "effective_date"
    recordedTime: "updated_at"
  }) { success message }
}
```

生成一个以 `id` 为键的双时态物化视图：

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- bitemporal MV: business_key ["id"], valid_time effective_date, recorded_time updated_at
```

**Product**（SCD Type 1，因为只需要当前目录）：

```graphql
mutation {
  registerEntity(input: {
    name: "Product"
    source: "raw.products"
    domainId: "sales"
    key: ["product_id"]
    attributes: ["name", "category", "list_price"]
    history: "none"
  }) { success message }
}
```

生成一个每次刷新都重建的普通物化视图：

```sql
SELECT "product_id", "name", "category", "list_price" FROM "raw"."products"
```

**DateDim**（无历史——日期是不可变的）：

```graphql
mutation {
  registerEntity(input: {
    name: "DateDim"
    source: "raw.date_spine"
    domainId: "sales"
    key: ["date_key"]
    attributes: ["year", "quarter", "month"]
    history: "none"
  }) { success message }
}
```

生成：

```sql
SELECT "date_key", "year", "quarter", "month" FROM "raw"."date_spine"
```

#### 在三个维度上注册 Sales fact {: #register-the-sales-fact-across-three-dimensions }

粒度：`order_id`。三个维度引用，每个各有一个外键列。两个度量都是可加的求和。

```graphql
mutation {
  registerFact(input: {
    name: "Sales"
    source: "raw.orders"
    domainId: "sales"
    grain: ["order_id"]
    measures: [
      { column: "amount",   agg: "sum" }
      { column: "quantity", agg: "sum" }
    ]
    dimensions: [
      { entity: "Customer", via: "customer_id" }
      { entity: "Product",  via: "product_id"  }
      { entity: "DateDim",  via: "order_date"  }
    ]
  }) { success message }
}
```

Provisa 计算 `group_cols = dedup([grain] + [dim FKs])`
= `["order_id", "customer_id", "product_id", "order_date"]`，并生成
：

```sql
SELECT "order_id", "customer_id", "product_id", "order_date",
       SUM("amount")   AS "amount",
       SUM("quantity") AS "quantity"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id", "product_id", "order_date"
```

系统会自动注册三个关系：

| 关系 | 基数 |
| --- | --- |
| `Sales.customer_id → Customer` | many-to-one |
| `Sales.product_id → Product` | many-to-one |
| `Sales.order_date → DateDim` | many-to-one |

#### 一致性维度（Conformed dimensions） {: #conformed-dimensions }

一致性维度只需注册一次，之后可以在任意数量的 fact 中按名称引用。假设 `raw.returns`
包含 `return_id`、`customer_id`、`product_id` 和 `amount`。Returns fact 直接复用
Customer 和 Product，无需重新注册：

```graphql
mutation {
  registerFact(input: {
    name: "Returns"
    source: "raw.returns"
    domainId: "sales"
    grain: ["return_id"]
    measures: [{ column: "amount", agg: "sum" }]
    dimensions: [
      { entity: "Customer", via: "customer_id" }
      { entity: "Product",  via: "product_id"  }
    ]
  }) { success message }
}
```

`Sales` 和 `Returns` 都指向同一组 `Customer` 和 `Product` entity。Provisa 的连接路径
保证通过任一 fact 的查询都会经过同一个维度定义。

---

### Data Vault

同一组基元可以直接映射到 Data Vault 词汇：

| DV 构件 | 基元 | 历史 |
| --- | --- | --- |
| Hub | `entity` | `none`——仅 entity key |
| Satellite | `entity` | `scd2` 或 `snapshot`——hub key 旁的属性历史 |
| Link | 无度量的 `fact` | — |
| Bridge / 聚合 link | 有度量的 `fact` | — |

本例在 `raw.customers` 和 `raw.orders` 之上构建一个最小化的 vault。

#### Hub {: #hubs }

Hub 只包含 entity key，不含其他内容。`attributes: []` 配合 `history: "none"` 会产生
一个去重的当前键集合；属性历史完全保存在 satellite 中。

```graphql
mutation {
  registerEntity(input: {
    name: "CustomerHub"
    source: "raw.customers"
    domainId: "vault"
    key: ["id"]
    attributes: []
    history: "none"
  }) { success message }
}
```

生成：

```sql
SELECT "id" FROM "raw"."customers"
```

```graphql
mutation {
  registerEntity(input: {
    name: "OrderHub"
    source: "raw.orders"
    domainId: "vault"
    key: ["order_id"]
    attributes: []
    history: "none"
  }) { success message }
}
```

生成：

```sql
SELECT "order_id" FROM "raw"."orders"
```

#### Satellite

Satellite 位于 hub key 旁边，携带完整的属性历史。使用 `scd2` 追踪每次变更，或使用 `snapshot` 追踪每次刷新。

```graphql
mutation {
  registerEntity(input: {
    name: "CustomerSat"
    source: "raw.customers"
    domainId: "vault"
    key: ["id"]
    attributes: ["name", "region", "tier"]
    history: "scd2"
    validTime: "effective_date"
    recordedTime: "updated_at"
  }) { success message }
}
```

生成：

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- bitemporal MV: business_key ["id"], valid_time effective_date, recorded_time updated_at
```

`CustomerSat` 和 `CustomerHub` 都以 `id` 为键。Hub 是稳定的连接目标；satellite 通过
双时态层提供某一时间点的属性访问。

#### Link（无度量的 fact） {: #link-measureless-fact }

link 记录哪些 hub 键一起出现过。它只保存键，没有度量；`measures` 为空时，Provisa 会省略 `GROUP BY`。

```graphql
mutation {
  registerFact(input: {
    name: "OrderCustomerLink"
    source: "raw.orders"
    domainId: "vault"
    grain: ["order_id"]
    measures: []
    dimensions: [
      { entity: "CustomerHub", via: "customer_id" }
      { entity: "OrderHub",    via: "order_id"    }
    ]
  }) { success message }
}
```

`group_cols = dedup(["order_id"] + ["customer_id", "order_id"])` = `["order_id", "customer_id"]`。
无度量，因此无 `GROUP BY`。生成：

```sql
SELECT "order_id", "customer_id" FROM "raw"."orders"
```

系统会注册两个关系：`OrderCustomerLink.customer_id → CustomerHub` 和
`OrderCustomerLink.order_id → OrderHub`，两者均为 many-to-one
。

#### Bridge / 聚合 link {: #bridge-aggregate-link }

为 link 添加度量后，Provisa 会发出 `GROUP BY`，生成一个预聚合的 bridge。在 `order_id`
粒度下、每个订单一个客户的情况下，结果是每个订单一行聚合记录：

```graphql
mutation {
  registerFact(input: {
    name: "OrderSummary"
    source: "raw.orders"
    domainId: "vault"
    grain: ["order_id"]
    measures: [{ column: "amount", agg: "sum" }]
    dimensions: [
      { entity: "CustomerHub", via: "customer_id" }
      { entity: "OrderHub",    via: "order_id"    }
    ]
  }) { success message }
}
```

`group_cols = dedup(["order_id"] + ["customer_id", "order_id"])` = `["order_id", "customer_id"]`
（维度列表中重复的 `order_id` 被 `_dedup` 剔除）。生成
：

```sql
SELECT "order_id", "customer_id", SUM("amount") AS "amount"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id"
```

模型本身不决定方法论。粒度、一致性、SCD 选择以及 hub/satellite 拆分仍然是建模者的
决定。Provisa 只负责执行。

## 计算列 {: #computed-columns }

**计算列**是由同一行的其他列得出的值，例如全名或净额。您在表上写一次，每个读取它的查询都得到同样的定义。

在 Tables 页面打开该表，编辑它，然后在其 Columns 部分选择 **Computed column**。给列一个名称和一个表达式，然后保存该表。在配置文件中，把它列在表之下：

```yaml
tables:
  - source_id: sales-pg
    domain_id: sales
    schema: public
    table: orders
    columns:
      - name: amount
      - name: discount
    computed_columns:
      - name: net_amount
        expression: "amount - coalesce(discount, 0)"
      - name: is_large
        expression: "net_amount > 10000"
```

无论表由哪个数据库保存，表达式都是 PostgreSQL SQL。它可以使用另一个计算列，就像这里的 `is_large`。聚合、窗口函数、子查询以及其他表的列在保存时会被拒绝，相互依赖的两列也是如此。跨多行的聚合应放在[指标](#metrics)中。

在 SQL 中，计算列像任何已存储的列一样按名称读取：可用于选择列表、过滤、联接、分组或排序。它是只读的。

```sql
SELECT is_large, sum(net_amount)
FROM sales.orders
GROUP BY is_large;
```

该值由您的角色可以读取的内容算出。如果它使用的某一列对您脱敏，表达式看到的就是脱敏后的值。如果那一列对您隐藏，计算列也会隐藏。规则也可以对计算列本身进行脱敏或隐藏。

当数据源能够精确计算表达式时，Provisa 会把它发送给数据源。否则由引擎根据它读取的列计算。`EXPLAIN` 会说明每个计算列属于哪种情况。在[血缘](lineage.md)中，计算列作为单独的一步，位于已存储的列与读取它的对象之间，其表达式标在连线上。

## 指标（Metrics） {: #metrics }

**指标**是一个具名、受治理的聚合定义，本身没有粒度。粒度，即聚合按哪些维度拆分，由调用方在查询时绑定，而不是在定义时确定。这正是指标与视图的区别：视图在创建时就固定了粒度，指标则在被查询之前一直保持开放。

### Metric 对象 {: #the-metric-object }

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `name` | 是 | snake_case，例如 `net_revenue`。校验规则：`[a-z][a-z0-9_]*` |
| `expression` | 是 | 聚合型 ANSI-SQL；必须包含至少一个聚合函数 |
| `datatype` | 否 | 结果类型提示，例如 `number`、`integer` |
| `description` | 否 | 人类可读的业务定义 |
| `ai_context` | 否 | 供 AI 消费方使用的文本——投影到 MCP 工具、pg_description、GraphQL 文档以及 Ossie 导出 |
| `visible_to` | 否 | 角色列表；默认为 `["*"]`（所有角色） |
| `public` | 否 | `true` 会在每个域中列出该指标，而不只是在其表所属的域中。它不授予任何权限：谁能读取它仍由 `visible_to` 决定。默认为 `false` |
| `from_fact` | — | 当指标由 fact 度量自动生成时自动设置 |

表达式中的列引用必须带上表名限定（`orders.amount`）。未限定的列在展开指标时会直接报错，不会只给警告就放行。

指标仓库在每次写入时都会校验表达式。无法解析或不含任何聚合函数的表达式会被拒绝，
永远不会被存储。

配置条目示例：

```yaml
metrics:
  - name: net_revenue
    expression: "SUM(orders.amount) - SUM(orders.refunds)"
    datatype: number
    description: "Order revenue after refunds"
    ai_context: "Net revenue: total order amounts minus approved refunds. Use for P&L."
```

### 查询一个指标 {: #querying-a-metric }

编译器保留了 `metrics` 模式，每个指标都可以作为其中的虚拟关系来访问。像查询表一样查询它，您选择的列就成为维度集合和 GROUP BY：

```sql
-- Scalar total (no dimension)
SELECT value FROM metrics.net_revenue;

-- Broken out by region and month
SELECT region, month, value FROM metrics.net_revenue GROUP BY region, month;
```

编译器会在治理（governance）执行之前，将该查询重写为针对底层语义表的真正分组聚合，
使 RLS 和脱敏得以作用于真实列。

对指标关系执行 `SELECT *` 会被拒绝。请明确列出维度列和 `value`。

当一个指标的表达式跨越多张表时，编译器会通过已注册的关系将它们连接起来。若一个维度是
被直接引用表的一列，则解析到该表。若一个维度距离一步关系之遥，则自动连接。两跳以上或
存在歧义的维度是一个会指明责任方的硬性错误。

### 由 fact 规格生成的指标 {: #metrics-from-fact-specs }

注册一个 fact 时，每个声明的度量都会自动注册一个对应的 Metric 对象。指标的
`from_fact` 字段记录来源 fact 表的名称，有效的分组维度是通过该 fact 的 FK 关系可达的
entity 属性。

自动注册的指标会在 Metrics 页面上显示一个 **fact** 徽章。可以像编辑其他指标一样编辑
它们。

### 由指标组成的视图（view_metrics） {: #metric-composed-views-view_metrics }

`view_metrics` 视图在定义时锁定一个指标的粒度。声明指标名称、维度列和可选的过滤条件；
编译器生成对应的 SELECT。

```yaml
tables:
  - source_id: pg1
    domain_id: sales
    schema: public
    table: monthly_revenue
    view_metrics:
      metrics: [net_revenue]
      dimensions: [region, month]
      filters: ["orders.status = 'completed'"]
```

编译器（以本例而言）会生成：

```sql
SELECT orders.region AS region, orders.month AS month,
       SUM(orders.amount) - SUM(orders.refunds) AS net_revenue
FROM orders
WHERE orders.status = 'completed'
GROUP BY orders.region, orders.month
```

`view_metrics` 与 `view_sql` 在同一张表上互斥。

**指标变更时的自动重新生成。** 当一个指标的表达式被更新时，每一个引用它的
`view_metrics` 视图都会重新编译，新 SQL 会立即被持久化。视图在结构上不可能与指标定义
出现偏差。

**手写视图 SQL 中的内联 `metric()` 调用。** 手写的 `view_sql` 也可以通过
`metric('name')` 引用指标。编译器会用指标的表达式替换每个调用，并记录一条血缘边
（lineage edge）。这使手写视图在引用指标而非复制其公式时，同样具有变更即重新编译的
特性。

注意：配置文件中使用内联 `metric()` 调用的视图会在配置重新加载时重新生成，指标 upsert 不会让它们重新生成。

### Metrics 管理页面 {: #the-metrics-admin-page }

打开 **Metrics** 导航项以管理受治理的指标。点击一行以展开一个只读详情面板；在面板中
点击 **Edit** 即可切换到内联编辑（无弹窗）。**New Metric** 会在表格上方打开一张内联
创建卡片。删除确认是本页面上唯一的弹窗。

创建/编辑表单为来源于 fact 的指标提供了一个三步选择器构建器：选择来源 fact 表（已按 `modelingRole=fact` 过滤）、一个度量列，以及一个聚合函数（`SUM`、`AVG`、`COUNT`、 `MIN`、`MAX`）。数据类型自动推导：`COUNT → bigint`、`AVG → numeric`、`SUM/MIN/MAX → the measure column's type`（度量列本身的类型）。 其他情况请自己输入表达式。

## 在引擎之间迁移 {: #moving-between-engines }

每次注册调用都与手写的 MV 走同一条路径。entity 和 fact 规格是一种中间表示，不是模板，也不是宏。它面向哪个数仓是部署的属性，模型本身不指定。更换目标引擎后，同样的 `entity` / `fact` 声明会在那里物化，因为生成的 SQL 和双时态历史在设计上就与引擎无关。
