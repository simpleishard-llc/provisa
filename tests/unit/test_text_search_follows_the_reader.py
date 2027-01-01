# Copyright (c) 2026 Kenneth Stott
# Canary: 6b0c8f57-2f0e-4f43-9d0a-61c6a4d5be12
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How a tagged column is searched follows how its reader reads it (REQ-2282): a view's column as
the columns it is computed from, and a column several roles read differently as the strictest of
them reads it (REQ-1620). A column read as it is stored is searched as ever.

The model is built by the real build over one table and its views, whose SQL is lowered as a model
build lowers it; the governance is the one the query pipeline checks statements against."""

# Requirements: REQ-2282, REQ-1620

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.security.masking import MaskingRule, MaskType
from provisa.security.meta_role import ensure_meta_role
from tests.unit import test_meta_role_member_rows as member_rows
from tests.unit.test_mcp_search_text import NOW, DuckStore, _Pool
from tests.unit.text_refresh_double import refresh_rows

pytestmark = pytest.mark.unit

_ROLE = {
    "id": "r",
    "description": "Test role.",
    "capabilities": ["usage"],
    "domain_access": ["sales"],
}
_NOTES, _OTHERS = 1, 2
_COLUMNS = ("id", "body", "title")
_HIDDEN_NAMES = MaskingRule(mask_type=MaskType.regex, pattern="Dana|Alan", replace="xxxx")
_FAKE = MaskingRule(mask_type=MaskType.fake, fake="text()")

#: Each view's SQL by its name; ids follow the two tables', in this order.
_VIEWS = {
    "plain_v": 'SELECT id, body, title FROM "sales"."notes"',
    "star_v": 'SELECT * FROM "sales"."notes"',
    "nested_v": 'SELECT id, body, title FROM "sales"."plain_v"',
    "renamed_v": 'SELECT id, title AS body, body AS title FROM "sales"."notes"',
    "computed_v": 'SELECT id, \'Note: \' || upper(body) AS body, title FROM "sales"."notes"',
    "union_v": 'SELECT id, title AS body, title FROM "sales"."notes" '
    'UNION ALL SELECT id, body, title FROM "sales"."notes"',
    "cte_v": 'WITH n AS (SELECT id, body AS b FROM "sales"."notes") '
    "SELECT id, b AS body, b AS title FROM n",
    "others_v": 'SELECT id, body, title FROM "sales"."others"',
}
_IDS = {"notes": _NOTES, "others": _OTHERS, **{v: 10 + i for i, v in enumerate(_VIEWS)}}


def _table(name: str) -> dict:
    view = name in _VIEWS
    return {
        "id": _IDS[name],
        "domain_id": "sales",
        "source_id": "__derived__" if view else "pg",
        "schema_name": "sales" if view else "public",
        "table_name": name,
        "computed_columns": [],
        "alias": None,
        "withdrawn": False,
        "source_withdrawn": False,
        "region": None,
        "columns": [
            {
                "column_name": c,
                "data_type": "integer" if c == "id" else "varchar",
                "visible_to": ["r"],
                "native_filter_type": None,
                "subtype": None,
            }
            for c in _COLUMNS
        ],
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
        **({"view_sql": _VIEWS[name]} if view else {}),
    }


def _tagged(monkeypatch, tables: dict[str, int], columns: tuple[str, ...]) -> None:
    """``columns`` of each of ``tables`` tagged, each table keyed by its id."""
    from provisa.entities.text import scope
    from provisa.vector import text_runtime

    async def load_targets(_conn):
        return [
            scope.ScanTarget(
                table_id=table_id,
                source_id="__derived__" if name in _VIEWS else "pg",
                schema_name="sales" if name in _VIEWS else "public",
                table_name=name,
                domain_id="sales",
                column_name=column,
            )
            for name, table_id in tables.items()
            for column in columns
        ]

    async def declared_keys(_conn, ids):
        return {i: ["id"] for i in ids}

    async def no_library(_conn):
        return {}

    async def source_kinds(_conn, ids):
        return {source: ("postgresql", {}) for source in ids}

    monkeypatch.setattr(scope, "load_targets", load_targets)
    monkeypatch.setattr(text_runtime, "declared_keys", declared_keys)
    monkeypatch.setattr(text_runtime, "library_tables", no_library)
    monkeypatch.setattr(text_runtime, "source_kinds", source_kinds)


@pytest.fixture
def state(monkeypatch):
    """The process's state holding the built model: two tables, each view, one role reading all."""
    import provisa.api.app as appmod
    from provisa.api.app_loaders import _build_and_register_schemas
    from provisa.api.app_rebuild import lower_view_sql

    monkeypatch.setenv("PROVISA_SINGLE_DOMAIN", "false")
    state = appmod.state
    for name in ("roles", "schemas", "contexts", "rls_contexts", "table_path_maps", "proto_files"):
        monkeypatch.setattr(state, name, {}, raising=False)
    for name in ("meta_roles", "meta_resolved_at", "masking_rules"):
        monkeypatch.setattr(state._active_runtime(), name, {}, raising=False)
    for name in ("owned_view_reads", "own_rules_views", "stored_view_reads"):
        monkeypatch.setattr(state, name, set(), raising=False)
    monkeypatch.setattr(state, "bitemporal_view_reads", {}, raising=False)
    monkeypatch.setattr(state, "graphql_remote_sources", {}, raising=False)
    monkeypatch.setattr(
        state, "source_types", {"pg": "postgresql", "__derived__": "derived"}, raising=False
    )
    monkeypatch.setattr(
        state, "source_catalogs", {"pg": "pg", "__derived__": "__derived__"}, raising=False
    )
    tables = [_table(name) for name in _IDS]
    _build_and_register_schemas(
        roles=[_ROLE],
        tables=tables,
        relationships=[],
        col_types_converted={
            t["id"]: [
                ColumnMetadata(
                    column_name=c["column_name"], data_type=c["data_type"], is_nullable=False
                )
                for c in t["columns"]
            ]
            for t in tables
        },
        naming_rules=[],
        domains=[{"id": "sales"}],
        domain_prefix=False,
        kafka_physical={},
        tracked_functions=[],
        tracked_webhooks=[],
        gql_object_cols={},
        rls_rules=[],
        metrics=[],
        withdrawn_tables=[],
        withdrawn_relationships=[],
    )
    monkeypatch.setattr(state, "tables", tables, raising=False)
    monkeypatch.setattr(
        state, "view_sql_map", {f"sales.{v}": sql for v, sql in _VIEWS.items()}, raising=False
    )
    lower_view_sql(state)
    assert '"pg"."public"."notes"' in state.view_sql_map["sales.plain_v"]
    monkeypatch.setattr(type(state), "model_db", _Pool(), raising=False)
    _tagged(monkeypatch, _IDS, ("body",))
    return state


def _mask(state, rule: MaskingRule, table_id: int = _NOTES, column: str = "body") -> None:
    state.masking_rules = {(table_id, "r"): {column: (rule, "varchar")}}


async def _states(state, role: str = "r") -> dict[str, str]:
    """How each tagged table's column is searched: ``plain`` (by meaning and by keyword),
    ``faked`` (by keyword alone) or ``masked`` (listed as not searched)."""
    from provisa.vector.text_runtime import MASKED, searchable

    columns, skipped = await searchable(state, role)
    assert all(n.reason == MASKED for n in skipped)
    found = {c.column.table: c.column.state for c in columns}
    return found | {n.table: "masked" for n in skipped}


_OF_THE_BODY = ("notes", "plain_v", "star_v", "nested_v", "computed_v", "union_v", "cte_v")
_OF_ANOTHER = ("others", "renamed_v", "others_v")


async def test_a_view_is_searched_as_the_column_it_reads_is(state):
    _mask(state, _HIDDEN_NAMES)
    assert await _states(state) == {
        **dict.fromkeys(_OF_THE_BODY, "masked"),
        **dict.fromkeys(_OF_ANOTHER, "plain"),
    }


async def test_a_mask_on_another_column_leaves_the_text_searched(state):
    _mask(state, _HIDDEN_NAMES, column="title")
    masked = {n for n, s in (await _states(state)).items() if s == "masked"}
    assert masked == {"renamed_v", "union_v"}


async def test_a_view_over_a_faked_column_is_searched_by_keyword_alone(fake_key, state):
    _mask(state, _FAKE)
    assert await _states(state) == {
        **dict.fromkeys(_OF_THE_BODY, "faked"),
        **dict.fromkeys(_OF_ANOTHER, "plain"),
    }


async def test_a_mask_on_a_view_holds_on_the_views_that_read_it(state):
    _mask(state, _HIDDEN_NAMES, table_id=_IDS["plain_v"])
    masked = {n for n, s in (await _states(state)).items() if s == "masked"}
    assert masked == {"plain_v", "nested_v"}


async def test_a_view_of_a_column_its_reader_is_not_served_is_not_searched(state, monkeypatch):
    from provisa.api import catalog_commands

    built = catalog_commands._role_governance(state, "r")
    served = {**built.visible_columns, _NOTES: frozenset({"id", "title"})}
    gov = dataclasses.replace(built, visible_columns=served)
    monkeypatch.setattr(catalog_commands, "_role_governance", lambda _state, _role: gov)
    states = await _states(state)
    assert "notes" not in states  # its own column, hidden, is never named
    assert {n for n, s in states.items() if s == "masked"} == set(_OF_THE_BODY) - {"notes"}


async def test_a_column_nobody_masks_is_searched_as_before(state):
    assert set((await _states(state)).values()) == {"plain"}


async def test_a_row_rule_leaves_the_text_searched(state):
    state.rls_contexts["r"] = RLSContext(rules={_NOTES: "id > 1"})
    assert set((await _states(state)).values()) == {"plain"}


@pytest.mark.parametrize("held", ["own_rules_views", "owned_view_reads"])
async def test_a_view_under_its_own_rules_alone_is_judged_by_those(state, monkeypatch, held):
    """Its reader reads its stored rows as they are, whatever they were built from, and so does a
    reader of a view over it."""
    monkeypatch.setattr(state, held, {"sales.plain_v"})
    _mask(state, _HIDDEN_NAMES)
    states = await _states(state)
    assert (states["plain_v"], states["nested_v"], states["star_v"]) == ("plain", "plain", "masked")


async def test_a_view_that_cannot_be_read_leaves_the_others_searched(state):
    from provisa.compiler.view_expand import NameNotBound, RefusedView

    _mask(state, _HIDDEN_NAMES)
    said = "SELECT id, body, title FROM nowhere"
    refused = RefusedView.of("sales.others_v", said, NameNotBound("nowhere"))
    state.view_sql_map = {**state.view_sql_map, "sales.others_v": refused}
    states = await _states(state)
    assert (states["others_v"], states["others"], states["renamed_v"]) == (
        "masked",
        "plain",
        "plain",
    )


async def test_the_order_and_score_of_a_view_s_rows_are_of_the_text_its_reader_reads(
    state, monkeypatch
):
    """Two rows its reader reads alike but for the name masked in each: a question naming one of
    the names finds neither by it."""
    from provisa.api.mcp import tools
    from provisa.pgwire import _pipeline
    from provisa.vector import name_vocabulary, providers, text_runtime
    from provisa.vector.text_embedding import KeyedText, declare
    from provisa.entities.text import patterns
    from provisa.entities.text.scope import ScanTarget

    _tagged(monkeypatch, {"plain_v": _IDS["plain_v"]}, ("body",))
    _mask(state, _HIDDEN_NAMES)
    rows = {"1": "Alan was given a raise", "2": "Dana was given a raise"}

    async def embed(texts, *_model):
        return [[1.0, 0.1, 0.0] if "Dana" in t else [0.1, 1.0, 0.0] for t in texts]

    store = DuckStore()
    target = ScanTarget(
        table_id=_IDS["plain_v"],
        source_id="__derived__",
        schema_name="sales",
        table_name="plain_v",
        domain_id="sales",
        column_name="body",
    )
    companion = text_runtime.companion_of(target)
    await declare(store, companion)
    texts = [KeyedText(k, t, f"h{k}") for k, t in rows.items()]
    await refresh_rows(store, companion, texts, "m", 3, embed, now=NOW)

    async def execute_sql_batch(sql, _role, _state, buffered):
        assert buffered
        if "LIKE" in sql:
            return SimpleNamespace(rows=[])  # a condition on the column is refused or finds none
        return SimpleNamespace(rows=[(k, _as_read(t)) for k, t in rows.items()])

    async def model(_state):
        return SimpleNamespace(id="m", provider="stub", dimensions=3)

    async def names_for(_state, _role):
        return name_vocabulary.ReaderNames(
            name_vocabulary.HeldNames.of(patterns.build([], [], []), {}), frozenset(), frozenset()
        )

    monkeypatch.setattr(name_vocabulary, "names_for", names_for)
    monkeypatch.setattr(text_runtime, "companion_store", lambda _state: store)
    monkeypatch.setattr(tools, "enabled_embedding_model", model)
    monkeypatch.setattr(providers, "get_provider", lambda _name: SimpleNamespace(embed=embed))
    monkeypatch.setattr(_pipeline, "execute_sql_batch", execute_sql_batch)
    found = await text_runtime.search_as(state, "r", "Dana", k=5)
    assert found["hits"] == []
    assert found["not_searched"] == [
        {
            "domain": "sales",
            "table": "plain_v",
            "column": "body",
            "reason": text_runtime.MASKED,
        }
    ]


def _as_read(text: str) -> str:
    return text.replace("Dana", "xxxx").replace("Alan", "xxxx")


# --- acting as several roles ----------------------------------------------------------------------


async def _acting(monkeypatch, state, role: str) -> dict[str, str]:
    """How table ``t``'s columns email and phone are searched for ``role``."""
    from provisa.api import catalog_commands
    from provisa.vector import text_runtime

    monkeypatch.setattr(
        catalog_commands, "_role_governance", lambda s, r: member_rows._gov(s, r), raising=True
    )
    _tagged(monkeypatch, {"t": member_rows._TABLE}, ("email", "phone"))
    meta = SimpleNamespace(
        table_id=member_rows._TABLE,
        domain_id="sales",
        display_name="t",
        field_name="t",
        type_name="T",
    )
    named = {(member_rows._TABLE, c): c for c in ("id", "email", "phone")}
    context = SimpleNamespace(tables={"t": meta}, physical_to_sql=named)
    reads = SimpleNamespace(
        **{k: getattr(state, k) for k in ("rls_contexts", "masking_rules", "role_build_inputs")},
        roles=state.roles,
        contexts={role: context},
        tables=[],
        model_db=_Pool(),
        view_sql_map={},
        mv_registry=state.mv_registry,
        tracked_functions={},
    )
    columns, skipped = await text_runtime.searchable(reads, role)
    found = {c.column.column: c.column.state for c in columns}
    return found | {n.column: "masked" for n in skipped}


@pytest.fixture
def fake_key(monkeypatch):
    """The platform's fake key, which a context holding a fake is built under."""
    monkeypatch.setattr("provisa.fakes.digest._key", b"k" * 32)


@pytest.fixture
def folded(monkeypatch):
    """A set of roles folded into one with no surface of it built, as its own tests fold it."""

    def _register(state, role, rls):
        state.rls_contexts[role["id"]] = rls

    monkeypatch.setattr("provisa.api.app_loaders.register_role_surface", _register)


async def test_a_column_one_role_acted_as_reads_masked_is_read_masked(folded, monkeypatch):
    """Each role reads rows of its own: email as it is on one's and masked on the other's, and
    phone on one's alone."""
    state = member_rows._state()
    role = ensure_meta_role(state, ["eu", "us"])
    assert await _acting(monkeypatch, state, role) == {"email": "masked", "phone": "masked"}


async def test_each_of_the_roles_alone_is_searched_for_as_before(folded, monkeypatch):
    state = member_rows._state()
    assert await _acting(monkeypatch, state, "eu") == {"email": "plain", "phone": "plain"}
    assert await _acting(monkeypatch, state, "us") == {"email": "masked"}


async def test_a_role_reading_every_row_plainly_reads_the_text_plainly(folded, monkeypatch):
    state = member_rows._filters(member_rows._state(), None, "region = 'US'")
    role = ensure_meta_role(state, ["eu", "us"])
    assert await _acting(monkeypatch, state, role) == {"email": "plain", "phone": "plain"}


async def test_a_column_every_role_reads_faked_is_searched_by_keyword_alone(
    folded, fake_key, monkeypatch
):
    state = member_rows._state(fake_email=True)
    role = ensure_meta_role(state, ["eu", "us"])
    assert (await _acting(monkeypatch, state, role))["email"] == "faked"
