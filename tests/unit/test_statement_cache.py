# Copyright (c) 2026 Kenneth Stott
# Canary: 9f658dfb-03d6-4767-a367-4bcecc58a1db
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A control-plane engine keeps no compiled statement of one org's schema (REQ-2149).

A sandbox's clone, and each projection of an environment, names the org's schema in its
statements. The engine kept them, with the org's tables, after the org was deleted: some 170 for
each sandbox opened (run 51705050336)."""

# Requirements: REQ-2149

from __future__ import annotations

import gc
import weakref

import pytest
from sqlalchemy import delete, event, insert, literal, select, union_all, update

from provisa.core import env_copy, schema_org
from provisa.core.database import create_engine_from_url, sync_engine_from_url
from provisa.core.schema_org import domains

pytestmark = pytest.mark.unit

_SCHEMAS = ("org_a", "org_b")


@pytest.fixture(params=[create_engine_from_url, sync_engine_from_url])
def engine(request, tmp_path):
    made = request.param(f"sqlite:///{tmp_path / 'plane.db'}")

    @event.listens_for(made, "connect")
    def _attach(connection, _record):
        for schema in _SCHEMAS:
            connection.execute(f"ATTACH DATABASE '{tmp_path / schema}.db' AS {schema}")

    yield made
    made.dispose()


@pytest.fixture
def compiled(monkeypatch):
    """Each statement compiled, as it is."""
    from sqlalchemy.dialects.sqlite.base import SQLiteCompiler

    seen: list[str] = []
    real = SQLiteCompiler.__init__

    def counting(self, *args, **kwargs):
        real(self, *args, **kwargs)
        seen.append(str(self))

    monkeypatch.setattr(SQLiteCompiler, "__init__", counting)
    return seen


def _statements(src, dst) -> list:
    """What a copy of one schema's table onto another's, and a projection of it, run."""
    return [
        select(src),
        select(literal(1)).select_from(dst).limit(1),
        insert(dst).values(id="x", description=""),
        insert(dst).from_select(["id", "description"], select(src.c.id, src.c.description)),
        update(dst).where(dst.c.id == "x").values(description="y"),
        select(domains.c.id).where(domains.c.id.in_(select(src.c.id))),
        union_all(select(src.c.id), select(dst.c.id)),
        delete(dst),
    ]


def test_a_statement_of_one_schema_is_let_go_and_what_every_org_runs_is_kept(engine, compiled):
    src, dst = (env_copy._scoped(domains, schema) for schema in _SCHEMAS)
    with engine.connect() as conn:
        for table in (domains, src, dst):
            table.create(conn)
        for _ in range(2):
            compiled.clear()
            for statement in _statements(src, dst):
                conn.execute(statement)
            assert len(compiled) == len(_statements(src, dst)), compiled  # none was kept
        conn.execute(select(domains))
        compiled.clear()
        conn.execute(select(domains))
        assert compiled == []  # every org's is


def test_a_deleted_orgs_tables_are_let_go_with_it(engine):
    src, dst = (env_copy._scoped(domains, schema) for schema in _SCHEMAS)
    gone = [weakref.ref(src), weakref.ref(dst)]
    with engine.connect() as conn:
        for table in (domains, src, dst):
            table.create(conn)
        for statement in _statements(src, dst):
            conn.execute(statement)
    del src, dst, table, statement
    for org_id in ("a", "b"):
        env_copy._forget_scoped_metadata(org_id)
    gc.collect()
    assert [ref() for ref in gone] == [None, None]


def test_no_table_is_held_by_the_one_it_was_copied_from():
    """The copy's columns share the declared ones' defaults (``default``, ``onupdate``,
    ``server_default``), and a default names a column: one still naming the copy's held its table,
    and with it every table of that org's schema."""
    copies = [
        weakref.ref(env_copy._scoped(table, "org_leaves"))
        for table in schema_org.metadata.tables.values()
    ]
    env_copy._forget_scoped_metadata("leaves")
    gc.collect()
    assert [ref() for ref in copies if ref() is not None] == []
