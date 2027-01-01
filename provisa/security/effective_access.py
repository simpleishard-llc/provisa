# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0e7b94-1c63-4f2a-9b78-e4a26f8d3c10
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a request may read and write, and why (REQ-2211).

There is no person here: a request is a set of roles, the session values its row rules read and the
region it is answered in. For those, and for each table asked about, this says the capabilities
held and the role each comes from, how the table's domain is reached, each column's grant and
mask, the row rule as written and as bound, the writes admitted, and whether residency lets the
region read the table.

Nothing is decided here. The governance context is the one a statement of the same roles is
governed by (``governed_plan.role_governance``); a mask is what ``masking.mask_expression`` writes
into it, a row rule what ``stage2`` puts in its WHERE with the session values bound as the
pipeline binds them, a write what ``write_admission`` admits it by, and a homed table's read is
judged as ``query_residency.ensure_resident`` judges it (``replica_routing.read_from_home``).

A set of roles is resolved aside (``meta_role.set_aside``): asking changes nothing a request reads.

The viewer's own entitlements and session values take no part; what the viewer may be shown does:
only columns it may read are listed, and without the governance right (REQ-1134) no grant, mask,
rule, preset or session value is named. A role constant's reference (REQ-2086) is never resolved
here: it is shown as written.
"""

# Requirements: REQ-2211, REQ-2161, REQ-2162

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Callable, Iterable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import sqlglot.expressions as exp

#: Why a set of roles reads nothing of a table.
NO_DATA_ROLE = "no_data_role"
DOMAIN_NOT_REACHED = "domain_not_reached"
NO_COLUMN_GRANTED = "no_column_granted"

#: How residency answers a read of a table from a region.
NOT_REGIONAL = "not_regional"
NO_HOME = "no_home"
AT_HOME = "at_home"
HOME_COPY = "home_copy"


class RegionNotServed(ValueError):
    """The region asked about, or the one a table asked about names, is not one the organisation is
    served in here."""


@dataclass(frozen=True)
class Asked:
    """What the explained request carries: its named roles, those of them that are derived roles
    (id -> parent) and its session values by their one spelling."""

    roles: tuple[str, ...]
    derived: Mapping[str, str]
    session: Mapping[str, str]


@dataclass(frozen=True)
class Model:
    """The stored rows the explanation names its reasons from: the roles, each column's grant as
    written, the domain tree, and the registered sources and tables residency is judged by."""

    roles: list[dict]
    grants: Mapping[tuple[int, str], list[str]]
    domain_parents: Mapping[str, str | None]
    sources: Mapping[str, Any]
    tables: Mapping[int, Any]


def asked(state: Any, roles: Iterable[str], session: Mapping[str, str]) -> Asked:
    """The request as a transport would bind it: its values by their one spelling, and the derived
    roles those values make it hold (REQ-2057)."""
    from provisa.auth.attributes import normalize_name
    from provisa.auth.derived_roles import declared_derived_roles, held_derived_roles

    values = {normalize_name(name): value for name, value in session.items()}
    return Asked(
        tuple(dict.fromkeys(roles)),
        held_derived_roles(declared_derived_roles(state), values),
        values,
    )


def reader_region(state: Any, region: str | None) -> str | None:
    """The region the request is answered in: the one named, or this node's, where a request that
    names none is answered. None where the platform declares no regions."""
    from provisa.core import process_region
    from provisa.core.regions import DEFAULT_REGION

    here = process_region.region()
    if here == DEFAULT_REGION:
        if region is not None:
            raise RegionNotServed(
                f"region {region!r} was named, but the platform declares no regions"
            )
        return None
    if region is None:
        return here
    if region not in {here, *state.foreign_regions}:
        raise RegionNotServed(f"region {region!r} is not one the organisation is served in")
    return region


def explain(
    state: Any,
    request: Asked,
    *,
    region: str | None,
    table_ids: Iterable[int],
    model: Model,
    readable: Callable[[int, str], bool],
    governance: bool,
    standard: Iterable[str],
) -> dict:
    """The effective access of ``request`` answered in ``region`` (:func:`reader_region`) to each
    of ``table_ids``. A table the build does not serve, or of which ``readable`` admits no column,
    is left out: the caller refuses it as not found."""
    from provisa.security.effective_rights import capabilities_view
    from provisa.security.meta_role import meta_role_id
    from provisa.security.row_filters import with_owner_grant

    stored = [r for r in request.roles if r not in request.derived]
    held = capabilities_view(
        stored[0] if len(stored) == 1 else meta_role_id(stored),
        # RW on data products from the owner role, as the build gives it (REQ-2188).
        with_owner_grant(model.roles),
        standard=set(standard),
    )
    reader = _Reader(state, request, region, model, held["parents"], governance)
    tables = []
    for table_id in dict.fromkeys(table_ids):
        table = next((t for t in reader.tables if t["id"] == table_id), None)
        # Asked before anything else of the table, so nothing of a hidden one is judged.
        if table is not None and any(readable(table_id, name) for name in _names(table)):
            tables.append(reader.table(table, readable))
    return {
        "roles": list(request.roles),
        "acting": reader.acting,
        "region": region,
        "governance": governance,
        "capabilities": held["capabilities"],
        "parents": held["parents"],
        "data_residency": held["regions"],
        "session": reader.session_read() if governance else None,
        "tables": tables,
    }


class _Reader:
    """The request, resolved once: the role it acts as, that role's governance context and the
    session values a statement of it is bound to."""

    def __init__(
        self,
        state: Any,
        request: Asked,
        region: str | None,
        model: Model,
        parents: Mapping[str, list[str]],
        governance: bool,
    ) -> None:
        from provisa.api.role_surface import role_surface
        from provisa.auth.derived_roles import principal_session_vars, session_vars_scope
        from provisa.core.request_context import REGION_VAR, session_vars_for
        from provisa.entitlements.runtime import bound_request_scope
        from provisa.pgwire.governed_plan import role_governance
        from provisa.security.meta_role import acting_set, reader_chain, set_aside

        self.state = state
        self.region = region
        self.model = model
        self.parents = dict(parents)
        self.governance = governance
        self.tables = state.tables
        self.acting: str | None = None
        self.members: tuple[str, ...] = ()
        self.gov: Any = None
        self.context: Any = None
        self._read: set[str] = set()
        # A role constant's reference -> what stands for it until it is shown (:meth:`_as_written`).
        self._stand_ins: dict[str, str] = {}
        named = [r for r in request.roles if r not in request.derived]
        if not any(r in state.surfaces for r in named):
            return  # no role of the set has a data surface (REQ-1327): it reads nothing
        # A derived role enters the set with its parent, as a request names it (REQ-2057).
        derived = (
            q for r in request.roles if r in request.derived for q in (r, request.derived[r])
        )
        data, qualifiers = acting_set(state, named, tuple(q for q in derived if q))
        self.members = tuple(data)
        if len(data) == 1 and not qualifiers:
            [acting] = data
            surface = role_surface(state, acting)
            assert surface is not None  # it is a role with a surface
            if surface.model is not None:
                self.tables = surface.model.tables  # what this surface is governed by
            self.roles, self.surfaces = state.roles, state.surfaces
            self.role = state.roles[acting]
            self.chain = reader_chain(state, acting)
            reading = nullcontext()
        else:
            aside = set_aside(state, data, qualifiers, self._as_written)
            acting = aside.named
            # Governed by the model this work is bound to: the set is a role of no other.
            surface = dataclasses.replace(aside.surface, model=None)
            self.tables = aside.model.tables
            self.roles, self.surfaces = aside.model.roles, aside.model.surfaces
            self.role = aside.role
            # Without the id it was folded under, which names nothing outside this ask.
            self.chain = list(aside.role["acting_chain"])
            reading = state._active_runtime().reading(aside.model)
        self.acting = acting
        if acting not in self.parents:
            self.parents[acting] = [*self.members, *(r for r in request.derived if r in self.chain)]
        self.context = surface.context
        # No person: neither the viewer's entitlements nor its session values take part.
        with (
            reading,
            bound_request_scope(None),
            session_vars_scope(principal_session_vars(None, request.session, acting)),
        ):
            self.gov = role_governance(state, surface, self.role["id"])
            self.values = session_vars_for(self._as_written(self.role))
        if region is not None:
            # REQ-1922: the answering node's region, which is the one asked about.
            self.values[REGION_VAR] = region

    def _as_written(self, role: dict) -> dict:
        """``role`` with a stand-in for each constant that holds a reference (REQ-2086), made here
        and equal to nothing a caller can send: where it ends up, the reference is shown. So a
        value is known for the role's by where it came from, and what the reference resolves to
        is never read."""
        constants = {
            name: self._stand_ins.setdefault(str(value), uuid.uuid4().hex)
            if "${" in str(value)
            else value
            for name, value in (role.get("session_vars") or {}).items()
        }
        return {**role, "session_vars": constants}

    def _shown(self, value: str) -> str:
        return next((ref for ref, stand_in in self._stand_ins.items() if stand_in == value), value)

    # --- predicates ---------------------------------------------------------------------------

    def _text(self, tree: Any) -> str:
        from provisa.compiler.rls import rule_text

        def referenced(node: Any) -> Any:
            if isinstance(node, exp.Literal) and node.is_string:
                return exp.Literal.string(self._shown(node.this))
            return node

        return rule_text(tree.transform(referenced) if self._stand_ins else tree)

    def _rule(self, written: Any, applied: Any) -> dict:
        """A predicate as written and, from ``applied`` (what the statement holds before its
        session values), as bound."""
        from provisa.core.session_terms import settings_named
        from provisa.pgwire._pipeline import _with_session_values

        self._read |= settings_named(applied)
        return {
            "written": self._text(written),
            "bound": self._text(_with_session_values(applied, self.values)),
        }

    def _applied(self, table: dict, rule: Any) -> Any:
        """``rule`` as governance puts it on the table's row (``stage2._own_rule``), the row named
        by the table's name where the statement holds governance's own."""
        from provisa.compiler.governed_relation import SOURCE_NAME
        from provisa.compiler.stage2 import _own_rule

        applied = _own_rule(self.gov, table["id"], rule, SOURCE_NAME).copy()
        for column in applied.find_all(exp.Column):
            if column.table == SOURCE_NAME:
                column.set("table", exp.to_identifier(table["table_name"], quoted=True))
        return applied

    def _row_rule(self, table: dict) -> dict | None:
        rule = self.gov.rls_rules.get(table["id"])
        return None if rule is None else self._rule(rule, self._applied(table, rule))

    def session_read(self) -> dict[str, str | None]:
        """The session values the rules shown read, None for one the request does not carry (it
        reads as NULL)."""
        out: dict[str, str | None] = {}
        for name in sorted(self._read):
            value = self.values.get(name)
            out[name] = None if value is None else self._shown(value)
        return out

    # --- one table ----------------------------------------------------------------------------

    def table(self, table: dict, readable: Callable[[int, str], bool]) -> dict:
        tid = table["id"]
        served = self.context is not None and any(
            meta.table_id == tid for meta in self.context.tables.values()
        )
        columns = [
            self._column(table, column, served)
            for column in table["columns"]
            if not column.get("native_filter_type") and readable(tid, column["column_name"])
        ]
        columns += [
            self._computed(table, column, served)
            for column in table["computed_columns"]
            if readable(tid, column["name"])
        ]
        reads = served and any(self._reads(tid, name) for name in _names(table))
        return {
            "table_id": tid,
            "domain": table["domain_id"],
            "name": f"{table['domain_id']}.{table.get('alias') or table['table_name']}",
            "table_name": table["table_name"],
            "reads": reads,
            "reason": None if reads else self._why_unread(table),
            "reach": self._reach(table["domain_id"]),
            "columns": columns,
            "row_rule": self._row_rule(table) if reads and self.governance else None,
            "writes": self._writes(table, readable) if served else [],
            "residency": self._residency(tid),
        }

    def _reads(self, tid: int, name: str) -> bool:
        visible = self.gov.visible_columns[tid]
        return visible is None or name in visible

    def _why_unread(self, table: dict) -> str:
        from provisa.security.rights import reaches_domain

        if self.acting is None:
            return NO_DATA_ROLE
        reach = self.role["domain_access"]
        return (
            NO_COLUMN_GRANTED if reaches_domain(reach, table["domain_id"]) else DOMAIN_NOT_REACHED
        )

    def _reach(self, domain: str) -> list[dict]:
        """Each role of the set that reaches ``domain``, with what it lists that gives it: the
        domain, one above it (REQ-1363), or ``*``; for a system domain, the capability."""
        from provisa.security.domain_tree import ancestors
        from provisa.security.inheritance import OWN_DOMAIN_ACCESS
        from provisa.security.rights import (
            ALL_DOMAINS,
            SYSTEM_DOMAIN_CAPABILITIES,
            reaches_domain,
        )

        above = [domain, *ancestors(domain, dict(self.model.domain_parents)), ALL_DOMAINS]
        out = []
        for member in self.members:
            role = self.roles[member]
            if not reaches_domain(role["domain_access"], domain):
                continue
            capability = SYSTEM_DOMAIN_CAPABILITIES.get(domain)
            listed = [d for d in above if d in role[OWN_DOMAIN_ACCESS]]
            out.append(
                {
                    "role": member,
                    # None with no capability: single-domain mode, where no list is a gate.
                    "listed": listed[0] if capability is None and listed else None,
                    "capability": capability,
                }
            )
        return out

    def _column(self, table: dict, column: dict, served: bool) -> dict:
        from provisa.security.effective_rights import _granted_by, _path

        tid, name = table["id"], column["column_name"]
        read = served and self._reads(tid, name)
        out = {
            "name": name,
            "scope": column.get("scope") or "domain",
            "computed": False,
            "read": read,
            "granted_by": None,
            "via": [],
            "mask": None,
            "by_role": None,
        }
        if not (read and self.governance):
            return out
        assert self.acting is not None  # a column is read by the role the set acts as
        granted = _granted_by(
            self.model.grants.get((tid, name), column.get("visible_to") or []), self.chain
        )
        path = None if granted is None else _path(self.acting, granted, self.parents)
        out.update(granted_by=granted, via=path or [self.acting], **self._mask(table, name))
        return out

    def _computed(self, table: dict, column: dict, served: bool) -> dict:
        """A computed column (REQ-2378): made from the columns it names as the role reads them, so
        it has no grant or mask of its own."""
        return {
            "name": column["name"],
            "scope": "domain",
            "computed": True,
            "read": served and self._reads(table["id"], column["name"]),
            "granted_by": None,
            "via": [],
            "mask": None,
            "by_role": None,
        }

    def _mask(self, table: dict, name: str) -> dict:
        """The column's mask; or, where the set's roles read it differently row by row (REQ-1620),
        how each reads it on the rows its own rule admits."""
        from provisa.compiler.rls import HIDDEN

        tid = table["id"]
        reads = self.gov.member_reads.get(tid)
        if reads is None or name not in reads.columns or reads.resolved(name) is not None:
            entry = self.gov.masking_rules.get((tid, name))
            return {"mask": None if entry is None else _mask_shown(name, *entry), "by_role": None}
        by_role = []
        readers = [
            m
            for m in self.members
            if any(t.table_id == tid for t in self._member_context(m).tables.values())
        ]
        for member, flag, (rank, rule, dtype) in zip(
            readers, reads.flags, reads.columns[name], strict=True
        ):
            by_role.append(
                {
                    "role": member,
                    "read": rank != HIDDEN,
                    "mask": None if rule is None else _mask_shown(name, rule, dtype),
                    "rows": self._rule(flag, self._applied(table, flag)),
                }
            )
        return {"mask": None, "by_role": by_role}

    def _member_context(self, member: str) -> Any:
        from provisa.api.role_surface import reading_surface

        return reading_surface(self.surfaces[member]).context

    def _writes(self, table: dict, readable: Callable[[int, str], bool]) -> list[dict]:
        """Each operation the set holds a grant for, admitted as ``write_admission.admit_write``
        admits it: the source takes it, the ``write`` right, the grant and its columns, and the
        rows it may touch and leave. Without the governance right its presets are not named, nor is
        a write of columns the viewer reads none of."""
        from provisa.compiler.write_admission import (
            WriteNotAdmitted,
            WriteNotSupported,
            for_columns,
            require_write_op,
        )

        tid = table["id"]
        out = []
        for operation, grant in self.gov.write_grants[tid].items():
            refused = None
            try:
                require_write_op(self.gov, tid, table["table_name"], operation.upper())
                if not self.gov.can_write:
                    raise WriteNotAdmitted(
                        f"{operation.upper()} on {table['table_name']!r}: role {self.acting!r} "
                        "does not hold the 'write' right"
                    )
            except (WriteNotSupported, WriteNotAdmitted) as why:
                refused = str(why)
            columns = [
                {
                    "name": name,
                    **self._write_rules(table, operation, for_columns(grant, [name])),
                }
                for name in ([] if operation == "delete" else grant["columns"])
                if readable(tid, name)
            ]
            if not (self.governance or columns or operation == "delete"):
                continue
            out.append(
                {
                    "operation": operation,
                    "admitted": refused is None,
                    "refused": refused,
                    "columns": columns,
                    "presets": [
                        p["column"]
                        for p in grant.get("presets") or []
                        if readable(tid, p["column"])
                    ]
                    if self.governance
                    else None,
                    # A DELETE names no column: its rows are the grant's own.
                    "rows": self._write_rules(table, operation, grant)["rows"]
                    if operation == "delete"
                    else None,
                }
            )
        return out

    def _write_rules(self, table: dict, operation: str, grant: Mapping[str, Any]) -> dict:
        """The rows a write under ``grant`` may touch and the check on what it leaves; None for
        every row, and for both without the governance right."""
        from provisa.compiler.rls import all_of
        from provisa.compiler.write_admission import _every_row, _predicate, _rule

        if not self.governance:
            return {"rows": None, "check": None}
        tid = table["id"]
        rows = check = None
        if operation != "insert":
            held = [
                p
                for p in dict.fromkeys(
                    (
                        _predicate(self.gov, tid, grant.get("rows")),
                        self.gov.rls_rules.get(tid),
                        _rule(self.gov, tid, operation),
                    )
                )
                if not _every_row(p)
            ]
            written = all_of(held)
            if written is not None:
                rows = self._rule(written, all_of(self._applied(table, p) for p in held if p))
        if operation != "delete":
            stated = _predicate(self.gov, tid, grant.get("check"))
            if stated is not None and not _every_row(stated):
                check = self._rule(stated, stated)
        return {"rows": rows, "check": check}

    # --- residency ----------------------------------------------------------------------------

    def _residency(self, tid: int) -> dict:
        """Whether the region the request is answered in reads the table, and what decides it: the
        region the table (or the view it is) names. No data_residency grant decides a read
        (REQ-1921, a region confers no right); the ones covering that region, which decide where
        the data may be kept, are named beside it."""
        none = [] if self.governance else None  # not named to this viewer, never "no role"
        if self.region is None:
            return {"readable": True, "decided_by": NOT_REGIONAL, "home": None, "grants": none}
        # A built-in source's tables are in no registry: they name no region.
        table = self.model.tables.get(tid)
        if table is None:
            return {"readable": True, "decided_by": NO_HOME, "home": None, "grants": none}
        readable, decided_by, home = residency(
            self.state, table, self.model.sources.get(table.source_id), self.region
        )
        grants = self._covering(home) if home is not None and self.governance else none
        return {"readable": readable, "decided_by": decided_by, "home": home, "grants": grants}

    def _covering(self, home: str) -> list[str]:
        """The set's roles whose data_residency grant covers ``home``."""
        return [m for m in self.members if home in (self.roles[m].get("residency_values") or [])]


def residency(state: Any, table: Any, source: Any, region: str) -> tuple[bool, str, str | None]:
    """Whether a request answered in ``region`` reads the registered ``table`` of ``source``, what
    decides it, and the region the table names: as ``query_residency.ensure_resident`` judges the
    read. Whether that region's copy is built, or its stores answer, is known only to a read."""
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.federation.replica_converge import home_region
    from provisa.federation.replica_routing import HOME_KEYED, HOME_REPLICA, read_from_home

    is_view = table.source_id == DERIVED_SOURCE_ID
    home = _view_region(state, table) if is_view else home_region(table)
    if home is None:
        return True, NO_HOME, None
    if home == region:
        return True, AT_HOME, home
    if is_view:
        return True, HOME_COPY, home
    how = read_from_home(source, table, _region(state, home))
    if how in (HOME_KEYED, HOME_REPLICA):
        return how == HOME_REPLICA, how, home
    return not _lands(state, source, table, region), how, home


def _region(state: Any, region: str) -> Any:
    """The org's region ``region``, by the kind of its engine: this node's is no foreign one."""
    from provisa.core import process_region

    if region == process_region.region():
        return SimpleNamespace(engine_kind=state.federation_engine.selected_key)
    if region not in state.foreign_regions:
        # Named by a table before this node has bound the region (REQ-1921).
        raise RegionNotServed("a table asked about is kept in a region not served here yet")
    return state.foreign_regions[region]


def _lands(state: Any, source: Any, table: Any, region: str) -> bool:
    """Whether ``region``'s engine reads the table only through a copy, which it may not keep: as
    ``ensure_resident`` asks it of this node's engine."""
    from provisa.core import process_region
    from provisa.federation.model_answers import served_from_replica
    from provisa.federation.replica_routing import judging_engine
    from provisa.federation.strategy import engine_attaches
    from provisa.jdbc_source.attach import reach_type

    routes = state.replica_routes
    if region == process_region.region():
        engine = state.federation_engine
    else:
        engine = judging_engine(_region(state, region).engine_kind)
        # What is floored is this node's engine's; a table any setting floors is one its home
        # keeps a replica of, and is not asked about here.
        routes = dataclasses.replace(routes, floored={})
    attached = engine_attaches(engine, reach_type(source, engine))
    return served_from_replica(table, source, routes, attached=attached)


def _view_region(state: Any, table: Any) -> str | None:
    """The region a stored view names (REQ-1921, A VIEW MAY NAME A REGION); None for a view that
    names none or is not stored."""
    from provisa.compiler.view_expand import view_key
    from provisa.mv.view_read import build_of

    mv = build_of(view_key(table.schema_name, table.table_name), state)
    return None if mv is None else mv.region


def _names(table: dict) -> list[str]:
    return [
        *(c["column_name"] for c in table["columns"] if not c.get("native_filter_type")),
        *(c["name"] for c in table["computed_columns"]),
    ]


def _mask_shown(name: str, rule: Any, dtype: str) -> dict:
    """A mask as a statement applies it to column ``name``. A fake is no expression over the
    column: it is read through its table's faked projection, so its declaration is shown."""
    from provisa.compiler.rls import rule_text
    from provisa.security.masking import MaskType, mask_expression

    if rule.mask_type == MaskType.fake:
        return {"type": rule.mask_type.value, "expression": rule.fake}
    value = mask_expression(rule, exp.column(name, quoted=True), dtype)
    return {"type": rule.mask_type.value, "expression": rule_text(value)}
