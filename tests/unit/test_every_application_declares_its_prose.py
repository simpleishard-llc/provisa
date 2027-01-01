# Copyright (c) 2026 Kenneth Stott
# Canary: f0076a1a-4332-4e29-bb16-5fb3ee55adca
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12, EVERY APP CONNECTOR DECLARES ITS PROSE): every source type and
brand is an application or it is not, and every application says which of its tables' columns are
prose, or that it has none.

One with no declaration fails here by name, and so does a declared column its schema does not
have as text. The schemas are the ones the product ships (the brands' introspected schemas and
specs, QuickBooks' entities, the canonical mail tables), the wrappers' own table lists as recorded
in tests/fixtures/app_schemas, and, for an application whose schema is only its instance's, the
test double's or the recorded spec's.
"""

# Requirements: REQ-2282, REQ-1923

from __future__ import annotations

import gzip
import json
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
from sqlalchemy import insert, select

from provisa.api.admin.source_types import source_types
from provisa.core.models import Column, SourceType, Table
from provisa.core.registration_tags import (
    PROSE_TAG,
    SOURCE,
    FieldTypeNotGiven,
    offered,
    offered_by,
    prose_by_field_type,
)
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, sources, tag_assignments
from provisa.core.source_type_descriptor import descriptor
from provisa.graphql_remote.brands import BRANDS as GRAPHQL_BRANDS
from provisa.graphql_remote.brands import map_table
from provisa.odata_source.brands import BRANDS as ODATA_BRANDS
from provisa.openapi.brands import BRANDS as OPENAPI_BRANDS
from provisa.openapi.mapper import parse_spec
from provisa.openapi.register import _schema_to_columns
from provisa.security.masking import is_text_type
from provisa.sources.applications import (
    APPLICATION_BRANDS,
    APPLICATION_TYPES,
    FIELD_TYPE_NOT_GIVEN,
    NO_PROSE,
    OTHER_BRANDS,
    OTHER_TYPES,
    PROSE_FIELD_TYPES,
)

FIXTURES = Path(__file__).parents[1] / "fixtures"
EVERY = "*"

#: A schema: the columns of each table (or of each row type an API's tables hold), name to type.
Schema = Mapping[str, Mapping[str, str]]


# ------------------------------------------------------------------------- the applications


def test_every_source_type_is_an_application_or_is_not():
    every = {t.value for t in SourceType}
    assert APPLICATION_TYPES & OTHER_TYPES == set()
    assert every - APPLICATION_TYPES - OTHER_TYPES == set()
    assert (APPLICATION_TYPES | OTHER_TYPES) - every == set()


def test_every_brand_the_picker_offers_is_an_application_or_is_not():
    offered_brands = {e.brand for e in source_types() if e.brand is not None}
    assert {*GRAPHQL_BRANDS, *OPENAPI_BRANDS, *ODATA_BRANDS} <= offered_brands
    assert APPLICATION_BRANDS & OTHER_BRANDS == set()
    assert offered_brands - APPLICATION_BRANDS - OTHER_BRANDS == set()
    assert (APPLICATION_BRANDS | OTHER_BRANDS) - offered_brands == set()


def _undeclared(types: frozenset[str], brands: frozenset[str]) -> dict[str, str]:
    """Each of the applications ``types`` and ``brands`` that does not either declare prose or say
    it has none, by name, with what is wrong."""
    carried = {**OPENAPI_BRANDS, **GRAPHQL_BRANDS}
    declares = {t: descriptor(t).supplied_tags is not None or t in PROSE_FIELD_TYPES for t in types}
    declares |= {b: b in carried and bool(carried[b].prose) for b in brands}
    wrong = {}
    for name, declared in declares.items():
        if declared and name in NO_PROSE:
            wrong[name] = "declares prose and says it has none"
        elif not declared and name not in NO_PROSE:
            wrong[name] = "declares no prose and does not say it has none"
    return wrong


def test_every_application_declares_its_prose_or_that_it_has_none():
    assert _undeclared(APPLICATION_TYPES, APPLICATION_BRANDS) == {}
    assert set(NO_PROSE) - APPLICATION_TYPES - APPLICATION_BRANDS == set()
    assert [name for name, why in NO_PROSE.items() if not why] == []


def test_the_applications_whose_tables_are_the_customers_declare_prose_by_field_type():
    """Their tables are the customer's own, so no column of them can be named ahead."""
    assert {"airtable", "notion", "sharepoint"} <= set(PROSE_FIELD_TYPES)
    assert set(PROSE_FIELD_TYPES) <= APPLICATION_TYPES
    assert set(PROSE_FIELD_TYPES) & set(NO_PROSE) == set()
    assert [t for t, kinds in PROSE_FIELD_TYPES.items() if not kinds] == []


def test_a_connector_gives_its_field_types_or_what_it_lacks_is_recorded():
    """One that tags by field type has a ``supplied_tags`` hook; one that cannot yet says what
    is missing, and a hook added later must take it off the list."""
    hooked = {t for t in PROSE_FIELD_TYPES if descriptor(t).supplied_tags is not None}
    assert hooked & set(FIELD_TYPE_NOT_GIVEN) == set()
    assert set(PROSE_FIELD_TYPES) - hooked - set(FIELD_TYPE_NOT_GIVEN) == set()
    assert set(FIELD_TYPE_NOT_GIVEN) <= set(PROSE_FIELD_TYPES)
    assert [t for t, missing in FIELD_TYPE_NOT_GIVEN.items() if not missing] == []


def test_an_application_that_declares_nothing_is_named():
    assert set(_undeclared(frozenset({"dynamodb"}), frozenset({"wikidata"}))) == {
        "dynamodb",
        "wikidata",
    }


# ------------------------------------------------------------------------- the columns


def _wrappers(source_type: str) -> tuple[Mapping[str, tuple[str, ...]], Schema]:
    from provisa.sources.source_descriptor import PROSE

    recorded = json.loads((FIXTURES / "app_schemas" / "wrappers.json").read_text())
    return PROSE[source_type], recorded[source_type]


def _quickbooks() -> tuple[Mapping[str, tuple[str, ...]], Schema]:
    from provisa.compiler.naming import apply_sql_name
    from provisa.quickbooks.entities import ENTITIES, PROSE, columns_of

    prose = {entity: tuple(map(apply_sql_name, fields)) for entity, fields in PROSE.items()}
    return prose, {e.name: {c.name: c.type.value for c in columns_of(e)} for e in ENTITIES.values()}


def _powerbi() -> tuple[Mapping[str, tuple[str, ...]], Schema]:
    from provisa.powerbi.scan import PROSE, TABLES

    # The served row models' Python types, as the engine holds them.
    engine_type = {"str": "varchar", "bool": "boolean", "datetime": "timestamp"}
    return PROSE, {
        table: {name: engine_type[kind] for name, kind in columns}
        for table, (columns, _key) in TABLES.items()
    }


def _mail() -> tuple[Mapping[str, tuple[str, ...]], Schema]:
    from provisa.core.canonical_mail import PROSE, TABLES, ir_columns

    return PROSE, {table: dict(ir_columns(table)) for table in TABLES}


def _salesforce() -> tuple[Mapping[str, tuple[str, ...]], Schema]:
    from provisa.federation.salesforce import PROSE
    from tests.salesforce_double import SOBJECTS

    text = {"string", "textarea", "combobox"}
    return PROSE, {
        sobject: {name: "text" if kind in text else kind for name, kind in fields.items()}
        for sobject, fields in SOBJECTS.items()
    }


def _servicenow() -> tuple[Mapping[str, tuple[str, ...]], Schema]:
    from provisa.federation.servicenow import PROSE
    from tests.unit.test_servicenow_prose_by_default import COLUMNS

    # u_reading is the double's table that gives a declared name to a column holding no text.
    return PROSE, {t: dict(columns) for t, columns in COLUMNS.items() if t != "u_reading"}


def _jira() -> tuple[Mapping[str, tuple[str, ...]], Schema]:
    from provisa.federation.jira import PROSE_FIELDS
    from tests.unit.test_jira_prose_by_default import FIELDS

    return {EVERY: tuple(PROSE_FIELDS)}, {"form": {f[0]: f[3] for f in FIELDS}}


def _graphql(brand_id: str) -> tuple[Mapping[str, tuple[str, ...]], Schema]:
    from provisa.graphql_remote.mapper import _gql_to_column_type

    brand = GRAPHQL_BRANDS[brand_id]
    offered_types = {t["gql_type_name"] for t in brand.table_index(brand.namespace).values()}
    return brand.prose, {
        t["name"]: {f["name"]: _gql_to_column_type(f["type"]) for f in t["fields"]}
        for t in brand.schema()["types"]
        if t["name"] in offered_types and t.get("fields")
    }


def _spec_schema(spec: dict) -> Schema:
    found: dict[str, dict[str, str]] = {}
    for q in parse_spec(spec)[0]:
        columns = {c["name"]: c["type"] for c in _schema_to_columns(q.response_schema)}
        found.setdefault(q.returns_type or q.operation_id, {}).update(columns)
    return found


def _stripe() -> tuple[Mapping[str, tuple[str, ...]], Schema]:
    return OPENAPI_BRANDS["stripe"].prose, _spec_schema(OPENAPI_BRANDS["stripe"].spec())


def _openmetadata() -> tuple[Mapping[str, tuple[str, ...]], Schema]:
    recorded = FIXTURES / "catalog_brands" / "openmetadata_swagger.json.gz"
    return OPENAPI_BRANDS["openmetadata"].prose, _spec_schema(
        json.loads(gzip.decompress(recorded.read_bytes()))
    )


#: What each application that declares prose declares, and the schema that holds it.
DECLARED: dict[str, Callable[[], tuple[Mapping[str, tuple[str, ...]], Schema]]] = {
    **{
        t: lambda t=t: _wrappers(t)
        for t in ("clerk", "gravatar", "hubspot", "orb", "paddle", "slack")
    },
    **{b: lambda b=b: _graphql(b) for b in ("github", "gitlab", "shopify")},
    "google_workspace": _mail,
    "jira": _jira,
    "looker": lambda: (
        OPENAPI_BRANDS["looker"].prose,
        _spec_schema(OPENAPI_BRANDS["looker"].spec()),
    ),
    "microsoft_365": _mail,
    "openmetadata": _openmetadata,
    "powerbi": _powerbi,
    "quickbooks": _quickbooks,
    "salesforce": _salesforce,
    "servicenow": _servicenow,
    "stripe": _stripe,
}


def _not_held(prose: Mapping[str, tuple[str, ...]], schema: Schema) -> list[str]:
    """Each declared column ``schema`` does not have as text, as ``table.column``. One declared
    for every table is text on each that has it, and one table at least has it."""
    wrong = []
    for table, columns in prose.items():
        for column in columns:
            if table == EVERY:
                held = [t[column] for t in schema.values() if column in t]
            else:
                held = [schema[table][column]] if column in schema.get(table, {}) else []
            if not held or not all(is_text_type(kind) for kind in held):
                wrong.append(f"{table}.{column}")
    return wrong


def test_every_application_that_declares_prose_is_checked_against_a_schema():
    assert set(DECLARED) == (APPLICATION_TYPES | APPLICATION_BRANDS) - set(NO_PROSE) - set(
        PROSE_FIELD_TYPES
    )


@pytest.mark.parametrize("name", sorted(DECLARED))
def test_every_declared_column_is_a_text_column_of_the_applications_schema(name):
    prose, schema = DECLARED[name]()
    assert _not_held(prose, schema) == [], name


def test_a_declared_column_the_schema_does_not_have_is_named():
    schema = {"messages": {"text": "text", "ts": "timestamp"}, "files": {"text": "jsonb"}}
    declared = {EVERY: ("text", "body"), "messages": ("text", "ts"), "threads": ("text",)}
    assert _not_held(declared, schema) == ["*.text", "*.body", "messages.ts", "threads.text"]


def test_a_brand_that_ships_no_spec_declares_by_column_name_alone():
    """Its row types are its instance's to name, so none can be looked up."""
    for brand in OPENAPI_BRANDS.values():
        if not brand.ships_spec:
            assert set(brand.prose) <= {EVERY}, brand.id


# ------------------------------------------------------------------------- the field types


#: A table of each application whose prose is told by field type: each column's field type, as
#: the application names it, and the columns that are prose.
BY_FIELD_TYPE = {
    "airtable": (
        {
            "name": "singleLineText",
            "notes": "multilineText",
            "brief": "richText",
            "status": "singleSelect",
            "email": "email",
        },
        {"notes", "brief"},
    ),
    "notion": (
        {"name": "title", "summary": "rich_text", "stage": "select", "due": "date"},
        {"summary"},
    ),
    "sharepoint": (
        {"title": "Text", "comments": "Note", "category": "Choice", "modified": "DateTime"},
        {"comments"},
    ),
}


@pytest.mark.parametrize("source_type", sorted(BY_FIELD_TYPE))
def test_a_column_is_prose_by_the_field_type_its_application_gives(source_type):
    field_types, prose = BY_FIELD_TYPE[source_type]
    table = _table("customers_own", list(field_types))
    supplied = prose_by_field_type(table, field_types, PROSE_FIELD_TYPES[source_type])
    assert supplied.table == ()
    assert dict(supplied.columns) == {name: (PROSE_TAG,) for name in prose}


def test_a_field_type_is_matched_as_the_application_spells_it():
    """``note`` is not SharePoint's ``Note``: the application's own name is compared."""
    table = _table("list", ["comments"])
    given = {"comments": "note"}
    assert prose_by_field_type(table, given, PROSE_FIELD_TYPES["sharepoint"]).columns == {}


def test_a_column_with_no_field_type_given_is_refused_by_name():
    table = _table("list", ["title", "comments"])
    with pytest.raises(FieldTypeNotGiven, match="'comments'"):
        prose_by_field_type(table, {"title": "Text"}, PROSE_FIELD_TYPES["sharepoint"])


def test_a_tables_parameter_needs_no_field_type():
    table = _table("base", ["notes"])
    table.columns.append(
        Column(
            name="_nf_view",
            data_type="text",
            visible_to=[],
            native_filter_type="query_param",
            native_filter_required=False,
        )
    )
    supplied = prose_by_field_type(table, {"notes": "multilineText"}, PROSE_FIELD_TYPES["airtable"])
    assert dict(supplied.columns) == {"notes": (PROSE_TAG,)}


# ------------------------------------------------------------------------- the tags


def _table(table_name: str, columns: list[str], schema: str = "default") -> Table:
    return Table(
        source_id="app",
        domain_id="support",
        schema_name=schema,
        table_name=table_name,
        columns=[Column(name=name, data_type="text", visible_to=[]) for name in columns],
    )


def _tagged(source_type: str, table_name: str, columns: list[str]) -> set[str]:
    supplied = offered(source_type, _table(table_name, columns))
    assert set(supplied.columns.values()) <= {(PROSE_TAG,)}
    return set(supplied.columns)


def test_a_wrapped_applications_table_is_tagged_by_its_own_name():
    columns = ["ts", "text", "description"]
    assert _tagged("slack", "messages", columns) == {"text"}
    assert _tagged("slack", "usergroups", columns) == {"description"}
    assert _tagged("slack", "files", columns) == set()


def test_a_quickbooks_table_is_tagged_by_the_names_it_serves():
    columns = ["id", "doc_number", "private_note", "customer_memo"]
    assert _tagged("quickbooks", "invoice", columns) == {"private_note"}
    assert _tagged("quickbooks", "Invoice", columns) == {"private_note"}
    item = ["id", "name", "description", "purchase_desc"]
    assert _tagged("quickbooks", "item", item) == {"description", "purchase_desc"}


GITHUB = {"type": "graphql_remote", "federation_hints": {"brand": "github", "namespace": "gh"}}
STRIPE_BY_PATH = {"type": "openapi", "path": "brand:stripe"}  # as a configuration names it
OPENMETADATA = {
    "type": "openapi",
    "path": "https://om.acme.test/swagger.json",
    "federation_hints": {"brand": "openmetadata"},
}
OWN_API = {"type": "openapi", "path": "https://api.acme.test/openapi.json"}
OWN_GRAPHQL = {"type": "graphql_remote", "federation_hints": {"namespace": "gh"}}

ISSUE = ["id", "title", "body", "body_text", "body_html", "url"]

#: A source's row, a table of it, its columns, and those registering it tags.
REGISTERED = {
    "github_issues": (GITHUB, "gh__repository_issues", ISSUE, {"title", "body_text"}),
    "github_under_another_namespace": (
        {**GITHUB, "federation_hints": {"brand": "github", "namespace": "code"}},
        "code__repository_issues",
        ISSUE,
        {"title", "body_text"},
    ),
    "github_licenses": (GITHUB, "gh__license", ["name", "body", "title"], {"body"}),
    "stripe_invoices": (
        STRIPE_BY_PATH,
        "get_invoices",
        ["id", "number", "description", "footer", "memo"],
        {"description", "footer"},
    ),
    "stripe_by_operation_id": (
        STRIPE_BY_PATH,
        "GetCreditNotes",
        ["id", "reason", "memo"],
        {"memo"},
    ),
    "openmetadata_tables": (
        OPENMETADATA,
        "listTables",
        ["id", "name", "description"],
        {"description"},
    ),
    "an_openapi_source_of_no_brand": (OWN_API, "listTables", ["id", "description"], set()),
    "a_graphql_source_of_no_brand": (OWN_GRAPHQL, "gh__repository_issues", ISSUE, set()),
}


@pytest.mark.parametrize("case", sorted(REGISTERED))
async def test_registering_a_branded_sources_table_tags_its_declared_columns(case, control_plane):
    row, table_name, columns, prose = REGISTERED[case]
    table = _table(table_name, columns, "graphql" if "graphql" in row["type"] else "openapi")
    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(sources).values(id="app", cache_ttl=300, **row))
        await conn.execute_core(insert(domains).values(id="support"))
        shown = await offered_by(conn, row["type"], table)  # before it is registered
        await table_repo.upsert(conn, table)
        tagged = (
            await conn.execute_core(
                select(tag_assignments.c.column_name, tag_assignments.c.tag_origin).where(
                    tag_assignments.c.base_tag_id == PROSE_TAG
                )
            )
        ).fetchall()
    assert dict(shown.columns) == {name: (PROSE_TAG,) for name in prose}
    assert {(r.column_name, r.tag_origin) for r in tagged} == {(name, SOURCE) for name in prose}


async def test_a_tables_parameter_is_not_tagged(control_plane):
    """An argument of a read may have a prose column's name (Stripe's own ``description``)."""
    table = _table("get_invoices", ["id", "footer"], "openapi")
    table.columns.append(
        Column(
            name="_nf_description",
            data_type="text",
            visible_to=[],
            native_filter_type="query_param",
            native_filter_required=False,
        )
    )
    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(sources).values(id="app", cache_ttl=300, **STRIPE_BY_PATH))
        assert set((await offered_by(conn, "openapi", table)).columns) == {"footer"}


def test_the_names_declared_for_github_are_the_names_its_tables_are_registered_with():
    from provisa.compiler.naming import apply_sql_name

    table = map_table(GRAPHQL_BRANDS["github"], "gh", "app", "", "gh__repository_issues")
    assert set(ISSUE) <= {apply_sql_name(c["name"]) for c in table["columns"]}
