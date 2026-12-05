# Copyright (c) 2026 Kenneth Stott
# Canary: 0a3cf56a-218b-48e7-af83-f7697822fe06
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Build, publish and pull a named demo's bundle (REQ-2049, REQ-2006).

A demo's data is landed once, when its bundle is built -- never at a visitor's request and never
where the demo runs:

``build <name> --out DIR``
    1. the demo's directory is copied to a scratch directory, and its own data stores come up from
       its docker-compose.yml on ports of the build's own, traffic generator (seeder) included --
       the weblogs demo's writes its log files into the copy's ``logs/``; a demo with a
       ``setup.yaml`` is then set up against those stores, by a Provisa server on the demo's own
       config.yaml with a throwaway control plane (scripts/run_demo_setup.py, REQ-2016) -- the
       sonnets demo's embeds its lines into Qdrant and writes its echoes; a demo with bitemporal
       views (REQ-1162) then has their append logs -- the history its setup's steps gave them --
       written out as ``seeded/views.duckdb`` and ``seeded/views.json``, with the records of the
       refreshes that built it (``seeded/refresh_lineage.parquet``, REQ-862), which its template
       and each sandbox start from; and a demo whose setup profiles has its profile runs written
       out as ``seeded/profile_results.json`` (REQ-2052), which its template loads; and a demo whose
       setup scans documents for terms has its scans written out as ``seeded/term_scans.json``
       (REQ-2201), which its template loads;
    2. a sandbox tier runs on a throwaway embedded control plane in seeding mode
       (``PROVISA_DEMO_SEED_EXPORT=true``): it lands the demo's template from those stores and
       writes the seed -- ``seeded/replicas.duckdb`` and ``seeded/replicas.json``
       (provisa/api/demo_replicas.py);
    3. each data store is dumped by its ``com.provisa.demo.role``, for the demo's run-time compose
       file (docker-compose.run.yml) to load and restore: a Postgres store (``rdb``) one
       plain dump a database, ``dump/<service>/<database>.sql`` (with ``dump/load-postgres.sh``),
       a Qdrant store (``vector``) as one snapshot a collection,
       ``dump/<service>/<collection>.snapshot``, a MongoDB store (``document``) as one archive,
       ``dump/<service>.archive.gz``, an Elasticsearch store (``search``) as a snapshot repository,
       ``dump/<service>/``, and a Neo4j store (``graph``) as ``dump/<service>/neo4j.dump``;
    4. everything is taken down, and the copy is packed (provisa/core/demo_bundles.py) as
       ``DIR/<name>-<version>.tar.gz``, version ``<UTC minute>-<commit>``.

``push BUNDLE``
    publishes it as ``<name>-<version>``; a version already published is refused. The
    publisher's credentials are PROVISA_DEMO_REGISTRY_USER and PROVISA_DEMO_REGISTRY_TOKEN.

``pin <name>,... --commit SHA --out FILE``
    writes the pins file of the build of commit SHA (REQ-2006, amended 2026-12-05): for each demo,
    the newest version published from SHA or a commit before it in this checkout's history. A
    bundle built from a later commit, or from one outside that history (a dispatch on another
    branch), is never pinned. A demo with no such version is left out, named on stderr: the node
    keeps the bundle it has and refuses to pull another (scripts/demo_stores_sync.sh).

``pull <name>[@<version>] --into DIR``
    unpacks the bundle (the version the build pins unless one is named) into
    ``DIR/<name>/<version>`` and prints that directory. A version already there is not fetched
    again: a version names one bundle forever.

Usage: python scripts/demo_bundle.py build weblogs --out dist/demos
       python scripts/demo_bundle.py push dist/demos/weblogs-202610141530-1a2b3c4d5.tar.gz
       python scripts/demo_bundle.py pin weblogs,sonnets --commit "$(git rev-parse HEAD)" \
           --out provisa/_config/demo-bundle-pins.yaml
       python scripts/demo_bundle.py pull weblogs --into ~/.provisa/demos
"""

# Requirements: REQ-2049, REQ-2006

from __future__ import annotations

import argparse
import datetime
import gzip
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from collections.abc import Callable
from typing import Any, NamedTuple

import httpx
import yaml

_REPO = Path(__file__).resolve().parents[1]
#: What a demo's own Postgres container loads the bundle's dumps with (dump/load-postgres.sh).
LOAD_POSTGRES = _REPO / "scripts" / "demo_run" / "load-postgres.sh"
#: The images a demo's relational store is Postgres in, dumped with pg_dump: Postgres itself, and
#: Postgres with pgvector (the cloudpolicy demo's clause embeddings).
POSTGRES_IMAGES = ("postgres:", "pgvector/pgvector:")
sys.path.insert(0, str(_REPO))

from provisa.core import demo as demo_module  # noqa: E402
from provisa.core import demo_bundles as bundles  # noqa: E402

_NAMED = _REPO / "demo" / "named"
# The org the setup server runs as, whose store its views are built in.
_SETUP_ORG = "default"
# What a build leaves behind in a demo's directory that is not the demo's: an earlier build's seed
# and dumps, and the seeder's marker volume.
_NOT_COPIED = ("seeded", "dump", "data")
# A small image to hand the stores' files back with (Stores.down).
_CHOWN_IMAGE = "busybox:1.36.1"
_PORT_VAR = re.compile(r"\$\{([A-Z][A-Z0-9_]*_PORT):-\d+\}")
# A variable the demo's config.yaml reads: ${env:NAME} or ${env:NAME:-default}.
_CONFIG_VAR = re.compile(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)")


def _config_env(demo: Path) -> dict[str, str]:
    """What this process holds of the variables the demo's config.yaml reads -- the account key of
    a source landed in the build (a govdata source's ASKAMERICA_API_KEY) -- for the servers the
    build starts: their environment is otherwise only the build's own. A variable this process does
    not hold is left out; the config's own default (or its refusal) then stands."""
    names = set(_CONFIG_VAR.findall((demo / "config.yaml").read_text()))
    return {name: os.environ[name] for name in sorted(names) if name in os.environ}


def _refuse_empty_replicas(demo: Path) -> None:
    """REQ-2037: a table the demo serves from a replica that landed no rows fails the build, by
    name: the bundle would serve an empty table for good (a TTL -1 replica is never landed again).
    A demo in regions, each region's seed (REQ-2068)."""
    from provisa.api.demo_region_seed import seed_dir

    regions = _demo_regions(demo)
    records = (
        [seed_dir(demo, region) / "record.json" for region in regions]
        if regions
        else [demo / "seeded" / "replicas.json"]
    )
    empty = sorted(
        f"{r['source_id']}.{r['schema_name']}.{r['table_name']}"
        for path in records
        for r in json.loads(path.read_text())["replicas"]
        if not r.get("completed_rows")
    )
    if empty:
        raise SystemExit(f"{demo.name}: these replicas landed no rows: {', '.join(empty)}")


def _free_port() -> int:
    """A port for one of the build's servers or stores, leased (provisa/core/port_lease.py): below the
    kernel's ephemeral range and never given twice. A port found by binding port 0 and closing it
    is an ephemeral one, which the server's own outbound connections during its startup took
    before it bound it (``[Errno 98] address already in use``)."""
    from provisa.core.port_lease import lease_ports

    return lease_ports(1)[0]


def _protocol_ports() -> dict[str, str]:
    """A port of its own for each protocol a build's server serves beside HTTP: their defaults
    (8815, 50051, 5439, 7687) are a running Provisa's on the machine that builds."""
    return {
        name: str(_free_port())
        for name in ("FLIGHT_PORT", "GRPC_PORT", "PROVISA_PGWIRE_PORT", "PROVISA_BOLT_PORT")
    }


def _duckdb_env(work: Path) -> dict[str, str]:
    """Where a build's server finds DuckDB's extensions, named explicitly: its environment is
    otherwise only the build's own, and DuckDB without HOME cannot place its per-user extension
    directory (the icu extension then fails to load and the server does not start). As
    provisa/cli.py does for a deployment: the staged directory this process was given
    (PROVISA_DUCKDB_EXT_DIR) is passed on as it is, or else this user's own DuckDB directory under
    the HOME this process has, which a source checkout fills once with
    scripts/stage_duckdb_extensions.py (REQ-294)."""
    from provisa.federation.duckdb_extensions import extension_directory

    env = {"HOME": str(Path.home())}
    given = extension_directory()
    return env if given is None else {**env, "PROVISA_DUCKDB_EXT_DIR": given}


def _requires_provisa(demo: Path) -> str:
    spec = yaml.safe_load((demo / "demo.yaml").read_text())
    required = spec.get("requires_provisa")
    if not isinstance(required, str):
        raise SystemExit(f"{demo / 'demo.yaml'}: requires_provisa (the oldest Provisa it runs on)")
    bundles.provisa_version_key(required)
    return required


def _copy(demo: Path, work: Path) -> Path:
    copy = work / "named" / demo.name
    shutil.copytree(demo, copy, ignore=lambda d, _names: _NOT_COPIED if Path(d) == demo else ())
    # Logs a development run left: the build's seeder writes the bundle's own.
    logs = copy / "logs"
    if logs.is_dir():
        for path in logs.rglob("*"):
            if path.is_file() and path.name != ".gitignore":
                path.unlink()
    return copy


class Stores:
    """The demo's data stores, under a compose project of the build's own, on its own ports."""

    def __init__(self, demo: Path) -> None:
        self.demo = demo
        self.compose_file = demo / "docker-compose.yml"
        self.project = f"provisa-demo-bundle-{demo.name}-{os.getpid()}"
        text = self.compose_file.read_text() if self.compose_file.exists() else ""
        self.ports = {name: str(_free_port()) for name in sorted(set(_PORT_VAR.findall(text)))}
        # Where the stores are: what a build's server is given of them. Never this process's whole
        # environment -- a server given it would take this process's settings for its own (a test
        # session's PROVISA_MATERIALIZE_URL kept the setup server's views in the session's
        # PostgreSQL instead of its DuckDB file, CI run 39239941042).
        self.addresses = {
            "PROVISA_NAMED_DEMO_DIR": str(demo),
            **self.ports,
            **bundles.store_namespaces(demo),
        }
        # What compose and the build's client steps run with: this process's environment, and
        # where the stores are.
        self.env = {**os.environ, **self.addresses}

    def _compose(self, *args: str, **kw) -> subprocess.CompletedProcess:
        cmd = ["docker", "compose", "-p", self.project, "-f", str(self.compose_file), *args]
        return subprocess.run(cmd, env=self.env, check=True, **kw)

    def up(self) -> None:
        if not self.compose_file.exists():
            return
        services = self._compose("config", "--services", capture_output=True, text=True)
        seeded = "seeder" in services.stdout.split()
        # A demo's own clients (role client: the provisioning demo's consumer) read the Provisa a
        # start runs on; the build has none listening where they look, and runs a client a setup
        # step names against its own (run_demo_setup.py), so they are not started here.
        compose = yaml.safe_load(self.compose_file.read_text())
        clients = [
            name
            for name, service in (compose.get("services") or {}).items()
            if (service.get("labels") or {}).get("com.provisa.demo.role") == "client"
        ]
        scaled = [("seeder", seeded)] + [(name, True) for name in clients]
        scale = [arg for name, on in scaled if on for arg in ("--scale", f"{name}=0")]
        # The stores first; a demo's seeder, when it has one, runs after them.
        self._compose("up", "-d", "--build", "--wait", *scale)
        if seeded:
            # Once, to its end, with the stores it writes to left running; its exit fails the build.
            self._compose("run", "--rm", "--no-deps", "seeder")

    def dump(self) -> list[str]:
        """Each data store, by its role: a Postgres store (rdb) one dump a database in
        dump/<service>/, a Qdrant store (vector) a snapshot a collection, a MongoDB store (document) one archive, an
        Elasticsearch store (search) one snapshot of its indices, and a Neo4j store (graph) its
        database's dump. A graph store is dumped last: it is stopped to be dumped."""
        if not self.compose_file.exists():
            return []
        config = json.loads(
            self._compose("config", "--format", "json", capture_output=True, text=True).stdout
        )
        dumped = []
        graphs = []
        for name, service in sorted(config["services"].items()):
            labels = service.get("labels") or {}
            role = labels.get("com.provisa.demo.role")
            if role == "vector":
                dumped += self._snapshot(name, service)
                continue
            if role == "document":
                dumped.append(self._mongodump(name, service))
                continue
            if role == "search":
                dumped.append(self._es_snapshot(name, service))
                continue
            if role == "graph":
                graphs.append((name, service))
                continue
            if role != "rdb":
                continue
            if not str(service["image"]).startswith(POSTGRES_IMAGES):
                raise SystemExit(f"{self.demo.name}: data store {name} is not Postgres; no dump")
            env = service["environment"]
            user = env["POSTGRES_USER"]
            # One plain dump a database the store holds, each loaded into a database of its own name
            # where the bundle runs (scripts/demo_stores.py on the node, LOAD_POSTGRES in a demo's
            # own container): the retail demo keeps its data in three databases of one server.
            listed = self._compose(
                "exec",
                "-T",
                name,
                "psql",
                "-U",
                user,
                "-d",
                env["POSTGRES_DB"],
                "-Atc",
                "SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY datname",
                capture_output=True,
                text=True,
            ).stdout.split()
            databases = [db for db in listed if db != "postgres"]
            if not databases:
                raise SystemExit(f"{self.demo.name}: data store {name} holds no database to dump")
            target = self.demo / "dump" / name
            target.mkdir(parents=True, exist_ok=True)
            for database in databases:
                with (target / f"{database}.sql").open("w") as out:
                    self._compose(
                        "exec",
                        "-T",
                        name,
                        "pg_dump",
                        "-U",
                        user,
                        "--no-owner",
                        "--no-acl",
                        database,
                        stdout=out,
                    )
            shutil.copy(LOAD_POSTGRES, self.demo / "dump" / LOAD_POSTGRES.name)
            dumped.append(name)
        for name, service in graphs:
            dumped.append(self._neo4j_dump(name, service))
        return dumped

    def _published(self, name: str, port: str) -> str:
        """The address a service's container port is published at, on this host."""
        published = self._compose("port", name, port, capture_output=True, text=True).stdout
        return f"http://127.0.0.1:{published.strip().rsplit(':', 1)[1]}"

    def _mongodump(self, name: str, service: dict) -> str:
        """MongoDB store ``name``, every database of it, as one gzipped archive,
        dump/<name>.archive.gz, read as its administrator (MONGO_INITDB_ROOT_*)."""
        if not str(service["image"]).startswith("mongo:"):
            raise SystemExit(f"{self.demo.name}: document store {name} is not MongoDB; no dump")
        env = service["environment"]
        target = self.demo / "dump" / f"{name}.archive.gz"
        target.parent.mkdir(exist_ok=True)
        with target.open("wb") as out:
            self._compose(
                "exec",
                "-T",
                name,
                "mongodump",
                "--quiet",
                "--archive",
                "--gzip",
                "--username",
                env["MONGO_INITDB_ROOT_USERNAME"],
                "--password",
                env["MONGO_INITDB_ROOT_PASSWORD"],
                "--authenticationDatabase",
                "admin",
                stdout=out,
            )
        return name

    def _es_snapshot(self, name: str, service: dict) -> str:
        """Elasticsearch store ``name``, its indices, as one snapshot (``data``) in a repository at
        its ``path.repo``, copied out of the container to dump/<name>/."""
        if not str(service["image"]).startswith("docker.elastic.co/elasticsearch/"):
            raise SystemExit(f"{self.demo.name}: search store {name} is not Elasticsearch")
        location = (service.get("environment") or {}).get("path.repo")
        if not location:
            raise SystemExit(
                f"{self.demo.name}: search store {name} sets no path.repo to snapshot to"
            )
        base = self._published(name, "9200")
        made = httpx.put(
            f"{base}/_snapshot/bundle",
            json={"type": "fs", "settings": {"location": location}},
            timeout=60,
        )
        made.raise_for_status()
        taken = httpx.put(
            f"{base}/_snapshot/bundle/data",
            params={"wait_for_completion": "true"},
            json={"indices": "*,-.*", "include_global_state": False},
            timeout=600,
        )
        taken.raise_for_status()
        if taken.json()["snapshot"]["state"] != "SUCCESS":
            raise SystemExit(f"{self.demo.name}: snapshot of {name}: {taken.text}")
        target = self.demo / "dump" / name
        target.parent.mkdir(exist_ok=True)
        self._compose("cp", f"{name}:{location}", str(target))
        return f"{name}/data"

    def _neo4j_dump(self, name: str, service: dict) -> str:
        """Neo4j store ``name``'s database (neo4j), dumped to dump/<name>/neo4j.dump: the store is
        stopped, and neo4j-admin dumps its data volume."""
        if not str(service["image"]).startswith("neo4j:"):
            raise SystemExit(f"{self.demo.name}: graph store {name} is not Neo4j; no dump")
        target = self.demo / "dump" / name
        target.mkdir(parents=True, exist_ok=True)
        self._compose("stop", name)
        self._compose(
            "run",
            "--rm",
            "--no-deps",
            "-v",
            f"{target}:/dumps",
            "--entrypoint",
            "neo4j-admin",
            name,
            "database",
            "dump",
            "neo4j",
            "--to-path=/dumps",
        )
        return f"{name}/neo4j"

    def _snapshot(self, name: str, service: dict) -> list[str]:
        """Each collection of Qdrant store ``name``, as a snapshot in dump/<name>/<collection>.snapshot
        (REQ-2016): what it holds is read live where the demo runs, restored from these."""
        if not str(service["image"]).startswith("qdrant/qdrant:"):
            raise SystemExit(f"{self.demo.name}: vector store {name} is not Qdrant; no snapshot")
        base = self._published(name, "6333")
        collections = httpx.get(f"{base}/collections", timeout=60)
        collections.raise_for_status()
        saved = []
        for collection in sorted(c["name"] for c in collections.json()["result"]["collections"]):
            made = httpx.post(f"{base}/collections/{collection}/snapshots", timeout=600)
            made.raise_for_status()
            snapshot = made.json()["result"]["name"]
            target = self.demo / "dump" / name / f"{collection}.snapshot"
            target.parent.mkdir(parents=True, exist_ok=True)
            with httpx.stream(
                "GET", f"{base}/collections/{collection}/snapshots/{snapshot}", timeout=600
            ) as fetched:
                fetched.raise_for_status()
                with target.open("wb") as out:
                    for chunk in fetched.iter_bytes():
                        out.write(chunk)
            saved.append(f"{name}/{collection}")
        return saved

    def down(self) -> None:
        if not self.compose_file.exists():
            return
        self._compose("down", "--volumes", "--remove-orphans")
        # What the stores' containers wrote into the copy (the seeder's marker, the log files) is
        # root's on Linux: given back to this user, so it can be packed and the copy removed.
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "-v",
                f"{self.demo}:/demo",
                _CHOWN_IMAGE,
                "chown",
                "-R",
                f"{os.getuid()}:{os.getgid()}",
                "/demo",
            ],
            check=True,
        )


def _control_plane(work: Path, name: str = "cp") -> tuple[str, str, str]:
    """A throwaway embedded control plane, started for ``work``: its host, port and URL."""
    out = subprocess.run(
        [
            sys.executable,
            "-m",
            "provisa.core.control_plane_pg",
            "start",
            str(work / name),
            "--init-sql",
            str(_REPO / "db" / "init.sql"),
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    found = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    url = (
        f"postgresql+psycopg://provisa:{found['PG_PASSWORD']}@/provisa"
        f"?host={found['PG_HOST']}&port={found['PG_PORT']}"
    )
    return found["PG_HOST"], found["PG_PORT"], url


#: REQ-2068: the regions sandbox tier's deployment config: its platform regions and its boot
#: org's stores and regions, which a regions demo's seeding node runs with for the demo's own
#: regions (_tier_for).
_REGIONS_TIER_CONFIG = _REPO / "config" / "provisa-sandbox-regions.yaml"


def _demo_regions(demo: Path) -> list[str]:
    """The regions a demo runs in (demo.yaml ``regions``), its visitor's last; none for a demo of
    one region."""
    regions = (yaml.safe_load((demo / "demo.yaml").read_text()) or {}).get("regions")
    if not regions:
        return []
    return [*regions["headless"], regions["visitor"]]


def _tier_for(regions: list[str]) -> dict:
    """The regions tier's platform regions, stores and regions, those of ``regions`` alone: a
    demo's seeding node runs in the demo's regions and is given their stores and addresses only."""
    tier = yaml.safe_load(_REGIONS_TIER_CONFIG.read_text())
    selected = [r for r in tier["regions"] if r["id"] in regions]
    used = {
        r[k] for r in selected for k in ("engine", "replicas", "views", "cache", "state", "record")
    }
    return {
        "platform": {
            **tier["platform"],
            "regions": [r for r in tier["platform"]["regions"] if r["id"] in regions],
        },
        "stores": [s for s in tier["stores"] if s["id"] in used],
        "regions": selected,
    }


def _config(work: Path, *, regions: list[str] | None = None) -> Path:
    path = work / "config.yaml"
    tier = _tier_for(regions) if regions else {}
    path.write_text(
        yaml.safe_dump(
            {
                **tier,
                "federation_engine": "duckdb",
                "multitenancy": True,
                "auth": {
                    "provider": "basic",
                    "jwt_secret": "demo-bundle-build-only-secret-not-a-deployment",
                    "assignments_source": "provisa",
                },
                "naming": {"domain_prefix": False, "rules": []},
                "cache": {"enabled": False},
                "domains": [{"id": "ops", "description": "the bundle build's own"}],
                "roles": [],
                "sources": [],
                "tables": [],
            }
        )
    )
    return path


# Where a demo's stored tour answers are asked (REQ-2012): OpenRouter, whose key the build is given
# as OPENROUTER_API_KEY, with the model a demo sandbox's Polly runs (the sandbox.ai_model setting).
_ANSWERING_ENDPOINT = {
    "id": "openrouter",
    "style": "openai",
    "base_url": "https://openrouter.ai/api/v1",
    "api_key_env": "OPENROUTER_API_KEY",
}


def polly_steps(demo: Path) -> list[dict]:
    """The steps of the demo's tour that ask Polly a question (REQ-2012); none without a tour."""
    tour = demo / "tour.yaml"
    if not tour.is_file():
        return []
    return [step for step in yaml.safe_load(tour.read_text())["steps"] if "polly" in step]


def answering_config(work: Path, demo: Path) -> Path:
    """The demo's config.yaml with Polly asked, and documents scanned for terms, through OpenRouter
    on the sandbox's model: what the build's server runs when the demo's tour asks Polly anything
    (REQ-2012) or its setup scans a document (REQ-2201)."""
    from provisa.core.settings_registry import setting

    config = yaml.safe_load((demo / "config.yaml").read_text())
    config["ai_endpoints"] = [*(config.get("ai_endpoints") or []), _ANSWERING_ENDPOINT]
    config["ai_models"] = {
        **(config.get("ai_models") or {}),
        "mcp_chat": {"vendor": "openrouter", "model": setting("sandbox.ai_model").default},
        "glossary_term_finding": {
            "vendor": "openrouter",
            "model": setting("sandbox.ai_model").default,
        },
    }
    # In a directory of its own, beside what the demo declares beside its config.yaml: its
    # replica rows and code archives are read from the directory of the config served.
    from provisa.core.demo_bundles import link_declared

    directory = work / "answering"
    directory.mkdir()
    link_declared(demo, directory)
    path = directory / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    return path


def answer_tour(base: str, demo: Path, steps: list[dict]) -> dict[str, dict[str, str]]:
    """Each Polly step's question asked as the chat panel asks it (scripts/polly_turn), as org_admin:
    ``{step key: {"question", "answer"}}``, the shape provisa.core.demo reads. A question Polly
    does not answer fails the build, naming its step: the bundle would show the step with none."""
    from scripts.polly_turn import ask

    def stream(convo: list[dict]):
        with httpx.stream(
            "POST",
            f"{base}/admin/mcp/chat",
            json={"messages": convo},
            headers={"X-Provisa-Role": "org_admin"},
            timeout=300,
        ) as resp:
            if resp.status_code != 200:
                raise SystemExit(
                    f"{demo.name}: Polly's chat answered {resp.status_code}: {resp.read()}"
                )
            for line in resp.iter_lines():
                if line.startswith("data:"):
                    yield json.loads(line[5:].strip())

    answers = {}
    for step in steps:
        turn = ask(stream, step["polly"])
        if turn.error is not None or not turn.reply.strip():
            raise SystemExit(
                f"{demo.name}: tour step {step['key']}: Polly gave no answer to "
                f"{step['polly']!r}: {turn.error or 'an empty reply'}"
            )
        answers[step["key"]] = {"question": step["polly"], "answer": turn.reply}
    return answers


class SetupNode(NamedTuple):
    """One server a demo's setup runs on: its region (None for a demo of one region), the port it
    listens on, and what its environment adds to the setup's."""

    region: str | None
    port: int
    env: dict[str, str]


def setup_nodes(
    regions: list[str], region_env: dict[str, str], *, redis_url: str, work: Path
) -> list[SetupNode]:
    """A regions demo's setup nodes: one per region, the visitor's last (_demo_regions' order),
    each on its region's address and store, all sharing the cache (REQ-2068)."""
    return [
        SetupNode(
            region,
            int(region_env[f"PROVISA_DEMO_{region.upper()}_ADDRESS"].rsplit(":", 1)[1]),
            {
                **region_env,
                "PROVISA_REGION": region,
                "REDIS_URL": redis_url,
                "PROVISA_DATA_DIR": str(work / f"setup-data-{region}"),
            },
        )
        for region in regions
    ]


def _set_up(
    work: Path, demo: Path, stores: Stores, timeout: float, regional: "_RegionStores | None"
) -> None:
    """Run the demo's setup.yaml against its running stores (REQ-2016): a Provisa server on the
    demo's own config.yaml, with a throwaway control plane of its own, set up by
    scripts/run_demo_setup.py -- what its commands write is then in the stores the build dumps.
    A demo in regions runs it with a server per region up, on one control plane, each on its
    region's address and store (``regional``), so what the setup builds lands in its region's
    store; the setup talks to the visitor's. When its tour asks Polly anything, the same server
    then asks it, and the answers are stored beside the tour (REQ-2012): a visitor is shown them,
    and nothing is asked live. When its setup scans a document for terms, the same model reads it
    (REQ-2201), and the scans are carried (_export_term_scans)."""
    from provisa.api.demo_templates import demo_scans

    asked = polly_steps(demo)
    if asked and not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit(
            f"{demo.name}: its tour asks Polly {len(asked)} question(s), answered at the build "
            "through OpenRouter, and OPENROUTER_API_KEY is not set"
        )
    scanned = demo_scans(demo)
    if scanned and not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit(
            f"{demo.name}: its setup scans {len(scanned)} document(s) for terms, read at the build "
            "through OpenRouter, and OPENROUTER_API_KEY is not set"
        )
    answering = bool(asked or scanned)
    host, port, url = _control_plane(work, "setup-cp")
    nodes = (
        setup_nodes(regional.regions, regional.env, redis_url=regional.redis_url, work=work)
        if regional is not None
        else [SetupNode(None, _free_port(), {"PROVISA_DATA_DIR": str(work / "setup-data")})]
    )
    common = {
        **_config_env(demo),
        **stores.addresses,
        **({"OPENROUTER_API_KEY": os.environ["OPENROUTER_API_KEY"]} if answering else {}),
        "PROVISA_CONFIG": str(answering_config(work, demo) if answering else demo / "config.yaml"),
        "PROVISA_ENGINE": "duckdb",
        **_duckdb_env(work),
        "ORG_ID": _SETUP_ORG,
        "PROVISA_REDIS_EMBEDDED": "1",
        "TENANT_DATABASE_URL": url,
        "PLATFORM_DATABASE_URL": url,
        "PG_HOST": host,
        "PG_PORT": port,
        # REQ-862: its refreshes are recorded, and the records of those that build a bitemporal
        # view's history are carried with it (_export_views): what each was built from.
        "OTEL_SDK_DISABLED": "false",
    }
    servers: list[subprocess.Popen] = []
    protocols: list[dict[str, str]] = []
    try:
        for node in nodes:
            # Each server its own protocol ports; a client step of the setup (run_demo_setup.py)
            # reads the visitor's over Arrow Flight.
            protocols.append(_protocol_ports())
            servers.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "uvicorn",
                        "main:app",
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(node.port),
                    ],
                    cwd=_REPO,
                    env={
                        **common,
                        **protocols[-1],
                        "PROVISA_TELEMETRY_DIR": str(_setup_telemetry(work, node.region)),
                        **node.env,
                    },
                )
            )
        deadline = time.monotonic() + timeout
        for node, server in zip(nodes, servers):
            while True:
                if server.poll() is not None:
                    raise SystemExit(f"the setup server exited early ({server.returncode})")
                try:
                    if (
                        httpx.get(f"http://127.0.0.1:{node.port}/health", timeout=5).status_code
                        == 200
                    ):
                        break
                except httpx.HTTPError:
                    pass  # not listening yet; the deadline below bounds the wait
                if time.monotonic() > deadline:
                    raise SystemExit(f"{demo.name}: the setup server was not up in {timeout:.0f}s")
                time.sleep(2)
        base = f"http://127.0.0.1:{nodes[-1].port}"
        subprocess.run(
            [sys.executable, str(_REPO / "scripts" / "run_demo_setup.py"), str(demo)]
            + ["--url", base, "--flight", f"grpc://127.0.0.1:{protocols[-1]['FLIGHT_PORT']}"],
            # A client step reaches the demo's stores where this build's compose put them.
            env=stores.env,
            check=True,
        )
        if asked:
            answers = answer_tour(base, demo, asked)
            Path(demo_module.tour_answers_path(str(demo))).write_text(json.dumps(answers, indent=2))
        _export_profile_runs(url, demo)
        _export_term_scans(url, demo)
    finally:
        for server in servers:
            server.terminate()
        for server in servers:
            server.wait(timeout=60)
        subprocess.run(
            [sys.executable, "-m", "provisa.core.control_plane_pg", "stop", str(work / "setup-cp")],
            check=True,
        )


def _export_profile_runs(url: str, demo: Path) -> None:
    """REQ-2052: the profile runs the setup's ``profile`` steps made, written out beside the seed
    (provisa.profiler.carry) for the demo's template to load: they measured the data as each step
    of the setup left it, which the template's sources no longer hold."""
    from provisa.api.demo_templates import demo_profilers
    from provisa.core.environments import org_schema
    from provisa.profiler.carry import export_runs, results_path

    if not demo_profilers(demo):
        return
    written = export_runs(url, org_schema(_SETUP_ORG), results_path(demo))
    if not written:
        raise SystemExit(f"{demo.name}: its setup profiled, and the setup server holds no run")
    print(f"{demo.name}: {written} profile result relations carried")


def _export_term_scans(url: str, demo: Path) -> None:
    """REQ-2201: the scans for terms the setup's ``scan`` steps made, with the library documents
    they read, written out beside the seed (provisa.term_finding.carry) for the demo's template to
    load: its tour opens the scan done ahead, and a sandbox asks no model for it."""
    from provisa.api.demo_templates import demo_scans
    from provisa.core.environments import org_schema
    from provisa.term_finding.carry import export_scans, scans_path

    wanted = demo_scans(demo)
    if not wanted:
        return
    written = export_scans(url, org_schema(_SETUP_ORG), scans_path(demo))
    if written < len(wanted):
        raise SystemExit(
            f"{demo.name}: its setup scanned {len(wanted)} document(s), and the setup server holds "
            f"{written} scan(s)"
        )
    print(f"{demo.name}: {written} scans for terms carried")


def _seed(
    work: Path, demo: Path, stores: Stores, timeout: float, regional: "_RegionStores | None"
) -> None:
    """Land the demo's template from its running stores and write its seed into ``demo`` -- for a
    demo in regions, a seeding node per region, each writing what its region keeps (REQ-2068),
    on the region stores its setup ran on (``regional``)."""
    if regional is None:
        _seed_node(work, demo, stores, timeout, record=demo / "seeded" / "replicas.json", env={})
        return
    from concurrent.futures import ThreadPoolExecutor

    from provisa.api.demo_region_seed import seed_dir

    # Every region's node runs at once, on its region's address, until every region has written
    # its seed: a view one region builds may read a table another region keeps in place (banking's
    # end-of-day totals, built at the ledger), so that region's node has to be there to answer.
    records = {region: seed_dir(demo, region) / "record.json" for region in regional.regions}
    failed: list[BaseException] = []

    def _all_seeded() -> bool:
        return bool(failed) or all(r.exists() for r in records.values())

    def _run(region: str) -> None:
        try:
            _seed_node(
                work,
                demo,
                stores,
                timeout,
                record=records[region],
                control_plane=f"cp-{region}",
                env={
                    **regional.env,
                    "PROVISA_REGION": region,
                    "REDIS_URL": regional.redis_url,
                    "PROVISA_DATA_DIR": str(work / f"data-{region}"),
                },
                regions=regional.regions,
                port=int(regional.env[f"PROVISA_DEMO_{region.upper()}_ADDRESS"].rsplit(":", 1)[1]),
                until=_all_seeded,
            )
        except BaseException as exc:  # re-raised below, once every node has stopped
            failed.append(exc)
            raise

    with ThreadPoolExecutor(max_workers=len(regional.regions)) as pool:
        futures = [pool.submit(_run, region) for region in regional.regions]
    for future in futures:
        future.result()


class _RegionStores:
    """A regions demo's region stores -- each region's PostgreSQL data store and the address its
    node listens on -- and the cache they share: started once, its setup run and its seed both
    written to them (REQ-2068)."""

    def __init__(self, work: Path, regions: list[str]) -> None:
        self.work = work
        self.regions = regions
        self.env: dict[str, str] = {}
        self._redis: _SharedRedis | None = None

    @property
    def redis_url(self) -> str:
        assert self._redis is not None  # start() runs first
        return self._redis.url

    def start(self) -> None:
        for region in self.regions:
            self.env[f"PROVISA_DEMO_{region.upper()}_PG_URL"] = _control_plane(
                self.work, f"region-pg-{region}"
            )[2]
            self.env[f"PROVISA_DEMO_{region.upper()}_ADDRESS"] = f"http://127.0.0.1:{_free_port()}"
        self._redis = _SharedRedis()

    def stop(self) -> None:
        if self._redis is not None:
            self._redis.stop()
        for region in self.regions:
            if f"PROVISA_DEMO_{region.upper()}_PG_URL" in self.env:
                subprocess.run(
                    [sys.executable, "-m", "provisa.core.control_plane_pg", "stop"]
                    + [str(self.work / f"region-pg-{region}")],
                    check=True,
                )


class _SharedRedis:
    """A fakeredis server the seeding nodes of a demo's regions name as their cache store."""

    def __init__(self) -> None:
        port = _free_port()
        self.url = f"redis://127.0.0.1:{port}/0"
        self._process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys, fakeredis; fakeredis.TcpFakeServer(('127.0.0.1', int(sys.argv[1])), "
                "server_type='redis').serve_forever()",
                str(port),
            ]
        )

    def stop(self) -> None:
        self._process.terminate()
        self._process.wait(timeout=30)


def _held_and_views(conn: Any, schema: str, demo_name: str, region: str | None) -> list[str]:
    """What the store at ``conn`` holds of the template: the rows of each table of its replicas
    schema, and the record of each of its views' builds."""
    from sqlalchemy import text

    from provisa.api.sandbox_tier import template_org_id
    from provisa.core.environments import org_schema
    from provisa.federation.replica_address import REPLICAS_SUFFIX

    lines: list[str] = []
    replicas = org_schema(template_org_id(demo_name), None, REPLICAS_SUFFIX, region=region)
    names = conn.execute(
        text("SELECT table_name FROM information_schema.tables WHERE table_schema = :s ORDER BY 1"),
        {"s": replicas},
    ).scalars()
    for name in names:
        rows = conn.execute(text(f'SELECT count(*) FROM "{replicas}"."{name}"')).scalar()
        # Whether rows were ever inserted into THIS relation (a re-created table starts at 0),
        # and whether its key was built (a replica is keyed after it lands).
        stats = (
            conn.execute(
                text(
                    "SELECT s.n_tup_ins, s.n_tup_del, s.n_live_tup, "
                    "EXISTS (SELECT 1 FROM pg_constraint c WHERE c.conrelid = s.relid "
                    "AND c.contype = 'p') AS keyed "
                    "FROM pg_stat_user_tables s WHERE s.schemaname = :s AND s.relname = :t"
                ),
                {"s": replicas, "t": name},
            )
            .mappings()
            .first()
        )
        lines.append(f"  {replicas}.{name}: {rows} rows; {dict(stats or {})}")
    if conn.execute(
        text("SELECT to_regclass(:t) IS NOT NULL"), {"t": f'"{schema}".mv_build_state'}
    ).scalar():
        for r in conn.execute(
            text(f'SELECT * FROM "{schema}".mv_build_state ORDER BY 1')
        ).mappings():
            lines.append(f"  {schema} view build: " + ", ".join(f"{k}={v!r}" for k, v in r.items()))
    return lines


def _embedded_stores(work: Path) -> list[str]:
    """The tables, with their rows, of every DuckDB store file the seeding node wrote under its
    data folder: a replica a build wrote somewhere other than its region's store is found here."""
    import duckdb

    lines: list[str] = []
    copies = work / "diagnosed-stores"
    for path in sorted((work / "data").rglob("*.duckdb")):
        # A copy: the running node holds the file's lock.
        copy = copies / path.relative_to(work / "data")
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, copy)
        con = duckdb.connect(str(copy), read_only=True)
        try:
            for schema, table in con.execute(
                "SELECT schema_name, table_name FROM duckdb_tables() ORDER BY 1, 2"
            ).fetchall():
                rows = con.execute(f'SELECT count(*) FROM "{schema}"."{table}"').fetchall()[0][0]
                lines.append(f"  {path.relative_to(work)} {schema}.{table}: {rows} rows")
        except (
            duckdb.Error
        ) as exc:  # allow-ble: a diagnostic of a timed-out run; says what it could not read
            lines.append(f"  {path.relative_to(work)}: not read ({exc})")
        finally:
            con.close()
    return lines or ["  no DuckDB store file under the data folder"]


def _replica_states(places: list[tuple[str, str | None]], demo_name: str) -> str:
    """The build state of each of the demo's template replicas wherever a seeding node keeps it --
    ``places`` are ``(database url, region)``: the control plane (None) and each region's store --
    so a seeding run that never finished says what it was waiting on, by table."""
    from sqlalchemy import create_engine, text

    from provisa.api.sandbox_tier import template_org_id
    from provisa.core.environments import org_schema

    lines: list[str] = []
    for url, region in places:
        schema = org_schema(template_org_id(demo_name), None, region=region)
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                held = conn.execute(
                    text("SELECT to_regclass(:t) IS NOT NULL"),
                    {"t": f'"{schema}".replica_state'},
                ).scalar()
                if not held:
                    lines.append(f"  {schema}: no replica_state")
                    continue
                rows = conn.execute(
                    text(
                        "SELECT source_id, schema_name, table_name, build_state, requested_at, "
                        "requested_reason, build_wait, completed_at, completed_rows, built_store, "
                        "build_method, rows_copied, last_error "
                        f'FROM "{schema}".replica_state ORDER BY 1, 2, 3'
                    )
                ).mappings()
                found = [
                    f"  {schema} "
                    + ".".join((r["source_id"], r["schema_name"], r["table_name"]))
                    + ": "
                    + ", ".join(f"{k}={r[k]!r}" for k in list(r.keys())[3:])
                    for r in rows
                ]
                lines.extend(found or [f"  {schema}: no replica recorded"])
                lines.extend(_held_and_views(conn, schema, demo_name, region))
        finally:
            engine.dispose()
    return "\n".join(lines)


#: The lines of a seeding node's log a failed seeding run shows.
_NODE_LOG_TAIL = 150


def _tail(log: Path, lines: int) -> str:
    return "\n".join(log.read_text(errors="replace").splitlines()[-lines:])


def _recreated(log: Path) -> str:
    """Each store table the seeding node dropped and re-created over its rows, as it logged it
    (store_writer.reconcile_table)."""
    found = [line for line in log.read_text(errors="replace").splitlines() if "re-created" in line]
    return "\n".join(found) or "  none"


def _embedded_store(data_dir: Path, demo_name: str) -> str:
    """The rows each table of the template org's embedded DuckDB store file holds, by schema: a
    regions node keeps its replicas in its region's store, so a replica here was written to the
    wrong one."""
    import duckdb

    from provisa.api.sandbox_tier import template_org_id

    store = data_dir / "orgs" / template_org_id(demo_name) / "materialize.duckdb"
    if not store.exists():
        return f"  no file at {store}"
    con = duckdb.connect(str(store), read_only=True)
    try:
        tables = con.execute(
            "SELECT schema_name, table_name FROM duckdb_tables() ORDER BY 1, 2"
        ).fetchall()
        held = []
        for schema, name in tables:
            [(rows,)] = con.execute(f'SELECT count(*) FROM "{schema}"."{name}"').fetchall()
            held.append(f"  {schema}.{name}: {rows} rows")
        return "\n".join(held) or f"  no tables in {store}"
    finally:
        con.close()


def _seed_node(
    work: Path,
    demo: Path,
    stores: Stores,
    timeout: float,
    *,
    record: Path,
    env: dict[str, str],
    control_plane: str = "cp",
    regions: list[str] | None = None,
    port: int | None = None,
    until: Callable[[], bool] | None = None,
) -> None:
    """Run one seeding node, on the control plane ``control_plane``, until it has written
    ``record`` -- or, given ``until``, until that holds (its nodes' all seeded, or one failed); a
    regions demo's on the regions ``regions``, listening on ``port``, its region's address."""
    host, port_, url = _control_plane(work, control_plane)
    http_port = port if port is not None else _free_port()
    server_env = {
        **_config_env(demo),
        **stores.addresses,
        **_protocol_ports(),
        **_duckdb_env(work),
        "ORG_ID": "demobundle",
        "PROVISA_CONFIG": str(_config(work, regions=regions)),
        "PROVISA_ENGINE": "duckdb",
        "PROVISA_SANDBOX_TIER": "true",
        "PROVISA_DEMO_SEED_EXPORT": "true",
        "PROVISA_NAMED_DEMOS_DIR": str(demo.parent),
        "PROVISA_DATA_DIR": str(work / "data"),
        "PROVISA_REDIS_EMBEDDED": "1",
        "PROVISA_LOGS_ALLOWED_ROOTS": str(demo / "logs"),
        "TENANT_DATABASE_URL": url,
        "PLATFORM_DATABASE_URL": url,
        "PG_HOST": host,
        "PG_PORT": port_,
        "OTEL_SDK_DISABLED": "true",
        **env,
    }
    node_log = work / f"seed-{control_plane}.log"
    with node_log.open("w") as out:
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(http_port),
            ],
            cwd=_REPO,
            env=server_env,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + timeout
        failure = record.parent / "failed"
        while not (until() if until is not None else record.exists()):
            if failure.exists():
                # Its template could not be seeded, and the node said why (demo_templates
                # ._prepare_seeding): ended now, by name, not at the end of the budget.
                raise SystemExit(
                    f"{demo.name}: its seeding node failed: {failure.read_text()}\n"
                    + _tail(node_log, _NODE_LOG_TAIL)
                )
            if server.poll() is not None:
                raise SystemExit(
                    f"the seeding run exited early ({server.returncode}):\n"
                    + _tail(node_log, _NODE_LOG_TAIL)
                )
            if time.monotonic() > deadline:
                server.terminate()
                server.wait(timeout=60)
                raise SystemExit(
                    f"{demo.name} not seeded in {timeout:.0f}s; the seeding node's log ends:\n"
                    + _tail(node_log, _NODE_LOG_TAIL)
                    + "\nits store tables re-created:\n"
                    + _recreated(node_log)
                    + "\nits embedded store file holds:\n"
                    + _embedded_store(Path(server_env["PROVISA_DATA_DIR"]), demo.name)
                    + "\nits template's replicas:\n"
                    + _replica_states(
                        [
                            (url, None),
                            *(
                                (
                                    value,
                                    key.removeprefix("PROVISA_DEMO_")
                                    .removesuffix("_PG_URL")
                                    .lower(),
                                )
                                for key, value in env.items()
                                if key.startswith("PROVISA_DEMO_") and key.endswith("_PG_URL")
                            ),
                        ],
                        demo.name,
                    )
                    + "\nembedded stores:\n"
                    + "\n".join(_embedded_stores(work))
                )
            time.sleep(2)
        httpx.get(f"http://127.0.0.1:{http_port}/health", timeout=10).raise_for_status()
    finally:
        server.terminate()
        server.wait(timeout=60)
        # The node's whole log, into the build's own output: a run that seeded keeps it too.
        print(f"--- seeding node {control_plane} ---\n{node_log.read_text(errors='replace')}")
        subprocess.run(
            [sys.executable, "-m", "provisa.core.control_plane_pg", "stop"]
            + [str(work / control_plane)],
            check=True,
        )


def _demo_config(demo: Path, stores: Stores):
    """The demo's config.yaml, parsed against its running stores."""
    from provisa.core.config_loader import parse_config_dict, read_config_with_includes
    from provisa.core.demo_secrets import resolving

    saved = dict(os.environ)
    os.environ.update(stores.addresses)
    try:
        # REQ-2095: the secrets it names, from its own secrets.yaml.
        with resolving(demo, demo.name):
            return parse_config_dict(read_config_with_includes(demo / "config.yaml"))
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _replicates(demo: Path, stores: Stores) -> bool:
    """Whether the demo serves any table from a replica, which its seed lands (REQ-2049): a demo's
    own sources are read live where it runs, so a demo of only those has no seed to write."""
    from provisa.api.demo_templates import replicated_tables

    return bool(replicated_tables(_demo_config(demo, stores)))


def _prefetch_connector_bundles(demo: Path) -> None:
    """Fetch the connector bundle of every source the demo reads through one, before any server
    of the build starts: its replica builds then find each bundle whole instead of several fetching
    it at once (``demo_templates.prefetch_connector_bundles`` does the same for the sandbox tier).
    A bundle that cannot be fetched fails the build, by name. Only the sources' types are read
    from the file: a demo in regions has a config that parses only on a region's node."""
    from provisa.core.config_loader import read_config_with_includes
    from provisa.runtime_deps.pgwire_bundles import (
        BUNDLE_CONNECTOR,
        BundleResolver,
        bundle_spec_for,
    )
    from provisa.runtime_deps.maven_bundles import download_maven_bundle

    raw = read_config_with_includes(demo / "config.yaml")
    types = {str(source["type"]) for source in raw.get("sources") or []}
    # A build is where a bundle is fetched (REQ-294): the one resolver that is given a downloader.
    resolver = BundleResolver(downloader=download_maven_bundle)
    for source_type in sorted(types & set(BUNDLE_CONNECTOR)):
        spec = bundle_spec_for(source_type)
        print(f"connector bundle {spec.artifact_name} {spec.version}: {resolver.resolve(spec)}")


def _setup_telemetry(work: Path, region: str | None) -> Path:
    """Where the setup server of ``region`` -- the one setup server of a demo in no regions --
    lands its trace records, its refresh records among them (REQ-862)."""
    return work / f"setup-telemetry{'-' + region if region else ''}"


def _carry_region_views(regional: "_RegionStores", demo: Path, work: Path) -> None:
    """REQ-1162, REQ-2068: a regions demo's bitemporal views' history, as its setup built it in each
    region's store, carried in that region's seed (demo_region_seed.carry_setup_history) -- which
    its template lands with the rest of the region's views -- with the records of the refreshes
    that built it, from each region's setup server's telemetry folder (REQ-862). Read from the
    stores themselves: the demo's config is not parsed here (its secrets are its nodes', not this
    process's)."""
    from provisa.api.demo_region_seed import carry_setup_history

    carried = carry_setup_history(
        _SETUP_ORG,
        demo,
        {r: regional.env[f"PROVISA_DEMO_{r.upper()}_PG_URL"] for r in regional.regions},
        # The traces folder within each (native_traces.traces_dir under PROVISA_TELEMETRY_DIR).
        {r: str(_setup_telemetry(work, r) / "parquet" / "traces") for r in regional.regions},
    )
    for region, tables in carried.items():
        if tables:
            print(
                f"{demo.name}: region {region} carries the setup's history of {', '.join(tables)}"
            )


def _export_views(work: Path, demo: Path, stores: Stores) -> None:
    """REQ-1162: the setup server's bitemporal views' append logs, written out beside the seed
    (demo_replicas.export_views) -- the history its steps gave them, which the demo's template and
    each sandbox start from. Read from the setup server's store once it has stopped. A demo in
    regions carries its views' history in its regions' seeds instead (_carry_region_views)."""
    from provisa.api.demo_replicas import bitemporal_view_tables

    tables = bitemporal_view_tables(_demo_config(demo, stores))
    if not tables:
        return
    store = work / "setup-data" / "orgs" / _SETUP_ORG / "materialize.duckdb"
    if not store.is_file():
        # The setup server keeps its views in its org's embedded store; one it kept elsewhere is
        # said here with every store this build's work holds (CI run 39156933023).
        held = sorted(str(p.relative_to(work)) for p in work.rglob("*.duckdb"))
        raise SystemExit(
            f"{demo.name}: the setup server's store is not at {store.relative_to(work)}; "
            f"the build holds {held or 'no DuckDB store'}"
        )
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from pathlib import Path; "
            "from provisa.api.demo_replicas import export_views; "
            "export_views(sys.argv[1], Path(sys.argv[2]), sys.argv[3:])",
            _SETUP_ORG,
            str(demo),
            *tables,
        ],
        cwd=_REPO,
        env={
            **os.environ,
            "PROVISA_DATA_DIR": str(work / "setup-data"),
            # REQ-862: where the setup server landed its refresh records.
            "PROVISA_TELEMETRY_DIR": str(_setup_telemetry(work, None)),
        },
        check=True,
    )


def _commit() -> str:
    return subprocess.run(
        ["git", "-C", str(_REPO), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def build(args: argparse.Namespace) -> int:
    source = (args.named_dir / args.name).resolve()
    if not (source / "demo.yaml").exists():
        raise SystemExit(f"no named demo {args.name} in {args.named_dir}")
    requires = _requires_provisa(source)
    # A published demo in regions is served only by a regions tier that names it.
    from scripts.check_demo import check_regions

    refused = check_regions(args.name, source)
    if refused:
        raise SystemExit(f"{args.name}: {refused[0]}")
    commit = args.commit or _commit()
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d%H%M")
    manifest = bundles.BundleManifest(args.name, f"{stamp}-{commit[:9]}", commit, requires)
    with tempfile.TemporaryDirectory(prefix="provisa-demo-bundle-") as scratch:
        work = Path(scratch)
        demo = _copy(source, work)
        stores = Stores(demo)
        regions = _demo_regions(demo)
        # REQ-2068: a demo in regions has one set of region stores, its setup run on them and its
        # seed written from them.
        regional = _RegionStores(work, regions) if regions else None
        try:
            stores.up()
            if regional is not None:
                regional.start()
            _prefetch_connector_bundles(demo)
            set_up = (demo / "setup.yaml").exists() or bool(polly_steps(demo))
            if set_up:
                _set_up(work, demo, stores, args.timeout, regional)
                if regional is None:
                    _export_views(work, demo, stores)
            # REQ-2068: a demo in regions seeds each region's views as well as its replicas. Its
            # config names each region's address and store, which only its regions' nodes are
            # given, so it is not parsed here.
            if regional is not None or _replicates(demo, stores):
                _seed(work, demo, stores, args.timeout, regional)
                if regional is not None and set_up:
                    _carry_region_views(regional, demo, work)
                _refuse_empty_replicas(demo)
            dumped = stores.dump()
        finally:
            if regional is not None:
                regional.stop()
            stores.down()
        bundle = bundles.pack(demo, manifest)
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{args.name}-{manifest.version}.tar.gz"
    path.write_bytes(bundle)
    print(f"built {path} ({len(bundle)} bytes; dumps: {', '.join(dumped) or 'none'})")
    return 0


def _manifest_in(bundle: bytes) -> bundles.BundleManifest:
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(bundle)), mode="r") as tar:
        member = tar.extractfile(bundles.MANIFEST_FILE)
        if member is None:
            raise SystemExit(f"the bundle has no {bundles.MANIFEST_FILE}")
        return bundles.BundleManifest.read(json.load(member))


def push(args: argparse.Namespace) -> int:
    bundle = args.bundle.read_bytes()
    manifest = _manifest_in(bundle)
    user, token = (
        os.environ["PROVISA_DEMO_REGISTRY_USER"],
        os.environ["PROVISA_DEMO_REGISTRY_TOKEN"],
    )
    digest = bundles.Registry(args.registry, credentials=(user, token)).push(manifest, bundle)
    print(
        f"published {manifest.demo} {manifest.version} as "
        f"{bundles.tag_of(manifest.demo, manifest.version)} ({digest})"
    )
    return 0


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(_REPO), *args], capture_output=True, text=True, check=False
    )


def _built_before(version: str, commit: str) -> bool:
    """Whether bundle ``version`` was built from ``commit`` or a commit before it in this
    checkout's history."""
    built = version.rpartition("-")[2]
    if _git("cat-file", "-e", f"{built}^{{commit}}").returncode != 0:
        # Not in this history at all (a dispatch on a branch never merged): no ancestor of commit.
        return False
    done = _git("merge-base", "--is-ancestor", built, commit)
    if done.returncode not in (0, 1):
        raise bundles.BundleError(f"git merge-base {built} {commit}: {done.stderr.strip()}")
    return done.returncode == 0


def pins_for(names: list[str], commit: str, registry: bundles.Registry) -> dict[str, str]:
    """For each demo of ``names``, the newest version published from ``commit`` or a commit before
    it; a demo with none is left out, named on stderr."""
    shallow = _git("rev-parse", "--is-shallow-repository")
    if shallow.returncode != 0 or shallow.stdout.strip() != "false":
        raise bundles.BundleError(
            f"{_REPO} is a shallow clone: a bundle's commit cannot be placed in its history"
        )
    if _git("cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        raise bundles.BundleError(f"{commit} is not a commit of {_REPO}")
    pins: dict[str, str] = {}
    for name in names:
        version = next(
            (v for v in reversed(registry.versions(name)) if _built_before(v, commit)), None
        )
        if version is None:
            print(
                f"demo {name}: no bundle built at or before {commit}; not pinned", file=sys.stderr
            )
            continue
        pins[name] = version
        print(f"demo {name}: pinned {version}")
    return pins


def pin(args: argparse.Namespace) -> int:
    names = [n.strip() for n in args.names.split(",") if n.strip()]
    pins = pins_for(names, args.commit, bundles.Registry(args.registry))
    bundles.write_pins(args.out, pins)
    print(f"wrote {args.out} ({len(pins)} of {len(names)} demos pinned)")
    return 0


def pull(args: argparse.Namespace) -> int:
    print(bundles.pull_into(args.spec, args.into, args.registry))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A named demo's bundle (REQ-2049).")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="build a demo's bundle")
    b.add_argument("name")
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--named-dir", type=Path, default=_NAMED)
    b.add_argument("--commit", help="the commit built (default: this checkout's HEAD)")
    b.add_argument("--timeout", type=float, default=1800.0)
    p = sub.add_parser("push", help="publish a built bundle")
    p.add_argument("bundle", type=Path)
    p.add_argument("--registry", default=bundles.PUBLISHED_AT)
    n = sub.add_parser("pin", help="write the pins file of a commit's build")
    n.add_argument("names", help="the demos, comma-separated")
    n.add_argument("--commit", required=True, help="the commit the build is of")
    n.add_argument("--out", type=Path, required=True)
    n.add_argument(
        "--registry", default=os.environ.get("PROVISA_DEMO_REGISTRY", bundles.PUBLISHED_AT)
    )
    q = sub.add_parser("pull", help="pull a demo's bundle and print its directory")
    q.add_argument("spec", help="<name> or <name>@<version>")
    q.add_argument("--into", type=Path, required=True)
    # Where the project publishes, unless PROVISA_DEMO_REGISTRY names another (as the sandbox
    # tier and start-ui-install.sh are told).
    q.add_argument(
        "--registry", default=os.environ.get("PROVISA_DEMO_REGISTRY", bundles.PUBLISHED_AT)
    )
    args = parser.parse_args(argv)
    try:
        return {"build": build, "push": push, "pin": pin, "pull": pull}[args.command](args)
    except bundles.BundleError as refused:
        print(f"ERROR: {refused}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
