# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0a7c43-1b9d-4f62-8d35-c7f1e2064b98
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1919, REQ-2141, REQ-2281: a demo starts again. Every start of a demo deployment applies its
configuration (app.py, is_demo: rebuild_from_config), and between two starts the boot records the
keys each source declares (startup_seed._resolve_pk_from_sources, REQ-2170). A key's ref follows
its table's Class, so a file grounding a column its source declares UNIQUE to a term of its own
was refused on a database where the column was a key already: v0.1.0-alpha.524 did not start on
one v0.1.0-alpha.521 had laid out.

Each shipped configuration is started as a deployment starts it, on a real control plane (embedded
PostgreSQL), with the keys its own data files declare: twice, and once on the database an earlier
release's file laid out (tests/fixtures/demo_releases).
"""

# Requirements: REQ-1919, REQ-2141, REQ-2170, REQ-2281

from __future__ import annotations

import re
from pathlib import Path

import pytest
import sqlglot
import sqlglot.expressions as exp
from sqlalchemy import select

from provisa.core import demo_secrets
from provisa.core.config_loader import (
    parse_config,
    parse_config_dict,
    read_config_with_includes,
    rebuild_from_config,
)
from provisa.core.schema_org import (
    entity_groundings,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    table_columns,
)
from provisa.core.secrets import resolve_secrets
from provisa.core.secrets_store import bound_to_values
from provisa.discovery import declared_keys as keys_module
from provisa.discovery.declared_keys import DeclaredKeys, UniqueKey
from provisa.executor.pool import SourcePool

# The launch state and the empty control plane test_demo_class_grounding loads a configuration into.
from tests.unit.test_demo_class_grounding import demo_environment, launched, plane  # noqa: F401

_REPO = Path(__file__).resolve().parents[2]
_INSTALL = "config/provisa-install.yaml"
#: Every shipped demo configuration.
_CONFIGS = [
    _INSTALL,
    *sorted(str(p.relative_to(_REPO)) for p in (_REPO / "demo" / "named").glob("*/config.yaml")),
]
#: The configurations of earlier releases, each at <release>/<its path in the repository>: the
#: previous release's of every demo whose file changed since, and those a refusal was found with.
_RELEASES = _REPO / "tests" / "fixtures" / "demo_releases"
_EARLIER = sorted(
    (p.relative_to(_RELEASES).parts[0], str(Path(*p.relative_to(_RELEASES).parts[1:])))
    for p in _RELEASES.rglob("*.yaml")
)
_INSTALLS = [release for release, path in _EARLIER if path == _INSTALL]

_COMMENT = re.compile(r"--.*")
_CREATE = re.compile(r"\bCREATE TABLE\b[^;]*;", re.I)


def _script_keys(folder: Path) -> dict[str, DeclaredKeys]:
    """The keys the demo's database scripts declare, by table name."""
    out: dict[str, DeclaredKeys] = {}
    for script in sorted((folder / "db").glob("*.sql")):
        for ddl in _CREATE.findall(_COMMENT.sub("", script.read_text())):
            table = sqlglot.parse_one(ddl, read="postgres")
            assert isinstance(table, exp.Create), ddl
            if not isinstance(table.this, exp.Schema):
                continue  # CREATE TABLE ... AS declares no key
            primary: list[str] = []
            unique: list[UniqueKey] = []
            for part in table.this.expressions:
                if isinstance(part, exp.ColumnDef):
                    kinds = [c.kind for c in part.constraints]
                    if any(isinstance(k, exp.PrimaryKeyColumnConstraint) for k in kinds):
                        primary.append(part.name)
                    if any(isinstance(k, exp.UniqueColumnConstraint) for k in kinds):
                        unique.append(UniqueKey(part.name, (part.name,)))
                    continue
                for key in part.find_all(exp.PrimaryKey):
                    primary += [c.name for c in key.expressions]
                for key in part.find_all(exp.UniqueColumnConstraint):
                    columns = tuple(c.name for c in key.this.expressions)
                    unique.append(UniqueKey("_".join(columns), columns))
            out[table.this.this.name] = DeclaredKeys(tuple(primary), tuple(unique))
    return out


@pytest.fixture
async def start(plane, monkeypatch):  # noqa: F811
    """One start of a demo: its configuration applied, then the boot's own pass recording the keys
    its sources declare -- a SQLite file's read from the file, a database's from its scripts."""
    from provisa.api import startup_seed
    from provisa.api.app import state
    from provisa.federation import replica_routing

    pool = SourcePool()
    read = keys_module.declared_keys
    scripts: dict[str, DeclaredKeys] = {}

    async def _declared(_pool, kind, source_id, schema, table):
        if kind == "sqlite":
            return await read(pool.now("a test"), kind, source_id, schema, table)
        return scripts.get(table)

    async def _none_kept(_state):
        return frozenset()

    monkeypatch.setattr(keys_module, "declared_keys", _declared)
    monkeypatch.setattr(replica_routing, "kept_sources", _none_kept)
    monkeypatch.setattr(type(state), "source_pools", property(lambda _s: pool))
    monkeypatch.setattr(state, "model_db", plane, raising=False)
    monkeypatch.setenv("PETSTORE_BASE_URL", "http://127.0.0.1:9/api/v3")  # unreachable: no spec
    monkeypatch.chdir(_REPO)

    async def _start(config, folder: Path) -> None:
        scripts.clear()
        scripts.update(_script_keys(folder))
        async with plane.acquire() as conn:
            with bound_to_values("default", demo_secrets.declared(folder)):
                await rebuild_from_config(config, conn)
        for source in config.sources:
            if source.type.value == "sqlite" and not pool.has(source.id):
                path = Path(resolve_secrets(source.path))
                assert path.exists(), path
                await pool.add(source.id, "sqlite", "", 0, str(path), "", "", made_at=0)
        await startup_seed._resolve_pk_from_sources()

    yield _start
    await pool.close_all()


def _config(path: str, monkeypatch, release: str | None = None):
    """The demo's configuration as it ships, or as ``release`` shipped it."""
    shipped = _REPO / path
    file = shipped if release is None else _RELEASES / release / path
    if path == _INSTALL:
        return parse_config(file)
    for name, value in demo_environment(shipped).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(shipped.parent))
    with bound_to_values("default", demo_secrets.declared(shipped.parent)):
        return parse_config_dict(read_config_with_includes(file))


async def _groundings() -> dict[tuple[str, str], tuple[str, str | None]]:
    """Each confirmed grounding's role and the term its column's ref is on, by the table's name."""
    from provisa.api.app import state

    assert state.model_db is not None  # the plane ``start`` started on
    async with state.model_db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(
                    registered_tables.c.table_name,
                    registered_tables.c.alias,
                    entity_groundings.c.column_name,
                    entity_groundings.c.role,
                    glossary_terms.c.name,
                )
                .join(registered_tables, registered_tables.c.id == entity_groundings.c.table_id)
                .outerjoin(
                    glossary_term_refs,
                    (glossary_term_refs.c.table_id == entity_groundings.c.table_id)
                    & (glossary_term_refs.c.column_name == entity_groundings.c.column_name),
                )
                .outerjoin(glossary_terms, glossary_terms.c.id == glossary_term_refs.c.term_id)
            )
        ).fetchall()
    return {(r.alias or r.table_name, r.column_name): (r.role, r.name) for r in rows}


async def _columns_of_terms(names: set[str]) -> set[tuple[str, str, str]]:
    """Each column whose ref is on one of the terms ``names``: (term, table, column)."""
    from provisa.api.app import state

    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(
                    glossary_terms.c.name,
                    registered_tables.c.table_name,
                    glossary_term_refs.c.column_name,
                )
                .join(glossary_term_refs, glossary_term_refs.c.term_id == glossary_terms.c.id)
                .join(registered_tables, registered_tables.c.id == glossary_term_refs.c.table_id)
            )
        ).fetchall()
    return {(r.name, r.table_name, r.column_name) for r in rows if r.name in names}


async def _unique_columns() -> set[tuple[str, str]]:
    """The columns marked an alternate key: (table, column)."""
    from provisa.api.app import state

    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(registered_tables.c.table_name, table_columns.c.column_name)
                .join(table_columns, table_columns.c.table_id == registered_tables.c.id)
                .where(table_columns.c.is_alternate_key)
            )
        ).fetchall()
    return {(r.table_name, r.column_name) for r in rows}


#: A UNIQUE column of each kind of source, which its demo's first start marks.
_UNIQUE = {
    _INSTALL: ("users", "email"),
    "demo/named/starthere/config.yaml": ("users", "email"),
    "demo/named/weblogs/config.yaml": ("customers", "email"),
    "demo/named/realcustomers/config.yaml": ("accounts", "customer_id"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _CONFIGS)
async def test_a_demo_starts_again_with_the_groundings_it_started_with(start, monkeypatch, path):
    config = _config(path, monkeypatch)
    folder = (_REPO / path).parent
    await start(config, folder)
    if path in _UNIQUE:
        assert _UNIQUE[path] in await _unique_columns()
    terms = {t.name.strip().lower() for t in config.glossary_terms}
    first = await _groundings(), await _columns_of_terms(terms)
    await start(config, folder)
    again = await _groundings(), await _columns_of_terms(terms)
    assert again[0] == first[0]
    assert sorted(again[1] ^ first[1]) == []


def _declared(config) -> dict[tuple[str, str], tuple[str, str]]:
    """Each source column the configuration's entities declare, with its role and its term."""
    return {
        (g.table, g.column): (g.role, (g.term or t.name).strip().lower())
        for t in config.glossary_terms
        if t.entity is not None
        for g in t.entity.groundings
        if g.role != "withdrawn"
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(("release", "path"), _EARLIER)
async def test_a_demo_starts_on_the_database_an_earlier_release_laid_out(
    start, monkeypatch, release, path
):
    """Each column its entities declare is on the term the file names, as on a new database."""
    folder = (_REPO / path).parent
    await start(_config(path, monkeypatch, release), folder)
    config = _config(path, monkeypatch)
    for _start in range(2):
        await start(config, folder)
        held = await _groundings()
        declared = _declared(config)
        assert {at: held.get(at) for at in declared} == declared


@pytest.mark.asyncio
@pytest.mark.parametrize("release", _INSTALLS)
async def test_an_earlier_releases_file_starts_twice(start, monkeypatch, release):
    for _start in range(2):
        await start(_config(_INSTALL, monkeypatch, release), _REPO / "config")


@pytest.mark.asyncio
async def test_each_releases_file_starts_on_the_database_of_the_one_before(start, monkeypatch):
    """One database upgraded release by release, as cloud's was. A file that grounded users.email
    to a term of its own finds it a key on the customer class since the first of them."""
    for release in _INSTALLS:
        for _start in range(2):
            await start(_config(_INSTALL, monkeypatch, release), _REPO / "config")
        assert (await _groundings()).get(("users", "email")) in (
            None,  # 521 grounds no email
            ("identifier", "customer"),
        )
