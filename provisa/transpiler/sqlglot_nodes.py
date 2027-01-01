# Copyright (c) 2026 Kenneth Stott
# Canary: 5f7789f4-d9ac-40fa-b541-b0febede2960
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Provisa's own sqlglot expression classes, in one module (REQ-2242).

sqlglot's compiled build (sqlglot[c]) refuses an interpreted subclass of its compiled expression
classes, and of its traits (Binary, Func, Predicate) entirely: this module is compiled with
sqlglot's modules in one mypyc build (scripts/build_sqlglot_compiled.py), so each class is a
compiled subclass. On sqlglot's plain build it is plain Python, as every other module. It imports
only sqlglot; each class is named by the module that writes or reads it, which imports it from
here."""

# Requirements: REQ-2242

from __future__ import annotations

from typing import ClassVar

from sqlglot import exp

# provisa.cypher.sql_to_cypher_helpers


class CypherText(exp.Expression):
    """Cypher already written for one part of an expression (a pattern predicate, a list, a
    junction's property): set in the tree in that part's place, and written as it is."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True}


# provisa.federation.duckdb_extensions


class LoadExtension(exp.Expression):
    """DuckDB's ``LOAD <extension> [FROM <repository>]`` (``this`` and ``repository``, identifier
    nodes), which SQLGlot reads only as a Command."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "repository": False}


# provisa.federation.result_sink


class DuckDBCopy(exp.Expression):
    """DuckDB's ``COPY (statement) TO '<file>' (<options>)``: ``this`` the statement
    (:class:`Statement`), ``file`` the string it is written to, ``options`` the COPY
    options (``exp.CopyParameter``). SQLGlot writes DuckDB's options only as ``WITH (...)``."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "file": True, "options": True}


class ServerParameter(exp.Expression):
    """A ClickHouse server-side query parameter named by its author, written ``{name:Type}``:
    ``this`` the name, ``kind`` the ClickHouse type. SQLGlot reads ``{name:Type}`` as a
    placeholder, which the one render binds by number; this one is bound by its name."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "kind": True}


# provisa.federation.clickhouse_runtime


class StatementSettings(exp.Expression):
    """A ClickHouse statement whose own node takes no SETTINGS clause (DDL, a mutation),
    written with settings after it: ``this`` the statement (:class:`Statement`), ``expressions``
    the settings (``name = value``)."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "expressions": True}


# provisa.transpiler.bind_style


class Statement(exp.Expression):
    """A whole statement inside a wrapper, written as it is written at the root (its own
    preprocessing, and on Trino its routine definitions ahead of it)."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True}


class Form(exp.Expression):
    """A column read through a form authored over ``{col}`` (a driver's in-database cast,
    ``ir_types.landing_form``): ``form`` is the text, ``this`` the column node it is written
    around."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "form": True}


class FactoredAlias(exp.TableAlias):
    """A subquery factoring's name and column list, written ``name (c0, c1)`` as the drivers'
    factored selects write it."""


class BareIdentifier(exp.Identifier):
    """A name a driver's wrapper writes as it is, never quoted (the factored selects' relation
    and column names), whatever the statement's own identifiers are written as."""


class ResultProperty(exp.Property):
    """A Trino table property written ``name = value``, as the CTAS redirect writes it."""


class ExecuteImmediate(exp.Expression):
    """Trino's ``EXECUTE IMMEDIATE '<statement>' USING <values>``: ``this`` is the statement
    (:class:`Statement`), its parameters written ``?`` and its values as literals."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True}


class Explained(exp.Expression):
    """A statement run as the engine's EXPLAIN of it: ``prefix`` is the dialect's EXPLAIN text
    (``explain.explain_prefix``), ``this`` the statement (:class:`Statement`), ``analyze`` whether
    the EXPLAIN runs it (EXPLAIN ANALYZE)."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "prefix": True, "analyze": True}


# provisa.transpiler.catalog_writers


class ObjectOperation(exp.Expression):
    """A Snowflake operation (``verb``, a key of catalog_writers.OBJECT_OPERATIONS) on one object
    (``this``, its table node)."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "verb": True}


# provisa.transpiler.procedure_call


class ProcedureInvocation(exp.Expression):
    """A stored procedure's call (REQ-205): its table node (``this``), its arguments, and the form
    it is written in: ``call``, ``exec`` or ``block``."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "expressions": False, "form": True}


class ProcedureBatch(exp.Expression):
    """A T-SQL batch around a procedure's invocation (``this``): the variables of its OUTPUT
    parameters ``declared``, those that take a value ``held``, and all of them ``read`` after."""

    arg_types: ClassVar[dict[str, bool]] = {
        "this": True,
        "declared": True,
        "held": False,
        "read": True,
    }


# provisa.transpiler.pg_forms_geometric


class RoutinesHead(exp.Expression):
    """A Trino statement (``this``) written after the routine definitions it calls (WITH FUNCTION
    ...): the writer node at the root of an engine's physical tree. Its head is computed from its
    own subtree when it is written, so a step that changes the statement changes its head."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True}


# provisa.transpiler.pg_syntax


class NegativeInnerProduct(exp.Expression, exp.Binary):  # REQ-423
    """pgvector's ``a <#> b``."""


# provisa.transpiler.semantic_dialect


class ContainedByOrEqual(exp.Expression, exp.Binary, exp.Predicate):  # REQ-2171
    """PostgreSQL's ``a <<= b``: an address within or equal to a network."""


class ContainsOrEqual(exp.Expression, exp.Binary, exp.Predicate):  # REQ-2171
    """PostgreSQL's ``a >>= b``: a network containing or equal to an address."""


class DialectForm(exp.Expression):
    """A dialect's own form SQLGlot cannot write (a JSON_TABLE, a regex pick, a stored value's
    arithmetic): its text with ``{name}`` holes, each an argument node held under its alias, and
    the dialect (and whether it quotes every identifier) its arguments are written in. The text is
    written once, at emission (REQ-913: writer)."""

    arg_types: ClassVar[dict[str, bool]] = {
        "this": True,
        "expressions": True,
        "dialect": True,
        "identify": True,
    }


# provisa.transpiler.xml_syntax


class XmlParse(exp.Expression, exp.Func):
    """XMLPARSE({DOCUMENT | CONTENT} value [{PRESERVE | STRIP} WHITESPACE])."""

    _sql_names: ClassVar[list[str]] = ["XMLPARSE"]
    arg_types: ClassVar[dict[str, bool]] = {"this": True, "document": True, "whitespace": False}


class XmlPi(exp.Expression, exp.Func):
    """XMLPI(NAME target [, value])."""

    _sql_names: ClassVar[list[str]] = ["XMLPI"]
    arg_types: ClassVar[dict[str, bool]] = {"this": True, "expression": False}


class XmlRoot(exp.Expression, exp.Func):
    """XMLROOT(value, VERSION {expression | NO VALUE} [, STANDALONE {YES | NO | NO VALUE}])."""

    _sql_names: ClassVar[list[str]] = ["XMLROOT"]
    arg_types: ClassVar[dict[str, bool]] = {"this": True, "version": False, "standalone": False}


class XmlSerialize(exp.Expression, exp.Func):
    """XMLSERIALIZE({DOCUMENT | CONTENT} value AS type [[NO] INDENT])."""

    _sql_names: ClassVar[list[str]] = ["XMLSERIALIZE"]
    arg_types: ClassVar[dict[str, bool]] = {
        "this": True,
        "document": True,
        "to": True,
        "indent": False,
    }


class XmlExists(exp.Expression, exp.Func):
    """XMLEXISTS(path PASSING [BY {REF | VALUE}] value [BY {REF | VALUE}])."""

    _sql_names: ClassVar[list[str]] = ["XMLEXISTS"]
    arg_types: ClassVar[dict[str, bool]] = {"this": True, "expression": True}


# provisa.transpiler.graph_table (REQ-2515: SQL/PGQ, ISO/IEC 9075-16)


class GraphTable(exp.Expression):
    """``GRAPH_TABLE (graph MATCH pattern, ... [WHERE condition] COLUMNS (...))``: ``this`` the
    graph's name (:class:`GraphName`), ``expressions`` its path patterns (:class:`GraphPath`),
    ``columns`` what it answers. An item of FROM; written out as joins by provisa.gql.pgq before a
    statement is governed."""

    arg_types: ClassVar[dict[str, bool]] = {
        "this": True,
        "expressions": True,
        "where": False,
        "columns": True,
    }


class GraphName(exp.Expression):
    """A property graph's name, with its schema (``db``) where one is written. It is no table
    reference: nothing that reads a statement's tables reads it."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "db": False}


class GraphPath(exp.Expression):
    """One path pattern: ``expressions`` its nodes and edges in turn, a node first and last."""

    arg_types: ClassVar[dict[str, bool]] = {"expressions": True}


class GraphNode(exp.Expression):
    """``(variable IS label WHERE condition)``, each part optional."""

    arg_types: ClassVar[dict[str, bool]] = {"this": False, "label": False, "where": False}


class GraphEdge(exp.Expression):
    """``-[variable IS label WHERE condition]->``: ``direction`` is RIGHT, LEFT or ANY (a Var)."""

    arg_types: ClassVar[dict[str, bool]] = {
        "this": False,
        "label": False,
        "where": False,
        "direction": True,
    }


class GraphLabel(exp.Expression):
    """One label: ``expressions`` the identifiers of its name, its domain's first where one is
    written; none for ``%``, any label."""

    arg_types: ClassVar[dict[str, bool]] = {"expressions": False}


class GraphLabelOr(exp.Expression):
    """``a|b``: any one of its labels (:class:`GraphLabel`)."""

    arg_types: ClassVar[dict[str, bool]] = {"expressions": True}


class GraphLabelAnd(exp.Expression):
    """``a&b``: every one of its label expressions."""

    arg_types: ClassVar[dict[str, bool]] = {"expressions": True}


class GraphLabelNot(exp.Expression):
    """``!a``: an element the label expression ``this`` does not hold of."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True}


# provisa.transpiler.property_graph


class CreatePropertyGraph(exp.Expression):
    """``CREATE PROPERTY GRAPH name VERTEX TABLES (...) EDGE TABLES (...)``: ``this`` its name
    (:class:`GraphName`), ``vertices`` and ``edges`` its tables (:class:`GraphElementTable`)."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "vertices": True, "edges": False}


class DropPropertyGraph(exp.Expression):
    """``DROP PROPERTY GRAPH [IF EXISTS] name``."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "exists": False}


class GraphElementTable(exp.Expression):
    """One table of a property graph's declaration: ``this`` the table (an ``exp.Table`` with no
    alias), ``alias`` the identifier it is known by in the graph where AS gives one, ``key`` the
    identifiers of its KEY, ``labels`` its :class:`GraphLabelClause`; an edge table's ``source`` and
    ``destination`` (:class:`GraphEdgeEnd`)."""

    arg_types: ClassVar[dict[str, bool]] = {
        "this": True,
        "alias": False,
        "key": False,
        "source": False,
        "destination": False,
        "labels": False,
    }


class GraphEdgeEnd(exp.Expression):
    """An end of an edge table: ``this`` the identifier of the vertex table it is at; ``key`` the
    edge table's columns that hold ``references``, that vertex table's. Neither where the
    declaration leaves them to the one relationship between the two."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "key": False, "references": False}


class GraphLabelClause(exp.Expression):
    """``LABEL name`` and what it holds: ``this`` the label's identifier, none for the label a table
    has by default, its own name; ``properties`` a :class:`GraphProperties`, none where the clause
    writes none."""

    arg_types: ClassVar[dict[str, bool]] = {"this": False, "properties": False}


class GraphProperties(exp.Expression):
    """``PROPERTIES (...)``: ``expressions`` each a column or an ``exp.Alias`` of an expression;
    empty for NO PROPERTIES. ``columns`` true for ALL COLUMNS, less the identifiers ``exclude``."""

    arg_types: ClassVar[dict[str, bool]] = {
        "expressions": False,
        "columns": False,
        "exclude": False,
    }


# provisa.transpiler.json_standard


class SqlJsonCall(exp.Expression, exp.Func):
    """One of the SQL standard's JSON query functions (REQ-2320): ``f(this, path [PASSING ...]
    [RETURNING to] [wrapper] [quotes] [... ON EMPTY] [... ON ERROR])``. ``passing`` holds an Alias
    per variable; ``wrapper``, ``quotes`` and a behaviour that is no DEFAULT are Vars of the words
    the statement wrote."""

    is_var_len_args = False
    arg_types: ClassVar[dict[str, bool]] = {
        "this": True,
        "path": True,
        "passing": False,
        "to": False,
        "wrapper": False,
        "quotes": False,
        "on_empty": False,
        "on_error": False,
    }


class SqlJsonValue(SqlJsonCall):
    """JSON_VALUE: the one scalar a path reads, typed."""

    _sql_names: ClassVar[list[str]] = ["JSON_VALUE"]


class SqlJsonQuery(SqlJsonCall):
    """JSON_QUERY: what a path reads, as JSON."""

    _sql_names: ClassVar[list[str]] = ["JSON_QUERY"]


class SqlJsonExists(SqlJsonCall):
    """JSON_EXISTS: whether a path reads anything."""

    _sql_names: ClassVar[list[str]] = ["JSON_EXISTS"]
