# Copyright (c) 2026 Kenneth Stott
# Canary: 6e2a9c41-0f7b-4d83-a5c6-3b81e7d290f4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SPARQL source's built-in code source (REQ-2491): read live only when it asks, its code its
registered tables, and each read's filters, order and limit pushed into the wrapped SELECT as
REQ-2490 pushes them."""

# Requirements: REQ-2491, REQ-2490, REQ-2267
from __future__ import annotations

import pytest

from provisa.api_source.models import ApiColumn, ApiColumnType, ApiEndpoint
from provisa.codesource.languages import BUILTIN_TYPES, served_by_code
from provisa.sparql import code_source as sc

pytestmark = pytest.mark.unit

TEMPLATE = "PREFIX ex: <http://ex.org/>\nSELECT ?name ?n ?day WHERE { ?s ex:p ?name }"
COLUMNS = [
    ApiColumn(name="name", type=ApiColumnType.string),
    ApiColumn(name="n", type=ApiColumnType.integer),
    ApiColumn(name="day", type=ApiColumnType.date),
]
ALL = ["name", "n", "day"]


def _endpoint(name: str = "t", normalizer: str = "sparql_bindings") -> ApiEndpoint:
    return ApiEndpoint(
        source_id="kg",
        path="/sparql",
        method="POST",
        table_name=name,
        columns=COLUMNS,
        body_encoding="form",
        query_template=TEMPLATE,
        response_normalizer=normalizer,
    )


CONFIG = sc.configured("kg", "http://kg/sparql", None, [_endpoint()])


def _read(**given) -> str:
    context = {"filters": [], "order_by": [], "limit": None, "columns": ALL, **given}
    return sc.compiled_read(CONFIG, "t", context)


def test_sparql_is_a_built_in_type():
    assert BUILTIN_TYPES["sparql"] == "provisa.sparql.code_source"


@pytest.mark.parametrize(
    ("hints", "live"),
    [(None, False), ({}, False), ({"reach": "pull"}, False), ({"reach": "scan"}, True)],
)
def test_a_sparql_source_is_served_by_its_code_only_when_it_asks_to_be_read_live(hints, live):
    assert served_by_code("sparql", hints) is live


def test_another_built_in_type_is_served_by_its_code_whatever_it_asks():
    assert served_by_code("openapi", None) is True
    assert served_by_code("trino", {"reach": "pull"}) is True


def test_an_inferred_table_is_no_table_of_the_code():
    config = sc.configured(
        "kg", "http://kg/sparql", None, [_endpoint(), _endpoint("inferred", "owl_inferred")]
    )
    assert list(config["tables"]) == ["t"]


def test_each_table_declares_its_variables_typed_as_registered():
    manifest = sc.SparqlCode(CONFIG).manifest()
    export = manifest.export("t")
    assert export.kind == "table"
    ops = sc.operations(CONFIG)
    assert ops["tables"] == {"t": {"columns": {"name": "text", "n": "integer", "day": "date"}}}
    assert ops["endpoint"] == "http://kg/sparql" and ops["auth"] is None


def test_a_literal_credential_is_refused_by_name():
    from provisa.codesource.bundle import BundleRefused

    row = _row(mapping={"auth": "bearer"}, password_ref="plain")
    with pytest.raises(BundleRefused, match="kg") as refused:
        sc.configuration("kg", row, [])
    assert refused.value.code == "codesource.credential_not_reference"
    assert "plain" not in str(refused.value)


def test_a_read_of_every_column_with_nothing_to_push_is_the_select_as_registered():
    assert _read() == TEMPLATE


def test_filters_order_and_limit_are_pushed_into_the_wrapped_select():
    query = _read(
        filters=[{"column": "n", "op": "gt", "value": 2}],
        order_by=[{"column": "n", "descending": False, "nulls_first": False}],
        limit=5,
    )
    assert query == (
        "PREFIX ex: <http://ex.org/>\nSELECT * WHERE {\n"
        "  { SELECT ?name ?n ?day WHERE { ?s ex:p ?name } }\n"
        "  FILTER(?n > 2)\n}\n"
        "ORDER BY ASC(!BOUND(?n)) ASC(?n)\nLIMIT 5"
    )


def test_the_columns_read_are_projected():
    assert _read(columns=["name"]).startswith("PREFIX ex: <http://ex.org/>\nSELECT ?name WHERE {")


def test_a_filter_the_endpoint_cannot_compare_withholds_the_limit():
    # A text comparison: the endpoint's string order is not the engine's collation.
    query = _read(filters=[{"column": "name", "op": "gt", "value": "m"}], limit=5)
    assert "LIMIT" not in query and "FILTER" not in query


def test_an_order_the_endpoint_cannot_give_withholds_order_and_limit():
    query = _read(
        order_by=[
            {"column": "n", "descending": True, "nulls_first": True},
            {"column": "name", "descending": False, "nulls_first": False},
        ],
        limit=5,
    )
    assert "ORDER BY" not in query and "LIMIT" not in query


def test_an_unknown_column_is_refused_by_name():
    with pytest.raises(sc.ReadRefused, match="t has no column zz"):
        _read(columns=["zz"])


def test_a_read_with_no_context_is_refused():
    with pytest.raises(sc.ReadRefused):
        sc.compiled_read(CONFIG, "t", None)


def test_the_code_is_written_from_the_row_and_its_registered_tables():
    """REQ-2491: each server writes the same code from the same rows; an inferred table, and one
    of another source, is left out."""
    inferred = _table("inferred", query_template="<http://ex.org/Person>")
    tables = [_table(), inferred, _table("elsewhere", source_id="other")]
    config, secrets, unserved = sc.configuration("kg", _row(), tables)
    assert (config, secrets) == (CONFIG, {})
    assert list(unserved) == ["inferred"]


def test_a_table_the_code_cannot_serve_leaves_the_others_served():
    odd = _table("odd", columns=[{"column_name": "x", "data_type": "uuid"}])
    tables = [_table(), odd, _table("twice"), _table("twice"), _table("none", query_template=None)]
    config, _, unserved = sc.configuration("kg", _row(), tables)
    assert list(config["tables"]) == ["t"]
    assert set(unserved) == {"odd", "twice", "none"}


def test_the_endpoint_is_the_one_the_api_caller_calls(monkeypatch):
    monkeypatch.setenv("KG_ADDRESS", "https://kg.example/sparql")
    config, _, _ = sc.configuration("kg", _row(host="${env:KG_ADDRESS}"), [])
    assert config["endpoint"] == "https://kg.example/sparql"


def test_a_bearer_token_is_written_as_its_declared_secret(tmp_path):
    row = _row(mapping={"auth": "bearer"}, password_ref="${secret:kg_token}")
    config, secrets, _ = sc.configuration("kg", row, [_table()])
    assert secrets == {"credential": "${secret:kg_token}"}
    sc.write_code(tmp_path, config)
    assert sc.load_config(tmp_path)["auth"] == {
        "type": "bearer",
        "token": {"$secret": "credential"},
    }


def test_a_username_given_as_a_reference_is_read_from_its_declared_secret():
    """REQ-2138: each part of the credential is as entered, resolved at each call."""
    row = _row(
        mapping={"auth": "basic"}, username="${env:KG_USER}", password_ref="${secret:kg_pass}"
    )
    config, secrets, _ = sc.configuration("kg", row, [])
    assert config["auth"] == {
        "type": "basic",
        "username": {"$secret": "username"},
        "password": {"$secret": "credential"},
    }
    assert secrets == {"credential": "${secret:kg_pass}", "username": "${env:KG_USER}"}


@pytest.mark.parametrize(
    ("hints", "refused"), [({"reach": "scan"}, True), ({}, False)], ids=["live", "copy"]
)
async def test_a_save_writes_no_code_and_refuses_a_typed_token_only_when_live(
    monkeypatch, hints, refused
):
    from types import SimpleNamespace

    from provisa.api import app
    from provisa.api.admin._code_source_registration import record_code
    from provisa.codesource import builtin
    from provisa.federation.engine import build_duckdb_engine

    engine = SimpleNamespace(engine=build_duckdb_engine())
    monkeypatch.setattr(app.state, "federation_engine", engine, raising=False)

    async def saved(password: str):
        mapping = {"auth": "bearer"}
        row = _row(password_ref=password, federation_hints=hints)
        reached = builtin.reached_of("sparql", row)
        said = await record_code("kg", "sparql", mapping, None, base_url=None, reached=reached)
        assert mapping == {"auth": "bearer"}  # its code is written at the schema build
        return said

    assert await saved("${secret:kg_token}") is None
    said = await saved("typed-value")
    if refused:
        assert said is not None and not said.success
        assert said.code == "codesource.credential_not_reference"
        assert "typed-value" not in said.message
    else:
        assert said is None


# -- the schema build ---------------------------------------------------------------------------

_KINDS = {"name": "text", "n": "integer", "day": "date"}


def _row(**given) -> dict:
    """The source's ``sources`` row, asking to be read live."""
    return {
        "id": "kg",
        "type": "sparql",
        "host": "http://kg/sparql",
        "port": 0,
        "path": None,
        "database": "",
        "base_url": None,
        "username": "",
        "password_ref": "",
        "federation_hints": {"reach": "scan"},
        "mapping": {},
        **given,
    }


def _table(name: str = "t", source_id: str = "kg", **given) -> dict:
    """A registered table's row, as ``state.tables`` holds it."""
    columns = [{"column_name": n, "data_type": t} for n, t in _KINDS.items()]
    held = {"source_id": source_id, "table_name": name, "query_template": TEMPLATE}
    return {**held, "columns": columns, **given}


class _Model:
    """The model store, keeping every statement it is given."""

    def acquire(self):
        model = self

        class _Held:
            async def __aenter__(self):
                return model

            async def __aexit__(self, *exc):
                return None

        return _Held()

    def __init__(self):
        self.written: list = []

    async def execute_core(self, statement):
        self.written.append(statement)


async def test_a_schema_build_serves_every_registered_table_and_writes_nothing_to_the_model(
    monkeypatch, tmp_path
):
    """REQ-2491, REQ-1914: ``sources.mapping`` sets the source's version, so a build that wrote it
    would move the version past the model it builds, and every live read would be refused
    (``data.source_being_rebuilt``). A table registered later is served by the next build, which
    writes nothing either."""
    from types import SimpleNamespace

    from provisa.codesource import attach
    from provisa.core import org_files

    monkeypatch.setattr(org_files, "data_dir", lambda: tmp_path / "data")
    org_files.folder("acme").mkdir(parents=True)
    tables = [_table()]

    model = _Model()
    state = SimpleNamespace(model_db=model, tables=tables)
    ctx = SimpleNamespace(org_id="acme", model_db=None, admin_db=None, egress=[])
    row = _row()

    async def built() -> list[str]:
        ready = await attach._prepared_dev_source(state, "acme", "kg", row, ctx, None)
        assert row["mapping"]["content_hash"] == ready.content_hash
        return [e.name for e in ready.manifest.exports]

    assert await built() == ["t"]
    assert model.written == []
    tables.append(_table("later"))
    assert await built() == ["later", "t"]
    assert model.written == []


# -- the catalog a source's copy is cached in -----------------------------------------------------


def test_a_source_not_asking_to_be_read_live_caches_in_its_own_catalog(monkeypatch):
    """REQ-2491 (4): only a source that asks is attached through its code; the refreshed copy of
    one that does not is cached in the catalog it is read through, not the code host's store."""
    from types import SimpleNamespace

    from provisa.api_source.engine_cache import source_read_catalog

    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")
    state = SimpleNamespace(
        source_catalogs={"copy": "org_acme__copy", "live": "org_acme__live"},
        source_types={"copy": "sparql", "live": "sparql"},
        source_federation_hints={"live": {"reach": "scan"}},
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(code_host_types=frozenset({"sparql"})),
            materialize_store_target=lambda org: ("postgresql", f"org_{org}_mv"),
        ),
    )
    assert source_read_catalog(state, "copy") == "org_acme__copy"
    assert source_read_catalog(state, "live") == "postgresql"
