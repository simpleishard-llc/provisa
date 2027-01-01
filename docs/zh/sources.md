# 数据源类型 {: #source-types }

## 执行模型 {: #execution-model }

每个查询最终都要经过联邦引擎，正是它让任意数据源都能与其他数据源联接。数据源怎样到达那里，取决于 Provisa 怎样访问它，据此每个数据源归入六组之一。

| 类别 | 拥有直连驱动 | 拥有联邦连接器 | 示例 |
| --- | --- | --- | --- |
| **直连型** | 是 | 是 | PostgreSQL、MySQL、MariaDB、SingleStore、SQL Server、Oracle、DuckDB |
| **仅联邦型** | 否 | 是 | Redshift、Exasol、Hive、Iceberg、Delta Lake、Hive（S3 支持） |
| **直读型（副本）** | 是 | 是 | Snowflake、Databricks、ClickHouse — 驱动读取数据并落地一份副本；查询在活动引擎中针对该副本执行 |
| **直连（无跨源连接器）** | 是 | 否 | Athena — 单数据源语句在 Athena 中整体执行；跨源联接会落地完整副本 |
| **由 Provisa 实时读取** | 否 | 由 Provisa 运行的读取器 | REST/OpenAPI、远程 GraphQL、OData、Power BI、Trino、Elasticsearch、Druid、Azure Cosmos DB、SharePoint、Salesforce、ServiceNow、Jira、云资源清单、Splunk、GovData |
| **物化 → 联邦** | 否 | 否 | gRPC、Neo4j Cypher、SPARQL、WebSocket、RSS、CSV、SQLite、Parquet、Ingest（推送接收器）、Logs、Google Workspace、Microsoft 365、QuickBooks Online |

**直连型**数据源通过自己的驱动回答只涉及它们的查询，耗时不到 100 毫秒，也不经过联邦引擎。它们保留完整的连接器，所以仍然通过引擎与其他数据源联接。

**仅联邦型**数据源没有直连驱动。每个查询都通过联邦层到达它们。

**直读型（副本）**数据源有一个 DirectDriver，原生读取仓库数据（能用 Arrow 原生方式时就用），并把副本落地到活动引擎的物化存储中。之后查询针对该副本执行。参见[作为命名数据源的仓库](#warehouses-as-named-sources)。

**直连（无跨源连接器）**数据源有一个 DirectDriver，在数据源内整体执行单数据源语句，所有过滤条件、列和限制都会下推。它们没有 Trino 连接器，所以当语句把其中一个与其他数据源联接时，驱动会读取数据并落地一份副本，联接在活动引擎中针对该副本执行。

**由 Provisa 实时读取**的数据源，经由 Provisa 为其运行的读取器访问。读取器使用 PostgreSQL 协议，因此 DuckDB、PostgreSQL 和 ClickHouse 引擎会像附加 PostgreSQL 数据库一样附加它，事先无需复制任何数据。凡是数据源能够精确执行的筛选、列和行数限制，读取器都会发送给数据源，其余由引擎执行。在 Trino 引擎上，如果 Trino 自带该数据源的连接器，例如 Elasticsearch 或 Druid，则通过该连接器读取。无法附加读取器的引擎会落地副本。

**物化**数据源同样没有联邦连接器。Provisa 在启动时或查询时获取其数据，并缓存为 S3 或 PostgreSQL 中的 Parquet。联邦引擎从那里访问它们，进行跨数据源查询。

---

## 所有数据源 {: #all-sources }

Provisa 注册了 **87** 种数据源类型，即 Sources 表单所提供的类型。下表覆盖全部 87 种；索引即为计数。

| # | 分组 | 数据源类型 |
| --- | --- | --- |
| 1–16 | [RDBMS](#rdbms) | `postgresql`、`mysql`、`mariadb`、`singlestore`、`sqlserver`、`oracle`、`duckdb`、`cockroachdb`、`yugabytedb`、`greenplum`、`tidb`、`firebird`、`airport`、`saphana`、`hiveserver2`、`jdbc` |
| 17–25 | [云数据仓库](#cloud-data-warehouses) | `snowflake`、`bigquery`、`databricks`、`redshift`、`athena`、`fabric`、`synapse`、`trino`、[`motherduck`](#motherduck) |
| 26–30 | [Analytics / OLAP](#analytics-olap) | `clickhouse`、`druid`、`exasol`、`elasticsearch`、`pinot` |
| 31–34 | [数据湖 / 开放表格式](#data-lake-open-table-formats) | `iceberg`、`delta_lake`、`hive`、`hive_s3` |
| 35–39 | [NoSQL](#nosql) | `mongodb`、`cosmosdb`、`qdrant`、`cassandra`、`redis` |
| 40–44 | [代码源](code-sources.md) | `node`、`python`、`go`、`rust`、`spark` |
| 45–47 | [流式处理](#streaming) | `kafka`、`websocket`、`rss` |
| 48 | [推送接收器](#push-receiver) | `ingest` |
| 49–51 | [图与语义](#graph-semantic) | `neo4j`、`sparql`、Wikidata |
| 52–56 | [基于文件](#file-based) | `sqlite`、`csv`、`parquet`、`files`、`logs` |
| 57–58 | [可观测性及其他](#observability-other) | `google_sheets`、`prometheus` |
| 59–67 | [企业级 SaaS](#enterprise-saas-connectors) | `sharepoint`、`salesforce`、`servicenow`、`jira`、`cloudops`、`splunk`、`google_workspace`、`microsoft_365`、[`quickbooks`](#quickbooks) |
| 68–81 | [API 数据源](#api-sources) | `openapi`、`odata`、[`powerbi`](#power-bi)、[`dbt`](#dbt)、`graphql_remote`、`grpc_remote`、GitHub、GitLab、Shopify、Stripe、OpenMetadata、DataHub、Looker（参见 [Looker](#looker)）、SAP |
| 82 | [GovData](#govdata) | `govdata` |
| 83–84 | [数据质量检查器](#data-quality-checkers) | `soda`、`great_expectations` |
| 85 | [数据剖析器](#data-profiler) | `data_profiler` |
| 86 | [Kaggle 数据集](#kaggle-datasets) | Kaggle（通过 Sources 表单暂存；注册为 `files` 数据源；参见 [Kaggle 数据集](#kaggle-datasets)） |
| 87 | [Wikipedia](#wikipedia) | Wikipedia（注册为抓取所指定页面的 `files` 数据源；参见 [Wikipedia](#wikipedia)） |

Provisa 支持的每种数据源类型的参考。"Direct driver"（直连驱动）表示单数据源查询直接针对该数据源原生执行（亚 100 毫秒）。"Connector Name"（连接器名称）是当该数据源参与多数据源 JOIN 时所使用的联邦连接器。

### RDBMS {: #rdbms }

| Source Type | Direct Driver | Connector Name | Dialect | Mutations |
| ------------ | -------------- | ----------------- | ----------------- | ----------- |
| `postgresql` | asyncpg | postgresql | postgres | Yes |
| `mysql` | aiomysql | mysql | mysql | Yes |
| `mariadb` | aiomysql | mariadb | mysql | Yes |
| `singlestore` | — | singlestore | singlestore | Federated |
| `sqlserver` | aioodbc | sqlserver | tsql | Yes |
| `oracle` | oracledb | oracle | oracle | Yes |
| `duckdb` | duckdb | memory | duckdb | Yes |
| `cockroachdb` | asyncpg (pg wire) | postgresql | postgres | Yes |
| `yugabytedb` | asyncpg (pg wire) | postgresql | postgres | Yes |
| `greenplum` | asyncpg (pg wire) | postgresql | postgres | Yes |
| `tidb` | aiomysql (mysql wire) | mysql | mysql | Yes |
| `firebird` | — | — (DuckDB extension) | — | No |
| `airport` | — | — (DuckDB extension) | — | No |
| `saphana` | SQLAlchemy (`hana+hdbcli`) | — | — | No |
| `hiveserver2` | impyla (HiveServer2 over Thrift) | — | hive | No |
| `jdbc` | SQLAlchemy, at the source's own URL | — | chosen per source | No |

协议兼容的数据库复用某个基础协议的 JDBC 驱动、原生异步驱动和方言。CockroachDB、YugabyteDB 和 Greenplum 使用 PostgreSQL 协议，TiDB 使用 MySQL 协议。它们只需要注册表条目，不需要新的连接器代码。

`firebird`（Firebird 3/4/5）和 `airport`（Arrow Flight 服务器）是已登记的数据源类型，当 DuckDB 是活动引擎时，由 DuckDB 社区扩展就地访问。它们没有直连驱动，也没有联邦连接器。

#### `oracle` {: #oracle }

Oracle 的结果通过 python-oracledb 以 Arrow 读取（需要 26.1 或更高版本）。python-oracledb 没有 Arrow 形式的列类型会在数据库中转换：`ROWID` 和 `UROWID` 读作文本，`JSON` 读作 json，`XMLTYPE` 读作文本。对象类型、BFILE 和嵌套游标列会按名称被拒绝。要读取被拒绝的列，请选择把它转换为可读取类型的形式（例如它的文本）。

#### `saphana`

SAP HANA 通过其自有驱动读取，并复制到活动引擎的存储中，因此在每个引擎上都可访问。表单需要主机、端口（默认 39015）、用户名、密码和数据库；在多租户系统中，数据库指定租户。Register Table 列出用户可读取的 schema，不包括 HANA 的系统 schema。

#### `hiveserver2`

通过 Thrift 直接读取的 HiveServer2 端点，适用于只有该端点可达的 Hive 部署。它不同于 `hive` 和 `hive_s3`：后两者读取仓库的文件和 metastore，从不经过 HiveServer2。数据行通过该端点读取，并复制到活动引擎的存储中。表单需要主机、端口（默认 10000）、用户名、密码和数据库；`federation_hints.auth_mechanism` 选择身份验证方式（默认 `PLAIN`，例如 Kerberos 使用 `GSSAPI`）。

#### `jdbc` {: #jdbc }

没有专门命名的数据源类型的数据库，通过 Provisa 随附的任何 SQLAlchemy 方言访问。该数据源接受三个设置，保存在 `federation_hints` 中：

- `url`：连接 URL。它的协议名指明 SQLAlchemy 方言和驱动，例如 `postgresql+psycopg2://db.example.com:5432/sales` 或 `mssql+pyodbc://host:1433/db?driver=ODBC+Driver+18+for+SQL+Server`。URL 不带密码。用户名和密码放在数据源自己的字段中，其中的 `${secret:NAME}` 引用与对每个数据源一样有效。其包未安装的协议会使连接失败，并指明缺少的包。
- `sql_dialect`：Provisa 为该数据源编写的 SQL 风格。它是 SQLGlot 的方言之一，或用 `ansi` 表示 SQLGlot 的通用 SQL。它与 URL 无关，因此最接近 Postgres 的数据库可以在任何驱动之后写作 `postgres`。
- `capabilities.<engine>`：该数据源在该引擎上开启的能力，以逗号分隔的 `attach`、`predicate`、`join`、`aggregate` 和 `key_range` 列表给出。每一项在设置之前都是关闭的，并且按引擎分别保存。切换引擎后，新引擎上的任何能力在那里设置之前都不会开启。不提供函数下推。`attach` 适用于协议名指明内置数据源类型的 URL（`postgresql`、`mysql`、`mariadb`、`mssql`、`oracle`、`sqlite`、`duckdb`、`clickhouse`、`snowflake`，以及其他带 SQLAlchemy 协议的内置类型）。开启后，数据源以该内置类型在活动引擎上的方式挂接，通过该类型自己的挂接，使用 URL 所指明的主机、端口、数据库和用户。如果活动引擎没有该类型的挂接，则改为把数据源的行复制到它的存储中。Detect 的挂接检查会报告适用的是哪一种。

SQLite 或 DuckDB 文件以其路径命名，使用组织的令牌书写：`sqlite:///{files}/shop.db` 或 `duckdb:///{org}/shop.duckdb`。文件在令牌解析到的位置打开，离开组织文件夹的路径会被拒绝并指明该路径。在多组织服务器上，这是唯一允许的文件 URL。指名任何其他文件的 URL 会被拒绝，且 DuckDB 文件在关闭 DuckDB 外部访问的情况下打开。

Provisa 从不把整条语句发送给 JDBC 数据源。它的表按最底层读取，其余部分由引擎运行。小表可以改由其 replicate 设置整表复制，之后它就像任何其他已落地的表一样参与连接。Register Table 把每一列都作为可选参数提供，类型为 `column_value`，名为 `_nf_<column>`：真实列的值，以相等给出，把读取缩小到具有该值的行。数据管家可以把某个参数设为必需。遗漏必需参数的查询会在任何内容发送到数据源之前被拒绝，并指明表和参数。在 SQL 中，查询把参数作为 `_nf_<column>` 上的 WHERE 条件给出，在 GraphQL 中则作为参数。底层读取用一条 SELECT 读取表的各列，并为每个给定的参数加上相等过滤。它以数据源的 SQL 方言编写，值是绑定的而不是写入文本。行为该组参数而落地。当仅语句本身设置了行数限制时，读取以批次拉取游标，并在拿到足够的行后停止。

JDBC 数据源也可以运行客户自己的 JDBC 驱动。给出 `jdbc:` URL 以及另外两个设置：`jdbc_driver_jar`，驱动的 jar 文件（`{files}/...` 路径有效），和 `jdbc_driver_class`，驱动的类名。Provisa 通过 JPype 在它自己的 JVM 中直接打开该驱动，不涉及 Calcite。SQL 方言、能力设置和 Detect 的工作方式与 SQLAlchemy URL 相同。`jdbc:` URL 没有引擎挂接，所以表单不提供该选项。客户的 jar 作为代码在 Provisa 的 JVM 中运行，因此该选项仅适用于自托管安装。多组织服务器会拒绝它并说明原因，沙箱组织也一样。

**在 Sources 表单上。** JDBC 数据源的第一个字段是 **Driver**。选择 Provisa 随附的标准驱动之一（每个以其数据库命名），或 **Your own JDBC driver (jar)**。标准驱动要求主机、端口和数据库，对于 SQLite 和 DuckDB 则要求数据库文件（位于组织文件区的写作 `{files}/…`）。表单据此构建 URL。您自己的驱动要求 **JDBC URL**（其中不含密码）、**Driver class** 和 **JDBC driver jar**，jar 由您从自己的机器上传到组织的文件区。不运行客户驱动的服务器会按名称拒绝该 jar。然后选择 **SQL dialect**，在驱动的字段填写完毕后按 **Detect**。能力复选框（**Live attach**、**Filter pushdown**、**Join pushdown**、**Aggregate pushdown**、**Key-range pushdown**）适用于活动引擎，表单不要求您指名它。只有当活动引擎能够挂接该驱动的数据库类型时，才会出现 **Live attach**。

对于数据源被限制在公网地址的组织（沙箱，或多组织服务器上除部署自己的组织之外的任何组织），URL 只能携带以下驱动选项：

| 方言 | 允许的选项 |
| ------- | --------------- |
| `postgresql` | `sslmode`、`connect_timeout`、`application_name`、`target_session_attrs` |
| `mysql` | `ssl_mode`、`connect_timeout`、`charset` |
| `mssql` | `driver`、`Encrypt`、`TrustServerCertificate` |

任何其他选项都会按名称被拒绝。这包括指名另一台主机、文件、服务、初始化命令或本地文件加载的选项。自托管服务器和部署自己的组织可以传入其驱动接受的任何选项。

Detect 是表单上的一个按钮。它对表单所描述的连接，在活动引擎上运行只读检查，用数据源的 SQL 方言编写，并基于语句自己生成的行。它勾选通过的能力，并显示失败者来自数据源自身的错误。在保存表单之前不会保存任何内容。更改 URL 或方言之后，请再按一次 Detect。

网络 URL 的主机与任何其他数据源的主机一样接受检查（沙箱和多组织的出口规则），并且连接在被检查过的地址上建立，沙箱也不例外。连接时不会针对数据库检查任何内容。Register Table 列出数据源自己的 SQLAlchemy 方言所报告的架构、表和列。

### Cloud Data Warehouses {: #cloud-data-warehouses }

| Source Type | Direct Driver | Connector Name | Dialect | Mutations | Notes |
| ------------ | -------------- | ----------------- | ----------------- | ----------- | ------- |
| `snowflake` | SnowflakeDriver | snowflake | snowflake | Federated | 通过 snowflake-connector-python 读取；落地副本；`federation_hints` 中的 `account`/`warehouse`/`role` |
| `bigquery` | — | bigquery | bigquery | Federated | 没有 DirectDriver；通过联邦引擎或 BigQuery 引擎 ATTACH 访问 |
| `databricks` | DatabricksDriver | delta_lake | databricks | Federated | 通过 databricks-sql-connector 读取（Cloud Fetch、Arrow）；落地副本；`federation_hints` 中必须提供 `http_path` |
| `redshift` | — | redshift | redshift | Federated | — |
| `athena` | AthenaDriver | — | athena | 部分（INSERT 始终可用；UPDATE/DELETE/MERGE 仅限 Iceberg 表） | 无服务器 S3 查询；单数据源语句完整在 Athena 中执行；跨源联接落地副本；`federation_hints` 中必填 `region` |
| `fabric` | MssqlWarehouseDriver | — | tsql | Federated | Microsoft Fabric Warehouse；基于 TDS 的 T-SQL，Azure AD 身份验证；落地副本 |
| `synapse` | MssqlWarehouseDriver | — | tsql | Federated | Azure Synapse SQL；基于 TDS 的 T-SQL，Azure AD 身份验证；落地副本 |
| `trino` | SQLAlchemyDriver | — | — | Federated | 实时读取的远程 Trino 或 Presto 协调器。`database` 为 `catalog` 或 `catalog/schema`。端口 443 使用 HTTPS。密码是对保管库或环境变量的引用 |

#### `athena`

Amazon Athena 是基于 S3 数据的无服务器查询服务，按扫描的字节计费。只涉及 Athena 表的语句直接交给 Athena，过滤条件、列列表和 `LIMIT` 都会下推，所以 Athena 只扫描并收取该语句所需字节的费用。把 Athena 表与其他任何数据源联接的语句，会先从 Athena 落地一份完整副本。这会读取整张表，Athena 会为此计费；之后联接针对该副本执行。数据源的 Replicate 和负载保护设置决定落地的频率，而本说明是关于这项费用的唯一提醒。

**发现。** Register Table 调用 Athena 的元数据 API：`ListDatabases`、`ListTableMetadata` 和 `GetTableMetadata`。这些调用不运行任何查询，所以列出数据库和表、读取表的列都不产生按字节计的费用。只有在您选中某张表时才会获取它的列，分区键排在普通列之后。`array<…>`、`map<…>` 和 `struct<…>` 会变成 `text`，未知类型会被拒绝并指明其名称。

**源字段。**

| 字段 | 位置 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `database` | 源 | 是 | — | 默认查询的 Glue 数据库 |
| `username` | 源 | 否 | — | AWS 访问密钥 ID；可为 `${secret:…}` 或 `${env:…}` |
| `password` | 源 | 否 | — | AWS 访问密钥 Secret；可为 `${secret:…}` 或 `${env:…}` |
| `region` | `federation_hints` | 是 | — | AWS 区域，例如 `us-east-1` |
| `workgroup` | `federation_hints` | 否 | `primary` | Athena 工作组 |
| `s3_staging_dir` | `federation_hints` | 否 | 工作组默认值 | Athena 写入查询结果的位置；工作组未设置时必填 |
| `catalog` | `federation_hints` | 否 | `AwsDataCatalog` | Athena 数据目录 |
| `role_arn` | `federation_hints` | 否 | — | 每次调用时承担的 IAM 角色 ARN |

`username` 和 `password` 均为空时，使用 boto3 的凭证链：实例角色、环境变量（`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`）或命名 profile。只填其中一个将被拒绝。

**写入。** 每张已注册的表都接受 `INSERT`。`UPDATE`、`DELETE` 和 `MERGE` 只适用于 Iceberg 表，格式在注册时记录（`registered_tables.table_format`）。在 Hive 表上，请求 `UPDATE`、`DELETE` 或 `MERGE` 的写入会被拒绝，并指明表和操作。Athena 不返回写入的行，所以 `RETURNING` 子句会被拒绝，GraphQL 也不为这些表提供变更字段。写入途径是 `INSERT`、`UPDATE`、`DELETE` 和 `COPY`。`INSERT … ON CONFLICT`、`UPDATE … FROM`、`DELETE … USING` 和 `TRUNCATE` 会被拒绝，并指明其形式。

```yaml
- id: analytics-athena
  type: athena
  database: my_glue_database
  username: ${env:ATHENA_ACCESS_KEY_ID}
  password: ${env:ATHENA_SECRET_ACCESS_KEY}
  federation_hints:
    region: us-east-1
    workgroup: primary
    s3_staging_dir: s3://my-bucket/athena-results/
```

每次调用时承担角色（基础会话使用凭证链）：

```yaml
- id: analytics-athena
  type: athena
  database: my_glue_database
  federation_hints:
    region: us-east-1
    role_arn: arn:aws:iam::123456789012:role/AthenaQueryRole
    s3_staging_dir: s3://my-bucket/athena-results/
```

### MotherDuck

`motherduck`是托管在 MotherDuck 上的 DuckDB 数据库。在 DuckDB 引擎上它被就地附加；在 Postgres 引擎上它仍是 `pg_duckdb` 外部数据包装器（foreign data wrapper）连接器。

**连接。** `database` 指定 MotherDuck 数据库，或按共享地址指定一个共享。`password` 是 MotherDuck 令牌，与任何数据源密钥一样解析。

```yaml
- id: reference
  type: motherduck
  database: analytics            # attached as md:analytics
  password: ${secret:<name>}     # the MotherDuck token, or a reference to it
```

DuckDB 引擎执行 `ATTACH 'md:<database>'`；对于共享，`database` 是共享地址（`_share/...`），因此附加的是 `md:_share/...`。

- **令牌处理。** 引擎以 `SET GLOBAL motherduck_token = ?` 登录，令牌作为绑定值传入。它不出现在任何语句的文本中，因此任何日志、追踪或错误都不包含它。
- **无令牌。** 没有 `password` 的数据源在附加任何内容之前即被按名拒绝(`a MotherDuck source signs in with its token (the password field); none is set`)。没有这项检查，扩展会启动交互式登录并等待约一分钟。没有 `database` 的数据源同样会被拒绝。
- **每个引擎一个账户。** 一个引擎登录一个 MotherDuck 账户。令牌不同的第二个 MotherDuck 数据源会被按名拒绝："one DuckDB engine reads one MotherDuck account"。
- **写入**经由引擎进行，与 Postgres 引擎相同。

**混合（双重）执行**无需任何设置。在 DuckDB 引擎上，所有数据源都附加在同一个连接上，因此将 DuckDB 文件数据源的表与 MotherDuck 表联接的语句作为一条 DuckDB 语句执行，由 MotherDuck 决定每个部分在哪里执行。

> **数据移动。** 在双重执行下，MotherDuck 可能会把本地行移到它那一侧，用于它执行的部分。因此这样的语句可能把本地文件中的数据发送到组织的 MotherDuck 账户。除非可以接受把数据发送到该账户，否则不要将存有必须留在节点上的数据的文件与 MotherDuck 数据源联接。

MotherDuck 数据源只由 DuckDB 和 Postgres 引擎提供服务。其他引擎都没有它的连接器，也没有任何机制把它的表作为副本落地到那里。

### Analytics / OLAP {: #analytics-olap }

| Source Type | Direct Driver | Connector Name | Dialect | Mutations | Notes |
| ------------ | -------------- | ----------------- | ----------------- | ----------- | ------- |
| `clickhouse` | ClickHouseDriver | clickhouse | clickhouse | Federated | 通过 clickhouse-connect（HTTP）读取；启用 TLS 时在 `federation_hints` 中设置 `secure: "true"`；`native_port` 供 PostgreSQL 引擎以二进制方式挂接 |
| `druid` | — | druid (Trino) | druid | No | 从 `host` 和 `port` 处的 broker 实时读取。在 Trino 引擎上由 Trino 的连接器读取 |
| `exasol` | — | exasol | exasol | No | — |
| `elasticsearch` | — | elasticsearch (Trino) | — | No | 实时读取。其表为集群的索引、索引别名，以及您在 `mapping.tables` 中定义的表，列来自索引映射。在 Trino 引擎上由 Trino 的连接器读取，其属性来自该类型的映射 DSL |
| `pinot` | — | pinot | — | No | Trino `pinot` 连接器；`pinot.controller-urls` = Pinot 控制器的 host:port |

### Data Lake / Open Table Formats {: #data-lake-open-table-formats }

这些数据源类型仅支持联邦，没有直连驱动，也没有方言。

| Source Type | Connector Name | Time Travel | Notes |
| ------------ | ----------------- | ------------- | ------- |
| `iceberg` | iceberg | Yes (`as_of` argument) | — |
| `delta_lake` | delta_lake | Yes (`as_of` argument) | — |
| `hive` | hive | No | — |
| `hive_s3` | hive | No | S3 支持的 Hive |

### NoSQL {: #nosql }

`mongodb`、`cassandra` 和 `redis` 都拥有 Trino 连接器（`redis` 的属性由该类型的映射 DSL 构建）。

| Source Type | Connector Name | Mutations | Notes |
| ------------ | ----------------- | ----------- | --- |
| `mongodb` | mongodb (Trino) | No | 在 DuckDB 引擎上，集合从副本读取。请在数据源或表上设置 `cache_ttl`，或使用 `change_signal: native`；两者都没有时，读取会被拒绝 |
| `cosmosdb` | — | No | 实时读取。`host` 是账户终结点。使用账户密钥登录，或使用 Microsoft Entra 服务主体登录：将 `federation_hints.auth` 设为 `entra`，并设置 `federation_hints.tenant_id` 和 `federation_hints.client_id`。Cosmos DB 不保存架构，因此表的列就是您注册的列 |
| `cassandra` | cassandra（Trino）；在其他所有引擎上通过 cassandra-driver 进行 CQL 读取 | No | Keyspace 即为 schema；Register Table 列出某个 keyspace 的表，并根据集群的 schema 元数据为列定型（分区键作为主键）；`cassandra` extra 安装该驱动 |
| `redis` | redis（Trino）；在其他所有引擎上通过 redis-py 进行无 HTTP 读取 | No | 键前缀 `<table>:*` 即为一张表，一个 hash 即为一行；Register Table 列出存在的前缀，并根据前缀的 hash 为其列定型（`mapping.tables` 条目可覆盖模式、键列、值类型和列） |

**托管引擎上的 Redis。** 当组织的引擎是托管平台预置的引擎之一时，Redis 不可用。Trino 从目录自身目录中的描述文件读取 Redis 目录的表，而托管引擎在运行期间无法被赋予这样的目录。在那里保存或应用 Redis 数据源会被按名称拒绝（HTTP 422，`sources.redis_needs_engine_files`）；自托管部署按上文所述读取 Redis。

### Qdrant

`qdrant`由 Qdrant 自带的客户端 `qdrant-client` 读写。Qdrant **仅限实时**：这是源类型的属性，不是设置。它用自己的向量索引和 Query API 作答，任何副本都无法给出同样的答案，因此其表永远不会被复制。Qdrant 源及其表没有 Replicate 选项；对其设置 `replicate` 值或 `row_materialize` 会被拒绝。

**连接。** `host` 是实例的 URL 及端口（`https://<cluster>.cloud.qdrant.io:6333`，或自托管的 `http://qdrant:6333`）；`password` 是其 API 密钥，是在读取该源时解析的密钥引用，无密钥的实例则留空。`federation_hints.prefer_grpc: true` 改为通过 Qdrant 的 gRPC 端口读取，而非 REST。该源只有一个 schema，即 `default`。

**集合表。** 集合（collection）就是一张表。Register Table 提供集合的列：`id`（点 ID，即其键，路径 `@id`）、payload 的字段（已建索引的字段按其索引定型，其他字段按抽样点的提示定型；嵌套字段连同路径展平），以及每个向量一个 `json` 列（路径 `@vector`，命名向量则为 `@vector.<name>`），默认不选中。向量列会指明它所存嵌入所属的已注册嵌入模型，从维度等于该向量大小的模型中选择（在 Register Table 中，以及编辑器的“类型与键”标签页）；选择模型即注册该向量。

**针对单个 Qdrant 源的语句。** 只读取一个集合的语句，在 Qdrant 的 API 能够精确表达它时于 Qdrant 中运行：

- payload 条件转为 Qdrant 过滤器（`=`、`<>`、`IN`、数字和日期的范围、`IS NULL`、`AND`、`OR`、`NOT`）；保持 SQL 的 NULL 语义，因此 `lang <> 'en'` 会跳过没有 `lang` 的点；
- 仅对 `id` 的条件（`=` 或 `IN`）是一次 `retrieve`；其他任何读取是带过滤的 `scroll`；
- `ORDER BY cosine_similarity(<vector>, <query>) DESC LIMIT k` 是对距离为 Cosine 的向量的一次 `query_points`，过滤器在取 top-k 之前应用。文本查询由该向量的模型嵌入。答案带有警告：top-k 是近似的，通过 Qdrant 的索引选出。

其他情况（聚合、`GROUP BY`、计算列或脱敏列、非“最相似优先”的排序）由引擎作答，见下文。

**由引擎作答的语句。** 当语句把集合与另一个源联接，或对其列做计算时，该集合的那一部分会在该语句执行时从 Qdrant 实时读取，并以行的形式交给引擎。这一部分包括集合的列、语句中仅针对该集合的条件（其行规则也在内），以及在集合于其 `SELECT` 中单独读取时，该 `SELECT` 的相似度排序和 `LIMIT`。Qdrant 无法精确表达的部分会被拒绝，并指明表及原因。没有条件、没有键、没有 top-k 的部分会读取整个集合，同样被拒绝。针对参数（`$1`）的条件留给引擎处理。

**写入。** 对集合的 `INSERT`、`UPDATE` 和 `DELETE` 在 Qdrant 中运行：

- `INSERT … VALUES` 指明 `id` 列并写入新点。集合中已有的 `id` 会按名称被拒绝。该检查先读取 id，因此与写入不是原子的。
- `INSERT … ON CONFLICT (id) DO UPDATE SET c = EXCLUDED.c, …` 是 upsert。语句未设置的列保持原值。
- `UPDATE` 和 `DELETE` 作用于其 `WHERE` 选出的点，以 Qdrant 过滤器的形式；没有过滤器形式的条件会被拒绝。
- 写入向量列的文本由该列的模型嵌入。写入其中的向量必须具有该模型的维度。

**搜索表。** 向量搜索是一张搜索表：其 `query_template` 保存一个 Query API 请求。

```json
{"collection": "docs", "query": "@query_vector", "using": "text",
 "filter": {"must": [{"key": "lang", "match": {"value": "@lang"}}]},
 "limit": "@k", "score_threshold": 0.5, "model": "text-embedding-3-small"}
```

- `query` 始终是参数；`using`、`filter`、`limit`、`score_threshold` 和 `model` 为可选。`using`、`filter`、`limit` 或 `score_threshold` 中恰好为 `"@name"` 的值同样是参数。
- 每个参数都是该表的参数（`query_arg`），被严格转换为其声明的类型，并作为 JSON 值放入请求，绝不放入其文本。查询的参数是 `array(double)`，且必填。
- 调用方像传递任何参数一样传递它们：SQL 中为 `SELECT id, score, title FROM docs_search WHERE _nf_query_vector = '[0.1, 0.2, …]' AND _nf_lang = 'en'`，GraphQL 中为字段参数。
- 未给出的可选参数不做任何过滤：其条件从过滤器中省略。没有 `limit` 时，搜索返回 Qdrant 的默认值，即 10 个点。
- 过滤器由 Qdrant 在选出最近点之前应用，因此是精确的。语句中的其他条件之后才缩小搜索返回的点；不会取回更多。
- `score` 是集合自身针对所搜索向量的度量：对 Cosine 集合而言就是余弦相似度。Register Table 列出集合的向量及其大小和距离。
- `model` 指定一个已注册的嵌入模型（`vector_models`，管理 → AI Models）。此时给定的查询文本由该模型嵌入，给定的向量必须具有该模型的维度。没有 `model` 时，查询必须是向量。

搜索按每条语句、在其参数下读取，其行在这些参数下保留一个表 TTL 的时间。搜索表是只读的。

**由连接提供参数的搜索。** 关系可以用另一张表的列为搜索的参数提供值，就像它为代码表提供参数一样：它的 `parameters` 映射列出每个参数及其取值的源列。把搜索与该表连接的语句随后会针对源值的每一组不同取值（按语句角色所读到的值）各运行一次 Qdrant 查询，关系未提供的参数则使用语句自身的参数。搜索返回的点不保存找到它们的查询的任何信息，因此关系按查询的参数列连接：每个点在该列中携带它被搜索时所用的值。

```yaml
relationships:
- {id: line-searches, cardinality: one-to-many, source_table_id: line, source_column: text,
   target_table_id: lines_like, target_column: _nf_query,
   parameters: {query: text, sonnet: sonnet_number}}
```

```sql
SELECT l.id, s.id AS near_id, s.score
FROM line AS l JOIN lines_like AS s ON s._nf_query = l.text
WHERE s._nf_k = 3
```

每一行诗句的词语都会被搜索，并通过搜索的 `"@sonnet"` 过滤器排除该行所属十四行诗的点，每一行都会得到为它找到的三个点。自行给出某个被提供参数的语句，例如 `WHERE s._nf_query = 'the ravages of time'`，会按自身参数读取搜索，不再由关系提供参数。

### Streaming {: #streaming }

| Source Type | Mechanism | Mutations |
| ------------ | ----------- | ----------- |
| `kafka` | 联邦 Kafka 连接器；通过 Confluent Schema Registry（Avro、Protobuf、JSON Schema）、手动定义或样本推断获取 schema | 否；表的实时输出发布到 Kafka |
| `websocket` | 外部 WebSocket 数据流 — 连接、订阅、接收事件；结果会被物化 | No |
| `rss` | RSS 2.0 / Atom 订阅源 — 轮询、按 pubDate/updated 设置水位线；结果会被物化 | No |

**托管引擎上的 Kafka。** 在托管平台预置的引擎上，Kafka 数据源必须指定一个模式注册表（`schema_registry_url`）。主题列只由模型声明的数据源在保存或应用时会被按名称拒绝（HTTP 422，`sources.kafka_needs_schema_registry`），因为它的表描述需要一个无法交给运行中引擎的目录。SASL 凭据以内存方式送达这些引擎（参见[安全](security.md#the-federation-engine-trino)）。

### Push Receiver {: #push-receiver }

| Source Type | Mechanism | Mutations |
| ------------ | ----------- | ----------- |
| `ingest` | 外部服务通过 POST 提交 JSON 事件；结果会被物化 | No |

发往 `POST /data/ingest/{source_id}/{table}` 的请求携带一个 JSON 对象或由它们组成的数组。其中的事件要么全部保存，要么全部不保存：它们在一个事务中写入，因此只要有一个无法保存，就一个也不保存，发送方会收到错误并可以重新发送该请求。不是 JSON 对象的项会使请求以状态 400 失败，错误中会指明它的位置（从 1 开始计数）。不同请求的事件绝不会合并为一次写入。

### Graph & Semantic {: #graph-semantic }

| Source Type | Mechanism | Mutations |
| ------------ | ----------- | ----------- |
| `neo4j` | 通过 HTTP API 执行 Cypher，结果缓存在 PostgreSQL 中 | No |
| `sparql` | 通过 SPARQL 1.1 POST 请求，结果缓存在 PostgreSQL 中 | No |

### File-Based {: #file-based }

有三种机制覆盖文件类数据源。单文件数据源和文件爬取器使用 `path` 字段而非 `host`/`port`。 第三种 [Logs](#logs) 在其 `mapping` 中用通配符（glob）指定文件，并且只读取 Provisa 服务器上的文件。

**文件数据库与单文件数据源。** `sqlite`、`duckdb`、`csv` 或 `parquet` 数据源把 `path` 指向单个文件。（`duckdb` 数据源把位置保存在表单的 `database` 字段中。）

| Source Type | 位置 | Mutations |
| --- | --- | --- |
| `sqlite` | 本地路径、`https://`, `s3://`, `gs://`, `az://` | 本地文件上为是；远程文件上无 |
| `duckdb` | 本地路径、`https://`, `s3://`, `gs://`, `az://` | 本地文件上为是；远程文件上无 |
| `csv` | 本地路径、`https://`, `s3://`, `gs://`, `az://` （DuckDB 引擎） | 否 |
| `parquet` | 本地路径、`https://`, `s3://`, `gs://`, `az://` （DuckDB 引擎） | 否 |

使用其他任何协议（例如 `ftp://`）的路径会被拒绝："DuckDB reads no file at a `ftp://` location"。

**远程位置的凭据。** 将其放在数据源的 `federation_hints` 中。每项凭据只作用于该路径自身的存储桶或容器，因此一个数据源的凭据永远不会用于另一个数据源的位置。未提供凭据的数据源按公共位置读取。

| 位置 | `federation_hints` 键 |
| --- | --- |
| `s3://` | `access_key_id`、`secret_access_key`；可选 `region`、`endpoint`（R2 或 MinIO 等 S3 兼容存储） |
| `gs://` | `gcs_access_id`、`gcs_secret_key`（HMAC 密钥） |
| `az://` | `azure_account_name`, `azure_account_key` |

**远程 SQLite 和 DuckDB 文件为只读。** DuckDB 引擎以 `READ_ONLY` 就地附加它们，基于其上的表不提供 insert、update 或 delete。在不附加 SQLite 的引擎上，远程 SQLite 文件通过一个以只读方式附加它的临时 DuckDB 连接读取，其行照常落地。

**上传文件。** 在 `sqlite`、`duckdb`、`csv` 或 `parquet` 数据源的表单中，上传文件而不是输入路径。文件以流式写入磁盘，从不保存在内存中，存放到组织文件夹下的 `files/<source id>/<file name>`，数据源的路径随即指向它。

- **替换。** 再次上传会取代先前的文件，无论其名称为何，并且数据源会重新预配，使下一次读取看到新文件。
- **删除。** 删除数据源会删除其上传的文件。其他操作都不会删除它。
- **权限。** 只有具备 `source_registration` 能力的角色才能上传。
- **大小限制。** 设置 `sources.max_upload_bytes`（环境变量 `PROVISA_SOURCES_MAX_UPLOAD_BYTES`）限制文件大小，默认 1 GiB（1073741824 字节），最小为 1，在上传开始时读取。更大的文件会以 HTTP 413 被拒绝并注明限制，且不保留任何部分。
- **路径。** 当路径为该数据源的上传文件时，表单的路径字段为只读。
- **名称。** 数据源 id 和文件名只能使用字母、数字、`.`、`_` 和 `-`。
- **存储。** 上传的文件与任何组织文件一样存储：位于组织文件夹下，组织文件夹加密时随之加密，并在共享挂载上对每个节点可见。

**下载文件。** `csv` 或 `parquet` 数据源也可以通过下载获得它的文件。在数据源表单上选择 **Download a copy** 并指定一个文件：服务器上的路径、`https://` 地址，或用表单为该存储保存的凭据读取的 `s3://` 地址。Provisa 通过上传路径把文件流式写入组织文件夹中的 `files/<source id>/<file name>`，大小限制、存储和替换方式都与上传相同，数据源读取这份副本。

- **何时重新获取。** 由数据源的缓存 TTL 决定。从该数据源构建的表在副本生成后其 TTL 到期时，会先重新获取文件。TTL 为 -1 时，文件只获取一次并保留。
- **服务器上的路径。** 服务器路径在解析其符号链接后，必须是设置 `sources.download_roots`（环境变量 `PROVISA_SOURCES_DOWNLOAD_ROOTS`）所列某个目录下的文件。默认不列出任何目录。目录之外的路径会按名称被拒绝，且不复制任何内容。
- **多个组织。** 在多组织服务器（`multitenancy: true`）上，无论该设置为何，服务器路径都会按名称被拒绝，只提供 `https://` 和 `s3://`。主机解析到服务器自身网络内部（私有、回环或链路本地）的地址也会按名称被拒绝，每次重定向都会检查。
- **它的表，作为草稿。** 创建数据源时，表单会提议立即在您选择的域中把它的表建为草稿。表以数据源命名，并按 Register Table 会给出的建议从文件推断类型；在 steward 将其移出草稿之前，它不对外提供服务。该选项默认开启。
- **通过 Polly。** 给 Polly 一个指向单个 CSV 或 Parquet 文件的完整解析路径，她会提议带有下载和草稿表的数据源，并在您确认后创建它。目录、glob 或多个文件则会成为文件数据源。

**写入本地 SQLite 或 DuckDB 文件，以及锁。** 写入会获取文件锁，且从不等待。当另一个进程或节点持有该文件时，写入会被拒绝，并注明数据源及其文件已被锁定。

- **SQLite。** 写入设置 `PRAGMA busy_timeout = 0`，因此被锁定的文件会立即失败。
- **DuckDB。** DuckDB 只在只读打开之间共享文件。因此引擎的附加和数据源自身的连接都以只读方式持有文件，每个节点可同时读取。写入会暂停本进程的持有者，仅为该语句以读写方式打开文件，然后关闭。如果打开时无法获取锁，写入会被拒绝。

**共享挂载。** 在挂载由多个节点共享的加密组织文件夹中（设置 `org_files.shared_mount`），对其中 SQLite 或 DuckDB 文件的写入会直接被拒绝，并注明数据源。文件夹加密层（gocryptfs）不会把文件锁传递到其他节点，因此没有任何机制能阻止两个节点同时写入。读取仍然可用。

未加密共享的文件夹必须以能到达每个节点的锁进行挂载：启用锁定的 NFS 挂载，而不是 `nolock`，也不是 `local_lock`。没有任何探测检查这一点；这是部署要求。

**文件爬取器（`files` 数据源）。** 它把 `path` 指向一个通配符（glob），递归遍历，并把该目录注册为一个联邦表目录。它通过多种传输方式读取多种格式：

| Formats | Transports |
| --- | --- |
| CSV、TSV、JSON、YAML、Excel（XLS/XLSX）、Parquet、Arrow，以及转换为表格的文档 — HTML、Markdown、DOCX、PPTX | 本地文件系统、HTTP(S)、`s3://`、`hdfs://`、`ftp://`/`ftps://`、`sftp://`、`iceberg://`、SharePoint（REST 和 Microsoft Graph） |

```yaml
- id: sales_files
  type: files
  path: s3://bucket/sales/**/*.csv   # glob; local and http(s):// also supported
```

`files` 数据源只读取其路径之下的内容：

- **指向单个文件的路径**只包含该文件。要读取它旁边的文件，请给出文件夹。
- **表的文件模式**相对于数据源的文件夹。跳出该文件夹、自行指定位置或包含 `${` 的模式会被拒绝。
- **指向文件夹之外的链接**不会被跟随。通过这种链接到达的表会被拒绝，消息会指明该链接。数据源的其他表仍可读取。

任何 `files` 数据源也可以在其 mapping 中声明 `crawl`，设置与 [Wikipedia](#wikipedia) 下列出的相同：此时数据源会先读取网页，并将每个 HTML 数据表和每个链接的 CSV、TSV、Excel、JSON、DOCX 或 PPTX 文件作为表落地到其目录中。抓取不会落地 Parquet 文件。请下载该文件，并将其注册为 `parquet` 数据源。

`files` 数据源不会读取含有 Brotli 压缩列的 Parquet 文件，Trino 引擎的 `files` 和 `parquet` 数据源也不会。该数据源会被拒绝，并指明文件和列；如果 Provisa 无法打开某数据源的 Parquet 文件进行检查，该数据源同样会被拒绝。请使用 zstd 或 snappy 写入该文件，或在 DuckDB 引擎上将其注册为 `parquet` 数据源。

#### Excel 工作簿 {: #excel-workbooks }

一个工作表可以包含多张表。读取器先取工作簿自己的 Excel 表（**Format as Table**）和命名区域。然后在每个工作表的其余部分搜索单元格块：两个空行结束一张表，两个空列把并排的表分开。在每个块内，它找到标题行、表头行和数据行。表命名为 `<file>__<sheet>`，当表上方有标题行时，后面再加 `_<title>`。

当工作簿读取有误时，请在其表单的 **Excel tables** 下给数据源提示。每个提示都显示 Auto-detect，直到您给它一个数字。

| 提示 | 它设置什么 | 自动 |
| --- | --- | --- |
| Header rows | 表头行的确切数量 | 检测 |
| Most header rows | 作为表头行读取的最多行数 | 3 |
| Blank rows between tables | 连续多少个空行结束一张表 | 2 |
| Blank columns between tables | 连续多少个空列分隔表 | 2 |
| Fewest columns | 一张表至少有的列数 | 2 |
| Fewest data rows | 一张表至少有的数据行数 | 1 |
| Range | 一张表的确切单元格，例如 `Sheet1!A3:F200` | 无 |

顶部的提示适用于数据源的每个工作簿。在 **For one workbook or table** 下，您可以按文件名为单个工作簿设置，或按名称为单张表设置；该提示优先于上面的提示。空行和空列提示适用于工作簿，范围适用于表，表采用您给它的名称。在配置中，这些提示是数据源的 `mapping.excel_hints`：

```yaml
- id: books
  type: files
  path: /data/books/**
  mapping:
    excel_hints:
      max_header_rows: 1
      workbooks:
        watch_list.xlsx: {column_gap: 1}
      tables:
        report__totals: {range: "summary!H3:K20", header_rows: 2}
```

读取器不接受的提示会在保存数据源时被拒绝，消息会指明它。


在 DuckDB 引擎上，`files` 以原生方式读取，解析出的目录下每个 `<table>.csv` 对应一个 `read_csv_auto` 扫描视图。在没有自带 `files` 连接器的引擎上，数据行通过 sharepoint 和 splunk 所用的、随连接器提供的同一个 Calcite pgwire 服务器（`pgwire-file`）落地。参见下方的[企业级 SaaS 连接器](#enterprise-saas-connectors)。

#### Logs {: #logs }

日志会被读入一张表，每条记录一行。可以在两个地方设置日志：

- **已注册数据源的日志** 在该数据源上开启，并成为它的又一张表。PostgreSQL 和 Snowflake 数据源有这个开关。
- **`logs` 数据源** 从 Provisa 服务器上的文件读取一份日志。用于不属于任何已注册数据源的日志：应用程序、Web 服务器或系统的日志。

**已注册数据源的日志。** 在 Sources 表单中，打开该数据源的 Settings 标签页，开启 **Read this source's statement log**。该标签页随后会显示日志的表、它有多少行、上次读取的时间，以及上次读取失败时的原因。在配置文件中，日志位于数据源 `mapping` 下的 `log` 中：

```yaml
sources:
  - id: orders-pg
    type: postgresql
    # host, port, database, username, password
    mapping:
      log:
        query:
          on: true
          glob: /var/log/postgresql/*.csv   # the files the server writes its log to
  - id: warehouse
    type: snowflake
    # host, database, username, password, federation_hints
    mapping:
      log:
        query:
          on: true
          credential:                       # optional: a login for this log only
            username: LOG_READER
            password: ${secret:SF_LOGS}
            role: AUDITOR
```

| 数据源 | 读取 | 接受 |
| --- | --- | --- |
| `postgresql` | PostgreSQL 自己的日志文件：`.csv`、`.json` 或普通的 `.log`，由通配符中的文件名或 `format` 判断 | `glob`、`format`、`line_prefix` |
| `snowflake` | `SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY` | `credential` |

该表以 `<source>_query_log` 注册在 `ops` 域中，数据源 id 中的连字符写成下划线：`orders-pg` 得到 `orders_pg_query_log`。它无需另行告知就描述其数据源。PostgreSQL 每 5 分钟、Snowflake 每小时检查一次其文件或历史中的新记录；设置该表的 Cache TTL 可以改变这一间隔。你在表上设置的内容在日志设置变更时保持不变。

关闭后，日志不再被读取，表保留已有的行。再次开启后，从停止的位置继续读取。该表不能单独删除；它随其数据源一起删除。

`line_prefix` 是服务器的 `log_line_prefix`，用于其普通日志文件；只有当文件是普通格式时（按所选格式或文件名判断），表单才会询问它。前缀中每个指代某项内容的部分（例如表示用户的 `%u`）都会成为一列。服务器使用 PostgreSQL 的默认值 `%m [%p] ` 时可省略。

Snowflake 的历史通过数据源自己的连接、以数据源的登录读取。该登录需要访问 `SNOWFLAKE` 数据库的 `ACCOUNT_USAGE` 模式。`credential` 为日志提供它自己的登录，若你指定，还可带有自己的 `warehouse` 和 `role`。它仅用于读取该日志，别无他用，因此数据源的登录可以不具备该权限。密码必须是对密钥的引用。

Snowflake 历史的刷新从已读取的最新 `END_TIME` 减去 45 分钟处继续，因为 Snowflake 可能在语句结束这么久之后才把它加入视图。读取两次的语句按其 `QUERY_ID` 只算一行。如果视图缺少 Provisa 读取的某一列，刷新会失败并指明该列。

保存数据源时会尝试读取一次 Snowflake 的历史。即使日志无法读取，数据源也会保存，并有一条消息给出原因。当该日志匹配到另一份日志正在读取的文件时，你也会收到一条消息。

**从文件读取的日志。** `logs` 数据源用完整路径或通配符（glob）指定文件，并指定其记录所用的格式。格式无法读取的记录会连同原始文本和原因一并保留，绝不丢弃。

```yaml
sources:
  - id: mac-install-log
    type: logs
    mapping:
      glob: /var/log/install.log*   # the live file and its rotated, compressed copies
      format: macos_install
```

文件日志接受 `glob` 和 `format`，以及只有 `regex` 格式接受的 `pattern` 和 `record_start`。映射不认识的键会被按名称拒绝。

```yaml
    mapping:
      glob: /var/log/myapp/*.log
      format: regex
      pattern: '(?P<ts>\S+ \S+) (?P<level>[A-Z]+) (?P<message>.*)'
      record_start: '\d{4}-\d{2}-\d{2} '   # a stack trace joins the line it follows
```

一个 `logs` 数据源只保存一份日志。日志列表（`logs`）和经由另一个数据源读取的日志（`via`）会被按名称拒绝，并指向保存该日志的数据源。

**未注册数据库的日志。** 这只能在配置文件中设置。用 `preset: postgresql` 代替格式，并在 `describes` 中指明该数据库。预设说明哪些列保存语句、语句何时运行以及由谁运行。它接受上文所述的 `format` 和 `line_prefix`。

```yaml
    mapping:
      preset: postgresql
      glob: /var/log/billing/*.csv
      describes: billing        # the id the database would be registered under
```

在 Sources 表单中，这样的数据源会显示其日志、它所描述的数据库及其行前缀，并原样保存它们；其文件和格式可以在那里编辑。当有数据源以该 id 注册时，其面板会在标签页上方提供挂接该日志的选项。**Attach the log** 使其成为该数据源自己的日志：表保留其名称、设置和行，日志从已到达的位置继续读取，而该 `logs` 数据源会被删除。

**已位于表中的日志。** `kind`、`describes` 和列映射属于表，因此任何数据源的表都可以带有它们，写在配置文件中的 `log` 下：

```yaml
tables:
  - source_id: ops-pg
    table: statement_history
    log:
      kind: query
      describes: orders-pg
      mapping:
        statement_text: sql_text
        executed_at: ran_at
```

在 Sources 表单中，Logs 数据源在 File 下显示为“Log files”。表单会询问文件及其格式，并链接到每个已注册的 PostgreSQL 或 Snowflake 数据源，在那里开启该数据源自己的日志。如果你选择 PostgreSQL 格式，表单会说明这是某个数据库的日志，并链接到已注册的 PostgreSQL 数据源以及新建数据源。你仍然可以保存：此时日志是一张由其记录组成的普通表，不描述任何数据库。

**Preview** 按钮会在保存之前显示通配符匹配的文件、格式给出的列，以及最新文件的前 20 行。PostgreSQL 数据源的日志也有同样的按钮。

**通配符。** 它必须是完整路径；`~` 会被展开，相对路径会被拒绝（“name the files by their full path”）。匹配使用 Python 的 `glob` 非递归模式，因此 `**` 的行为与 `*` 相同，只在一级目录内匹配。只取常规文件，按名称排序。空文件在有内容之前会被跳过。 通配符可以引用环境变量，例如 `${env:LOG_DIR}/*.log`。数据源按原样保存该引用，并在每次读取文件时解析它；未设置的变量会被按名称拒绝。

**每一行自带的列。** 在文件日志中，这些列排在格式给出的列之前：

| 列 | 类型 | 含义 |
| --- | --- | --- |
| `_file_id` | text | 文件的标识：其前 4096 个字节（解压后）的校验和 |
| `_file_name` | text | 读取该记录时所用的路径 |
| `_line_offset` | bigint | 记录首行在解压后文本中的字节偏移 |
| `_entry` | bigint | 该行是记录中的第几个条目：除批量记录（例如 CloudTrail 文件的 `Records`）外均为 0 |
| `_raw` | text | 记录的原始内容 |
| `_parse_error` | text | 记录或其中某个值无法读取的原因；读取成功时为 NULL |
| `_landed_at` | timestamp | 该行落地的时间 |

`_file_id`、`_line_offset` 和 `_entry` 构成该行的键，因此读取两次的记录仍是同一行。

**格式与预设。** 格式下拉框按系列对格式分组；最后一项 `regex` 是你自己的模式。

| 系列（表单标签） | 格式名称 |
| --- | --- |
| Common formats | `rfc3164`, `rfc5424`, `macos_install`, `clf`, `combined`, `jsonl`, `logfmt`, `w3c`, `cef`, `gelf` |
| Amazon Web Services | `aws_alb`, `aws_nlb`, `aws_elb`, `aws_cloudfront`, `aws_s3_access`, `aws_cloudtrail`, `aws_vpc_flow`, `aws_waf`, `aws_route53_resolver` |
| Databases and runtimes | `postgresql_stderr`, `postgresql_csvlog`, `postgresql_jsonlog`, `mysql_error`, `mysql_slow`, `mongodb`, `redis`, `log4j2_default`, `logback_default`, `python_logging` |
| Google | `gcp_cloud_logging`, `android_logcat`, `chrome_net_export` |
| Containers and Linux | `kubernetes_cri`, `journald_json`, `linux_auditd`, `linux_dmesg` |
| Microsoft | `ms_iis`, `ms_windows_firewall`, `ms_dns_debug`, `ms_dhcp_audit`, `ms_exchange_tracking`, `ms_sqlserver_errorlog`, `azure_storage_analytics`, `azure_monitor`, `windows_evtx` |
| Network security monitoring | `zeek_tsv`, `zeek_json`, `suricata_eve`, `snort_fast` |
| Web servers and proxies | `nginx_error`, `apache_error`, `haproxy_http`, `squid_access`, `envoy_access`, `caddy_access`, `traefik_access` |
| Your own | `regex` |

共有 56 种内置格式，外加 `regex`。

**格式如何产生列。** 格式通过四种方式之一获得列。

- **固定列。** 大多数格式自行声明列及类型。例如 `rfc3164` 给出 `timestamp`、`facility`、`severity`、`host`、`process`、`pid` 和 `message`；`facility` 和 `severity` 由 `<PRI>` 值计算得出。BSD syslog 行不带年份，因此年份取文件最后写入的年份；若该行的月份晚于最后写入的月份，则取前一年。
- **由记录命名的字段。** `jsonl` 和 `logfmt` 的列取自文件开头若干行中出现的字段（设置项 `logs.preview_lines`，默认 1000）。每列取所见全部值都适用的最窄类型：先 boolean，然后依次为 integer、float、timestamp 和 json，否则为 text。后续记录携带但没有对应列的字段会进入一个 `extra` json 列。
- **由表头命名的字段。** `w3c` 及基于它的预设读取每个文件的 `#Fields:` 行；`date` 和 `time` 合并为一个 `timestamp` 列。`aws_cloudfront`、`ms_iis`、`ms_windows_firewall`、`ms_exchange_tracking` 和 `zeek_tsv` 以同样方式读取 `#` 开头的表头行，`aws_vpc_flow` 则读取以 `version` 开头的表头行。读到表头行的位置会随文件保存，因此之后继续读取的文件保留其字段。
- **`regex`。** 每个命名组（例如 `(?P<level>…)`）是一个 text 类型的列。

Register Table 界面会列出这些列及其类型，并标出键。 读取行时，每个值都会转换为其列在已注册表中的类型，因此在那里更改的类型就是实际应用的类型。列无法容纳的值变为 NULL，原因写入 `_parse_error`。

长度超过 `logs.max_line_bytes`（默认 65536）的记录，其开头字节保留在 `_raw` 中，且不会被解析；`_parse_error` 给出其长度。以 UTF-8 或 UTF-16 字节顺序标记开头的文件按该编码读取，其他文件按 UTF-8 读取。

**跨行记录。** 带有记录起始模式的格式，用匹配该模式的一行加上其后所有不匹配的行组成一条记录。堆栈跟踪会与其异常保持在一起，慢查询条目也保持完整。第一个匹配之前的行自成一条记录；格式通常会拒绝它，但该行会被保留。带记录起始的内置格式有 `rfc3164`、`macos_install`、`aws_cloudtrail`、`postgresql_stderr`、`postgresql_csvlog`、`mysql_error`、`mysql_slow`、`log4j2_default`、`logback_default`、`python_logging`、`chrome_net_export`、`ms_sqlserver_errorlog` 和 `azure_monitor`。使用 `regex` 时，请自行设置 `record_start`。

有两种格式自行读取记录，而不是按行读取。`kubernetes_cri` 会把运行时拆分的部分（`P`）行合并为一条记录，`windows_evtx` 读取二进制 `.evtx` 文件。

仍在写入的文件只读到其最后一个完整的行。对于多行格式，则读到其最后一条记录的起点，因为下一行可能延续该记录。文件 2 秒没有写入后，最后一条记录即视为完整。

**轮转。** 文件由其前 4096 个字节（解压后）的校验和识别，而不是由名称识别。当 `system.log` 轮转为 `system.log.0`，再压缩为 `system.log.0.gz` 时，所有副本是同一个文件。读取从上次读到的字节继续，因此没有任何一行会被读两次。

- 压缩根据文件的前几个字节识别，绝不看名称：gzip 和 bzip2。压缩文件视为已完整。
- 轮转副本及其压缩孪生文件若都被匹配，则只读一次，取自压缩的那个。
- 发现文件比已读偏移更短，说明它被截断了：它是新文件，从头读取。旧文件的行保留。
- 短于 4096 字节且开头相同的文件通过 inode 区分，因此仍是两个文件。
- 通配符不再匹配的文件会被遗忘；其行作为历史保留。

**刷新与实时投递。** Logs 表是一份副本。没有任何东西监视这些文件。当数据源的变更信号为 `probe` 或 `ttl_probe` 时，其探测会对每个匹配文件的路径、inode、大小和最后写入时间做摘要；摘要不同时，就会请求刷新。Logs 数据源接受的探测类型是 `hash` 和 `none`。

刷新只读取新增内容。每个文件从上一轮读到的位置继续读取，行按键写入，每批 5000 行，然后才保存新位置。在这两步之间中断的一轮，会重新读取那些记录，得到的仍是同样的行。每一轮都在 `_landed_at` 中为其行打上时间戳，实时投递以该列作为水位线。表定义变更会触发整体重建，从每个文件的开头重新读取。

**允许的根目录。** 操作员设置 `logs.allowed_roots` 列出通配符可以解析到的目录。默认值为 `["/var/log"]`；它是 Admin → Settings 的 Security 卡片上的一个列表，也可通过 `PROVISA_LOGS_ALLOWED_ROOTS` 设置，更改时会要求确认。每个根目录都在 `~` 展开并解析符号链接之后确定。

适用两项检查。通配符的固定部分（到第一个通配符为止）必须解析到某个根目录之内；这在保存数据源时检查，之后每次预览或读取时也检查。每个匹配的文件在跟随其符号链接后也必须解析到某个根目录之内，因此指向 `/var/log` 之外的符号链接会被拒绝。拒绝信息会给出路径、其解析结果以及允许的根目录：

```text
/home/me/app.log resolves to /home/me/app.log, outside the directories log files may be read from: /var/log
```

保存时的错误码是 `schema.logs_path_refused`，已注册数据源的日志则是 `schema.log_path_refused`；预览时是带有 `logs.path_refused` 的 403。

**托管（SaaS）拒绝。** 承载多个组织的部署不读取自己的任何日志文件。在保存、预览和读取时，所有路径检查都会首先拒绝，并给出“`<path>`: a server that holds many organizations reads no log file of its own”。这些文件属于服务器，而不属于任何一个组织，因此任何租户都不得读取。部署根据其多租户状态判断自己是否承载多个组织。

#### Kaggle 数据集 {: #kaggle-datasets }

Kaggle 是下载数据文件的平台。您添加的 Kaggle 数据集会注册为 `files` 数据源，查询方式与其他 `files` 数据源相同。

**添加数据集。** 打开 Sources → Subscriptions → Kaggle。表单分两步进行，因为 Kaggle 自己的数据集搜索需要令牌，所以要等您的令牌通过验证后才会出现选择器。

1. **令牌。** 输入 Kaggle API 令牌并点击 "Validate"。验证会以空请求体调用 `POST https://www.kaggle.com/api/v1/datasets/create/new`。`401` 表示令牌无效，其他任何响应都表示有效。Kaggle 在创建任何东西之前就会检查空请求体，所以不会保存任何内容。
2. **选择器。** 搜索框会在您输入时查询 `GET /api/v1/datasets/list`，每条结果显示数据集的标题和描述。选中一个，然后点击 "Add Dataset"。

"Add Dataset" 从 `GET /api/v1/datasets/download/{owner}/{ref}` 下载数据包，把其中的 CSV 和 Parquet 文件解压到 `<PROVISA_DATA_DIR>/kaggle/<owner>/<ref>/<file-stem>/<file-name>`，并创建**一个** `files` 数据源，其 `path` 就是该根目录。服务器从不保存令牌。

然后在常规的 Register Table 界面注册您需要的表。每个文件都列为一张独立的表，和其他 `files` 数据源一样。

**仅限 CSV 和 Parquet。** 包含 `.sqlite` 或 `.db` 文件的数据包会被拒绝，并给出说明原因的错误。只会暂存 CSV 和 Parquet 文件。

**刷新。** Kaggle 发布数据集新版本后，用数据源 ID 和有效令牌调用 GraphQL 变更 `refreshKaggleSource`。它会就地重新暂存文件并清除文件端点的缓存，让下一次查询获取任何结构变化。创建数据源时保存在 `federation_hints` 中的 `kaggle_owner` 和 `kaggle_ref` 指明要获取哪个数据集。

**没有专属的 YAML。** Kaggle 数据源只能通过数据源表单创建。导出为 YAML 时，它显示为 `type: files`，并在 `federation_hints` 中带有 `kaggle_owner` 和 `kaggle_ref`。要重新从 Kaggle 获取，需要使用界面中的刷新或 `refreshKaggleSource` 变更。在隔离环境中，把 YAML 的 `path` 指向您自己暂存的目录。

#### Wikipedia {: #wikipedia }

Wikipedia 会抓取你指定的页面。页面上的每个数据表，以及每个链接的 CSV、TSV、Excel 或 JSON 文件，都会成为该数据源的一张表。与 Kaggle 一样，它注册为 mapping 中带有 `crawl` 的 `files` 数据源。添加它不会注册任何表：由数据管理员通过常规的 Register Table 界面注册所需的表。

**设置字段。**

| 字段 | 默认值 | 含义 |
| --- | --- | --- |
| Pages to start from | 无（必填） | 每行一个：页面标题，或所选语言版本中某个页面的地址 |
| Language edition | `en` | 语言版本的代码，例如 `en`、`de` 或 `ja` |
| Link depth | `1` | 从起始页面向外读取多少层链接；`0` 只读取起始页面 |
| Page limit | `25` | 一次抓取最多读取的页面数 |
| Contact | 空 | 随每个请求发送，以便 Wikipedia 按其政策要求联系到你 |
| Follow "See also" links | 关 | 关闭时，文章中不包含该章节 |
| What this edition calls its "See also" section | 空 | 仅当上方选项关闭且 Provisa 无法为所选语言版本给出该章节名称时才会询问。填写页面上显示的章节标题，例如 `Voir aussi` |
| Directory for the crawl's files | 空 | 表和数据文件写入的位置。为空时：`<PROVISA_DATA_DIR>/crawl/<source id>` |

Provisa 知道这些语言版本的"See also"标题：`en`、`de`、`es`、`it`、`pt`、`nl`、`pl`、`sv`、`ja`、`zh`、`ru`。对于任何其他语言版本，在"See also"关闭时，表单会询问该版本如何称呼这一章节；填写页面上显示的标题（例如 `Voir aussi`）。未填写就保存的数据源会被拒绝（`wikipedia.see_also_heading_needed`）。

**跟随哪些链接。** 链接的取舍取决于页面自身标记所声明的类型，而不是其地址中的名称：这类名称在每个语言版本中各不相同，也会出现在普通标题里。

- 跟随：位于文章正文、列表和数据表中指向其他文章的链接。标记为 `a[rel='mw:WikiLink']`。
- 不跟随：尚未撰写的页面、页面自身、图书来源查询、文件页面、其他 wiki 和外部站点。
- 完全不读取（在收集链接和表之前移除）：导航框、信息框、注释和引用、分类、目录、图片和维护提示。
- 除非开启该选项否则不读取："See also"章节。

只有编辑者标记为数据表的表（`table.wikitable`）才会成为表，行数少于 2 的表不会提供。

**高级抓取设置。** 表单将这些设置折叠在"Crawl settings"下，并显示各自的默认值；字段留空即保留默认值。在 `files` 的 mapping 中，同样的名称放在 `crawl:` 下，不在此列表中的名称会被拒绝。

| 设置 | Wikipedia 默认值 | 含义 |
| --- | --- | --- |
| `start_urls` | 你指定的页面 | 抓取的起始页面 |
| `max_depth` | `1` | 链接深度 |
| `max_pages` | `25` | 页面上限 |
| `request_delay` | `1 seconds` | 请求之间的延迟 |
| `user_agent` | `Provisa/<version> (+https://provisa.dev) file-crawler`，并附加你的联系方式 | 抓取使用的自我标识名称 |
| `content_selector` | `#mw-content-text .mw-parser-output` | CSS 选择器：只在其内部读取链接和表 |
| `remove_selectors` | 上文所述部分的列表 | 用于排除部分内容的 CSS 选择器。指定后会替换整个列表，包括"See also"规则 |
| `link_selector` | `a[rel='mw:WikiLink']`，并带排除项 | 链接必须匹配才会被跟随的 CSS 选择器 |
| `link_exclude_patterns` | 空 | 正则表达式；地址中匹配其中之一的链接不会被跟随 |
| `follow_external_links` | `false` | 是否跟随指向其他站点的链接 |
| `allowed_domains` | 未设置 | 抓取可以访问的域 |
| `table_selector` | `table.wikitable` | 表必须匹配的 CSS 选择器 |
| `generate_tables_from_html` | 未设置 | HTML 表是否成为表 |
| `html_table_min_rows` | `2` | 表的最少行数 |
| `html_table_max_rows` | 未设置 | 表的最多行数 |
| `allowed_file_extensions` | `csv`、`tsv`、`xlsx`、`xls`、`json` | 会成为表的链接文件类型 |
| `html_cache_ttl` | `1 days` | 抓取结果保留多久 |
| `max_html_size` | 未设置 | 读取的最大页面，例如 `10MB` |
| `max_data_file_size` | 未设置 | 读取的最大数据文件，例如 `100MB` |

**表命名。** 爬取到的表命名为 `<page>__<name>`。名称取表的标题（caption）；没有标题时，取它上方最近的一个小节标题；两者都没有的表命名为 `table_1`、`table_2`，依此类推。两部分都转为小写，其他字符组成的每一段都换成 `_`。例如，页面 `List_of_tallest_buildings` 上 "Tallest buildings" 小节下的表会成为 `list_of_tallest_buildings__tallest_buildings`。链接的数据文件保留自己的名称。

**刷新。** 抓取结果会在缓存期内保留，默认为 `1 days`（`html_cache_ttl`）。只有在该时间过后才会重新获取页面。

### Observability & Other {: #observability-other }

`prometheus` 拥有一个 Trino 连接器（属性由该类型的映射 DSL 构建）。`google_sheets` 是一种已注册的数据源类型，没有 Trino 连接器，通过 API 缓存管道进行物化。

| Source Type | Connector Name | Mutations |
| ------------ | ----------------- | ----------- |
| `google_sheets` | — (materialized) | No |
| `prometheus` | prometheus | No | 一个指标即为一张表，一个样本即为一行（`timestamp`、`value`，每个标签一列）；在没有活动连接器的每个引擎上，Provisa 读取 HTTP API — Register Table 使用指标名称和标签，落地时对该表的范围使用 `query_range` |

### Enterprise SaaS Connectors {: #enterprise-saas-connectors }

Google Workspace 和 Microsoft 365 由各自的加载器读取；参见 [Google Workspace 和 Microsoft 365](#google-workspace-and-microsoft-365)。SharePoint、Salesforce、ServiceNow、Jira、云资源清单和 Splunk 通过以独立进程运行、使用 PostgreSQL 协议通信的驱动读取（`pgwire-sharepoint`、`pgwire-salesforce`、`pgwire-servicenow`、`pgwire-jira`、`pgwire-cloudops`、`pgwire-splunk`），所以它们都没有直连驱动。在 DuckDB、PostgreSQL 和 ClickHouse 引擎上，驱动的端点作为 PostgreSQL 服务器实时挂载：Register Table 从已挂载的目录中列出连接器的表，查询就地读取连接器，过滤和投影会下推给它。其他所有引擎都把数据行落地到物化存储中用于联邦。驱动包按操作系统和架构从固定版本的 release 中获取（`pgwire-<connector>-<version>-<os>-<arch>.tar.gz`；macOS arm64、Linux x86_64、Windows x86_64）。运营方也可以在 Admin → 设置 → 连接器服务器中，按连接器指定一个为本主机构建的包文件夹（`connectors.<connector>.bundle_dir`）；参见 [Admin](admin.md)。五个 Trino 连接器（Jira 没有）始终按不区分大小写的方式匹配名称，与各产品自身一致。

#### `sharepoint`

SharePoint 列表被枚举为 schema 并暴露为可查询的表。两种身份验证方式：`CLIENT_CREDENTIALS`（默认）和基于证书的 PFX 证书方式。`mapping` 中的密钥值在到达连接器之前会通过密钥引擎解析。

| Source field | Connector property | Notes |
| --- | --- | --- |
| `base_url` or `host` | `site-url` | SharePoint 站点 URL |
| `username` | `client-id` | Azure 应用客户端 ID |
| `password` | `client-secret` | Azure 应用客户端密钥 |
| `database` | `tenant-id` | Azure 租户 UUID |
| `mapping.auth_type` | `auth-type` | `CLIENT_CREDENTIALS`（默认）或 `CERTIFICATE` |
| `mapping.certificate_path` | `certificate-path` | 当 `auth_type: CERTIFICATE` 时的 PFX 路径 — 必须是绝对路径 |
| `mapping.certificate_password` | `certificate-password` | PFX 密码 — 该键必须存在，无密码的 PFX 使用空字符串 |

在非 Trino 引擎上，证书身份验证还带有两条额外规则，均在构建 Calcite pgwire 服务器的 `model.json` operand 时强制执行。`certificate_path` 必须是绝对路径：服务器以其程序包目录作为工作目录运行，因此相对路径会在运行时依赖缓存内部解析，导致找不到该 PFX。即使 PFX 没有密码，`certificate_password` 也必须存在于 `mapping` 中，此时其值为空字符串。Calcite 适配器会直接拒绝 null 密码，缺失该键会被视为配置错误，而不是被静默地当作空密码读取。缺失或相对路径的值会抛出命名该字段的 `MissingConnectorConfig`。

当连接器不暴露 `information_schema.columns` 时，通过 `registerTable` mutation 使用显式列定义（从 Microsoft Graph API 获取）注册该表。

```yaml
- id: hr-sharepoint
  type: sharepoint
  base_url: https://kenstott.sharepoint.com
  username: ${env:SP_CLIENT_ID}
  password: ${env:SP_CLIENT_SECRET}
  database: ${env:SP_TENANT_ID}
  mapping:
    auth_type: CLIENT_CREDENTIALS
```

证书身份验证，使用绝对路径和始终存在的密码：

```yaml
- id: hr-sharepoint
  type: sharepoint
  base_url: https://kenstott.sharepoint.com
  username: ${env:SP_CLIENT_ID}
  database: ${env:SP_TENANT_ID}
  mapping:
    auth_type: CERTIFICATE
    certificate_path: /etc/provisa/certs/sharepoint.pfx
    certificate_password: ${env:SP_CERT_PASSWORD}
```

#### `salesforce`

凭据可以查询的每个 sObject 都是数据管理员可以注册的表（`Account`、`Opportunity`、自定义 `*__c` 对象）；不会自动注册任何内容。列和类型来自 sObject 的 describe。过滤、投影、排序和限制以 SOQL 的形式下推到 Salesforce。

Salesforce 数据源需要指定组织的“我的域”登录 URL 和一套完整的凭据，由 `mapping.auth_type` 选择。登录 URL 是完整的 `https://…` URL（例如 `https://acme.my.salesforce.com`）；裸主机或任何其他方案都会被拒绝，并指出字段名称。使用数据源时，不完整的凭据会被拒绝，并指出缺少的值。每个密钥都可以是 `${secret:…}` 或 `${env:…}` 引用。以字面值输入的密钥会存入组织保管库，数据源保留其引用。

| Source field | Connector property | Notes |
| --- | --- | --- |
| `base_url` or `host` | `login-url` | 组织的“我的域”URL（设置，然后是“我的域”）。`login.salesforce.com` 不适用于客户端凭据流程 |
| `username` | `client-id` | 连接的应用程序的消费者密钥 |
| `password` | `client-secret` | 连接的应用程序的消费者密码 |
| `mapping.auth_type` | — | `CLIENT_CREDENTIALS`（默认）、`USERNAME_PASSWORD` 或 `ACCESS_TOKEN` |
| `mapping.sf_username`, `mapping.sf_password` | `username`, `password` | 仅 `USERNAME_PASSWORD`，与消费者密钥和消费者密码一起使用 |
| `mapping.security_token` | `security-token` | 仅 `USERNAME_PASSWORD`；可选 |
| `mapping.access_token`, `mapping.instance_url` | `access-token`, `instance-url` | 仅 `ACCESS_TOKEN`；不需要消费者密钥或消费者密码 |
| `mapping.api_version` | `api-version` | 可选，例如 `v61.0` |

对于 `CLIENT_CREDENTIALS`，连接的应用程序需要启用 *Enable Client Credentials Flow* 并设置 *Run As* 用户；每次读取和写入都以该用户的权限运行。自 Summer '23 起创建的组织默认禁用用户名密码流程。

**读取。** 在 Trino 上，数据源通过只读的 `salesforce` 目录读取。在其他任何引擎上，引擎挂载数据源的 pgwire 服务器并就地读取。

**写入。** 对已注册 sObject 的 `INSERT`、`UPDATE` 和 `DELETE` 是变更操作：与其他任何变更一样受治理、被审计，并按环境处理。在每个引擎上（包括 Trino），写入都在数据源的 pgwire 服务器上运行；在 Trino 上，该服务器只为写入而运行。每条语句都会发送到 Salesforce 并在执行时提交，因此无法回滚。服务器不会返回它所写入的行：带有 `RETURNING` 子句的语句会被拒绝，GraphQL 也不为这些表提供 mutation 字段；SQL 的 `INSERT`、`UPDATE`、`DELETE` 和 `COPY` 是写入路径。一次写入是针对一张表的单一普通语句：`INSERT … ON CONFLICT`、`UPDATE … FROM`、`DELETE … USING`、`MERGE` 和 `TRUNCATE` 均被拒绝，并指出形式。SharePoint 数据源以同样的方式写入。

**启动。** 在开始接受连接之前，数据源的服务器会读取每个 sObject 的列，对于拥有 1,200 个 sObject 的组织大约需要四分钟。这个代价只付一次：describe 结果保存在实例数据目录下该数据源自己的状态目录中。服务器在数据源注册或加载时启动。在 Trino 上，`salesforce` 目录保存自己的 describe 结果，在协调器的 `/data/trino/cache/salesforce-describe` 下每个数据源一个目录，因此当该路径是一个能比容器存活更久的卷时，这里的代价同样只付一次：compose 栈的 `trino_cache` 卷，或 Helm chart 的协调器缓存卷（`trino.coordinator.cache.persistence`）。在它开始接受连接之前，Register Table 会显示连接器正在启动，写入会收到同样的消息而不是等待。

```yaml
- id: sales-salesforce
  type: salesforce
  base_url: https://acme.my.salesforce.com
  username: ${env:SF_CONSUMER_KEY}
  password: ${env:SF_CONSUMER_SECRET}
  mapping:
    api_version: v61.0
```

用户名密码流程：

```yaml
- id: sales-salesforce
  type: salesforce
  base_url: https://acme.my.salesforce.com
  username: ${env:SF_CONSUMER_KEY}
  password: ${env:SF_CONSUMER_SECRET}
  mapping:
    auth_type: USERNAME_PASSWORD
    sf_username: ops@acme.com
    sf_password: ${env:SF_PASSWORD}
    security_token: ${env:SF_SECURITY_TOKEN}
```

#### `servicenow`

实例中的每张表都可以注册，不会自动注册任何表。繁忙的实例有成千上万张表，所以 Register Table 按主题分组。每个主题是一个 ServiceNow 包的显示名称；不属于任何包的表归入 "(no package)"。每张表显示为 `name — label`。选中一张表时才会从实例读取它的列，列出表时不会。

ServiceNow 数据源指定实例的完整 `https://…` URL 以及用户名和密码。URL 从 `base_url` 或 `host` 获取；裸主机或其他方案将被拒绝，并指出字段名称（`instanceUrl`）。缺少用户名或密码时将被拒绝，并指出字段名称。每个值都可以是 `${secret:…}` 或 `${env:…}` 引用。以字面值输入的密钥会存入组织保管库，数据源保留其引用。

| 源字段 | 适配器属性 | 说明 |
| --- | --- | --- |
| `base_url` 或 `host` | `instanceUrl` | 实例的完整 `https://…` URL（例如 `https://acme.service-now.com`）。裸主机或其他方案将被拒绝 |
| `username` | `username` | 基本身份验证用户名 |
| `password` | `password` | 基本身份验证密码 |

**读取。** 在 Trino 上，数据源通过只读的 `servicenow` 目录读取。在其他任何引擎上，引擎挂载数据源的 pgwire 服务器并就地读取。实例只接收所选列的请求（`sysparm_fields`）。过滤器仅以适配器已在真实实例上验证过的形式发送到实例（`sysparm_query`）；其他所有过滤器以及每个排序和限制，都应用于已读取的行。

引用字段显示为两列：`<field>` 包含被引用记录的 sys_id，`<field>__display` 包含显示值。空字段值为 NULL。适配器无法映射其类型的字段会产生错误，错误中指出表、字段和类型。

表搜索（自然语言）与每张表的名称、标签和主题匹配。一旦注册了一张表，其列就会加入搜索。

**服务器生命周期。** 服务器仅提供从中注册的表。注册或移除一张表会重启服务器并在引擎上重新配置数据源；在该重启期间到达的语句会失败。

**写入。** 对已注册表的 `INSERT`、`UPDATE` 和 `DELETE` 是变更操作：与其他任何变更一样受治理、被审计，并按环境处理。在每个引擎上（包括 Trino），写入都在数据源的 pgwire 服务器上运行。服务器会返回每次写入后实例持有的行；因此接受 `RETURNING` 子句，GraphQL 也为这些表提供变更字段。一次写入是针对一张表的单一语句：`INSERT … ON CONFLICT`、`UPDATE … FROM`、`DELETE … USING`、`MERGE` 和 `TRUNCATE` 均被拒绝，并指出形式。

**Import sets（导入集）。** 当一张表存在指向它的活动转换映射时，Register Table 会提供其 import sets，数据管理员可以将表绑定到其中一个（有多个映射的表会逐一命名）。绑定表的插入操作通过实例的 Import Set API 和该映射的转换进行；未绑定表的插入操作以及每次更新和删除都直接写入表中。转换拒绝的行将被拒绝，并指出该行；已写入的行保持不变。绑定在保存表时进行检查：它必须是该表的活动转换映射的 import set，且位于 ServiceNow 数据源上。

```yaml
- id: helpdesk-sn
  type: servicenow
  base_url: https://acme.service-now.com
  username: ${env:SN_USERNAME}
  password: ${env:SN_PASSWORD}
```

#### `jira`

Jira Cloud 站点通过其自有的 Calcite 适配器读取和写入。Jira 数据源的一张表是一个**表单**：一个项目和一种 issue 类型，以及其列所读取的字段。Register Table 列出该账户可创建 issue 的每个表单，按项目分组；选择一个表单会从 Jira 读取其字段，列出表单不会这样做。每个表单都有列 `key`（其主键）、`id`、`summary`、`status`、`created` 和 `updated`，之后是每个所选字段一列，按适配器的命名方式命名：字段名称的 snake case 形式（`Story Points` 即 `story_points`）。名称已是某列名称的字段，以其字段 id 命名（`customfield_10099`），因此每个字段都可被选择。用户字段保存账户 id；其显示名称是单独的字段（`assignee.displayName`，列 `assignee_name`）。由 Jira 自行写入的列为只读：`key`、`id`、`created`、`updated`、用户字段的显示名称，以及适配器不认识其形态的字段（适配器将其作为 JSON 文本提供）。注册此类列时，若其没有描述，会在描述中标注“Read only: Jira sets it”；设置该列的写入会被服务器拒绝，并指出该列。

表单的表在其 `arguments` 中指明其项目和 issue 类型（`project`、`issue_type`），每一列读取其 `path` 所指明的字段（字段 id 或字段名称），或与其同名的字段。从管理端注册的表会从 Jira 获得这两者；配置则显式声明它们。固定了其他内容或缺少其中任何一项的 Jira 表将被拒绝，并指出表名。

| 源字段 | 适配器属性 | 说明 |
| --- | --- | --- |
| `base_url` 或 `host` | `baseUrl` | 站点的完整 `https://…` 地址（例如 `https://acme.atlassian.net`）。裸主机或其他方案将被拒绝 |
| `username` | `email` | Atlassian 账户的电子邮件 |
| `password` | `apiToken` | 该账户的 API 令牌，在 id.atlassian.com 的 Security、API tokens 下创建 |

**链接。** 数据源的 `issue_links` 表保存其表单的 issue 之间的链接：`link_id`、`link_type`、`outward_key` 和 `inward_key`，每个链接一次。两个表单之间的关系通过它声明为联结表（junction），以 `link_type` 为判别列，因此 GraphQL 和 Cypher 按链接类型从 issue 走到被链接的 issue。

**读取。** 按键查找（`key =`、`key IN`）按键获取，因此未指明任何 issue 的键不会产生行。日期或数字比较会作为 JQL 发送到 Jira。其他所有过滤器以及每个排序，都应用于已读取的行：对文本、选项、状态或用户的相等比较不会发送，因为对于 SQL 返回零行的情况，JQL 会拒绝未指明任何对象的值。多值字段（标签、多选、组件、版本）是保存 JSON 数组的文本，写入方式相同。

在 DuckDB、PostgreSQL 和 ClickHouse 上，引擎挂载数据源的 pgwire 服务器并就地读取。在 Trino 上，数据源没有自己的目录，而是通过其服务器落地。

**服务器生命周期。** 服务器仅提供从中注册的表单，以及其表单列表、字段列表和链接。注册、更改或移除表单会重启服务器并在引擎上重新配置数据源。

**写入。** 对表单的 `INSERT`、`UPDATE` 和 `DELETE` 是变更操作，在每个引擎上都在数据源的 pgwire 服务器上写入。行以每批 50 行的方式插入；更新或删除逐个 issue 按键进行。设置 `status` 会执行到该状态的工作流转换，当 issue 的工作流没有可到达的状态时会被拒绝，并指出可到达的状态。带有子任务的 issue 不会被删除。服务器按键返回每个已写入的行，因此接受 `RETURNING`，GraphQL 也提供变更字段。在 `issue_links` 上，`INSERT` 创建链接，`DELETE` 移除链接；`UPDATE` 被拒绝。

```yaml
- id: support-jira
  type: jira
  base_url: https://acme.atlassian.net
  username: ${env:JIRA_EMAIL}
  password: ${env:JIRA_API_TOKEN}
tables:
- source_id: support-jira
  table: incident
  arguments: {project: KAN, issue_type: Incident}
  columns:
  - {name: key, data_type: varchar, is_primary_key: true}
  - {name: summary, data_type: varchar}
  - {name: status, data_type: varchar}
  - {name: priority, data_type: varchar}
  - {name: flagged, data_type: varchar, path: customfield_10021}
```

#### `cloudops`

云资源清单把 Azure、AWS 和 GCP 的资源呈现为同一组表：`compute_resources`, `storage_resources`, `kubernetes_clusters`, `database_resources`, `network_resources`, `iam_resources`, `container_registries` 和 `compute_security_groups`（将计算资源与其安全组关联）。每张表在三个云上使用同一组列，其 `cloud_provider` 列指明每一行来自哪个云。该数据源只读，其表与其他表一样由数据管理员注册。

一个数据源指定一个或多个云。每个云要么完整要么不填：只填了部分必填值的云会被拒绝，并指出缺少的值；没有指定任何云的数据源同样会被拒绝。数据源只读取它指定的云。所有值都放在 `mapping` 中；每个密钥都可以是 `${secret:…}` 或 `${env:…}` 引用。以字面值输入的密钥会存入组织保管库，数据源保留其引用。

| 云 | `mapping` 键 | 连接器属性 | 说明 |
| --- | --- | --- | --- |
| Azure | `azure_tenant_id` | `azure.tenant-id` | 必填 |
| Azure | `azure_client_id` | `azure.client-id` | 必填；应用注册的客户端 ID |
| Azure | `azure_client_secret` | `azure.client-secret` | 必填；密钥 |
| Azure | `azure_subscription_ids` | `azure.subscription-ids` | 必填; 以逗号分隔 |
| AWS | `aws_access_key_id` | `aws.access-key-id` | 必填 |
| AWS | `aws_secret_access_key` | `aws.secret-access-key` | 必填；密钥 |
| AWS | `aws_region` | `aws.region` | 必填，例如 `us-east-1` |
| AWS | `aws_account_ids` | `aws.account-ids` | 必填; 以逗号分隔 |
| AWS | `aws_role_arn` | `aws.role-arn` | 可选；为跨账户访问而承担的角色 |
| GCP | `gcp_credentials_path` | `gcp.credentials-path` | 必填；服务账号 JSON 密钥文件的绝对路径 |
| GCP | `gcp_project_ids` | `gcp.project-ids` | 必填; 以逗号分隔 |
| — | `cache_ttl_minutes` | `cache.ttl-minutes` | 可选；结果在再次查询各云之前被复用的时长（适配器默认值为 5） |

GCP 密钥文件由读取数据源的一方打开。在 Trino 上是 Trino 服务器，因此该路径必须存在于其上。在其他所有引擎上是 Provisa 主机上该数据源的 pgwire 服务器，其工作目录是它自己的状态目录，因此相对路径会被拒绝。

在 Trino 上，数据源通过 `cloudops` 目录读取。在其他任何引擎上，引擎挂载数据源的 pgwire 服务器并就地读取，与 SharePoint 数据源相同。

```yaml
- id: cloud-estate
  type: cloudops
  mapping:
    aws_access_key_id: ${env:CLOUDOPS_AWS_ACCESS_KEY_ID}
    aws_secret_access_key: ${env:CLOUDOPS_AWS_SECRET_ACCESS_KEY}
    aws_region: us-east-1
    aws_account_ids: "111111111111,222222222222"
    azure_tenant_id: ${env:CLOUDOPS_AZURE_TENANT_ID}
    azure_client_id: ${env:CLOUDOPS_AZURE_CLIENT_ID}
    azure_client_secret: ${env:CLOUDOPS_AZURE_CLIENT_SECRET}
    azure_subscription_ids: "sub-1,sub-2"
```

#### `splunk`

Splunk 的搜索结果可作为表查询（例如 `internal_server`）。连接器 URL 来自 `base_url`，否则构造为 `https://{host}:{port}`，默认端口为 `8089`。身份验证：当 `mapping.use_token` 为 `true`（默认值）时，`password` 作为 API 令牌传递；为 `false` 时，`username` 和 `password` 作为独立凭据传递。

| Source field | Connector property | Notes |
| --- | --- | --- |
| `base_url` / `host` + `port` | `url` | `base_url`，否则为 `https://host:port`（默认端口 8089） |
| `password` | `token` or `password` | 当 `use_token: true` 时为令牌 |
| `username` | `user` | 仅当 `use_token: false` 时 |
| `database` | `app` | 限定到某个 Splunk app |
| `mapping.datamodel_filter` | `datamodel-filter` | 过滤到某个数据模型 |
| `mapping.disable_ssl_validation` | `disable-ssl-validation` | 用于自签名证书 |

在 pgwire 副本路径上（除 Trino 外的所有引擎），同样这四项可选设置会成为 Calcite `model.json` 的操作数键 `app`、`token`/`username`+`password`、`datamodelFilter` 和 `disableSslValidation`。后两项采用 `SplunkSchemaFactory` 转换后的类型，即字符串和布尔值。

```yaml
- id: ops-splunk
  type: splunk
  host: splunk
  port: 8089
  password: ${env:SPLUNK_TOKEN}
  mapping:
    use_token: true
    disable_ssl_validation: true
```

#### Google Workspace 和 Microsoft 365 {: #google-workspace-and-microsoft-365 }

`google_workspace` 和 `microsoft_365` 读取数据源所指定账户的邮件、日历和任务，并将它们落地为副本。它们不是 Calcite 连接器：各自有自己的加载器，调用提供商的 API——一边是 Gmail、Google Calendar 和 Google Tasks，另一边是 Microsoft Graph。表单在 Enterprise 下将它们列为“Google Workspace (Gmail)”和“Microsoft 365 (Outlook, Exchange)”。

**表。** 两种类型产生相同的规范表：名称、列类型和顺序都一致。对二者做并集无需转换或重命名；某个提供商没有值的列为 NULL。这些表列在 `default` 模式下，每一行都以读取它的账户开头。数据源提供其所读资源对应的表：

| 资源 | 表 | 可由语句写入 |
| --- | --- | --- |
| `mail` | `messages`, `message_recipients`, `folders`, `message_folders`, `threads`, `attachments` | 否 |
| `calendar` | `calendars`, `events`, `event_attendees` | `events`, `event_attendees` |
| `tasks` | `task_lists`, `tasks` | `tasks` |

各列列于[规范邮件 schema](arch/canonical-mail-schema.md)。`events` 保存单次事件、以 RFC 5545 行表示重复规则的系列主事件，以及例外；它从不保存系列展开后的各次出现。

**注册。** 组织的管理员首先在 Admin → Email 下输入该组织在该平台上的客户端：客户端 ID 和密钥，Microsoft 365 还需要目录（租户）ID 或域名。添加数据源的人看不到也不用输入这些内容。数据源随后采用两种形态之一：

- **单个邮箱。** 数据源在 `accounts` 中指定一个地址。其所有者在表单上点击 **Connect** 并批准组织的客户端。由此得到的授权保存在组织的状态存储中，而不在数据源的设置里。在 Google Workspace 上，这种形态还需声明 `sign_in: google_account`。
- **组织的各个邮箱。** 数据源将 `mailboxes` 声明为 `everyone: true`、`group: <address or id>` 或 `list: [addresses]` 中恰好一项。它不持有凭据，也没有人去连接它。组织使用自己的访问权限读取，并且只有在管理员打开“Read the organization's mailboxes”之后才可以。在 Google 上，该访问权限是带域范围委派的服务账号密钥，外加用于目录调用的管理员地址。在 Microsoft 上，它是应用注册的客户端凭据授权。

采用第二种形态时，一张表保存所有邮箱的行。除非针对 `account` 列的行规则加以限制，否则可以读取该表的角色能读取每个邮箱。

```yaml
sources:
  - id: team-mail
    type: microsoft_365
    mapping:
      resources: [mail, calendar, tasks]
      mailboxes:
        group: support@acme.com
      mail_since: "2026-01-01"
      calendar_check_days: 30        # required when calendar is read
      calendar_send_updates: false
```

**设置。** 每个模块都会按名称拒绝它不读取的键。

| `mapping` 键 | 类型 | 含义 |
| --- | --- | --- |
| `resources` | 两者 | 数据源读取 `mail`、`calendar`、`tasks` 中的哪些；至少一个 |
| `accounts` | 两者 | 单个邮箱的地址（单邮箱形态） |
| `mailboxes` | 两者 | `everyone`、`group` 或 `list`（组织形态） |
| `sign_in` | `google_workspace` | `google_account`（单邮箱形态） |
| `mail_since` | 两者 | `YYYY-MM-DD`；更早收到的邮件不保存 |
| `mail_content` | `google_workspace` | `full`，或仅含邮件头和标签的 `headers`（Gmail 的 `gmail.metadata` 范围）。读取邮件时必填 |
| `mail_search` | `google_workspace` | 如在 Gmail 搜索框中键入的搜索 |
| `mail_labels` | `google_workspace` | 标签名称；只读取带有全部这些标签的邮件 |
| `mail_include_spam_trash` | `google_workspace` | 默认为 `false` |
| `calendar_send_updates` | 两者 | 写入时是否通知事件的参与者；默认关闭 |
| `calendar_check_days` | `microsoft_365` | 变更检查查看今天前后各多少天；不小于 1 的整数，读取日历时必填 |

Google 在 `gmail.metadata` 下拒绝搜索，因此将 `mail_content: headers` 与 `mail_search` 或 `mail_since` 一起使用会被拒绝。

**范围（scope）。** 登录时只请求已勾选资源所对应的范围：

| 资源 | Google Workspace | Microsoft 365（委派） |
| --- | --- | --- |
| `mail` | `gmail.readonly`，仅邮件头时为 `gmail.metadata` | `Mail.Read` |
| `calendar` | `calendar.calendarlist.readonly`, `calendar.events` | `Calendars.ReadWrite` |
| `tasks` | `tasks` | `Tasks.ReadWrite` |
| 每个数据源 | `userinfo.email` | `offline_access`, `User.Read` |

对于组织形态，Microsoft 需要应用程序权限 `Mail.Read` 和 `User.Read.All`，日历和任务还需要 `Calendars.ReadWrite` 和 `Tasks.ReadWrite.All`。

对于 Google，由超级管理员在管理控制台中授权服务账号的客户端 ID，位置是 安全性 → 访问权限和数据控制 → API 控制 → 管理全网域授权。输入组织的数据源所使用的范围，用逗号分隔：

| 用途 | 要授权的范围 |
| --- | --- |
| 邮件，`mail_content: full` | `https://www.googleapis.com/auth/gmail.readonly` |
| 邮件，`mail_content: headers` | `https://www.googleapis.com/auth/gmail.metadata` |
| 日历 | `https://www.googleapis.com/auth/calendar.calendarlist.readonly` 和 `https://www.googleapis.com/auth/calendar.events` |
| 任务 | `https://www.googleapis.com/auth/tasks` |
| `mailboxes: everyone` | `https://www.googleapis.com/auth/admin.directory.user.readonly` |
| `mailboxes: group` | `https://www.googleapis.com/auth/admin.directory.group.member.readonly` |
| 用同一服务账号读取某个用户 Google Drive（`gdrive_subject`）的文件数据源 | `https://www.googleapis.com/auth/drive.readonly` |

Google 对每个范围都做精确匹配。较宽的范围不涵盖较窄的范围：如果只授权了 `https://www.googleapis.com/auth/drive`，请求 `drive.readonly` 的数据源会被拒绝。新的授权最多可能需要 24 小时才能生效。

**刷新与新鲜度。** 这些数据源接受的探测类型是 `hash` 和 `none`，变更令牌由其加载器提供：

- **Gmail：** 每个邮箱当前 history id 的摘要，每个邮箱一次 `users.getProfile` 调用。
- **Microsoft 邮件：** 沿着保存的每个 delta 链接取一项。
- **Google 日历和任务：** 每个日历的标签和最后变更时间；每个任务列表的标签，以及每个任务的 id 和更新时间。
- **Microsoft 日历和任务：** 每个邮箱的变更行，范围是今天前后各 `calendar_check_days` 天。

无法完成的检查会请求读取；它绝不会报告“unchanged”。日历表和任务表在每次刷新时整体读取。Microsoft 365 或 Google Workspace 数据源的邮件副本就地保存：邮箱的每个部分在到达时写入，可立即查询。 通过 `mail_search` 缩小范围的 Google Workspace 数据源在每次刷新时都要重新整体读取，因为只有 Google 才能说明一次搜索匹配了什么。

**写入。** 对 `events`、`event_attendees` 和 `tasks` 的 `INSERT`、`UPDATE` 和 `DELETE` 通过两种类型共用的同一条写入路径发送给提供商。`UPDATE` 或 `DELETE` 通过 `provider`、`account` 和 `id` 指定其行；参与者通过 `event_id` 和 `address` 指定。系列中的某一次出现通过 `series_id` 和 `original_start_at` 指定。Google 给全天系列的某一次出现只有日期、没有时间，因此它通过 `series_id` 和 `original_start_date` 指定。Microsoft 给每一次出现都提供 `original_start_at`，全天的也一样，并会按名称拒绝 `original_start_date`。设置了表的可写集合之外的列的写入会按名称被拒绝。`calendar_send_updates` 开启时，Google 以 `sendUpdates=all` 写入；关闭时以 `sendUpdates=none` 写入。Microsoft Graph 无法静默地做出这样的变更，因此对会议参与者的变更会被拒绝，并指明该设置。

**排除项。** 邮件只读；没有任何语句会更改邮箱。`calendars`、`task_lists` 和所有邮件表都不接受写入。除非开启 `mail_include_spam_trash`，否则 Gmail 的 Spam 和 Trash 会被排除。Google 的 Tasks API 只保存任务的到期日期，没有提醒。

Google 的 `tasks` 表除了账户自己的任务，还包含从 Google Docs 或 Google Chat 分配给它的任务。`assignment_info` 说明已分配任务的来源。

#### QuickBooks Online {: #quickbooks }

QuickBooks Online 数据源读取一家公司的 Accounting API：它的客户、供应商、发票、账单、付款、科目、项目、员工、日记账分录、估价单，以及 API 查询终结点所提供的其余实体（共 30 个，从 `account` 到 `vendor_credit`）。Register Table 把它们列出，每个实体一张表，以蛇形命名（`JournalEntry` 是 `journal_entry`）。

**设置。** 在 developer.intuit.com 创建一个带有 Accounting 范围（`com.intuit.quickbooks.accounting`）的应用。数据源的表单要求：

| 表单字段 | 数据源字段 | 说明 |
| --- | --- | --- |
| Company ID (`realmId`) | `database` | 公司的编号。应用连接时 Intuit 会显示它，在公司的账户设置中也有。 |
| Sandbox or production | `mapping.environment` | `sandbox`（默认）读取 `sandbox-quickbooks.api.intuit.com`；`production` 读取 `quickbooks.api.intuit.com`。 |
| Client ID | `username` | 来自应用的 Keys and credentials 页面。 |
| Client secret | `password` | 来自同一页面。 |
| Refresh token | `mapping.refresh_token` | 让 Provisa 读取该公司的批准。使用带 Accounting 范围的 Intuit OAuth 2.0 Playground 获取。 |

其中任何一个都可以是 `${secret:…}` 或 `${env:…}` 引用。与每个其表被落地的数据源一样，数据源的 Cache TTL 是必需的。

**刷新令牌。** Intuit 对每次刷新都会应答下一次要发送的刷新令牌，被替换的那个会失效。表单上输入的令牌只在第一次读取时使用一次。此后，最新的一个保存在组织的状态存储中，位于公司的 `realmId` 之下，Microsoft 365 数据源的批准也保存在那里。一个数据源的刷新每次只运行一个，跨所有进程，并且替换令牌在使用访问令牌之前存储。一旦保存了一个令牌，输入的令牌就不会再被读取，因此在第一次读取之后输入的令牌不会取代已保存的那个。Intuit 拒绝的令牌（`invalid_grant`）会使读取失败并指明 Intuit 给出的原因，绝不会指明令牌本身。QuickBooks 拒绝访问令牌时会丢弃它，读取会用新的令牌再请求一次。

**列。** 实体的每个字段都是一列，以蛇形命名（`TotalAmt` 是 `total_amt`）。引用是两列，它的 id 和它的名称：`CustomerRef` 是 `customer_ref_value` 和 `customer_ref_name`。`MetaData` 是 `meta_create_time` 和 `meta_last_updated_time`。任何其他对象或列表是一个 JSON 列：地址（`bill_addr`）和交易的行项目（`line`），与通用 API 数据源保存嵌套值的方式相同。`id` 是主键。

**读取。** 表通过公司的查询终结点 `SELECT * FROM <Entity>` 读取，每次一页，使用 `STARTPOSITION` 和 `MAXRESULTS`。一页有 1,000 行（QuickBooks 应答的最大值），除非表的分页另有规定，一次读取最多取 100 页。在最后一页停止而仍有更多可读的读取会被截断，语句带有 `api.answer_cut` 警告。带有 `Active` 标志的实体（客户、供应商、科目、项目、员工和其他列表）读取时也包括它的非活动记录，除非语句指名了 `active`。

**下推什么。** 只读取一张 QuickBooks 表的语句，当 QuickBooks 能够接受其条件时，这些条件会在它的查询中发送：

| 字段 | 发送的运算符 |
| --- | --- |
| 数字、日期或时间（`MetaData`） | `=`、`<`、`>`、`<=`、`>=`、`IN` |
| 文本，以及引用的 id（`customer_ref_value`） | `=`、`IN` |
| QuickBooks 按模式匹配的名称（`display_name`、`name`、`company_name`……） | 还有 `LIKE`，`%` 是唯一的通配符 |
| 布尔值 | `=` |

只发送 QuickBooks 会过滤的字段，例如发票的 `balance`、`total_amt`、`txn_date`、`due_date`、`doc_number` 和 `customer_ref_value`。QuickBooks 没有 `OR`、`NOT` 或 `!=`。使用其中任何一个的条件，或针对任何其他字段的条件，由引擎应用于已读取的行。每个条件也会再次应用于这些行，因此下推的条件只缩小所获取的内容。当每个条件都已下推，且语句不分组、聚合、去重、排序或跳过行时，语句的 `LIMIT` 也会被发送。例如，`SELECT * FROM invoice WHERE balance > 0` 读取 `SELECT * FROM Invoice WHERE Balance > '0' STARTPOSITION 1 MAXRESULTS 1000`（QuickBooks 接受带引号的数字）。缩小后查询的答案以它自己的名称缓存，永远不会被当作整张表保存。

该数据源只读取；不向 QuickBooks 写入任何内容。

### API Sources {: #api-sources }

将任意 HTTP 端点注册为可查询的表。

| API Type | Discovery | Column Inference |
| --------- | ----------- | ----------------- |
| `openapi` | OpenAPI 规范解析 | 原始类型 → 原生类型，对象 → JSONB |
| `graphql_remote` | Schema introspection | 原始类型 → 原生类型，对象 → JSONB |
| `grpc_remote` | Server reflection | 原始类型 → 原生类型，对象 → JSONB |

API 响应会被获取、缓存在 PostgreSQL 中（TTL 可配置），并暴露为 GraphQL 类型。缓存的表与其他数据源一样参与联邦查询。

**JSONB 规则**：以 JSONB 存储的复杂列（对象、数组）不可过滤。子字段访问在 SQL 中使用 `->>` 提取。表之间的关系通过标量外键列声明。JSONB blob 列不能作为连接目标。当需要对嵌套字段进行过滤或连接时，使用 JSONB 提升（promotion）将其转换为原生标量列。

#### GitHub and GitLab {: #github-and-gitlab }

GitHub 和 GitLab 是由 `graphql_remote` 承载的品牌数据源：每个都以自己的名称出现在 Sources 表单中，并注册为记录其品牌的远程 GraphQL 数据源。表单只需要一个个人访问令牌，别无其他。端点（`https://api.github.com/graphql`、`https://gitlab.com/api/graphql`）和 schema 随 Provisa 一同提供，因此注册时不会对 schema 进行内省。令牌在添加数据源时检查。添加数据源不会注册任何表：schema 提供的每张表都在该数据源的命名空间（`gh`、`gl`）下可用，由数据管理员注册所需的表。令牌无权读取的字段在注册表时会被排除。

#### Shopify {: #shopify }

Shopify 是由 `graphql_remote` 承载的品牌数据源，基于商店的 Admin GraphQL API。表单要求商店名称（其管理地址中 `.myshopify.com` 之前的部分）、API 版本（默认填入 `2026-10`，即取得随附架构时最新的稳定版本）和 Admin API 访问令牌，令牌在 `X-Shopify-Access-Token` 请求头中发送。终结点是 `https://<store>.myshopify.com/admin/api/<version>/graphql.json`。添加数据源会检查令牌，不注册任何表；它的表在命名空间 `shopify` 下提供。Shopify 为每次查询定价，并拒绝超过 1,000 点的查询，因此表按注册时所选的列定价，超出时会带着 Shopify 给出的数字被拒绝；被限流的读取会按 Shopify 说它的桶所需的时间等待。参见[远程架构：Shopify](remote-schemas.md#shopify)。

#### Stripe {: #stripe }

Stripe 是由 `openapi` 承载的品牌数据源，其构建方式与基于 `graphql_remote` 的 GitHub 和 GitLab 相同。它在 Sources 表单中以 Stripe 之名出现，位于 Enterprise 下。它注册为一个 OpenAPI 数据源，其行在 `federation_hints` 中记录品牌，规范路径为 `brand:stripe`。

**覆盖范围。** Stripe REST API，通过 Stripe 发布的 OpenAPI 规范（`stripe/openapi`，`spec3.json`）。该规范随 Provisa 一同提供，已固定版本并经 gzip 压缩，注册时不会获取。随附的版本是 API 版本 `2026-09-30.endive`，含 425 个路径。每次调用都带有设为该版本的 `Stripe-Version`，因此无论账户默认使用哪个版本，每个响应都具有规范所描述的形状。Stripe 返回但规范中缺失的字段，从 `stripe.additions.json` 补入。

与任何 OpenAPI 数据源一样，每个 `GET` 操作是一张可提供的表，其他每个操作是一条可提供的命令。添加数据源不会注册其中任何一个：由数据管理员注册所需的部分。

**认证。** 表单只要求一样东西：访问令牌（`BRAND_AUTH`：`token`）。请使用 Stripe 的密钥或受限 API 密钥。令牌作为 bearer 令牌发送，并在添加数据源之前通过 `GET /v1/balance` 检查一次。令牌被拒绝时，注册失败并返回 `openapi.credential_rejected`；缺少令牌时返回 `openapi.credential_required`。

**刷新与新鲜度。** Stripe 表和所有 OpenAPI 表一样是副本。其缓存的响应保持时间为数据源的 `cache_ttl`；除非注册请求另行指定，否则该值设为 300 秒。适用 OpenAPI 的探测类型。预设可以指定刷新时用来只获取变更内容的参数。Stripe 品牌没有指定这样的参数，因此每次刷新都整体读取其表。

**排除项。** Stripe 已弃用的令牌与 Sources 支付集成未包含在随附的规范中。其列表见[规范构建数据源上的排除项](#exclusions-on-a-specification-built-source)。操作员自己的 `exclusions` 会追加到品牌的排除项之后。

#### 治理目录：OpenMetadata 和 DataHub {: #governance-catalogs }

OpenMetadata 和 DataHub 是由 `openapi` 承载的品牌数据源。每个都在 Sources 表单的 Enterprise 下以自己的名称出现。您实时读取目录，因此它的表、标签、所有者、域和术语表术语可以与 Provisa 中的任何其他数据连接。两个方向都不同步。当目录与您的 Provisa 模型不一致时，您通过查询发现它。

每位客户在自己的地址运行这些目录。表单要求把该地址作为 **Base URL**（没有结尾斜杠的 `http` 或 `https` 地址）以及令牌。在您添加数据源时以及每次刷新时，Provisa 都会从您正在运行的实例读取 OpenAPI 规范，因为它在不同版本之间会变化。Provisa 不随附任何一个。

| | OpenMetadata | DataHub |
|---|---|---|
| Base URL | 您打开 OpenMetadata 所用的地址，例如 `https://openmetadata.example.com`，不含 `/api` | 元数据服务（GMS）的地址，例如 `https://datahub.example.com/gms` |
| 调用的 API 位于 | `<base URL>/api` | 其规范所指名的服务器，位于 GMS 主机上。每个实体列表位于 `<base URL>/openapi/v3/entity/<entity>` |
| 规范读取自 | `<base URL>/swagger.json` | `<base URL>/openapi/v3/api-docs/10-openapi-v3` |
| 令牌 | 机器人的 JWT 令牌，来自 **Settings > Bots** | 个人访问令牌或服务账号的令牌，来自 **Settings > Access Tokens** |
| 令牌检查方式 | `GET /v1/users/loggedInUser` | `GET /openapi/v3/entity/corpuser?count=1` |

令牌作为承载令牌发送，并在添加数据源之前检查一次。被拒绝的令牌会使注册以 `openapi.credential_rejected` 失败。缺少令牌或 base URL 会在任何调用之前失败，并指明该字段。

**您注册什么。** 添加数据源不注册任何表。规范提供的每个列表都是您可以注册的表：

- OpenMetadata：`/v1/tables`（每张表连同它的列及其标签、所有者、域和认证）、`/v1/glossaryTerms`、`/v1/domains`、`/v1/dataProducts`、`/v1/classifications`、`/v1/tags`、`/v1/users`、`/v1/teams`、`/v1/dataQuality/testCases` 以及测试用例结果。
- DataHub：每个实体一个列表，其中有 `dataset`、`glossaryterm`、`domain`、`dataproduct`、`tag`、`corpuser` 和 `corpgroup`。每行携带您在表的 `aspects` 参数中要求的方面，例如 `schemaMetadata`、`globalTags`、`ownership`、`glossaryTerms` 和 `domains`。

OpenMetadata 只返回您在它的 `fields` 参数中要求的字段。把它设为表的固定参数，例如 `columns,tags,owners,domains,certification`。

**分页。** 两个目录都一次应答列表的一页，并附带下一页的游标。OpenMetadata 应答 `{data, paging: {after}, errors, warnings}`，DataHub 应答 `{scrollId, entities}`。您注册表时 Provisa 提议的分页从 `data` 或 `entities` 读取行，并沿着 `paging.after` 或 `scrollId` 前进，直到某一页返回时没有它。游标可以是指向应答的点分路径，因此形状相同的普通 OpenAPI 数据源以同样的方式分页。

**发现分歧。** 目录的表可以与保存您的 Provisa 模型的 `meta` 表连接。把一张 OpenMetadata 表注册为 `catalog.list_tables` 后，这个查询会列出目录归类为个人数据而 Provisa 没有脱敏的列：

```sql
SELECT r.table_name, c.column_name
FROM meta.registered_tables r
JOIN meta.table_columns c ON c.table_id = r.id
JOIN catalog.list_tables t ON t.name = r.table_name
WHERE t.columns @> jsonb_build_array(
    jsonb_build_object('name', c.column_name, 'tags', '[{"tagFQN": "PII.Sensitive"}]'::jsonb)
  )
  AND NOT c.masks @> '[{"mask": {}}]'::jsonb;
```

同样的模式可以找到目录与您的域之间不同的所有者，以及在一处认证而在另一处缺失的表。

在为另一个目录提供品牌数据源之前，您可以用它自己的 base URL 和规范 URL，把它作为普通 OpenAPI 数据源添加。

#### Looker {: #looker }

Looker 是由 `openapi` 承载的品牌数据源。它在 Sources 表单中显示为 Looker，位于 Enterprise 下。你读取的是 Looker 所掌握的关于你的数据的信息：它的 LookML 模型和 explore（及其字段和连接），以及它的 look 和仪表板。

| 设置 | 值 |
|---|---|
| 基础 URL | 你的 Looker 实例的地址，例如 `https://example.cloud.looker.com`，末尾不带斜杠 |
| API 调用地址 | `<base URL>/api/4.0` |
| 凭据 | 一对 API 密钥：某个 Looker 用户的客户端 id 和客户端密钥 |
| 凭据检查方式 | `GET /api/4.0/user` |

Provisa 在 `<base URL>/api/4.0/login` 用这对密钥换取访问令牌，并在每次调用时发送该令牌。规范是 Looker 为 API 4.0 发布的规范。它随 Provisa 一起提供，添加数据源时不会去获取。

添加数据源不会注册任何表。与任何 OpenAPI 数据源一样，每个 `GET` 操作都是一张可供注册的表，其他每个操作都是一条可供注册的命令，你注册需要的那些。

Looker 返回的是这对密钥所属用户可以看到的内容。要读取 explore 字段背后的 SQL，请为该用户分配一个在该模型上具有 `see_lookml` 权限的角色。

#### Power BI {: #power-bi }

`powerbi` 数据源读取 Power BI 所掌握的关于你的数据的信息：它的工作区，它的语义模型（及其表、列、度量值和关系），它的报表和仪表板，以及它的活动日志。它在 Sources 表单中显示为 Power BI，位于 API 下。它是内置的[代码数据源](code-sources.md)。Provisa 在你保存数据源时编写其代码，代码归 Provisa 所有。

| 设置 | 值 |
|---|---|
| `path` | Power BI REST API 根地址，`https://api.powerbi.com/v1.0/myorg` |
| `fabric_url` | Fabric REST API 根地址，`https://api.fabric.microsoft.com/v1` |
| `auth` | 服务主体：`type: oauth2_client_credentials`、`token_url`（`https://login.microsoftonline.com/<tenant>/oauth2/v2.0/token`）、`client_id` 和 `client_secret` |
| `workspaces` | 要读取的工作区的 id |
| `activity_days` | 读取多少天的活动日志，1 到 28 |

客户端密钥必须是 `${secret:NAME}` 引用。以值形式给出密钥的数据源在保存时会被拒绝，并且密钥绝不会写入数据源的代码。没有工作区，或 `activity_days` 不在 1 到 28 之间的数据源会被按名称拒绝。Power BI 保留 28 天的活动。

**它调用什么。** 服务主体使用客户端凭据授权登录两次，一次用于 Power BI REST API，一次用于 Fabric REST API。然后数据源调用：

- 管理扫描器，每次调用最多 100 个工作区：`POST admin/workspaces/getInfo`，然后调用 `scanStatus` 直到扫描成功，再调用 `scanResult`。这会读取工作区、其语义模型（含表、列、度量值（其 DAX）和源表达式）、其报表和仪表板；
- 通过 Fabric 的 `getDefinition?format=TMSL` 读取每个语义模型的 TMSL 定义。这会读取它的关系，以及每列的描述和源列；
- 活动日志，`GET admin/activityevents`，在最近 `activity_days` 天内按 UTC 日逐日读取。

失败的调用，或检查 60 次后仍未完成的扫描，会被拒绝，并附上地址和 Power BI 的回答。对 API 的一次读取在五分钟内回答每张表的读取。

**它的表。** 每张表在被读取时从 API 落地。

| 表 | 键 | 保存 |
|---|---|---|
| `workspaces` | `id` | 每个工作区，及其类型、状态、描述和容量 |
| `semantic_models` | `id` | 每个语义模型，及其工作区、配置者、存储模式和创建时间 |
| `model_tables` | `semantic_model_id`、`name` | 每张模型表，及其源表达式和其背后的数据库表（`backing_server`、`backing_database`、`backing_schema`、`backing_table`），或在没有时由 `unresolved` 说明原因 |
| `model_columns` | `semantic_model_id`、`table_name`、`name` | 每一列，及其数据类型、描述和源列 |
| `measures` | `semantic_model_id`、`table_name`、`name` | 每个度量值，其 DAX 在 `expression` 中 |
| `relationships` | `semantic_model_id`、`name` | 每个关系，及其两端、基数、交叉筛选以及是否处于活动状态 |
| `reports` | `id` | 每个报表，及其工作区、语义模型、类型，以及最后一次修改的时间和修改者 |
| `dashboards` | `id` | 每个仪表板，及其工作区和是否只读 |
| `activity_events` | `id` | 活动日志的每个事件：时间、操作、Power BI 用户（`user_id`）、项目以及是否成功 |

每张带有 `workspace_id` 的表都与 `workspaces` 关联，每张带有 `semantic_model_id` 的表都与 `semantic_models` 关联；数据源自己声明这些关系。描述列被标记为散文。

Provisa 在模型表的 Power Query M 表达式中查找其背后的表。它查找指明服务器和数据库的 `Sql.Database`、`PostgreSQL.Database`、`MySQL.Database` 或 `Oracle.Database` 调用，以及指明模式和项目的导航步骤。引用模型共享表达式的步骤会透过该表达式读取。原生查询、文件、Web 调用或其他任何内容都会使该表保持未解析，原因写在 `unresolved` 中。

**发现。** `POST /admin/discover/bi/{source_id}` 读取数据源的语义模型，并保留它们提出的建议，每条建议都等待人工接受或拒绝：

- 每张模型表建议其背后的数据库表，位于能访问该数据库的已注册数据源上。在该表注册之前，接受会被拒绝；
- 每个两端都是已注册表的关系建议在它们之间建立关系，与其他候选关系一起列出；
- 每个度量值建议一个指标。对一列做单个 `SUM`、`AVERAGE`、`MIN`、`MAX`、`COUNT`、`COUNTA` 或 `DISTINCTCOUNT`，或对一张表做 `COUNTROWS` 的度量值，会被翻译为针对其背后已注册表的 SQL 聚合。接受它会保存该指标，并保留 DAX 作为其定义。其他度量值会连同其 DAX 和未被翻译的原因一起保留，且不能被接受；
- 每条描述建议一个术语表条目，作为草稿。

`GET /admin/discover/bi/proposals` 列出背后表和指标的建议及其决定。`POST /admin/discover/bi/proposals/{id}/accept` 和 `.../reject` 对其中一条作出决定。再次读取数据源会更新仍在等待的建议，已决定的建议保持其决定。

#### 规范构建数据源上的排除项 {: #exclusions-on-a-specification-built-source }

已发布的 OpenAPI 规范描述了远程 API 接受的一切，包括其供应商已弃用的内容，以及部署绝不能发送的内容。OpenAPI 数据源可以带有排除项：规范中存在但该数据源不提供的内容。

| 被排除项 | 指定方式 | 效果 |
|---|---|---|
| 一个操作 | `method` 和 `path` | 不会列出供注册为表或命令 |
| 一个请求参数 | `name`，针对一个操作（`method` 和 `path`），或两者都省略时针对每个包含它的操作 | 不属于该操作的参数，不显示，从不发送 |

排除项设置在数据源 `mapping` 的 `exclusions` 下：

```yaml
sources:
  - id: shop-api
    type: openapi
    path: https://shop.example.com/openapi.json
    mapping:
      exclusions:
        operations:
          - {method: POST, path: /v1/tokens}
        arguments:
          - {name: source, method: POST, path: /v1/customers}
          - {name: legacy_token}          # on every operation that has it
```

它们在加载规范时应用，因此注册列表、生成的命令和发出的请求所看到的规范中，被排除的内容并不存在。请求体属性以及查询、请求头或 cookie 参数可以被排除；路径参数不能，因为它是操作地址的一部分。

如果排除项指定了规范中不存在的操作或参数，该数据源的规范加载会失败，并列出每个过期条目，因此与较新规范不再匹配的列表会被发现。

品牌数据源在其策划中自带排除项，操作员的排除项会追加到其上。Stripe 数据源排除了 Stripe 已弃用的令牌和来源（source）支付集成：创建 charge、Tokens 和 Sources API、凭令牌向客户添加银行卡或银行账户，以及客户和发票支付写入操作中的 `source`、`card`、`bank_account` 和 `default_card` 参数。收款通过 Payment Intents、Payment Methods 和 Setup Intents 完成，数据源提供这些接口。读取和删除账户已有的支付来源仍然可用。

### dbt {: #dbt }

dbt 数据源让您的 dbt 项目留在原处，并由 dbt 继续构建。Provisa 读取项目的 `manifest.json` 以获取定义，绝不复制任何行或项目本身。

| 清单来自 | 在数据源上设置 |
| --- | --- |
| URL 或制品位置 | `location` |
| 上传 | `content` |
| dbt Cloud 的 API | `host`、`account_id`、`job_id` 和 API 令牌，令牌的保存方式与任何数据源的凭据相同 |

每个模型都作为表提供，添加数据源不会注册任何内容。数据管家注册模型时，会通过与清单的适配器和模型的数据库相匹配的仓库数据源读取它。清单不包含凭据，也不读取 dbt 的 profiles 文件，因此如果没有匹配的已注册数据源，设置表单会提供创建一个的选项。模型的血缘来自其编译后的 SQL。

**命令。** 每个模型、测试、快照和 seed 都作为变更命令提供，`build`、`source freshness` 以及通过 `run-operation` 调用的项目及其已安装包的每个宏也是如此。只有调用、触发器或调度运行命令时，命令才会运行。它在 dbt 已经运行的地方运行：

| 目标 | 运行方式 | 在数据源上设置 |
| --- | --- | --- |
| dbt Cloud | 通过作业 API 运行作业，命令作为其唯一步骤 | `spec: cloud` |
| 脚本 | 在 Provisa 可访问的命令行上运行 `dbt` | `command_line` |
| 由运维方运行的连接器 | 调用[代码数据源](code-sources.md)的 `@command`，dbt 调用作为调用方无法更改的固定参数 | `connector_source`、`connector_command`、`connector_invocation_argument`（默认 `invocation`） |

**新鲜度。** dbt 的 `run_results.json` 说明每个模型最后一次构建的时间。可将其作为 `run_results` 提供，将 `run_results_location` 指向其发布位置，或让 dbt Cloud 数据源从作业最近一次成功运行中读取。刷新数据源时会重新读取，上传也可以只带来运行结果而不带新清单。要使用它，请将模型的表设置为 `probe` 或 `ttl_probe` 变更信号，并设置 `probe_type: hash`。一旦 dbt 再次构建该模型，该表即为过期。最近一次运行失败或被跳过的模型，其新鲜度未知，绝不会被视为新鲜。

**新清单**会更新提供的命令、血缘以及已注册模型的描述。数据管家更改过的描述会逐字段保持数据管家留下的样子。

### GovData {: #govdata }

美国政府开放数据。访问权限按主题分组进行划分。

为数据源指定一个或多个主题，每个主题会带来下面列出的适配器 schema。一个 schema 可以属于多个主题（`census`）。`ref` 和 `geo` schema 是链接 schema：每个主题的表都通过它们联接的参考数据和地理数据，因此无论指定了哪些主题，每个数据源都会提供它们。该列表在服务器上只声明一次，并由测试保证与固定版本适配器程序包所提供的 schema 一致。

| Subject | Schemas Exposed |
| --------- | ----------------- |
| `COMMERCE` | `sec`, `patents`, `cftc` |
| `ECONOMY` | `econ`, `econ_reference`, `ag`, `banking`, `fiscal`, `housing`, `transport` |
| `EDUCATION` | `census`, `edu`, `research` |
| `HEALTH` | `health` |
| `CYBER` | `cyber_threat`, `cyber_vuln` |
| `PUBLIC_SAFETY` | `crime`, `disasters` |
| `ENVIRONMENT` | `lands`, `environment` |
| `WEATHER` | `weather` |
| `ENERGY` | `energy` |
| `GOVERNMENT` | `fedregister`, `fec`, `officials`, `law` |
| `DEMOGRAPHICS` | `census` |
| 每个数据源 | `ref`, `geo` |

`ALL` 是订阅中表示所有主题的简写；它不是 Sources 表单上的选项。

```yaml
sources:

  - id: federal-commerce
    type: govdata
    subject: COMMERCE
    domain_id: federal-analytics
    description: U.S. commerce and securities data
```

| Field | Required | Default | Description |
| ------- | ---------- | --------- | ------------- |
| `id` | Yes | — | 唯一标识符 |
| `subject` | Yes | — | 以上主题值之一 |
| `domain_id` | Yes | — | 该数据源所属的域 |
| `description` | No | `""` | 人类可读的描述 |

在管理端创建的 AskAmerica 数据源只需要一个凭据，即 API 密钥。Provisa 向 AskAmerica 的 API 出示该密钥，并获得用于读取数据的短期只读存储凭据；如果密钥未知或已被撤销，会在那里按名称被拒绝。

随后该数据源就是一个 Postgres 线协议数据源，与 SharePoint、Salesforce 和云资源清单数据源相同：Provisa 为其启动随附的 `pgwire-govdata` 服务器，并将密钥和这些凭据放入服务器的环境中，每个引擎访问该服务器的方式与访问同类服务器相同。DuckDB、Postgres 和 ClickHouse 挂载它并就地读取其表，因此 AskAmerica 的表可以与其他数据源的表联接、位于视图之下，并像其他表一样交付。Trino 没有针对它的连接器，而是读取通过该服务器落地的副本：即保存在物化存储中的表副本，其新鲜度取决于最近一次刷新（遵循表的缓存和复制设置），而不是在查询时读取。表从其指定的适配器 schema（`sec`、`econ` 等）中读取。

服务器在接受连接之前会从对象存储挂载其 schema，首次启动需要数分钟。它在数据源保存时启动；在就绪之前，Register Table 表单会报告该数据源仍在启动。

### 数据源的密码存放在哪里 {: #where-a-sources-password-lives }

一个数据源的密码永远不会与其连接设置的其余部分存放在一起。控制平面
`sources` 表的行携带一个 `password_ref` 列，其中存放的是为密码输入的内容：
值本身，或者诸如 `${env:PG_PASSWORD}`、`${secret:SNOWFLAKE_KEY}` 之类的引用。它会在数据源被拨号访问的那一刻，
在发起请求所属的组织内部被解析。

不含 `${…}` 的值按原样使用。`${env:VAR}` 读取部署环境的进程环境变量，不需要任何绑定。`${secret:NAME}`
命名某个组织拥有的密钥，因此它只在该组织自身的操作中解析：管理内省接口
以及各个界面所能触达的查询终端都建立了这种绑定。

无论数据源是如何注册的，该字段保存的都是你输入的内容：

- **来自配置文件。** 该文件即为记录本身：Provisa 会将值或引用原样复制到
  `password_ref` 中。
- **来自 Sources 表单。** 在密码字段中输入的内容会被原样存储，无论是值还是引用。
  Provisa 不会为此向组织保管库写入任何内容，也不会自行编造密钥名称。若要让凭据不出现在控制平面行中，
  请自行创建密钥（参见 [Secrets](secrets.md)），并在该字段中输入 `${secret:NAME}`。

以值的形式输入的内容会按输入原样存储在控制平面数据库中。重新输入密码会替换该字段的文本。
删除数据源会移除其行，但不会动保管库中的任何内容：你创建的密钥归你所有。

`password_ref` 不会在环境之间迁移。分支环境或复制出的环境
会提供自己的连接值，而引用所指向的保管库属于提供该引用的那个
环境。

### 数据画像器 {: #data-profiler }

数据剖析器（data profiler）是一种只保存名称、调度计划和运行默认值的数据源，别无其他。它从不进行内省。其他数据源的表被添加到它之下，每次运行都会对这些表进行度量，并将结果行写入组织的控制平面，在那里像读取其他数据源的表一样读取。创建剖析器并向其添加表的方法参见[测试数据](test-data.md)。

### Data Quality Checkers {: #data-quality-checkers }

数据质量检查器只是另一种数据源类型。它的扫描输出就是数据：每个检查结果都是一次观测，所以它经由普通的数据源路径落地，并获得其他数据源都有的一切，从节奏、新鲜度、事件和血缘，到治理、RLS、表格视图和导出。

支持两种检查器，在两者之间做选择，许可证和功能同样重要。

| Source Type | Contract Dialect | Extra | Licence | Hosted cloud plane |
| ------------ | ----------------- | ------- | --------- | -------------------- |
| `soda` | Soda contract YAML | `pip install .[soda]`（`soda-postgres`） | Elastic License 2.0 | 拒绝 — 见下文 |
| `great_expectations` | Expectation suite JSON | `pip install .[gx]`（`great-expectations[postgresql]`） | Apache 2.0 | 允许 |

Elastic License 2.0 禁止把软件作为托管或受管服务提供给第三方，而代表租户在 SaaS 平面内运行 Soda 正是这种情况。`config/capabilities.yaml` 在 `soda` 选项上把这一点记为 `cloud_eligible: false`，托管平面会读取这个标志。需要 Soda 的托管部署指向运营方自己运行的 Soda 端点。

Provisa 不内置也不链接任何东西。扫描在一个子解释器（`python -m provisa.dq.worker`）中运行，这是唯一导入 `soda_core` 或 `great_expectations` 的地方。因此源码可用的检查器永远不会进入服务器进程；检查器崩溃时，只会带走一个子进程，事件循环不受影响。

**数据源指向 Provisa 自己的 pgwire 端点。** 正因如此，一个 postgres 驱动就能检查背后是 Snowflake 或 Iceberg 的表：检查器扫描的是联邦视图，从不扫描底层系统。策略作用于这个连接，所以扫描身份要显式声明。如果它是继承来的，一组被过滤的行可能会让检查悄悄通过，而没人察觉。

```yaml
sources:

  - id: dq
    type: soda
    domain_id: sales-analytics
    description: Soda contract scans over the governed estate
    mapping:
      host: localhost
      port: 5439          # Provisa's pgwire endpoint
      database: provisa
      user: dq_scanner    # the scan identity, declared explicitly
      password: ${env:PROVISA_DQ_PASSWORD}
```

**每个契约一张结果表，契约就是全部注册内容。** 这张表带有 `dq_contract`，即契约原文，此外不带任何关于其结构的信息。列、水位线和提升都由它推导而来。

```yaml
tables:

  - source_id: dq
    schema_name: quality
    table_name: orders_scan
    domain_id: sales-analytics
    change_signal: ttl_probe
    cache_ttl: 3600
    columns:
      - name: scan_id          # declared only to carry visible_to; replaced at parse
        visible_to: [analyst, admin]
    dq_contract: |
      dataset: provisa/sales/orders
      columns:
        - name: customer_id
          checks:
            - missing:
                threshold:
                  metric: percent
                  must_be_less_than: 1
      checks:
        - row_count:
            must_be_greater_than: 0
```

注册会从这段文本中推导出四样东西：

- **血缘。** 契约已经指明了目标数据集，所以注册会像 `extract_inputs` 解析 SQL 那样解析它，并解析到受治理的表。只有一份定义，没有可能偏离的第二份副本。指向未受治理数据集的契约会在注册时明确报错，因此永远不会落地没人要的行。
- **列。** 结果信封属于检查器：16 个内置列，从 `scan_id` 到 `diagnostics`。已声明的列只读取其 `visible_to`，所有列上的值必须一致，之后这些列会被替换。
- **水位线。** `scan_time` 成为水位线，这使落地成为追加。扫描历史不断累积，无需历史子系统。
- **提升。** `freshness_max_timestamp` 和 `dataset_rows_tested` 从 `diagnostics` jsonb 中提升为有类型的列。您可以像对待其他 jsonb 列一样添加更多。

时间安排不需要新字段。`change_signal` 加上 `cache_ttl` 决定轮询频率，`mv_debounce_quiet` 和 `mv_debounce_max_delay` 把上游的一阵变更合并为一次扫描，日历粒度让它周期性运行，`expected_events` 则把扫描推迟到其输入在整个窗口内都已新鲜为止。轮询循环就是扫描调度器。

`outcome` 取 `pass`、`fail`、`warn`、`error` 或 `skipped` 之一。它们本身都不强制执行任何东西。如果需要强制执行，请另行声明：一个 preflight，或一个基于已落地结果的 MV。已落地的观测不必是确定性的，所以这里可以放那些永远无法作为 preflight 关卡的检查，例如异常分数、滑动窗口内的变化，或相对于当前时刻的新鲜度。

物化视图可以用 **检查失败时暂停** 来强制执行其输入上的检查，该选项位于其编辑页的预检旁边。启用后，只要扫描视图某个最近物理输入的任何检查表最近一次运行失败，刷新就会中止，视图保留上一份副本。输入上的每个检查表都计入，无论它被分配给哪个数据产品。中止信息会列出每个失败的检查表及其扫描的输入，并像任何预检中止一样向下游传播。该选项是调用 `provisa_services.dq` 的普通预检代码；**显示代码** 会展示它，你可以把它复制到视图自己的预检中加以修改。如果视图也有自己的预检，只有两者都通过时刷新才会落地。

契约在界面中编写，位于表编辑页面的数据质量面板里，那里的原始契约文本始终是唯一依据。试运行会针对实时表执行契约并显示结果，但不落地。用它来发现数据集名称解析到了意外位置的契约，否则这种契约只会落地全部通过的行。

---

## 自定义连接器 {: #custom-connectors }

运营方可以在 `config/custom_connectors.yaml` 中为新的数据源类型声明一个连接器，让原生联邦引擎（Postgres、DuckDB 和 ClickHouse）能够访问它。无需编写代码。

这让无需集群即可运行的原生引擎，获得与 Trino 引擎在其自身层面相同的基于配置的可扩展性。在 Trino 那里，一个通用 JDBC 连接器按数据源类型参数化，每种类型有一个目录 `.properties` 主体，Provisa 还提供自己的 Trino 连接器插件（Splunk、SharePoint、Calcite）。

该文件出厂为空。内置连接器覆盖无需额外设置即可使用的数据源，此文件中的一切都由运营方编写。如需使用其他路径（例如在测试中），请设置 `PROVISA_CUSTOM_CONNECTORS`。

### 描述符类型 {: #descriptor-kinds }

| Engine | Kind | Mechanism | What the descriptor supplies |
| --- | --- | --- | --- |
| `postgres` | `pg_fdw` | SQL/MED（ISO 标准） | `extension`、`server_options`、`user_mapping`、`supports_import`、`table_options`、`remote_schema` |
| `duckdb` | `duckdb_attach` | INSTALL/LOAD + ATTACH | `extension`、`probe_symbol`、`attach_template`、`remote_schema` |
| `duckdb` | `duckdb_scan` | INSTALL/LOAD + 扫描视图 | `extension`、`probe_symbol`、`scan_template` |
| `clickhouse` | `clickhouse_database` | `CREATE DATABASE ENGINE=…`（自动暴露每张远程表） | `ch_engine`、`engine_template` |
| `clickhouse` | `clickhouse_table` | 每表一次 `CREATE TABLE ENGINE=…`（列来自注册表） | `ch_engine`、`engine_template`（可携带 `{table}`） |
| `clickhouse` | `clickhouse_scan` | `CREATE TABLE ENGINE=…`，由 ClickHouse 推断 schema | `ch_engine`、`engine_template` |

**Postgres 是通用的。** SQL/MED 是一项 ISO 标准，因此每个符合标准的 FDW 都共享相同的 DDL 形式：`CREATE SERVER … FOREIGN DATA WRAPPER <fdw> OPTIONS(…)`，可选的 `CREATE USER MAPPING`，随后要么是 `IMPORT FOREIGN SCHEMA`（当 `supports_import: true` 时），要么是对每张表执行显式的 `CREATE FOREIGN TABLE`（当为 `false` 时）。一个 `pg_fdw` descriptor 只提供各 FDW 之间的差异部分：扩展名称、server option 键、user-mapping 键、import 标志、table option。因此任何符合标准的 FDW 都可以仅凭配置驱动。

**DuckDB 支持两种机制。** 通过 ATTACH 暴露目录的扩展使用 `duckdb_attach`；暴露一个只读 table-function 的扩展使用 `duckdb_scan`。不符合任一模式的扩展不受支持。

**ClickHouse 支持三种机制**，各对应一种集成引擎（integration-engine）形态：自动暴露每张远程表的关系型 DATABASE 引擎（`clickhouse_database`，例如 Redis/MySQL）、列由注册表提供的按表引擎（`clickhouse_table`，例如 JDBC/ODBC 桥接；`engine_template` 可携带一个由运行时绑定的 `{table}` 占位符），以及由 ClickHouse 推断 schema 的文件/湖/URL 引擎（`clickhouse_scan`，例如 HDFS/URL）。SQLite（DATABASE 引擎、文件、无服务器）和 Hudi（湖仓一体、零拷贝）开箱即用。

未知的 `kind` 值会在启动时明确报错，所以描述符里的拼写错误永远不会让某种数据源类型悄悄变得不可达。

### 探测把关 {: #probe-gating }

可用性在 attach 时针对每个引擎的标准发现目录进行验证：

- **Postgres** — 检查 `pg_extension`，然后是 `pg_available_extensions`。
- **DuckDB** — 运行 `INSTALL`/`LOAD`，并检查 `duckdb_functions()` 中是否存在所声明的 `probe_symbol`。
- **ClickHouse** — 检查 `system.table_engines` 中是否存在所声明的 `ch_engine`；构建版本中不存在则直接报错失败。

一个已声明但无法安装的扩展会直接报错失败。没有静默跳过，没有回退。探测失败的连接器在该部署中就是未激活状态。

### 模板变量 {: #template-variables }

每个 `server_options`、`user_mapping` 和 `table_options` 值、`remote_schema`、`attach_template`、`scan_template` 和 `engine_template` 都可以使用 `{field}` 占位符。可用字段：

`{id}`、`{host}`、`{port}`、`{database}`、`{username}`、`{password}`、`{path}`、`{schema_name}`、`{table_name}`，以及 `federation_hints` 中的任意键。DuckDB 的 attach 模板还会收到 `{alias}`，即 Provisa 为挂载的数据库分配的内部目录别名。

模板接受原始值，从不给占位符加引号。Provisa 按引擎的引号规则写入每个值，因此包含引号、分号、反斜杠或换行的值会保持在它的字面量或名称之内：

- `pg_fdw` 选项值是文本。填入的值作为一个字符串字面量写入：`address: "{host}"` 变成 `address 'db.example'`。`remote_schema` 作为一个标识符写入。
- `attach_template`、`scan_template` 和 `engine_template` 是 SQL。`{field}` 作为字符串字面量写入，`{field:ident}` 作为标识符写入，`{field:int}` 作为整数写入（不是整数的值会失败）。要把值与其他文本连接，请在 SQL 中连接：DuckDB 中为 `'ducklake:' || {path}`，ClickHouse 中为 `concat({host}, ':', {port})`。
- SQL 模板中引号内的占位符（`read_xlsx('{path}')`）会在读取描述符时失败。

引用未知字段的模板会在 attach 时直接报错失败，从而在损坏的 DDL 到达引擎之前，就暴露出 descriptor 与数据源之间的不匹配。

### 示例 {: #examples }

**Postgres — 通过 `mongo_fdw` 访问 MongoDB（无 schema 导入；按表提供列）**

```yaml
# config/custom_connectors.yaml
connectors:
  - engine: postgres
    source_type: mongodb
    kind: pg_fdw
    extension: mongo_fdw
    mechanism: attach_r
    server_options:
      address: "{host}"
      port: "{port}"
    user_mapping:
      username: "{username}"
      password: "{password}"
    supports_import: false
    table_options:
      database: "{database}"
      collection: "{table_name}"
```

**DuckDB — 通过 `read_xlsx` 访问 Excel 文件（scan table-function）**

```yaml
  - engine: duckdb
    source_type: xlsx
    kind: duckdb_scan
    extension: excel
    install_from_community: false
    probe_symbol: read_xlsx
    scan_template: "read_xlsx({path})"
```

有了任一 descriptor 之后，注册一个具有所声明 `source_type` 的数据源就会通过该自定义连接器路由，前提是探测成功。不需要任何其他配置变更。

---

## Warehouses as Named Sources {: #warehouses-as-named-sources }

Snowflake、Databricks 和 ClickHouse 可以注册为命名数据源，与哪个联邦引擎处于活动状态无关。

注册后，仓库通过数据源的 DirectDriver 读取，它把副本落地到活动引擎的物化存储中，查询针对该副本执行。在常规的直连路径上（asyncpg、aiomysql），引擎被完全跳过。而这里仍由引擎执行查询，只是针对本地副本，而不是每次请求都通过网络访问仓库。

在仓库支持的情况下，读取采用 Arrow 原生方式：Databricks 使用 Cloud Fetch，Snowflake 使用 `fetch_arrow_table`，ClickHouse 通过其原生 Arrow 接口读取。需要 ClickHouse 服务器 26 或更高版本；更旧的服务器会在 Arrow 输出中拒绝 UUID 列，并在连接时被拒绝。

标准 `host`/`port`/`username`/`password` 字段无法承载的扩展连接参数放在 `federation_hints` 中：

```yaml
sources:
  - id: my-databricks
    type: databricks
    host: my-workspace.azuredatabricks.net
    password: ${env:DATABRICKS_TOKEN}
    federation_hints:
      http_path: /sql/1.0/warehouses/xxxx   # required — the SQL Warehouse connection detail

  - id: my-snowflake
    type: snowflake
    host: org.snowflakecomputing.com
    username: svc_provisa
    password: ${env:SNOWFLAKE_PASSWORD}
    federation_hints:
      account: myorg-myaccount    # required — Snowflake account identifier
      warehouse: COMPUTE_WH       # optional — virtual warehouse to use
      role: PROVISA_ROLE          # optional — Snowflake role

  - id: my-clickhouse
    type: clickhouse
    host: ch.example.com
    port: 8123
    database: analytics
    username: default
    password: ${env:CLICKHOUSE_PASSWORD}
    federation_hints:
      secure: "true"              # optional — enables TLS on the HTTP interface
      native_port: "9440"         # optional — ClickHouse's native protocol port (9000, 9440 with TLS)
```

`port` 始终是 ClickHouse 的 HTTP 端口。PostgreSQL 引擎通过 pg_clickhouse 就地读取 ClickHouse 数据源。声明了 `native_port` 时，它在该端口用 pg_clickhouse 的二进制驱动挂接，该驱动会保持连接打开。未声明时，挂接使用 `port` 上的 http 驱动，它为发往 ClickHouse 的每条语句打开一个新连接。对每个外层行运行一次的子查询会每行发送一条语句。在并发下，这些已关闭的连接可能会耗尽引擎主机的本地端口（对同一个 ClickHouse 地址每秒约 470 个新连接），此后读取该数据源会以 `Connection reset by peer` 失败。对在 PostgreSQL 引擎上读取的 ClickHouse 数据源，请声明 `native_port`。不是 1 到 65535 之间端口的值在保存数据源时会被拒绝，在其他任何数据源类型上设置 `native_port` 也会被拒绝。

将某个仓库注册为命名数据源，与是否选择该同一仓库作为联邦引擎相互独立。一个基于 DuckDB 引擎的 Snowflake 数据源会将副本落地到 DuckDB 中，而不是 Snowflake 中。

云端对象与数据湖数据（S3、GCS 或 R2 上的 parquet、csv、iceberg 和 delta_lake 文件）是一种单独的数据源类型。当活动引擎有该类型的 ATTACH 连接器时，它就地挂载，因此不落地副本，引擎直接扫描对象存储。这些数据源的凭据同样放在 `federation_hints` 中：

```yaml
sources:
  - id: r2-events
    type: parquet
    path: s3://my-bucket/events/2026/*.parquet
    federation_hints:
      access_key_id: ${env:R2_ACCESS_KEY}
      secret_access_key: ${env:R2_SECRET}
      account_id: ${env:R2_ACCOUNT_ID}     # Cloudflare R2 account (S3-compatible)
```

---

## 数据源配置字段 {: #source-configuration-fields }

所有数据源共享一组公共字段。

| Field | Required | Default | Description |
| ------- | ---------- | --------- | ------------- |
| `id` | Yes | — | 唯一标识符；字母数字加连字符/下划线 |
| `type` | Yes | — | 数据源类型（参见上方各表） |
| `host` | No | `""` | 主机名或 IP |
| `port` | No | `0` | 端口号 |
| `database` | No | `""` | 数据库名称 |
| `username` | No | `""` | 用户名 |
| `password` | No | `""` | 密码；使用 `${env:VAR}` 或 `${secret:NAME}` 而非字面值（见下文） |
| `path` | No | `null` | 基于文件及对象/湖类数据源的文件路径或云 URI |
| `base_url` | No | `null` | OpenAPI 数据源的基础 URL |
| `pool_min` | No | `1` | 每个 worker 进程向此数据源保持打开的最少连接数 |
| `pool_max` | No | `10` | 每个 worker 进程向此数据源打开的最多连接数；参见[到数据源的连接](how-to-scale.md#connections-to-a-source) |
| `use_pgbouncer` | No | `false` | 通过 PgBouncer 路由连接 |
| `pgbouncer_port` | No | `6432` | PgBouncer 端口 |
| `cache_enabled` | No | `true` | 启用 API 响应缓存 |
| `cache_ttl` | No | `null` | 缓存 TTL（秒）；为 null 时继承全局默认值 |
| `cache_catalog` | No | `null` | API 缓存所用的联邦目录；默认为该数据源自身的目录 |
| `cache_schema` | No | `api_cache` | 缓存目录内的 schema |
| `naming_convention` | No | `null` | 覆盖该数据源的全局命名约定 |
| `federation_hints` | No | `{}` | 传递给联邦引擎的会话属性，以及仓库类数据源的扩展连接参数 |
| `mapping` | No | `{}` | NoSQL 和 SaaS 数据源的类型特定连接器设置（例如 SharePoint 的 `auth_type`、Salesforce 的 `auth_type`、Splunk 的 `use_token`） |
| `allowed_domains` | No | `[]` | 将数据源限制到特定域；空 = 不限制 |
| `description` | No | `""` | 人类可读的描述 |

---

## Kafka 数据源 {: #kafka-sources }

Kafka 主题在 `kafka_sources` 下单独配置，以已注册的 `kafka` 数据源的 `id` 作为键。

```yaml
kafka_sources:

  - id: kafka-support
    topics:

      - id: tickets
        topic: support.tickets
        domain_id: sales-analytics
        description: "Inbound support tickets"
        default_window: 1h
        columns:

          - name: id
          - name: subject
          - name: status
          - name: created_at
```

| Field | Description |
| ------- | ------------- |
| `id` | 必须匹配某个 `type: kafka` 数据源的 `id` |
| `topics[].id` | 该主题在 Provisa 内的逻辑名称 |
| `topics[].topic` | Kafka 主题名称 |
| `topics[].domain_id` | 该主题所属的域 |
| `topics[].description` | 人类可读的描述 |
| `topics[].default_window` | 窗口查询的默认时间窗口（例如 `1h`） |
| `topics[].columns` | 该主题 schema 的列定义 |

---

## 列子类型 {: #column-subtypes }

某些列类型带有各界面所关心的额外含义。Provisa 把它们表示为**子类型**：每个子类型都有一个规范的基础类型（text、bigint 或 numeric），供只需要普通类型的引擎和操作使用，还有它自己的名称，供能使用更丰富形式的界面使用。

只要数据源的原生类型映射到某个子类型，注册就会记录该子类型。Postgres 的 `inet` 列注册为 `inet` 子类型；Trino 的 `ipaddress` 列以同样的方式注册。此后，每个界面各自独立决定：

- **pgwire** 报告子类型的 Postgres 类型 OID（`inet` → 869、`cidr` → 650、`macaddr` → 829、`xml` → 142、`point` → 600、`oid` → 26、`money` → 790），并以 Postgres 文本格式发送值。
- **GraphQL** 命名子类型的标量（`IPAddress`、`CIDR`、`MACAddress`、`XML`、`Point`、`OID`、`Money`），以它的基础类型序列化。
- **Arrow Flight** 把子类型作为 Arrow 扩展类型携带。
- 具有原生类型的**引擎**使用它；其他引擎使用规范的基础类型并保持正确的语义（`inet` 的规范化排序和相等；`money` 的数值算术）。

| 子类型 | 基础类型 | 语义 |
|---|---|---|
| `inet` | `text` | IP 地址的排序和相等；10.0.0.1 等于 10.0.0.1/32 |
| `cidr` | `text` | CIDR 网络；按网络地址排序和相等 |
| `macaddr` | `text` | MAC 地址；文本比较 |
| `xml` | `text` | XML 文档；文本比较 |
| `point` | `text` | 二维点 `(x,y)`；文本比较 |
| `oid` | `bigint` | Postgres 对象标识符；整数算术和排序 |
| `money` | `numeric` | 定点小数货币；数值算术和排序 |

数据源驱动在注册时把它们的原生类型映射到子类型。当原生类型与某个子类型等价时，就映射到那里：

| 子类型 | 注册为它的原生类型 |
|---|---|
| `inet` | Postgres、CockroachDB 和 YugabyteDB 的 `inet`；Trino 的 `ipaddress`；ClickHouse 的 `IPv4` 和 `IPv6`（也在 `Nullable` 或 `LowCardinality` 之内）；Elasticsearch 的 `ip`；Cassandra 的 `inet`；DuckDB 的 `INET` |
| `cidr` | Postgres、CockroachDB 和 YugabyteDB 的 `cidr`（它自己的子类型，因为 Postgres 有独立的 `cidr` 类型） |
| `money` | Postgres 的 `money`；SQL Server 的 `money` 和 `smallmoney` |
| `xml` | Postgres 和 SQL Server 的 `xml`；Oracle 的 `XMLTYPE` |
| `geometry` | MySQL、MariaDB、TiDB 和 SingleStore 的 `point`、`linestring`、`polygon` 及其他空间类型；SQL Server 的 `geometry`；Elasticsearch 的 `point` 和 `shape` |
| `geography` | SQL Server 的 `geography`；Elasticsearch 的 `geo_point` 和 `geo_shape` |
| `point` | Postgres 的 `point` |

不在此表中的类型注册为与它最接近的基础类型。模型表在注册后永远不会改变；重新注册数据源不会改变列已记录的子类型。

---

## 列可见性 {: #column-visibility }

每列上的 `visible_to` 字段是一个可以看到该列的角色 ID 列表。

```yaml
columns:

  - name: email
    visible_to: [admin]        # only admin role sees this column

  - name: region
    visible_to: [admin, analyst]  # both roles see this column
```

从某个角色的 `visible_to` 列表中省略的列不会出现在该角色的 GraphQL schema 中，也无法被查询或在过滤条件中引用。

---

## 关系 {: #relationships }

关系（Relationship）连接两张已注册的表，并作为嵌套字段出现在 GraphQL 中。

```yaml
relationships:

  - id: orders-to-customers
    source_table_id: orders
    target_table_id: customers
    source_column: customer_id
    target_column: id
    cardinality: many-to-one
```

| Field | Required | Description |
| ------- | ---------- | ------------- |
| `id` | Yes | 该关系的唯一标识符 |
| `source_table_id` | Yes | 持有外键的表 |
| `target_table_id` | Yes | 被引用的表；对于计算型关系为空 |
| `source_column` | Yes | 源表上的列 |
| `target_column` | Yes | 目标表上的列；对于计算型关系为空 |
| `cardinality` | Yes | `many-to-one` 或 `one-to-many` |
| `materialize` | No | 为跨数据源联接自动创建一个物化视图。在一个由中间表（junction）支持的边上，该视图覆盖的是两跳遍历，而不是一次直接联接 |
| `refresh_interval` | No | MV 刷新间隔，单位秒（默认：300） |
| `target_function_name` | No | 计算型关系的数据库函数名 |
| `function_arg` | No | 哪个函数参数接收源列的值 |
| `alias` | No | 人类可读的关系类型（例如 `WORKS_FOR`） |
| `graphql_alias` | No | 命名该关系在父类型上暴露的 SDL 字段。缺省时，该名称从目标表的 `field_name` 和关系基数派生而来。 |
| `disable_cypher` | No | 为 `true` 时，将该关系从 Cypher 图边中排除 |
| `source_json_key` | No | 在 JOIN 之前，从源列中提取该键作为一个 JSON 对象 |
| `via_table` | No | 该边所遍历的中间表（junction）的已注册表名。设置该字段会使该边成为由中间表支持的边；留空则使其成为一条外键边 |
| `via_source_column` | No | 与 `source_column` 配对的中间表列。复合键时使用逗号分隔并按位置对应 |
| `via_target_column` | No | 与 `target_column` 配对的中间表列 |
| `via_type_column` | No | 判别列，当一个中间表携带多种关系类型时使用 |
| `via_type_value` | No | 该边所固定绑定的判别值 |
| `via_label_source` | No | 由哪种提名方式命名该 Cypher 类型：`column`（判别值）、`table`（中间表的表名）或 `fixed`（已声明的别名）。全部转换为大写下划线形式 |

### 由关联表支撑的关系 {: #junction-backed-relationships }

您可以把关联表声明为一个独立的 Cypher 关系，而不是节点。这样它的列就成为该关系的属性：

```yaml
relationships:

  - id: pets-bonded-pair
    source_table_id: pets
    target_table_id: pets
    source_column: id
    target_column: id
    cardinality: one-to-many
    via_table: pet_companions
    via_source_column: pet_id
    via_target_column: companion_pet_id
    via_type_column: relation_type
    via_type_value: bonded pair
    via_label_source: column
```

关联表和其他表一样是已注册的表，关系要引用它，它必须先注册。每个判别值声明一个关系。基于 `pet_companions` 的三行会产生 `BONDED_PAIR`、`LITTERMATE` 和 `SHARES_ENCLOSURE` 三种不同的 Cypher 类型，每种都把关联行的其余列作为边属性。自带的演示配置正是这样声明的。

经由关联表的边只存在于 Cypher 中。GraphQL 联接生成器只为一对列构建 `ON` 子句，没有地方放第二跳，所以这类边不会出现在生成的 SDL 和 `pg_constraint` 中。关联表本身仍可作为独立的根字段查询。它会从 Cypher 图模式的节点一侧移除，因此永远不会作为节点标签出现。

`materialize: true` 同样适用于这类边。物化的是整条遍历：视图包含源头一跳、关联表一跳、判别值，以及关联表自身的列和目标表的列。关联表是联接的第三条腿，所以边是否跨数据源，要看全部三张表。如果关联表所在的数据源与它连接的两张表不同，即使那两张表同属一个数据源，也会物化。每个声明物化一种边类型，所以为 `bonded pair` 构建的视图永远不会回答 `littermate` 遍历。

基数取值：

- `many-to-one`：每个源行对应一个目标行（FK 指向 PK）
- `one-to-many`：每个源行对应多个目标行（与上相反）

---

## 行级安全规则 {: #row-level-security-rules }

RLS 规则在查询时注入 `WHERE` 子句，作用范围限定在某个角色，并可选地限定在某张表或某个域上。

```yaml
rls_rules:

  - table_id: orders          # applies to orders table only
    role_id: analyst
    filter: "region = current_setting('provisa.user_region')"
    description: Analysts read only their own region's orders.

  - domain_id: sales-analytics  # applies to every table in domain
    role_id: analyst
    filter: "tenant_id = current_setting('provisa.tenant_id')"
    description: Analysts read only their own tenant's rows.
```

当同一个角色同时存在域级规则和表级规则时，表级规则优先。

| Field | Required | Description |
| ------- | ---------- | ------------- |
| `table_id` | Conditional | 该规则适用的表；与 `domain_id` 互斥 |
| `domain_id` | Conditional | 该规则适用的域；适用于该域中的所有表 |
| `role_id` | Yes | 该规则适用的角色 |
| `filter` | Yes | 注入到 `WHERE` 中的 SQL 谓词；可以引用会话变量 |
| `description` | Yes | 规则的用途，即访问审查读到的内容 |

---

## 函数与 Webhook {: #functions-and-webhooks }

### 数据库函数 {: #db-functions }

追踪一个数据库函数，并将其暴露为一个 GraphQL 查询或 mutation。

数据库数据源还可以从供应商目录（`pg_proc`、`information_schema.routines`，或供应商对应物）中自动发现其存储过程和函数，从而无需手动注册每一个。发现过程读取 `prokind` 和 `provolatile`：不可变/稳定函数注册为参数化关系（过程参数成为查询参数，与 OpenAPI GET 表的形式相同），而 volatile 存储过程注册为 mutation/被追踪函数。被发现的例程与手动注册的例程一样，流经第二阶段治理。

```yaml
functions:

  - name: get_customers_by_region
    source_id: sales-pg
    schema: public
    function_name: get_customers_by_region
    returns: customers
    domain_id: sales-analytics
    description: "Returns customers filtered by region"
    visible_to: [admin, analyst]
    kind: query
    arguments:

      - name: p_region
        type: String
```

| Field | Required | Default | Description |
| ------- | ---------- | --------- | ------------- |
| `name` | Yes | — | GraphQL 字段名 |
| `source_id` | Yes | — | 包含该函数的数据源 |
| `schema` | No | `public` | 数据库 schema |
| `function_name` | Yes | — | 实际的数据库函数名 |
| `returns` | Yes | — | 该函数返回的已注册表 ID |
| `arguments` | No | `[]` | `{name, type}` 参数定义列表 |
| `visible_to` | 否 | `[]` | 该函数分配给的角色（为空：所有角色）。`mutation` 另外需要 `write` 权利 |
| `domain_id` | No | `""` | 该函数所属的域 |
| `description` | No | `null` | GraphQL 字段描述 |
| `kind` | No | `mutation` | `"query"` 或 `"mutation"` |

### Webhook {: #webhooks }

将一个外部 HTTP 端点暴露为一个 GraphQL 查询或 mutation。

```yaml
webhooks:

  - name: notify_support
    url: http://localhost:9999/notify
    method: POST
    timeout_ms: 3000
    domain_id: sales-analytics
    description: "Send a support notification"
    visible_to: [admin]
    kind: mutation
    arguments:

      - name: message
        type: String
```

| Field | Required | Default | Description |
| ------- | ---------- | --------- | ------------- |
| `name` | Yes | — | GraphQL 字段名 |
| `url` | Yes | — | Webhook 端点 URL |
| `method` | No | `POST` | HTTP 方法 |
| `timeout_ms` | No | `5000` | 请求超时时间，单位毫秒 |
| `returns` | No | `null` | 已注册表 ID，或 null 表示内联类型 |
| `inline_return_type` | No | `[]` | 自定义返回结构的 `{name, type}` 字段列表 |
| `arguments` | No | `[]` | `{name, type}` 参数定义列表 |
| `visible_to` | No | `[]` | 可以调用该 webhook 的角色 |
| `domain_id` | No | `""` | 该 webhook 所属的域 |
| `description` | No | `null` | GraphQL 字段描述 |
| `kind` | No | `mutation` | `"query"` 或 `"mutation"` |

---

## 认证 {: #authentication }

身份验证在 `auth` 键下配置。

| Provider | Description |
| ---------- | ------------- |
| `none` | 不进行身份验证；所有请求都被视为 `default_role` |
| `firebase` | Firebase Authentication；需要 `project_id` 和 `service_account_key` |
| `keycloak` | Keycloak OIDC |
| `oauth` | 通用 OAuth 2.0 |
| `simple` | 不依赖外部提供程序的用户名/密码方式 |

```yaml
auth:
  provider: firebase
  assignments_source: provisa   # "claims" or "provisa"
  default_role: analyst
  default_assignments:

    - role_id: analyst
      domain_id: "*"
  firebase:
    project_id: ${env:FIREBASE_PROJECT_ID}
    service_account_key: ${env:FIREBASE_SERVICE_ACCOUNT_KEY}
```

`assignments_source: claims` 从 JWT claims 中读取角色分配。`assignments_source: provisa` 从 Provisa 自身的分配存储中读取。

有多个组织时，请将 `default_assignments` 留空。每个人的角色来自其邀请或其管理员。

使用 `firebase` 时，把 Provisa 读取的关于某人的所有内容都放进账号的自定义 claims，用 Admin SDK 的 `set_custom_user_claims` 设置：`roles`、权限列表，以及行规则所比较的属性。当 pgwire 或 Bolt 连接保持打开时，以及当订阅运行且其角色来自 claims（`assignments_source: claims`）或设置了 `auth.directory` 时，Provisa 会再次读取该账号。只存在于令牌中的 claim（例如传给 `create_custom_token` 的，或由阻塞函数添加的）不在账号上。此时连接或订阅会结束，并要求此人重新登录。当账号上的某个 claim 被更改或移除时，也是如此。

---

## 执行路由 {: #execution-routing }

**直接执行。** 只涉及一个关系型数据源的查询直接交给该数据源自己的驱动，耗时不到 100 毫秒。当 Provisa 同时知道某种数据源类型的 SQL 方言和连接器时，它就走这条路径。

**联邦执行。** 跨数据源的查询，或针对没有直连驱动的数据源的查询，会经过联邦引擎。Provisa 自带一个嵌入式引擎；大型部署可以把它指向您自己的兼容集群。

**统计信息。** 注册表时，Provisa 会对每张已发布的表运行 `ANALYZE`，让基于成本的优化器拿到行数、空值比例、不同值数量和最小/最大值。如果失败，失败会记入日志，注册照常进行。

---

## 图与语义数据源 {: #graph-semantic-sources }

### Neo4j

将一个 Neo4j 图数据库注册为一个可查询的数据源。数据管家编写投影标量值的 Cypher 查询；Provisa 缓存结果并将其暴露为 GraphQL 类型。

Cypher 查询必须在 `RETURN` 子句中使用属性访问（`RETURN n.id AS id, n.name AS name`）。返回节点对象的查询会在注册时被拒绝。

#### 通过配置文件注册 {: #config-file-registration }

在 YAML 中声明一个 `neo4j` 数据源及其表。每张表都需要一个 `query_template`（产生其行数据的 Cypher）以及有类型的列。`query_template` 键在任何其他数据源类型下都是非法的。

一个数据源需要 `host`、`port` 和 `database`。 设置 `federation_hints: {use_https: "true"}` 以通过 HTTPS 连接；若不设置，请求及其携带的登录凭据会经未加密的 http 传输。行数据通过向 `/db/<database>/tx/commit`（Neo4j HTTP 事务 API）POST `{"statements": [{"statement": <cypher>}]}` 来获取。响应中的 `errors` 列表非空会被视为查询失败，而不是空结果。

每一列都需要 `data_type`。加载器将配置类型映射到查询时使用的 API 列类型：

| Config `data_type` | API type |
|---|---|
| `varchar`, `text`, `string`, `char` | string |
| `integer`, `int`, `bigint`, `smallint` | integer |
| `float`, `double`, `real`, `decimal`, `numeric`, `number` | number |
| `boolean`, `bool` | boolean |
| `json`, `jsonb` | jsonb |

接受 `varchar(N)` 和 `decimal(10,2)`，使用括号前的基础类型。

注册会持久化一条 `api_sources` 行以及每张表一条 `api_endpoints` 行，因此这些表在重启后依然存在，无需重新读取配置文件。`/admin/sources/neo4j` 下的 admin REST 端点写入的是相同的行。

```yaml
sources:
  - id: graph
    type: neo4j
    host: neo4j
    port: 7474
    database: neo4j
    cache_ttl: 300

tables:
  - source_id: graph
    schema: neo4j
    table: person_skills
    query_template: >-
      MATCH (p:Person)-[:HAS_SKILL]->(s:Skill)
      RETURN p.name AS name, s.skill AS skill, p.experience AS years
    columns:
      - name: name
        data_type: varchar
      - name: skill
        data_type: varchar
      - name: years
        data_type: integer
```

#### 在界面中注册表 {: #register-table-in-the-ui }

一个 neo4j 数据源没有可列出的表，因此 Register Table 表单会要求输入表，而不是提供一个供选择的表。

1. 选择 neo4j 数据源和一个域。schema 和表选择器、discover 复选框以及水位线选择器都不会出现；该数据源永远不会被内省。
2. 输入一个表名和 Cypher。该 Cypher 必须投影标量值（`RETURN a.name AS name`）；返回节点或列表的投影会被报告为错误。
3. 点击 Preview。该表单通过 `neo4jPreview` GraphQL 查询以 `LIMIT 5` 运行该 Cypher，并根据返回的行填充列列表，类型为 `text`、`integer`、`double`、`boolean` 或 `json`。 预览失败会将该 Cypher 保留在编辑器中并显示错误信息。
4. 与其他任何表一样调整可见性、别名或脱敏设置，然后注册。在预览为各列定型之前，该表单会拒绝提交，并且服务器会拒绝一张不携带任何 Cypher 的 neo4j 表（`schema.neo4j_query_required`）。

该 Cypher 与表一同以 `queryTemplate` 的形式存储，显示在该表的只读视图中，其持久化方式与通过配置文件注册完全相同：一条 `api_sources` 行和一条下次启动时会被水合的 `api_endpoints` 行。编辑该表会重新持久化经过编辑的 Cypher。

#### 通过管理 API 注册 {: #admin-rest-registration }

```graphql
# POST /admin/graphql
mutation {
  createSource(input: {
    id: "graph"
    type: "neo4j"
    host: "neo4j"
    port: 7474
    database: "neo4j"
    cacheTtl: 300
  }) {
    success
    message
  }
  registerTable(input: {
    sourceId: "graph"
    domainId: "people"
    schemaName: "neo4j"
    tableName: "person_skills"
    queryTemplate: "MATCH (p:Person)-[:HAS_SKILL]->(s:Skill) RETURN p.name AS name, s.skill AS skill, p.experience AS years"
    cacheTtl: 300
    columns: [
      { name: "name", dataType: "text", visibleTo: ["analyst"] }
      { name: "skill", dataType: "text", visibleTo: ["analyst"] }
      { name: "years", dataType: "integer", visibleTo: ["analyst"] }
    ]
  }) {
    success
    message
  }
}
```

预览端点（`POST /admin/sources/neo4j/{id}/preview`）返回样本行，如果该 Cypher 返回节点对象则会阻止注册。

### SPARQL

将任何符合 SPARQL 1.1 标准的三元组存储（Apache Jena Fuseki、Virtuoso、Stardog 等）注册为一个可查询的数据源。

查询必须是 `SELECT` 查询。`SELECT` 子句中的变量名会自动成为列名。

```graphql
# POST /admin/graphql
mutation {
  createSource(input: {
    id: "knowledge-graph"
    type: "sparql"
    host: "http://fuseki:3030/ds/sparql"
    federationHintsJson: "{\"default_graph_uri\": \"http://example.org/graph\"}"
    cacheTtl: 600
  }) {
    success
    message
  }
  registerTable(input: {
    sourceId: "knowledge-graph"
    domainId: "catalog"
    schemaName: "sparql"
    tableName: "product_categories"
    queryTemplate: "SELECT ?product ?label ?category WHERE { ?product a :Product ; rdfs:label ?label ; :hasCategory ?category . }"
    cacheTtl: 600
    columns: [
      { name: "product", dataType: "text", visibleTo: ["analyst"] }
      { name: "label", dataType: "text", visibleTo: ["analyst"] }
      { name: "category", dataType: "text", visibleTo: ["analyst"] }
    ]
  }) {
    success
    message
  }
}
```

两个连接器都使用 API 数据源缓存管道。结果存储在 PostgreSQL 中，TTL 可配置，从而可用于跨数据源的联邦 JOIN。

---

#### 通过配置文件和界面注册 {: #config-file-and-ui-registration }

一个 `sparql` 数据源的 `host` 就是其 SPARQL 端点 URL（Sources 表单以同样的方式存储它）。其下的每张表都携带 `query_template`，即一个变量即为列的 SELECT 语句。预览会按每列绑定共有的 XSD 数据类型确定列类型：整数类型为 `integer`，`xsd:decimal`、`xsd:double` 和 `xsd:float` 为 `double`，`xsd:boolean` 为 `boolean`，`xsd:date` 为 `date`，`xsd:dateTime` 为 `timestamp`。IRI、空白节点、普通字符串或带语言标签的字符串，以及绑定类型不一致的变量，均为 `text`。

```yaml
sources:
- id: sparql-demo
  type: sparql
  host: http://localhost:23030/provisa/query
tables:
- source_id: sparql-demo
  domain_id: shelter
  schema: sparql
  table: volunteer
  query_template: >-
    PREFIX s: <http://provisa.dev/shelter#>
    SELECT ?volunteer_id ?name WHERE { ?v a s:Volunteer ; s:id ?volunteer_id ; s:name ?name }
  columns:
  - { name: volunteer_id, data_type: text, visible_to: [org_admin] }
  - { name: name, data_type: text, visible_to: [org_admin] }
```

Register Table 的工作方式与 Neo4j 相同：选择数据源，输入一个表名和 SELECT 语句，点击 Preview（`sparqlPreview` 查询以 `LIMIT 5` 运行该语句并填充列列表），然后注册。注册过程会持久化一条 `api_sources` 行和一条 `api_endpoints` 行（对该端点路径进行表单编码的 POST，`sparql_bindings` normalizer），与配置文件注册写入的行相同，原生引擎通过与 Neo4j 相同的获取链路落地这些行。

**下推。** 当语句单独读取一张 SPARQL 表（没有连接）时，它在该表各列上的条件会进入发送给端点的查询。已注册的 SELECT 会变成子查询 `SELECT * WHERE { { <the SELECT> } FILTER(...) }`，其 `PREFIX` 和 `BASE` 行保留在前面。
- 会下推：`text` 列上的等值和 `IN`（按 `STR(?var)` 比较，因此 IRI 可以匹配其文本）；`integer` 或 `double` 列上的任何比较；`boolean` 上的等值。
- 不下推：其他条件，例如文本上的大小比较、日期、列的函数或绑定参数。它们会作用在 Provisa 收到的行上。
- 每个条件都会再次作用在行上，因此下推一个条件只会缩小所获取的内容。
- 只有当所有条件都已下推，且语句不分组、不聚合、不使用 `DISTINCT`、`ORDER BY` 或 `OFFSET` 时，语句的 `LIMIT` 才会下推。
- 缩小后的结果以其自身的查询为键缓存，与整张表的缓存分开。

#### 推理机 {: #reasoner }

一个 `sparql` 数据源可以指定一个推理机和一份 OWL 公理文档。查询为尖括号中单个 IRI 的表，随后会按公理推导的结果提供该类或属性：
- 类：一列，即它的成员；
- 对象属性或数据属性：两列，即每个主体及其值。

```yaml
sources:
- id: kyc-graph
  type: sparql
  host: http://localhost:23030/kyc/query
  cache_ttl: 3600
  mapping:
    reasoner: hermit
    axioms: |
      @prefix : <http://example.org/kyc#> .
      @prefix owl: <http://www.w3.org/2002/07/owl#> .
      :controls a owl:ObjectProperty, owl:TransitiveProperty .
      :SanctionedParty a owl:Class .
      :SanctionsExposed owl:equivalentClass [ a owl:Restriction ;
        owl:onProperty [ owl:inverseOf :controls ] ; owl:someValuesFrom :SanctionedParty ] .
tables:
- source_id: kyc-graph
  domain_id: kyc
  schema: kyc
  table: sanctions_exposed
  query_template: <http://example.org/kyc#SanctionsExposed>
  columns:
  - { name: party, data_type: text, visible_to: [compliance] }
- source_id: kyc-graph
  domain_id: kyc
  schema: kyc
  table: controls
  query_template: <http://example.org/kyc#controls>
  columns:
  - { name: controller, data_type: text, visible_to: [compliance] }
  - { name: controlled, data_type: text, visible_to: [compliance] }
```

公理可以用 OWL API 能读取的任何语法书写：Turtle、RDF/XML、OWL 函数式语法或 Manchester 语法。HermiT 是唯一的推理机。

读取推理表时，推理机会：
1. 读取公理中提到的类和属性；
2. 向端点发送一个 `CONSTRUCT`，请求这些属性的每个三元组和这些类的每个成员关系，格式为 N-Triples；
3. 按公理对这部分数据进行分类；
4. 返回由此推出的事实。

一个数据源的所有推理表共享同一次分类，并在表的缓存 TTL 内复用。因此，数据源的新鲜度声明就是它推理的频率：实时表为 `cache_ttl`，副本为副本的刷新，TTL 为 `-1` 时只推理一次。推理表提供的内容对每个读者都像其他表一样受治理。

HermiT 作为独立程序运行，绝不在服务器内部运行。它运行在固定版本的 Eclipse Temurin JDK 21 上，HermiT、OWL API 及其库位于类路径中。每个组件在首次使用时下载，按 Provisa 固定的 SHA-256 校验，并缓存在运行时依赖缓存根目录下（`$PROVISA_RUNTIME_DEPS_CACHE`，默认 `~/.cache/provisa/runtime_deps`）。下载失败，或文件校验和与固定值不符，都会使读取失败并指明是哪个文件。

### Wikidata {: #wikidata }

Wikidata 是品牌化的 SPARQL 数据源：它的终结点预设为 Wikidata Query Service，不需要凭据。其他一切都是通用的 SPARQL 数据源：适用同样的 User-Agent 请求头、结果格式处理和下推规则。与任何 SPARQL 数据源一样，表用 SPARQL SELECT 查询定义。

**入门表。** Wikidata 数据源随附一组您的组织可能会与自己的数据连接的参考表：

- 带 ISO 代码、首都和人口的国家
- 货币
- 语言
- 行政区域
- 带 LEI、股票代码和 ISIN 等标识符的组织

每一个都是作为带类型的表公开的有界查询。注册您需要的；不会自动注册任何一个。

**来自任何类的表。** 除入门表之外，Wikidata 数据源还允许您用任何类的实例构建表。按名称搜索类，或从宽泛的类沿着较窄的类（子类）向下浏览。选定类之后，数据源把它最常用的属性作为列提供，并显示该类的实例数。对于大类，在注册表之前会要求设置过滤器，使查询保持在 Wikidata 终结点的时间限制之内。

**复制。** Wikidata 表默认按计划复制，而不是实时读取，因为公共终结点有速率限制，而且数据变化缓慢。

**术语表锚定。** 术语表术语可以锚定到 Wikidata 条目，因此术语既绑定到您数据中的一列，也绑定到该条目所代表的概念。

```yaml
sources:
- id: wikidata
  type: sparql
  host: https://query.wikidata.org/sparql
  federation_hints: { brand: wikidata }
  replicate: 0
  cache_ttl: 86400
```

在配置文件中，需要自行写明终结点和每日刷新。在 Sources 表单中，选择 Wikidata 会自动填入这两项。如需完整的设置，并与 GLEIF 和你自己的客户关联，请参见[完整示例](entities-gleif-wikidata.md)。


## 连接示例 {: #connection-examples }

### PostgreSQL

```yaml
- id: sales-pg
  type: postgresql
  host: postgres
  port: 5432
  database: provisa
  username: provisa
  password: ${env:PG_PASSWORD}
```

### Snowflake

```yaml
- id: analytics-sf
  type: snowflake
  host: org.snowflakecomputing.com
  port: 443
  database: ANALYTICS
  username: svc_provisa
  password: ${env:SNOWFLAKE_PASSWORD}
  federation_hints:
    account: myorg-myaccount
    warehouse: COMPUTE_WH
```

### Databricks

```yaml
- id: lakehouse-db
  type: databricks
  host: my-workspace.azuredatabricks.net
  password: ${env:DATABRICKS_TOKEN}
  federation_hints:
    http_path: /sql/1.0/warehouses/xxxx
```

### MongoDB

```yaml
- id: reviews-mongo
  type: mongodb
  host: mongodb
  port: 27017
  database: provisa
  username: ""
  password: ""
  cache_ttl: 300
```

### 跨数据源查询 {: #cross-source-query }

```graphql
{
  orders(where: {region: {eq: "us"}}) {
    id
    amount
    customers {       # PostgreSQL
      name
      email
    }
    productReviews {  # MongoDB (federated)
      rating
      comment
    }
  }
}
```

单数据源部分直接路由。跨数据源 JOIN 联邦执行，并自动进行类型强制转换。
