# Provisa Deployment Plan

## Overview

Provisa has three packages: Core, Observability and Demo. (REQ-630) On Windows each is an installer.
On macOS `Provisa.dmg` is the one installer, and first launch downloads the rest. (REQ-227) The split is driven by
GitHub Actions' 2 GB artifact limit, which container image tarballs alone exceed. (REQ-630)
The three packages map directly to the three docker-compose layers: (REQ-630)

| Package | Services | docker-compose file |
| --------- | ---------- | --------------------- |
| **Core** | postgres, pgbouncer, redis, minio, trino, zaychik + Python backend + UI | `docker-compose.core.yml` |
| **Observability (Obs)** | otlp2parquet, otel-collector, prometheus, tempo, grafana | `docker-compose.observability.yml` |
| **Demo** | petstore-mock, graphql-demo | `docker-compose.demo.yml` |

**Dependency chain.** Core ← Obs ← Demo (demo requires obs; obs requires core). (REQ-631)

---

## Platform Matrix

| Package | macOS | Windows | Linux |
| --------- | ------- | --------- | ------- |
| Core | DMG (native venv, or user's own Docker) | NSIS .exe (native, or WSL2 + containerd) | AppImage (native venv, or bundled rootless Docker) |
| Obs | chosen at first launch (image load into user's Docker) | NSIS .exe (image load into WSL2 VM) | **bundled into Core AppImage** |
| Demo | chosen at first launch (image load into user's Docker) | NSIS .exe (image load into WSL2 VM) | **not included** |

Linux rationale: Linux users are usually server or technical installs. (REQ-227) OTel
observability is useful in production; petstore/graphql demo services are not.
One self-contained AppImage is simpler to distribute. (REQ-632)

---

## Extension Model (macOS + Windows)

On macOS the Docker tier runs on the user's own Docker (Docker
Desktop or colima); on Windows the Core installer's container tier provisions
WSL2 + containerd. (REQ-633) Obs and Demo are **extensions**: first launch on macOS, or their installers on Windows, load images into that runtime with `docker load` (or `nerdctl load` on Windows) and
drop a compose file into a well-known extensions directory. (REQ-633) Core's launcher
detects installed extensions at startup and composes the service set dynamically. (REQ-633)

### Extension directory

| Platform | Path |
| ---------- | ------ |
| macOS | `~/.provisa/extensions/` |
| Windows | `%USERPROFILE%\.provisa\extensions\` |

Each extension drops:

```bash
extensions/
  observability/
    docker-compose.observability.yml
    (obs-specific configs already in core's ~/.provisa/observability/)
  demo/
    docker-compose.demo.yml
    (demo server source already in core's ~/.provisa/demo/)
```

### Compose file assembly at launch

The launcher builds the compose file list dynamically: (REQ-633)

```yaml
core:  docker-compose.core.yml + docker-compose.app.yml + docker-compose.airgap.yml
+ obs:  + extensions/observability/docker-compose.observability.yml
+ demo: + extensions/demo/docker-compose.demo.yml
```

When an extension is installed, the launcher restarts all services together with
the expanded file list. (REQ-633) Trino picks up the OTel `JAVA_TOOL_OPTIONS` override from
`docker-compose.observability.yml` on that restart. (REQ-633)

---

## macOS Packages

### `Provisa.dmg` (`Provisa-<version>-macOS.dmg`)

`packaging/macos/build-dmg.sh` builds the one macOS installer. (REQ-227)

**Contents of the DMG**:

- `Provisa.app`: signed and notarized SwiftUI launcher (ProvisaLauncher), `first-launch.sh`, the
  `provisa` CLI and a `VERSION` file (REQ-227)
- `runtime/` (hidden): a python-build-standalone interpreter (macOS arm64) with
  `provisa[embedded]` and the built UI already installed

It holds no compose file and no container image.

**`first-launch.sh`** picks the tier from the deployment choices (REQ-976):

- **Native tier** (default): copies `runtime/` to `~/.provisa/venv` and writes `runtime: native` to
  `~/.provisa/config.yaml`. No Docker.
- **Docker tier** (the Trino engine, or Obs or Demo on Docker): gets the release assets below, loads the
  images into the user's own Docker, and writes `runtime: docker` and `image_source: tarball`. The CLI then
  runs `docker compose` with the airgap overlay.

| Release asset | Where it goes |
| ------------- | ------------- |
| `provisa-compose-<version>.tar.gz` | `~/.provisa/compose/` |
| `provisa-trino-plugins-<version>.tar.gz` | `~/.provisa/compose/trino/plugins/` |
| `provisa-trino-image-<version>.tar.gz` | `docker load` |
| `provisa-trino-tier-images-<version>.tar.gz` (the Hive metastore, MinIO and its client) | `docker load` |
| `provisa-core-images-arm64-<version>.sha256` and the assets it lists | `docker load` |
| `provisa-obs-images-<version>.tar.gz` (Obs on Docker) | `docker load`, and `extensions/observability/docker-compose.observability.yml` (REQ-633) |
| `provisa-demo-images-<version>.tar.gz` (Demo on Docker) | `docker load`, and `extensions/demo/docker-compose.demo.yml` (REQ-633) |

Each asset is looked for beside `Provisa.app`, in `~/Downloads` and on mounted volumes, then downloaded from the
release. (REQ-977) A missing compose or plugins asset stops the setup with the file's name.

An upgrade replaces the compose files, the plugins and the loaded images with the new release's, once per
release. It keeps `config/`, `db/`, `trino/` and `observability/`, which the user may have edited.

When `config.yaml` is from an earlier release, the app asks whether to overwrite it. Either answer runs
`first-launch.sh`. **Keep Current** leaves `config.yaml` as it is, upgrades the install, then runs `provisa start`.
If either stops, the app shows the error and offers to try again.
Once both succeed, the app writes its release into `.first-launch-complete` and does not ask again until an app of
another release is opened.

`packaging/macos/build-compose-asset.sh` packages the compose asset: the compose files, `config/`, `db/`, `trino/`
without its plugins, `observability/` with the OTel Java agent, and `demo/files/`.

### ProvisaLauncher changes (`ServiceStatus.swift` / `ScriptRunner.swift`)

The launcher's `provisa start` path:

1. Enumerates `~/.provisa/extensions/*/docker-compose.*.yml` at startup. (REQ-633)
2. Appends each found file to the compose file list. (REQ-633)
3. Sets `PROVISA_REDIRECT_ENABLED`, MinIO, and OTel env vars only when the obs
   extension is present. (REQ-633)

---

## Windows Packages

### Core Installer — native tier (`Provisa-Setup-<version>.exe`) (REQ-979)

`packaging/windows/build-sfx.ps1` builds the Core installer with Inno Setup. It
bundles a standalone Python runtime (python-build-standalone for
x86_64-pc-windows-msvc) with the provisa wheel + uvicorn + duckdb/pg_duckdb +
aiosqlite, and stages the built UI at `<site-packages>\static`. The base
installer ships **no Docker, no VM, and no container images**: no VirtualBox, no OVA, no Trino.

`first-launch-native.ps1` stages the runtime to `%USERPROFILE%\.provisa\runtime`
and writes config; `provisa-native.ps1` runs the two uvicorn processes (API
factory + ui_server). The macOS native tier is the parallel path; its first-launch builds `~/.provisa/venv` via `setup_native_venv`.

### Container Tier — on-demand upgrade (`Provisa-Container-Setup-<version>.exe`) (REQ-889, REQ-633)

`packaging/windows/build-container.ps1` builds a separate installer (Inno Setup)
that adds the compute stack (Trino + services) via **WSL2 + containerd**, the Windows equivalent of the macOS Docker tier. VirtualBox is never used. It bundles:

- the compose tree (core/app/airgap/observability/demo, config, db, trino config
  minus plugins),
- the core image tarballs (`docker-images-core-amd64` from CI),
- `nerdctl-full-<ver>-linux-amd64.tar.gz`,
- a WSL base rootfs (`rootfs.tar.gz`).

`install-container.ps1` steps:

1. Enable WSL2 (`wsl --install --no-distribution`, `--set-default-version 2`).
2. `wsl --import provisa %USERPROFILE%\.provisa\wsl\provisa rootfs.tar.gz --version 2`.
3. `wsl/provision-containerd.sh` installs nerdctl-full; `wsl/start-containerd.sh`
   starts containerd (no systemd in WSL2 by default).
4. `nerdctl load` each core image tarball.
5. Copy the compose tree to `/opt/provisa/compose` inside the distro.
6. Write config `runtime: container`, stop the native tier, start the stack.

`provisa-container.ps1` routes compose through
`wsl -d provisa -u root sh -c 'cd /opt/provisa/compose && nerdctl compose -f ... <cmd>'`,
mirroring the `RUNTIME=docker` routing in `scripts/provisa`. WSL2 forwards
`localhost` ports, so the UI/API are reachable at `http://localhost:3000`/`:8000`.
The tier is additive and reversible: switch back to the native tier with
`provisa-native.ps1`; `uninstall.ps1` unregisters the WSL distro.

### Obs Installer (`Provisa-Obs-Setup-<version>.exe`) — container tier

**`install-obs.ps1` steps**:

1. Check the container-tier runtime exists and is running. (REQ-633)
2. `docker load` each obs image tarball into the runtime. (REQ-633)
3. Write `%USERPROFILE%\.provisa\extensions\observability\docker-compose.observability.yml`. (REQ-633)
4. Prompt user to restart Provisa.

**Build script**: `packaging/windows/build-installer-obs.ps1`

### Demo Installer (`Provisa-Demo-Setup-<version>.exe`)

Requires Obs installer. (REQ-631)

Same pattern as obs: it loads demo images and writes the extension compose file. (REQ-633)

**Build script**: `packaging/windows/build-installer-demo.ps1`

### Container-tier CLI extension detection

The container-tier CLI uses the same extension detection as ProvisaLauncher:
enumerate `$env:USERPROFILE\.provisa\extensions\*/docker-compose.*.yml` and
append to the compose file list. (REQ-633)

---

## Linux AppImage

Two tiers, in parity with the macOS DMG (native venv default, Docker for Trino/obs):

- **Native tier** (default, `engine=duckdb`, no Docker obs/demo): `first-launch.sh`
  `setup_native_venv` builds `~/.provisa/venv` from the bundled bare interpreter,
  installing `provisa[embedded]` from PyPI online (pinned via `${APPDIR}/VERSION`)
  or `--no-index --find-links ${APPDIR}/wheels` airgapped. Writes `runtime: native`.
  Single-node; `--role secondary` is rejected. No Docker.
- **Docker tier** (Trino engine and/or obs/demo on Docker): starts the **bundled
  rootless dockerd** (`${APPDIR}/bin/dockerd-rootless.sh`), acquires the core image
  assets listed in `provisa-core-images-amd64-<ver>.sha256` **on demand** (local-first
  beside the AppImage for airgap, else download; one asset per image, a large image in
  parts, each under GitHub's 2 GiB asset limit), checks each against its sha256,
  `docker load`s them, and runs `docker compose`.
  Writes `runtime: bundled`, `image_source: tarball`. No VM: Linux runs containers natively.

`packaging/linux/build-appimage.sh` builds a **slim** AppImage: the native
`python-base/` + `wheels/` + `ui-dist/` payload (`bundle_native_payload`) plus the
rootless-docker binaries and compose files, but **not** the container images
(native payload + images would exceed GitHub's 2 GB asset limit). The Docker tier
pulls the amd64 image zip on demand. MinIO is a core service (REQ-561). No demo. (REQ-632)

### `save_images()` target list (Docker tier)

```bash
# Core
"pgvector/pgvector:pg16-trixie"
"edoburu/pgbouncer:latest"
"redis:7-alpine"
"minio/minio:latest"
"trinodb/trino:481"
"provisa/zaychik:local"   # built from source

# Obs (bundled directly — no separate download on Linux)
"ghcr.io/smithclay/otlp2parquet:0.12.0"
"otel/opentelemetry-collector-contrib:0.99.0"
"prom/prometheus:v2.51.2"
"grafana/tempo:2.4.1"
"grafana/grafana:10.4.2"
```

### `build_appdir()` + `bundle_native_payload()`

- `bundle_native_payload` stages `python-base/` (bare python-build-standalone),
  `wheels/` (Linux x86_64 wheelhouse), and `ui-dist/` into the AppDir; writes
  `${APPDIR}/VERSION`.
- Copies `docker-compose.core.yml` + `docker-compose.observability.yml` into
  `${APPDIR}/compose/` for the Docker tier.
- No demo compose file in the bundle (REQ-632)

### `first-launch.sh` (Linux) — Docker-tier start command

```bash
docker compose \
  -f compose/docker-compose.core.yml \
  -f compose/docker-compose.observability.yml \
  -f compose/docker-compose.app.yml \
  -f compose/docker-compose.airgap.yml \
  up -d
```

---

## CI / GitHub Actions

macOS and Linux have one installer each, and Windows has one per package. (REQ-630) Each job uploads its artifact
separately, staying under the 2 GB GitHub artifact limit. (REQ-630)

```yaml
jobs:
  build-macos-core:
    outputs: Provisa-<version>.dmg

  package-compose-tree:
    outputs: provisa-compose-<version>.tar.gz   # the macOS Docker tier's compose files

  build-windows-core:
    outputs: Provisa-Setup-<version>.exe

  build-windows-obs:
    outputs: Provisa-Obs-Setup-<version>.exe

  build-windows-demo:
    outputs: Provisa-Demo-Setup-<version>.exe

  build-linux:
    outputs: Provisa-<version>.AppImage   # core + obs, no demo
```

All jobs are independent and run in parallel. (REQ-630) Demo jobs have a logical
dependency on obs (checked at install time by the installer script, not
enforced by CI). (REQ-631)

---

## Dev Environment

The dev environment mirrors the packaged product's compose layers but with the
Python backend and UI running on the **host** (uvicorn + vite), not in
containers. (REQ-634) This means `docker-compose.app.yml` is **never used in dev**, because it would bind ports 8000 and 3000 to containerized services, conflicting with the
local processes. (REQ-634)

### Compose stacks

| Mode | Compose files used |
| ------ | -------------------- |
| Core only | `core.yml` + `dev-install.yml` |
| Core + Obs | `core.yml` + `dev-install.yml` + `observability.yml` |
| Core + Obs + Demo | `core.yml` + `dev-install.yml` + `observability.yml` + `demo.yml` |

`docker-compose.app.yml` and `docker-compose.airgap.yml` are **packaged-product only** and never included in dev. (REQ-634)

### Port map

All service ports are exposed to the host by `dev-install.yml` (core services)
or `observability.yml` (obs services). The local backend connects to everything
via `localhost`. (REQ-634)

| Port | Service | Who binds it |
| ------ | --------- | -------------- |
| 5432 | postgres | `dev-install.yml` |
| 6432 | pgbouncer | `dev-install.yml` |
| 6379 | redis | `dev-install.yml` |
| 8080 | trino | `dev-install.yml` |
| 8480 | zaychik (Flight SQL proxy) | `dev-install.yml` |
| 9000 | minio S3 | `dev-install.yml` |
| 9001 | minio console | `dev-install.yml` |
| 4317 | otel-collector gRPC | `observability.yml` |
| 4318 | otel-collector HTTP | `observability.yml` |
| 4319 | otlp2parquet HTTP | `observability.yml` |
| 9090 | prometheus | `observability.yml` |
| 3100 | grafana | `observability.yml` |
| 18080 | petstore-mock | `demo.yml` |
| 4000 | graphql-demo | `demo.yml` |
| **8000** | **Python backend (uvicorn)** | **host process — never containerised in dev** |
| **3000** | **UI (vite dev server)** | **host process — never containerised in dev** |

Ports 8000 and 3000 must never appear in any dev compose file. (REQ-634) Any future
compose overlay that adds a service binding those ports would silently break the
dev environment.

### Backend OTel endpoint in dev

`docker-compose.app.yml` points the containerised backend to
`http://otel-collector:4317` (Docker-internal gRPC). The local backend cannot
reach that hostname. (REQ-634)

When obs is active in dev, `start-ui-install.sh` sets: (REQ-330)

```bash
OTEL_EXPORTER_OTLP_ENDPOINT="http://localhost:4319"   # OTLP HTTP to otlp2parquet, host-exposed
OTEL_SERVICE_NAME="provisa"
```

When obs is not active, these vars are unset (spans are dropped). (REQ-330)

### `start-ui-install.sh` modes

```bash
./start-ui-install.sh              # core only
./start-ui-install.sh --demo       # core + obs + demo  (--demo always implies obs)
```

There is intentionally no `--obs` flag without demo. In dev, running obs
without demo data produces an empty Grafana/Tempo dashboard, which is not
useful. (REQ-634) The flag may be added later if needed.

---

## Shipped Components

The three-package split, the extension/detection model, the per-OS installers,
and the parallel CI jobs are shipped. (REQ-630, REQ-631, REQ-632, REQ-633)

- **`docker-compose.observability.yml`** is self-contained.
- **`docker-compose.dev-install.yml`** binds core service ports (including minio).
- **`start-ui-install.sh`** does dynamic compose assembly with demo-conditional env vars,
  and sets `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4319` + `OTEL_SERVICE_NAME`
  on the backend env when demo is active.
- **`build-dmg.sh`** builds `Provisa.dmg`, the one macOS installer.
- **`build-compose-asset.sh`** packages the compose files the macOS Docker tier downloads.
- **ProvisaLauncher** does extension detection in `ServiceStatus.swift` / compose assembly.
- **`first-launch.sh` (macOS)** gets the Docker tier's files and adds the obs and demo extensions when chosen.
- **`build-sfx.ps1`** builds the native Core installer (embedded Python, no images).
- **`build-installer-obs.ps1`** builds the Windows obs installer (container tier).
- **`build-installer-demo.ps1`** builds the Windows demo installer (container tier).
- **`provisa-native.ps1`** runs the native tier; the container-tier CLI does extension detection.
- **`build-appimage.sh`** bundles core + obs images with always-on obs compose, no demo.
- **CI workflow** runs three parallel build jobs per platform.
