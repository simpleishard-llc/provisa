# Copyright (c) 2026 Kenneth Stott
# Canary: 9a3c7e15-2d48-4b6f-8e01-b5f4d2a9c763
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2495: a BI model's tables propose their backing tables, its relationships propose
relationships between the registered tables behind them, its measures propose metrics and its
descriptions propose glossary terms; what cannot be read exactly proposes nothing, with why."""

# Requirements: REQ-2495
from __future__ import annotations

import pytest

from provisa.discovery.bi_model import (
    Backing,
    BIColumn,
    BIMeasure,
    BIModel,
    BIRelationship,
    BITable,
    RegisteredSource,
    RegisteredTable,
    propose,
)

SALES_DB = RegisteredSource("salesdb", "SQL.contoso.com", "SalesDB")
OTHER = RegisteredSource("other", "pg.contoso.com", "SalesDB")
SALES = RegisteredTable(
    11, "salesdb", "dbo", "sales", "sales", frozenset({"order_id", "customer_id", "amount"})
)
CUSTOMERS = RegisteredTable(
    12, "salesdb", "dbo", "customers", "customers", frozenset({"id", "name"})
)


def _model(**over: object) -> BIModel:
    sales = BITable(
        "Sales",
        "One row per order line",
        (
            BIColumn("CustomerKey", "Int64", "The customer who placed the order", "customer_id"),
            BIColumn("Amount", "Decimal", None, "amount"),
        ),
        Backing("Sql.Database", "sql.contoso.com", "SalesDB", "dbo", "Sales"),
    )
    customers = BITable(
        "Customers",
        None,
        (BIColumn("CustomerKey", "Int64", None, "id"),),
        Backing("Sql.Database", "sql.contoso.com", "SalesDB", "dbo", "Customers"),
    )
    targets = BITable("Targets", None, (), None, "its source expression names no database table")
    fields: dict[str, object] = {
        "source_id": "pbi",
        "name": "Sales Model",
        "tables": (sales, customers, targets),
        "relationships": (
            BIRelationship("Sales", "CustomerKey", "Customers", "CustomerKey", "many-to-one", "r1"),
        ),
        "measures": (
            BIMeasure("Total Revenue", "Sales", "SUM(Sales[Amount])", "dax", "All revenue"),
            BIMeasure("Order Count", "Sales", "COUNTROWS('Sales')", "dax"),
            BIMeasure("Customers", "Sales", "DISTINCTCOUNT(Sales[CustomerKey])", "dax"),
            BIMeasure("Revenue YoY", "Sales", "DIVIDE([Total Revenue], 2)", "dax"),
        ),
    }
    fields.update(over)
    return BIModel(**fields)  # type: ignore[arg-type]


def test_relationship_sales_to_customers_proposed_between_registered_tables() -> None:
    got = propose(_model(), [SALES_DB, OTHER], [SALES, CUSTOMERS])
    (rel,) = got.relationships
    assert (rel.source_table_id, rel.source_column, rel.target_table_id, rel.target_column) == (
        11,
        "customer_id",
        12,
        "id",
    )
    assert rel.cardinality == "many-to-one"
    assert got.unresolved == ()


def test_metric_total_revenue_proposed_as_its_sql_aggregate() -> None:
    metrics = {m.name: m for m in propose(_model(), [SALES_DB], [SALES, CUSTOMERS]).metrics}
    assert metrics["Total Revenue"].expression == "SUM(sales.amount)"
    assert metrics["Total Revenue"].table_id == 11
    assert metrics["Total Revenue"].definition == "SUM(Sales[Amount])"
    assert metrics["Order Count"].expression == "COUNT(*)"
    assert metrics["Customers"].expression == "COUNT(DISTINCT sales.customer_id)"


def test_a_measure_not_read_exactly_proposes_no_expression() -> None:
    metrics = {m.name: m for m in propose(_model(), [SALES_DB], [SALES, CUSTOMERS]).metrics}
    yoy = metrics["Revenue YoY"]
    assert yoy.expression is None and yoy.table_id is None
    assert yoy.unresolved == "only one aggregate of one column, or a count of rows, is read exactly"


def test_tables_propose_their_backing_tables_and_sources() -> None:
    tables = {t.name: t for t in propose(_model(), [SALES_DB], [SALES]).tables}
    assert (tables["Sales"].source_id, tables["Sales"].table_id) == ("salesdb", 11)
    # Customers' database is registered, its table not yet: proposed for registration.
    assert (tables["Customers"].source_id, tables["Customers"].table_id) == ("salesdb", None)
    assert tables["Customers"].unresolved is None
    assert tables["Targets"].unresolved == "its source expression names no database table"


def test_a_database_no_registered_source_reaches_is_said() -> None:
    tables = {t.name: t for t in propose(_model(), [OTHER], []).tables}
    assert tables["Sales"].source_id is None
    assert (
        tables["Sales"].unresolved == "no one registered source reaches SalesDB on sql.contoso.com"
    )


def test_a_relationship_to_an_unregistered_table_proposes_nothing() -> None:
    got = propose(_model(), [SALES_DB], [SALES])
    assert got.relationships == ()
    (why,) = got.unresolved
    assert why.reason == "Customers is backed by no registered table"


def test_a_column_the_backing_table_lacks_proposes_nothing() -> None:
    narrow = RegisteredTable(12, "salesdb", "dbo", "customers", "customers", frozenset({"name"}))
    (why,) = propose(_model(), [SALES_DB], [SALES, narrow]).unresolved
    assert why.reason == "dbo.customers has no column id"


def test_many_to_many_is_not_proposed() -> None:
    model = _model(
        relationships=(
            BIRelationship("Sales", "CustomerKey", "Customers", "CustomerKey", "many-to-many"),
        )
    )
    (why,) = propose(model, [SALES_DB], [SALES, CUSTOMERS]).unresolved
    assert "junction" in why.reason


def test_descriptions_propose_glossary_terms() -> None:
    terms = {(t.of, t.name): t.definition for t in propose(_model(), [], []).terms}
    assert terms == {
        ("table", "Sales"): "One row per order line",
        ("column", "CustomerKey"): "The customer who placed the order",
        ("measure", "Total Revenue"): "All revenue",
    }


def test_a_relationship_with_no_cardinality_must_be_unresolved() -> None:
    with pytest.raises(ValueError, match="no cardinality is unresolved"):
        BIRelationship("Sales", "CustomerKey", "Customers", "CustomerKey", None)
    held = BIRelationship(
        "Sales", "CustomerKey", "Customers", "CustomerKey", None, unresolved="the tool stated none"
    )
    assert held.unresolved == "the tool stated none"
