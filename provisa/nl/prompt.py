# Copyright (c) 2026 Kenneth Stott
# Canary: 7a06ff66-0973-4905-99ec-758d32701f9d
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""LLM prompt builder for NL → query generation (Phase AV, REQ-355).

Each target language gets a distinct system prompt with:
  - Role-scoped GraphQL SDL as schema context
  - Target-specific instructions (dialect, patterns)
  - Prior compiler error for self-correction on retry
"""

# Requirements: REQ-355, REQ-356, REQ-358, REQ-2427, REQ-2473

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from provisa.nl.declined import RETRY, how_to_decline
from provisa.nl.sql_group_by import GROUP_BY_GUIDANCE, PIVOT_GUIDANCE

if TYPE_CHECKING:
    from collections.abc import Collection

    from provisa.nl.context_terms import QuestionContext, ReadTerm, TermTable

NlTarget = Literal["cypher", "graphql", "sql", "grpc", "jsonapi", "openapi"]

#: REQ-355: when a table that needs a value is read, said to every language's writer.
NEEDS_A_VALUE = (
    "A table that needs a value returns rows only for that value: read it only when the question "
    "states the value or a registered relationship to the table supplies it, and otherwise read "
    "another table that lists such rows."
)

#: REQ-2427, THE COLUMNS OF AN ANSWER: what an answer shows is the role's rights and the question's
#: words, never the model's choice. The schema each prompt carries lists what the role is served.
EVERY_COLUMN: dict[NlTarget, str] = {
    "sql": (
        "Columns: when the question names no columns of what it asks for, select every column the "
        "schema lists for that table, in its order, and never leave one out or choose among "
        "them. When it names columns, select those. An aggregate or a grouping selects only what "
        "it groups by and computes."
    ),
    "graphql": (
        "Fields: when the question names no fields of what it asks for, select every field the "
        "SDL lists on that type, in its order, and never leave one out or choose among them: "
        "each scalar field, and each nested record with all of its own fields. Leave out only "
        "the fields whose names begin with an underscore, and a relationship to another type "
        "the question does not ask for. When it names fields, select those. An aggregate or a "
        "grouping selects only what it groups by and computes."
    ),
    "cypher": (
        "Properties: when the question names no properties of what it asks for, return every "
        "property the schema lists for that node, each by name and in its order, and never leave "
        "one out or choose among them; leave out only those whose names begin with an "
        "underscore. When it names properties, return those. An aggregate or a grouping returns "
        "only what it groups by and computes."
    ),
}

_TARGET_INSTRUCTIONS: dict[NlTarget, str] = {
    "cypher": (
        "Generate a read-only Cypher query (no CREATE, MERGE, SET, DELETE, DETACH, REMOVE).\n"
        "Use MATCH/OPTIONAL MATCH/WHERE/WITH/RETURN/ORDER BY/SKIP/LIMIT only.\n"
        "Name every reference: give every node its label, e.g. (o:Shop:Orders), and "  # REQ-2376
        "every relationship its type, e.g. -[r:PLACED_BY]->; a node may be written bare only as a "
        "variable a labelled node binds earlier. Never write (n), (), --, -->, -[r]- or -[*]-.\n"
        "Variable-length paths name their relationship types and have an explicit upper bound "
        "(e.g. -[:KNOWS*1..5]-), between labelled nodes.\n"
        "Use ONLY the node labels and relationship types listed in the GRAPH SCHEMA block below — "
        "do not invent or guess labels.\n"
        "For aggregations like COUNT, use WITH + RETURN.\n"
        f"{NEEDS_A_VALUE} Such a table's root field in the SDL has a required argument "
        "other than `by`.\n"
        f"{EVERY_COLUMN['cypher']}\n"
        "Return only the Cypher query — no explanation, no markdown fences."
    ),
    "graphql": (
        "Generate a GraphQL query (read-only, no mutations or subscriptions).\n"
        "Use only fields and types present in the schema SDL below.\n"
        f"{EVERY_COLUMN['graphql']}\n"
        "The query must select exactly ONE root field — one question is one query. When the "
        "question spans two tables, reach the second through a nested relationship field on the "
        "first, or group/aggregate over the relationship; never list two tables side by side as "
        "separate root fields.\n"
        "A type can be followed only through the relationship fields listed on its type in the "
        "SDL; a relationship declared on one type is not a field of the other. Choose as the root "
        "the type from which every table the question needs is reachable through those fields: "
        "that is often the table linking the others (e.g. an assignment linking an employee to a "
        "breed), not the first table the question names.\n"
        f"{NEEDS_A_VALUE} Such a table's root field has a required argument other than `by`.\n"
        "Always wrap the query with a named operation: query SomeCamelCaseName { ... } "
        "where the name is a concise CamelCase slug of the question (e.g. UsersWithInquiryCount).\n"
        "GROUP BY and aggregations (COUNT, SUM, AVG, MIN, MAX) ARE supported, but not via bare "
        "SQL-style syntax — every aggregatable type exposes two extra root query fields "
        "alongside its plain list field (look for them in the schema SDL below, spelled either "
        "<type>_aggregate/<type>_group_by or <Type>Aggregate/<Type>GroupBy depending on the "
        "schema's naming convention):\n"
        "  - <type>_aggregate(where: ...): { aggregate { count sum { ... } avg { ... } min { ... } "
        "max { ... } } nodes { ... } } — use this for a single aggregate over the whole set "
        "(the question has no 'by <dimension>' / 'per <dimension>' phrase).\n"
        "  - <type>_group_by(by: [...], where: ..., having: ..., order_by: ..., limit: ...): "
        "[{ groupKey aggregate { count sum { ... } avg { ... } min { ... } max { ... } } "
        "nodes { ... } }] — use this whenever the question groups/aggregates 'by' or 'per' a "
        "dimension. `by` takes the grouping column(s) as an enum list. Each returned row's "
        "`groupKey` is the JSON group key; `aggregate` holds the measure(s); `nodes` is the full "
        "list of underlying rows in that group — request nested relationship fields under `nodes` "
        "(e.g. nodes { pet { id name } }) to get 'details' alongside the aggregate, instead of "
        "trying to flatten or dedupe anything yourself. There is no separate DISTINCT concept — "
        "`nodes` already lists every row belonging to the group.\n"
        "Example — question: 'count of inquiries by user, with pet details':\n"
        "  query InquiriesCountByUser {\n"
        "    inquiries_group_by(by: [userId]) {\n"
        "      groupKey\n"
        "      aggregate { count }\n"
        "      nodes { id pet { id name species } }\n"
        "    }\n"
        "  }\n"
        "GraphQL computes nothing between two of its results: no ratio, share, difference or "
        "rank of aggregates, and no aggregate of a type with neither an _aggregate nor a _group_by "
        "field in the schema below.\n"
        "Return only the GraphQL query — no explanation, no markdown fences, and no reasoning "
        "before or after it: if you reconsider, return only the corrected query."
    ),
    "sql": (
        "Generate a read-only SQL SELECT statement.\n"
        "Use the GraphQL type names from the schema SDL exactly as the SQL table names "
        "(e.g. if the SDL defines 'type ps_users', the SQL table name is ps_users).\n"
        "Do NOT prefix table names with any schema or catalog (no 'public.', no catalog qualifiers).\n"
        "Use only tables and columns present in the schema SDL below.\n"
        f"{EVERY_COLUMN['sql']}\n"
        "Do not use vendor-specific syntax; write standard SQL (postgres dialect).\n"
        f"{GROUP_BY_GUIDANCE}\n"
        f"{PIVOT_GUIDANCE}\n"
        "Return only the SQL statement — no explanation, no markdown fences."
    ),
}


def format_entities(entities: list, table_roles: dict[str, str] | None = None) -> str:  # REQ-464
    """Render a list of SchemaEntity into a compact exact-name reference block.

    ``table_roles`` (table name → "fact" | "dimension") tags each table with its
    star-schema role, and metric entities render as a METRICS section with the
    semantic addressing form, so the model sees the star shape (REQ-1319, REQ-1320).
    """
    if not entities:
        return ""
    roles = table_roles or {}
    tables: dict[str, list[str]] = {}
    metrics: list = []
    for e in entities:
        if e.kind == "table":
            tables.setdefault(e.exact_name, [])
        elif e.kind == "field" and e.parent:
            tables.setdefault(e.parent, []).append(e.exact_name)
        elif e.kind == "metric":
            metrics.append(e)
    lines = ["EXACT SCHEMA NAMES (use these verbatim — do not guess or alter case):"]
    for table, fields in tables.items():
        field_list = ", ".join(fields) if fields else "(no fields matched)"
        role_tag = f" [{roles[table]}]" if table in roles else ""
        lines.append(f"  table: {table}{role_tag}  fields: {field_list}")
    if metrics:
        lines.append(
            "METRICS (governed aggregates — query as: "
            "SELECT <dimensions>, value FROM metrics.<name> GROUP BY <dimensions>):"
        )
        for m in metrics:
            desc = f" — {m.description}" if m.description else ""
            lines.append(f"  metric: {m.exact_name}{desc}")
    return "\n".join(lines)


#: The most tables named for a term, and the most columns of each: a common word can be held by many.
_TERM_TABLES = 6
_TERM_COLUMNS = 6

_TERMS_HEADING = (
    "BUSINESS TERMS (what this organization means by the question's words). Where the question "
    "uses a term, apply its definition and read the data that carries it. A governed metric that "
    "answers the question is used before any of them. The tables of one term are alternatives: "
    "read only those the question needs. Ignore a term the question does not mean."
)


def format_context(
    context: QuestionContext, target: str, types: Collection[str] | None = None
) -> str:  # REQ-2473
    """The terms and cited passages a question is read with, naming tables as ``target`` writes
    them; empty when there are none. ``types``: the tables (type names) the prompt's schema lists,
    the only ones named; None names every one."""

    def tables(held: Collection[TermTable]) -> str:
        shown = [t for t in held if target in t.names and (types is None or t.type_name in types)]
        named = []
        for t in shown[:_TERM_TABLES]:
            columns = t.columns[target][:_TERM_COLUMNS]
            named.append(t.names[target] + (f" ({', '.join(columns)})" if columns else ""))
        return ", ".join(named)

    def lines(term: ReadTerm, indent: str) -> list[str]:
        mark = "" if term.status == "approved" else " [proposed, not yet approved]"
        meaning = f": {term.definition}" if term.definition else ""
        out = [f"{indent}- {term.name}{mark}{meaning}"]
        for name, definition in term.synonyms:
            out.append(f"{indent}  same as {name}" + (f": {definition}" if definition else ""))
        if golden := tables(term.golden):
            out.append(f"{indent}  golden record table, one row for each: {golden}")
        if carried := tables(term.tables):
            out.append(f"{indent}  {'its sources' if golden else 'data'}: {carried}")
        if term.metrics:
            out.append(f"{indent}  governed metric: {', '.join(term.metrics)}")
        if term.narrower:
            out.append(f"{indent}  kinds of it:")
            for narrower in term.narrower:
                out.extend(lines(narrower, indent + "    "))
        return out

    parts = []
    if context.terms:
        parts.append(
            "\n".join([_TERMS_HEADING, *(ln for t in context.terms for ln in lines(t, "  "))])
        )
    if context.passages:
        parts.append(
            "\n".join(
                [
                    "RULES THESE TERMS CITE (reference library; the question may depend on them):",
                    *(f"  - {p.term}, {p.path}: {p.text}" for p in context.passages),
                ]
            )
        )
    return "\n\n".join(parts)


#: REQ-603: how nodes may be related in a Cypher query, along approved relationships only or with
#: any join.
_CYPHER_JOINS = {
    False: "Relate nodes only along the relationship types of the schema, either way.",
    True: (
        "Relate nodes along the relationship types of the schema where one relates them. Where "
        "none does, match each node by its label and compare the properties that hold the same "
        "thing in WHERE, e.g. MATCH (a:Shop:Orders), (b:Shop:Returns) WHERE a.id = b.orderId."
    ),
}


def _declining(target: NlTarget, any_join: bool) -> str:
    """What the writer of ``target`` does with a question it cannot answer (REQ-603)."""
    if target == "graphql":
        return how_to_decline("RELATIONSHIP", "LANGUAGE", "DATA")
    if any_join:
        return how_to_decline("DATA")
    return how_to_decline("RELATIONSHIP", "DATA")


def build_prompt(  # REQ-355, REQ-356
    nl_query: str,
    target: NlTarget,
    schema_sdl: str,
    prior_error: str | None = None,
    relevant_entities: str = "",
    any_join: bool = False,
    paths: str = "",
) -> str:
    """Build the full LLM prompt for a single generation iteration. ``any_join`` (REQ-603): the
    query may relate tables outside the approved relationships. ``paths``: the registered path
    connecting the tables the question names, in this language (paths first)."""
    instructions = "\n".join(
        [
            _TARGET_INSTRUCTIONS[target],
            *([_CYPHER_JOINS[any_join]] if target == "cypher" else []),
            _declining(target, any_join),
        ]
    )

    parts = [f"INSTRUCTIONS:\n{instructions}"]

    if relevant_entities:
        parts.append(f"\n{relevant_entities}")

    if paths:
        parts.append(f"\nCONNECTING PATH (registered relationships):\n{paths}")

    parts.append(f"\nSCHEMA CONTEXT (GraphQL SDL, role-scoped):\n{schema_sdl}")
    parts.append(f"\nQUESTION:\n{nl_query}")

    if prior_error:
        parts.append(
            f"\nPREVIOUS ATTEMPT FAILED WITH ERROR:\n{prior_error}\n"
            f"Correct the query to fix this error. {RETRY}"
        )

    return "\n".join(parts)
