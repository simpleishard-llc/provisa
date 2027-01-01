# syntax=docker/dockerfile:1
# Stage 1: provisa's wheel (REQ-2194), a platform wheel because it carries provisa._encoders,
# Provisa's Rust encoders compiled by setuptools-rust. The stage runs on the BUILD machine and
# cross-compiles for the target with zig (scripts/cargo-zigbuild-manylinux), so an arm64 image
# built on an amd64 runner compiles natively, not under QEMU, and the wheel links against glibc
# 2.28, the manylinux_2_28 tag it carries. The provisa-wheel stage is that wheel alone:
# scripts/build-wheel.sh builds every Linux provisa wheel with it (the release's, the AppImage's)
# (docker build --target provisa-wheel --output type=local,dest=DIR). It carries whatever UI and
# config build-wheel.sh staged into provisa/_ui and provisa/_config; the image serves static/.
FROM --platform=$BUILDPLATFORM rust:1.95.0-slim-trixie AS rust-toolchain

FROM --platform=$BUILDPLATFORM python:3.12-slim AS provisa-wheel-build
ARG TARGETARCH
# A host C compiler for the build scripts of the crates' dependencies.
RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc libc6-dev \
 && rm -rf /var/lib/apt/lists/*
COPY --from=rust-toolchain /usr/local/cargo /usr/local/cargo
COPY --from=rust-toolchain /usr/local/rustup /usr/local/rustup
ENV CARGO_HOME=/usr/local/cargo RUSTUP_HOME=/usr/local/rustup PATH=/usr/local/cargo/bin:$PATH
ENV PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=10
# zig on PATH: the build runs in an isolated environment whose python has no ziglang.
RUN pip install --no-cache-dir "build==1.6.1" "cargo-zigbuild==0.24.0" "ziglang==0.17.1" \
 && ln -s "$(python -c 'import os, ziglang; print(os.path.dirname(ziglang.__file__))')/zig" /usr/local/bin/zig \
 && zig version
COPY scripts/cargo-zigbuild-manylinux /usr/local/bin/
WORKDIR /src
COPY pyproject.toml MANIFEST.in README.md ./
COPY rust/encoders/ ./rust/encoders/
COPY rust/pgwire/ ./rust/pgwire/
COPY rust/ops/ ./rust/ops/
COPY rust/connectors/ ./rust/connectors/
COPY vendor/buenavista/ ./vendor/buenavista/
COPY provisa/ ./provisa/
# --plat-name names the wheel's platform; a cross-compiled module is named _encoders.so, which
# CPython imports on either architecture (the wheel's tag says which one it is for).
RUN case "$TARGETARCH" in \
      amd64) arch=x86_64 ;; \
      arm64) arch=aarch64 ;; \
      *) echo "provisa wheel: no Rust target for $TARGETARCH" >&2; exit 1 ;; \
    esac \
 && rustup target add "$arch-unknown-linux-gnu" \
 && CARGO=cargo-zigbuild-manylinux CARGO_BUILD_TARGET="$arch-unknown-linux-gnu" \
    PYO3_CROSS_PYTHON_VERSION=3.12 \
    python -m build --wheel --outdir /wheels "-C--build-option=--plat-name=manylinux_2_28_$arch"

FROM scratch AS provisa-wheel
COPY --from=provisa-wheel-build /wheels/ /

# The files provisa_notebook.build downloads (Pyodide and its packages, each checked against a
# recorded sha256). Empty here, so a plain `docker build` downloads them from Pyodide's CDN. A build
# given `--build-context pyodide-downloads=DIR` has DIR in this stage's place, and the build takes
# from it every file `python -m provisa_notebook.build --download-only` put there: CI fills DIR
# once per pin (.github/actions/pyodide-downloads) and no image build asks the CDN again.
FROM scratch AS pyodide-downloads

# The provisa-duckdb-ext wheels the build's own run built (REQ-294). Empty here, so a plain
# `docker build` takes them from the release's Pages index. A build given
# `--build-context duckdb-ext-wheels=DIR` has DIR in this stage's place, and the stage step below
# gives pip DIR as a find-links source beside its indexes. Every CI and release build passes one:
# the Pages index holds only what a release already published, and an image is built before its
# own release publishes anything (run 45030695628). CI fills DIR with the runner's platform's wheels
# (.github/actions/duckdb-ext-wheels); a release with every platform's (build-duckdb-extensions).
FROM scratch AS duckdb-ext-wheels

# The pgwire connector bundles the build's own run already staged (REQ-294, REQ-1989 amended
# 2026-11-24). Empty here, so a plain `docker build` stages them from the Maven repository. A build
# given `--build-context pgwire-bundles=DIR` has DIR in this stage's place, and the stage step takes
# each bundle DIR holds from it (stage_pgwire_bundles' seed) and asks the repository for none of
# them: CI fills DIR with .github/actions/pgwire-bundles, once per pin (Docker Image run
# 48075348789 fetched all of them from repo1.maven.org inside the build and was refused with 429).
FROM scratch AS pgwire-bundles

# Stage 2: install Python deps from pre-built wheels (stays on builder layer only)
FROM python:3.12-slim AS installer
WORKDIR /app
# pip's 15 s default read timeout ended release 510's ninth image build mid-download (run
# 44446333901, TimeoutError in ssl read); a read that times out partway is not retried.
ENV PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=10
COPY pyproject.toml .
COPY vendor/ ./vendor/
# [firebase] pulls firebase-admin — the container is the single artifact for cloud deploys where
# Firebase is a first-class IdP (REQ-1266). Without it FirebaseAuthProvider raises ImportError and
# every authenticated request 500s. The desktop wheel keeps firebase optional; the image bakes it in.
# [vector] pulls sentence-transformers — the demo config (provisa-install.yaml) registers a
# huggingface vector_models entry so MCP catalog search (REQ-1008) works out of the box.
# torch is pre-installed from the CPU wheel index: the default amd64 torch is the CUDA build,
# ~2.5 GiB of GPU libraries this CPU-only container never loads — it pushed the core-images
# release tarballs past GitHub's 2 GiB per-asset limit (alpha.308/309 publish failures).
# REQ-1443: PROVISA_EXTRAS is the build-time extra set. The DEFAULT is what the cloud plane ships —
# adding [soda] to the default would put an Elastic-License-2.0 component into the hosted service,
# which its terms forbid. A self-hosted build opts in explicitly:
#   docker build --build-arg PROVISA_EXTRAS=firebase,vector,soda .
# Every package at the version uv.lock pins — the versions the tests ran on — never pip's newest
# (an unpinned install shipped sqlglot 30.23 while the suite ran 30.9). torch comes from the CPU
# index at the locked version: the lock takes Linux's torch from that index ([tool.uv.sources]), so
# its line is the `+cpu` one; the export names no index, so it is installed on its own.
ARG PROVISA_EXTRAS=firebase,vector
COPY uv.lock .
# REQ-2071: provisa-notebook (the Data Science area's Pyodide) is a dependency that lives beside
# provisa in this repository. Its assets are fetched and built here, with the provisa-client wheel
# they carry, and it is installed as a package (the lock names it as an editable path, which the
# runtime stage would not have).
COPY provisa-notebook/ ./provisa-notebook/
COPY provisa-client/ ./provisa-client/
# The build-tool uv stays out of /usr/local/bin: the uv wheel (a provisa dependency) installs its
# executable there, where code sources find it (REQ-1993, find_uv_bin); 515's cleanup of a build
# uv at that path deleted it and every code source failed with UvNotFound.
COPY --from=ghcr.io/astral-sh/uv:0.11.19 /uv /opt/uv-build/uv
RUN --mount=type=bind,from=pyodide-downloads,target=/pyodide-downloads,rw \
    /opt/uv-build/uv export --frozen --no-dev --no-emit-project --no-hashes --no-annotate --no-header \
      $(echo "${PROVISA_EXTRAS}" | tr ',' '\n' | sed 's/^/--extra /') -o /tmp/locked.txt \
 && grep -vE '^(torch|triton|nvidia-|cuda-|-e )' /tmp/locked.txt > /tmp/requirements.txt \
 && pip install --no-cache-dir "$(grep -E '^torch==[^ ]+\+cpu ' /tmp/locked.txt | cut -d' ' -f1)" \
      --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir --no-deps -r /tmp/requirements.txt \
 && PROVISA_NOTEBOOK_DOWNLOADS=/pyodide-downloads PYTHONPATH=provisa-notebook \
      python -m provisa_notebook.build > /dev/null \
 && pip install --no-cache-dir --no-deps ./provisa-notebook \
 && rm -rf /opt/uv-build /tmp/locked.txt /tmp/requirements.txt provisa-notebook provisa-client
# REQ-2194: provisa itself, from stage 1's wheel: buenavista, provisa's metadata and its compiled
# encoders. The runtime runs the source tree it copies to /app/provisa, so the wheel's provisa
# package is set aside here, its compiled module kept for that tree (and imported first, so an
# image without it is never built).
COPY --from=provisa-wheel-build /wheels/ /tmp/provisa-wheel/
RUN pip install --no-cache-dir --no-deps /tmp/provisa-wheel/provisa-*.whl \
 && python -c "import provisa._encoders.pgwire" \
 && mkdir -p /encoders \
 && mv /usr/local/lib/python3.12/site-packages/provisa/_encoders.* \
      /usr/local/lib/python3.12/site-packages/provisa/provisa-connectors /encoders/ \
 && rm -rf /usr/local/lib/python3.12/site-packages/provisa /tmp/provisa-wheel

# Stage 3: render_graph's renderer (REQ-1990) — the UI's own Cytoscape stylesheet and layouts,
# bundled with the packages provisa-ui/graph-render's lockfile pins, drawn by Node into a PNG.
# npm and the build tools stay in this stage; the runtime takes node, the bundle and the two
# packages the bundle loads at run time (jsdom, and canvas with its native build for this arch).
FROM node:24.22.3-bookworm-slim@sha256:dc26ae92c9fb15cf6b1d63e20f0944b2efe0f115b20e00be48fb23fceb061c54 AS graph-render
WORKDIR /build/provisa-ui
COPY provisa-ui/graph-render/package.json provisa-ui/graph-render/package-lock.json ./graph-render/
RUN cd graph-render && npm ci --no-audit --no-fund
COPY provisa-ui/graph-render/src ./graph-render/src
COPY provisa-ui/src/components/graph ./src/components/graph
COPY provisa-ui/src/components/provisa-graph ./src/components/provisa-graph
COPY provisa-ui/src/theme/palette.ts ./src/theme/palette.ts
COPY provisa-ui/src/pages/nl/bars.ts ./src/pages/nl/bars.ts
RUN cd graph-render && npm run build && npm prune --omit=dev

# Stage 4: the React SPA the UI server serves from static/, built here so an image built from a
# source checkout serves the UI with no Node on the host (a checkout's static/ is empty, and the UI
# container answered GET / with 503 "UI not bundled"). The same build as the release's wheel job:
# `npm ci` and `npm run build` in provisa-ui, whose prebuild renders the offline MkDocs site
# (provisa-ui/scripts/build-docs-site.mjs: scripts/gen_docs_index.py from the READMEs, then mkdocs
# with mkdocs.yml's hooks) into the build, with the packages .github/actions/docs-site-deps
# installs. `tsc -b` also checks a test that imports scripts/gen-site-source-picker.mjs. The repo's
# layout is kept under /build so every relative path resolves as it does in a checkout.
FROM node:24.22.3-bookworm-slim@sha256:dc26ae92c9fb15cf6b1d63e20f0944b2efe0f115b20e00be48fb23fceb061c54 AS ui-build
ENV PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=10
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv \
 && rm -rf /var/lib/apt/lists/* \
 && python3 -m venv /opt/docs-site \
 && /opt/docs-site/bin/pip install --no-cache-dir mkdocs-material pymdown-extensions mkdocs-static-i18n
ENV PATH=/opt/docs-site/bin:$PATH
WORKDIR /build/provisa-ui
COPY provisa-ui/package.json provisa-ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY provisa-ui/ ./
COPY site/functions /build/site/functions
# REQ-1795: the reply emoji table, which the emoji picker imports from Polly's package.
COPY provisa/api/mcp/reply_emoji.json /build/provisa/api/mcp/reply_emoji.json
COPY mkdocs.yml README*.md /build/
COPY docs/ /build/docs/
COPY scripts/gen_docs_index.py scripts/mkdocs_hooks.py scripts/mkdocs_search_per_locale.py \
     scripts/gen-site-source-picker.mjs /build/scripts/
RUN npm run build && test -f dist/index.html

# Stage 5: lean runtime image — no wheels, only app source + installed packages
FROM python:3.12-slim
WORKDIR /app
ENV PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=10
# REQ-1992: an org may keep its file folder encrypted (gocryptfs over FUSE). The container needs
# /dev/fuse and CAP_SYS_ADMIN for it (docker-compose.app.yml, the Helm chart); without them the
# setting is refused by name and plain folders are unaffected.
RUN apt-get update \
 && apt-get install -y --no-install-recommends gocryptfs fuse3 \
 && rm -rf /var/lib/apt/lists/*
# The Fabric and Synapse engines and the SQL Server warehouse replica target connect through
# pyodbc, which loads the unixODBC driver manager (libodbc.so.2) and Microsoft's "ODBC Driver 18
# for SQL Server" by name (federation/mssql_warehouse_runtime.py). Without the driver manager the
# engine registry could not import them and every Sources page answered 500. Microsoft publishes
# the driver only from its own apt repository; the same install as CI's mssql-odbc action. Its
# Debian 13 repository is signed with the 2025 key (EE4D7792F748182B), so the keyring holds both.
# Every fetch carries that action's retry and timeout options: packages.microsoft.com answered 429
# to a single request for each key and failed the packaging build (run 53144037487). Each key goes
# to a file first, so one that never arrives fails the step: this shell reports only a pipeline's
# last command.
RUN curl_opts="--fail --silent --show-error --location --connect-timeout 20 --max-time 120 --retry 5 --retry-all-errors" \
 && apt_opts="-o Acquire::Retries=5 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30" \
 && apt-get $apt_opts update \
 && apt-get $apt_opts install -y --no-install-recommends curl gnupg ca-certificates \
 && . /etc/os-release \
 && curl $curl_opts -o /tmp/microsoft.asc https://packages.microsoft.com/keys/microsoft.asc \
 && curl $curl_opts -o /tmp/microsoft-2025.asc https://packages.microsoft.com/keys/microsoft-2025.asc \
 && gpg --batch --dearmor < /tmp/microsoft.asc > /usr/share/keyrings/microsoft-prod.gpg \
 && gpg --batch --dearmor < /tmp/microsoft-2025.asc >> /usr/share/keyrings/microsoft-prod.gpg \
 && rm /tmp/microsoft.asc /tmp/microsoft-2025.asc \
 && curl $curl_opts -o /etc/apt/sources.list.d/mssql-release.list \
      "https://packages.microsoft.com/config/debian/${VERSION_ID}/prod.list" \
 && apt-get $apt_opts update \
 && ACCEPT_EULA=Y apt-get $apt_opts install -y --no-install-recommends msodbcsql18 unixodbc \
 && odbcinst -q -d -n "ODBC Driver 18 for SQL Server" \
 && apt-get purge -y curl gnupg && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*
COPY --from=installer /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=installer /usr/local/bin /usr/local/bin
COPY main.py pyproject.toml ./
COPY provisa/ ./provisa/
# REQ-2194, REQ-2267: provisa's compiled encoders, its connectors' worker and their notices, from
# provisa's wheel (stage 2).
COPY --from=installer /encoders/ ./provisa/
RUN python -c "import provisa._encoders.pgwire" && test -x provisa/provisa-connectors
# REQ-1993: code sources build with the uv wheel's executable; no image is built without it.
RUN python -c "from uv import find_uv_bin; find_uv_bin()"
# REQ-294: the image is built with its assets inside it: every DuckDB extension and connector bundle
# for this image's DuckDB and architecture, from the build's package index and Maven repository. The
# runtime only LOADs and refuses by name what is missing; the build stops if anything is. The image
# is the one source of provisa here (/app, not site-packages), so this runs without -I.
ENV PROVISA_DUCKDB_EXT_DIR=/opt/provisa/duckdb-ext
ENV PROVISA_RUNTIME_DEPS_CACHE=/opt/provisa/runtime-deps
# Where that directory is empty, the index pip is configured for serves them.
# Neither source holding a wheel stops the build by name (stage_duckdb_extensions.pip_download).
RUN --mount=type=bind,from=duckdb-ext-wheels,target=/duckdb-ext-wheels \
    --mount=type=bind,from=pgwire-bundles,target=/pgwire-bundles \
    PIP_FIND_LINKS=/duckdb-ext-wheels PROVISA_PGWIRE_BUNDLE_SEED=/pgwire-bundles \
    python -m provisa.runtime_deps.stage_assets
# REQ-2006: the runtimes a Python or Node code source's host runs with (pyarrow; node, apache-arrow,
# typescript), in the image's cache: the demo templates are prepared by this image under the build
# runner's uid, which cannot write this root-owned cache, and a demo node fetches nothing at run time.
RUN python -m provisa.runtime_deps.stage_code_runtimes
# REQ-2194: the wheel itself, kept for the code images this server builds: their PostgreSQL
# front end writes its rows with the encoders the wheel carries (codesource/image_build.py takes
# them from the wheel for the image's architecture, and refuses a build it has no wheel for).
COPY --from=provisa-wheel-build /wheels/ /opt/provisa-wheels/
ENV PROVISA_WHEELHOUSE=/opt/provisa-wheels
# render_graph draws with Node (maintainer, 2026-10-12: "add node to the image and render PNG").
# Labels need a font: fontconfig's sans-serif is DejaVu Sans.
COPY --from=graph-render /usr/local/bin/node /usr/local/bin/node
COPY --from=graph-render /build/provisa-ui/graph-render/dist ./provisa/_graph_render/dist
COPY --from=graph-render /build/provisa-ui/graph-render/node_modules ./provisa/_graph_render/node_modules
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*
# REQ-2227: a Rust source is prepared on this server like any other code source. Its host links
# self-contained (musl, rust-lld), but build scripts and procedural macros (serde's derive among
# them) are compiled and linked for this machine by its C compiler, `cc` (rustlang/toolchain.py).
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev \
 && rm -rf /var/lib/apt/lists/*
# A files source is served by the Calcite pgwire connector server, which runs in a JVM (JPype
# finds it by JAVA_HOME). The connector is built for Java 21 (askamerica-engine, release 21).
COPY --from=eclipse-temurin:21-jre-noble@sha256:000fd431958bc81a24abe1e8e5f0f0fd3ae365a594bd50aadb20696805f9408c \
     /opt/java/openjdk /opt/java/openjdk
ENV JAVA_HOME=/opt/java/openjdk
ENV PATH="/opt/java/openjdk/bin:${PATH}"
# The React SPA, built by the ui-build stage (stage 4); ui_server.py serves static/.
COPY --from=ui-build /build/provisa-ui/dist/ ./static/
# Bake ONLY the shipped runtime configs — NEVER the whole config/ dir. A blanket copy also
# baked the dev-local config/provisa.yaml (a divergent 909-line config) into the image; a
# secondary that loaded it registered a DIFFERENT source set than the primary's demo config
# and crashed the shared control plane with a duplicate domain+table registration. Every
# cluster node must load the byte-identical baked config, so bake an explicit, minimal set:
# the demo (provisa-install.yaml, auth: none), the wizard base skeleton
# (provisa-install-base.yaml), the engine capability + pg-extension catalogs, the custom
# connector registry (REQ-1177), and the pgbouncer config. The demo config resolves its
# SQLite paths via ${env:PROVISA_DEMO_DIR}; stage that sample data under /app/config/demo/files
# — NOT /app/demo, which docker-compose.app.yml bind-mounts (./demo) and would shadow.
COPY config/capabilities.yaml config/pg_extension_catalog.yaml config/custom_connectors.yaml \
     config/provisa-install.yaml config/provisa-install-base.yaml \
     config/provisa-control-plane-base.yaml \
     config/provisa-sandbox-regions.yaml ./config/
COPY config/pgbouncer/ ./config/pgbouncer/
COPY demo/files/pet_store.sqlite demo/files/inquiries.sqlite ./config/demo/files/
# REQ-2282: the demo's reference documents, loaded into its library at start.
COPY demo/files/documents/ ./config/demo/files/documents/
# Every demo source in provisa-install.yaml must resolve on a demo deploy, and two of them are
# served by Provisa's own mock backends (petstore-mock:8080, graphql-demo:4000). Their only
# runtime deps — starlette/uvicorn/strawberry — are already in this image, so the compose demo
# overlay runs them from this same image rather than pulling two more. Staged under
# /app/config/demo/servers for the same reason as the sample data: /app/demo is bind-mounted
# by docker-compose.app.yml and would shadow whatever is baked there.
COPY demo/petstore_server/server.py demo/petstore_server/openapi.json ./config/demo/servers/petstore/
COPY demo/graphql_server/server.py ./config/demo/servers/graphql/
COPY demo/grpc_server/server.py ./config/demo/servers/grpc/
# The shared lane's queue policy. k8s_provisioner.shared_resource_groups() reads this exact
# file and writes it into the shard's ConfigMap (REQ-1450), so the control-plane image needs
# it even though this node runs no Trino of its own; without it the boot wake dies with
# FileNotFoundError before the app finishes starting.
COPY trino/etc/resource-groups.json ./trino/etc/resource-groups.json

EXPOSE 8000 3000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-keep-alive", "620", "--timeout-graceful-shutdown", "10"]
