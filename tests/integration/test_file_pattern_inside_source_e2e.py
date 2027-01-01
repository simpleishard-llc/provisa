# Copyright (c) 2026 Kenneth Stott
# Canary: a9ec48b6-de0a-4615-b7a2-4da32d944410
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""E2E (REQ-788): a table of a files source, with a file pattern or without one, reads only files
inside its source's own path, on the DuckDB and the PostgreSQL engine.

One server over the bundled file adapter, a files source on a folder, and another folder beside
it. A pattern of the source is previewed, saved and read. A pattern that is not inside the source
is refused by name in the preview and the save. One the model store already holds is refused at the
next start too: its table answers no rows and its replica is not built. A configuration imported
later, which adds tables to sources already registered, is held to the same rule.

A table without a pattern is one file of the folder. Its file, or the folder it is in, is replaced
by a link that leads out while the server runs: the table is refused by name from the next start,
its replica with it, and is neither offered, saved nor imported, while the source's other tables
are read.

Beside it are a source of one file, one whose path is a link, one whose path is a glob, and one
whose folder's name reads as a reference in the file adapter's model.

Everything here is the ``test`` instance.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import sqlalchemy as sa
import yaml

pytestmark = [pytest.mark.integration]

pytest.importorskip("duckdb")

_ROLE = "org_admin"
_HEADERS = {"X-Provisa-Role": _ROLE}
_ORG = "file_pattern_inside"
#: A folder's name, which Calcite would read as a reference with a default in its model's text.
_DOLLAR = "in${n-n:side}"
#: How often the file adapter of the source ``renewed`` reads its files again.
_REFRESH_SECONDS = 2
#: How long the copy of the sources ``landed`` and ``moved`` is good for.
_COPY_SECONDS = 5


def _config(folder: Path) -> dict:
    return {
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "ops", "description": "Ops"}],
        "roles": [],
        "sources": [
            # Named by no SQL keyword: postgres_fdw writes such a name unquoted ("drop.a_1"), and the
            # file adapter's server refuses to parse it.
            {"id": "inbox", "type": "files", "path": str(folder)},
            {"id": "lone", "type": "files", "path": str(folder.parent / "shared" / "public.csv")},
            {"id": "linked", "type": "files", "path": str(folder.parent / "link.csv")},
            {"id": "narrow", "type": "files", "path": str(folder.parent / "shared" / "pub*.csv")},
            {"id": "dollar", "type": "files", "path": str(folder.parent / _DOLLAR)},
            {
                "id": "packed",
                "type": "files",
                "path": str(folder.parent / "packed"),
                "mapping": {"refresh_interval": f"{_REFRESH_SECONDS} seconds"},
            },
            {
                "id": "renewed",
                "type": "files",
                "path": str(folder.parent / "renewed"),
                "mapping": {"refresh_interval": f"{_REFRESH_SECONDS} seconds"},
            },
            # Read through a copy, which is landed from the source's own server.
            *(
                {
                    "id": name,
                    "type": "files",
                    "path": str(folder.parent / name),
                    "replicate": 0,
                    "cache_ttl": _COPY_SECONDS,
                    "mapping": {"refresh_interval": f"{_REFRESH_SECONDS} seconds"},
                }
                for name in ("landed", "moved")
            ),
        ],
        "tables": [],
        "relationships": [],
        "rls_rules": [],
        "functions": [],
        "webhooks": [],
    }


def _packed(path: Path, number: int, codec: str) -> None:
    """A Parquet file of one row, put in place whole."""
    ids, amounts = pa.array([number], pa.int32()), pa.array([number * 10], pa.int32())
    pq.write_table(
        pa.table({"id": ids, "amount": amounts}), path.with_suffix(".tmp"), compression=codec
    )
    path.with_suffix(".tmp").replace(path)


@pytest.fixture(params=["duckdb", "pg"])
def served(request):
    from tests.embedded_pg import start_local_postgres
    from tests.integration.isolated_server import IsolatedServer

    with tempfile.TemporaryDirectory() as workdir:
        work = Path(workdir)
        folder, beside = work / "drop", work / "beside"
        folder.mkdir()
        beside.mkdir()
        (folder / "a_1.csv").write_text("id,amount\n1,10\n")
        (folder / "a_2.csv").write_text("id,amount\n2,20\n")
        (beside / "b.csv").write_text("id,amount\n99,990\n")
        (folder / "linked").symlink_to(beside)
        (folder / "lf.csv").write_text("id,amount\n5,50\n")
        (folder / "lc.csv").write_text("id,amount\n5,50\n")
        (folder / "ld").mkdir()
        (folder / "ld" / "ledger.csv").write_text("id,amount\n6,60\n")
        (beside / "ledger.csv").write_text("id,amount\n777,7770\n")
        renewed = work / "renewed"
        (renewed / "ld").mkdir(parents=True)
        (renewed / "a_1.csv").write_text("id,amount\n1,10\n")
        (renewed / "a_2.csv").write_text("id,amount\n2,20\n")
        (renewed / "lf.csv").write_text("id,amount\n5,50\n")
        (renewed / "ld" / "ledger.csv").write_text("id,amount\n6,60\n")
        (work / "packed").mkdir()
        _packed(work / "packed" / "bp.parquet", 3, "zstd")
        for name, number in {
            "landed/t_one": 1,
            "landed/tfive": 5,
            "v1/tsix": 6,
            "v2/tsix": 6,
        }.items():
            (work / name).parent.mkdir(exist_ok=True)
            (work / f"{name}.csv").write_text(f"id,amount\n{number},{number}0\n")
        (work / "moved").symlink_to(work / "v1")
        shared, dollar = work / "shared", work / _DOLLAR
        shared.mkdir()
        dollar.mkdir()
        (shared / "public.csv").write_text("id,amount\n5,50\n")
        (shared / "private.csv").write_text("id,amount\n66,660\n")
        (dollar / "d.csv").write_text("id,amount\n7,70\n")
        (work / "link.csv").symlink_to(beside / "b.csv")
        (beside / "c.csv").write_text("id,amount\n98,980\n")
        (work / "config.yaml").write_text(yaml.safe_dump(_config(folder)))
        store = start_local_postgres(fdws=True) if request.param == "pg" else None
        if store is None:
            where = {"materialize_store_url": f"duckdb:///{work / 'materialize.duckdb'}"}
        else:
            where = {
                "env": {"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()}
            }
        server = IsolatedServer(
            f"{_ORG}_{request.param}",
            engine=request.param,
            config=str(work / "config.yaml"),
            control_plane="own",
            enable_pgwire=True,
            app="tests.kept_reads_main:app",
            **where,
        )
        try:
            server.start()
            yield server, beside
        finally:
            server.stop_process()
            if store is not None:
                store.stop()


def _gql(srv, query: str, variables: dict) -> dict:
    r = httpx.post(
        f"{srv.base_url}/admin/graphql",
        json={"query": query, "variables": variables},
        headers=_HEADERS,
        timeout=600,  # a batch of saves builds the model once a table
    )
    assert r.status_code == 200, r.text
    return r.json()


def _preview(srv, pattern: str, source: str = "inbox") -> dict:
    return _gql(
        srv,
        "query($s: String!, $g: String) "
        "{ fileGlobPreview(sourceId: $s, glob: $g) { files { file } } }",
        {"g": pattern, "s": source},
    )


def _offered(srv, source: str = "inbox") -> set[str]:
    """The tables the Register Table form lists for a source, once its server lists."""
    deadline = time.monotonic() + 120
    while True:
        body = _gql(
            srv,
            "query($s: String!, $n: String!) "
            "{ availableTables(sourceId: $s, schemaName: $n) { name } }",
            {"s": source, "n": source},
        )
        names = {t["name"] for t in (body.get("data") or {}).get("availableTables") or []}
        if names:
            return names
        assert time.monotonic() < deadline, f"{body}\n{srv.dump_stderr_debug()[-4000:]}"
        time.sleep(2)


def _save(
    srv, tables: dict[str, tuple[str | None, dict]], source: str = "inbox"
) -> dict[str, dict]:
    columns = [
        {"name": "id", "visibleTo": [_ROLE], "dataType": "integer", "isPrimaryKey": True},
        {"name": "amount", "visibleTo": [_ROLE], "dataType": "integer"},
    ]
    body = _gql(
        srv,
        "mutation($i: [TableInput!]!) { registerTables(inputs: $i) "
        "{ tableName result { success message code } } }",
        {
            "i": [
                {
                    "sourceId": source,
                    "domainId": "ops",
                    "schemaName": source,
                    "tableName": name,
                    **({} if pattern is None else {"fileGlob": pattern}),
                    "discover": False,
                    "columns": columns,
                    **more,
                }
                for name, (pattern, more) in tables.items()
            ]
        },
    )
    assert "errors" not in body, body
    return {o["tableName"]: o["result"] for o in body["data"]["registerTables"]}


def _import(srv, source: str, table: str, pattern: str | None) -> httpx.Response:
    """Import a configuration of one table on a source it does not declare."""
    column = {"visible_to": [_ROLE], "data_type": "integer"}
    config = {
        "domains": [],
        "roles": [],
        "sources": [],
        "tables": [
            {
                "source_id": source,
                "domain_id": "ops",
                "schema": source,
                "table": table,
                **({} if pattern is None else {"file_glob": pattern}),
                "columns": [
                    {"name": "id", "is_primary_key": True, **column},
                    {"name": "amount", **column},
                ],
            }
        ],
    }
    return httpx.post(
        f"{srv.base_url}/admin/import/hasura/apply",
        json={"config_yaml": yaml.safe_dump(config)},
        headers=_HEADERS,
        timeout=600,
    )


def _ids(srv, table: str) -> tuple[list[int] | None, str]:
    r = httpx.post(
        f"{srv.base_url}/data/sql",
        json={"sql": f'SELECT "id" FROM "{table}" ORDER BY "id"', "role": _ROLE},
        headers=_HEADERS,
        timeout=120,
    )
    if r.status_code != 200 or "errors" in r.json():
        return None, r.text
    return [int(row["id"]) for row in r.json()["data"]["sql"]], r.text


def _wait_ids(srv, table: str, wanted: list[int]) -> None:
    deadline = time.monotonic() + 120
    while (got := _ids(srv, table))[0] != wanted:
        assert time.monotonic() < deadline, f"{table}: {got}\n{_said(srv)}"
        time.sleep(2)


def _said(srv) -> str:
    """What the server logged of attaches and reads that failed."""
    lines = srv.dump_stderr_debug().splitlines()
    told = [n for n, line in enumerate(lines) if " attach of " in line or "SQLSTATE" in line]
    return "\n".join("\n".join(lines[n : n + 4]) for n in told[-25:])


def test_a_file_pattern_reads_only_inside_its_source(served):
    srv, beside = served
    outside = {"up": "../beside/*.csv", "full": f"{beside}/*.csv", "linked": "linked/*.csv"}
    assert [f["file"] for f in _preview(srv, "a_*.csv")["data"]["fileGlobPreview"]["files"]] == [
        "a_1.csv",
        "a_2.csv",
    ]
    for pattern in outside.values():
        refused = _preview(srv, pattern)
        assert "is not inside the source's path" in refused["errors"][0]["message"], refused

    copy = {"replicate": 0, "cacheTtl": 10}
    saved = _save(
        srv,
        {
            **{name: (pattern, {}) for name, pattern in outside.items()},
            "live": ("a_*.csv", {}),
            "copied": ("a_*.csv", copy),
            "kept": ("a_*.csv", {}),
        },
    )
    for name in outside:
        assert saved[name]["code"] == "schema.file_outside_source_glob", saved
    for name in ("live", "copied", "kept"):
        assert saved[name]["success"], saved
        _wait_ids(srv, name, [1, 2])

    # A pattern the model store holds from before it was checked.
    assert srv.plane is not None
    with srv.plane.engine().begin() as conn:
        changed = conn.execute(
            sa.text(
                f'UPDATE "org_{srv.org_id}".registered_tables SET file_glob = :g '
                "WHERE table_name IN ('live', 'copied')"
            ),
            {"g": outside["up"]},
        )
        assert changed.rowcount == 2
    srv.plane.disconnect()
    srv.restart()
    deadline = time.monotonic() + 30  # past the copy's time to live
    while time.monotonic() < deadline:
        for name in ("live", "copied"):
            ids, text = _ids(srv, name)
            assert ids is None, (name, text)
            assert "is not inside the source's path" in text, (name, text)
        time.sleep(3)
    # The source's other table is read as before, and the pattern put right is too.
    _wait_ids(srv, "kept", [1, 2])
    saved = _save(srv, {"live": ("a_*.csv", {}), "copied": ("a_1*.csv", copy)})
    assert all(o["success"] for o in saved.values()), saved
    _wait_ids(srv, "live", [1, 2])
    _wait_ids(srv, "copied", [1])


def test_a_table_without_a_pattern_reads_no_file_a_link_leads_out_to(served):
    srv, beside = served
    folder = beside.parent / "drop"
    assert _offered(srv) >= {"a_1", "a_2", "lf", "lc", "ld__ledger"}
    assert not [n for n in _offered(srv) if n.startswith("linked")]
    saved = _save(
        srv,
        {
            "a_1": (None, {}),
            "lf": (None, {}),
            "lc": (None, {"replicate": 0, "cacheTtl": 10}),
            "ld__ledger": (None, {}),
            "linked__ledger": (None, {}),
        },
    )
    assert saved.pop("linked__ledger")["code"] == "schema.file_outside_source_glob", saved
    assert all(o["success"] for o in saved.values()), saved
    read = {"lf": [5], "lc": [5], "ld_ledger": [6]}  # by the names a statement reads them by
    for name, ids in {"a_1": [1], **read}.items():
        _wait_ids(srv, name, ids)

    for name in ("lf.csv", "lc.csv", "ld/ledger.csv"):
        (folder / name).unlink()
    (folder / "ld").rmdir()
    (folder / "lf.csv").symlink_to(beside / "ledger.csv")
    (folder / "lc.csv").symlink_to(beside / "ledger.csv")
    (folder / "ld").symlink_to(beside)
    for name, ids in read.items():  # what was read before it, or a refusal
        assert _ids(srv, name)[0] in (None, ids), name
    srv.restart()
    deadline = time.monotonic() + 30  # past the copy's time to live
    while time.monotonic() < deadline:
        for name in read:
            ids, text = _ids(srv, name)
            assert ids is None, (name, text)
            assert "is a link that leads out of it" in text, (name, text)
        time.sleep(3)
    _wait_ids(srv, "a_1", [1])
    offered = _offered(srv)
    assert offered >= {"a_1", "a_2"}
    assert not [n for n in offered if n.startswith("l")], offered
    saved = _save(srv, {name: (None, {}) for name in ("lf", "ld__ledger")})
    for name, outcome in saved.items():
        assert outcome["code"] == "schema.file_outside_source_glob", (name, outcome)
        answered = _import(srv, "inbox", name, None)
        assert answered.status_code == 400, (name, answered.status_code, answered.text)
        assert "import.refused" in answered.text, (name, answered.text)

    (folder / "lf.csv").unlink()
    (folder / "lf.csv").write_text("id,amount\n8,80\n")
    srv.restart()
    _wait_ids(srv, "lf", [8])


def test_a_source_read_again_while_it_runs_reads_only_files_inside_it(served):
    """The file adapter of a source with a ``refresh_interval`` reads its files again as it runs."""
    srv, beside = served
    folder = beside.parent / "renewed"
    assert _offered(srv, "renewed") >= {"a_1", "a_2", "lf", "ld__ledger"}
    saved = _save(
        srv,
        {
            "a_1": (None, {}),
            "lf": (None, {}),
            "ld__ledger": (None, {}),
            "several": ("a_*.csv", {}),
        },
        "renewed",
    )
    assert all(o["success"] for o in saved.values()), saved
    for name, ids in {"a_1": [1], "lf": [5], "ld_ledger": [6], "several": [1, 2]}.items():
        _wait_ids(srv, name, ids)
    # What it reads again is what is there now.
    (folder / "a_1.csv").write_text("id,amount\n11,110\n")
    _wait_ids(srv, "a_1", [11])

    (folder / "lf.csv").unlink()
    (folder / "ld" / "ledger.csv").unlink()
    (folder / "ld").rmdir()
    (folder / "a_2.csv").unlink()
    for name, leads_to in {
        "lf.csv": beside / "ledger.csv",
        "ld": beside,
        "a_2.csv": beside / "ledger.csv",
    }.items():
        (folder / name).symlink_to(leads_to)
    deadline = time.monotonic() + 10 * _REFRESH_SECONDS
    while time.monotonic() < deadline:
        for name in ("lf", "ld_ledger", "several"):
            ids, text = _ids(srv, name)
            assert ids is None, (name, text)
            assert "is a link that leads out of it" in text, (name, text)
        assert _ids(srv, "a_1")[0] == [11]
        time.sleep(1)


def test_a_copy_is_landed_only_from_files_inside_its_source(served):
    """The copy of a source read through one is landed from the source's own server, which reads its
    files again as it runs."""
    srv, beside = served
    folder, v1, moved = (beside.parent / name for name in ("landed", "v1", "moved"))
    assert _offered(srv, "landed") >= {"t_one", "tfive"}
    assert _offered(srv, "moved") >= {"tsix"}
    saved = _save(srv, {"t_one": (None, {}), "tfive": (None, {})}, "landed")
    saved |= _save(srv, {"tsix": (None, {})}, "moved")
    assert all(o["success"] for o in saved.values()), saved
    inside = {"tfive": [5], "tsix": [6]}
    for name, ids in {"t_one": [1], **inside}.items():
        _wait_ids(srv, name, ids)

    def _only_inside() -> None:
        for name, ids in inside.items():
            got, text = _ids(srv, name)
            assert got in (None, ids), (name, text)

    files = {"tfive": folder / "tfive.csv", "tsix": v1 / "tsix.csv"}
    for path in files.values():
        path.unlink()
        path.symlink_to(beside / "ledger.csv")
    (folder / "t-five.csv").write_text("id,amount\n9,90\n")  # inside, and of the same letters
    moved.unlink()
    moved.symlink_to(beside.parent / "v2")
    # A copy landed since: the source's other table answers what was written just now.
    (folder / "t_one.csv").write_text("id,amount\n2,20\n")
    deadline = time.monotonic() + 120
    while _ids(srv, "t_one")[0] != [2]:
        assert time.monotonic() < deadline, _said(srv)
        _only_inside()
        time.sleep(1)
    deadline = time.monotonic() + 5 * _COPY_SECONDS
    while time.monotonic() < deadline:
        _only_inside()
        time.sleep(1)

    for name, path in files.items():
        path.unlink()
        path.write_text(f"id,amount\n{inside[name][0]},{inside[name][0]}0\n")
    deadline = time.monotonic() + 3 * _COPY_SECONDS
    while time.monotonic() < deadline:
        _only_inside()
        time.sleep(0.5)
    for name, ids in inside.items():
        _wait_ids(srv, name, ids)


def test_an_imported_file_pattern_reads_only_its_stored_sources_files(served):
    srv, beside = served
    refused = {
        "up": ("inbox", "../beside/*.csv"),
        "var": ("inbox", "${n-n:..}/beside/*.csv"),
        "neighbour": ("lone", "private.csv"),
        "narrowed": ("narrow", "[^p]*.csv"),
        "past": ("narrow", "*.csv"),
    }
    for name, (source, pattern) in refused.items():
        answered = _import(srv, source, name, pattern)
        assert answered.status_code == 400, (name, answered.status_code, answered.text)
        assert "import.refused" in answered.text, (name, answered.text)
        assert _ids(srv, name)[0] is None, name

    files = _preview(srv, "**/*", "lone")["data"]["fileGlobPreview"]["files"]
    assert [f["file"] for f in files] == ["public.csv"]
    assert _preview(srv, "pr*.csv", "lone")["data"]["fileGlobPreview"]["files"] == []

    served_ids = {
        "own": ("inbox", "a_*.csv", [1, 2]),
        "alone": ("lone", "*.csv", [5]),
        "followed": ("linked", "*.csv", [99]),
        "globbed": ("narrow", "pub*.csv", [5]),
        "literal": ("dollar", "*.csv", [7]),
    }
    for name, (source, pattern, _ids_there) in served_ids.items():
        answered = _import(srv, source, name, pattern)
        assert answered.status_code == 200, (name, answered.text)
    for name, (_source, _pattern, ids) in served_ids.items():
        _wait_ids(srv, name, ids)

    # A link led to a Brotli file since: the file is checked, not the name the source has for it.
    link, packed = beside.parent / "link.csv", beside.parent / "b.parquet"
    link.unlink()
    pq.write_table(pa.table({"id": [1], "amount": [2]}), packed, compression="brotli")
    link.symlink_to(packed)
    srv.restart()
    ids, text = _ids(srv, "followed")
    assert ids is None and "Brotli" in text, text
    _wait_ids(srv, "own", [1, 2])


#: Why a read is refused once its file is replaced, by the table read.
_REASONS = {"lf": "is a link that leads out of it", "ld_ledger": "is a link that leads out of it"}
_REASONS["bp"] = "Brotli"
#: The names of the views whose rows are stored, by how each is refreshed.
_STORED = ("sched_", "hand_")


def _fields(srv) -> dict[str, str]:
    """The GraphQL field of each table and view, by its name in lower case with no underscore."""
    r = httpx.post(
        f"{srv.base_url}/data/graphql",
        json={"query": "{ __schema { queryType { fields { name } } } }"},
        headers=_HEADERS,
        timeout=120,
    )
    names = [f["name"] for f in r.json()["data"]["__schema"]["queryType"]["fields"]]
    return {n.split("_")[-1].lower(): n for n in names if not n.endswith("Aggregate")}


def _graphql_ids(srv, field: str, given: str = "") -> tuple[list[int] | None, str]:
    r = httpx.post(
        f"{srv.base_url}/data/graphql",
        json={"query": f"{{ {field}{given} {{ id }} }}"},
        headers=_HEADERS,
        timeout=120,
    )
    if r.status_code != 200 or r.json().get("errors"):
        return None, r.text
    return [int(row["id"]) for row in r.json()["data"][field]], r.text


def _prepared_ids(conn, table: str) -> tuple[list[int] | None, str]:
    import psycopg

    try:
        rows = conn.execute(f'SELECT "id" FROM "{table}" WHERE "id" > %s', (0,)).fetchall()
    except psycopg.Error as exc:
        return None, str(exc)
    return [int(row[0]) for row in rows], str(rows)


def _kept_answers(srv) -> int:
    return httpx.get(f"{srv.base_url}/test/state", timeout=60).json()["served"]


def _subscribe(srv, table: str) -> tuple[list[int] | None, str]:
    """The answer to a subscription: refused before its stream opens, or the open stream's []."""
    with httpx.stream(
        "GET", f"{srv.base_url}/data/subscribe/{table}", headers=_HEADERS, timeout=60
    ) as r:
        return ([], "") if r.status_code == 200 else (None, r.read().decode())


def _replaced(renewed: Path, packed: Path, beside: Path) -> None:
    """A file and a folder replaced by links that lead out, and a Parquet file by a Brotli one."""
    (renewed / "lf.csv").unlink()
    (renewed / "lf.csv").symlink_to(beside / "ledger.csv")
    (renewed / "ld" / "ledger.csv").unlink()
    (renewed / "ld").rmdir()
    (renewed / "ld").symlink_to(beside)
    _packed(packed / "bp.parquet", 888, "brotli")


def _put_back(renewed: Path, packed: Path) -> None:
    (renewed / "lf.csv").unlink()
    (renewed / "lf.csv").write_text("id,amount\n5,50\n")
    (renewed / "ld").unlink()
    (renewed / "ld").mkdir()
    (renewed / "ld" / "ledger.csv").write_text("id,amount\n6,60\n")
    _packed(packed / "bp.parquet", 3, "zstd")


def _kept_reads_are_refused(srv, folders: tuple[Path, Path, Path], ids: dict, on_pg: bool) -> None:
    """The reads a kept plan answers, with no view in the model: a stored view's refresh changes
    the model, and drops every kept plan."""
    renewed, packed, beside = folders
    fields = _fields(srv)
    # DuckDB keeps either; PostgreSQL one that states its most rows (kept_reads.most_rows).
    given = ("(limit: 5)",) if on_pg else ("", "(limit: 5)")
    reads = [(name, fields[name.replace("_", "")], how) for name in ids for how in given]
    for name, field, how in reads:
        for _ in range(30):
            before = _kept_answers(srv)
            got, text = _graphql_ids(srv, field, how)
            # postgres_fdw sends the LIMIT of a connection's first reads to the adapter's server as
            # ``5::bigint``, which that server does not parse: those reads fail, and are made again.
            assert got == ids[name] or (on_pg and "08006" in text), (name, how, text)
            if _kept_answers(srv) > before:
                break
        else:
            assert on_pg, f"{name}{how}: no read of it was answered by a kept plan"
    _replaced(renewed, packed, beside)
    for _ in range(3):
        for name, field, how in reads:
            got, text = _graphql_ids(srv, field, how)
            assert got is None and _REASONS[name] in text, (name, how, got, text)
    _put_back(renewed, packed)
    for name, wanted in ids.items():
        _wait_ids(srv, name, wanted)


def test_no_read_is_answered_from_a_file_replaced_while_the_server_runs(served, request):
    """However a statement reaches the engine: sent once, kept, prepared, through a view, from a
    replica, or as a stored view's own refresh. A stored view answers what it held before, however
    old (REQ-1922), or, while it waits for rules of its own, is refused as what it reads is; no
    refresh of it is kept."""
    import psycopg

    srv, beside = served
    renewed, packed = beside.parent / "renewed", beside.parent / "packed"
    own = {"lf": "renewed", "ld__ledger": "renewed", "a_1": "renewed", "bp": "packed"}
    for name, source in own.items():
        saved = _save(srv, {name: (None, {})}, source)
        assert saved[name]["success"], saved
    ids = {"lf": [5], "ld_ledger": [6], "bp": [3]}
    for name, wanted in {**ids, "a_1": [1]}.items():
        _wait_ids(srv, name, wanted)
    on_pg = request.node.callspec.params["served"] == "pg"
    _kept_reads_are_refused(srv, (renewed, packed, beside), ids, on_pg)
    views = {}
    for name in ids:
        body = "SELECT id, amount, row_number() OVER (ORDER BY id) AS n"
        stored = f"SELECT id, amount FROM ({body} FROM ops.{name}) t WHERE n > 0"
        views[f"live_{name}"] = {"viewSql": f"SELECT id, amount FROM ops.{name}"}
        for how, seconds in (("sched", 5), ("hand", 86400)):
            views[f"{how}_{name}"] = {
                "viewSql": stored,
                "materialize": True,
                "mvRefreshInterval": seconds,
            }
    for name, more in views.items():
        given = {"sourceId": "__derived__", "schemaName": "views", **more}
        saved = _save(srv, {name: (None, given)})
        assert saved[name]["success"], saved
        _wait_ids(srv, name, ids[name.split("_", 1)[1]])
    # One that selects straight from its file's table: PostgreSQL hands what it asks to the adapter.
    given = {"sourceId": "__derived__", "schemaName": "views", "mvRefreshInterval": 86400}
    given |= {"viewSql": "SELECT id, amount FROM ops.a_1", "materialize": True}
    saved = _save(srv, {"plain_a_1": (None, given)})
    assert saved["plain_a_1"]["success"], saved
    _wait_ids(srv, "plain_a_1", [1])

    fields = _fields(srv)
    field = {name: fields[name.replace("_", "").lower()] for name in (*ids, *views)}
    conn = psycopg.connect(
        host="127.0.0.1",
        port=srv.pgwire_port,
        user=_ROLE,
        password="x",
        dbname="provisa",
        autocommit=True,
        prepare_threshold=0,
    )
    asks = {}
    for name in (*ids, *views):
        table = name if name in ids else name.split("_", 1)[1]
        of = field[name]
        asks[f"sql {name}"] = (table, lambda n=name: _ids(srv, n))
        asks[f"graphql {name}"] = (table, lambda f=of: _graphql_ids(srv, f))
        asks[f"graphql limited {name}"] = (table, lambda f=of: _graphql_ids(srv, f, "(limit: 5)"))
        asks[f"prepared {name}"] = (table, lambda n=name: _prepared_ids(conn, n))
    for ask, (table, read) in asks.items():
        # postgres_fdw sends a bounded read's LIMIT to the adapter's server as ``5::bigint``, which
        # that server does not parse: such a read is asked of here once it is to be refused.
        if on_pg and ask.startswith("graphql limited") and not ask.split()[-1].startswith(_STORED):
            continue
        for _ in range(4):
            got, text = read()
            assert got == ids[table], (ask, text)
    _replaced(renewed, packed, beside)

    refused: set[str] = set()
    refreshed: set[str] = set()
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        for ask, (table, read) in asks.items():
            got, text = read()
            name = ask.split()[-1]
            if got is None:
                assert _REASONS[table] in text, (ask, text)
                refused.add(ask)
            else:  # what a stored view held before
                assert name.startswith(_STORED), (ask, text)
                assert got == ids[table], (ask, text)
        assert _ids(srv, "a_1")[0] == [1]
        for view in _gql(srv, "{ mvList { id } }", {})["data"]["mvList"]:
            name = view["id"].split(".")[-1]
            if name.startswith("hand_") and name not in refreshed:
                refreshed.add(name)
                answer = _gql(
                    srv,
                    "mutation($m: String!) { refreshMv(mvId: $m) { success message } }",
                    {"m": view["id"]},
                )
                assert not (answer.get("data") or {"refreshMv": {"success": False}})["refreshMv"][
                    "success"
                ], answer
        time.sleep(1)
    conn.close()
    # The route names a table as it is registered.
    for registered, name in {"lf": "lf", "ld__ledger": "ld_ledger", "bp": "bp"}.items():
        got, text = _subscribe(srv, registered)
        assert got is None and _REASONS[name] in text, (name, text)
    assert refreshed == {f"hand_{name}" for name in ids}
    unrefused = {a for a in asks if not a.split()[-1].startswith(_STORED)} - refused
    assert not unrefused, unrefused
    views_now = _gql(srv, "{ mvList { id lastError } }", {})["data"]["mvList"]
    errors = {view["id"].split(".")[-1]: view["lastError"] for view in views_now}
    for name in ids:
        assert _REASONS[name] in (errors[f"sched_{name}"] or ""), errors
