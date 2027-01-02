# Copyright (c) 2026 Kenneth Stott
# Canary: 7c0b6f1e-52d4-4c0e-9a35-1fb8d2f0a6c3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What each role reads of a view with stored rows, of a view over it, and of the Class it is
grounded in: rows from DuckDB, through the one pipeline, in SQL and in Cypher.

The stored rows here are told apart from computed ones: each stored table holds every row of its
view with ``(stored)`` after the name, so an answer says which of the two it came from."""

# Requirements: REQ-039, REQ-135, REQ-1921, REQ-2163

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from provisa.compiler.sql_validator import GovernanceRefused
from provisa.core.region_stores import ForeignRegion
from provisa.federation.connector import Capability
from provisa.mv.bitemporal import BitemporalSpec
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from provisa.security.masking import MaskingRule, MaskType
from tests.helpers import RendersTrees
from tests.region_launch import kept_launch

pytestmark = pytest.mark.unit

VIEW, PEOPLE, TOP, OTHER, BY_CLASS = 1, 4, 5, 6, 7
CUSTOMER, NAME = 10, 11
_READERS = ("analyst", "ruled", "masked", "hidden")
_REGIONS = {
    "regions": [{"id": r, "description": r, "purposes": ["residency"]} for r in "eu us".split()]
}

_CUSTOMER_SQL = "SELECT id, name AS customer_name FROM sales.people"
_TOP_SQL = "SELECT id, customer_name FROM sales.customer"
_BY_CLASS_SQL = "SELECT customer_name FROM ontology.customer"
_OTHER_SQL = "SELECT id, name AS customer_name FROM sales.people WHERE id = 8"

EVERY = [(7, "Ada"), (8, "Bo")]
STORED = [(7, "Ada (stored)"), (8, "Bo (stored)")]
#: What each reader may see of ``sales.customer``, computed for it.
COMPUTED = {
    "analyst": EVERY,
    "ruled": [(7, "Ada")],
    "masked": [(7, "XXX"), (8, "XXX")],
}


def _table(table_id: int, name: str, columns: list[str], **more: Any) -> dict:
    return {
        "id": table_id,
        "source_id": "__derived__",
        "domain_id": "sales",
        "schema_name": "sales",
        "table_name": name,
        "governance": "pre-approved",
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
        "columns": [
            {
                "column_name": c,
                "data_type": "integer" if c == "id" else "varchar",
                "visible_to": list(_READERS),
            }
            for c in columns
        ],
        **more,
    }


class _Engine(RendersTrees):
    """DuckDB, holding the base table and each view's stored rows, here and in region eu."""

    dialect = "duckdb"

    def __init__(self) -> None:
        import duckdb

        self.con = duckdb.connect()
        self.con.execute("ATTACH ':memory:' AS pg")
        for schema in ("public", "mv", "eu_mv"):
            self.con.execute(f"CREATE SCHEMA IF NOT EXISTS pg.{schema}")
        self.con.execute("CREATE TABLE pg.public.people (id INT, name VARCHAR)")
        self.con.execute("INSERT INTO pg.public.people VALUES (7, 'Ada'), (8, 'Bo')")
        for schema in ("mv", "eu_mv"):
            for table in ("mv_customer", "mv_top", "mv_by_class"):
                self.con.execute(
                    f"CREATE TABLE pg.{schema}.{table} AS SELECT id, name || ' (stored)' AS"
                    " customer_name FROM pg.public.people"
                )
        # What ``hr.customer``, a view of the same name as ``sales.customer``, is stored in.
        self.con.execute(
            "CREATE TABLE pg.mv.hr_customer AS SELECT 8 AS id, 'Bo (hr)' AS customer_name"
        )
        self.engine = SimpleNamespace(catalog_qualified=True, backend=self, name="duckdb")

    def region_read_address(self, _state, _region, _schema, table):
        return ("pg", "eu_mv", table)

    def connector_pushdown(self, _source):
        return Capability()

    async def read(self, plan, _state=None):
        from provisa.executor.result import QueryResult

        cur = self.con.execute(plan.physical_sql)
        names = [d[0] for d in cur.description]
        return QueryResult(rows=[tuple(r) for r in cur.fetchall()], column_names=names)


class _Model:
    """The role build over the tables above, with the views ``stored`` names registered as built."""

    def __init__(self, state: Any, engine: _Engine) -> None:
        self.state, self.engine = state, engine

    def store(
        self, view: str, *, region: str | None = None, definition: str = "SELECT 1"
    ) -> MVDefinition:
        schema, name = view.split(".")
        mv = MVDefinition(
            id=f"view-{view}",
            source_tables=[],
            target_catalog="pg",
            target_schema="mv",
            target_table="hr_customer" if schema == "hr" else f"mv_{name}",
            sql=definition,
            semantic_sql=definition,
            **(
                {"view_schema": schema}
                if "view_schema" in MVDefinition.__dataclass_fields__
                else {}
            ),
            view_table=name,
            region=region,
        )
        self.state.mv_registry.register(mv)
        mv.status = MVStatus.FRESH
        mv.settled = mv.definition  # its rows are its own
        return mv

    async def sql(self, role: str, statement: str) -> list[tuple]:
        from provisa.pgwire import _pipeline

        plan = await _pipeline._govern_and_route(statement, role)
        return sorted((await self.engine.read(plan)).rows)

    async def cypher(self, role: str, label: str, returned: str) -> list[tuple]:
        """As the graph route answers one: translated, checked, then planned and run."""
        from provisa.api.rest import cypher_router
        from provisa.api.role_surface import role_surface
        from provisa.compiler.directives import NO_CACHE_HINT
        from provisa.compiler.params import entry_statement
        from provisa.compiler.sql_rewrite import make_semantic_sql
        from provisa.cypher.parser import parse_cypher
        from provisa.gql.graph_rewriter import apply_graph_rewrites
        from provisa.gql.translator import cypher_to_sql
        from provisa.pgwire._pipeline import _govern_and_route_compiled
        from provisa.pgwire.governed_plan import ModelView

        surface = role_surface(self.state, role)
        labels = cypher_router._build_label_map(surface.context, role, self.state)
        ids = {"people": PEOPLE, "customer": VIEW, "top": TOP, "by_class": BY_CLASS}
        (node,) = [
            n
            for n in labels.nodes.values()
            if (n.table_id < 0 if label == "class" else n.table_id == ids[label])
        ]
        parsed = parse_cypher(f"MATCH (n:{node.label}) RETURN {returned}", labels)
        tree, _, graph_vars = cypher_to_sql(parsed, labels, {})
        semantic = make_semantic_sql(
            apply_graph_rewrites(tree, graph_vars, labels), surface.context
        )
        view = ModelView(self.state, role, surface=surface)
        refused = cypher_router.access_violations(semantic, surface, view)
        assert refused is None, refused.body
        plan = await _govern_and_route_compiled(
            entry_statement(semantic, []), role, cache_hint=NO_CACHE_HINT, sdl_joins=False
        )
        return sorted((await self.engine.read(plan)).rows)


@pytest.fixture
def model(monkeypatch):
    import sqlglot

    import provisa.api.app as appmod
    from provisa.api import app_loaders
    from provisa.compiler.compiled_query_cache import CompiledQueryCache
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.compiler.ontology_classes import class_tables, class_view_key, whole_body
    from provisa.core import domain_policy, process_region
    from provisa.pgwire import _pipeline
    from provisa.transpiler.router import Route, RouteDecision
    from tests.sql_text import lower_to_catalog_physical

    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    state = appmod.state

    def put(name: str, value: Any) -> None:
        monkeypatch.setattr(state, name, value, raising=False)

    for name in ("roles", "schemas", "contexts", "rls_contexts", "table_path_maps", "proto_files"):
        put(name, {})
    put("graphql_remote_sources", {})
    put("source_types", {"pg": "postgresql", "__derived__": "duckdb"})
    put("source_catalogs", {"pg": "pg"})
    people = _table(PEOPLE, "people", ["id", "name"], source_id="pg", schema_name="public")
    view = _table(VIEW, "customer", ["id", "customer_name"])
    view["columns"][1]["visible_to"] = [r for r in _READERS if r != "hidden"]
    tables = [
        people,
        view,
        _table(TOP, "top", ["id", "customer_name"]),
        _table(BY_CLASS, "by_class", ["customer_name"]),
        _table(
            OTHER,
            "customer",
            ["id", "customer_name"],
            schema_name="hr",
            domain_id="hr",
            alias="hr_customer",
        ),
    ]
    classes, refused = class_tables(
        tables, {VIEW: CUSTOMER}, {CUSTOMER: "customer", NAME: "customer name"},
        [(NAME, VIEW, "customer_name")],
    )  # fmt: skip
    assert refused == {}
    for row in classes:
        row.update(governance="pre-approved", write_ops=[], write_returns_rows=False)
        row["write_refused_forms"] = []
    tables = [*tables, *classes]
    app_loaders._build_and_register_schemas(
        roles=[
            {
                "id": r,
                "description": "t",
                "capabilities": ["usage", "glossary_read"],
                "domain_access": ["sales", "hr", "ontology"],
            }
            for r in _READERS
        ],
        tables=tables,
        relationships=[],
        col_types_converted={
            t["id"]: [
                ColumnMetadata(c["column_name"], data_type=c["data_type"], is_nullable=True)
                for c in t["columns"]
            ]
            for t in tables
        },
        naming_rules=[],
        domains=[{"id": "sales"}, {"id": "hr"}, {"id": "ontology"}],
        domain_prefix=False,
        kafka_physical={},
        tracked_functions=[],
        tracked_webhooks=[],
        gql_object_cols={},
        rls_rules=[
            {
                "table_id": VIEW,
                "domain_id": None,
                "role_id": "ruled",
                "filter_expr": sqlglot.parse_one("id = 7"),
            }
        ],
        metrics=[],
        withdrawn_tables=[],
        withdrawn_relationships=[],
    )
    mask = MaskingRule(mask_type=MaskType.constant, value="XXX")
    put("masking_rules", {(VIEW, "masked"): {"customer_name": (mask, "varchar")}})
    put("tables", tables)
    put("schema_build_cache", {"tables": tables})
    put("class_tables", {class_view_key(r): r for r in classes})
    put("class_bodies", {})
    put(
        "view_sql_map",
        {
            key: lower_to_catalog_physical(sql, state.view_context)
            for key, sql in {
                "sales.customer": _CUSTOMER_SQL,
                "sales.top": _TOP_SQL,
                "sales.by_class": _BY_CLASS_SQL,
                "hr.customer": _OTHER_SQL,
                **{class_view_key(r): whole_body(r) for r in classes},
            }.items()
        },
    )
    put("mv_registry", MVRegistry())
    # Each case plans its statement anew: nothing a case before it kept answers for it.
    monkeypatch.setattr(CompiledQueryCache, "get", lambda _self, _key: None)
    eu = ForeignRegion("eu", "r", SimpleNamespace(), "duckdb", "v", "replicas")  # pyright: ignore[reportArgumentType]
    runtime = state._active_runtime()
    monkeypatch.setattr(runtime, "foreign_regions", {"eu": eu})
    # The model's sources have never changed: a version an earlier test of the process stored in
    # its own control plane is not of these (REQ-1914).
    monkeypatch.setattr(runtime, "source_versions_now", {})
    monkeypatch.setattr(runtime, "unreached_sources", frozenset())
    monkeypatch.setattr(runtime, "sources_watch", None)
    engine = _Engine()
    put("federation_engine", engine)
    decision = RouteDecision(route=Route.ENGINE, source_id=None, dialect="duckdb", reason="t")

    async def _route(exec_tree, *_args, **_kwargs):
        return exec_tree, decision, False, {"pg"}, (), {}

    monkeypatch.setattr(_pipeline, "_optimize_and_route", _route)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    with kept_launch():
        process_region.bind_launch(_REGIONS, requested="us")
        yield _Model(state, engine)


@pytest.fixture
def _pg_changed_in_an_earlier_test(monkeypatch):
    """The process's runtime as a test that saved a source ``pg`` leaves it."""
    import provisa.api.app as appmod

    runtime = appmod.state._active_runtime()
    monkeypatch.setattr(runtime, "source_versions_now", {"pg": 1})


async def test_the_model_is_not_behind_a_source_an_earlier_test_changed(
    _pg_changed_in_an_earlier_test, model
):
    rows = await model.sql("analyst", "SELECT id, customer_name FROM sales.customer")
    assert rows == [(7, "Ada"), (8, "Bo")]  # a plain view: read live


async def _read(model: _Model, language: str, role: str, what: str) -> list[tuple]:
    """``what`` ("class", else a view of sales) as ``role`` reads its names, in ``language``."""
    if language == "cypher":
        # A Class has no id property here: its names alone.
        return await model.cypher(role, what, "n.customerName AS name")
    relation = "ontology.customer" if what == "class" else f"sales.{what}"
    return await model.sql(role, f"SELECT customer_name FROM {relation}")


def _names(rows: list[tuple]) -> list[tuple]:
    return sorted((name,) for _, name in rows)


languages = pytest.mark.parametrize("language", ["sql", "cypher"])
kept = pytest.mark.parametrize("region", [None, "eu"], ids=["here", "in another region"])
narrowed = pytest.mark.parametrize("role", ["ruled", "masked"])


@languages
@kept
@pytest.mark.parametrize("role", list(COMPUTED))
async def test_a_class_is_computed_for_its_reader(model, role, region, language) -> None:
    """The Class ``customer`` shares its table name with the view grounded in it. The view's
    stored rows answer the view inside it, under the view's own rules for the reader."""
    model.store("sales.customer", region=region)
    expected = [(7, "Ada (stored)")] if role == "ruled" else COMPUTED[role]
    if role == "analyst":
        expected = STORED
    assert await _read(model, language, role, "class") == _names(expected)


@languages
@kept
@narrowed
async def test_a_view_over_a_ruled_view_is_computed_for_its_reader(
    model, role, region, language
) -> None:
    model.store("sales.customer", region=region)
    model.store("sales.top")
    expected = [(7, "Ada (stored)")] if role == "ruled" else COMPUTED[role]
    assert await _read(model, language, role, "top") == _names(expected)


@languages
@narrowed
@pytest.mark.parametrize("what", ["top", "by_class"])
async def test_a_view_over_a_view_or_class_kept_as_sql_is_computed_for_its_reader(
    model, what, role, language
) -> None:
    model.store(f"sales.{what}")
    assert await _read(model, language, role, what) == _names(COMPUTED[role])


async def test_a_column_hidden_on_the_view_below_is_not_read_from_stored_rows(model) -> None:
    model.store("sales.top")
    import duckdb

    # Computed, the view below gives no such column to the view's SQL.
    with pytest.raises(duckdb.BinderException, match="customer_name"):
        await model.sql("hidden", "SELECT customer_name FROM sales.top")


@languages
@pytest.mark.parametrize("what", ["customer", "top", "by_class"])
async def test_a_reader_with_no_rules_reads_the_stored_rows(model, what, language) -> None:
    model.store(f"sales.{what}")
    assert await _read(model, language, "analyst", what) == _names(STORED)


async def test_a_view_is_not_answered_from_the_build_of_another_of_its_name(model) -> None:
    model.store("sales.customer")
    assert await model.sql("analyst", "SELECT id, customer_name FROM hr.customer") == [(8, "Bo")]
    assert await model.sql("analyst", "SELECT id, customer_name FROM sales.customer") == STORED


async def test_two_views_of_one_name_read_from_their_stores_answer_their_own_rows(
    model, monkeypatch
) -> None:
    """Two views applying a transform, read from their stored tables alone, share a name: each
    answers from its own, and every other statement answers as it did."""
    state = model.state
    for view, sql in (("sales.customer", _CUSTOMER_SQL), ("hr.customer", _OTHER_SQL)):
        mv = model.store(view, definition=sql)
        stored = mv.stored_table().sql(dialect="postgres")
        state.view_sql_map = {**state.view_sql_map, view: f"SELECT * FROM {stored}"}
    monkeypatch.setattr(state, "stored_view_reads", {"sales.customer", "hr.customer"})

    assert await model.sql("analyst", "SELECT id, customer_name FROM sales.customer") == STORED
    assert await model.sql("analyst", "SELECT id, customer_name FROM hr.customer") == [
        (8, "Bo (hr)")
    ]
    assert await model.sql("masked", "SELECT id, customer_name FROM sales.customer") == [
        (7, "XXX"),
        (8, "XXX"),
    ]
    assert await model.sql("analyst", "SELECT id, customer_name FROM sales.top") == STORED
    assert await model.sql("analyst", "SELECT id, name FROM sales.people") == EVERY


@pytest.mark.parametrize("kind", ["stored", "bitemporal"])
async def test_a_view_without_its_build_fails_only_the_statements_that_read_it(
    model, monkeypatch, kind
) -> None:
    state = model.state
    if kind == "stored":
        monkeypatch.setattr(state, "stored_view_reads", {"hr.customer"})
    else:
        monkeypatch.setattr(
            state, "bitemporal_view_reads", {"hr.customer": (None, BitemporalSpec(key=("id",)))}
        )
    model.store("sales.customer")

    with pytest.raises(RuntimeError, match="'hr.customer' has no definition registered"):
        await model.sql("analyst", "SELECT id, customer_name FROM hr.customer")
    assert await model.sql("analyst", "SELECT id, name FROM sales.people") == EVERY
    assert await model.sql("analyst", "SELECT id, customer_name FROM sales.customer") == STORED
    assert await model.sql("masked", "SELECT id, customer_name FROM sales.top") == [
        (7, "XXX"),
        (8, "XXX"),
    ]


@pytest.mark.parametrize("role", ["analyst", "masked"])
async def test_a_view_over_a_redefined_view_is_not_answered_from_its_old_rows(
    model, monkeypatch, role
) -> None:
    """The view below is redefined to read another table, so no rule on the table it read before
    narrows the reader; the rows stored above it still hold that table's values."""
    from provisa.api import app_rebuild

    state = model.state
    mask = MaskingRule(mask_type=MaskType.constant, value="XXX")
    monkeypatch.setattr(
        state, "masking_rules", {(PEOPLE, "masked"): {"name": (mask, "varchar")}}, raising=False
    )
    mv = model.store("sales.top", definition=_TOP_SQL)
    app_rebuild.lower_view_sql(state)
    read = "SELECT id, customer_name FROM sales.top"
    assert mv.status == MVStatus.FRESH and await model.sql("analyst", read) == STORED

    redefined = "SELECT 7 AS id, 'public' AS customer_name"
    state.view_sql_map = {**state.view_sql_map, "sales.customer": redefined}
    app_rebuild.lower_view_sql(state)

    assert await model.sql(role, read) == [(7, "public")]
    assert mv.status == MVStatus.STALE


async def test_a_column_the_members_of_a_meta_role_read_differently_is_computed(model) -> None:
    """REQ-1620: one member reads row 7 and its name, another row 8 with its name masked: no rule
    of the role's own says so, and the stored rows of a view over the view answer neither."""
    from provisa.compiler.rls import PLAIN, MemberReads, read_rule

    mask = MaskingRule(mask_type=MaskType.constant, value="XXX")
    model.state.rls_contexts["analyst"].member_reads = {
        VIEW: MemberReads(
            flags=(read_rule("id = 7"), read_rule("id = 8")),
            columns={
                "id": ((PLAIN, None, "integer"), (PLAIN, None, "integer")),
                "customer_name": ((PLAIN, None, "varchar"), (1, mask, "varchar")),
            },
        )
    }
    model.store("sales.top")
    read = "SELECT id, customer_name FROM sales.top"
    assert await model.sql("analyst", read) == [(7, "Ada"), (8, "XXX")]


@pytest.mark.parametrize(
    ("definition", "answer"),
    [
        ("SELECT id, name AS customer_name FROM sales.people", [(7, "XXX"), (8, "XXX")]),
        ("SELECT id, upper(name) AS customer_name FROM sales.people", [(7, "XXX"), (8, "XXX")]),
        ("SELECT id, name AS customer_name FROM sales.people ORDER BY (2) DESC LIMIT 1", None),
        (
            "SELECT d.id, d.customer_name FROM (SELECT id, name AS customer_name FROM "
            "sales.people) d",
            None,
        ),
        (
            "WITH c AS (SELECT id, name AS customer_name FROM sales.people) "
            "SELECT id, customer_name FROM c",
            None,
        ),
    ],
    ids=["plain", "a call", "ordered", "nested", "a CTE"],
)
async def test_a_view_read_from_its_stored_rows_alone_is_read_in_the_plain_form(
    model, monkeypatch, definition, answer
) -> None:
    """REQ-2131 (amended 2026-12-24): a role a mask narrows reads such a view masked where its
    definition is plain, and is refused by name where it is not; a role nothing narrows reads its
    stored rows whatever its form."""
    state = model.state
    mask = MaskingRule(mask_type=MaskType.constant, value="XXX")
    monkeypatch.setattr(
        state, "masking_rules", {(PEOPLE, "masked"): {"name": (mask, "varchar")}}, raising=False
    )
    model.store("sales.top", definition=definition)
    # As such a view is served: by its stored table, its definition kept on its build.
    kept = {**state.view_sql_map, "sales.top": 'SELECT * FROM "pg"."mv"."mv_top"'}
    monkeypatch.setattr(state, "view_sql_map", kept)
    monkeypatch.setattr(state, "stored_view_reads", {"sales.top"}, raising=False)
    read = "SELECT id, customer_name FROM sales.top"
    assert await model.sql("analyst", read) == STORED
    if answer is None:
        with pytest.raises(Exception, match=r"\[V003\].*cannot filter view 'top'"):
            await model.sql("masked", read)
    else:
        assert await model.sql("masked", read) == answer


@pytest.mark.parametrize(
    ("role", "column", "order", "answer"),
    [
        ("analyst", "customer_name", "", STORED),
        ("masked", "id", "", [(7, "XXX"), (8, "XXX")]),
        ("masked", "customer_name", "", []),
        ("masked", "id", " ORDER BY 1 LIMIT 1", None),
    ],
    ids=["nothing narrows", "a key in clear", "a masked key", "not plain"],
)
async def test_an_entity_key_of_stored_rows_is_one_only_where_it_is_read_in_clear(
    model, monkeypatch, role, column, order, answer
) -> None:
    """REQ-259: of a view read from its stored rows alone, an entity read keeps the rows whose key
    its caller reads in clear, by the rules on what the view reads; one whose definition is not
    plain is refused as its read is."""
    import sqlglot

    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.compiler.in_clear import in_clear
    from provisa.compiler.params import entry_statement
    from provisa.compiler.sql_nodes import col
    from provisa.pgwire._pipeline import _govern_and_route_compiled

    state = model.state
    mask = MaskingRule(mask_type=MaskType.constant, value="XXX")
    monkeypatch.setattr(
        state, "masking_rules", {(PEOPLE, "masked"): {"name": (mask, "varchar")}}, raising=False
    )
    definition = f"SELECT id, upper(name) AS customer_name FROM sales.people{order}"
    model.store("sales.top", definition=definition)
    kept = {**state.view_sql_map, "sales.top": 'SELECT * FROM "pg"."mv"."mv_top"'}
    monkeypatch.setattr(state, "view_sql_map", kept)
    monkeypatch.setattr(state, "stored_view_reads", {"sales.top"}, raising=False)
    asked = sqlglot.parse_one("SELECT id, customer_name FROM sales.top AS t0", read="postgres")
    asked.where(in_clear(col(column, "t0")), copy=False)

    async def read() -> list[tuple]:
        plan = await _govern_and_route_compiled(
            entry_statement(asked, []), role, cache_hint=NO_CACHE_HINT, sdl_joins=False
        )
        return sorted((await model.engine.read(plan)).rows)

    if answer is None:
        with pytest.raises(Exception, match=r"\[V003\].*cannot filter view 'top'"):
            await read()
    else:
        assert await read() == answer


_ITEMS_OF_A_ROW = {
    "unnest": "SELECT p.id, u AS customer_name FROM sales.people p, unnest(ARRAY[p.name]) u",
    "unnest as an item": "SELECT p.id, unnest(ARRAY[p.name]) AS customer_name FROM sales.people p",
    "lateral values": "SELECT p.id, u.v AS customer_name FROM sales.people p "
    "CROSS JOIN LATERAL (VALUES (p.name)) u(v)",
    "lateral select": "SELECT p.id, u.v AS customer_name FROM sales.people p "
    "CROSS JOIN LATERAL (SELECT p.name AS v) u",
    "ordinality": "SELECT p.id, u.v AS customer_name FROM sales.people p, "
    "unnest(ARRAY[p.name]) WITH ORDINALITY u(v, n)",
    "a correlated select": "SELECT p.id, (SELECT p.name) AS customer_name FROM sales.people p",
}


@pytest.fixture
def name_hidden(monkeypatch):
    """The model's people whose names the role ``hidden`` is not served."""
    made = _table

    def table(table_id: int, name: str, columns: list[str], **more: Any) -> dict:
        built = made(table_id, name, columns, **more)
        if name == "people":
            built["columns"][1]["visible_to"] = [r for r in _READERS if r != "hidden"]
        return built

    monkeypatch.setitem(globals(), "_table", table)


@pytest.mark.parametrize("definition", list(_ITEMS_OF_A_ROW.values()), ids=list(_ITEMS_OF_A_ROW))
async def test_an_ordinary_view_shows_no_value_of_a_column_its_reader_is_not_shown(
    name_hidden, model, monkeypatch, definition
) -> None:
    """A view computed for its reader, its items read from a row beside them: a column masked for
    the reader reads masked there, and one it is not served is not read (REQ-2131, REQ-039)."""
    state = model.state
    mask = MaskingRule(mask_type=MaskType.constant, value="XXX")
    monkeypatch.setattr(
        state, "masking_rules", {(PEOPLE, "masked"): {"name": (mask, "varchar")}}, raising=False
    )
    monkeypatch.setattr(state, "view_sql_map", {**state.view_sql_map, "sales.top": definition})
    read = "SELECT id, customer_name FROM sales.top"
    assert await model.sql("analyst", read) == EVERY
    assert await model.sql("masked", read) == [(7, "XXX"), (8, "XXX")]
    with pytest.raises(GovernanceRefused, match=r"\[V003\] Column p\.name is not visible"):
        await model.sql("hidden", read)
