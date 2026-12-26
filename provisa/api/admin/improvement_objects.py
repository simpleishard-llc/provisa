# Copyright (c) 2026 Kenneth Stott
# Canary: 942d47da-e3b1-4e2a-83e6-ba69beea2868
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an improvement request is about, and what the answer it is about used (REQ-2467).

An object is named as the person's own surfaces name it (a table as ``schema.table``, a column or a
relationship under its table, anything else by its name) and is found only where the person sees it:
one they do not see is refused as one that does not exist. Found, it is kept by its semantic
address (REQ-1385) with the domains whose stewards own it.
"""

# Requirements: REQ-2467, REQ-1385

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from provisa.api.errors import ApiError
from provisa.core import model_uri

if TYPE_CHECKING:
    from provisa.core.database import Connection

OBJECT_TYPES = (
    "table",
    "column",
    "term",
    "metric",
    "relationship",
    "command",
    "agent",
    "domain",
)


@dataclass(frozen=True)
class Viewer:
    """The person asking: the role they act as, and the domains it reaches (None: every one)."""

    role: str
    domains: frozenset[str] | None

    def reaches(self, domain_id: str) -> bool:
        return self.domains is None or domain_id in self.domains


@dataclass(frozen=True)
class Asked:
    """An object as the person's words name it."""

    type: str
    name: str


@dataclass(frozen=True)
class Statement:
    """A statement run for the answer, in its language: ``sql``, ``cypher`` and the like."""

    language: str
    text: str


def uri_org(state: Any, org_id: str) -> str | None:
    """The org segment of a model URI, as a commit's message writes it (REQ-697)."""
    return org_id if state.multitenancy else None


def _object(kind: str, name: str, uri: str, domains: Iterable[str]) -> dict[str, Any]:
    return {"type": kind, "name": name, "uri": uri, "domains": sorted(set(domains) - {""})}


def _same(given: str, *spelled: str | None) -> bool:
    return given.lower() in {s.lower() for s in spelled if s}


class Catalog:
    """The model's objects as one ``viewer`` sees them, each read of them made once."""

    def __init__(self, conn: "Connection", state: Any, org_id: str, viewer: Viewer) -> None:
        self._conn, self._state, self._viewer = conn, state, viewer
        self._org = uri_org(state, org_id)
        self._tables: list[dict] | None = None

    async def tables(self) -> list[dict]:
        """The registered tables the viewer sees: in a domain they reach, or listing a column to
        everyone."""
        from provisa.core.repositories import table as table_repo
        from provisa.core.repositories.product_suggestion import LISTING_SCOPES

        if self._tables is None:
            self._tables = [
                t
                for t in await table_repo.list_all(self._conn)
                if self._viewer.reaches(t["domain_id"])
                or any(c["scope"] in LISTING_SCOPES for c in t["columns"])
            ]
        return self._tables

    def _spells(self, table: Mapping[str, Any], schema: str, name: str) -> bool:
        from provisa.compiler.naming import apply_sql_name, domain_to_sql_name

        business = table["alias"] or table["table_name"]
        domain_id = table["domain_id"]
        return _same(schema, domain_id, domain_to_sql_name(domain_id)) and _same(
            name, table["table_name"], business, apply_sql_name(business)
        )

    def table_object(self, table: Mapping[str, Any]) -> dict[str, Any]:
        domain_id, name = table["domain_id"], table["alias"] or table["table_name"]
        uri = model_uri.named_table_uri(self._org, domain_id, name)
        return _object("table", f"{domain_id}.{name}", uri, [domain_id])

    async def _table(self, name: str) -> dict | None:
        schema, _, table_name = name.rpartition(".")
        return next((t for t in await self.tables() if self._spells(t, schema, table_name)), None)

    async def table(self, name: str) -> dict[str, Any] | None:
        found = await self._table(name)
        return None if found is None else self.table_object(found)

    async def column(self, name: str) -> dict[str, Any] | None:
        from provisa.compiler.naming import apply_sql_name
        from provisa.core.repositories.product_suggestion import LISTING_SCOPES

        table_name, _, wanted = name.rpartition(".")
        table = await self._table(table_name)
        if table is None:
            return None
        domain_id, business = table["domain_id"], table["alias"] or table["table_name"]
        for c in table["columns"]:
            spelled = c["alias"] or c["column_name"]
            if not _same(wanted, c["column_name"], spelled, apply_sql_name(spelled)):
                continue
            if not self._viewer.reaches(domain_id) and c["scope"] not in LISTING_SCOPES:
                continue
            uri = model_uri.named_column_uri(
                self._org, domain_id, business, c["column_name"], c["alias"]
            )
            return _object("column", f"{domain_id}.{business}.{spelled}", uri, [domain_id])
        return None

    async def relationship(self, name: str) -> dict[str, Any] | None:
        """A relationship, owned where its source table is."""
        from provisa.core.repositories import relationship as relationship_repo

        table_name, _, wanted = name.rpartition(".")
        by_id = {t["id"]: t for t in await self.tables()}
        for r in await relationship_repo.list_all(self._conn):
            table = by_id.get(r["source_table_id"])
            if table is None or not _same(wanted, r["alias"], r["graphql_alias"], r["id"]):
                continue
            if table_name and not self._spells(table, *_split(table_name)):
                continue
            domain_id, business = table["domain_id"], table["alias"] or table["table_name"]
            uri = model_uri.named_relationship_uri(
                self._org, domain_id, business, r["alias"], r["id"]
            )
            spelled = f"{domain_id}.{business}.{r['alias'] or r['id']}"
            return _object("relationship", spelled, uri, [domain_id])
        return None

    async def term(self, name: str) -> dict[str, Any] | None:
        """A glossary term, of the domains it belongs to. One of no domain is everyone's."""
        from provisa.core.repositories.glossary import terms_named

        held = await terms_named(self._conn, name)
        seen = [d for d in held.values() if not d or any(self._viewer.reaches(x) for x in d)]
        if not seen:
            return None
        domains = {x for d in seen for x in d if self._viewer.reaches(x)}
        return _object("term", name, model_uri.term_uri(self._org, name), domains)

    async def metric(self, name: str) -> dict[str, Any] | None:
        """A metric granted to the viewer, of the domains it reads (REQ-1319)."""
        from provisa.api.admin.domain_guard import derived_metric_domains
        from provisa.api.flight.catalog import role_sees_metric
        from provisa.core.models import Metric
        from provisa.core.repositories import metric as metric_repo
        from provisa.core.repositories import table as table_repo

        rows = await metric_repo.list_all(self._conn)
        found = next((r for r in rows if _same(name, r["name"])), None)
        if found is None:
            return None
        models = {
            r["name"]: Metric(
                name=r["name"],
                expression=r["expression"],
                from_fact=r["from_fact"],
                visible_to=r["visible_to"],
            )
            for r in rows
        }
        if not role_sees_metric(self._state, self._viewer.role, models[found["name"]]):
            return None
        # Every table, not only those the viewer sees: whose stewards own the metric does not
        # depend on who asks.
        table_domains = {
            t["table_name"]: t["domain_id"] for t in await table_repo.list_all(self._conn)
        }
        domains = derived_metric_domains(
            found["name"], found["expression"], found["from_fact"], models, table_domains
        )
        uri = model_uri.metric_uri(self._org, found["name"])
        return _object("metric", found["name"], uri, domains)

    async def command(self, name: str) -> dict[str, Any] | None:
        from provisa.api.mcp import command_tools
        from provisa.security.meta_role import acting_roles
        from provisa.security.mutation_authz import command_reachable

        state = self._state
        found = command_tools.served(state, self._viewer.role, name)
        if found is None:
            commands = {**state.tracked_webhooks, **state.tracked_functions}
            found = commands.get(name)
            roles = acting_roles(state, self._viewer.role)
            if found is None or not any(
                command_reachable(found, {"id": r, **state.roles[r]}) for r in roles
            ):
                return None
        uri = model_uri.command_uri(self._org, found["name"])
        return _object("command", found["name"], uri, [found["domain_id"]])

    async def agent(self, name: str) -> dict[str, Any] | None:
        """An agent granted to the viewer."""
        from provisa.agents import ask_your_data
        from provisa.agents.offer import granted
        from provisa.security.meta_role import reader_chain

        found = await ask_your_data.held(self._conn, name, self._state.roles)
        if found is None or not granted(found, reader_chain(self._state, self._viewer.role)):
            return None
        uri = model_uri.agent_uri(self._org, found["domain_id"], found["name"])
        return _object("agent", found["name"], uri, [found["domain_id"]])

    async def domain(self, name: str) -> dict[str, Any] | None:
        """A domain itself: what data missing from it is about."""
        from sqlalchemy import select

        from provisa.compiler.naming import domain_to_sql_name
        from provisa.core.schema_org import domains

        rows = await self._conn.execute_core(
            select(domains.c.id).where(domains.c.retired.is_(False)).order_by(domains.c.id)
        )
        for r in rows.fetchall():
            if _same(name, r.id, domain_to_sql_name(r.id)) and self._viewer.reaches(r.id):
                return _object("domain", r.id, model_uri.domain_uri(self._org, r.id), [r.id])
        return None

    async def find(self, asked: Asked) -> dict[str, Any]:
        """``asked`` as it is kept, refused alike when it does not exist and when the viewer does
        not see it."""
        finders: dict[str, Callable[[str], Any]] = {t: getattr(self, t) for t in OBJECT_TYPES}
        if asked.type not in finders:
            raise ApiError(
                422,
                "improvement_request.object_type_unknown",
                f"{asked.type!r} is not one of {', '.join(OBJECT_TYPES)}",
                type=asked.type,
            )
        found = await finders[asked.type](asked.name)
        if found is None:
            raise ApiError(
                404,
                "improvement_request.object_not_found",
                f"There is no {asked.type} {asked.name!r} you can see",
                type=asked.type,
                name=asked.name,
            )
        return found

    # -- what an answer used -----------------------------------------------------------------------

    async def used(
        self, statements: Iterable[Statement], commands: Iterable[str]
    ) -> list[dict[str, Any]]:
        """The objects ``statements`` read and the ``commands`` run, each once. One the viewer
        does not see is left out, as every listing leaves it out."""
        found: dict[str, dict[str, Any]] = {}
        table_ids: set[int] = set()
        for statement in statements:
            ids, metrics = self._reads(statement)
            table_ids |= ids
            for name in sorted(metrics):
                metric = await self.metric(name)
                if metric is not None:
                    found[metric["uri"]] = metric
        for table in await self.tables() if table_ids else []:
            if table["id"] in table_ids:
                used = self.table_object(table)
                found[used["uri"]] = used
        for name in commands:
            command = await self.command(name)
            if command is not None:
                found[command["uri"]] = command
        return [found[uri] for uri in sorted(found)]

    def _reads(self, statement: Statement) -> tuple[set[int], set[str]]:
        """The ids of the tables and the names of the metrics ``statement`` reads. One that does
        not parse did not run and read nothing."""
        ctx = self._state.contexts.get(self._viewer.role)
        if ctx is None:  # a role with no data surface is served no table
            return set(), set()
        if statement.language == "sql":
            return _sql_reads(ctx, statement.text)
        if statement.language == "cypher":
            return self._cypher_reads(ctx, statement.text), set()
        return set(), set()

    def _cypher_reads(self, ctx: Any, text: str) -> set[int]:
        from provisa.api.rest.cypher_exec import _build_label_map
        from provisa.cypher.named_references import labels_written
        from provisa.cypher.parser import CypherParseError, parse_cypher_statement
        from provisa.gql.translator_types import CypherTranslateError

        label_map = _build_label_map(ctx, self._viewer.role, self._state, text)
        try:
            ast = parse_cypher_statement(text, label_map)
        except (CypherParseError, CypherTranslateError):
            return set()
        return {
            table_id
            for labels in labels_written(ast)
            for table_id in label_map.labelled_tables(labels)
        }


def _split(name: str) -> tuple[str, str]:
    schema, _, table = name.rpartition(".")
    return schema, table


def _sql_reads(ctx: Any, text: str) -> tuple[set[int], set[str]]:
    import sqlglot
    from sqlglot.errors import SqlglotError

    from provisa.compiler.cte_utils import physical_tables
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name

    try:
        tree = sqlglot.parse_one(text, read="postgres")
    except SqlglotError:
        return set(), set()
    served = {
        (domain_to_sql_name(m.domain_id).lower(), semantic_table_name(m).lower()): m.table_id
        for m in ctx.tables.values()
    }
    named = [(t.db.lower(), t.name.lower()) for t in physical_tables(tree)]
    return (
        {served[n] for n in named if n in served},
        {name for schema, name in named if schema == "metrics"},
    )
