# 实体解析与主数据 {: #entity-resolution-and-master-data }

Salesforce 把一家公司叫作 Acme Corp，你的 ERP 把它叫作 ACME Holdings。实体解析判定它们是同一家公司，并给这两条记录同一个键，让查询可以从一个系统走到另一个系统。

Provisa 内置基于规则的实体解析，并为数据管家提供有限的控制。它可以独立使用：解析实体、查询实体或发布黄金记录，都不需要外部主数据管理（MDM）系统。如果你已经有 MDM，就把它的决定转换成[一张表](#the-canonical-mdm-crosswalk-table)，Provisa 会优先应用这些决定。

实体从术语表术语创建。[本体](ontology.md#entity-settings)页面是它的设置参考，[GLEIF 与 Wikidata](entities-gleif-wikidata.md) 则从公共注册库构建一个实体。

## Provisa 构建的表 {: #the-tables-provisa-builds }

假设有一个名为 `company` 的实体，由 `crm` 领域中的 `accounts` 表和 `erp` 领域中的 `vendors` 表提供数据。`sales` 领域已采用它的黄金记录。

![实体模型：accounts 表和 vendors 表各自为所在领域的链接表提供数据，两张链接表通过 hub_key 连接到 company 中心表，值表通过 hub_key 连接到中心表，链接表再通过同一个 hub_key 连接到黄金记录以及从它采用的视图。可选的规范 MDM 对照表以虚线表示，为链接表提供数据](images/entity-model.svg)

| 表 | 名称 | 内容 |
| --- | --- | --- |
| 源表 | 它们自己的名称 | 你的记录。Provisa 读取它们，不做任何修改。 |
| 链接表，每个领域一张 | `<domain>_entity_links`，位于该领域 | 源记录据以匹配的每个名称、标识符或键各占一行，并带有其记录的 `hub_key` |
| 中心表，每个实体一张 | 实体名称，位于实体领域 | 每个真实事物一行、一个 `hub_key` |
| 值表，每个实体一张 | `<entity>__values`，位于实体领域 | 为每个中心表行保留的名称、标识符和属性值，以及有行与它匹配的源表 |
| 黄金记录，每个实体一个 | `<entity>__golden`，位于实体领域 | 每条在用记录一行，包含其来源，每种标识符类型和每个属性各一列。它是基于中心表和值表的视图，不存储任何内容 |
| 被采用的黄金记录 | 你为它们取的名称，位于采用它们的领域 | 相同的行，存储在由该领域拥有的物化视图中 |
| 规范 MDM 对照表，仅在使用外部 MDM 时 | 你的视图或表，位于你的领域 | MDM 的决定：哪些源记录是同一个事物 |

中心表和黄金记录不是一回事。中心表对每个真实事物有一行，说明它存在。黄金记录是为这个事物选定的值。

如果某个领域的[关系](ontology.md#relationship-kinds)把一个实体的记录连接到另一个实体的记录，该领域还会得到 `<domain>_entity_edges`。它的每一行连接两个中心表键。

链接表是你的记录与其他一切之间的连接点。它的 `hub_key` 通向中心表，同一个键也通向黄金记录：

```sql
SELECT a.id, a.name, g.display_name
FROM "crm"."accounts" AS a
JOIN "crm"."crm_entity_links" AS l
  ON l.entity = 'company'
  AND l.source_ref = 'accounts.name'
  AND l.raw_value = a.name
  AND l.match IN ('exact', 'name')
JOIN "entities"."company__golden" AS g ON g.hub_key = l.hub_key
ORDER BY a.id
```

`source_ref` 指出链接是从哪一列读取的。`match` 上的条件保留那些使记录成为实体一部分的链接，因为该表也会列出没有达到这一点的相近匹配。

连接是按值进行的。如果两个账户同名但属于不同的记录，按名称连接会为每个账户返回两条记录。当表有为实体提供数据的标识符列时，请按该列连接，就像 Provisa 自己从该表到中心表的关系那样。

它们都是普通的受治理表。它们遵循你的领域和表权限，从你无法完整查看的来源读取的值会对你隐藏。

### 与黄金记录的关系 {: #relationships-to-the-golden-record }

Provisa 通过链接表把每张源表关联到中心表和黄金记录，并把中心表关联到黄金记录。每个关系都有反向关系。GraphQL、Cypher 和 SPARQL 会像对待其他关系一样沿着它们走：

```cypher
MATCH (a:Crm:Accounts)-[:IS_COMPANY_GOLDEN]->(g) RETURN a.name, g.displayName
```

从源表到中心表或黄金记录的关系打开的 SQL 查询，会列出它的各列：

- 源行的各列；
- 来自链接表的 `rung`、`match`、`score` 和 `seen_at`，说明该行是如何匹配的；
- 黄金记录的各列，每列都带 `golden_` 前缀，例如 `golden_email`；
- 来自中心表的 `first_seen`、`last_seen` 和 `retired`。

对于记录已停用或已排除的行，黄金记录各列为空。中心表各列仍显示它的日期以及它是否已停用。

黄金记录的 `sources` 列列出有行与该记录匹配的表，例如 `accounts, vendors`。即使某张表的值一个也没有被选中，它也会列出。只是提到该实体的文档不会列出。在 `<entity>__golden` 中，每个读取者只看到自己能够读取其关联列的表。被采用的视图存储完整的列表，因此由其所有者决定谁可以读取该列。

只有当角色能读取关系的两端以及链接表时，才能看到该关系；通过黄金记录，它只能读取它在中心表和值表中能读取的名称和值。

## 记录如何匹配 {: #how-records-match }

Provisa 先尝试最强的证据。后面的步骤可以把未匹配的记录加入某个组，但永远不会合并前面步骤形成的两个组。

1. **身份关系。** 由已确认的[身份关系](ontology.md#relationship-kinds)连接的两行是同一条记录。[规范 MDM 对照表](#the-canonical-mdm-crosswalk-table)的行也在这里应用。
2. **标识符。** 同一类型的相等值（例如 LEI 或电子邮件地址）精确匹配。
3. **名称和别名。** 名称在去除大小写、标点、重音符号和法律后缀后进行比较。"Acme Corp" 和 "ACME, Inc." 都变成 `acme`。别名按它所代表的名称进行匹配。

有些证据太弱，不足以合并。设置模糊匹配阈值后，相似的名称会被评分并列出；设置常见名称阈值后，被太多行共享的名称也会被列出。没有人确认过的身份关系同样只产生带分数的候选。它们都不会被合并。数据管家可以在**别名审核**选项卡中看到相似的名称，接受某个名称就会把它设为别名。

不同的标识符会让记录保持分开。当一个领域中的两条记录对同一种标识符类型有不同的值时，无论它们还有什么相同之处（包括主 ID），都会保持分开。**上下文健康状况**在**标识符冲突**下列出每一对。

每个链接都在它的 `rung` 列中保存放置它的证据：

| `rung` | 链接的放置依据 |
| --- | --- |
| `locator` | 身份关系或规范 MDM 对照表 |
| `identifier` | 相等的标识符 |
| `key` | [带键实体](ontology.md#resolved-and-keyed-entities)的权威键 |
| `name` | 名称或别名 |
| `probabilistic` | 仅有分数。该链接是候选，没有合并任何内容 |
| `unresolved` | 没有依据。该记录单独存在，或在封闭实体中未匹配 |

## 数据管家能控制什么 {: #what-a-steward-controls }

Provisa 的实体治理是有限的。它涵盖决定匹配的规则，达不到人们对 MDM 的期望。

| 数据管家可以 | 效果 |
| --- | --- |
| 确认哪些列是名称和[标识符](ontology.md#identifier-kinds-and-foreign-keys) | 只有已确认的列参与匹配 |
| 确认[身份关系](ontology.md#relationship-kinds) | 它们连接的行成为同一条记录 |
| 为[规范来源](ontology.md#closed-entities-and-canonical-sources)排序 | 与记录关联的排名最高的来源为它命名 |
| 封闭实体 | 只有规范来源创建记录。其他行链接到其中之一，或保持未匹配 |
| 添加[别名](ontology.md#alias-columns)，以及永远不匹配的名称 | 下一次刷新会应用它们 |
| 排除一个链接或整条记录 | 在撤销排除之前，它在每次刷新中都被排除在外 |

实体的**匹配**选项卡列出它的排除项并可撤销它们。你可以通过管理 API 创建排除项，或者批准 AI 客户端通过 MCP 提出的请求来创建。

**从 0.1.0-alpha.521 或更早版本升级。** 这些版本根据记录自身的值生成 `hub_key`。现在键是随机的，因此针对旧键保存的决定不匹配任何记录，Provisa 会在升级后第一次启动时删除它。你会丢失已排除的链接和记录、已排除的记录间关系，以及关于文本在何处提到某条记录的决定。你排除过的内容会在下一次刷新时回来。升级前，请记下每个实体**匹配**选项卡中的排除项，升级后再重新创建。

一些你可能期望 MDM 提供的功能并不存在：

- 匹配不会逐条批准。规则在每次刷新时作用于每条记录。
- 没有人手工编写主记录。黄金记录中的每个值都从来源读取，并由规则选出。
- `hub_key` 不是带有合并历史的主 ID。它是 Provisa 为记录生成并在刷新之间保留的随机值。当记录与另一条记录合并或获得某个值时，它仍可能得到另一个键。可以用它连接，但不要把它作为永久 ID 存储到其他系统中。当两条记录合为一条时，不再使用的中心表行会被标记为 `retired`。
- 不会向你的源系统写回任何内容。

如果你需要这些功能，请使用 MDM，并让 Provisa 读取它。

## 使用外部 MDM {: #with-an-external-mdm }

集成外部 MDM，就是把它的对照表转换成 Provisa 的规范对照表。Provisa 用它来构建链接表，把每条源记录连接到它的中心表记录。这样你就得到一个跨所有来源的关联模型。Provisa 可以帮助编写这种转换，但并非总能做到。

像注册其他数据库一样，把 MDM 的数据库注册为来源。Provisa 读取它，永远不向它写入。

### 规范 MDM 对照表 {: #the-canonical-mdm-crosswalk-table }

规范 MDM 对照表为 MDM 所知的每条源记录提供一行。`entity` 和 `master_id` 相同的行是同一条记录。

| 列 | 内容 |
| --- | --- |
| `entity` | 实体名称，例如 `company` |
| `master_id` | MDM 为该真实事物分配的 ID |
| `source` | 记录所在来源的 ID；对于视图中的记录则为 `__derived__` |
| `table` | 表名，按你在 SQL 中的写法 |
| `columns` | 标识该行的列，形式为名称的 JSON 数组 |
| `keys` | 这些列的值，顺序相同，形式为 JSON 数组 |

通常你会把它写成基于 MDM 自身对照表的视图。在**表**页面上，打开该视图并编辑它，然后在它的 **API** 部分中开启 **MDM 映射**。在 `config.yaml` 中，在该视图上设置 `mdm_mapping: true`。Provisa 会在保存时检查各列，并指出缺少的列。

你可以标记多张表，例如每个 MDM 一张。实体上不需要声明任何内容：每张被标记的表都会为它的行所指出的每个实体读取。

`columns` 可以指出任何能标识一行的列，不限于表的键。每个键按其列的类型进行比较，因此 `1007` 和 `"1007"` 会在整数列中找到同一行。为 `null` 的键不匹配任何内容。

文本键请直接写出字符本身。在字符串中，只有 `\"`、`\\` 和 `\/` 会被当作转义读取，使用 `\n` 或 `\u00e9` 的行不会被应用。

### 让发现功能编写视图 {: #let-discovery-write-the-view }

先创建实体，并让两张或更多张表为它提供数据，然后注册 MDM 的对照表。接着打开**关系**，按下**发现**，并对包含它们的领域运行发现。

在本次运行的建议上方，Provisa 会列出每张看起来像外部 MDM 对照表的表。它依据的是表中的键，而不是表名。必须满足三点：

- 它的键至少属于两张为实体提供数据的表
- 每个键大约出现一次
- 它配对的记录在名称或标识符上一致

订单列表，或者公司及其母公司的列表，不符合条件。键经过哈希或随机生成的表也不符合，因为这些键不匹配任何记录。

按下**查看视图**可以看到：

- 每个系统的键如何读取，并附有示例。Provisa 能处理前导零、前面的固定文本、一段文本中的多个键列，以及写在键中的系统名称
- SQL，你可以编辑它
- 有多少行找到了它们的记录，以及没找到的行的示例
- MDM 中没有映射到实体任何表的系统

如果某个系统的键同样适合两张表，Provisa 会把两者都显示出来，由你选择。如果你编辑了 SQL，请在创建视图前按下**重新计数**。**创建视图**会把它保存在 MDM 表所在的领域中，并开启 **MDM 映射**。实体的下一次构建会读取它。

### 未应用的行 {: #rows-that-are-not-applied }

Provisa 从不猜测。**上下文健康状况**会在**未应用的 MDM 对照行**下列出它无法应用的每一行，并给出以下原因之一：

| 原因 | 需要修正什么 |
| --- | --- |
| 未指出在用的实体 | `entity` 为空，或没有指出在用的实体，例如拼写错误 |
| 没有主 ID | `master_id` 为空 |
| 没有这样的表为该实体提供数据 | 该来源中没有这个名称的表为实体提供数据 |
| 表中没有这些列 | `columns` 不是该表列名的数组 |
| 无法读取它的键 | `keys` 不是每列一个值的数组 |
| 没有行具有这些键 | 表中没有这样的记录 |
| 有多行具有这些键 | 这些列不能标识唯一的一行 |
| 各 MDM 对这条记录意见不一 | 两张被标记的表都知道两条记录，只有一张说它们是同一条。这两张表都不会应用到这些记录上 |

一行属于它指出的实体。如果 `entity` 为空或拼写错误，该行不属于任何实体，也不会被应用。它只列出一次：列在它指出的实体下，或者在 `entity` 为空时列在**无实体**下。只有在某个实体刷新之后才会列出行，因此没有在用的实体时不会列出任何内容。

### 实例演示 {: #a-worked-example }

Salesforce 中有账户 1007，Acme Corp。NetSuite 中有美国供应商 88，ACME Holdings。它们分别是来源 `crm` 和 `erp`。它们的名称规范化后为 `acme` 和 `acme holdings`，因此没有规则能把它们连起来。两个系统中都还有 Globex，它按名称匹配。

```yaml
glossary_terms:
- name: company
  definition: A company we sell to or buy from.
  approve: true
  domains: [crm, erp]
  entity:
    groundings:
    - { table: accounts, column: name, role: name }
    - { table: vendors, column: name, role: name }
    canonical:
    - { table: accounts, column: name }
```

MDM 知道得更多。它自己的对照表 `mdm.customer_xref` 给两条 Acme 记录分配了同一个主 ID。它把供应商的两个键列写成一段文本，中间用 `|` 分隔：

| master_id | system | record_key |
| --- | --- | --- |
| M-1 | salesforce | 1007 |
| M-1 | netsuite | US\|88 |

#### 编码的键 {: #an-encoded-key }

下面的视图拆分该文本并命名各列：

```sql
SELECT 'company' AS entity, x.master_id,
       'crm' AS source, 'accounts' AS "table",
       '["id"]' AS "columns",
       '[' || x.record_key || ']' AS "keys"
FROM "mdm"."customer_xref" AS x
WHERE x.system = 'salesforce'
UNION ALL
SELECT 'company', x.master_id,
       'erp', 'vendors',
       '["country","vendor_no"]',
       '["' || split_part(x.record_key, '|', 1) || '",'
            || split_part(x.record_key, '|', 2) || ']'
FROM "mdm"."customer_xref" AS x
WHERE x.system = 'netsuite'
```

它生成规范 MDM 对照表：

| entity | master_id | source | table | columns | keys |
| --- | --- | --- | --- | --- | --- |
| company | M-1 | crm | accounts | ["id"] | [1007] |
| company | M-1 | erp | vendors | ["country","vendor_no"] | ["US",88] |

#### 哈希的键 {: #a-hashed-key }

有些 MDM 存储的是键的哈希，这里位于 `mdm.customer_xref_hashed`：

| master_id | system | record_hash |
| --- | --- | --- |
| M-1 | netsuite | c507080a1d6b28c7ce037b30381ca208 |

哈希无法还原为键。如果你知道 MDM 如何计算它，就从你自己的行计算出同样的哈希，并按它匹配。先在 `erp` 领域中添加一个视图 `vendor_hashes`：

```sql
SELECT v.country, v.vendor_no,
       md5(v.country || '|' || v.vendor_no) AS record_hash
FROM "erp"."vendors" AS v
```

然后注册一个从 `customer_xref_hashed.record_hash` 到 `vendor_hashes.record_hash` 的关系，因为 Provisa 只沿着[已注册的关系](admin.md#relationship-editor)连接表。你标记的视图从 `vendor_hashes` 读取每个键：

```sql
SELECT 'company' AS entity, x.master_id,
       'erp' AS source, 'vendors' AS "table",
       '["country","vendor_no"]' AS "columns",
       '["' || v.country || '",' || v.vendor_no || ']' AS "keys"
FROM "mdm"."customer_xref_hashed" AS x
JOIN "erp"."vendor_hashes" AS v ON v.record_hash = x.record_hash
WHERE x.system = 'netsuite'
```

如果你不知道哈希是如何计算的，就必须由 MDM 提供键。这是 Provisa 无法帮助编写转换的情况。

#### 发生了什么变化 {: #what-changes }

这个查询列出每条源记录及其键，这里截短为八个字符。中心表键是随机的，因此下面显示的只是示例，你的会不同：

```sql
SELECT l.source_ref, l.raw_value AS name, l.rung,
       substring(l.hub_key, 1, 8) AS hub_key, h.display_name
FROM (
  SELECT * FROM "crm"."crm_entity_links"
  UNION ALL
  SELECT * FROM "erp"."erp_entity_links"
) AS l
JOIN "entities"."company" AS h ON h.hub_key = l.hub_key
WHERE l.entity = 'company' AND l.match IN ('exact', 'name')
ORDER BY l.source_ref, l.raw_value
```

在标记该视图之前，两条 Acme 记录各有一个中心表行：

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | unresolved | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | unresolved | 4de7ab9c | ACME Holdings |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

之后，它们共享一个：

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | locator | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | locator | 0a5fee2c | Acme Corp |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

两个中心表行合为一个。`acme holdings` 的行仍在中心表中，被标记为 `retired`，黄金记录视图不包含它。Salesforce 是规范来源，因此这条记录被命名为 Acme Corp。

没有变化的部分同样重要：

- `accounts` 和 `vendors` 的内容与之前相同。
- 模型中的表类型相同。`mdm` 领域像每个为实体提供数据的领域一样得到一张链接表，它保持为空，因为对照行是关于其他记录的证据。
- `M-1` 不是 `hub_key`。它只说明哪些记录属于一起。
- Globex 不在对照表中，仍按名称匹配。

### 使用 MDM 的名称 {: #use-the-mdms-names }

MDM 的主表保存着它的数据管家选定的名称。要把这些名称带入你的黄金记录，请把主表也设为实体的来源：

1. 把它的名称列锚定到实体，并在[规范来源](ontology.md#closed-entities-and-canonical-sources)中把它排在第一位。
2. 在规范 MDM 对照表中为每条主记录添加一行，以 MDM 作为 `source`，主表作为 `table`，主 ID 同时作为 `master_id` 和键。

这样，主记录就会链接到它所代表的那些记录所在的同一条中心表记录，并为它们提供名称。它的[别名列](ontology.md#alias-columns)与其他来源中的一样起作用。

## 查找和检查记录 {: #find-and-check-a-record }

打开**上下文**，然后打开**实体**，并选择一个实体。它的面板在**记录**处打开，统计实体的记录以及它们背后的源行。数据管家还能看到有多少别名在等待审核。**查找记录**按名称、别名或标识符进行搜索。

记录视图从上往下阅读：

- **黄金记录**显示保留的每个值、它来自的列，以及保留它的规则。
- **来源记录**显示与它匹配的每一行，包括所在的系统、表和键，以及匹配它的证据。按规范 MDM 对照表匹配的行会显示主 ID 和键。
- **血缘**绘制这些行经过中心表、到达每个黄金记录视图的路径。
- **相关记录**绘制它所连接的其他实体的记录。

你只能看到你的角色能读取的行和列。每条记录都有自己的地址，因此你可以把它的链接发给别人。

### 采用黄金记录 {: #adopt-golden-records }

中心表属于实体领域。要对它的记录做报表，领域可以用**采用为黄金记录**采用它们，Provisa 会构建一个由该领域拥有的物化视图。它还会在视图与实体的源表和中心表之间建立双向关系，实体页面会列出这些关系。当视图被删除或不再是物化视图时，这些关系会消失。视图的列以及你需要的权限见[黄金记录](ontology.md#golden-records)。

### 实体地图 {: #the-entity-map }

实体页面上的**查看 ERD**会绘制你的实体以及连接它们的关系。每个实体都是一个框，装着为它提供数据的表，框上的按钮可以把它展开成这些表。只是引用实体的表（例如包含客户键的订单）留在框外，只画轮廓，并用虚线连接。选择一个实体，即可在图旁打开它的记录和来源。参见[实体地图](ontology.md#entity-map)。

### 供 AI 客户端使用的实体工具 {: #entity-tools-for-ai-clients }

AI 客户端通过 [MCP 服务器](integrations.md#mcp-ai-agents)访问实体，使用调用者自己的角色。

| 工具 | 作用 |
| --- | --- |
| `list_entities` | 列出实体及其来源和规则 |
| `describe_entity` | 给出某个实体的定义、来源、别名和排除项 |
| `resolve_entity` | 找出某个名称或标识符解析到的中心表键，并附上分数和原因 |
| `entity_references` | 列出某个中心表键背后的每个源值和文本提及 |
| `entity_neighbors` | 遍历相连的记录，并为每条给出置信度 |
| `request_entity_exclusion` | 请求实体的数据管家排除某个链接或某条记录 |
| `request_entity_grounding` | 请求某列的数据管家把它设为实体的来源 |

AI 客户端不能更改实体。最后两个工具会提出请求，由数据管家决定。
