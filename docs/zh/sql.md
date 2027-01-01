# SQL

Provisa 读取 PostgreSQL 的 SQL，使用您模型中的名称。本页介绍在浏览器中编写它的工具，以及 Provisa 为 PostgreSQL 增加的两个子句。无论由哪个引擎运行，同一条语句都给出同样的应答；无论怎样写，适用的权限也都相同。

## 在浏览器中编写 SQL {: #writing-sql-in-the-browser }

SQL 页面有一个编辑器和一个 **Canvas**。Canvas 把同一条语句画成表和联接，因此在其中一处所做的更改会显示在另一处。从侧边栏把表拖到上面即可开始查询。

### 找出表之间如何连接 {: #find-how-tables-connect }

您不需要事先知道联接。在 Canvas 上按住 Shift 点击两张或更多表，然后选择 **How do these connect?** Provisa 会列出经由已批准的关系从一张表到另一张表的最短路线，并用一句话描述每条路线：

> orders 的每一行对应 customers 的一行。

把指针移到某条路线上即可预览。**Add these tables** 会把它连同所经过的表一起放入查询。没有与其他任何表联接的表会标为 **Not connected**，您可以只针对它提出同样的问题。

Canvas 添加的联接会保留没有匹配的行。打开 **Keep only matches** 可以去掉它们，也可以点击某个联接来单独设置它的类型。

### 在您工作的地方询问 Polly {: #ask-polly-where-you-are-working }

选中语句的一部分，然后按 Ctrl+'（Mac 上为 ⌘'）。所选内容下方会打开一个小框，Polly 可以在其中解释 SQL、修复它、优化它，或按您输入的内容去做。错误消息和结果列的标题也可以打开同样的框。

在您选择 **Replace selection** 或 **Insert below** 之前，您的语句保持不变。如果您在此期间编辑了文本，就不会写入任何内容，框中会说明原因。**Continue in Polly** 会把这段对话移到 Polly 的面板。

在您输入时，SQL 编辑器会建议您的域、域中的表和列，以及此处可用的关键字、函数和类型。Provisa 不运行的语句（例如 `COPY`、`GRANT` 和 `VACUUM`）不会被建议。向数据源发送原生 SQL 的命令是例外：它的编辑器会建议 PostgreSQL 自身的词。

## PIVOT 和 UNPIVOT {: #pivot-and-unpivot }

PostgreSQL 没有这两个子句。Provisa 增加了它们，采用 SQL Server 的 T-SQL 所用的形式，在 T-SQL 使用方括号的地方用双引号括住名称。它们可用于 SQL 浏览器、pgwire 和 Flight SQL，以及视图的定义。

每个子句都作用于 `FROM` 中的一项：表、视图或子查询。

### PIVOT：行变成列 {: #pivot-rows-into-columns }

```sql
FROM source PIVOT (aggregate(value) FOR column IN ("email", "phone")) AS name
```

假设有一张表，客户的每个值占一行：

| hub_key | key_space | value |
| --- | --- | --- |
| 1 | email | `a@example.com` |
| 1 | phone | 555-0100 |
| 2 | email | `b@example.com` |

这会为每个 `hub_key` 给出一行，并为列出的每个名称给出一列：

```sql
SELECT *
FROM (SELECT hub_key, key_space, value FROM entities.customer__values) AS v
PIVOT (MAX(value) FOR key_space IN ("email", "phone")) AS g
```

| hub_key | email | phone |
| --- | --- | --- |
| 1 | `a@example.com` | 555-0100 |
| 2 | `b@example.com` | null |

- **按什么分组。** 数据源中该子句没有提到的每一列。像上面那样，在子查询中只选择您想要的列。
- **列出的名称。** 每个名称既是要查找的值，也是所生成列的名称。它会被转换为与之比较的列的类型，因此 `FOR year IN ("2024", "2025")` 可用于整数。要给列另起名称，请在 `SELECT` 列表中进行。
- **必须列出各个值。** `FOR key_space IN (ANY)` 和子查询会被拒绝，因为应答的列在运行之前就要确定。
- **一个聚合**，并且 `AS` 之后的名称是必需的。

### UNPIVOT：列变成行 {: #unpivot-columns-into-rows }

```sql
FROM source UNPIVOT (value FOR column IN ("email", "phone")) AS name
```

这会为每一行中列出的每一列给出一行。`value` 和 `column` 是所生成的两列的名称：

```sql
SELECT id, kind, value
FROM crm.people
UNPIVOT (value FOR kind IN ("email", "phone")) AS u
```

为 null 的列不产生行。列出的各列必须有共同的类型。如果没有，请在子查询中把它们转换为同一类型。

### 各自代表什么 {: #what-each-stands-for }

两者都是书写您本可以手写的 SQL 的更短方式。在其他任何组件读取语句之前，Provisa 就用那段 SQL 替换它们，没有任何引擎会收到这两个子句。第一个示例的含义是：

```sql
SELECT hub_key,
       MAX(CASE WHEN key_space = 'email' THEN value END) AS email,
       MAX(CASE WHEN key_space = 'phone' THEN value END) AS phone
FROM entities.customer__values
GROUP BY hub_key
```

因此，权限的作用与对那条语句相同。行规则和脱敏先应用到数据源，当 `value` 对您的角色脱敏时，`email` 和 `phone` 保存的是脱敏后的值。PIVOT 只按您的角色可以看到的列分组，提到它看不到的列会被拒绝。

用这两个子句之一保存的视图，会存储为它所代表的 SQL，再次打开时其定义也是那样显示。直接作用于表的 PIVOT，按保存视图时该表拥有的列分组。要按之后添加的列分组，请重新保存视图。

Provisa 无法替换的子句会被拒绝并附上原因，绝不会从语句中丢掉。三个常见原因：

| 消息内容 | 处理方法 |
| --- | --- |
| The columns of the source are not known here | 在子查询中写出它们：`FROM (SELECT a, b FROM ...) AS source PIVOT (...)` |
| Its result would have two columns of one name | 不要把另一列放入子查询，或在那里给它另起名称 |
| It stands on a join | 把联接放进写明其列的子查询 |

## PostgreSQL 没有的星号 {: #stars-postgresql-doesnt-have }

有些引擎接受代表按模式选出的列的星号，或接受 PostgreSQL 不允许出现星号的位置上的星号。Provisa 在每个引擎上都拒绝它们，无论是在查询中还是在保存视图时：

- `COLUMNS(...)`
- 带有模式的星号，如 `* LIKE 'a%'`，或与 `ILIKE`、`SIMILAR TO` 或 `GLOB` 一起使用
- `ORDER BY *`、`(*)`、`ROW(*)` 和 `* AS name`

消息会指明该形式，并要求您写出列名。PostgreSQL 自己的星号照常可用，其中包括 `t.*`、`count(*)` 和 `ROW(t.*)`。
