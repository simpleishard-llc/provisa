# CLI 参考 {: #cli-reference }

`provisa` 命令是通过 pip 安装的嵌入式层级的唯一入口。它启动运行时、管理许可证、触发元数据发布、部署模型、以实例支持的任何语言查询它，并控制维护横幅。你不需要 Docker、Node 或任何外部服务。

Provisa 已发布在 PyPI 上。使用 `embedded` extra 安装它，该 extra 还会引入离线 DuckDB 扩展
和嵌入式 PostgreSQL 模型存储：

```bash
pip install 'provisa[embedded]'
```

在 Linux 上，还需添加 PyTorch 的 CPU 索引：

```bash
pip install 'provisa[embedded]' \
  --extra-index-url https://download.pytorch.org/whl/cpu
```

使用 uv 或 Poetry 时，像添加其他 PyPI 包一样添加 `provisa[embedded]`（`uv add 'provisa[embedded]'`、
`poetry add 'provisa[embedded]'`）。在 Linux 上，从 PyTorch 的 CPU 索引获取 torch。使用 uv 时，还要将
`torch` 添加为直接依赖，因为 uv 只对直接依赖应用来源设置：

```toml
[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true

[tool.uv.sources]
torch = [{ index = "pytorch-cpu", marker = "sys_platform == 'linux'" }]
```

该 extra 带有默认嵌入模型所用的嵌入库（基于纯 CPU 版 PyTorch 的 sentence-transformers），每个安装程序都是如此。PyPI 上的 Linux 版 PyTorch wheel 是 CUDA 构建，会引入约 2.5 GB Provisa 从不加载的 GPU 库；CPU 索引可避免这一点。PyPI 上的 macOS 和 Windows wheel 本来就是纯 CPU 版，所以那里用普通命令即可。

嵌入库会使安装增加约 700 MB，其中大部分是 PyTorch。默认模型本身（约 180 MB）在首次使用时从 Hugging Face hub 下载。在防火墙之后，请用 `embedding.hub_endpoint` 设置将该下载指向镜像；参见 [Runtime Settings](admin.md#runtime-settings)。

**平台要求。** `provisa run` 需要 Python 3.12 以及具有 pgserver wheel 的平台：
linux x86_64、macOS 或 Windows x86_64。Linux aarch64 既没有 pgserver wheel 也没有源码分发包，
因此嵌入式层无法在该平台上运行。在 aarch64 上请使用容器层级。

---

## 共享选项 {: #shared-options }

多个子命令会调用 Provisa HTTP API。它们共享三个标志和两个环境
变量。

| 标志 | 默认值 | 环境变量回退 |
| --- | --- | --- |
| `--api <url>` | `http://127.0.0.1:8000` | `PROVISA_API_URL` |
| `--token <token>` | _（无）_ | `PROVISA_API_TOKEN` |
| `--timeout <seconds>` | 300（`maintenance` 为 30） | _（无）_ |

`--api` 是正在运行的 Provisa 实例的基础 URL。在多租户模式下，主机名指定组织，所以 `https://acme.provisa.org` 会路由到 acme 的租户。`--token` 是 Bearer 令牌。它为空时不发送 `Authorization` 请求头，这正是未启用认证的部署所需要的。

在你的 CI 环境中同时设置这两个变量，以避免每次调用都重复输入：

```bash
export PROVISA_API_URL=https://acme.provisa.org
export PROVISA_API_TOKEN=<token>
```

接受这些标志的子命令：`api`、`query`、`explain`、`metadata export`、每个 `env` 子命令（`list`、`show`、`create`、`delete`、`bind`、`diff`、`merge`、`deploy`、`revert`、`redo`、`fetch`、`push`、`pull`）、`maintenance on`、`maintenance off`、`maintenance status`。

---

## start-ui-install.sh --faulthandler {: #start-ui-installsh-faulthandler }

`./start-ui-install.sh --faulthandler` 会以 `PYTHONFAULTHANDLER=1` 运行后端，并在后端进程及其重载子进程中注册 `SIGUSR1`。当后端挂起时，`kill -USR1 <pid>` 会把每个线程的堆栈写入后端日志（日志目录中的 `backend.log`），而进程继续运行。启动时，脚本会打印后端 pid 和该命令。重载子进程启动时会把自己的 pid 打印到日志中。不带该标志时没有任何变化。它可与其他标志组合，例如 `--demo --faulthandler`。

---

## provisa run

在单个进程中启动嵌入式 Provisa 系统：API 服务器，以及提供界面静态文件和代理的服务器。不涉及 Docker、Node 或外部服务。

```
provisa run [--demo] [--host HOST] [--api-port PORT] [--ui-port PORT]
            [--no-browser] [--reset] [--data-dir DIR]
```

### 标志 {: #flags }

| 标志 | 默认值 | 说明 |
| --- | --- | --- |
| `--demo` | 关闭 | 加载内置演示，带有通过嵌入式 SQLite 提供的 pet-store 和 shelter 示例域 |
| `--host` | `127.0.0.1` | 两个服务器的绑定地址 |
| `--api-port` | `8000` | API 服务器端口 |
| `--ui-port` | `3000` | UI 静态/代理服务器端口 |
| `--no-browser` | 关闭 | UI 就绪时跳过打开浏览器；仍会打印 URL |
| `--reset` | 关闭 | 在启动前删除并重建嵌入式模型存储；在 Provisa 升级后如果启动报告架构不匹配，请使用此选项 |
| `--data-dir` | `~/.provisa/native` | 保存嵌入式 PostgreSQL 集群和 DuckDB 扩展缓存的目录 |
| `--mode` | `every` | 进程模式：`every` 处理请求并运行后台工作；`query` 只处理请求；`coordinator` 只运行后台工作。参见[如何扩展](how-to-scale.md) |
| `--region` | _（无）_ | 该节点所服务的平台区域。平台声明了区域时必填；未声明任何区域时会被拒绝。通过 `PROVISA_REGION` 设置 |

### 环境变量 {: #environment-variables }

`provisa run` 在启动 HTTP 服务器之前会读取若干附加变量。
设置它们可覆盖 `load_profile("native", ...)` 原本会应用的默认值。

| 变量 | 作用 |
| --- | --- |
| `TRINO_HOST` / `TRINO_PORT` | 用客户提供的 Trino 协调器替换嵌入式 DuckDB 引擎 |
| `PROVISA_ENGINE_URL` | 指向外部联邦引擎的另一种方式 |
| `PROVISA_CONFIG` | 要加载的配置文件；`--demo` 会将其设置为内置演示配置 |
| `PROVISA_DEMO` | 由 `--demo` 设置为 `1`；将会话标记为演示运行 |
| `PROVISA_DEMO_DIR` | 演示示例数据目录的路径；由 `--demo` 设置 |
| `PROVISA_DUCKDB_EXT_DIR` | 预先准备好的 DuckDB 扩展目录；首次启动时由 `python -m provisa.runtime_deps.stage_assets` 填充；在源码检出中，缺失则表示使用 DuckDB 的每用户目录，由 `scripts/stage_duckdb_extensions.py` 填充。运行时不下载任何内容 |
| `PROVISA_MODE` | 该节点的进程模式：`every`、`query` 或 `coordinator`。由 `--mode` 自动设置；对于绕过 CLI 的容器或虚拟机启动，请直接设置它 |
| `PROVISA_REGION` | 该节点的平台区域。由 `--region` 自动设置；规则相同 |

### 启动顺序 {: #startup-sequence }

1. 平台检查——如果 Python 不受支持或缺少 pgserver，则以明确的信息中止。
2. `--reset`（如果请求）——删除嵌入式 PostgreSQL 集群；它会在下一步重建。
3. 演示配置（如果指定 `--demo`）——设置 `PROVISA_CONFIG` 和 `PROVISA_DEMO_DIR`。
4. 嵌入式环境——启动 PostgreSQL 模型存储，解析其套接字 URL，并在安装了
   `provisa-duckdb-ext` 时预先准备离线 DuckDB 扩展。
5. 架构漂移检查——扫描实时模型存储以查找缺失的列。如果发现任何缺失，
   会打印 `--reset` 提示并以退出码 1 退出。V1 没有迁移；较新版本中新增的列
   需要重置。
6. 两个服务器并发启动。就绪通知器轮询 `GET /ready`（而不是 `/health`，因为 `/ready` 终结点确认存储已连接且引擎已预热），并在其返回 200 时打开浏览器。

### 退出码 {: #exit-codes }

| 代码 | 含义 |
| --- | --- |
| 0 | 正常关闭（Ctrl-C） |
| 1 | 启动错误（平台检查失败、演示配置缺失、检测到架构漂移） |

### 示例 {: #example }

```bash
# Start with the demo data
provisa run --demo

# Start on non-default ports, no browser
provisa run --api-port 8080 --ui-port 4000 --no-browser

# Upgrade: reset the model store first, then start
provisa run --reset

# Point at an external Trino cluster instead of the embedded DuckDB engine
TRINO_HOST=trino.internal TRINO_PORT=8080 provisa run

# Run as a query node in a scaled deployment
provisa run --mode query

# Run as a coordinator node
provisa run --mode coordinator

# Query node in a regional deployment
provisa run --mode query --region us-east-1
```

---

## provisa license apply

离线验证并安装许可证文件。该文件是由
provisa.dev 颁发的 `license.json`。

```
provisa license apply <file>
```

| 参数 | 说明 |
| --- | --- |
| `file` | 许可证文件的路径；会应用 `~` 展开 |

退出码 0 表示许可证有效且已安装。退出码 1 表示许可证被拒绝；
原因会打印到 stderr。

```bash
provisa license apply ~/Downloads/license.json
```

---

## provisa license status

显示机器 ID、试用状态、经过天数以及许可证有效性。

```
provisa license status
```

没有标志。打印五行（机器 ID、首次记录日期、已过天数、试用状态和许可证状态），并以 0 退出。

```
Machine ID:   a1b2c3d4e5f6...
First seen:   2026-07-01
Elapsed:      83.0 days
Trial:        active
Licensed:     no (no license installed)
```

---

## provisa metadata export

触发正在运行的服务器按需发布元数据。该命令向 `POST /admin/syncing/publish` 发送请求，也就是 Context 同步页面上 **Publish now** 所运行的发布，面向其方向包含导出的每个条目，所以两条路径发送的是同一份完整快照。

```
provisa metadata export [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| 标志 | 默认值 | 说明 |
| --- | --- | --- |
| `--api` | `$PROVISA_API_URL`，其次是 `http://127.0.0.1:8000` | 在多租户模式下，主机名标识组织 |
| `--token` | `$PROVISA_API_TOKEN` | 持有 `org_settings` 的身份的 Bearer 令牌；在未启用身份验证的部署中可省略 |
| `--timeout` | `300` | 放弃 HTTP 调用前等待的秒数 |

| 退出码 | 含义 |
| --- | --- |
| 0 | 每项资产都已发布 |
| 1 | 部分发布或连接失败；逐项资产的错误会打印到 stderr |

```bash
provisa metadata export \
  --api  https://acme.provisa.org \
  --token "$PROVISA_API_TOKEN"

# Cron example — daily at 06:00
# 0 6 * * *  provisa metadata export --api https://acme.provisa.org >> /var/log/provisa-export.log 2>&1
```

完整的配置参考见 [元数据导出](metadata-export.md#from-the-command-line)，涵盖提供方、凭据、`reconcile_cron` 以及快照内容。

---

## provisa api {: #provisa-api }

调用正在运行的实例上的任何端点。一个通用命令涵盖 API 提供的每条路由，无需为每个功能编写代码。服务器的检查对它的适用方式与对任何其他调用者相同。

```
provisa api METHOD PATH [--data BODY] [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| 参数 / 标志 | 说明 |
| --- | --- |
| `METHOD` | `GET`、`POST`、`PUT`、`PATCH`、`DELETE` 之一 |
| `PATH` | 实例上的路径，包括任何查询字符串；实例的基础 URL 会被添加在前面 |
| `--data` | JSON 请求体。直接传入文本，`@file` 表示读取文件，`@-` 表示读取 stdin |
| `--api` | 参见[共享选项](#shared-options) |
| `--token` | Bearer 令牌；默认为 `$PROVISA_API_TOKEN` |
| `--timeout` | 默认 30 秒 |

标准输出就是响应体，逐字节一致，被拒绝和成功时都是如此，因此可以读到拒绝的错误代码。HTTP 状态不会回显，除非是错误，此时会向 stderr 打印 `HTTP <status>`。

| 退出码 | 含义 |
| --- | --- |
| 0 | 实例以成功状态应答 |
| 1 | 实例以错误状态应答，或无法连接 |
| 2 | 用法错误；没有发出任何调用 |

```bash
# Read the acting org's settings
provisa api GET /admin/settings \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# Apply a config update from a file
provisa api PUT /admin/config \
  --data @./config/provisa.yaml \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# Trigger a metadata publish and pipe the JSON response through jq
provisa api POST /admin/syncing/publish \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN" | jq .
```

---

## provisa query {: #provisa-query }

向正在运行的实例发送任何语言的语句并读取应答。它经过客户端使用的同一个终结点（通过 HTTP 或 pgwire 的 SQL、GraphQL、通过 Bolt 的 Cypher、SPARQL、Arrow Flight、gRPC、REST 或 MCP），因此角色的权利、行规则、脱敏和拒绝都由服务器决定。

没有交互模式。SQL 请用 psql 通过 pgwire，Cypher 请用 cypher-shell 通过 Bolt。

```
provisa query LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
              --role ROLE [--org ORG] [--expect-refused CODE]
              [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

| 参数 / 标志 | 说明 |
| --- | --- |
| `LANGUAGE` | `sql`、`graphql`、`cypher`、`sparql`、`grpc`、`rest`、`mcp` 之一 |
| `STATEMENT` | 语句文本（`sql`、`graphql`、`cypher`、`sparql`）、gRPC 类型名（`grpc`）、路径和查询字符串（`rest`）或工具名称（`mcp`）。传入 `-` 表示从 stdin 读取 |
| `--file` | 改为从此文件读取语句 |
| `--arguments` | 一个 JSON 对象：GraphQL 变量、Cypher 参数、gRPC 请求体或 MCP 工具参数 |
| `--role` | 必填。语句所用的角色；设置 `X-Provisa-Role` |
| `--org` | 组织；设置 `X-Org-Provisa` |
| `--expect-refused CODE` | 仅当语句被此精确错误代码拒绝时才以 0 退出 |
| `--api` | 参见[共享选项](#shared-options) |
| `--token` | Bearer 令牌；默认为 `$PROVISA_API_TOKEN` |
| `--mcp-url` | MCP 终结点；默认为 `$PROVISA_MCP_URL` |
| `--timeout` | 默认 300 秒 |

标准输出是一个 JSON 文档，键已排序。stderr 带有状态行（`refused: <code>: <detail>` 或 `failed: <code>: <detail>`）。

| 退出码 | 含义 |
| --- | --- |
| 0 | 已应答，或被 `--expect-refused` 所指名的代码拒绝 |
| 1 | 被拒绝：实例拒绝了该语句（HTTP 4xx） |
| 2 | 用法错误 |
| 3 | 未满足 `--expect-refused`：语句被应答，或因另一个代码被拒绝 |
| 4 | 失败：无法连接到该实例，或它以 5xx 应答 |

`--expect-refused` 请传入完整的错误代码。写错的语句同样会被拒绝，而不带代码的断言会在它上面通过。

```bash
# Run a SQL query as the analyst role
provisa query sql "SELECT id, name FROM customers LIMIT 5" \
  --role analyst --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# GraphQL query with variables
provisa query graphql 'query GetOrders($limit: Int) { orders(limit: {value: $limit}) { id } }' \
  --arguments '{"limit": 10}' \
  --role analyst

# Cypher query from a file
provisa query cypher --file queries/find_account.cypher \
  --arguments '{"id": "acct_42"}' \
  --role analyst

# Assert that a restricted role is refused on a column it cannot see
provisa query sql "SELECT ssn FROM customers LIMIT 1" \
  --role viewer \
  --expect-refused governance.column_not_visible

# MCP tool call
provisa query mcp list_tables \
  --role analyst --mcp-url "$PROVISA_MCP_URL"
```

---

## provisa explain {: #provisa-explain }

显示任何语言的语句所生成的 SQL。`query` 的所有标志同样适用；服务器会执行每个编译和治理步骤，然后返回计划，而不是执行它。

```
provisa explain LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
                --role ROLE [--org ORG]
                [--analyze] [--expect-refused CODE]
                [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

`--analyze` 标志会运行该语句，并在计划之外报告真实耗时。不带它时，不会执行任何内容。

标准输出是一个 JSON 文档，包含：

| 键 | 内容 |
| --- | --- |
| `semantic` | 编译器解析出的语句，视图已展开 |
| `governed` | 应用治理规则之后的语句 |
| `optimized` | 优化器之后的语句，以及触发的规则 |
| `route` | 由哪个引擎执行它，以及原因 |
| `native` | 以目标引擎的 SQL 方言表示的语句 |
| `engine_plan` | 引擎自己的查询计划（可用时） |
| `timings` | 真实的执行耗时（仅 `--analyze`） |

角色无权运行的语句会打印拒绝信息并以 1 退出。

退出码与 `provisa query` 相同。

```bash
# See the SQL an analyst's GraphQL query becomes
provisa explain graphql \
  'query { orders { id customer { name } } }' \
  --role analyst

# Check what SQL a Cypher path produces, then run it and time it
provisa explain cypher \
  "MATCH (c:Customer)-[:PLACED]->(o:Order) RETURN c.name, count(o)" \
  --role analyst --analyze
```

---

## provisa env

针对正在运行的 Provisa 执行环境生命周期。每个子命令都是界面所发起的同一个管理 API
调用；CLI 不做任何决定。副本携带内容的清单、合并与移除规则、绑定、保护以及调用方的权利
都属于服务器，因此无论以何种方式调用该操作，它们都同样适用。

```
provisa env {list,show,create,delete,bind,diff,merge,deploy,revert,redo,fetch,push,pull} --org ORG ...
```

### 每个子命令都接受的标志 {: #flags-every-subcommand-takes }

| 标志 | 必填 | 说明 |
| --- | --- | --- |
| `--org` | 是 | 环境所属的组织 |
| `--json` | 否 | 以 JSON 打印 API 响应，供脚本使用 |
| `--api` | 否 | 参见[共享选项](#shared-options) |
| `--token` | 否 | 获准执行该操作的身份的 Bearer 令牌 |
| `--timeout` | 否 | 秒；默认 300 |

作用于单个环境的子命令还接受 `--env ENV`（必填）。`list`、`diff`、
`merge` 和 `fetch` 不接受；`diff` 和 `merge` 用 `--from` 和 `--into` 指定它们的环境。

### 退出码 {: #exit-codes_1 }

| 代码 | 含义 |
| --- | --- |
| 0 | 完成，或未应用任何内容的试运行 |
| 1 | 被拒绝。拒绝规则的代码以 `refused (<code>): <detail>` 打印到 stderr；使用 `--json` 时为 stdout 上的 `{"refused": {...}}` |
| 2 | 已提议，未应用：目标环境受保护，变更正在等待批准 |

退出码 2 是有意为之。把等待中的批准当作已发出的部署的流水线
会出错。

### provisa env list

列出组织的各个环境，以及每个环境的状态和所在的构建。状态为 `absent`、`present, inert`（模型已存在，但没有绑定任何数据源）或 `ready`，后者附有已绑定的数据源数量。除共用标志外没有其他标志。

```
provisa env list --org ORG [--json]
```

### provisa env show

显示一个环境、它的状态及其当前构建。如果 环境不存在，以 1 和 `environments.unknown` 退出。

```
provisa env show --org ORG --env ENV [--json]
```

### provisa env create

创建一个持有另一个环境模型的环境，其数据在创建时选定。由 API
决定调用方可以做出哪些选择。

```
provisa env create --org ORG --env NAME --data-mode MODE
                   [--from SOURCE] [--mutation-handling HANDLING] [--expires-at ISO8601]
```

| 标志 | 必填 | 说明 |
| --- | --- | --- |
| `--env` | 是 | 新环境的名称 |
| `--from` | 否 | 作为起点的环境；默认 `prod` |
| `--data-mode` | 是 | `inherit`、`unbound`、`test_fake` 或 `test_synthetic`：按原样复制 `--from` 环境中的连接、在绑定自己的连接之前没有连接，或测试数据 |
| `--mutation-handling` | 否 | `refused`、`reversible` 或 `direct`；默认 `refused` |
| `--expires-at` | 否 | ISO-8601 时刻，此后环境被移除 |

```bash
provisa env create --org acme --env feature-x --from prod --data-mode test_fake
```

### provisa env delete

停用一个环境。只有点名时才删除其分支。

```
provisa env delete --org ORG --env ENV [--delete-branch] [--delete-remote-branch]
```

| 标志 | 说明 |
| --- | --- |
| `--delete-branch` | 同时删除其分支 |
| `--delete-remote-branch` | 同时删除其在远程仓库上的分支 |

### provisa env bind

设置环境的某个数据源连接到哪里。绑定立即生效，该身份需要 `environment_data` 能力。

```
provisa env bind --org ORG --env ENV --source SOURCE --binding {own,copied,unbound}
                 [--host HOST] [--port PORT] [--database DATABASE] [--username USERNAME]
                 [--path PATH] [--password-env VAR]
```

| 标志 | 必需 | 说明 |
| --- | --- | --- |
| `--env` | 是 | 要绑定其数据源的环境。`prod` 会被拒绝，代码为 `environments.prod_immutable` |
| `--source` | 是 | 要绑定的数据源的 id |
| `--binding` | 是 | `own` 给环境自己的连接，`copied` 再次复制父环境的连接，`unbound` 让该数据源没有连接 |
| `--host` | 否 | 环境自己的连接的主机 |
| `--port` | 否 | 环境自己的连接的端口，为整数 |
| `--database` | 否 | 环境自己的连接的数据库 |
| `--username` | 否 | 环境自己的连接的用户 |
| `--path` | 否 | 环境自己的连接的文件路径，用于文件数据源 |
| `--password-env VAR` | 否 | 保存密码的环境变量的名称 |

连接标志和 `--password-env` 与 `--binding own` 一起使用。请给出完整的连接：不会从该数据源原有的连接中取用任何内容，因此省略的标志会存储为空。如果连接缺少该数据源类型所需的内容，会以 `environments.data_refused` 被拒绝并指明缺少什么，数据源则保留原有的绑定。例如，PostgreSQL 数据源需要 `--host`、`--port` 和 `--database`。有些类型需要这里没有标志的设置，例如 Databricks 仓库的 HTTP 路径或 REST API 的注册。请在环境的 Sources 页面编辑这些数据源。

在 `copied` 或 `unbound` 时发送连接标志或 `--password-env`，会以 `environments.data_refused` 被拒绝。由于 `copied` 会显示父环境的真实行，该身份还必须被允许在那里读取它们。

没有 `--password` 标志，因为主机上的任何进程都可以读取命令的参数。请把密码放入环境变量，并传入该变量的名称。如果该变量未设置或为空，命令会在调用 API 之前以 1 退出。每次 `own` 绑定都会替换已存储的密码，因此每当连接需要密码时都要传入 `--password-env`；不传时，存储的密码为空。

| 退出代码 | 含义 |
| --- | --- |
| 0 | 已绑定 |
| 1 | 被 API 拒绝，或 `--password-env` 所指的变量未设置或为空 |
| 2 | 用法错误，例如缺少标志或未知的 `--binding`；没有进行调用 |

```bash
# STAGING_DB_PASSWORD is set by the CI secret store
provisa env bind --org acme --env staging --source orders --binding own \
  --host db.staging.internal --port 5432 --database orders --username app \
  --password-env STAGING_DB_PASSWORD

# Copy the parent's connection again
provisa env bind --org acme --env staging --source orders --binding copied
```

### provisa env diff

报告将一个环境合并到另一个环境会做什么。它是 `merge-preview` 的 GET，因此
它不能写入；把它交给不应更改任何内容的运行器。

```
provisa env diff --org ORG --from SOURCE --into TARGET [--removals] [--select PATH ...]
```

| 标志 | 必填 | 说明 |
| --- | --- | --- |
| `--from` | 是 | 合并来源环境 |
| `--into` | 是 | 合并目标环境 |
| `--removals` | 否 | 同时从目标中移除来源已不再持有的内容 |
| `--select PATH` | 否 | 将合并限制为该对象，按其在模型中的路径（`metrics/revenue.yaml`）；重复以添加其他对象。它所需而目标缺少的内容随之带入并列出 |

### provisa env merge

按身份将一个环境合并到另一个环境。

```
provisa env merge --org ORG --from SOURCE --into TARGET
                  [--removals] [--select PATH ...] [--dry-run] [--message MSG]
                  [--retire-source] [--retire-remote]
```

| 标志 | 必填 | 说明 |
| --- | --- | --- |
| `--from` | 是 | 合并来源环境 |
| `--into` | 是 | 合并目标环境 |
| `--removals` | 否 | 同时从目标中移除来源已不再持有的内容 |
| `--select PATH` | 否 | 将合并限制为该对象，按其在模型中的路径（`metrics/revenue.yaml`）；重复以添加其他对象。它所需而目标缺少的内容随之带入并列出 |
| `--dry-run` | 否 | 打印合并报告，不应用任何内容 |
| `--message` | 否 | 合并做了什么；应用时必填 |
| `--retire-source` | 否 | 当来源的工作已进入目标时移除来源 |
| `--retire-remote` | 否 | 配合 `--retire-source`，同时删除来源在远程仓库上的分支 |

### provisa env deploy

将某个 git 引用处的模型部署到环境中，使该树成为环境的当前模型
。这是部署流水线运行的命令；部署始终是
针对指定控制平面、带身份的调用。

```
provisa env deploy --org ORG --env ENV --ref REF [--dry-run] [--message MSG]
```

| 标志 | 必填 | 说明 |
| --- | --- | --- |
| `--env` | 是 | 将持有所部署模型的环境 |
| `--ref` | 是 | 组织仓库中的分支或提交 |
| `--dry-run` | 否 | 报告部署会做什么；不应用任何内容 |
| `--message` | 否 | 目标受保护时随批准请求携带的说明 |

加载到已有环境中时绝不应用角色。没有 `--seed`：API 以
`environments.seed_only_at_creation` 拒绝 seed。

```bash
# Fetch remote branches, then deploy
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

provisa env deploy \
  --org acme --env prod --ref "origin/main" \
  --message "release: $GIT_COMMIT_MSG" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

### provisa env revert

将环境回退到之前的构建。不带 `--to` 时，它在环境自己的历史中
后退一个提交。带 `--to` 时，它就是对该构建的普通部署。

```
provisa env revert --org ORG --env ENV [--to BUILD] [--message MSG]
```

| 标志 | 必填 | 说明 |
| --- | --- | --- |
| `--env` | 是 | 要回退的环境 |
| `--to` | 否 | 要部署的构建；默认为当前构建之前的那个 |
| `--message` | 否 | 随批准请求携带的说明 |

### provisa env redo

再次前进到回退所离开的构建。

```
provisa env redo --org ORG --env ENV
```

### provisa env fetch

将组织的远程分支拉取到其 Provisa 仓库中。当你想指定 `origin/<branch>` 时，
在部署之前运行它。Provisa 从不按计时器运行它。

```
provisa env fetch --org ORG
```

每拉取一个分支打印一行，`origin/<name>  <sha12>`。

```bash
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# origin/main  a1b2c3d4e5f6
# origin/dev   9f8e7d6c5b4a
```

### provisa env push

将环境的分支发送到组织的远程仓库。没有可发送的内容时
打印 `nothing to send`。

```
provisa env push --org ORG --env ENV
```

### provisa env pull

应用远程仓库为某个环境持有的内容。没有可应用的内容时打印
`<env> already holds what the remote does`。退出码 2 的含义与
deploy 相同。

```
provisa env pull --org ORG --env ENV
```

关于环境类别、保护规则、合并报告以及
批准生命周期的完整说明，请参阅[环境](environments.md#the-env-cli-commands)。

---

## provisa maintenance on

在部署上升起计划维护横幅。在会让数据平面停机的计划工作之前运行它。切换 `var.engine_cluster_mode` 就是一例，因为它会替换引擎集群及其上的每个分片。

```
provisa maintenance on [--message MSG] [--ends-at ISO8601]
                       [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| 标志 | 说明 |
| --- | --- |
| `--message` | 覆盖部署环境的标准措辞；默认使用服务器的标准信息 |
| `--ends-at` | 预计工作结束的 ISO-8601 时间点，例如 `2026-08-14T22:30:00Z`；默认无预估值 |
| `--api` | 参见[共享选项](#shared-options) |
| `--token` | 持有 `platform_settings` 的身份的 Bearer 令牌 |
| `--timeout` | 默认 30 秒 |

打印结果横幅状态并以退出码 0 退出。在 HTTP 或连接失败时抛出 `SystemExit`。

```bash
provisa maintenance on \
  --message "Engine cluster rolling upgrade" \
  --ends-at "2026-09-22T03:00:00Z" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

---

## provisa maintenance off

在工作完成后清除维护横幅。

```
provisa maintenance off [--api URL] [--token TOKEN] [--timeout SECONDS]
```

打印结果横幅状态（active: false）并以退出码 0 退出。

```bash
provisa maintenance off --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# Maintenance notice: OFF
```

---

## provisa maintenance status

在不改变维护横幅的情况下显示其当前状态。

```
provisa maintenance status [--api URL] [--token TOKEN] [--timeout SECONDS]
```

打印横幅状态并以退出码 0 退出。

```
Maintenance notice: ON
  Message:  Engine cluster rolling upgrade
  Since:    2026-09-22T01:15:00Z
  Ends at:  2026-09-22T03:00:00Z
```

---

## 快速参考 {: #quick-reference }

| 命令 | 作用 |
|---|---|
| `provisa run` | 启动嵌入式 API + UI |
| `provisa run --demo` | 使用 pet-store / shelter 示例数据启动 |
| `provisa run --reset` | 在启动前重建模型存储 |
| `provisa run --mode query` | 作为仅查询节点启动（扩展部署） |
| `provisa run --mode coordinator` | 作为仅后台工作节点启动（扩展部署） |
| `provisa run --mode query --region REGION` | 作为指定区域中的查询节点启动 |
| `provisa license apply <file>` | 离线安装许可证文件 |
| `provisa license status` | 显示机器 ID 及试用/许可证状态 |
| `provisa metadata export` | 按需发布元数据快照 |
| `provisa api METHOD PATH` | 调用正在运行的实例上的任何端点 |
| `provisa query LANG STATEMENT --role ROLE` | 像客户端一样运行一条语句 |
| `provisa explain LANG STATEMENT --role ROLE` | 显示语句所生成的 SQL |
| `provisa explain LANG STATEMENT --role ROLE --analyze` | 显示计划并计时 |
| `provisa env list --org ORG` | 列出组织的环境及其构建 |
| `provisa env show --org ORG --env ENV` | 显示一个环境 |
| `provisa env create --org ORG --env ENV --data-mode MODE` | 从另一个环境创建环境 |
| `provisa env delete --org ORG --env ENV` | 停用一个环境 |
| `provisa env bind --org ORG --env ENV --source SOURCE --binding BINDING` | 绑定环境的某个数据源 |
| `provisa env diff --org ORG --from A --into B` | 预览合并（只读） |
| `provisa env merge --org ORG --from A --into B` | 将一个环境合并到另一个环境 |
| `provisa env deploy --org ORG --env ENV --ref REF` | 将引用部署到环境中 |
| `provisa env revert --org ORG --env ENV [--to BUILD]` | 后退一个提交，或部署某个构建 |
| `provisa env redo --org ORG --env ENV` | 再次前进 |
| `provisa env fetch --org ORG` | 将远程分支拉取到 Provisa 仓库 |
| `provisa env push --org ORG --env ENV` | 将环境的分支发送到远程仓库 |
| `provisa env pull --org ORG --env ENV` | 应用远程仓库持有的内容 |
| `provisa maintenance on` | 升起维护横幅 |
| `provisa maintenance off` | 清除维护横幅 |
| `provisa maintenance status` | 显示当前横幅状态 |

## 另请参阅 {: #see-also }

- [环境](environments.md)：环境模型、受保护环境、部署审批生命周期
- [元数据导出](metadata-export.md)：目录提供程序、配置，以及快照包含的内容
- [部署](deployment.md)：容器层级和云端部署
- [如何扩展](how-to-scale.md)：进程模式、查询节点、协调器和区域
