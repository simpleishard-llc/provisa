# Copyright (c) 2026 Kenneth Stott
# Canary: 61d4b8e2-9a7f-4c05-8e31-b2f6a0d9c7e4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Capture the statements BI tools and psql send to browse a schema (REQ-2204).

Each tool, at a pinned version, connects through the recording proxy (proxy.py) to a PostgreSQL 17
seeded with the pgwire conformance job's fixture (pgwire_catalog_types.py ``seed`` and
bi_tools/fixtures.py), signs in as a role of its own (so the recording tells the tools apart), and
browses schema ``conformance`` as its schema browser does:

* psql: the PostgreSQL 17.11 image's own psql runs \\dn, \\d, \\dt, \\dv, \\di, \\df (each also over
  ``conformance.*``) and \\d+ of each fixture table, in one session.
* Metabase: its official image, set up, the database added and synced, re-synced and its schema read
  back through its HTTP API (``/api/setup``, ``/api/database``, ``sync_schema``,
  ``/api/database/:id/metadata``, ``/api/table/:id/query_metadata``). Its sync is its browser.
* Grafana: its official image with the bundled PostgreSQL data source added through its HTTP API,
  checked (``/health``), and the SQL its query editor sends to list tables and a table's columns
  (postgresMetaQuery.ts of the bundled plugin: getVersion, getTimescaleDBVersion, showTables, then
  getSchema of each table showTables lists) run through ``/api/ds/query``, as the editor runs them.
* DBeaver: a desktop application with no headless schema browser, captured once by hand
  (``serve``): the PostgreSQL and the proxy stay up while a person connects DBeaver and browses, as
  docs/conformance/pgwire.md describes.

Each tool's statements are written to ``bi_tools/<tool>.yaml`` with the tool's version, in the order
first sent, deduplicated, each with the bind parameters it was sent with (type OID and value). OIDs
of the fixture's objects become ``{{oid:<catalog>:<name>}}`` tokens, and the database's and the
tool user's names ``{{database}}`` and ``{{user}}``, which the replay resolves on each server
(replay.py), since PostgreSQL and Provisa number and name them differently.

The data queries (REQ-2404, docs/arch/pgwire-adapter-design.md section 11, job 6) are captured
apart from the browse, by ``data``: Metabase's saved questions and a dashboard, and a Grafana
dashboard, each filtered by date and each run several times with the same values and then with
others, as a person opening them again does:

* Metabase: three saved questions (a query-builder one with a date filter, a native one with a
  date field filter, a native one with a date variable) and one over the fixture's timestamptz,
  run through ``/api/card/:id/query``; ad hoc questions through ``/api/dataset``; a dashboard with a
  date parameter mapped to two of the questions, each of its cards run through the dashcard query
  endpoint, as the dashboard does when opened.
* Grafana: a dashboard of panels filtered by ``$__timeFilter`` saved, read back, and each panel's
  query run through ``/api/ds/query`` over absolute and relative ranges, as the dashboard does
  when opened.

Every statement each tool sends from its first data step on is kept, in the order sent, with
repeats and the transaction statements around each read, under the step that sent it: the
connection, the statement's name, its parameters, its result formats and its row limit. They are
written to ``bi_tools/data/<tool>.yaml``, beside and apart from the browse's statements, which the
conformance job replays. Each query is checked: one that fails, or returns no rows where the
fixture has rows in its range, stops the capture. The integration test
tests/integration/test_bi_tools_data_capture.py runs it in CI and keeps the files in the lane's
results.

Usage (Docker, the job's .venv; through ~/.provisa-agent/heavy.sh on a shared machine):
  capture.py run [--tools psql metabase grafana]
  capture.py data [--tools metabase grafana] [--out-dir DIR]
  capture.py serve --tool dbeaver --version 25.1.4     # by hand: browse, then press Enter
"""

# Requirements: REQ-2204, REQ-2404

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

#: The pinned images: PostgreSQL as the pgwire job runs it (its psql is the psql captured).
PG_IMAGE = "postgres:17.11"
METABASE_IMAGE = "metabase/metabase:v0.64.5"
GRAFANA_IMAGE = "grafana/grafana:13.3.0"

PG_PORT = 55491
PROXY_PORT = 55492
METABASE_PORT = 55493
GRAFANA_PORT = 55494
#: The database the tools browse: a name of its own, so a statement naming it is told from one
#: naming schema ``conformance``.
DATABASE = "bitools"
PASSWORD = "capture-only-not-a-secret"
#: Where a container reaches the proxy on the host. Docker on Linux (the CI runner) resolves the
#: name only when the container is started with it mapped to the host's gateway.
HOST_FROM_CONTAINER = "host.docker.internal"
HOST_GATEWAY = ("--add-host", f"{HOST_FROM_CONTAINER}:host-gateway")
#: Where the data captures are written: not ``bi_tools/*.yaml``, which the conformance job replays.
DATA_DIR = HERE / "data"

TOOLS = ("psql", "metabase", "grafana", "dbeaver")
SCHEMA = "conformance"
#: psql's browse: the brief's meta-commands, each over the search path and over the fixture schema,
#: and each fixture table described in full.
PSQL_COMMANDS = [
    "\\dn",
    "\\d",
    "\\dt",
    "\\dt conformance.*",
    "\\dv conformance.*",
    "\\di conformance.*",
    "\\df",
    "\\df conformance.*",
    "\\d+ conformance.types_fixture",
    "\\d+ conformance.bi_customer",
    "\\d+ conformance.bi_order",
]

#: The first OID PostgreSQL gives a user object: only these are the fixture's.
FIRST_USER_OID = 16384


def user_of(tool: str) -> str:
    """The role a tool signs in as."""
    return f"bi_{tool}"


# --- the SQL Grafana's PostgreSQL query editor sends (postgresMetaQuery.ts, bundled plugin) -----


def _grafana_schema_constraint() -> str:
    return """
          quote_ident(table_schema) IN (
          SELECT
            CASE WHEN trim(s[i]) = '"$user"' THEN user ELSE trim(s[i]) END
          FROM
            generate_series(
              array_lower(string_to_array(current_setting('search_path'),','),1),
              array_upper(string_to_array(current_setting('search_path'),','),1)
            ) as i,
            string_to_array(current_setting('search_path'),',') s
          )"""


def grafana_version() -> str:
    return "SELECT current_setting('server_version_num')::int/100 as version"


def grafana_timescaledb_version() -> str:
    return "SELECT extversion FROM pg_extension WHERE extname = 'timescaledb'"


def grafana_show_tables() -> str:
    c = _grafana_schema_constraint()
    return f"""SELECT
    CASE WHEN {c}
      THEN quote_ident(table_name)
      ELSE quote_ident(table_schema) || '.' || quote_ident(table_name)
    END AS "table"
    FROM information_schema.tables
    WHERE quote_ident(table_schema) NOT IN ('information_schema',
                             'pg_catalog',
                             '_timescaledb_cache',
                             '_timescaledb_catalog',
                             '_timescaledb_internal',
                             '_timescaledb_config',
                             'timescaledb_information',
                             'timescaledb_experimental')
    ORDER BY CASE WHEN {c} THEN 0 ELSE 1 END, 1"""


def grafana_get_schema(table: str) -> str:
    part = "'" + table.replace("'", "''") + "'"
    return f"""SELECT quote_ident(column_name) AS "column", data_type AS "type"
    FROM information_schema.columns
    WHERE
      CASE WHEN array_length(parse_ident({part}),1) = 2
        THEN quote_ident(table_schema) = (parse_ident({part}))[1]
          AND quote_ident(table_name) = (parse_ident({part}))[2]
        ELSE quote_ident(table_name) = {part}
          AND {_grafana_schema_constraint()}
      END"""


# --- turning a recording into stored statements ----------------------------------------------


def statement_key(entry: dict[str, Any]) -> str:
    """Two recorded statements are one when their SQL and parameters are the same."""
    return json.dumps([entry["sql"], entry.get("params") or []], sort_keys=True)


def dedupe(entries: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries, each once, in the order first sent."""
    seen: set[str] = set()
    out = []
    for entry in entries:
        key = statement_key(entry)
        if key not in seen:
            seen.add(key)
            out.append(entry)
    return out


def tokenise(text: str, oids: dict[int, str], names: dict[str, str]) -> str:
    """``text`` with each fixture OID and each of ``names`` (a literal word: the database's name,
    the tool's user) replaced by its token. A number or word is replaced only standing alone."""
    for oid, token in oids.items():
        text = re.sub(rf"(?<![\w.$]){oid}(?![\w.])", token, text)
    for word, token in names.items():
        text = re.sub(rf"(?<![\w$]){re.escape(word)}(?![\w$])", token, text)
    return text


def stored(
    entries: Iterable[dict[str, Any]], oids: dict[int, str], names: dict[str, str]
) -> list[dict[str, Any]]:
    """The recorded entries of one tool as stored statements: tokenised, then deduplicated (the
    same statement for two connections' OIDs is one), each with an id."""
    out = []
    for entry in entries:
        statement: dict[str, Any] = {
            "protocol": entry["protocol"],
            "sql": tokenise(entry["sql"], oids, names),
        }
        params = entry.get("params") or []
        if params:
            statement["params"] = _tokenised_params(params, oids, names)
        out.append(statement)
    return [{"id": i + 1, **s} for i, s in enumerate(dedupe(out))]


def _tokenised_params(
    params: list[dict[str, Any]], oids: dict[int, str], names: dict[str, str]
) -> list[dict[str, Any]]:
    """Each text parameter's value tokenised; a binary value is not text and stays as sent."""
    return [
        {**p, "value": None if p["value"] is None else tokenise(p["value"], oids, names)}
        if p.get("format", 0) == 0
        else p
        for p in params
    ]


def kept(
    lines: list[dict[str, Any]],
    marks: list[tuple[str, int]],
    user: str,
    oids: dict[int, str],
    names: dict[str, str],
) -> list[dict[str, Any]]:
    """Every statement ``user`` sent from the first mark on, in the order sent, none dropped as a
    repeat, each under the step whose mark it follows. ``lines`` is the whole recording, one entry
    per line; a mark is (step, the number of lines recorded when the step began)."""
    out: list[dict[str, Any]] = []
    for index, entry in enumerate(lines):
        if index < marks[0][1] or entry["user"] != user:
            continue
        step = [label for label, start in marks if start <= index][-1]
        statement: dict[str, Any] = {
            "id": len(out) + 1,
            "step": step,
            "conn": entry["conn"],
            "protocol": entry["protocol"],
        }
        if entry["protocol"] == "extended":
            statement["statement"] = entry["statement"]
        statement["sql"] = tokenise(entry["sql"], oids, names)
        if entry.get("params"):
            statement["params"] = _tokenised_params(entry["params"], oids, names)
        for key in ("result_formats", "limit"):
            if key in entry:
                statement[key] = entry[key]
        out.append(statement)
    return out


#: The fixture's objects, each with the token naming it (a statement that names an object by OID).
OID_QUERY = """
SELECT c.oid::int8, 'pg_class:' || n.nspname || '.' || c.relname
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %(schema)s
UNION ALL
SELECT t.oid::int8, 'pg_type:' || n.nspname || '.' || t.typname
  FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace WHERE n.nspname = %(schema)s
UNION ALL
SELECT k.oid::int8, 'pg_constraint:' || n.nspname || '.' || k.conname
  FROM pg_constraint k JOIN pg_namespace n ON n.oid = k.connamespace WHERE n.nspname = %(schema)s
UNION ALL
SELECT oid::int8, 'pg_namespace:' || nspname FROM pg_namespace WHERE nspname = %(schema)s
UNION ALL
SELECT oid::int8, 'pg_database:' FROM pg_database WHERE datname = current_database()
UNION ALL
SELECT oid::int8, 'pg_authid:' FROM pg_roles WHERE rolname = %(user)s
"""


def fixture_oids(pg_dsn: str, user: str) -> dict[int, str]:
    import psycopg

    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        rows = conn.execute(OID_QUERY, {"schema": SCHEMA, "user": user}).fetchall()
    return {oid: "{{oid:" + name + "}}" for oid, name in rows if oid >= FIRST_USER_OID}


def _recorded(recording: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in recording.read_text().splitlines() if line]


def write_data(
    tool: str,
    recording: Path,
    marks: list[tuple[str, int]],
    pg_dsn: str,
    version: str,
    method: str,
    out_dir: Path = DATA_DIR,
) -> Path:
    """``bi_tools/data/<tool>.yaml``: every statement the tool sent in its data steps, as ``kept``
    gives them."""
    import yaml

    user = user_of(tool)
    statements = kept(
        _recorded(recording),
        marks,
        user,
        fixture_oids(pg_dsn, user),
        {DATABASE: "{{database}}", user: "{{user}}"},
    )
    doc = {
        "tool": tool,
        "version": version,
        "captured": dt.date.today().isoformat(),
        "method": method,
        "steps": [label for label, _ in marks],
        "statements": statements,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{tool}.yaml"
    path.write_text(yaml.dump(doc, Dumper=block_dumper(), sort_keys=False, width=100))
    print(f"{path}: {len(statements)} statements in {len(marks)} steps")
    return path


def write_tool(
    tool: str,
    recording: Path,
    pg_dsn: str,
    version: str,
    method: str,
    browse: list[str],
    out_dir: Path = HERE,
) -> Path:
    """``bi_tools/<tool>.yaml``: the tool's recorded statements as ``stored`` gives them."""
    import yaml

    user = user_of(tool)
    entries = [
        e
        for e in (json.loads(line) for line in recording.read_text().splitlines() if line)
        if e["user"] == user
    ]
    statements = stored(
        entries, fixture_oids(pg_dsn, user), {DATABASE: "{{database}}", user: "{{user}}"}
    )
    doc = {
        "tool": tool,
        "version": version,
        "captured": dt.date.today().isoformat(),
        "method": method,
        "browse": browse,
        "statements": statements,
    }
    path = out_dir / f"{tool}.yaml"
    path.write_text(yaml.dump(doc, Dumper=block_dumper(), sort_keys=False, width=100))
    print(f"{path}: {len(statements)} statements ({len(entries)} sent)")
    return path


def block_dumper() -> type:
    """yaml's SafeDumper writing a multi-line string as a block, so a stored statement reads as
    its SQL."""
    import yaml

    class Dumper(yaml.SafeDumper):
        pass

    def text(dumper: yaml.SafeDumper, value: str) -> Any:
        style = "|" if "\n" in value else None
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)

    Dumper.add_representer(str, text)
    return Dumper


# --- the environment: PostgreSQL, the proxy and the tools' containers ------------------------


def _docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True)
    if check and done.returncode:
        raise SystemExit(f"docker {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip()


def _run_container(
    name: str, ports: str, image: str, options: list[str], command: list[str]
) -> None:
    """A detached container that reaches the host as ``HOST_FROM_CONTAINER``."""
    _docker("run", *HOST_GATEWAY, "-d", "--name", name, "-p", ports, *options, image, *command)


def _wait(what: str, ready, timeout: float = 600) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ready():
            return
        time.sleep(2)
    raise SystemExit(f"{what} was not ready within {timeout:.0f}s")


def pg_dsn(user: str = "postgres", password: str = PASSWORD) -> str:
    return f"host=127.0.0.1 port={PG_PORT} dbname={DATABASE} user={user} password={password}"


def _pg_ready() -> bool:
    import psycopg

    try:
        psycopg.connect(pg_dsn(), connect_timeout=2).close()
        return True
    except psycopg.Error:
        return False


def start_postgres(name: str) -> None:
    """PostgreSQL 17 with the job's fixture in database ``bitools`` and a role per tool."""
    import psycopg

    import pgwire_catalog_types
    from bi_tools import fixtures

    _docker("rm", "-f", name, check=False)
    _run_container(
        name, f"{PG_PORT}:5432", PG_IMAGE,
        ["-e", f"POSTGRES_PASSWORD={PASSWORD}", "-e", f"POSTGRES_DB={DATABASE}"], [],
    )  # fmt: skip
    _wait("PostgreSQL", _pg_ready, 120)
    pgwire_catalog_types.seed(pg_dsn())
    with psycopg.connect(pg_dsn(), autocommit=True) as conn:
        for statement in fixtures.ddl():
            conn.execute(statement)
        for tool in TOOLS:
            user = user_of(tool)
            conn.execute(f"DROP ROLE IF EXISTS {user}")
            conn.execute(f"CREATE ROLE {user} LOGIN PASSWORD '{PASSWORD}'")
            conn.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {user}")
            conn.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {SCHEMA} TO {user}")


def start_proxy(recording: Path) -> None:
    """The recording proxy, in a thread of this process, from every interface to PostgreSQL."""
    import asyncio

    from bi_tools import proxy

    recording.write_text("")
    thread = threading.Thread(
        target=lambda: asyncio.run(
            proxy.serve(("0.0.0.0", PROXY_PORT), ("127.0.0.1", PG_PORT), recording)
        ),
        daemon=True,
    )
    thread.start()
    time.sleep(1)


def settle(recording: Path, user: str, quiet: float = 15, timeout: float = 900) -> None:
    """Wait until ``user`` has sent nothing for ``quiet`` seconds."""

    def sent() -> int:
        return sum(1 for line in recording.read_text().splitlines() if f'"user": "{user}"' in line)

    deadline = time.monotonic() + timeout
    last, since = sent(), time.monotonic()
    while time.monotonic() < deadline:
        time.sleep(3)
        now = sent()
        if now != last:
            last, since = now, time.monotonic()
        elif time.monotonic() - since >= quiet:
            return
    raise SystemExit(f"{user} was still sending after {timeout:.0f}s")


def _http(method: str, url: str, body: Any = None, headers: dict[str, str] | None = None) -> Any:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            raw = response.read()
    except urllib.error.HTTPError as refused:
        # The body says why: a capture runs only in CI, where a bare status explains nothing.
        raise SystemExit(
            f"{method} {url}: {refused.code} {refused.read().decode(errors='replace')[:2000]}"
        ) from refused
    return json.loads(raw) if raw.strip() else None


def _answers(url: str) -> bool:
    try:
        _http("GET", url)
        return True
    except (urllib.error.URLError, ConnectionError, TimeoutError, SystemExit):
        return False


def metabase_rows(answer: dict[str, Any], what: str, expect_rows: bool) -> list[Any]:
    """A Metabase query's rows; it answers a failed query with a 2xx, so its status is read."""
    if answer.get("status") != "completed":
        raise SystemExit(f"Metabase {what}: {answer.get('status')}: {answer.get('error')}")
    rows = answer["data"]["rows"]
    if expect_rows and not rows:
        raise SystemExit(f"Metabase {what}: no rows, and the fixture has rows in its range")
    return rows


def grafana_rows(answer: dict[str, Any], what: str, expect_rows: bool) -> int:
    """How many rows a Grafana query gave; it answers a failed query with its error in the body."""
    result = answer["results"]["A"]
    if result.get("error"):
        raise SystemExit(f"Grafana {what}: {result['error']}")
    rows = sum(
        len(frame["data"]["values"][0]) if frame["data"]["values"] else 0
        for frame in result.get("frames") or []
    )
    if expect_rows and not rows:
        raise SystemExit(f"Grafana {what}: no rows, and the fixture has rows in its range")
    return rows


class Marks:
    """The steps of a data capture, numbered from 1 so a step repeated is told apart: each with
    the number of lines recorded when it began."""

    def __init__(self, recording: Path) -> None:
        self.recording = recording
        self.marks: list[tuple[str, int]] = []

    def __call__(self, label: str) -> None:
        step = f"{len(self.marks) + 1}: {label}"
        self.marks.append((step, len(self.recording.read_text().splitlines())))


# --- the tools ---------------------------------------------------------------------------------


def capture_psql(recording: Path) -> tuple[str, str, list[str]]:
    version = _docker("run", "--rm", PG_IMAGE, "psql", "--version")
    args = [
        "run", *HOST_GATEWAY, "--rm", "-e", f"PGPASSWORD={PASSWORD}", PG_IMAGE, "psql", "-X",
        "-h", HOST_FROM_CONTAINER, "-p", str(PROXY_PORT), "-U", user_of("psql"), "-d", DATABASE,
    ]  # fmt: skip
    for command in PSQL_COMMANDS:
        args += ["-c", command]
    print(_docker(*args))
    settle(recording, user_of("psql"), quiet=3)
    method = f"Automated: {PG_IMAGE}'s psql (-X), one session, through the recording proxy."
    return re.search(r"\d+\.\d+", version).group(), method, PSQL_COMMANDS


METABASE_BASE = f"http://127.0.0.1:{METABASE_PORT}"


def _metabase_up(name: str, recording: Path) -> tuple[dict[str, str], int]:
    """Metabase started, set up, the database added and its first sync done: (auth, database)."""
    base = METABASE_BASE
    _docker("rm", "-f", name, check=False)
    _run_container(name, f"{METABASE_PORT}:3000", METABASE_IMAGE, [], [])
    _wait("Metabase", lambda: _answers(f"{base}/api/health"), 600)
    token = _http("GET", f"{base}/api/session/properties")["setup-token"]
    session = _http(
        "POST",
        f"{base}/api/setup",
        {
            "token": token,
            "user": {
                "first_name": "Conformance",
                "last_name": "Capture",
                "email": "capture@example.com",
                "password": "Capture-only-2026!",
                "password_confirm": "Capture-only-2026!",
            },
            "prefs": {"site_name": "capture", "allow_tracking": False},
        },
    )["id"]
    auth = {"X-Metabase-Session": session}
    database = _http(
        "POST",
        f"{base}/api/database",
        {
            "engine": "postgres",
            "name": "conformance",
            "details": {
                "host": HOST_FROM_CONTAINER,
                "port": PROXY_PORT,
                "dbname": DATABASE,
                "user": user_of("metabase"),
                "password": PASSWORD,
                "ssl": False,
            },
            "is_full_sync": True,
        },
        auth,
    )
    db = database["id"]
    _wait(
        "Metabase's first sync",
        lambda: (
            _http("GET", f"{base}/api/database/{db}", headers=auth).get("initial_sync_status")
            == "complete"
        ),
        900,
    )
    settle(recording, user_of("metabase"))
    return auth, db


def capture_metabase(recording: Path) -> tuple[str, str, list[str]]:
    name = "j591-bi-metabase"
    base = METABASE_BASE
    try:
        auth, db = _metabase_up(name, recording)
        _http("POST", f"{base}/api/database/{db}/sync_schema", {}, auth)
        settle(recording, user_of("metabase"))
        metadata = _http("GET", f"{base}/api/database/{db}/metadata", headers=auth)
        for table in metadata["tables"]:
            _http("GET", f"{base}/api/table/{table['id']}/query_metadata", headers=auth)
        settle(recording, user_of("metabase"))
        version = _http("GET", f"{base}/api/session/properties", headers=auth)["version"]["tag"]
    finally:
        _docker("rm", "-f", name, check=False)
    method = (
        f"Automated: {METABASE_IMAGE} through its HTTP API: setup, add the database (first "
        "sync, analysis), sync_schema, then the database's and each table's metadata."
    )
    browse = [
        "POST /api/database (first sync and analysis)",
        "POST /api/database/:id/sync_schema",
        "GET /api/database/:id/metadata",
        "GET /api/table/:id/query_metadata for each table",
    ]
    return version, method, browse


def capture_grafana(recording: Path) -> tuple[str, str, list[str]]:
    name = "j591-bi-grafana"
    base = GRAFANA_BASE
    basic = GRAFANA_AUTH
    try:
        uid = _grafana_up(name)

        def query(sql: str) -> list[list[Any]]:
            answer = _http(
                "POST",
                f"{base}/api/ds/query",
                {
                    "queries": [
                        {
                            "refId": "A",
                            "datasource": {"uid": uid, "type": "grafana-postgresql-datasource"},
                            "rawSql": sql,
                            "format": "table",
                            "rawQuery": True,
                            "editorMode": "code",
                        }
                    ],
                    "from": "now-1h",
                    "to": "now",
                },
                basic,
            )
            frames = answer["results"]["A"].get("frames") or []
            return frames[0]["data"]["values"] if frames else []

        query(grafana_version())
        query(grafana_timescaledb_version())
        listed = query(grafana_show_tables())
        tables = [t for t in (listed[0] if listed else []) if t.startswith(f"{SCHEMA}.")]
        for table in tables:
            query(grafana_get_schema(table))
        settle(recording, user_of("grafana"), quiet=5)
        version, plugin = _grafana_versions()
    finally:
        _docker("rm", "-f", name, check=False)
    method = (
        f"Automated: {GRAFANA_IMAGE} (bundled grafana-postgresql-datasource {plugin}) through "
        "its HTTP API: the data source added and checked, then the SQL its query editor sends "
        "(postgresMetaQuery.ts) run through /api/ds/query."
    )
    browse = [
        "POST /api/datasources",
        "GET /api/datasources/uid/:uid/health",
        "getVersion, getTimescaleDBVersion, showTables",
        f"getSchema of each table: {', '.join(tables)}",
    ]
    return f"{version} (plugin {plugin})", method, browse


GRAFANA_BASE = f"http://127.0.0.1:{GRAFANA_PORT}"
GRAFANA_AUTH = {"Authorization": "Basic " + base64.b64encode(f"admin:{PASSWORD}".encode()).decode()}
GRAFANA_SOURCE = "grafana-postgresql-datasource"


def _grafana_versions() -> tuple[str, str]:
    version = _http("GET", f"{GRAFANA_BASE}/api/health")["version"]
    plugin = _http(
        "GET", f"{GRAFANA_BASE}/api/plugins/{GRAFANA_SOURCE}/settings", headers=GRAFANA_AUTH
    )["info"]["version"]
    return version, plugin


def _grafana_up(name: str) -> str:
    """Grafana started and the data source added and checked: the data source's uid."""
    base, basic = GRAFANA_BASE, GRAFANA_AUTH
    _docker("rm", "-f", name, check=False)
    _run_container(
        name, f"{GRAFANA_PORT}:3000", GRAFANA_IMAGE,
        ["-e", f"GF_SECURITY_ADMIN_PASSWORD={PASSWORD}"], [],
    )  # fmt: skip
    _wait("Grafana", lambda: _answers(f"{base}/api/health"), 300)
    source = _http(
        "POST",
        f"{base}/api/datasources",
        {
            "name": "conformance",
            "type": "grafana-postgresql-datasource",
            "access": "proxy",
            "url": f"{HOST_FROM_CONTAINER}:{PROXY_PORT}",
            "user": user_of("grafana"),
            "jsonData": {
                "database": DATABASE,
                "sslmode": "disable",
                "postgresVersion": 1700,
                "timescaledb": False,
            },
            "secureJsonData": {"password": PASSWORD},
        },
        basic,
    )["datasource"]
    uid = source["uid"]
    _http("GET", f"{base}/api/datasources/uid/{uid}/health", headers=basic)
    return uid


CAPTURES = {"psql": capture_psql, "metabase": capture_metabase, "grafana": capture_grafana}


# --- the data queries: saved questions and dashboards filtered by date (REQ-2404) ---------------

#: How often each question or dashboard is opened with the same values: more than the five
#: unnamed Parses after which pgjdbc, Metabase's driver, names its statement.
REPEATS = 6
#: The fixture's orders are placed 2026-01-02 and 2026-02-03 (fixtures.py); its typed row is
#: stamped 2024-06-15 (pgwire_catalog_types.py).
ORDERS_RANGE = "2026-01-01~2026-03-31"


def capture_metabase_data(recording: Path) -> tuple[str, str, list[tuple[str, int]]]:
    """Metabase's saved questions and a dashboard, each filtered by date, each run ``REPEATS``
    times with the same values and then with others."""
    name = "j591-bi-metabase"
    base = METABASE_BASE
    marks = Marks(recording)
    try:
        auth, db = _metabase_up(name, recording)
        metadata = _http("GET", f"{base}/api/database/{db}/metadata", headers=auth)
        tables = {t["name"]: t for t in metadata["tables"]}
        order = {f["name"]: f["id"] for f in tables["bi_order"]["fields"]}
        typed = {f["name"]: f["id"] for f in tables["types_fixture"]["fields"]}
        order_table = tables["bi_order"]["id"]

        def field(fid: int, unit: str | None = None) -> list[Any]:
            return ["field", fid, {"temporal-unit": unit} if unit else None]

        def card(title: str, query: dict[str, Any]) -> int:
            body = {
                "name": title,
                "type": "question",
                "display": "table",
                "visualization_settings": {},
                "dataset_query": {"database": db, **query},
            }
            return _http("POST", f"{base}/api/card", body, auth)["id"]

        def builder(filter_clause: list[Any]) -> dict[str, Any]:
            return {
                "type": "query",
                "query": {
                    "source-table": order_table,
                    "aggregation": [["sum", field(order["total"])]],
                    "breakout": [field(order["placed"], "month")],
                    "filter": filter_clause,
                },
            }

        def tag(tag_name: str, kind: str, **more: Any) -> dict[str, Any]:
            return {
                "id": str(uuid.uuid4()),
                "name": tag_name,
                "display-name": tag_name.title(),
                "type": kind,
                **more,
            }

        placed_tag = tag(
            "placed",
            "dimension",
            dimension=field(order["placed"]),
            **{"widget-type": "date/all-options"},
        )
        since_tag = tag("since", "date")
        stamped_tag = tag(
            "stamped", "dimension", dimension=field(typed["c_timestamptz"]),
            **{"widget-type": "date/all-options"},
        )  # fmt: skip

        def native(sql: str, tags: list[dict[str, Any]]) -> dict[str, Any]:
            return {
                "type": "native",
                "native": {"query": sql, "template-tags": {t["name"]: t for t in tags}},
            }

        revenue = card(
            "Revenue by month",
            builder(["between", field(order["placed"]), "2026-01-01", "2026-03-31"]),
        )
        orders = card(
            "Orders placed",
            native(
                "SELECT id, customer_id, total, placed FROM conformance.bi_order "
                "WHERE {{placed}} ORDER BY placed",
                [placed_tag],
            ),
        )
        since = card(
            "Orders since",
            native(
                "SELECT id, total, placed FROM conformance.bi_order WHERE placed >= {{since}}",
                [since_tag],
            ),
        )
        stamped = card(
            "Typed values by stamp",
            native(
                "SELECT c_timestamptz, c_timestamp, c_date, c_int4 FROM conformance.types_fixture "
                "WHERE {{stamped}}",
                [stamped_tag],
            ),
        )

        def parameter(t: dict[str, Any], kind: str, value: str, target: str) -> dict[str, Any]:
            return {
                "id": t["id"],
                "type": kind,
                "value": value,
                "target": [target, ["template-tag", t["name"]]],
            }

        def run_card(label: str, card_id: int, parameters: list[Any], expect: bool) -> None:
            marks(label)
            answer = _http(
                "POST", f"{base}/api/card/{card_id}/query", {"parameters": parameters}, auth
            )
            metabase_rows(answer, label, expect)

        for i in range(REPEATS):
            run_card(
                f"saved question 'Revenue by month' (query builder), run {i + 1}", revenue, [], True
            )
        for value, expect in [(ORDERS_RANGE, True)] * REPEATS + [
            ("2026-01-02", True),
            ("2026-02-01~2026-02-28", True),
            ("past30days", False),
        ]:
            run_card(
                f"saved question 'Orders placed' (native, date field filter {value})",
                orders,
                [parameter(placed_tag, "date/all-options", value, "dimension")],
                expect,
            )
        for value in ["2026-01-15", "2026-01-15", "2026-02-01"]:
            run_card(
                f"saved question 'Orders since' (native, date variable {value})",
                since,
                [parameter(since_tag, "date/single", value, "variable")],
                True,
            )
        for value in ["2024-06-01~2024-06-30", "2024-06-01~2024-06-30", "2024-06-15"]:
            run_card(
                f"saved question 'Typed values by stamp' (native, timestamptz field filter {value})",
                stamped,
                [parameter(stamped_tag, "date/all-options", value, "dimension")],
                True,
            )
        for label, clause, expect in [
            ("between 2026-02-01 and 2026-02-28", ["between", field(order["placed"]), "2026-02-01", "2026-02-28"], True),
            ("between 2026-02-01 and 2026-02-28", ["between", field(order["placed"]), "2026-02-01", "2026-02-28"], True),
            ("past 30 days", ["time-interval", field(order["placed"]), -30, "day"], False),
        ]:  # fmt: skip
            marks(f"ad hoc question: revenue by month, placed {label}")
            answer = _http("POST", f"{base}/api/dataset", {"database": db, **builder(clause)}, auth)
            metabase_rows(answer, label, expect)

        dashboard = _http(
            "POST",
            f"{base}/api/dashboard",
            {
                "name": "Orders",
                "parameters": [
                    {"id": "placed", "name": "Placed", "slug": "placed", "type": "date/all-options"}
                ],
            },
            auth,
        )["id"]
        mapped = {
            revenue: ["dimension", field(order["placed"])],
            orders: ["dimension", ["template-tag", "placed"]],
        }
        _http(
            "PUT",
            f"{base}/api/dashboard/{dashboard}",
            {
                "dashcards": [
                    {
                        "id": -(i + 1),
                        "card_id": card_id,
                        "row": 0,
                        "col": 12 * i,
                        "size_x": 12,
                        "size_y": 6,
                        "parameter_mappings": [
                            {"parameter_id": "placed", "card_id": card_id, "target": target}
                        ],
                    }
                    for i, (card_id, target) in enumerate(mapped.items())
                ]
            },
            auth,
        )
        dashcards = _http("GET", f"{base}/api/dashboard/{dashboard}", headers=auth)["dashcards"]
        if {d["card_id"] for d in dashcards} != set(mapped):
            raise SystemExit(f"Metabase dashboard {dashboard}: its cards are {dashcards}")
        for value, expect in [(ORDERS_RANGE, True)] * REPEATS + [
            ("2026-02-01~2026-02-28", True),
            ("past3months", False),
        ]:
            marks(f"dashboard 'Orders' opened, Placed {value}")
            for d in dashcards:
                parameters = [
                    {
                        "id": "placed",
                        "type": "date/all-options",
                        "value": value,
                        "target": mapped[d["card_id"]],
                    }
                ]
                answer = _http(
                    "POST",
                    f"{base}/api/dashboard/{dashboard}/dashcard/{d['id']}/card/{d['card_id']}/query",
                    {"parameters": parameters},
                    auth,
                )
                metabase_rows(answer, f"dashboard card {d['card_id']}, Placed {value}", expect)
        settle(recording, user_of("metabase"), quiet=5)
        version = _http("GET", f"{base}/api/session/properties", headers=auth)["version"]["tag"]
    finally:
        _docker("rm", "-f", name, check=False)
    method = (
        f"Automated: {METABASE_IMAGE} through its HTTP API, after setup and the database's first "
        f"sync: saved questions run through /api/card/:id/query, ad hoc questions through "
        f"/api/dataset, and a dashboard's cards through its dashcard query endpoint, each "
        f"filtered by date and run {REPEATS} times with the same values, then with others."
    )
    return version, method, marks.marks


#: The Grafana dashboard's panels, each filtered by the dashboard's time range, and the ranges
#: (``GRAFANA_RANGES``) in which the fixture has rows for it.
GRAFANA_PANELS: list[dict[str, Any]] = [
    {
        "title": "Revenue by day",
        "type": "timeseries",
        "format": "time_series",
        "sql": "SELECT $__timeGroupAlias(placed, '1d'), sum(total) AS revenue "
        "FROM conformance.bi_order WHERE $__timeFilter(placed) GROUP BY 1 ORDER BY 1",
        "rows_in": "orders",
    },
    {
        "title": "Orders by region",
        "type": "table",
        "format": "table",
        "sql": "SELECT o.placed AS time, c.region, o.total FROM conformance.bi_order o "
        "JOIN conformance.bi_customer c ON c.id = o.customer_id "
        "WHERE $__timeFilter(o.placed) ORDER BY 1",
        "rows_in": "orders",
    },
    {
        "title": "Typed values",
        "type": "table",
        "format": "table",
        "sql": "SELECT c_timestamptz AS time, c_timestamp, c_date, c_int4 "
        "FROM conformance.types_fixture WHERE $__timeFilter(c_timestamptz)",
        "rows_in": "typed",
    },
]


def _ms(day: str) -> str:
    stamp = dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc)
    return str(int(stamp.timestamp() * 1000))


#: (label, from, to, which panels' rows the range holds): the dashboard opened over each.
GRAFANA_RANGES: list[tuple[str, str, str, str | None]] = [
    ("2026-01-01 to 2026-03-01", _ms("2026-01-01"), _ms("2026-03-01"), "orders")
] * REPEATS + [
    ("2026-02-01 to 2026-03-01", _ms("2026-02-01"), _ms("2026-03-01"), "orders"),
    ("2024-06-01 to 2024-07-01", _ms("2024-06-01"), _ms("2024-07-01"), "typed"),
    ("2024-06-01 to 2024-07-01", _ms("2024-06-01"), _ms("2024-07-01"), "typed"),
    ("now-30d to now", "now-30d", "now", None),
]


def capture_grafana_data(recording: Path) -> tuple[str, str, list[tuple[str, int]]]:
    """A Grafana dashboard of date-filtered panels saved, read back and opened over several
    ranges: each panel's query run through /api/ds/query, one request a panel, as it is opened."""
    name = "j591-bi-grafana"
    base, basic = GRAFANA_BASE, GRAFANA_AUTH
    marks = Marks(recording)
    try:
        uid = _grafana_up(name)
        source = {"uid": uid, "type": GRAFANA_SOURCE}

        def target(panel: dict[str, Any]) -> dict[str, Any]:
            return {
                "refId": "A",
                "datasource": source,
                "rawSql": panel["sql"],
                "format": panel["format"],
                "rawQuery": True,
                "editorMode": "code",
            }

        _http(
            "POST",
            f"{base}/api/dashboards/db",
            {
                "dashboard": {
                    "uid": "bi-orders",
                    "title": "Orders",
                    "time": {"from": "2026-01-01T00:00:00.000Z", "to": "2026-03-01T00:00:00.000Z"},
                    "panels": [
                        {
                            "id": i + 1,
                            "type": panel["type"],
                            "title": panel["title"],
                            "gridPos": {"x": 0, "y": 8 * i, "w": 24, "h": 8},
                            "datasource": source,
                            "targets": [target(panel)],
                        }
                        for i, panel in enumerate(GRAFANA_PANELS)
                    ],
                },
                "overwrite": True,
            },
            basic,
        )
        saved = _http("GET", f"{base}/api/dashboards/uid/bi-orders", headers=basic)["dashboard"]
        panels = saved["panels"]
        if [p["targets"][0]["rawSql"] for p in panels] != [p["sql"] for p in GRAFANA_PANELS]:
            raise SystemExit(f"Grafana dashboard bi-orders: its panels are {panels}")
        for label, start, end, holds in GRAFANA_RANGES:
            marks(f"dashboard 'Orders' opened, {label}")
            for panel, spec in zip(panels, GRAFANA_PANELS):
                answer = _http(
                    "POST",
                    f"{base}/api/ds/query",
                    {
                        "queries": [
                            {**panel["targets"][0], "intervalMs": 3_600_000, "maxDataPoints": 1000}
                        ],
                        "from": start,
                        "to": end,
                    },
                    basic,
                )
                grafana_rows(answer, f"panel '{spec['title']}', {label}", spec["rows_in"] == holds)
        settle(recording, user_of("grafana"), quiet=5)
        version, plugin = _grafana_versions()
    finally:
        _docker("rm", "-f", name, check=False)
    method = (
        f"Automated: {GRAFANA_IMAGE} (bundled {GRAFANA_SOURCE} {plugin}) through its HTTP API: "
        "a dashboard of panels filtered by $__timeFilter saved and read back, then each panel's "
        f"query run through /api/ds/query, one request a panel, over each range, the first "
        f"{REPEATS} times."
    )
    return f"{version} (plugin {plugin})", method, marks.marks


DATA_CAPTURES = {"metabase": capture_metabase_data, "grafana": capture_grafana_data}

DBEAVER_STEPS = [
    "New connection: PostgreSQL, host 127.0.0.1, port 55492, database bitools, user bi_dbeaver",
    "Connect; expand Databases > bitools > Schemas > conformance",
    "Expand Tables, then each table's Columns, Constraints, Foreign Keys and Indexes",
    "Expand Views, Materialized Views, Functions, Sequences and Data types",
    "Open each table's editor (Properties, DDL tabs)",
    "Open Database > Session Manager (Tools > Session Manager); refresh it once",
    "Open the connection's Dashboard and leave it open for 30 seconds",
    "Disconnect",
]


def run(tools: list[str], recording: Path) -> None:
    name = "j591-bi-pg"
    start_postgres(name)
    try:
        start_proxy(recording)
        for tool in tools:
            version, method, browse = CAPTURES[tool](recording)
            write_tool(tool, recording, pg_dsn(), version, method, browse)
    finally:
        _docker("rm", "-f", name, check=False)


def data(tools: list[str], recording: Path, out_dir: Path = DATA_DIR) -> list[Path]:
    """Each tool's data queries captured and written to ``out_dir`` (``write_data``)."""
    name = "j591-bi-pg"
    written = []
    start_postgres(name)
    try:
        start_proxy(recording)
        for tool in tools:
            version, method, marks = DATA_CAPTURES[tool](recording)
            written.append(write_data(tool, recording, marks, pg_dsn(), version, method, out_dir))
    finally:
        _docker("rm", "-f", name, check=False)
    return written


def serve(tool: str, version: str, recording: Path) -> None:
    """PostgreSQL and the proxy up while a person browses with ``tool``; Enter writes it."""
    name = "j591-bi-pg"
    start_postgres(name)
    try:
        start_proxy(recording)
        print(f"Connect {tool} to 127.0.0.1:{PROXY_PORT}, database {DATABASE}, "
              f"user {user_of(tool)}, password {PASSWORD}, SSL off. Then:")  # fmt: skip
        for step in DBEAVER_STEPS:
            print(f"  - {step}")
        input("Press Enter when the browse is done: ")
        method = (
            f"By hand: {tool} {version} on macOS, through the recording proxy "
            "(capture.py serve), following the steps in browse."
        )
        write_tool(tool, recording, pg_dsn(), version, method, DBEAVER_STEPS)
    finally:
        _docker("rm", "-f", name, check=False)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--tools", nargs="+", default=list(CAPTURES), choices=list(CAPTURES))
    r.add_argument("--recording", type=Path, default=Path.cwd() / "bi-capture.jsonl")
    d = sub.add_parser("data")
    d.add_argument("--tools", nargs="+", default=list(DATA_CAPTURES), choices=list(DATA_CAPTURES))
    d.add_argument("--recording", type=Path, default=Path.cwd() / "bi-data.jsonl")
    d.add_argument("--out-dir", type=Path, default=DATA_DIR)
    s = sub.add_parser("serve")
    s.add_argument("--tool", required=True, choices=TOOLS)
    s.add_argument("--version", required=True)
    s.add_argument("--recording", type=Path, default=Path.cwd() / "bi-capture.jsonl")
    args = parser.parse_args(argv)
    if args.command == "run":
        run(args.tools, args.recording)
    elif args.command == "data":
        data(args.tools, args.recording, args.out_dir)
    else:
        serve(args.tool, args.version, args.recording)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
