# Copyright (c) 2026 Kenneth Stott
# Canary: 5e8a3c17-2b94-4d6f-8c01-9a7d4e6b2f35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1923 (amended 2026-12-12, SUBJECT AND BODY ARE NATURAL LANGUAGE BY DEFAULT), REQ-2282,
REQ-427: registering the canonical messages table of a Microsoft 365 or Google Workspace source
tags its subject and body text ``natural_language``, so a message is found by meaning with no
further step.

Both connectors run against their test doubles (a stand-in Microsoft Graph, a stand-in Gmail). The
control plane is a real one, and so are the registration, the embedding store (an embedded DuckDB
file), the refresh and ``search_text``. Stood in for: the embedding model (a fixed vector per
text), the schema build, and each role's governance context.
"""

# Requirements: REQ-1923, REQ-2282, REQ-427

from __future__ import annotations

import asyncio
import types
from datetime import datetime
from typing import Any

import pytest
import sqlglot
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import schema_mutation, schema_mutation_ops
from provisa.api.admin.types import ColumnInput, TableInput
from provisa.core import canonical_mail as cm
from provisa.core.models import Column, Table, TagAssignment
from provisa.core.registration_tags import SOURCE, TagNotSupplied, offered
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import domains, roles, sources, tag_assignments
from tests.helpers import RendersTrees
from tests.unit.gate_identity import serve_every_column

MAIL_TYPES = ["microsoft_365", "google_workspace"]
PROSE = "natural_language"
TAGGED = {("subject", PROSE): SOURCE, ("body_text", PROSE): SOURCE}

LATE = ("Where is my parcel", "The courier never came and the customer is upset")
INVOICE = ("Invoice 42", "Please settle the attached bill by Friday")
MEANING = {
    LATE[0]: [0.9, 0.1],
    LATE[1]: [1.0, 0.0],
    INVOICE[0]: [0.0, 1.0],
    INVOICE[1]: [0.1, 0.9],
}
# Shares no word with the message it means.
QUESTION = "delayed shipments"
QUESTION_VECTOR = [1.0, 0.0]


# ------------------------------------------------------------------------- the mailboxes


async def _outlook_rows(monkeypatch) -> list[dict]:
    from provisa.microsoft365 import SOURCE_TYPE, loader
    from tests.unit.test_microsoft365_mail import ACCOUNT, ROOT, FakeGraph, _html, _message

    messages = [
        _message(n, subject=subject, body={"contentType": "text", "content": body})
        for n, (subject, body) in enumerate((LATE, INVOICE), start=1)
    ]
    graph = FakeGraph({f"{ROOT}/messages": [messages], **_html(1, 2)})
    monkeypatch.setattr(loader, "http_send", lambda _client: graph.send)

    async def connect(_source):
        return loader.Reading((ACCOUNT,), lambda: "access-token")

    source = types.SimpleNamespace(id="mail", type=SOURCE_TYPE, mapping={})
    table = types.SimpleNamespace(table_name="messages")
    return await loader.make_microsoft365_loader(connect)(source, table)


async def _gmail_rows(_monkeypatch) -> list[dict]:
    from tests.unit.test_google_workspace_loader import T0, FakeGmail, _b64, _mail, _rows

    mailbox = {}
    for n, (subject, body) in enumerate((LATE, INVOICE), start=1):
        message = _mail(f"m{n}", f"t{n}", T0 + n, subject)
        message["payload"]["parts"][0]["body"] = {"size": len(body), "data": _b64(body)}
        mailbox[f"m{n}"] = message
    return await _rows("messages", FakeGmail(mailbox))


ROWS = {"microsoft_365": _outlook_rows, "google_workspace": _gmail_rows}


# ------------------------------------------------------------------------- the server


class Engine(RendersTrees):
    """The federation runtime the store and the text readers address, over one DuckDB file."""

    dialect = "duckdb"

    def __init__(self, path: str) -> None:
        from provisa.federation.materialize_broker import get_broker

        self.name = "duckdb"
        self.scan_connectors: dict = {}
        self.engine = types.SimpleNamespace(dialect="duckdb", connectors={})
        self.broker = get_broker(path)

    def mv_store_broker(self) -> Any:
        return self.broker

    async def reconcile_landed_tables(self, *_a, **_k) -> None:
        return None

    def replica_address(self, *, source_id: str, schema_name: str, table_name: str) -> Any:
        return types.SimpleNamespace(schema=schema_name, table=table_name)

    def engine_physical(self, tree: Any) -> Any:
        from provisa.transpiler.transpile import lowered_statement

        return lowered_statement(tree, "duckdb", generated=False).tree

    async def read_table(self, identity: Any) -> Any:
        return sqlglot.exp.table_(
            identity.table_name, db=identity.schema_name, catalog="mat_store", quoted=True
        )

    async def execute_engine(self, statement: Any, *, authorization: Any = None) -> Any:
        rows = await asyncio.to_thread(self.broker.execute, self.ran(statement))
        return types.SimpleNamespace(rows=[tuple(r) for r in rows])


async def _nothing(*_a, **_k):
    return None


@pytest.fixture(params=MAIL_TYPES)
async def org(request, monkeypatch, control_plane, tmp_path):
    """An org holding one mail source of each type, its admin mutations bound to it."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(sources).values(id="mail", type=request.param, cache_ttl=300)
        )
        await conn.execute_core(insert(domains).values(id="support"))
        await conn.execute_core(
            insert(roles).values(
                id="agent",
                description="Reads the mail.",
                capabilities=[],
                domain_access=["support"],
            )
        )

    async def _pool():
        return db

    engine = Engine(str(tmp_path / "store.duckdb"))
    config = types.SimpleNamespace(graphql_remote=types.SimpleNamespace(max_rows=1000))
    for name, value in {
        "tenant_db": db,
        "model_db": db,
        "source_types": {"mail": request.param},
        "federation_engine": engine,
        "config": config,
    }.items():
        monkeypatch.setattr(appmod.state, name, value, raising=False)
    for module in (schema_mutation, schema_mutation_ops):
        monkeypatch.setattr(module, "_get_pool", _pool)
        monkeypatch.setattr(module, "_rebuild_schemas", _nothing)
    monkeypatch.setattr(schema_mutation_ops, "reprovision_source_after_registration", _nothing)
    monkeypatch.setattr("provisa.dq.scan.reschedule_org_checkers", _nothing)
    monkeypatch.setattr("provisa.core.deployment_settings.auto_track_fk", lambda: False)
    monkeypatch.setattr(schema_mutation_ops, "_apply_mv_relationship_gate", _nothing)
    serve_every_column(monkeypatch)
    # Registering mail starts embedding it on a background worker (REQ-2282): the test runs that
    # refresh itself, once its model is set, so no second one holds a column meanwhile.
    started: list[int] = []
    monkeypatch.setattr(
        "provisa.vector.text_runtime.start", lambda _state, table: started.append(table)
    )
    return types.SimpleNamespace(db=db, type=request.param, engine=engine, started=started)


def _info() -> Any:
    request = types.SimpleNamespace(
        state=types.SimpleNamespace(identity=None, active_org_id="a", role="agent")
    )
    return types.SimpleNamespace(context={"request": request})


def _input(
    table: str = "messages", kept: dict[str, list[str]] | None = None, key: str | None = None
) -> TableInput:
    """``table`` as an admin registers it, marking ``key`` as its primary key when given."""
    return TableInput(
        source_id="mail",
        domain_id="support",
        schema_name="default",
        table_name=table,
        columns=[
            ColumnInput(
                name=name,
                data_type=ir_type,
                visible_to=["agent"],
                supplied_tags=(kept or {}).get(name),
                is_primary_key=name == key,
            )
            for name, ir_type in cm.landing_columns(table)
        ],
    )


def _model(table: str = "messages", *, only: tuple[str, ...] | None = None) -> Table:
    return Table(
        source_id="mail",
        domain_id="support",
        schema_name="default",
        table_name=table,
        columns=[
            Column(name=name, data_type=ir_type, visible_to=[])
            for name, ir_type in cm.landing_columns(table)
            if only is None or name in only
        ],
    )


async def _register(**kw) -> Any:
    return await schema_mutation_ops.register_table(_info(), _input(**kw))


async def _prose(db) -> dict[tuple[str, str], str]:
    """Each column tagged natural_language -> the tag's origin."""
    async with db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(
                    tag_assignments.c.column_name,
                    tag_assignments.c.base_tag_id,
                    tag_assignments.c.tag_origin,
                ).where(tag_assignments.c.base_tag_id == PROSE)
            )
        ).fetchall()
    return {(r.column_name, r.base_tag_id): r.tag_origin for r in rows}


async def _companions() -> list[str]:
    from provisa.vector.text_embedding import declared
    from provisa.vector.text_runtime import companion_store

    return sorted(c.column_name for c in await declared(companion_store(appmod.state)))


async def _untag(db, column: str) -> None:
    async with db.acquire() as conn:
        table_id = await tag_repo.resolve_table_id(conn, "mail", "default", "messages")
        key = TagAssignment(
            tag_id=PROSE, object_type="column", table_id=table_id, column_name=column
        ).object_key()
        assert await tag_repo.unassign(conn, PROSE, key, "column")


# ------------------------------------------------------------------------- the tags


async def test_registering_messages_tags_its_subject_and_body_text_and_not_its_html(org):
    result = await _register()
    assert result.success, result.message
    assert await _prose(org.db) == TAGGED
    assert await _companions() == ["body_text", "subject"]


async def test_the_columns_offered_before_saving_show_the_tags(org):
    from provisa.api.admin.schema_query import resolve_available_columns_metadata

    columns = await resolve_available_columns_metadata("mail", "default", "messages")
    assert {c.name: c.supplied_tags for c in columns if c.supplied_tags} == {
        "subject": [PROSE],
        "body_text": [PROSE],
    }
    assert "body_html" in {c.name for c in columns}


async def test_a_tag_removed_before_saving_is_not_applied(org):
    result = await _register(kept={"subject": [], "body_text": [PROSE]})
    assert result.success, result.message
    assert await _prose(org.db) == {("body_text", PROSE): SOURCE}
    assert await _companions() == ["body_text"]
    # Saved again as a sync does, the column's removal stands.
    async with org.db.acquire() as conn:
        await table_repo.upsert(conn, _model())
    assert await _prose(org.db) == {("body_text", PROSE): SOURCE}


async def test_a_tag_the_source_does_not_supply_is_refused_and_nothing_is_registered(org):
    result = await _register(kept={"body_html": [PROSE]})
    assert (result.success, result.code) == (False, TagNotSupplied.code)
    assert result.params == {"source": "mail", "column": "body_html", "tag": PROSE}
    async with org.db.acquire() as conn:
        assert await tag_repo.resolve_table_id(conn, "mail", "default", "messages") is None


async def test_an_update_takes_no_supplied_tags(org):
    assert (await _register()).success
    mutation: Any = schema_mutation.Mutation()
    result = await mutation.update_table(_info(), _input(kept={"subject": []}))
    assert (result.success, result.code) == (False, "schema.supplied_tags_at_registration")
    assert await _prose(org.db) == TAGGED


async def test_the_other_mail_tables_take_no_tag(org):
    for table in cm.KEYS:
        if table != "messages":
            assert offered(org.type, _model(table)).columns == {}, table
            result = await _register(table=table)
            assert result.success, result.message
    assert await _prose(org.db) == {}


async def test_only_the_columns_registered_are_tagged(org):
    async with org.db.acquire() as conn:
        await table_repo.upsert(conn, _model(only=("id", "subject")))
    assert await _prose(org.db) == {("subject", PROSE): SOURCE}


def _config(source_type: str, key: str | None = None) -> dict:
    """A configuration of the mail source and its messages table, which states ``key`` as its
    primary key or, with none given, states no key."""
    return {
        "sources": [{"id": "mail", "type": source_type, "mapping": _MAPPING[source_type]}],
        "domains": [{"id": "support"}],
        "roles": [
            {
                "id": "agent",
                "description": "Reads the mail.",
                "capabilities": [],
                "domain_access": ["support"],
            }
        ],
        "tables": [
            {
                "source_id": "mail",
                "domain_id": "support",
                "schema": "default",
                "table": "messages",
                "cache_ttl": 300,
                "columns": [
                    {
                        "name": name,
                        "data_type": ir_type,
                        "visible_to": ["agent"],
                        **({"is_primary_key": True} if name == key else {}),
                    }
                    for name, ir_type in cm.landing_columns("messages")
                ],
            }
        ],
    }


async def _apply(db, config: dict) -> None:
    from provisa.core.config_loader import apply_config, parse_config_dict

    async with db.acquire() as conn:
        await apply_config(parse_config_dict(config), conn)


async def test_a_configuration_tags_them_once_and_a_reapply_never_returns_a_removed_one(org):
    config = _config(org.type)
    await _apply(org.db, config)
    assert await _prose(org.db) == TAGGED
    await _untag(org.db, "subject")
    await _apply(org.db, config)
    assert await _prose(org.db) == {("body_text", PROSE): SOURCE}


async def _key(db) -> list[str]:
    """The registered messages table's primary key columns."""
    async with db.acquire() as conn:
        row = await table_repo.get_by_name(conn, "mail", "default", "messages")
    assert row is not None
    return sorted(c["column_name"] for c in row["columns"] if c["is_primary_key"])


async def test_a_configuration_that_states_no_key_registers_the_canonical_one(org):
    await _apply(org.db, _config(org.type))
    assert await _key(org.db) == ["account", "id", "provider"]


async def test_an_admin_who_marks_no_key_registers_the_canonical_one(org):
    result = await _register()
    assert result.success, result.message
    assert await _key(org.db) == ["account", "id", "provider"]


async def test_a_key_the_registration_states_stays_the_only_one(org):
    result = await _register(key="internet_message_id")
    assert result.success, result.message
    assert await _key(org.db) == ["internet_message_id"]


async def test_a_key_the_configuration_states_stays_the_only_one(org):
    for _ in range(2):  # applied, and applied again over the registered table
        await _apply(org.db, _config(org.type, key="internet_message_id"))
        assert await _key(org.db) == ["internet_message_id"]


async def _exported(db) -> dict:
    """What the store's configuration export states of the model."""
    from provisa.core.store_config import store_model, with_store_model

    async with db.acquire() as conn:
        return with_store_model({}, await store_model(conn))


def _stated_removed(exported: dict) -> dict[str, list[str]]:
    [table] = exported["tables"]
    return {
        c["name"]: c["removed_source_tags"] for c in table["columns"] if "removed_source_tags" in c
    }


@pytest.mark.parametrize("removed", ["before saving", "after registration"])
async def test_an_export_states_a_removed_tag_and_an_import_into_a_new_org_leaves_it_off(
    org, removed, embedded_postgres, control_plane_template
):
    from tests.pg_control_plane import clone

    if removed == "before saving":
        assert (await _register(kept={"subject": []})).success
    else:
        assert (await _register()).success
        assert _stated_removed(await _exported(org.db)) == {}
        await _untag(org.db, "subject")
    exported = await _exported(org.db)
    assert _stated_removed(exported) == {"subject": [PROSE]}

    exported["sources"] = _config(org.type)["sources"]  # the fixture's row states no mailbox
    plane = clone(embedded_postgres, control_plane_template)
    try:
        await _apply(plane.org(), exported)
        assert await _prose(plane.org()) == {("body_text", PROSE): SOURCE}
        # The new org's own export says it again.
        assert _stated_removed(await _exported(plane.org())) == {"subject": [PROSE]}
    finally:
        plane.close()


async def test_a_removed_tag_a_person_put_back_is_not_stated_as_removed(org):
    assert (await _register()).success
    await _untag(org.db, "subject")
    async with org.db.acquire() as conn:
        table_id = await tag_repo.resolve_table_id(conn, "mail", "default", "messages")
        await tag_repo.assign(
            conn,
            TagAssignment(
                tag_id=PROSE, object_type="column", table_id=table_id, column_name="subject"
            ),
        )
    assert _stated_removed(await _exported(org.db)) == {}


_MAPPING = {
    "microsoft_365": {"mailboxes": {"list": ["megan@contoso.com"]}, "resources": ["mail"]},
    "google_workspace": {
        "mailboxes": {"list": ["ada@example.test"]},
        "resources": ["mail"],
        "mail_content": "full",
    },
}


# ------------------------------------------------------------------------- search by meaning


def _governed(monkeypatch, org, table_id: int) -> None:
    """``agent`` reads the messages table whole; ``visitor`` reads it without its subject and
    body."""
    meta = types.SimpleNamespace(
        table_id=table_id, domain_id="support", display_name="messages", field_name="messages"
    )
    names = [name for name, _ in cm.landing_columns("messages")]
    context = types.SimpleNamespace(
        tables={1: meta}, physical_to_sql={(table_id, name): name for name in names}
    )
    served = {
        "agent": None,
        "visitor": frozenset(names) - {"subject", "body_text", "body_html"},
    }

    def governance(_state, role):
        return types.SimpleNamespace(
            published={}, masking_rules={}, visible_columns={table_id: served[role]}
        )

    async def execute_sql_batch(sql, role, _state, buffered):
        assert buffered and role == "agent", "a role served neither column sends no statement"
        read = sql.replace('"support"."messages"', 'mat_store."default"."messages"')
        statement = org.engine.engine_physical(sqlglot.parse_one(read, read="postgres"))
        return await org.engine.execute_engine(statement)

    monkeypatch.setattr(appmod.state, "contexts", {r: context for r in served}, raising=False)
    monkeypatch.setattr("provisa.api.catalog_commands._role_governance", governance)
    monkeypatch.setattr("provisa.pgwire._pipeline.execute_sql_batch", execute_sql_batch)


def _embedding(monkeypatch) -> None:
    from provisa.api.mcp import tools
    from provisa.vector import providers
    from provisa.vector.registry import VectorModel

    async def model(_state):
        return VectorModel(id="stub-2d", provider="openai", dimensions=2)

    class Provider:
        async def embed(self, texts, _model):
            return [QUESTION_VECTOR if t == QUESTION else MEANING[t] for t in texts]

    # The org's model, as the refresh (through resolve_embedding_model) and the search both ask it.
    monkeypatch.setattr(tools, "enabled_embedding_model", model)
    monkeypatch.setattr(providers, "get_provider", lambda _name: Provider())


def _land(engine: Engine, rows: list[dict]) -> None:
    """The messages replica, holding what the connector read: its key, its prose and its stamp."""
    kept = ("provider", "account", "id", "subject", "body_text", cm.LANDED_AT)
    engine.broker.execute('CREATE SCHEMA IF NOT EXISTS mat_store."default"')
    columns = ", ".join(f'"{c}" {"TIMESTAMP" if c == cm.LANDED_AT else "TEXT"}' for c in kept)
    engine.broker.execute(f'CREATE TABLE mat_store."default"."messages" ({columns})')
    for row in cm.stamped(rows, datetime(2026, 12, 12, 9, 0, 0)):
        values = ", ".join("'" + str(row[c]).replace("'", "''") + "'" for c in kept)
        engine.broker.execute(f'INSERT INTO mat_store."default"."messages" VALUES ({values})')


async def test_a_message_is_found_by_meaning_by_a_role_that_reads_it_and_not_by_one_that_does_not(
    org, monkeypatch
):
    from provisa.vector import text_runtime

    rows = await ROWS[org.type](monkeypatch)
    assert [(r["subject"], r["body_text"]) for r in rows] == [LATE, INVOICE]
    _land(org.engine, rows)
    registered = await _register()
    assert registered.success, registered.message
    async with org.db.acquire() as conn:
        table_id = await tag_repo.resolve_table_id(conn, "mail", "default", "messages")
    assert table_id is not None
    # Asked for by each tag and by the registration; asks for one table are one refresh.
    assert set(org.started) == {table_id}
    _governed(monkeypatch, org, table_id)
    _embedding(monkeypatch)

    counts = await text_runtime.refresh_all(appmod.state)
    assert (counts["columns"], counts["keyless"], counts["embedded"]) == (2, 0, 4)

    arguments = {"question": QUESTION, "k": 2, "domains": "", "tables": ""}
    found = await text_runtime.search_text_command(arguments, appmod.state, "agent")
    assert [(r["column"], r["snippet"], r["not_searched"]) for r in found] == [
        ("body_text", LATE[1], None),
        ("subject", LATE[0], None),
    ]
    # Ranked by its vectors too: no word of the question is in either text.
    assert {r["ranked_by"] for r in found} == {"meaning+keyword"}
    # Each score is its vector's cosine similarity to the question's, as the store ranked it.
    assert [r["score"] for r in found] == [0.7, 0.6957]
    assert not set(QUESTION.split()) & set(" ".join(LATE).lower().split())
    assert await text_runtime.search_text_command(arguments, appmod.state, "visitor") == []


class _Bound:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> None:
        return None


async def test_a_table_a_configuration_loads_is_searched_before_its_first_refresh(org, monkeypatch):
    """An admin's import (``app_loaders.apply_configuration``) of a configuration that states no
    key: the column's embedding tables stand at once, so a search answers, and the first refresh
    embeds them with no further step."""
    from provisa.api import app_loaders, startup_seed
    from provisa.core import config_loader, secrets_store
    from provisa.core.config_loader import parse_config_dict
    from provisa.vector import text_runtime

    _land(org.engine, await ROWS[org.type](monkeypatch))
    monkeypatch.setattr(appmod.state, "source_catalogs", {}, raising=False)
    monkeypatch.setattr(appmod, "_rebuild_schemas", _nothing)
    monkeypatch.setattr(config_loader, "register_sources", lambda *a, **k: None)
    monkeypatch.setattr(secrets_store, "bound_to_request_org", _Bound)
    monkeypatch.setattr(app_loaders, "_populate_source_catalog_names", lambda config: None)
    monkeypatch.setattr(app_loaders, "_build_source_pools_and_enums", _nothing)
    monkeypatch.setattr(startup_seed, "_resolve_pk_from_sources", _nothing)
    monkeypatch.setattr(startup_seed, "_track_config_foreign_keys", _nothing)
    monkeypatch.setattr("provisa.api.admin.glossary_router.embed_terms", _nothing)
    await app_loaders.apply_configuration(parse_config_dict(_config(org.type)), applied_by="ada")

    assert await _companions() == ["body_text", "subject"]
    assert org.started == [None]  # every table's refresh, in the background
    async with org.db.acquire() as conn:
        table_id = await tag_repo.resolve_table_id(conn, "mail", "default", "messages")
    assert table_id is not None
    _governed(monkeypatch, org, table_id)
    _embedding(monkeypatch)
    by_word = {"question": "parcel", "k": 2, "domains": "", "tables": ""}
    monkeypatch.setitem(MEANING, "parcel", QUESTION_VECTOR)
    found = await text_runtime.search_text_command(by_word, appmod.state, "agent")
    assert [(r["column"], r["snippet"]) for r in found if r["not_searched"] is None] == [
        ("subject", LATE[0])
    ]

    counts = await text_runtime.refresh_all(appmod.state)
    assert (counts["columns"], counts["keyless"], counts["embedded"]) == (2, 0, 4)
    arguments = {"question": QUESTION, "k": 2, "domains": "", "tables": ""}
    found = await text_runtime.search_text_command(arguments, appmod.state, "agent")
    assert {(r["column"], r["snippet"]) for r in found} == {
        ("body_text", LATE[1]),
        ("subject", LATE[0]),
    }
