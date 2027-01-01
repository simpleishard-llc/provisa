# Copyright (c) 2026 Kenneth Stott
# Canary: 8c4d2e71-3a95-4f06-b1e8-6d0a7c3f5e29
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Acting as a set of held roles: one ephemeral role, built on inheritance (REQ-1620).

A request may name any set of roles its identity holds. One role is that role. Two or more act as
the set's meta-role, ``meta:<ids sorted, joined by +>``: an ephemeral CHILD of every role in the
set — one child, several parents — made on first use in a model generation, cached, and never
stored, listed or exported. The whole pipeline then runs with it as an ordinary single role.

Everything a role is granted reaches the child exactly as role inheritance gives it
(security/inheritance.py), so the set acts with the union of its members' rights, grant-if-any:

- grant lists — column ``visible_to``; metric and command (function and webhook)
  ``visible_to`` — gain the child wherever they name a member;
- a table's write grants (REQ-2074) fold as reads do: per operation any member holds, the
  union of the members' columns, the OR of their rows and of their checks (each member's own,
  its read filter where it states none), and the presets every such member sets alike; a column
  is written on a row only where a member granting that column admits the row;
- a column's ordered mask list (REQ-2059) is read for each member with its own chain (its
  ancestors and the set's qualifiers), on the rows that member admits (below);
- capabilities and domain_access are unioned; the row cap and rate limit are the least
  restrictive.

Row filters are the one rule inheritance has no answer for: across several parents there is no
nearest one. The child's filter on a table is the OR of each member's own resolved filter
(each still resolved through that member's own chain), and there is none if any member that
reads the table resolves to none. Each member's role constants (``session_vars``) are inlined
into its own term, so two members giving one variable different values cannot collide; the
request's own variables still resolve at execution.

A row is read as the member(s) whose own filter admitted it: each column is masked or hidden as
those members read it, the least restrictive of them first (compiler.rls.MemberReads, applied at
the table by compiler.stage2), never through a mask or grant of a member that did not admit the
row. Derived roles the set was named with contribute grants only.

The record of a statement made as a meta-role names every member (``enforced["acting_roles"]``).
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

# A role id read without a runtime is pure and below the compiler (security/rights.py).
from provisa._encoders.token import role_names
from provisa.core import model_epochs
from provisa.security.rights import META_PREFIX as META_PREFIX
from provisa.security.rights import is_meta_role_id as is_meta_role_id
from provisa.security.rights import members_of as members_of


def _member_surface(held: Any) -> Any:
    """A member role's context and row filters, built on first read: the parts a meta-role is
    folded from. Its schema and proto are not built for it (api/role_surface.LazySurface)."""
    from provisa.api.role_surface import reading_surface

    return reading_surface(held)


def _member_parts(state: Any, members: list[dict]) -> dict[str, tuple[Any, frozenset[int]]]:
    """Each member's reading parts (:func:`_member_surface`) and the ids of the tables it reads,
    by member id: one snapshot per member -- context and filters of one build -- taken once for
    the whole fold. A scan of the member's context for every table was quadratic in the model."""
    parts = {}
    for m in members:
        member = _member_surface(state.surfaces[m["id"]])
        parts[m["id"]] = (member, frozenset(tm.table_id for tm in member.context.tables.values()))
    return parts


_LOCK = threading.Lock()


class RoleNotHeld(PermissionError):  # REQ-2076
    """A request named a role its identity does not hold. Every transport treats it as a detected
    security event (security.role_probe)."""

    def __init__(self, role: str, held: set[str] | frozenset[str] = frozenset()) -> None:
        super().__init__(f"role {role!r} is not assigned to this identity")
        self.role = role
        self.held = tuple(sorted(held))


class MetaRoleNamed(PermissionError):
    """A client named a meta-role directly; one is only ever made from roles the caller holds."""


def meta_role_id(members: list[str] | tuple[str, ...]) -> str:
    return META_PREFIX + "+".join(sorted(set(members)))


def refuse_named_meta_role(requested: list[str]) -> None:
    for role_id in requested:
        if is_meta_role_id(role_id):
            raise MetaRoleNamed(
                f"{role_id!r} is not a role: name the roles you hold, and the server acts as them"
            )


def acting_roles(state: Any, role_id: str) -> tuple[str, ...]:
    """The roles ``role_id`` acts as: its members for a meta-role, else itself."""
    return tuple(state.meta_roles[role_id]) if is_meta_role_id(role_id) else (role_id,)


def _least_restrictive(values: list[Any]) -> Any:
    """None (no limit) wins; otherwise the largest."""
    return None if any(v is None for v in values) else max(values)


def meta_description(members: list[dict]) -> str:  # REQ-2080
    """A meta-role is never stored, so its description is its members': each id with its own."""
    return "Acts as " + "; ".join(
        f"{m['id']} ({m['description']})" for m in sorted(members, key=lambda m: m["id"])
    )


def _role(members: list[dict], meta_id: str) -> dict:
    from provisa.security.inheritance import OWN_DOMAIN_ACCESS
    from provisa.security.rights import (
        COMMAND_DOMAIN_ACCESS,
        Capability,
        holds_only_unreading,
        normalized_reach,
    )

    caps: set[str] = set()
    domains: set[str] = set()
    own_domains: set[str] = set()
    command_domains: set[str] = set()
    for m in members:
        held = m.get("capabilities") or []
        caps.update(held)
        if Capability.COMMAND_EXECUTION.value in held:
            command_domains.update(m.get("domain_access") or [])
        # REQ-870, REQ-2152, REQ-2469: a member holding no right that reads adds no read reach.
        if not holds_only_unreading(held):
            domains.update(m.get("domain_access") or [])
            own_domains.update(m[OWN_DOMAIN_ACCESS])  # REQ-2153: every built role carries it
    return {
        "id": meta_id,
        "description": meta_description(members),  # REQ-2080
        "capabilities": sorted(caps),
        "domain_access": normalized_reach(domains),
        OWN_DOMAIN_ACCESS: normalized_reach(own_domains),
        COMMAND_DOMAIN_ACCESS: normalized_reach(command_domains),
        "max_rows": _least_restrictive([m.get("max_rows") for m in members]),
        "rate_limit": _least_restrictive([m.get("rate_limit") for m in members]),
        # Each member's constants are inlined into its own filter term (_inlined), not merged here.
        "session_vars": {},
        "parents": [],
    }


def _inlined(rule: Any, constants: dict) -> Any:
    """A copy of ``rule`` with the member's own role constants written in as literals; a variable
    the role does not set is left for the request to supply. On the tree (REQ-913)."""
    from provisa.compiler.rls import as_rule
    from provisa.compiler.sql_literals import literal_expr
    from provisa.core.secrets import resolve_role_constant
    from provisa.core.session_terms import setting_name

    import sqlglot.expressions as exp

    def _sub(node: Any) -> Any:
        key = setting_name(node)
        if key is None or isinstance(node, exp.Cast) or key not in constants:
            return node  # a cast round a term is seen through: its term is replaced
        # REQ-2086: a constant's ${env:...} / ${secret:...} reference, resolved where it is used.
        return literal_expr(resolve_role_constant(key, str(constants[key])))

    return as_rule(rule).transform(_sub)


def _fold_write_grants(
    state: Any, meta_id: str, members: list[dict], tables: list[dict]
) -> None:  # REQ-2074
    """Give ``meta_id`` the fold of its members' write grants on every table, as its row filter
    is the fold of theirs (:func:`_rls`): for each operation a member holds a grant for, the
    union of the holders' columns; the OR of their rows and of their checks -- each member's own
    predicate, its resolved read filter where its grant states none, its role constants inlined
    -- and every row where any holder's is every row; and the presets every holder sets alike. A
    preset the holders disagree on is no preset: the column is then written only where a holder
    lists it among its columns."""
    from provisa.compiler.rls import all_of, any_of, as_rule, every_row

    import sqlglot.expressions as exp

    by_id = {m["id"]: m for m in members}
    links = _link_tables(state)
    for t in tables:
        grants = [g for g in t.get("write_grants") or [] if g["role"] in by_id]
        if not grants:
            continue
        t["write_grants"] = [g for g in t["write_grants"] if g["role"] != meta_id]
        for operation in ("insert", "update", "delete"):
            holders = [g for g in grants if g["operation"] == operation]
            if not holders:
                continue
            columns: list[str] = []
            for g in holders:
                columns += [c for c in g["columns"] if c not in columns]

            def _folded(stated: str) -> Any:
                terms: list[Any] = []
                for g in holders:
                    terms.append(_own(g, stated))
                    if every_row(terms[-1]):
                        return exp.true()
                return any_of(terms)

            first = {p["column"]: p for p in holders[0]["presets"]}
            presets = [
                p
                for column, p in first.items()
                if all({q["column"]: q for q in g["presets"]}.get(column) == p for g in holders)
            ]

            def _own(g: dict, stated: str) -> Any:
                """One holder's own predicate, as _folded reads it: TRUE for every row."""
                member = by_id[g["role"]]
                ctx = _member_surface(state.surfaces[member["id"]]).rls
                # A stored grant's predicate is a rule entering, read here once (REQ-913).
                expr = None if g.get(stated) is None else as_rule(g[stated])
                if expr is None:
                    expr = _member_rule(ctx, t, links)
                # REQ-2188: the member's U or D rule holds the rows only it writes: a member
                # holding no grant is no holder, so its rule, or its lack of one, changes nothing.
                rule = ctx.write_rules.get(operation, {}).get(t["id"]) if stated == "rows" else None
                held = all_of(p for p in (expr, rule) if p is not None and not every_row(p))
                if held is None:
                    return exp.true()
                return _inlined(held, member.get("session_vars") or {})

            t["write_grants"].append(
                {
                    "role": meta_id,
                    "operation": operation,
                    "columns": [c for c in columns if c not in {p["column"] for p in presets}],
                    "rows": None if operation == "insert" else _folded("rows"),
                    "check": None if operation == "delete" else _folded("check"),
                    "presets": presets,
                    # REQ-1620: each holder's own columns, rows and check. A column is written on
                    # a row only where a holder granting that column admits the row
                    # (write_admission.for_columns), never by the union across holders.
                    "holders": [
                        {
                            "columns": list(g["columns"]),
                            "rows": None if operation == "insert" else _own(g, "rows"),
                            "check": None if operation == "delete" else _own(g, "check"),
                        }
                        for g in holders
                    ],
                }
            )


def _link_tables(state: Any) -> frozenset[int]:
    """The ids of the entity link tables this build serves (REQ-2281)."""
    return frozenset(i.link_table_id for i in state.entity_link_inputs)


def _read_column(state: Any, table_id: int) -> str:
    """The column of entity link or edge table ``table_id`` its inputs' masks read through
    (REQ-2281: ``raw_value`` of a link table, ``source_row`` of an edge table)."""
    return {i.link_table_id: i.read_column for i in state.entity_link_inputs}[table_id]


def _masked_columns(state: Any, table_id: int) -> tuple[str, ...]:
    """Every column of entity link or edge table ``table_id`` an input's mask masks: the one it
    reads through and, on an edge table, a mention's spelling (REQ-2281 rule 13), masked alike."""
    return {i.link_table_id: i.masked_columns for i in state.entity_link_inputs}[table_id]


def _member_rule(ctx: Any, table: dict, links: frozenset[int]) -> Any:
    """A member's own resolved read rule on ``table`` (None: it reads every row).

    REQ-2281 GOVERNANCE: a link table's rules are derived from its inputs alone
    (entities.governance.with_link_rules), as a single role reads them; a member with no derived
    rule reads every link. A domain rule names the domain's tables' columns, which a link table
    does not carry, so it is never read in its place."""
    expr = ctx.rules.get(table["id"])
    if expr is not None or table["id"] in links:
        return expr
    return ctx.domain_rules.get(table.get("domain_id") or "")


def _link_treatments(state: Any, members: list[dict], links: frozenset[int]) -> dict:
    """REQ-2281 GOVERNANCE: per (link table, member id), the member's treatment of the link
    table's ``raw_value`` -- read through the masks of the inputs it draws on, as the member's own
    published link mask (entities.governance.with_link_masks) holds them, or as it is. Each
    distinct mask is its own rank, so a row is read through the mask of a member that admitted
    it, never another's: the fewer inputs it masks, the less restrictive it ranks."""
    from provisa.compiler.rls import PLAIN

    found: dict[int, list[tuple[str, Any, str]]] = {}
    for tid in links:
        for m in members:
            entry = state.masking_rules.get((tid, m["id"]), {}).get(_read_column(state, tid))
            if entry is not None:
                found.setdefault(tid, []).append((m["id"], *entry))
    out: dict[tuple[int, str], tuple[int, Any, str]] = {}
    for tid in links:
        entries = found.get(tid, [])
        distinct: list[Any] = []
        for _mid, rule, _dtype in sorted(entries, key=lambda e: (len(e[1].by_source), repr(e[1]))):
            if rule not in distinct:
                distinct.append(rule)
        for mid, rule, dtype in entries:
            out[(tid, mid)] = (1 + distinct.index(rule), rule, dtype)
        for m in members:
            out.setdefault((tid, m["id"]), (PLAIN, None, "varchar"))
    return out


def _member_reads(
    state: Any,
    members: list[dict],
    tables: list[dict],
    qualifiers: tuple[str, ...],
    parts: dict[str, tuple[Any, frozenset[int]]],
) -> dict[int, Any]:
    """Per table a member reads, how each member reads it (compiler.rls.MemberReads): a row is
    read as the member(s) whose own filter admitted it, each column masked or hidden as that
    member reads it -- never through another member's mask or grant. A member's treatment of a
    column is decided by its own chain (its ancestors) and the derived roles the set was named
    with, which contribute grants only."""
    from provisa.compiler.rls import HIDDEN, PLAIN, MemberReads
    from provisa.security.masking import entry_for, resolve

    import sqlglot.expressions as exp
    from provisa.security.rights import column_served, reaches_domain

    from provisa.security.masking import MaskType

    chains = state.role_build_inputs["role_chains"]
    masked = {(tid, col): (masks, dtype) for tid, col, masks, dtype in state.masked_columns}
    # REQ-1494: a fake is read in place of any mask by every role in a Test environment, and by
    # a synthetic offer's role on its product's datasets (REQ-2180; app_loaders._load_masking_rules);
    # each member reads it as its own published rules hold it.
    faked = {
        (tid, rid, col): entry
        for (tid, rid), cols in state.masking_rules.items()
        for col, entry in cols.items()
        if entry[0].mask_type == MaskType.fake
    }
    links = _link_tables(state)
    linked = _link_treatments(state, members, links)
    # REQ-2281 (amended 2026-12-23): the hubs, whose rows' names are read by their source.
    hubs = {i.table_id for i in state.entity_held_inputs if i.names}
    out: dict[int, Any] = {}
    for t in tables:
        readers = [m for m in members if t["id"] in parts[m["id"]][1]]
        if not readers:
            continue
        domain = t.get("domain_id")
        flags: list[Any] = []
        for m in readers:
            expr = _member_rule(parts[m["id"]][0].rls, t, links)
            flags.append(
                exp.true() if expr is None else _inlined(expr, m.get("session_vars") or {})
            )
        columns: dict[str, list[tuple[int, Any, str]]] = {}
        for c in t.get("columns") or []:
            name = c["column_name"]
            treatments = []
            for m in readers:
                reaches = not domain or reaches_domain(m.get("domain_access") or [], domain)
                served = any(
                    column_served({"id": rid}, domain, c, reaches=reaches)
                    for rid in (m["id"], *qualifiers)
                )
                masks, dtype = masked.get((t["id"], name), ([], c.get("data_type", "varchar")))
                if not served:
                    treatments.append((HIDDEN, None, dtype))
                    continue
                if t["id"] in links and name in _masked_columns(state, t["id"]):
                    treatments.append(linked[(t["id"], m["id"])])
                    continue
                if (t["id"], m["id"], name) in faked:
                    rule, fake_type = faked[(t["id"], m["id"], name)]
                    treatments.append((1, rule, fake_type))
                    continue
                chain = [*chains[m["id"]], *qualifiers]
                rule = resolve(masks, chain, dtype)
                if rule is None:
                    treatments.append((PLAIN, None, dtype))
                    continue
                i = entry_for(masks, chain)
                # REQ-2059: no entry held is the complete mask, ranked after every entry.
                treatments.append((1 + (len(masks) if i is None else i), rule, dtype))
            columns[name] = treatments
        if t["id"] in hubs:
            from provisa.entities.governance import member_names

            columns = member_names(
                t["id"],
                [m["id"] for m in readers],
                flags,
                columns,
                state.masking_rules,
                state.entity_held_whole,
                state.entity_held_inputs,
            )
        out[t["id"]] = MemberReads(
            flags=tuple(flags), columns={c: tuple(given) for c, given in columns.items()}
        )
    return out


def _rls(
    state: Any, members: list[dict], tables: list[dict], qualifiers: tuple[str, ...] = ()
) -> Any:
    """The OR of each member's own resolved filter, per table and per command; none where a member
    that reads it resolves to none. With it, how each member reads each table it reads
    (:func:`_member_reads`)."""
    from provisa.compiler.rls import RLSContext, any_of
    from provisa.security.mutation_authz import command_reachable

    rules: dict[int, Any] = {}
    parts = _member_parts(state, members)
    links = _link_tables(state)
    for t in tables:
        terms: list[Any] = []
        lifted = False
        for m in members:
            member, reads = parts[m["id"]]
            if t["id"] not in reads:
                continue
            expr = _member_rule(member.rls, t, links)
            if expr is None:
                lifted = True
                break
            terms.append(_inlined(expr, m.get("session_vars") or {}))
        if terms and not lifted:
            rules[t["id"]] = any_of(terms)

    actions: dict[str, Any] = {}
    commands = [
        *(getattr(state, "tracked_functions", None) or {}).values(),
        *(getattr(state, "tracked_webhooks", None) or {}).values(),
    ]
    for c in {c["name"]: c for c in commands}.values():
        terms = []
        lifted = False
        for m in members:
            if not command_reachable(c, m):
                continue
            ctx = parts[m["id"]][0].rls
            expr = ctx.action_rules.get(c["name"]) or ctx.domain_rules.get(c.get("domain_id") or "")
            if expr is None:
                lifted = True
                break
            terms.append(_inlined(expr, m.get("session_vars") or {}))
        if terms and not lifted:
            actions[c["name"]] = any_of(terms)
    return RLSContext(
        rules=rules,
        domain_rules={},
        action_rules=actions,
        member_reads=_member_reads(state, members, tables, qualifiers, parts),
    )


def meta_chain(
    meta_id: str,
    member_ids: list[str] | tuple[str, ...],
    role_chains: dict[str, list[str]],
    qualifiers: tuple[str, ...] = (),
) -> list[str]:
    """The meta-role's chain: itself, every member with each member's ancestors (a composite
    grant names them, REQ-2058), and the derived roles it was named with."""
    held: list[str] = []
    for m in member_ids:
        for rid in role_chains[m]:
            if rid not in held:
                held.append(rid)
    return [meta_id, *held, *(q for q in qualifiers if q not in held)]


def reader_chain(state: Any, role_id: str) -> list[str]:
    """The chain a request acting as ``role_id`` reads with: a meta-role's own
    (:func:`meta_chain`), else the role's (itself and its ancestors)."""
    members = state.meta_roles.get(role_id)
    if members is not None:
        return meta_chain(
            role_id, members, state.role_chains, state.meta_qualifiers.get(role_id, ())
        )
    return state.role_chains.get(role_id, [role_id])


def with_meta_masks(
    state: Any,
    rules: dict,
    masked_columns: list[tuple[int, str, list[dict], str]],
    role_chains: dict[str, list[str]],
) -> dict:
    """``rules`` — a rebuild's masking rules for the roles the control plane holds — with the
    masks of every meta-role the runtime knows whose members are all among ``role_chains``.

    A meta-role outlives a rebuild (:func:`rebuild_meta_roles`), and requests act as it while
    the rebuild runs. Its masks are part of what the rebuild publishes, in the same assignment
    as its members': there is no moment at which it is served with none."""
    from provisa.security.masking import reader_masks

    for meta_id, member_ids in list(state.meta_roles.items()):
        if all(m in role_chains for m in member_ids):
            chain = meta_chain(
                meta_id, member_ids, role_chains, state.meta_qualifiers.get(meta_id, ())
            )
            rules.update(reader_masks(masked_columns, meta_id, chain))
    return rules


def _folded(
    state: Any, meta_id: str, member_ids: list[str], qualifiers: tuple[str, ...]
) -> tuple[dict, dict, Any]:
    """The meta-role folded from its members as the model this work reads has them: its role, its
    masks and its row filters. Its grants are written on that model's build inputs, in place.

    REQ-2057: ``qualifiers`` are the derived roles the request named. They have no surface, rights,
    masks or row filters of their own -- as a member, one with no masks would unmask every column,
    and one reading no table would end every OR of row filters -- so they enter only the grants:
    a grant list naming one reaches the child, as a member's does."""
    from provisa.security.column_rules import computed_served
    from provisa.security.inheritance import expand_grants
    from provisa.security.masking import reader_masks

    member_roles = [state.roles[m] for m in member_ids]
    inputs = state.role_build_inputs
    chains = {meta_id: meta_chain(meta_id, member_ids, inputs["role_chains"], qualifiers)}
    # Inheritance with several parents: every grant to a member reaches the child.
    # REQ-1921: and on a withdrawn table, so the child's steward preview reads it as its
    # members' would.
    for t in [*inputs["tables"], *inputs["withdrawn_tables"]]:
        expand_grants(t.get("columns") or [], chains)
        # REQ-2378: a computed column a hide rule reaches is served where no member is hidden it:
        # its rows are not read member by member, as a stored column's are (REQ-1620).
        for computed in t["computed_columns"]:
            if all(computed_served(computed, m) for m in member_ids) and not computed_served(
                computed, meta_id
            ):
                computed["visible_to"].append(meta_id)
    expand_grants(inputs["metrics"], chains)
    expand_grants(inputs["functions"], chains)
    expand_grants(inputs["webhooks"], chains)
    # REQ-2059: the child reads each column through the first entry of its mask list its own
    # chain holds -- as any role does; an entry granted to one member reaches it, and an entry
    # before it, held by another member, applies first (deny by order).
    masks = reader_masks(state.masked_columns, meta_id, chains[meta_id])
    # REQ-2281 GOVERNANCE: and its entity link tables' raw values, as its masked inputs read.
    from provisa.entities.governance import with_link_masks

    masks = with_link_masks(masks, state.entity_link_inputs)
    from provisa.compiler.rls import org_scoped_signals

    # Held to the reading org on the ops signals as every role is (compiler.rls).
    rls = org_scoped_signals(
        _rls(state, member_roles, inputs["tables"], qualifiers), inputs["tables"]
    )
    _fold_write_grants(state, meta_id, member_roles, inputs["tables"])  # REQ-2074
    # REQ-2281 (amended 2026-12-23): and its entities' names, as every row of theirs is read.
    for tid in {i.table_id for i in state.entity_held_inputs if i.names} & rls.member_reads.keys():
        reads = rls.member_reads[tid]
        named = {c: reads.resolved(c) for c in reads.columns}
        withheld = {
            c: (read[1], read[2])
            for c, read in named.items()
            if read is not None and read[1] is not None and read[1].only_from is not None
        }
        if withheld:
            masks[(tid, meta_id)] = {**masks.get((tid, meta_id), {}), **withheld}
    # REQ-2281 (amended 2026-12-20): and no key map by values one of its members is masked.
    from provisa.entities.governance import without_masked_pairs

    without_masked_pairs(
        inputs["tables"], {**state.masking_rules, **masks}, {meta_id: tuple(member_ids)}
    )
    role = _role(member_roles, meta_id)
    role["acting_chain"] = chains[meta_id][1:]  # REQ-2188: its members and their ancestors
    return role, masks, rls


def _build(
    state: Any, meta_id: str, member_ids: list[str], qualifiers: tuple[str, ...] = ()
) -> None:
    """Build the meta-role from its members as this model generation has them, and install it:
    its masks, its role and its surface (one assignment — a request acting as it reads the
    surface this replaces or this one)."""
    from provisa.api.app_loaders import register_role_surface

    role, masks, rls = _folded(state, meta_id, member_ids, qualifiers)
    state.masking_rules = {**state.masking_rules, **masks}
    state.roles[meta_id] = role
    register_role_surface(state, role, rls)
    state.meta_roles[meta_id] = tuple(member_ids)
    state.meta_qualifiers[meta_id] = tuple(qualifiers)
    model_epochs.moved()  # REQ-2404: the role's record and surface, set in place


@dataclass(frozen=True)
class SetAside:  # REQ-2211
    """A set of roles resolved for one reader and installed nowhere (:func:`set_aside`)."""

    role: dict  # its id is this set's own, in no model in force
    named: str  # the id a request acting as the set has
    surface: Any  # RoleSurface: its context and row filters
    model: Any  # GovernedModel: the one in force with the set in it, read by this set alone


def set_aside(
    state: Any,
    members: list[str],
    qualifiers: tuple[str, ...],
    as_read: Callable[[dict], dict],
) -> SetAside:  # REQ-2211
    """The meta-role a request naming ``members`` and the derived roles ``qualifiers`` acts as
    (:func:`acting_set` says it is one), folded as :func:`_build` folds it, on a model of its own:
    nothing of it is in the model requests read, and no kept answer ends for it. ``as_read``
    gives each member's record as the fold is to read it.

    It is folded under an id made here. The one a request has joins the names with ``+``, which a
    derived role's value may hold, so it can be the id of another set, whose grants the model in
    force already carries."""
    from provisa.api.app_loaders import reading_parts

    runtime = state._active_runtime()
    with _LOCK:  # a first use writes its grants on the same inputs in place
        model = runtime.model.to_build_on()
        _own_grants(model)
    for member in members:
        model.roles[member] = as_read(model.roles[member])
    own_id = META_PREFIX + uuid.uuid4().hex
    with runtime.reading(model):
        role, masks, rls = _folded(state, own_id, members, qualifiers)
        # Set on the model itself: set on the runtime they would end every kept read (REQ-2404).
        model.masking_rules = {**model.masking_rules, **masks}
        model.roles[own_id] = role
        surface = reading_parts(state, role, rls)
    return SetAside(role, meta_role_id([*members, *qualifiers]), surface, model)


def _own_grants(model: Any) -> None:
    """Give ``model`` its own copy of every grant list a fold writes on (:func:`_folded`)."""
    from provisa.security.inheritance import GRANT_LISTS

    def granted(item: dict) -> dict:
        return {**item, **{key: list(item[key]) for key in GRANT_LISTS if item.get(key)}}

    copies: dict[int, dict] = {}  # a table is one object in the tables served and the inputs

    def own(table: dict) -> dict:
        if id(table) not in copies:
            copies[id(table)] = {
                **table,
                "columns": [granted(c) for c in table.get("columns") or []],
                "computed_columns": [granted(c) for c in table["computed_columns"]],
            }
        return copies[id(table)]

    inputs = model.role_build_inputs
    model.tables = [own(t) for t in model.tables]
    model.role_build_inputs = {
        **inputs,
        **{key: [own(t) for t in inputs[key]] for key in ("tables", "withdrawn_tables")},
        **{key: [granted(i) for i in inputs[key]] for key in ("metrics", "functions", "webhooks")},
    }


def fold_tables(state: Any, meta_id: str, tables: list[dict]) -> Any:  # REQ-1620, REQ-1921
    """How the meta-role ``meta_id`` reads ``tables``, tables its build did not fold (a withdrawn
    table its steward previews, admin/table_read.py): granted to it as :func:`_build` grants a table in
    service -- every grant to a member reaches it, expanded on ``tables`` in place -- and its row
    filters and member reads folded from its members' as :func:`_build` folds them. ``state`` is
    a view whose members' surfaces read ``tables``. Returns the folded RLSContext."""
    from provisa.security.inheritance import expand_grants

    member_ids = list(state.meta_roles[meta_id])
    qualifiers = tuple(state.meta_qualifiers.get(meta_id, ()))
    chains = {
        meta_id: meta_chain(meta_id, member_ids, state.role_build_inputs["role_chains"], qualifiers)
    }
    for t in tables:
        expand_grants(t.get("columns") or [], chains)
    return _rls(state, [state.roles[m] for m in member_ids], tables, qualifiers)


def acting_set(
    state: Any, members: list[str], qualifiers: tuple[str, ...] = ()
) -> tuple[list[str], tuple[str, ...]]:
    """What a set naming ``members`` and the derived roles ``qualifiers`` acts as: its roles with
    a data surface and its derived roles, each once, sorted. One role and no derived role is that
    role itself, and no meta-role."""
    data = sorted({m for m in members if m in state.surfaces})
    if not data:
        raise PermissionError(f"No schema available for roles {sorted({*members, *qualifiers})}")
    return data, tuple(sorted(set(qualifiers)))


def ensure_meta_role(state: Any, members: list[str], qualifiers: tuple[str, ...] = ()) -> str:
    """The meta-role acting as ``members`` (roles the caller holds, two or more), built on first
    use. A rebuild of the model rebuilds it from the rebuilt members while requests may still be
    acting as it (:func:`rebuild_meta_roles`); each use is recorded so a rebuild knows that.

    A held role with no data surface -- platform_admin, control-plane only (REQ-1327), or a role
    reaching no domain -- reaches no data, so it is no member of the data role the set acts as:
    the set acts as the roles that have one, and as the one role when one is left. Built with it,
    the meta-role took its control-plane rights, and building it failed on its missing surface
    (KeyError 'platform_admin'), on every request and at every model rebuild after."""
    data, quals = acting_set(state, members, qualifiers)
    if len(data) == 1 and not quals:
        return data[0]
    members = data
    # REQ-2057: a set naming derived roles is its own meta-role even with one data role: what it
    # is granted differs from that role's.
    meta_id = meta_role_id([*members, *quals])
    if meta_id not in state.roles or state.meta_roles.get(meta_id) is None:
        with _LOCK:
            if meta_id not in state.roles or state.meta_roles.get(meta_id) is None:
                _build(state, meta_id, sorted(set(members)), quals)
    state.meta_resolved_at[meta_id] = time.monotonic()
    return meta_id


def rebuild_meta_roles(state: Any, role_ids: set[str]) -> None:
    """After a rebuild has registered the roles the control plane holds (``role_ids``): bring
    the runtime's meta-roles to the new model generation.

    A request resolves the role it acts as once, and then runs as it — one statement after
    another, for as long as its transport's request timeout allows. Dropping a meta-role at a
    rebuild therefore failed requests in flight: their next statement found no role (#216). A
    meta-role that a request may still be acting as — one resolved within the longest request
    timeout — is REBUILT here from its rebuilt members, its surface replaced in one assignment.
    One whose members are no longer all held, or that nothing has resolved for that long, is
    removed; a later use builds it again.
    """
    from provisa.core.limits import longest_request_timeout

    # Before the lock is taken: just after a settings change it is a read of the store.
    longest_request_s = longest_request_timeout()
    with _LOCK:
        metas, qualifiers = dict(state.meta_roles), dict(state.meta_qualifiers)
        _rebuild_each(state, role_ids, metas, qualifiers, longest_request_s)


def publish_with_meta_roles(
    state: Any, runtime: Any, role_ids: set[str], longest_request_s: float
) -> None:
    """Put the model ``runtime``'s build made in force (``OrgRuntime.publish_model``), with every
    meta-role requests act as. One first used while the build ran was built on the model the build
    replaces, after :func:`rebuild_meta_roles` took its list: it is built here from the members the
    new model has. The lock is the one a first use builds under, so none is made in between.
    ``longest_request_s`` is ``limits.longest_request_timeout()``, read by the caller before it
    takes a lock."""
    served = runtime.served_model
    with _LOCK:
        since = {m: ids for m, ids in served.meta_roles.items() if m not in runtime.meta_roles}
        _rebuild_each(state, role_ids, since, served.meta_qualifiers, longest_request_s)
        runtime.publish_model()


def _rebuild_each(
    state: Any,
    role_ids: set[str],
    metas: dict[str, tuple[str, ...]],
    qualifiers: dict,
    longest_request_s: float,
) -> None:
    """:func:`rebuild_meta_roles` for ``metas`` (id -> members). Called holding the lock."""
    from provisa.api.app_loaders import _drop_data_surface

    in_use_since = time.monotonic() - longest_request_s
    for meta_id, member_ids in metas.items():
        # A member that no longer has a data surface is no member (ensure_meta_role): the
        # meta-role goes, and a later use builds it from the roles that have one.
        held = all(m in role_ids and m in state.surfaces for m in member_ids)
        if held and state.meta_resolved_at.get(meta_id, float("-inf")) >= in_use_since:
            _build(state, meta_id, list(member_ids), qualifiers.get(meta_id, ()))
            continue
        state.meta_roles.pop(meta_id, None)
        state.meta_qualifiers.pop(meta_id, None)
        state.meta_resolved_at.pop(meta_id, None)
        state.roles.pop(meta_id, None)
        _drop_data_surface(state, meta_id)
        model_epochs.moved()


def resolve_requested_role(
    state: Any,
    permitted: set[str],
    requested: str,
    derived: Callable[[], dict[str, str]] | None = None,
) -> str:
    """The role a request acts as, from what it names (a role, or a comma-separated set) and the
    roles its identity holds (``permitted``). Each named role must be held, and one that is not is
    refused by name; one role is that role, several act as their meta-role.

    REQ-2057: ``derived`` reads the derived roles the identity holds (id -> parent), asked only when
    a request names a role the identity is not assigned. One named enters the set as a qualifier,
    with its parent, and the set acts as its meta-role."""
    names = role_names(requested)
    refuse_named_meta_role(names)
    unassigned = [n for n in names if n not in permitted]
    held_derived = derived() if (unassigned and derived is not None) else {}
    data: list[str] = []
    qualifiers: set[str] = set()
    for name in names:
        if name in permitted:
            data.append(name)
        elif name in held_derived:
            qualifiers.update(q for q in (name, held_derived[name]) if q)
        else:
            raise RoleNotHeld(name, set(permitted) | set(held_derived))
    distinct = sorted(set(data))
    if not qualifiers:
        return distinct[0] if len(distinct) == 1 else ensure_meta_role(state, distinct)
    return ensure_meta_role(state, distinct, tuple(sorted(qualifiers)))
