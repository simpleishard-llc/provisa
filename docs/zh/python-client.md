# Python 客户端 (`provisa-client`) {: #python-client-provisa-client }

Provisa 的 Python 客户端。提供四种接口：

| 接口 | 使用场景 |
| ----------- | ---------- |
| `ProvisaClient` | GraphQL 查询、Arrow Flight、DataFrame 输出 |
| DB-API 2.0（`connect`） | 标准 Python 数据库接口（PEP 249） |
| SQLAlchemy 方言 | BI 工具、ORM、Pandas `read_sql` |
| ADBC | 通过 Flight 实现 Arrow 原生列式流式传输 |

## 安装 {: #install }

```bash
pip install provisa-client                      # core (ProvisaClient + DB-API)
pip install "provisa-client[pandas]"            # adds pandas
pip install "provisa-client[sqlalchemy]"        # adds SQLAlchemy dialect
pip install "provisa-client[adbc]"              # adds ADBC over Arrow Flight
```

---

## ProvisaClient

### 快速开始 {: #quick-start }

```python
from provisa_client import ProvisaClient

client = ProvisaClient(
    "http://localhost:8001",
    token="provisa_pat_...",   # personal access token, or a provider bearer token
    role="analyst",
)
```

`ProvisaClient` 接收的是凭据。它没有自己的登录步骤，所以从不索要用户名和密码。脚本需要无人值守运行时，请使用个人访问令牌：你在自己的个人资料中签发它，它有有效期，并且可以在不改动账户的情况下吊销。提供方的 bearer 令牌用法相同。两者都放在 `token` 中，客户端会在 HTTP 和 Arrow Flight 两条路径上出示它。

要用密码换取令牌，向 `/auth/login` 发送 POST 并读取 `access_token`：

```python
import httpx

body = httpx.post(
    "http://localhost:8001/auth/login",
    json={"username": "alice", "password": "secret"},
).json()
client = ProvisaClient("http://localhost:8001", token=body["access_token"])
```

DB-API 和 ADBC 入口会替你完成这次交换，详见下文。

### GraphQL 查询 {: #graphql-queries }

```python
# Raw response dict
result = client.query("{ orders { id amount region } }")

# With variables
result = client.query(
    "query Q($region: String!) { orders(region: $region) { id amount } }",
    variables={"region": "west"},
)

# pandas DataFrame (first root field is flattened)
df = client.query_df("{ orders { id amount region } }")
```

### 异步 {: #async }

```python
result = await client.aquery("{ orders { id amount } }")
```

### Arrow Flight（高吞吐列式传输） {: #arrow-flight-high-throughput-columnar }

大型结果集请使用 Flight。数据以 Arrow 记录批次的形式流式传输，从不在服务器上物化。

```python
import pyarrow as pa

table: pa.Table = client.flight("{ orders { id amount region } }")
df = client.flight_df("{ orders { id amount region } }")
```

Flight 默认连接到 8815 端口。可通过 `flight_port=` 覆盖：

```python
client = ProvisaClient("https://prod.example.com", flight_port=8815)
```

#### 通过 TLS 使用 Flight {: #flight-over-tls }

您的令牌通过 Flight 连接传输，因此只要服务器的 URL 是 `https://`，客户端就会加密该连接。此时它连接 `grpc+tls://`，并检查服务器的证书和主机名。`http://` URL 则连接未加密的 `grpc://`。

如果证书未通过检查，或 Flight 端口未提供 TLS，调用会抛出 `pyarrow.flight.FlightUnavailableError`。客户端绝不会在没有 TLS 的情况下重试。

`flight_tls=` 会覆盖根据 URL 作出的选择。当 https API 位于专用网络中未加密的 Flight 端口之前时，传入 `False`；当只有 Flight 端口提供 TLS 时，传入 `True`。

如果服务器的证书来自私有颁发机构或为自签名，则必须在 Python 启动之前指明该机构。HTTP 和 Flight 读取不同的变量：

```bash
export SSL_CERT_FILE=/path/to/ca.pem                       # HTTP requests
export GRPC_DEFAULT_SSL_ROOTS_FILE_PATH=/path/to/ca.pem    # Arrow Flight
```

### 目录探索 {: #catalog-exploration }

```python
tables_df = client.list_tables()
```

### 连接参考 {: #connection-reference }

| 参数 | 默认值 | 说明 |
| ----------- | --------- | ------------- |
| `url` | `http://localhost:8001` | Provisa 服务端基础 URL |
| `token` | `None` | Bearer 凭据——提供程序令牌或个人访问令牌；使用密码认证时省略 |
| `role` | `None` | 要代为执行的角色，作为 `X-Provisa-Role` 发送，仅当该角色已分配给用户时才生效；省略时，请求以身份自身的角色运行 |
| `flight_port` | `8815` | Arrow Flight gRPC 端口 |
| `flight_tls` | `None` | Flight 是否使用 TLS；`None` 跟随 `url`，因此 `https://` 表示使用 TLS |

### 错误处理 {: #error-handling }

`query()` 在发生 HTTP 错误时抛出 `httpx.HTTPStatusError`。
`query_df()` 在响应中包含 GraphQL 错误时抛出 `RuntimeError`。

---

## 在 Jupyter 中使用 Provisa {: #using-provisa-in-jupyter }

在导入之前，先安装到正在运行的内核中。`pandas` 扩展提供 DataFrame 输出；如果还需要通过方言使用 `pandas.read_sql`，请加上 `sqlalchemy`。

```python
%pip install "provisa-client[pandas]"
```

### 凭据 {: #credentials }

笔记本会把单元格输出保存到 `.ipynb` 文件中。在单元格里输入的令牌会和你的代码一起写入磁盘。不要这样做。

`ProvisaClient` 不读取环境：请显式传入凭据，取自环境变量。（下文的 `provisa_client.query()` 会替你读取。）

```python
import os
from provisa_client import ProvisaClient

client = ProvisaClient(
    os.environ["PROVISA_URL"],           # choose your own variable name
    token=os.environ["PROVISA_TOKEN"],   # personal access token
    role=os.environ.get("PROVISA_ROLE"), # optional; omit to run as your own role
    org=os.environ.get("PROVISA_ORG"),   # required on a multi-tenant deployment; None otherwise
)
```

在启动 Jupyter 之前在 shell 中设置这些变量，或用 `python-dotenv` 加载 `.env` 文件。无论哪种方式，都不要让它们出现在笔记本中。

### 一次调用：`query()` {: #one-call-query }

`provisa_client.query()` 接受一条 SQL、GraphQL 或 Cypher 语句，返回一个 pandas DataFrame。由服务器判断是哪种语言。无需事先构造任何对象：连接来自环境或配置文件。

```python
import provisa_client

df = provisa_client.query("SELECT region, amount FROM shop.orders")
admin_view = provisa_client.query("SELECT region, amount FROM shop.orders", role="org_admin")
```

`role=` 以该角色执行一次读取，作为 `X-Provisa-Role` 发送。服务器只对你持有的角色生效。读取经由 Arrow Flight，[URL 为 `https://` 时会加密](#flight-over-tls)；将 `transport` 设为 `http` 可改为发送到 `/data/query`，Flight 端口未加密的 https 部署需要这样做。`await provisa_client.aquery(...)` 是可等待的形式。

每项设置从第一个指定它的位置读取：

1. `provisa_client.sign_in(...)` 的关键字参数，它为之后的所有读取一次性解析连接；
2. 环境变量：`PROVISA_URL`、`PROVISA_TOKEN`、`PROVISA_USERNAME`、`PROVISA_PASSWORD`、`PROVISA_ROLE`、`PROVISA_ORG`、`PROVISA_FLIGHT_PORT`、`PROVISA_TRANSPORT`；
3. `~/.provisa/credentials` 中的一个节：`[default]`，或 `PROVISA_PROFILE`（或 `sign_in(profile=...)`）指定的那一节。

```ini
[default]
url = https://provisa.example.com
token = provisa_pat_...
role = analyst

[staging]
url = https://staging.provisa.example.com
username = ana
```

`token` 是个人访问令牌或会话令牌。如果改为提供 `username` 和 `password`，客户端会在 `POST /auth/login` 把它们换成会话令牌。这适用于登录提供方接受密码的部署（basic、simple、LDAP）。把密码放在 `PROVISA_PASSWORD` 中，不要写进文件。登录被拒、缺少 URL，或指定的配置档不在文件中，都会报错并说明原因。Provisa 没有可由笔记本通过浏览器驱动的登录流程，所以单点登录的部署请使用个人访问令牌。

### 写入 Parquet 文件：`query_to_parquet()` {: #write-to-a-parquet-file-query_to_parquet }

对于内存放不下的结果，请将其写入文件。行通过 Arrow Flight 到达时即写入：

```python
saved = provisa_client.query_to_parquet("SELECT * FROM shop.orders", "orders.parquet")
print(saved.path, saved.rows, saved.bytes)
```

`saved.warnings` 保存服务器对结果的说明，例如行数限制截断了结果。文件已存在时会抛出 `FileExistsError`，除非传入 `replace=True`；读取失败时不会留下该名称的文件。`role=` 和 `variables=` 的用法与 `query()` 中相同。`ProvisaClient` 有同样的调用，名为 `flight_parquet(query, path)`。

它需要桌面版 Python，以及传输方式为 Arrow Flight 的连接。在浏览器中，或 `transport` 设为 `http` 时，它会抛出说明这一点的错误。

用 `pandas.read_parquet` 读回的列与 `query()` 给出的相同，Parquet 没有对应类型的情况除外：

| 列 | 在 DataFrame 中 | 从文件读回 |
| --- | --- | --- |
| 间隔 | `pandas.DateOffset` | 由 `months`、`days` 和 `nanoseconds` 组成的字典；`pandas.DateOffset(**value)` 可将其还原 |
| 整秒时间戳 | `datetime64[s]` | 同一时间，类型为 `datetime64[ms]` |

### 单元格魔法命令 {: #cell-magics }

```python
%pip install "provisa-client[notebook]"
%load_ext provisa_client.magics
```

```text
%%sql eu --role analyst_eu
SELECT region, customer_email FROM shop.orders
```

`%%sql`、`%%graphql` 和 `%%cypher` 用 `query()` 回答单元格。DataFrame 就是单元格的结果。魔法命令后的名称还会在笔记本中绑定该结果（上例中的 `eu`）；`--role` 以该角色运行这个单元格。

`--parquet FILE` 用 `query_to_parquet()` 将行写入文件，而不是生成 DataFrame，单元格会给出路径、行数和大小。加上 `--replace` 可替换已存在的文件。

JupySQL（`%load_ext sql`）也定义了 `%%sql`。两者都加载时，`%%sql` 归最后加载的扩展所有。Provisa 的版本接受 `--role`，并通过 Arrow Flight 读取。JupySQL 也可以使用，通过 SQLAlchemy 方言：`%sql provisa+http://user:password@host:port` 建立连接，`%sql`/`%%sql` 运行受治理的语句，`%sqlcmd tables -s <domain>` 和 `%sqlcmd columns -t <table> -s <domain>` 列出目录。

### 在浏览器中（Pyodide） {: #in-the-browser-pyodide }

在 Pyodide 下，`query()` 以页面已登录用户的身份，从提供该页面的服务器读取。宿主页面把该用户保存在内核的全局作用域中：

```javascript
self.provisaAuth = { baseUrl: "", role: "analyst_eu", bearer: "<token>", org: null };
```

对于页面自身的源，`baseUrl` 为空。客户端每次请求都会读取 `provisaAuth`，因此轮换后的令牌无需重启即可生效。加载了 `pyarrow` 时结果以 Arrow 返回；否则以 JSON 返回。Cypher 语句总是以 JSON 返回。`query()` 是阻塞调用，Web Worker（笔记本内核运行的地方）可以这样做；在页面主线程上它会抛出错误，应改用 `await provisa_client.aquery(...)`。

### 从 GraphQL、SQL 和 Cypher 得到 DataFrame {: #dataframes-from-graphql-sql-and-cypher }

`query_df()` 接受这三种查询语言，并返回 pandas DataFrame。

```python
# GraphQL — first root field is extracted automatically
df = client.query_df("{ orders { id amount region } }")

# SQL
df = client.query_df("SELECT id, amount, region FROM orders WHERE region = 'west'")

# Cypher
df = client.query_df("MATCH (o:Order) RETURN o.id, o.amount, o.region")
```

GraphQL 响应把数据放在一个根字段名下；`query_df()` 会将其提取出来。SQL 和 Cypher 响应带有服务器给出的明确列名，直接映射。

### 大批量读取用 Arrow Flight {: #arrow-flight-for-large-pulls }

`flight_df()` 以 Arrow 记录批次流式传输数据，而不是反序列化 JSON。对于宽表或超过几十万行的结果集，它更快，占用的内存更少。

```python
df = client.flight_df("SELECT * FROM events")
```

对于 SQL 或 GraphQL 查询，Arrow 会保留列类型。整数仍是整数，时间戳仍是时间戳，而 JSON 做不到这一点。在意模式时，单凭这一点就该优先选择 Flight。Cypher 结果有自己的列类型：参见[通过 Arrow Flight 导出大型 Cypher 结果](cypher-over-flight.md#what-each-value-looks-like-in-arrow)。

Flight 默认连接 8815 端口。如果服务器使用其他端口，请向 `ProvisaClient` 构造函数传入 `flight_port=`。

### 通过 SQLAlchemy 方言使用 `pandas.read_sql` {: #pandasread_sql-through-the-sqlalchemy-dialect }

把 `sqlalchemy` 扩展安装到内核中：

```python
%pip install "provisa-client[sqlalchemy]"
```

然后用 `provisa+http://` URL 构建一个 engine。从环境变量读取凭据，这样它们永远不会出现在你的笔记本里。

```python
import os
import pandas as pd
from sqlalchemy import create_engine

host = os.environ["PROVISA_HOST"]       # e.g. "localhost:8001"
user = os.environ["PROVISA_USER"]
pwd  = os.environ["PROVISA_PASSWORD"]

engine = create_engine(f"provisa+http://{user}:{pwd}@{host}")

df = pd.read_sql("SELECT id, amount FROM orders", engine)
```

该方言只把用户名和密码向 `/auth/login` 发送一次，并在 engine 的整个生命周期内持有得到的令牌。凭据不会随每次查询重复发送。

---

## DB-API 2.0

标准 [PEP 249](https://peps.python.org/pep-0249/) 接口。可与任何接受 DB-API 连接的工具配合使用。

```python
from provisa_client import connect

conn = connect(
    "http://localhost:8001",
    username="alice",
    password="secret",
    role="analyst",     # optional; omit to run as the role the login returns
)
```

`connect` 把用户名和密码发送到 `/auth/login`，并持有返回的 `access_token`，所以连接携带的是真正的凭据。`role` 用于*请求*某个角色，只有当身份被分配了该角色时服务器才会采纳。省略时，连接以登录解析出的角色运行。

### 执行查询 {: #executing-queries }

游标接受 GraphQL 或 SQL，并自动识别收到的是哪一种。

```python
cur = conn.cursor()

# GraphQL
cur.execute("{ orders { id amount region } }")
rows = cur.fetchall()           # list of tuples
one  = cur.fetchone()           # single tuple or None
many = cur.fetchmany(size=50)   # up to N tuples

# SQL (routed through Stage 2 governance)
cur.execute("SELECT id, amount FROM orders WHERE region = 'west'")
rows = cur.fetchall()
```

### 列元数据 {: #column-metadata }

```python
cur.execute("{ orders { id amount } }")
print(cur.description)
# [('id', None, ...), ('amount', None, ...)]
print(cur.rowcount)
```

### 命名参数 {: #named-parameters }

```python
cur.execute(
    "SELECT * FROM orders WHERE region = :region",
    {"region": "west"},
)
```

### 上下文管理器 {: #context-managers }

```python
with connect("http://localhost:8001", username="alice", password="secret") as conn:
    with conn.cursor() as cur:
        cur.execute("{ orders { id amount } }")
        print(cur.fetchall())
```

---

## SQLAlchemy 方言 {: #sqlalchemy-dialect }

```bash
pip install "provisa-client[sqlalchemy]"
```

URL 方案：`provisa+http://` 或 `provisa+https://`

```python
from sqlalchemy import create_engine, text

engine = create_engine("provisa+http://alice:secret@localhost:8001")

with engine.connect() as conn:
    result = conn.execute(text("{ orders { id amount region } }"))
    for row in result:
        print(row)
```

### 配合 pandas 使用 {: #with-pandas }

```python
import pandas as pd

df = pd.read_sql("{ orders { id amount } }", engine)
```

### URL 参数 {: #url-parameters }

| 参数 | 说明 | 默认值 |
| ----------- | ------------- | --------- |
| `role` | 要请求的角色；由服务端校验 | 登录所解析出的角色 |

```python
engine = create_engine(
    "provisa+http://alice:secret@localhost:8001?role=analyst"
)
```

### 架构自省 {: #schema-introspection }

方言反映提供给你的角色的目录，以连接的用户、角色和组织身份从 `GET /data/catalog` 读取。每个域是一个模式，每张表都位于其中之一：`get_schema_names()` 列出各个域，`get_table_names(schema="shop")` 按 SQL 名称列出该域的表，`get_columns("orders", schema="shop")` 给出每列的类型、可空性和描述。未指定模式时，`get_table_names()` 不列出任何表。未知的表会抛出 `NoSuchTableError`；服务器拒绝的目录会抛出错误。

---

## ADBC

基于 Arrow Flight 的 Arrow Database Connectivity。它直接返回 `pyarrow.Table`，无需 JSON 反序列化。

```bash
pip install "provisa-client[adbc]"
```

```python
from provisa_client.adbc import adbc_connect

conn = adbc_connect(
    "http://localhost:8001",
    user="alice",
    password="secret",
    role="analyst",   # optional; server validates the requested role
    port=8815,        # Arrow Flight port
)
```

`adbc_connect` 先通过 HTTP 登录，并把得到的令牌放进每张 Flight 票据，所以 Flight 服务器认证连接的方式与 REST 接口相同。`role` 参数是一个请求，服务器会依据身份的分配对其校验。它永远不会变成身份本身。

### 以 Arrow Table 形式获取 {: #fetch-as-arrow-table }

```python
with conn.cursor() as cur:
    cur.execute("{ orders { id amount region } }")
    table = cur.fetch_arrow_table()   # pyarrow.Table
    df = table.to_pandas()
```

### 以元组形式获取 {: #fetch-as-tuples }

```python
with conn.cursor() as cur:
    cur.execute("{ orders { id amount } }")
    rows = cur.fetchall()    # list of tuples
    one  = cur.fetchone()    # single tuple or None
```

### 列元数据 {: #column-metadata_1 }

```python
cur.execute("{ orders { id amount } }")
print(cur.description)
# [('id', None, ...), ('amount', None, ...)]
```

### 上下文管理器 {: #context-manager }

```python
with adbc_connect("http://localhost:8001", user="alice", password="secret") as conn:
    with conn.cursor() as cur:
        cur.execute("{ orders { id amount } }")
        table = cur.fetch_arrow_table()
```

ADBC 默认连接到 8815 端口的 Flight 服务器。传入 `port=` 可连接到绑定在非默认端口的 Flight 服务器。它像 `ProvisaClient` 一样根据 URL 决定是否使用 TLS，并支持同样的 `flight_tls=` 覆盖：参见[通过 TLS 使用 Flight](#flight-over-tls)。
