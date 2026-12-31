# 如何扩展 Provisa {: #how-to-scale-provisa }

Provisa 配置是对企业全部数据资产的一份统一声明，所有 Provisa 实例都依据它协调工作。每个进程都从同一个控制平面读取同一个模型。

要在生产环境中更改模型，请[部署更改并重启](environments.md#changing-a-production-model)每个节点，包括协调器。在节点运行期间所做的更改[会在传播间隔内到达每个节点](environments.md#changing-the-model-of-a-running-server)。

---

## 进程模式 {: #process-modes }

每个 Provisa 进程都以三种模式之一启动。模式在启动时设定，在进程的整个生命周期内不变。

### `every`（默认） {: #every-the-default }

`every` 模式的进程处理数据请求、执行后台工作并提供管理界面。单节点部署运行一个 `every` 进程。

```bash
provisa run
# same as:
provisa run --mode every
```

### `query` {: #query }

`query` 进程处理数据请求并提供管理界面。它不执行后台工作。

```bash
provisa run --mode query
```

### `coordinator` {: #coordinator }

`coordinator` 进程执行后台工作并提供管理界面。到达 `/data` 或经由 Arrow Flight 到达的数据请求，会在进入路由之前以 HTTP 503 拒绝；拒绝信息会指明所用的传输方式，并告知调用方改用 `query` 或 `every` 节点。

```bash
provisa run --mode coordinator
```

---

## 扩展后的拓扑 {: #scaled-topology }

从一个 `every` 进程开始。查询负载增长后，再拆分角色。

```
  clients ───► load balancer ─────► query node
                               ├──► query node
                               └──► query node (or direct)

  background work ────────────────► coordinator node
```

**协调器节点。** 协调器运行管理界面、调度器和所有后台工作。请先纵向扩展它。更多的 CPU 和内存能让它承担更多并发后台作业，之后才有必要增加第二个节点。

后台工作按作业逐个领取。副本构建使用控制平面上的会话级咨询锁（advisory lock），每个区域的每个副本同时只有一次构建，并受引擎和主机的槽位上限约束。视图刷新通过原子的条件 UPDATE 为每个视图获取一份租约。这两种机制都不需要全局领导者，因此增加的协调器节点无需额外配置即可并行领取不同的作业。当后台负载超出一个协调器的能力时，请增加更多协调器。

**查询节点。** 查询节点受 CPU 限制。每个节点对请求施加治理并进行路由，然后编译请求，并在引擎流式返回结果时分批编码结果行。对于大型结果集，编码会把成本转移到网络上。由于结果始终以流式传输，每个请求占用的内存保持有界。请通过增加数量来扩展查询节点。

**Redis。** 一个区域的所有节点共用一个 Redis。每个通过 HTTP 发送的 GraphQL 列表在送往客户端的途中都会经过它，已缓存的响应会保留在其中直到 TTL 到期。请按您希望缓存的最大响应以及同时发送的响应来确定它的内存大小。请通过换用更大的节点来纵向扩展它。计算方法见[为大型 GraphQL 响应设置 Redis 大小](configuration.md#size-redis-for-large-graphql-answers)。

---

## 繁忙的 worker 进程 {: #a-busy-worker-process }

一个节点可以在相同的端口上运行多个 worker 进程。监管进程大约每秒两次询问每个 worker 是否有响应。未及时响应的 worker 会被终止并替换，该 worker 持有的所有连接都会丢失。

Provisa 自带的启动方式等待 120 秒：`docker-compose.app.yml` 的容器，以及设置了 `PROVISA_WORKERS` 的 `start-ui-install.sh`。uvicorn 默认的 5 秒太短，因为当某个耗时较长的步骤占用 Python 解释器时，worker 无法响应。内存中有一个包含 3,000,000 个关系的图投影时，一次垃圾回收用了 5.2 秒。

如果您自行使用 `--workers` 启动 uvicorn，请为它设置相同的上限：

```bash
uvicorn main:app --workers 8 --timeout-worker-healthcheck 120
```

卡住的 worker 仍会在 120 秒后被替换。在此之前，它的客户端会等待，监管进程也不会检查其他 worker。

---

## 到数据源的连接 {: #connections-to-a-source }

每个 worker 进程为每个数据源维护自己的连接池。一个连接池最多打开 `pool_max` 个连接，默认为 10 个。当所有连接都被占用时，下一个请求会等待空闲连接。

因此，一个数据源最多可能收到“worker 进程数 × `pool_max`”个连接，按所有处理数据请求的节点合计。PostgreSQL 默认接受 100 个连接，并为超级用户保留其中 3 个。在默认的连接池大小下，九个 worker 进程（90 个连接）在该上限之内，十个则超出。

这个计数只针对一个数据源。同一数据库服务器上的两个数据源各有自己的连接池，联邦引擎自身的连接以及该服务器的所有其他客户端也都计入同一上限。

如果 worker 更多，请采取以下做法之一：

- **调低数据源的 `pool_max`。** 用您可以分给 Provisa 的连接数除以 worker 进程数。若有 16 个 worker 和 80 个可用连接，请设置 `pool_max: 5`。较多的 worker 配较小的连接池，能让数据库与较少的 worker 配较大的连接池时同样繁忙。
- **调高 PostgreSQL 服务器上的 `max_connections`。** 这需要重启服务器，而且每个连接都会占用服务器的内存。
- **在数据源前面放置 PgBouncer。** 设置 `use_pgbouncer: true` 和 `pgbouncer_port`。此后 Provisa 的连接池会连接到 PgBouncer，由它在这些连接池之间共享数量较少的服务器连接。

```yaml
sources:
  - id: sales-pg
    type: postgresql
    host: postgres
    port: 5432
    pool_max: 5   # 16 workers x 5 = 80 connections
```

您在数据源上设置的大小会保持您所设置的值。

---

## 客户端寻址 {: #client-addressing }

最简单的配置是把查询节点放在负载均衡器之后，使用一个地址。所有客户端都使用它。

拥有自己地址的节点或节点池可以与共享池并存。给它一个 DNS 名称，并让特定客户端直接指向它。也可以设置多个池，每个池有自己的地址。增加池可以带来更大的容量和更灵活的寻址。工作负载的隔离由区域负责，见下一节。

协调器在自己的地址上响应 HTTP。请把管理界面的流量指向那里，使其不占用查询池。

---

## 工作负载隔离：区域 {: #workload-separation-regions }

区域是一个 Provisa 实例，拥有专用引擎和自己的地址，并与所有其他区域共享同一个模型和控制平面。

声明一个 `provisioning` 区域，以隔离副本构建和视图刷新。给它一个大型引擎和自己的地址。供给工作在该区域中作为协调器的后台工作运行；该区域中的其他节点各自独立领取构建和刷新。

```yaml
platform:
  regions:
    - id: main
      address: provisa.example.com
    - id: provisioning
      address: provisioning.provisa.example.com
```

```bash
# main region: query nodes for user-facing requests
provisa run --mode query --region main

# provisioning region: coordinator nodes for replica builds and view refreshes
provisa run --mode coordinator --region provisioning
```

组织的配置选择其区域，并为每个区域分配一套存储配置：引擎、副本存储、缓存、状态存储和请求记录。一张表可以固定到某个区域；未固定到任何区域的表可以在每个区域中复制。

在用户看来，`provisioning.provisa.example.com` 只是一个地址。部署时可以按团队的用语为它命名，例如 `refresh.internal` 或 `etl.provisa.example.com`。

当引擎是 Trino 时，引擎内部的隔离使用 Trino 按组织划分的资源组。配置见[部署](deployment.md#kubernetes-helm)。

---

## 规模设置摘要 {: #sizing-summary }

| 节点类型 | 扩展方式 | 大小依据 |
|---|---|---|
| 查询节点 | 数量 | CPU（大型结果时为网络） |
| 联邦引擎 | — | 内存 |
| 源数据库 | 每个数据源的 `pool_max` | worker 进程数 × `pool_max`，低于服务器的连接上限 |
| Redis | 更大的节点 | 内存（已缓存的 GraphQL 响应加上正在发送的响应） |
| 协调器节点 | 数量（作业逐个领取） | 后台作业量 |
