# Deployment

## Choosing a Deployment Path

Provisa supports seven deployment paths. Choose based on your audience and operational context:

| Path | Artifact / Script | Best for |
| ------ | ------------------- | ---------- |
| **Development** | `start-ui.sh` | From-source development, evaluation with full demo data |
| **macOS installer** | `Provisa-<version>-macOS.dmg` | Developer workstations, evaluation |
| **Windows installer** | `Provisa-<version>-windows-x64.exe` | Developer workstations, evaluation |
| **Linux AppImage** | `Provisa.AppImage` | On-prem servers, cloud VMs, air-gapped environments |
| **Linux host with Trino** | [`scripts/install-host.sh`](install-host.md) | A VM or bare-metal server you already run, with Trino as the engine |
| **Cloud VMs (AWS)** | `terraform/deploy.sh` | Multi-node cloud deployment with load balancers |
| **Kubernetes** | `helm/provisa/` | Teams already operating K8s |

### VM vs Kubernetes

Both suit production. The VM/AppImage path is simpler, with no cluster to provision and no CNI or RBAC policies to configure, and the AppImage is entirely self-contained. It fits naturally into existing server management tooling (Ansible, Puppet, Datadog agents, Splunk forwarders, etc.).

Choose Kubernetes only if your team already runs a K8s cluster and wants Provisa to fit that way of operating (rolling deploys, HPA, unified observability). Both give you the same capabilities; Kubernetes adds operational overhead.

### Image acquisition and security scanning

Every production path needs the Provisa artifacts before any deployment can run. "Air-gapped" describes what happens at install time on the target machine, so you get the artifacts first.

**macOS and Windows installers.** Download them from the [GitHub releases page](https://github.com/provisa/provisa/releases). They're fully bundled and need no internet after download. They're meant for development and evaluation, so no image scanning gate is expected.

**AppImage path.** Download it from the [GitHub releases page](https://github.com/provisa/provisa/releases) and copy it to the target machine. The AppImage bundles every component image as a tarball inside a squashfs filesystem, which most registry scanners can't inspect in place. Ask your Provisa account team for the component image digests so you can check them against your scanner yourself.

**Terraform path.** Upload the AppImage to S3 before running `terraform/deploy.sh`. EC2 nodes download it at boot through their IAM role, so they need outbound access to S3, directly or through a VPC gateway endpoint. Apply the same scanning policy as for the AppImage path.

**DuckDB extensions and connector bundles.** Every installer works the same way: it stays small, and one stage command, `python -m provisa.runtime_deps.stage_assets [home]`, places the DuckDB extensions and the connector bundles (file, SharePoint, Salesforce, ServiceNow, Jira, CloudOps, Splunk, GovData) in local directories outside the installed application. It runs once, at install or first launch, on the macOS, Windows, Linux and `pip` installs; the container image is built with these assets inside it. DuckDB and the connectors never download anything at runtime: a missing extension or bundle fails naming it and this command.

The assets come from package repositories an enterprise Artifactory proxy typically carries. The DuckDB extensions are the version parts of `provisa-duckdb-ext` on PyPI, fetched with `pip download` from the index pip is configured for (`pip.conf`, `PIP_INDEX_URL`). The connector bundles are Maven artifacts (`io.simpleishard:pgwire-<connector>-<platform>` and the `pgwire-shared-<platform>` files they have in common) fetched from `PROVISA_MAVEN_REPOSITORY`, else the mirror of `central` in `~/.m2/settings.xml`, else Maven Central.

`python -m provisa.federation.duckdb_extensions` and `python -m provisa.runtime_deps.pgwire_bundles` check an install and name anything missing. An extension declared by a [custom connector](sources.md#custom-connectors) isn't staged; put it in `PROVISA_DUCKDB_EXT_DIR` yourself. A MotherDuck source needs its service reachable: the extension asks `api.motherduck.com` for its build when it loads.

**Air-gapped sites.** Fill the directories once, on a machine of the same OS and architecture that reaches the package repositories, with the same Provisa version:

```bash
python -m provisa.runtime_deps.stage_assets ./provisa-assets
```

Copy the two directories it fills (`duckdb-ext` and `runtime-deps`) to the matching ones on the target (`~/.provisa/` for a native install, `PROVISA_DUCKDB_EXT_DIR` and `PROVISA_RUNTIME_DEPS_CACHE` elsewhere), keeping their layout. A directory already filled is used without fetching anything.

**Helm / Kubernetes path.** Push the individual images to a registry the cluster can reach. This path works best with registry-based scanning (Prisma Cloud, Aqua, Trivy, AWS Inspector), because the images are objects scanners already understand. For an air-gapped cluster, mirror the images to an internal registry and override the references in `values.yaml`.

### Embedding library in every install

Every install ships the library the default embedding model runs on: sentence-transformers over a CPU-only PyTorch. That covers the macOS and Windows installers, the Linux AppImage, the container image and `pip install 'provisa[embedded]'`. Glossary term embeddings, catalog search and the reference library need nothing more installed.

Budget about 700 MB of extra disk for it, most of it PyTorch. No install carries a CUDA build. The Linux installers and the container image take PyTorch from PyTorch's CPU index (`https://download.pytorch.org/whl/cpu`), and a pip install from PyPI on Linux needs that index too (see [CLI Reference](cli.md)):

```bash
pip install 'provisa[embedded]' \
  --extra-index-url https://download.pytorch.org/whl/cpu
```

The model's weights (about 180 MB) are not bundled. Provisa downloads them from the Hugging Face hub the first time the model is used. In an air-gapped network, set `embedding.hub_endpoint` to an internal mirror; see [Runtime Settings](admin.md#runtime-settings).

---

## Development (from source)

### Recommended: `start-ui.sh`

This is the easiest way to run Provisa from source. One command starts all infrastructure, the backend API and the UI dev server, and Ctrl+C shuts everything down cleanly.

**Prerequisites.** Docker Desktop, Node.js, Python virtualenv at `.venv/`

```bash
./start-ui.sh
```

What it does:

- Starts `docker-compose.core.yml` + `docker-compose.dev.yml` (all core + demo services) and waits for healthy
- Seeds Kafka with demo data
- Syncs Python dependencies from `.venv/`
- Starts the backend API on port 8001 (logs to `.logs/server.log`)
- Starts the Vite UI dev server on port 3000
- Prints URLs and waits; Ctrl+C stops everything and tears down compose

```yaml
Backend: http://localhost:8001
UI:      http://localhost:3000
```

**Options:**

`--reset-volumes` runs `docker compose down -v` before starting, destroying all Docker volumes (PostgreSQL data, MinIO objects, Redis state, etc.). Use when you want a completely clean slate: after a schema change during development, or when Docker has crashed and left volumes corrupt. **All data will be lost.**

`--observability` adds full tracing and metrics instrumentation. It downloads the OpenTelemetry Java agent and patches Trino's `jvm.config` to load it, instruments the Provisa backend with OTLP export, and starts the OTel collector, Prometheus, Tempo, and Grafana (`http://localhost:3100`). The `jvm.config` patch is automatically reverted on Ctrl+C.

### DuckDB extensions on a source checkout

Provisa never downloads a DuckDB extension while it runs. It only loads what's already staged, and a missing extension fails naming the extension and this step. On a source checkout, run this once on a connected machine (and again after a DuckDB version change):

```bash
python scripts/stage_duckdb_extensions.py
```

It installs every extension from DuckDB's own repositories into its per-user directory, or into `PROVISA_DUCKDB_EXT_DIR` when that's set, then loads each to confirm it. An install uses `python -m provisa.runtime_deps.stage_assets` instead.

### Manual steps (backend only, no UI)

If you only need the API:

1. Install [Docker Desktop](https://docs.docker.com/get-docker/)
2. Start core services:

   ```bash
   docker compose -f docker-compose.core.yml up -d
   ```

3. Start the API:

   ```bash
   uvicorn main:app --reload --port 8001
   ```

4. Verify: `curl http://localhost:8001/health`

### Full stack (Provisa in container)

To run the API as a container instead of on the host:

```bash
docker compose -f docker-compose.core.yml -f docker-compose.app.yml up -d
```

### Services

**Core (`docker-compose.core.yml`), always required:**

| Service | Port | Purpose |
| --------- | ------ | --------- |
| PostgreSQL | 5432 | Config metadata + Iceberg catalog |
| PgBouncer | 6432 | Connection pooling |
| Federation engine | 8080 | Query federation |
| Redis | 6379 | Query result cache |
| MinIO | 9000/9001 | S3-compatible object storage |

**Demo (`docker-compose.dev.yml`), optional and included by `start-ui.sh`:**

| Service | Port | Purpose |
| --------- | ------ | --------- |
| MongoDB | 27017 | Demo NoSQL source |
| Kafka | 9092 | Demo streaming source |
| Schema Registry | 8081 | Demo Avro/Protobuf schema management |
| Debezium | — | Demo CDC connector |
| Elasticsearch | 9200 | Demo search source |
| Neo4j | 7474/7687 | Demo graph source |
| Fuseki | 3030 | Demo SPARQL triplestore |
| OpenTelemetry Collector | — | Trace collection (with `--observability`) |
| Prometheus | 9090 | Metrics (with `--observability`) |
| Tempo | — | Trace storage (with `--observability`) |
| Grafana | 3100 | Dashboards (with `--observability`) |

The stores, the federation engine and these telemetry services publish on `PROVISA_STORE_BIND_IP` (`127.0.0.1` unless set), with passwords generated for the deployment. See [Deployment Hardening](security.md#deployment-hardening).

### Telemetry backend (`otlp2sql`)

The `--observability` stack above (Collector → Tempo/Prometheus/Grafana) is one
telemetry path. The other is `otlp2sql` (`provisa.observability.otlp2sql`), an
OTLP/HTTP receiver that writes traces, metrics, and logs to a SQL database
chosen by a SQLAlchemy URL, extracting the `provisa.*` span attributes at ingest
so no separate compaction job runs. Writes are batched
(`OTLP2SQL_BATCH_MAX_ROWS`, default 1000; `OTLP2SQL_BATCH_MAX_SECS`, default 2s).

Telemetry gets its own store, separate from the control-plane database. Select
the backend with `PROVISA_OPS_DB_URL`:

| `PROVISA_OPS_DB_URL` | Backend | Notes |
| --- | --- | --- |
| *(unset)* | dedicated DuckDB under `~/.provisa/telemetry/` | default; no server, no Docker |
| `clickhouse+native://user@host/otel` | ClickHouse | high-rate ingest with automatic background merges |
| `postgresql+psycopg2://user@host/otel` | PostgreSQL | moderate volume |
| `trino://user@host:8080/otel` | Trino / Iceberg | technically works, **not recommended**; see below |

**On `trino://`:** the SQLAlchemy Trino dialect emits valid Trino DDL and `INSERT`s, so it can work as an `otlp2sql` backend, but we recommend it only for low ingest rates. Every batch flush becomes a distributed Trino `INSERT` plus an Iceberg snapshot, so high-rate telemetry produces many small files and snapshots, and still needs a periodic `ALTER TABLE ... EXECUTE optimize` / `expire_snapshots`, which `otlp2sql` doesn't run. It also puts the query engine in the ingest hot path.

For high-volume telemetry into Trino/Iceberg, use `otlp2parquet` instead. It
writes parquet to object storage without going through Trino, and a scheduled
Trino compaction rolls the raw files into the live Iceberg tables. For a single
engine that handles both high-rate ingest and compaction, prefer ClickHouse.

Point the app and Trino OTLP exporters (`OTEL_EXPORTER_OTLP_ENDPOINT`) at the
`otlp2sql` endpoint, and register the ops domain against the same
`PROVISA_OPS_DB_URL` so it reads what the receiver wrote.

To also send telemetry to Datadog, Honeycomb, Grafana Cloud or another provider without losing the trace tables, see [Sending Telemetry to Your Own Provider](configuration.md#sending-telemetry-to-your-own-provider).

---

## macOS Installer

This path is for developer workstations and evaluation.

The base installer is a **native install**: the DuckDB federation engine, an embedded PostgreSQL model store (pgserver) and an in-memory (fakeredis) cache, with no Docker, VM, Trino, Redis or MinIO. You choose the federation engine in the wizard: DuckDB (native, the default), Trino on Docker, or an external engine. Observability is self-telemetry that's always on and viewable in Admin; the Docker collector, Prometheus and Grafana stack is a separate optional demonstration, and it doesn't switch that on or off. The demo data pack is optional and off by default. Trino, the Docker observability stack and the demo are heavy add-ons. They're looked for locally first (the directory next to the installer, mounted volumes, `~/Downloads`) and only then fetched from the GitHub release, so enterprises can pre-stage the tarballs for air-gapped installs.

`Provisa-<version>-macOS.dmg` is the only macOS installer. A deployment that runs on Docker also needs these files from the same release. First launch downloads them, or uses the copies you put next to the installer:

| File | Needed for |
| --- | --- |
| `provisa-compose-<version>.tar.gz` | Trino, or observability or the demo on Docker |
| `provisa-trino-plugins-<version>.tar.gz` | Trino, or observability or the demo on Docker |
| `provisa-trino-image-<version>.tar.gz` | Trino, or observability or the demo on Docker |
| `provisa-core-images-arm64-<version>.sha256` and every file it lists | Trino, or observability or the demo on Docker |
| `provisa-obs-images-<version>.tar.gz` | Observability on Docker |
| `provisa-demo-images-<version>.tar.gz` | The demo on Docker |

These files don't hold every image the Docker stack runs: the Hive metastore and the MinIO client are missing, and the MinIO server comes only with the observability images. Docker pulls those on the first start, so a machine with no network needs them loaded beforehand.

### Steps

1. Download `Provisa-<version>-macOS.dmg` from the [GitHub releases page](https://github.com/provisa/provisa/releases)
2. Open the DMG and drag **Provisa.app** to `/Applications`
3. Double-click **Provisa.app**. First-launch setup runs once, and the wizard offers the engine, observability, and demo choices above
4. Open Terminal:

   ```bash
   provisa start    # start all services
   provisa status   # confirm all services are running
   provisa open     # open the UI in the browser
   ```

### Data persistence

All data is stored in `~/.provisa/`. To remove everything: `provisa uninstall`.

---

## Windows Installer

This path is for developer workstations and evaluation. It's fully air-gapped and needs no internet after download.

Like macOS, the base Windows installer is a **native tier**: a standalone Python runtime + provisa wheel + DuckDB/pg_duckdb + embedded PostgreSQL model store (pgserver), shipping no Docker, no VM, and no container images. The federation engine (Trino), the observability stack, and the demo data pack are added later via separate layered installers, in order: the Container installer (`Provisa-Container-<version>.exe`, which adds WSL2 + containerd + Trino), then the Obs installer (requires the container tier), then the Demo installer (requires Core + Obs). First-launch guidance explains how to initialize the federation engine by running the Container installer.

### Steps

1. Download `Provisa-<version>-windows-x64.exe` from the [GitHub releases page](https://github.com/provisa/provisa/releases)
2. Run the installer. It needs no admin rights and installs to `%LOCALAPPDATA%\Programs\Provisa\`
3. Open **Provisa First Launch** from the Start Menu. Native setup runs once and prints the next-steps guidance for the layered add-ons
4. Open a new terminal:

   ```text
   provisa status
   provisa open
   ```

### Data persistence

All data is stored in `%USERPROFILE%\.provisa\`.

---

## Linux AppImage: Single or Multi-Node VM

### What it is

`Provisa.AppImage` is a single self-contained executable bundling:

- A rootless Docker daemon (`dockerd-rootless.sh` + `rootlesskit`), so no system Docker or root is needed
- All container image tarballs (PostgreSQL, PgBouncer, MinIO, Redis, Federation engine, Provisa API)
- The Provisa CLI wrapper and first-launch setup script

The Provisa image is built when it's packaged, and Python source is never included.

### When to use

- On-premises bare metal or VM (single node or multi-node)
- Cloud VMs without a K8s cluster
- Air-gapped environments
- When you want simpler operations than Kubernetes

---

### Steps: Single Node

1. Download `Provisa.AppImage` from the [GitHub releases page](https://github.com/provisa/provisa/releases) and transfer to the target machine
2. Make it executable:

   ```bash
   chmod +x Provisa.AppImage
   ```

3. Run first-launch setup:

   ```bash
   ./Provisa.AppImage
   ```

4. The setup wizard asks:
   - **Role** → select `primary`
   - **RAM budget** → amount of RAM to allocate (0 = all available); determines Trino worker count
   - **Hostname** → this node's advertised address
   - **API port** → default `8000`
5. Setup loads all container images (~2–5 minutes), writes config, and starts services
6. Verify:

   ```bash
   provisa status
   curl -k https://localhost:8000/health   # -k: the node generates a self-signed certificate unless PROVISA_TLS_CERT/KEY supply one
   ```

---

### Steps: Multi-Node (Primary)

Run these steps on the primary node first. Secondaries must be set up after the primary is running.

1. Download and transfer `Provisa.AppImage` to the primary machine
2. Open required firewall ports to the secondaries only (they connect inbound on these):

   | Port | Service |
   | ------ | --------- |
   | 5432 | PostgreSQL |
   | 6379 | Redis |
   | 9000 | MinIO |
   | 8080 | Federation engine coordinator |
   | 8000 | Provisa API |

3. Make executable and run it with the stores published on the node's private address, where the secondaries dial them. A node without secondaries publishes them on `127.0.0.1` only:

   ```bash
   chmod +x Provisa.AppImage
   PROVISA_STORE_BIND_IP=<this node's private IP> ./Provisa.AppImage
   ```

4. The setup wizard asks:
   - **Role** → select `primary`
   - **RAM budget**, **hostname**, **API port** → answer as for single node
5. After setup completes, note the **private IP** of this machine. Secondaries need it, and the store credentials the primary generated: `~/.provisa/store-credentials.env` (`PROVISA_PG_PASSWORD`, `PROVISA_SOURCE_PG_PASSWORD`, `PROVISA_REDIS_PASSWORD`, `PROVISA_MINIO_ROOT_PASSWORD`, `PROVISA_GRAFANA_ADMIN_PASSWORD`, `PROVISA_TRINO_SHARED_SECRET`). Copy that file to each secondary over a secure channel
6. The wizard prints an nginx upstream block; save it for your load balancer configuration
7. Verify:

   ```bash
   provisa status
   curl -k https://localhost:8000/health   # -k: the node generates a self-signed certificate unless PROVISA_TLS_CERT/KEY supply one
   ```

---

### Steps: Multi-Node (Each Secondary)

Repeat these steps on each additional node after the primary is running and reachable.

1. Download and transfer `Provisa.AppImage` to the secondary machine
2. Confirm the secondary can reach the primary:

   ```bash
   curl -k https://<primary-ip>:8000/health
   ```

3. Make executable and run it with the primary's store credentials in its environment (the file copied from the primary). A secondary given none does not start:

   ```bash
   chmod +x Provisa.AppImage
   set -a; . ./store-credentials.env; set +a
   ./Provisa.AppImage
   ```

4. The setup wizard asks:
   - **Role** → select `secondary`
   - **Primary IP** → enter the primary node's IP (connectivity is verified live)
   - **RAM budget**, **hostname**, **API port** → answer as above
5. Setup loads a reduced image set (no PostgreSQL, PgBouncer, MinIO or Redis, which run only on the primary) and starts the Provisa API and a federation engine worker
6. Verify:

   ```bash
   provisa status
   curl -k https://localhost:8000/health
   ```

7. Add this node to your load balancer upstream

---

### Primary / secondary topology

**Primary node** runs all singleton services:

| Service | Why singleton |
| --------- | --------------- |
| PostgreSQL | Shared schema, app config, semantic model |
| Redis | Shared query result cache and subscription state |
| MinIO | Shared object store for redirect results and MV snapshots |
| Federation engine coordinator | All workers (primary + secondaries) register here |

**Secondary nodes** run only:

- Provisa API, which is stateless and reads all config from PostgreSQL on the primary at startup
- Federation engine worker, which registers itself with the coordinator on the primary

All application state flows through the primary's PostgreSQL, so no manual sync is required.

---

### Non-interactive (automated) first-launch

For Terraform, cloud-init or Ansible, pass flags instead of answering prompts:

```bash
# Primary
./Provisa.AppImage --non-interactive --role primary --ram-gb 32

# Secondary
./Provisa.AppImage --non-interactive --role secondary --primary-ip 10.0.0.10 --ram-gb 32
```

Non-interactive mode installs a systemd unit (`/etc/systemd/system/provisa.service`) for start-on-boot.

| Flag | Description |
| ------ | ------------- |
| `--non-interactive` | Skip all prompts; install systemd unit |
| `--role primary\|secondary` | Node role |
| `--primary-ip <ip>` | Primary node IP (required for secondary) |
| `--ram-gb <n>` | RAM to allocate (0 = all available) |

---

## Cloud VM Deployment: Terraform (AWS)

One interactive command provisions a full multi-node Provisa cluster on AWS: VPC, security groups, EC2 instances, ALB and NLB.

### Files

| File | Purpose |
| ------ | --------- |
| `terraform/deploy.sh` | Interactive wrapper that collects parameters, validates credentials, writes `terraform.tfvars` and runs apply |
| `terraform/aws/variables.tf` | All variable definitions with defaults |
| `terraform/aws/main.tf` | VPC, subnets, security groups, IAM, EC2, ALB, NLB |
| `terraform/aws/outputs.tf` | Endpoint URLs and node IPs |

### Steps

1. Download `Provisa.AppImage` from the [GitHub releases page](https://github.com/provisa/provisa/releases)

2. Upload it to an S3 bucket in your AWS account:

   ```bash
   aws s3 cp Provisa.AppImage s3://<your-bucket>/releases/Provisa.AppImage
   ```

3. Ensure AWS credentials are available in your shell (any of):
   - Environment variables: `AWS_ACCESS_KEY_ID` + `AWS_SECRET_ACCESS_KEY`
   - Named profile: `export AWS_PROFILE=my-profile`
   - Active SSO session: `aws sso login`

4. (Optional) If you want SSH access to nodes, create an EC2 key pair in your target region and note the key pair name

5. Run the deploy wrapper:

   ```bash
   bash terraform/deploy.sh
   ```

6. Answer the wizard questions (see reference table below). The script verifies the AppImage exists in S3 before proceeding and aborts if it does not

7. Review the deployment summary and confirm

8. Terraform provisions all infrastructure (~5–10 minutes). After apply, the script prints:

   ```text
   api_endpoint      = "https://<alb-dns>:8000"
   protocol_endpoints = { flight = "<alb-dns>:8815", ... }
   primary_ip        = "10.0.x.x"
   secondary_ips     = ["10.0.x.x", ...]
   ```

9. (Optional) Point DNS records at the ALB and NLB DNS names

10. Verify:

    ```bash
    curl http://<api_endpoint>/health
    ```

### Wizard questions

| Question | Default | Notes |
| ---------- | --------- | ------- |
| Cloud provider | — | AWS only |
| AWS credentials | — | Checks for active session first |
| Region | `us-east-1` | |
| Node count | `2` | 1 = primary only, no LB; 2+ = primary + secondaries + ALB/NLB |
| Instance type | `m7i.2xlarge` | See sizing guide below |
| Root volume size | `100 GB` | Per node |
| RAM budget | `0` (all RAM) | Determines Trino worker count per node |
| S3 bucket | — | Verified live before proceeding |
| S3 key | `releases/Provisa.AppImage` | |
| SSH access | No | Requires existing key pair name + admin CIDR |
| VPC CIDR | `10.0.0.0/16` | |

### Instance sizing guide

| Type | vCPU | RAM | Trino workers/node | Use case |
| ------ | ------ | ----- | -------------------- | ---------- |
| `m7i.xlarge` | 4 | 16 GB | 0 | Dev / small datasets |
| `m7i.2xlarge` | 8 | 32 GB | 1 | Small production |
| `m7i.4xlarge` | 16 | 64 GB | 2 | Medium production |
| `m7i.8xlarge` | 32 | 128 GB | 4 | Large production |

All nodes contribute workers to one coordinator on the primary. A 3-node `m7i.4xlarge` cluster yields 6 Trino workers total.

### What gets provisioned

- VPC with two public subnets across two availability zones
- Security groups: LB group (public ingress on 8000/8815), nodes group (LB → nodes, intra-cluster, optional SSH)
- IAM role + instance profile with S3 GetObject on the AppImage bucket
- Primary EC2 instance, which runs first-launch in `--non-interactive --role primary` mode
- Secondary EC2 instances (node_count − 1), which run first-launch in `--non-interactive --role secondary --primary-ip <primary private IP>` mode and depend on the primary completing first
- ALB on port 8000 for the HTTP API, health-checking `/health`
- NLB on port 8815 for Arrow Flight and gRPC
- Both LBs attach to all nodes

### Prerequisites checklist

- [ ] IAM permissions: EC2 full, ELB full, VPC full, IAM role create, S3 GetObject on AppImage bucket
- [ ] `Provisa.AppImage` uploaded to S3
- [ ] EC2 nodes have outbound S3 access (direct internet or S3 VPC gateway endpoint)
- [ ] EC2 key pair exists in target region (if SSH is needed)
- [ ] Terraform ≥ 1.5 installed locally
- [ ] DNS records planned for ALB / NLB (optional but recommended)
- [ ] ACM certificate ready if HTTPS is required (not included in base Terraform)

### Secrets

The bundled stores' passwords (PostgreSQL's two logins, Redis, MinIO, Grafana's admin) and the Trino cluster's shared secret are generated by Terraform (`random_password`) and given to every node, which keeps them in its systemd environment file, mode 600. They are held in the Terraform state, so protect the state as you would the passwords. Without Terraform, each node's launcher generates them into `~/.provisa/store-credentials.env`. PostgreSQL has one login for the control plane and one for sources. The control plane signs in as `provisa` with `PROVISA_PG_PASSWORD`. The shipped PostgreSQL source (`pet-store-pg`) signs in as `provisa_source` with `PROVISA_SOURCE_PG_PASSWORD`, which each start sets on that login, so a changed value takes effect at the next start. The AppImage generates the remaining credentials during first-launch and writes them to `~/.provisa/config.yaml` on each node. For production, retrieve the admin token from the primary node after deployment:

```bash
ssh ubuntu@<primary-public-ip> cat ~/.provisa/config.yaml | grep admin_token
```

---

## Kubernetes / Helm

### When to use

Your team already operates a Kubernetes cluster and wants Provisa to participate in that operational model. If you are evaluating Provisa or deploying on-premises without an existing cluster, the AppImage path is simpler.

Note: the Provisa AppImage can't run inside a Kubernetes pod. It needs FUSE and a rootless Docker daemon, and standard pod security profiles allow neither.

### Steps

1. Confirm cluster access:

   ```bash
   kubectl cluster-info
   ```

2. Pull and mirror images to your internal registry (required for air-gapped or scanned environments; skip if pulling from public registries directly):

   | Image | Used for |
   | ------- | ---------- |
   | `provisa/provisa:<version>` | Provisa API |
   | `trinodb/trino:480` | Federation engine coordinator + workers |
   | `pgvector/pgvector:pg16-trixie` | In-cluster PostgreSQL (if `postgresql.enabled`) |
   | `edoburu/pgbouncer:latest` | In-cluster PgBouncer (if `pgbouncer.enabled`) |
   | `redis:7.2` | In-cluster Redis (if `redis.enabled` and no `redis.host`) |
   | `minio/minio:latest` | In-cluster MinIO (if `minio.enabled`) |

   For registry-scanned environments:
   - Push each image to your staging registry
   - Run your scanner (Prisma Cloud, Aqua, Trivy, AWS Inspector) and obtain approval
   - Promote to your production internal registry

3. Decide before installing:
   - **PostgreSQL.** In-cluster (`postgresql.enabled: true`) or external managed (`postgresql.host`)? External recommended for production.
   - **Redis.** In-cluster or external (`redis.host`)?
   - **Store credentials.** Create the Secret `credentials.existingSecret` names, with keys `pg-password`, `source-pg-password` (the password of `provisa_source`, the login the chart's PostgreSQL sources sign in as), `redis-password`, `minio-access-key`, `minio-secret-key`, `grafana-admin-password` and `trino-shared-secret`. The chart sets no password of its own and does not render without it.
   - **TLS.** On by default (`tls.enabled: true`); create the `kubernetes.io/tls` Secret `tls.secretName` names, or set `tls.enabled: false`
   - **MinIO / S3.** In-cluster MinIO or native S3? For AWS, use S3 with an IAM role.
   - **Secrets.** Pass via `--set` for evaluation; use External Secrets or Vault Agent for production.
   - **Trino coordinator cache.** A 1Gi volume claimed by default and mounted at `/data/trino/cache` (`trino.coordinator.cache.persistence`: `enabled`, `size`, `storageClass`). A Salesforce source's describe results are kept there, so a restarted coordinator does not spend the org's API allowance describing it again. Turn it off only when no source needs it.

4. Give the deployment its master key. The key encrypts the secrets vault; every API pod must
   hold the same one, and it must outlive any pod. The chart does not render without it.

   ```bash
   kubectl create namespace provisa
   kubectl create secret generic provisa-master-key --namespace provisa \
     --from-literal=master-key="$(openssl rand -base64 32)"
   ```

   Keep a copy of the key outside the cluster. A vault written under a key that is later lost
   cannot be opened. The alternative to a Secret is a persistent data volume
   (`encryption.dataVolume.enabled=true`), where the product keeps the key it mints; see
   `encryption` in `values.yaml`.

5. Install the chart:

   ```bash
   helm install provisa helm/provisa/ \
     --set encryption.existingSecret=provisa-master-key \
     --set auth.provider=oidc \
     --set auth.oidc.issuerUrl=https://login.example.com/realms/main \
     --set auth.oidc.clientId=provisa \
     --set config.pgPassword=<password> \
     --set config.adminToken=<token> \
     --set s3.endpoint=https://s3.amazonaws.com \
     --set s3.bucket=my-provisa-results \
     --namespace provisa --create-namespace
   ```

   The chart does not render until `auth.provider` is chosen: `oidc` (a corporate OpenID Connect
   issuer), `saml` (`auth.saml.idpMetadataUrl` and `auth.saml.publicUrl`), `ldap` (`auth.ldap.*`),
   `local` (the break-glass account alone, `auth.breakGlass.*`), or `none` (no authentication,
   development only). Every credential comes from a Kubernetes Secret; `ldap`, `saml` and `local`
   also need `auth.sessionSecret.existingSecret`, the key that signs browser sessions. See `auth`
   in `values.yaml`.

   The Trino coordinator runs each org's statements in that org's own resource group,
   `global.tenant-<org>`, from the resource-group file the chart ships. Provisa's statements reach
   Trino through the Arrow Flight proxy carrying their org, so they run in that group too. A
   statement sent to the proxy without that context (a client other than Provisa) runs in
   `global.flight`.

   If using an internal registry, add image overrides:

   ```bash
   --set image.repository=harbor.internal.example.com/provisa/provisa \
   --set image.tag=1.2.3 \
   --set trino.image.repository=harbor.internal.example.com/trinodb/trino \
   --set trino.image.tag=480
   ```

6. Verify pods are running:

   ```bash
   kubectl get pods -n provisa
   ```

7. Check the API:

   ```bash
   kubectl port-forward svc/provisa-provisa 8000:8000 -n provisa
   curl -k https://localhost:8000/health   # -k: the certificate is not issued for localhost
   ```

   With `tls.enabled: false`, use `http://` and leave out `-k`.

8. (Optional) Enable ingress for external access: set `ingress.enabled: true` and configure your ingress controller

### Prerequisites checklist

- [ ] Kubernetes 1.26+, Helm 3.12+
- [ ] Storage class supporting `ReadWriteOnce` PVCs (for in-cluster stateful services, and for the audit log's gap folder with one API replica)
- [ ] With more than one API replica (`replicaCount` above 1, the default, or `hpa.enabled`): a storage class supporting `ReadWriteMany` PVCs and file locks between nodes, such as NFSv4, for the audit log's gap folder. Name it in `provisa.auditGaps.volume.storageClass`, or set `provisa.auditGaps.volume.enabled=false` to run without the folder
- [ ] Images available to the cluster (public or internal registry)
- [ ] PostgreSQL endpoint + credentials (if external)
- [ ] Redis endpoint + credentials (if external)
- [ ] S3 bucket + credentials or IAM role
- [ ] Admin token chosen
- [ ] Ingress controller configured (if external access needed)

### Key values

| Value | Default | Description |
| ------- | --------- | ------------- |
| `replicaCount` | `2` | Provisa API replicas (stateless) |
| `config.pgHost` | `postgres` | PostgreSQL host |
| `config.pgPassword` | | PostgreSQL password |
| `config.adminToken` | | Admin API bearer token |
| `redis.enabled` | `true` | Deploy in-cluster Redis StatefulSet |
| `redis.host` | `""` | Set to use external Redis |
| `redis.port` | `6379` | |
| `redis.resources.limits.memory` | `512Mi` | Memory limit of the in-cluster Redis |
| `redis.maxmemoryPercent` | `75` | Redis `maxmemory`, as a percentage of that limit (1 to 99) |
| `credentials.existingSecret` | | Secret holding the stores' passwords (required) |
| `tls.enabled` | `true` | Serve every endpoint over TLS from `tls.secretName` |
| `redis.tls` | `false` | |
| `trino.enabled` | `true` | Deploy federation engine |
| `trino.workers` | `2` | Federation engine worker replicas |
| `trino.internalTls` | `false` | Encrypt coordinator-worker traffic with a chart-generated certificate; slows shuffle-heavy queries 10% to over 100% |
| `postgresql.enabled` | `true` | Deploy in-cluster PostgreSQL |
| `postgresql.host` | `""` | Set to use external PostgreSQL |
| `minio.enabled` | `true` | Deploy in-cluster MinIO |
| `s3.endpoint` | | S3-compatible endpoint URL |
| `s3.bucket` | `provisa-results` | Bucket for large result redirect |
| `ingress.enabled` | `false` | Enable ingress |

### Redis memory

The in-cluster Redis has a memory limit of 512 MiB and a `maxmemory` of 384 MiB. GraphQL answers pass through Redis as they are sent. Provisa caches up to 90% of `maxmemory` and leaves the rest for rate limits and live-read permits. An answer that doesn't fit is still sent whole, but it isn't cached. To cache larger answers, raise `redis.resources.limits.memory`, and `redis.storage` with it, because Redis also writes its data to an append-only file there. `maxmemory` follows the limit. Or set `redis.host` to an external Redis sized for them, as described in [Size Redis for large GraphQL answers](configuration.md#size-redis-for-large-graphql-answers).

### Scaling

```bash
kubectl scale deployment/provisa-provisa --replicas=5 --namespace provisa
```

Federation engine workers scale on their own, and more workers mean more throughput and more queries at once.

### Updating config

```bash
kubectl create configmap provisa-config \
  --from-file=provisa.yaml=./config.yaml \
  --namespace provisa --dry-run=client -o yaml | kubectl apply -f -
kubectl rollout restart deployment/provisa-provisa --namespace provisa
```

---

## Process modes and scaling

A single Provisa process runs in `every` mode by default, serving queries and doing background work together. To scale query throughput, run additional processes in `query` mode behind a load balancer, and run one or more processes in `coordinator` mode for background work.

See [How to Scale](how-to-scale.md) for the full topology, launch commands, Helm configuration, and region assignment.

---

## High Availability & Recovery

Provisa applies a two-tier recovery model across all deployment modes:

- **Tier 1: transient errors.** Read operations retry for up to 30 seconds on transient errors using exponential backoff with full jitter. Tune the budget with `PROVISA_RETRY_BUDGET_SECS`. Write operations are never retried internally, and memory errors are never retryable.
- **Tier 2: component failure.** An internal engine watcher detects and restarts failed software components within 2–3 minutes.

Machine and cluster failures stay the operator's responsibility. For tolerance to losing a node, provision redundant nodes and a load balancer (the Terraform and Helm paths above).

### Telemetry table whose metadata is missing {: #telemetry-table-whose-metadata-is-missing }

On the Trino engine, the telemetry tables (`otel.signals.traces`, `metrics`, `logs`) are Iceberg tables. Each one's registration is a row in the control-plane database, and its metadata and data are files in the telemetry bucket. When the bucket is served without those files, while the database still holds the registrations, every statement on the table fails with `ICEBERG_MISSING_METADATA`. This happens when the bucket's disk was not mounted yet when the object store started, or when the bucket was emptied or replaced.

Provisa changes nothing in that case. Each compaction run logs an `ERROR` naming the table and the metadata location Trino could not read (`otel.signals.traces is registered but its metadata cannot be read …`), skips that signal, and keeps its raw files in the bucket for a later run. The other signals are compacted as usual. Boot leaves the table out of its schema checks the same way.

Recover by hand, in this order:

1. **Find out whether the metadata still exists.** The `ERROR` names the location. On a Terraform (GCP) coordinator, check that the object-store disk is mounted (`findmnt /var/lib/provisa-object-store`) and that the MinIO container started after the mount. A MinIO started first serves the empty directory beneath the mountpoint; restart it once the disk is mounted, and the table reads again with its history intact.
2. **If the metadata file exists but the registration points elsewhere**, register the table at its location again:

   ```sql
   CALL otel.system.register_table(schema_name => 'signals', table_name => 'traces', table_location => 's3://<bucket>/warehouse/signals/<table directory>')
   ```

   Unregister the stale row first if the name is taken (`CALL otel.system.unregister_table(schema_name => 'signals', table_name => 'traces')`).
3. **If the bucket's files are truly gone**, unregister the table. The next compaction run creates it again, empty. The signals it held cannot be read again.

Do not run `remove_orphan_files` on a table that is being recovered. It deletes files the current metadata does not reference, and those may be the history you are restoring.

## Federation Engine Dependencies

The warehouse federation engines need Python packages and system-level components. The Python packages are declared in `pyproject.toml` and come with the standard `pip install provisa` or `pip install -e .`, so no warehouse engine needs an optional extra.

The system-level items (the ODBC driver, cloud CLIs, service-account keys) have to be installed separately.

### Python packages (already in core dependencies)

| Package | Engine | Purpose |
| ------- | ------ | ------- |
| `databricks-sql-connector` | Databricks | SQL warehouse connection; Arrow Cloud Fetch |
| `snowflake-connector-python[pandas]` | Snowflake | Connection + Arrow-native `fetch_arrow_table` |
| `google-cloud-bigquery` | BigQuery | Query execution |
| `google-cloud-bigquery-storage` | BigQuery | Storage Read API for Arrow-native reads |
| `google-cloud-storage` | BigQuery | GCS staging for external-table links |
| `pyodbc` | Fabric, Synapse | ODBC connection to T-SQL endpoints |
| `azure-identity` | Fabric, Synapse | Azure AD token via `DefaultAzureCredential` |
| `clickhouse-connect` | ClickHouse | HTTP columnar reads |
| `protobuf>=6.33.5,<7` | BigQuery, gRPC | Compatibility pin: `google-cloud-*` and OTel share a protobuf runtime; `<7` keeps them aligned |
| `grpcio-status<1.82` | gRPC | Aligns with the `protobuf<7` pin |

### System-level requirements

These aren't Python packages. Install them on the host or container that runs Provisa.

**Microsoft Fabric and Azure Synapse (ODBC)**

`pyodbc` connects through the Microsoft ODBC Driver for SQL Server (`msodbcsql18`). Install the driver on the host itself; pip can't install it.

macOS:

```bash
brew install microsoft/mssql-release/msodbcsql18
```

Linux (Ubuntu/Debian):

```bash
curl https://packages.microsoft.com/keys/microsoft.asc | apt-key add -
curl https://packages.microsoft.com/config/ubuntu/22.04/prod.list > /etc/apt/sources.list.d/mssql-release.list
apt-get update && ACCEPT_EULA=Y apt-get install -y msodbcsql18
```

Provisa picks up the driver automatically. To override the driver name (for non-standard installs), set:

```bash
export PROVISA_MSSQL_ODBC_DRIVER="ODBC Driver 17 for SQL Server"
```

**Azure AD authentication (Fabric and Synapse)**

Both engines authenticate via `azure.identity.DefaultAzureCredential`. `DefaultAzureCredential` checks credential sources in order: environment variables, workload identity, managed identity, VS Code, `az login`, and others.

For local development, `az login` is the simplest path:

```bash
az login
```

In production, use managed identity (on Azure VMs or AKS), which needs no credential management. For service-principal auth, set:

```bash
export AZURE_TENANT_ID=<tenant>
export AZURE_CLIENT_ID=<app-id>
export AZURE_CLIENT_SECRET=<secret>
```

**BigQuery (service account)**

`google-cloud-bigquery` uses Application Default Credentials. For local development, point to a service-account key file:

```bash
export GOOGLE_APPLICATION_CREDENTIALS=/path/to/sa-key.json
```

In production on GCP (Cloud Run, GKE with Workload Identity, Compute Engine), the library picks up the attached service account by itself, with no environment variable.

The service account needs:

- `roles/bigquery.dataViewer`: read data
- `roles/bigquery.jobUser`: run queries
- `roles/bigquery.dataEditor`: create external tables (for ATTACH)
- `roles/storage.objectViewer`: read GCS objects for external tables

**Databricks (CA certificate in dev proxy environments)**

If Provisa runs behind a TLS-intercepting proxy (Charles, mitmproxy, corporate proxies), the Databricks SQL connector may reject the proxy's certificate. Pass a custom CA bundle:

```bash
export REQUESTS_CA_BUNDLE=/path/to/your/proxy-ca.pem
```

The Databricks connector inherits this from `requests`, so it needs no Databricks-specific environment variable.

### Per-engine checklist

**Databricks**

- [ ] `databricks-sql-connector` installed (default)
- [ ] Engine URL with `http_path`: `databricks://token:TOKEN@workspace.azuredatabricks.net?http_path=/sql/1.0/warehouses/xxx`
- [ ] Personal access token or service principal token
- [ ] `REQUESTS_CA_BUNDLE` set if behind TLS-intercepting proxy

**Snowflake**

- [ ] `snowflake-connector-python[pandas]` installed (default)
- [ ] Engine URL: `snowflake://user:pass@account.snowflakecomputing.com/database`
- [ ] `account` in `PROVISA_ENGINE_URL` or `federation_hints`

**BigQuery**

- [ ] `google-cloud-bigquery`, `google-cloud-bigquery-storage`, `google-cloud-storage` installed (default)
- [ ] `GOOGLE_APPLICATION_CREDENTIALS` set (dev) or workload identity configured (prod)
- [ ] `GOOGLE_CLOUD_PROJECT` set if the project cannot be inferred from the service account
- [ ] Service account has BigQuery Data Viewer + Job User roles

**Microsoft Fabric**

- [ ] `pyodbc` + `azure-identity` installed (default)
- [ ] `msodbcsql18` system driver installed
- [ ] `FABRIC_SQL_SERVER` and `FABRIC_DATABASE` set
- [ ] Azure AD auth: `az login` (dev) or managed identity / service principal (prod)
- [ ] `FABRIC_WORKSPACE_ID` set if using external object-storage links

**Azure Synapse**

- [ ] Same Python + system requirements as Fabric
- [ ] `SYNAPSE_SQL_SERVER` and `SYNAPSE_DATABASE` set
- [ ] Same Azure AD auth setup as Fabric

**ClickHouse**

- [ ] `clickhouse-connect` installed (default)
- [ ] Engine URL: `clickhouse+http://user:pass@host:8123/database`
- [ ] `secure: "true"` in `federation_hints` for TLS (port 8443)

---

## Environment Variables

| Variable | Default | Purpose |
| ---------- | --------- | --------- |
| `PG_PASSWORD` | | PostgreSQL password |
| `PROVISA_CONFIG` | `config/provisa.yaml` | Path to config file |
| `PROVISA_REDIRECT_ENABLED` | `false` | Enable large result redirect to S3 |
| `PROVISA_REDIRECT_THRESHOLD` | `100000` | Row count threshold for redirect |
| `PROVISA_REDIRECT_BUCKET` | `provisa-results` | S3 bucket |
| `PROVISA_REDIRECT_ENDPOINT` | | S3-compatible endpoint URL |
| `PROVISA_REDIRECT_TTL` | `3600` | Presigned URL TTL (seconds) |
| `REDIS_HOST` | `localhost` | Redis host |
| `REDIS_PORT` | `6379` | Redis port |
| `REDIS_PASSWORD` | | Redis password |
| `REDIS_TLS` | `false` | Enable TLS for Redis |
| `PROVISA_REDIS_HEADROOM_PERCENT` | `10` | Share of the Redis `maxmemory`, in percent, that cache writes leave free |
| `PROVISA_REDIS_MEMORY_MB` | `1024` | Memory limit, in MiB, of the Redis that `docker-compose.core.yml` starts; its `maxmemory` is 75% of it |
| `TRINO_HOST` | `localhost` | Trino federation engine coordinator host |
| `TRINO_PORT` | `8080` | Trino federation engine coordinator HTTP port |
| `PROVISA_ENGINE` | `duckdb` | Active federation engine key; overrides persisted config |
| `PROVISA_ENGINE_URL` | | Connection URL for URL-driven engines (Databricks, Snowflake, ClickHouse, BigQuery, Fabric, Synapse, SQLAlchemy) |
| `PROVISA_MATERIALIZE_URL` | | Materialization store URL override; defaults to engine's own store; on `pg`, must name the engine's database |
| `PROVISA_MSSQL_ODBC_DRIVER` | `ODBC Driver 18 for SQL Server` | ODBC driver name for Fabric / Synapse |
| `GOOGLE_APPLICATION_CREDENTIALS` | | Path to GCP service-account key JSON (BigQuery) |
| `GOOGLE_CLOUD_PROJECT` | | GCP project ID (BigQuery; inferred from service account when unset) |
| `FABRIC_SQL_SERVER` | | Microsoft Fabric SQL analytics endpoint hostname |
| `FABRIC_DATABASE` | | Fabric database name |
| `FABRIC_WORKSPACE_ID` | | Fabric workspace GUID (required for external object-storage shortcuts) |
| `SYNAPSE_SQL_SERVER` | | Azure Synapse dedicated SQL pool or serverless hostname |
| `SYNAPSE_DATABASE` | | Synapse database name |
| `AZURE_TENANT_ID` | | Azure AD tenant (service-principal auth for Fabric/Synapse) |
| `AZURE_CLIENT_ID` | | Azure AD application client ID |
| `AZURE_CLIENT_SECRET` | | Azure AD application client secret |
| `REQUESTS_CA_BUNDLE` | | Custom CA bundle path (Databricks connector, dev TLS-proxy) |
| `HF_ENDPOINT` | `https://huggingface.co` | Hugging Face hub a local embedding model is downloaded from; sets `embedding.hub_endpoint` when no value is stored |

---

## CLI Commands

The macOS installer, the Linux AppImage and `install.sh` install a `provisa` command that manages the services. The Windows installer's command has `start`, `stop`, `restart`, `status` and `open`.

```bash
provisa start              # Start all services
provisa stop               # Stop all services
provisa restart            # Restart
provisa status             # Show service health
provisa open               # Open the UI in the browser
provisa logs               # Tail service logs
provisa export             # Print current config as YAML to stdout
provisa export FILE        # Write current config as YAML to FILE
provisa import FILE        # Replace running config with YAML from FILE
```

A pip install has the [embedded command](cli.md) instead, which runs in the foreground with `provisa run`. To restart it, press Ctrl+C and run it again.

### Config promotion workflow (dev → test → prod)

Every environment-specific setting (connection strings, secrets, ports) belongs in environment variables or a secret manager, outside the exported config. The exported YAML captures your semantic model: sources, domains, roles and views.

```bash
# On dev — export after making changes in the UI
provisa export > config.yaml
git add config.yaml && git commit -m "chore: update semantic model"
git push

# On test/prod — pull and import
git pull
provisa import config.yaml
```

See also: [Environments](environments.md) explains how to manage named, schema-isolated copies of your governed model. [How to Scale](how-to-scale.md) covers process modes, query nodes and coordinators.
