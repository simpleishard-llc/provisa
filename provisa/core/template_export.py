# Copyright (c) 2026 Kenneth Stott
# Canary: 9b213501-edb8-42dc-ab2f-367d654d11dc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A prepared demo template, exported whole and imported whole (REQ-2006).

The demo image carries each demo's template already prepared: a build job prepares every template
against a throwaway control plane (scripts/demo_image.py prepare) and exports each one here; the
tier imports each at its start with a file copy and a row insert -- no landing, profiling or
scanning (demo_templates.import_prepared_templates).

An export is one directory:

``template.json``
    the org, the readiness version it was prepared under (demo_templates.readiness_version), its
    schemas, and every table exported with its columns and row count.
``pre-data.sql`` / ``post-data.sql``
    the DDL of the org's schemas (pg_dump ``--section``): tables, sequences and functions before
    the rows, then indexes, constraints and triggers after them, so no foreign key or trigger
    acts while the rows are loaded. Every ``SET`` is transaction-local, so an import changes no
    pooled session.
``data/<schema>/<table>.copy``
    each table's rows, in COPY's text format, which round-trips every PostgreSQL type exactly.
``admin/<table>.copy``
    the org's rows of each platform-registry table that names it.
``folder.tar``
    the org's folder (its DuckDB store, code, model repository and files), less its node subtrees
    (``nodes/<node id>``, provisa.core.org_files.NODES): what one process on one node keeps, such
    as a connector server's run directory linked into that machine's bundle cache. The importing
    node makes its own when its runtime starts.

What an export does not carry: the org's vault and encryption key (:data:`NOT_CARRIED`), which are
sealed under the deployment's own key; the importer seeds the demo's declared secrets again
(provisa.core.demo_secrets.seed). Nor where the template's stores and files were: the caller writes
those addresses out of it first, and the importing node its own in (provisa.api.demo_addresses).
Sequences are set to where the export left them.
"""

# Requirements: REQ-2006

from __future__ import annotations

import json
import tarfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from provisa.core.db import _validate_org_id
from provisa.core.org_files import NODES
from provisa.core.statement_cache import addressed

if TYPE_CHECKING:
    from provisa.core.database import Database

MANIFEST = "template.json"
PRE_DATA = "pre-data.sql"
POST_DATA = "post-data.sql"
DATA = "data"
ADMIN = "admin"
FOLDER = "folder.tar"

#: Platform-registry tables an export never carries: sealed under the deployment's own key, which
#: another deployment does not hold. The importer seeds the demo's declared secrets again.
NOT_CARRIED = frozenset({"secrets_store", "org_encryption_keys"})


class TemplateExportError(Exception):
    """A template cannot be exported or imported as asked; the message names the org and why."""


@dataclass(frozen=True)
class TemplateExport:
    """What an export holds (its ``template.json``)."""

    org: str
    version: str
    schemas: list[str]
    #: ``{schema.table: {"columns": [...], "rows": n}}`` of the org's schemas.
    tables: dict[str, dict[str, Any]]
    #: ``{table: {"columns": [...], "rows": n}}`` of the platform registry.
    admin: dict[str, dict[str, Any]]
    #: ``{schema.sequence: last_value}``; None for a sequence never used.
    sequences: dict[str, int | None]

    @classmethod
    def read(cls, root: Path) -> TemplateExport:
        path = root / MANIFEST
        if not path.is_file():
            raise TemplateExportError(f"{root} holds no {MANIFEST}: no template was exported there")
        data = json.loads(path.read_text())
        return cls(
            org=data["org"],
            version=data["version"],
            schemas=list(data["schemas"]),
            tables=dict(data["tables"]),
            admin=dict(data["admin"]),
            sequences=dict(data["sequences"]),
        )

    def write(self, root: Path) -> None:
        (root / MANIFEST).write_text(
            json.dumps(
                {
                    "org": self.org,
                    "version": self.version,
                    "schemas": self.schemas,
                    "tables": self.tables,
                    "admin": self.admin,
                    "sequences": self.sequences,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )


def _org_column(table: Any) -> str | None:
    """The column of platform-registry ``table`` that names an org: ``orgs.id`` itself, else the
    column whose foreign key is ``orgs.id``; None for a table that names no org."""
    if table.name == "orgs":
        return "id"
    for column in table.columns:
        if any(fk.target_fullname == "orgs.id" for fk in column.foreign_keys):
            return column.name
    return None


def admin_tables() -> list[tuple[Any, str]]:
    """Each platform-registry table an export carries, with the column naming the org, in the
    order their foreign keys need (``orgs`` first)."""
    from provisa.core.schema_admin import metadata

    out = []
    for table in metadata.sorted_tables:
        column = _org_column(table)
        if column is not None and table.name not in NOT_CARRIED:
            out.append((table, column))
    return out


def _libpq_url(db: Database) -> str:
    return db.engine.url.set(drivername="postgresql").render_as_string(hide_password=False)


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def local_sql(dump: str) -> str:
    """pg_dump's plain output made safe to run in one transaction on a pooled connection: each
    ``SET`` made ``SET LOCAL`` and its search path reset made transaction-local, and psql's
    meta-commands (``\\restrict``, ``\\connect``) dropped, which only psql reads."""
    lines = []
    for line in dump.splitlines():
        if line.startswith("\\"):
            continue
        if line.startswith("SET "):
            line = "SET LOCAL " + line[len("SET ") :]
        line = line.replace(
            "pg_catalog.set_config('search_path', '', false)",
            "pg_catalog.set_config('search_path', '', true)",
        )
        lines.append(line)
    return "\n".join(lines) + "\n"


def _pg_dump(url: str, schemas: list[str], section: str) -> str:
    import subprocess

    from pixeltable_pgserver.utils import POSTGRES_BIN_PATH  # the bundled binaries, no PATH lookup

    done = subprocess.run(
        [
            str(POSTGRES_BIN_PATH / "pg_dump"),
            url,
            f"--section={section}",
            "--no-owner",
            "--no-privileges",
            *(f"--schema={schema}" for schema in schemas),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise TemplateExportError(f"pg_dump of {', '.join(schemas)}: {done.stderr.strip()}")
    return local_sql(done.stdout)


def _in_transaction(sc: Any) -> None:
    """Begin ``sc``'s transaction when nothing has yet: COPY runs on the driver's cursor, which
    SQLAlchemy does not see, and the enclosing transaction's commit would otherwise commit
    nothing and leave the driver's transaction open."""
    if not sc.in_transaction():
        sc.begin()


def _copy_out(sc: Any, sql: str, path: Path) -> None:
    _in_transaction(sc)
    cur = sc.connection.dbapi_connection.cursor()
    try:
        with cur.copy(sql) as copy, path.open("wb") as out:
            for chunk in copy:
                out.write(chunk)
    finally:
        cur.close()


def _copy_in(sc: Any, sql: str, path: Path) -> None:
    _in_transaction(sc)
    cur = sc.connection.dbapi_connection.cursor()
    try:
        with cur.copy(sql) as copy, path.open("rb") as rows:
            while chunk := rows.read(1 << 20):
                copy.write(chunk)
    finally:
        cur.close()


async def _rows(conn: Any, sql: str, **params: Any) -> list[Any]:
    """``sql``'s rows, its ``:names`` parameter (when given) a list expanded into ``IN``."""
    from sqlalchemy import bindparam, text

    binds = [
        bindparam(key, value, expanding=True) if key == "names" else bindparam(key, value)
        for key, value in params.items()
    ]
    return list((await conn.execute_core(text(sql).bindparams(*binds))).fetchall())


def _count(path: Path) -> int:
    with path.open("rb") as rows:
        return sum(1 for _ in rows)


async def org_schemas(platform: Database, tenant: Database, org_id: str) -> list[str]:
    """Every PostgreSQL schema of ``org_id``: each store schema of each of its environments
    that exists."""
    from provisa.core.env_store import list_envs
    from provisa.core.environments import env_schemas

    wanted = [
        schema
        for env in await list_envs(platform, org_id)
        for schema in env_schemas(org_id, env["name"])
    ]
    async with tenant.acquire() as conn:
        found = {
            row[0]
            for row in await _rows(
                conn, "SELECT nspname FROM pg_namespace WHERE nspname IN :names", names=wanted
            )
        }
    return [schema for schema in wanted if schema in found]


async def views_unsettled(
    platform: Database, tenant: Database, org_id: str
) -> tuple[list[str], list[str]]:
    """The materialized views of ``org_id``, in any of its environments, whose build record
    (``mv_build_state``) says their last refresh failed, each with its error, and those a refresh
    holds now: what a template is not exported with. Every sandbox opened from it is copied from
    those records and rows."""
    from sqlalchemy import select

    from provisa.core.schema_org import mv_build_state

    failed: list[str] = []
    under_way: list[str] = []
    schemas = await org_schemas(platform, tenant, org_id)
    if not schemas:
        return failed, under_way
    async with tenant.acquire() as conn:
        recording = [
            row[0]
            for row in await _rows(
                conn,
                "SELECT n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname IN :names AND c.relkind = 'r' AND c.relname = :record "
                "ORDER BY n.nspname",
                names=schemas,
                record=mv_build_state.name,
            )
        ]
        now = datetime.now(UTC)
        for schema in recording:
            held = addressed(mv_build_state, schema)
            for r in (
                await conn.execute_core(
                    select(held.c.mv_id, held.c.status, held.c.last_error, held.c.lease_until)
                    .where((held.c.last_error.is_not(None)) | (held.c.status == "refreshing"))
                    .order_by(held.c.mv_id)
                )
            ).fetchall():
                if r.status != "refreshing":
                    failed.append(f"{r.mv_id} ({schema}): {r.last_error}")
                elif r.lease_until is not None and r.lease_until > now:
                    under_way.append(f"{r.mv_id} ({schema}): being refreshed")
                else:
                    failed.append(f"{r.mv_id} ({schema}): its refresh ended unfinished")
    return failed, under_way


async def export_template(
    platform: Database, tenant: Database, org_id: str, folder: Path, out: Path
) -> TemplateExport:
    """Export prepared template ``org_id`` -- its control-plane rows and its folder ``folder`` --
    into ``out``, a new directory. Refused by name when the org is not ready, was never recorded
    ready, holds a view whose last refresh failed or has not ended (:func:`views_unsettled`), or
    ``out`` exists. Run with the org's runtime stopped: its DuckDB store is copied as a
    file."""
    from provisa.core.schema_admin import demo_template_readiness, orgs
    from sqlalchemy import select

    _validate_org_id(org_id)
    if out.exists():
        raise TemplateExportError(
            f"{out} exists; template {org_id} is exported into a new directory"
        )
    async with platform.acquire() as conn:
        state = (
            await conn.execute_core(select(orgs.c.provisioning_state).where(orgs.c.id == org_id))
        ).scalar_one_or_none()
        version = (
            await conn.execute_core(
                select(demo_template_readiness.c.version).where(
                    demo_template_readiness.c.template_org == org_id
                )
            )
        ).scalar_one_or_none()
    if state != "ready":
        raise TemplateExportError(f"template {org_id} is not ready ({state or 'no org'})")
    if version is None:
        raise TemplateExportError(f"template {org_id} was never recorded ready")
    if not folder.is_dir():
        raise TemplateExportError(f"template {org_id} has no folder at {folder}")
    failed, under_way = await views_unsettled(platform, tenant, org_id)
    if failed or under_way:
        raise TemplateExportError(
            f"template {org_id} holds views not refreshed: {'; '.join([*failed, *under_way])}"
        )
    schemas = await org_schemas(platform, tenant, org_id)
    out.mkdir(parents=True)
    (out / DATA).mkdir()
    (out / ADMIN).mkdir()
    url = _libpq_url(tenant)
    (out / PRE_DATA).write_text(_pg_dump(url, schemas, "pre-data"))
    (out / POST_DATA).write_text(_pg_dump(url, schemas, "post-data"))

    tables: dict[str, dict[str, Any]] = {}
    sequences: dict[str, int | None] = {}
    async with tenant.acquire() as conn, conn.transaction():
        listed = await _rows(
            conn,
            "SELECT n.nspname, c.relname, c.oid FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname IN :names AND c.relkind = 'r' ORDER BY n.nspname, c.relname",
            names=schemas,
        )
        for schema, name, oid in listed:
            columns = [
                row[0]
                for row in await _rows(
                    conn,
                    "SELECT attname FROM pg_attribute WHERE attrelid = :oid AND attnum > 0 "
                    "AND NOT attisdropped AND attgenerated = '' ORDER BY attnum",
                    oid=oid,
                )
            ]
            (out / DATA / schema).mkdir(exist_ok=True)
            path = out / DATA / schema / f"{name}.copy"
            cols = ", ".join(_ident(c) for c in columns)
            sql = f"COPY {_ident(schema)}.{_ident(name)} ({cols}) TO STDOUT"
            await conn.run_sync(lambda sc, sql=sql, path=path: _copy_out(sc, sql, path))
            tables[f"{schema}.{name}"] = {"columns": columns, "rows": _count(path)}
        for schema, name, last in await _rows(
            conn,
            "SELECT schemaname, sequencename, last_value FROM pg_sequences "
            "WHERE schemaname IN :names ORDER BY schemaname, sequencename",
            names=schemas,
        ):
            sequences[f"{schema}.{name}"] = None if last is None else int(last)

    admin: dict[str, dict[str, Any]] = {}
    async with platform.acquire() as conn, conn.transaction():
        for table, column in admin_tables():
            columns = [c.name for c in table.columns if c.computed is None]
            cols = ", ".join(_ident(c) for c in columns)
            path = out / ADMIN / f"{table.name}.copy"
            # The org id is validated (letters, digits, underscore): a literal is safe here, and
            # COPY takes no parameters.
            sql = (
                f"COPY (SELECT {cols} FROM {_ident(table.name)} "
                f"WHERE {_ident(column)} = '{org_id}') TO STDOUT"
            )
            await conn.run_sync(lambda sc, sql=sql, path=path: _copy_out(sc, sql, path))
            rows = _count(path)
            if rows:
                admin[table.name] = {"columns": columns, "rows": rows}
            else:
                path.unlink()

    pack_folder(folder, out / FOLDER)
    export = TemplateExport(org_id, version, schemas, tables, admin, sequences)
    export.write(out)
    return export


async def import_template(
    platform: Database,
    tenant: Database,
    org_id: str,
    src: Path,
    folder: Path,
    *,
    version: str,
) -> TemplateExport:
    """Import the template exported into ``src`` as org ``org_id``: its schemas laid out and
    filled, its platform-registry rows inserted, its folder unpacked into ``folder``. Refused by
    name when the export is another org's, was prepared under another readiness version than
    ``version`` (another demo version, release or DDL shape), or when the org or its folder is
    already here: the caller retires the old template first. The schemas are written in one
    transaction, then the registry rows in another, so an org that is listed has its schemas."""
    from provisa.core.db import create_org_role
    from provisa.core.env_store import list_envs
    from provisa.core.schema_admin import orgs
    from sqlalchemy import select

    _validate_org_id(org_id)
    export = TemplateExport.read(src)
    if export.org != org_id:
        raise TemplateExportError(f"{src} holds template {export.org}, not {org_id}")
    if export.version != version:
        raise TemplateExportError(
            f"template {org_id} in {src} was prepared for {export.version}, not {version}"
        )
    async with platform.acquire() as conn:
        held = (
            await conn.execute_core(select(orgs.c.id).where(orgs.c.id == org_id))
        ).scalar_one_or_none()
    if held is not None:
        raise TemplateExportError(f"template {org_id} is here already; it is retired first")
    if folder.exists():
        raise TemplateExportError(
            f"template {org_id}'s folder {folder} exists; it is retired first"
        )

    async with tenant.acquire() as conn, conn.transaction():
        await conn.execute((src / PRE_DATA).read_text())
        for qualified, spec in export.tables.items():
            schema, _, name = qualified.partition(".")
            cols = ", ".join(_ident(c) for c in spec["columns"])
            path = src / DATA / schema / f"{name}.copy"
            sql = f"COPY {_ident(schema)}.{_ident(name)} ({cols}) FROM STDIN"
            await conn.run_sync(lambda sc, sql=sql, path=path: _copy_in(sc, sql, path))
        for qualified, last in export.sequences.items():
            if last is not None:
                schema, _, name = qualified.partition(".")
                await _rows(
                    conn,
                    "SELECT setval(CAST(:seq AS regclass), :last, true)",
                    seq=f"{_ident(schema)}.{_ident(name)}",
                    last=last,
                )
        await conn.execute((src / POST_DATA).read_text())

    # Its registry rows in one transaction, in the order their foreign keys need (orgs first):
    # the org is listed only once every row naming it is in.
    async with platform.acquire() as conn, conn.transaction():
        for table, _column in admin_tables():
            spec = export.admin.get(table.name)
            if spec is None:
                continue
            cols = ", ".join(_ident(c) for c in spec["columns"])
            path = src / ADMIN / f"{table.name}.copy"
            sql = f"COPY {_ident(table.name)} ({cols}) FROM STDIN"
            await conn.run_sync(lambda sc, sql=sql, path=path: _copy_in(sc, sql, path))

    # Its one role, granted each of its environments' schemas, as provisioning grants them.
    async with tenant.acquire() as conn:
        for env in await list_envs(platform, org_id):
            await create_org_role(conn, org_id, env=env["name"])

    unpack_folder(src / FOLDER, folder, org_id=org_id)
    return export


def _node_local(name: str) -> bool:
    """Whether tar member ``name`` (``./``-relative) is a node subtree or under one."""
    parts = Path(name).parts
    if parts and parts[0] == ".":
        parts = parts[1:]
    return bool(parts) and parts[0] == NODES


def pack_folder(folder: Path, archive: Path) -> None:
    """Write org folder ``folder`` to tar ``archive``, less its node subtrees (:data:`NODES`):
    each is one node's process state, linked into that machine's bundle cache by absolute path."""

    def _carried(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
        # None leaves the member, and so a directory's whole subtree, out of the archive.
        return None if _node_local(member.name) else member

    with tarfile.open(archive, "w") as tar:
        tar.add(folder, arcname=".", filter=_carried)


def unpack_folder(archive: Path, folder: Path, *, org_id: str) -> None:
    """Unpack tar ``archive`` into new org folder ``folder``. Refused by name when it holds
    anything but files, directories and links, or a node subtree (:data:`NODES`)."""
    folder.mkdir(mode=0o700, parents=True)
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
        for member in members:
            if not (member.isfile() or member.isdir() or member.issym()):
                raise TemplateExportError(
                    f"template {org_id}'s folder in {archive} holds {member.name!r}, not a file"
                )
            if _node_local(member.name):
                raise TemplateExportError(
                    f"template {org_id}'s folder in {archive} holds {member.name!r}, one node's "
                    "own state, which an export never carries"
                )
        # The data filter refuses a member, or a link, that leaves the folder.
        tar.extractall(folder, members=members, filter="data")
