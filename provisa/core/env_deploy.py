# Copyright (c) 2026 Kenneth Stott
# Canary: 3f1c9a06-5b74-4d2e-9a83-61c0f4b7e2d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A tree of files, validated whole and applied whole to an environment's schema (REQ-1496).

:mod:`provisa.core.env_project` reads a schema and returns the tree it projects to. This module is
the direction that matters for governance: it takes a tree -- a commit, a working copy, a branch
somebody merged in a forge -- and makes it the environment's model, or refuses it entirely.

A TREE IS NOT A MODEL UNTIL A DEPLOY ACCEPTS IT. That is the whole of REQ-1496's protection, and it
is why validation here is total rather than per-file. Git computes textual three-way merges of the
serialized model, which can produce a tree that parses and does not hold -- a relationship whose
target file the other side of the merge deleted, a row policy naming a role nobody defines. Those
are found here, before any schema holds them, and named by path.

WHAT A DEPLOY DOES NOT CARRY is exactly what a merge does not carry. Bindings never travel (REQ-1491):
an ``IDENTITY_ONLY`` row that already exists keeps the connection values this environment bound, and
one the tree introduces arrives unbound. ``SEEDED_AT_CREATION`` never travels either, unless the
deploy is the CREATION (REQ-1539) -- the projected ``roles`` are a description of the model's shape,
not an instruction about who may act here, and a deploy that applied them would carry a private
control plane's self-granted rights into whatever loaded the branch.

A TABLE UNDER ANOTHER ALIAS IS RENAMED. A registered table is one source, schema and table name, and
its path follows its alias and its domain; one the tree holds at another path than the environment
does keeps its row and what is on it (:mod:`provisa.core.env_identity`).

IDENTITY IS THE PATH, and root entities keep the surrogate they already have. A registered table
whose file is unchanged must not be deleted and re-inserted under a new serial: rows outside this
module's scope reference it, and a deploy is a statement about the model rather than an instruction to
renumber it. Children -- a table's columns, a term's edges -- are replaced within their parent,
because the file is the whole statement of what they are.
"""

# Requirements: REQ-1489, REQ-1491, REQ-1496, REQ-1524, REQ-1526, REQ-1539, REQ-1556, REQ-2281,
# REQ-2516

from __future__ import annotations

import contextlib
from collections.abc import Callable, Collection, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import Table, delete, select

from provisa.core import model_change
from provisa.core import schema_org as org
from provisa.core.builtin_commands import shipped_kinds
from provisa.core.freshness_contract import ContractRight
from provisa.core.naming_rule_check import refuse_divergent_rule
from provisa.core.env_classes import (
    BINDING_COLUMN,
    CARRIED,
    SYNTHETIC,
    UNBOUND,
    IDENTITY_ONLY,
    RUNTIME_COLUMNS,
    SEEDED_AT_CREATION,
    binding_columns,
)
from provisa.core.env_copy import _insert_rows, _resync_sequences, _scoped
from provisa.core.env_files import SUFFIX, _unsegment
from provisa.core.env_project import AGENT_TRIGGER, COMMANDS_DIR, KIND_DIRS, NAMING_PATH, project
from provisa.core.environments import org_schema
from provisa.core.schema_org import metadata as org_metadata

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database
    from provisa.core.env_conflicts import Conflict


def _rights_in_two_rules(rules: list[dict[str, Any]]) -> list[str]:  # REQ-2188
    """A right is in at most one rule of a role on a target: a deploy writes rows, past the save
    that holds to it, so it is read from the tree here."""
    seen: set[tuple[Any, ...]] = set()
    problems: list[str] = []
    for rule in rules:
        target = (rule.get(k) for k in ("table_id", "domain_id", "action_name", "tag_id"))
        scope = (rule.get("role_id"), *target)
        for right in rule.get("rights", "R"):
            if (*scope, right) in seen:
                problems.append(
                    f"role {rule.get('role_id')!r} has right {right!r} in two row rules on one "
                    "target; a right is in at most one rule"
                )
            seen.add((*scope, right))
    return problems


#: REQ-2465: asks the person a load is made by for the right to define the agent it names, in the
#: domains it is changed in, and raises the refusal of one who does not hold it.
AgentChangeRight = Callable[[str, frozenset[str]], None]

#: REQ-2516: asks the person a load is made by for the right to materialize the views it brings in
#: materialized or gives another query, each by its name with the domains the right is asked in, and
#: raises the refusal of one who does not hold it.
MaterializeRight = Callable[[Mapping[str, set[str]]], None]


class DeployError(Exception):
    """The tree does not hold: a reference resolves to nothing, or two files claim one address.

    ``problems`` is the REPORT -- every such reference in the tree, each naming the path that makes
    it and what it names. A tree is validated whole (REQ-1496), so a refusal says everything that
    is wrong with it rather than the first thing found.
    """

    def __init__(self, problems: str | list[str]) -> None:
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        super().__init__("\n".join(self.problems))


class _TakenBack(Exception):
    """A plan has made its writes and read what they do: they are rolled back."""


#: The tables a deploy owns. Everything the projection writes, which is every carried and
#: identity-only table except ``user_role_assignments`` and ``user_attributes`` -- who holds a role,
#: and what the org records of its members (REQ-1382), are never projected, so a tree carries no
#: statement about them and a deploy must not act as though it did (REQ-1539).
PROJECTED: frozenset[str] = (CARRIED | IDENTITY_ONLY) - frozenset(
    {"user_role_assignments", "user_attributes"}
)

#: The directories that address a root kind rather than a domain. Every one is a reserved keyword,
#: which is what lets a first path segment decide between the two without ambiguity.
_ROOT_DIRS: dict[str, str] = {
    **{directory: table for table, directory in KIND_DIRS.items()},
    COMMANDS_DIR: COMMANDS_DIR,
    "naming": "naming_rules",
}

#: The registries whose files say how a source is REACHED rather than what it holds (REQ-1544). A
#: change to one of these invalidates open connections; a change to anything else does not.
CONNECTIVITY = frozenset({"sources", "api_sources", "kafka_sources"})

#: The column that tells the two command registries apart. ``tracked_functions.impl_kind`` is NOT
#: NULL with a server default, so every function row has one and every projected function file
#: carries it; ``tracked_webhooks`` has no such column. The discrimination is therefore a fact about
#: the row rather than a guess from which optional keys happen to be present.
_FUNCTION_MARKER = "impl_kind"


@dataclass
class DeployDelta:
    """What a deploy does to the tree, by PATH.

    Paths rather than table rows because a path is what a person reviewing the deploy reads, and
    because the surrogate keys the rows carry are this schema's and mean nothing in the tree.
    """

    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: int = 0

    @property
    def touches_connectivity(self) -> bool:
        """Whether anything this deploy does changes HOW A SOURCE IS REACHED (REQ-1544).

        This is the whole of the refresh decision. An environment's runtime holds two kinds of
        thing built from the model: compiled schemas and catalog names, which are derived and can
        be rebuilt from the rows in place, and source POOLS, which are open connections. A delta
        that renames a column or adds a metric has not changed a connection, so the pools it left
        open are still pools to the right database and tearing them down would cost every later
        query a reconnect for nothing. A delta that touches a connection registry HAS, and a pool
        pointed at the old one is not a stale cache -- it is a connection to the wrong database.
        """
        return any(
            table_of(path) in CONNECTIVITY for path in (*self.added, *self.changed, *self.removed)
        )

    def as_dict(self) -> dict[str, Any]:
        # REMOVED FIRST (REQ-1496): what a load takes away is what a reader most needs to see
        # before agreeing to it, so it is named before what the load adds or changes.
        return {
            "removed": self.removed,
            "added": self.added,
            "changed": self.changed,
            "unchanged": self.unchanged,
        }


def report_touches_connectivity(report: dict[str, Any]) -> bool:
    """The same question asked of a STORED report -- the dict an approval row carries (REQ-1544).

    An approved request is applied by the approval module, and what comes back is the report as it
    was written to the row rather than the object that computed it. The two report shapes are told
    apart by ``tables``, which only a copy's report has: a copy's delta is already grouped by the
    registry it wrote, and a deploy's is a flat list of tree paths.
    """
    if "tables" in report:
        return any(table["table"] in CONNECTIVITY for table in report["tables"])
    # A merge's report carries its paths under ``paths`` and counts beside them; a deploy's
    # carries the lists themselves.
    lists = report["paths"] if "paths" in report else report
    paths = (*lists["added"], *lists["changed"], *lists["removed"])
    return any(table_of(path) in CONNECTIVITY for path in paths)


@dataclass
class DeployReport:
    env: str
    ref: str
    seed: bool
    delta: DeployDelta
    #: The commit the environment's branch and the incoming tree last shared, and every object they
    #: each moved away from it differently (REQ-1556). Both are the pull's question and nothing
    #: else's: a deploy of an arbitrary ref is the operator stating which model the environment
    #: runs, so its divergence from what stood there is the point of the act. ``base`` is None when
    #: the caller asked no such question, and the empty list under it then means NOTHING WAS
    #: COMPARED rather than nothing collided.
    base: str | None = None
    conflicts: list["Conflict"] = field(default_factory=list)
    #: The generated views whose definition the load writes again, because the tree's is not what
    #: generates it here (REQ-2281, amended 2026-12-29), by name.
    regenerated: list[str] = field(default_factory=list)
    #: The generated views whose file, written outside this control plane, gives SQL of its own
    #: and no longer says they are generated: they stay generated, and that SQL is not used.
    kept_generated: list[str] = field(default_factory=list)

    @property
    def compared(self) -> bool:
        return self.base is not None

    def as_dict(self) -> dict[str, Any]:
        return {
            "env": self.env,
            "ref": self.ref,
            "seed": self.seed,
            **self.delta.as_dict(),
            "base": self.base,
            "compared": self.compared,
            "conflicts": [c.as_dict() for c in self.conflicts],
            "regenerated": self.regenerated,
            "kept_generated": self.kept_generated,
        }


async def plan_deploy(
    db: "Database",
    org_id: str,
    env: str | None,
    tree: dict[str, dict[str, Any]],
    *,
    ref: str,
    seed: bool = False,
    base_sha: str | None = None,
    agent_right: AgentChangeRight | None = None,
) -> DeployReport:
    """What :func:`deploy_tree` would do, without doing any of it.

    Validation runs here in full, so a plan that returns is a plan that can be applied: the report a
    person approves and the deploy they approved are computed from the same check. ``agent_right``,
    when given, is told every agent the load would change (REQ-2465).
    """
    async with db.acquire() as conn:
        return await _load(
            conn, org_id, env, tree, ref, seed, base_sha, apply=False, agent_right=agent_right
        )


async def deploy_tree(
    db: "Database",
    org_id: str,
    env: str | None,
    tree: dict[str, dict[str, Any]],
    *,
    ref: str,
    seed: bool = False,
    base_sha: str | None = None,
    agent_right: AgentChangeRight | None = None,
    view_right: MaterializeRight | None = None,
    contract_right: ContractRight | None = None,
) -> DeployReport:
    """Make ``tree`` the model of ``env``. One transaction: it holds whole or not at all.

    ``base_sha`` names the commit this environment and the incoming tree last shared, and asks for
    the conflict report (REQ-1556). Passed by the pull and by nothing else; the comparison runs on
    this connection inside this transaction, BEFORE the apply, because afterwards the environment
    holds the incoming model and there is nothing left to notice.

    ``agent_right`` is asked for every agent the load changes (:func:`_ask_for_agents`), and
    ``view_right`` for the views it materializes (:func:`_ask_for_views`), and ``contract_right``
    for every freshness contract, and every trigger that runs as a role, it stores that the
    environment did not hold (REQ-858, REQ-1003).
    """
    async with db.acquire() as conn, conn.transaction():
        return await _load(
            conn,
            org_id,
            env,
            tree,
            ref,
            seed,
            base_sha,
            apply=True,
            agent_right=agent_right,
            view_right=view_right,
            contract_right=contract_right,
        )


async def _load(
    conn: "Connection",
    org_id: str,
    env: str | None,
    tree: dict[str, dict[str, Any]],
    ref: str,
    seed: bool,
    base_sha: str | None,
    *,
    apply: bool,
    agent_right: AgentChangeRight | None = None,
    view_right: MaterializeRight | None = None,
    contract_right: ContractRight | None = None,
) -> DeployReport:
    schema = org_schema(org_id, env)
    scope = PROJECTED if seed else PROJECTED - SEEDED_AT_CREATION
    incoming = {p: b for p, b in tree.items() if in_scope(p, scope)}
    current = {p: b for p, b in (await project(conn, schema)).items() if in_scope(p, scope)}
    from provisa.core.env_identity import readdressed, renames  # it imports this module

    # REQ-1557: a tree a fetch or a caller brought is text a member may have written, and this
    # load writes the model as a whole, which the write seam does not hold to a person.
    held = readdressed(current, renames(incoming, current), incoming)
    _refuse_brought(org_id, ref, incoming, held)
    from provisa.api.admin._generated_view import keeping_generated
    from provisa.core.env_repo import written_here

    kept, came = keeping_generated(incoming, held)
    if came and written_here(org_id, ref):
        came = {}  # this control plane's own commit: a generated view was replaced through a save
    return await land(
        conn,
        org_id,
        env,
        kept if came else incoming,
        current,
        ref,
        seed,
        base_sha,
        apply=apply,
        agent_right=agent_right,
        view_right=view_right,
        contract_right=contract_right,
        came=came,
    )


async def _ask_for_views(
    conn: "Connection",
    held: Mapping[tuple[str, str, str], Mapping[str, Any]],
    view_right: MaterializeRight | None,
) -> None:  # REQ-2516
    """Ask for the right to materialize each view this load brought in materialized or gave another
    query. A load that did and was handed nobody's right is a defect of its caller; either way a
    refusal takes back what the load wrote, in whose transaction it is asked."""
    from provisa.api.admin.materialize_right import views_loaded

    where = await views_loaded(conn, held)
    if not where:
        return
    if view_right is None:
        raise RuntimeError(
            f"a load that materializes {', '.join(sorted(where))} was not handed its caller's "
            "right to materialize views"
        )
    view_right(where)


def _ask_for_agents(
    incoming: dict[str, dict[str, Any]],
    current: dict[str, dict[str, Any]],
    agent_right: AgentChangeRight | None,
) -> None:  # REQ-2465
    """Ask for the right to define each agent this load creates, changes or removes, in its domain;
    one it moves, in both. A load that changes an agent and was handed nobody's right is a defect
    of its caller, and writes nothing."""
    for path in sorted(p for p in {*incoming, *current} if table_of(p) == "agents"):
        sides = (current.get(path), incoming.get(path))
        if sides[0] == sides[1]:
            continue
        if agent_right is None:
            raise RuntimeError(
                f"a load that changes {path!r} was not handed its caller's right to define agents"
            )
        domains = frozenset(side["domain_id"] for side in sides if side is not None)
        agent_right(_name_of(path)[0], domains)


def _refuse_brought(
    org_id: str, ref: str, incoming: dict[str, Any], current: dict[str, Any]
) -> None:  # REQ-1557
    """Refuse a tree loaded into a held organization from outside its own stored history (a
    commit a fetch brought, files a caller gave) when it adds or changes an object that names a
    variable of the server's environment, or changes one that already does. An object the tree
    carries exactly as the organization holds it is the organization's stored text, and loads."""
    from provisa.core.env_reference_guard import (
        EnvReferenceEditRefused,
        EnvReferenceRefused,
        env_names,
    )
    from provisa.core.env_repo import written_here
    from provisa.security.sandbox_egress import held

    if not held(org_id) or written_here(org_id, ref):
        return
    for path, body in incoming.items():
        if path in current and current[path] == body:
            continue
        for name in env_names(body):
            raise EnvReferenceRefused(name)
        if path in current and next(env_names(current[path]), None) is not None:
            raise EnvReferenceEditRefused(path)


async def land(
    conn: "Connection",
    org_id: str,
    env: str | None,
    incoming: dict[str, dict[str, Any]],
    current: dict[str, dict[str, Any]],
    ref: str,
    seed: bool,
    base_sha: str | None,
    *,
    apply: bool,
    agent_right: AgentChangeRight | None = None,
    view_right: MaterializeRight | None = None,
    contract_right: ContractRight | None = None,
    came: Mapping[str, dict[str, Any]] | None = None,
) -> DeployReport:
    """THE ONE WAY A MODEL IS WRITTEN INTO AN ENVIRONMENT (REQ-1548): validate ``incoming`` whole,
    report what it does to ``current``, and -- when ``apply`` -- make it the environment's model.

    A deploy, an undo, a redo and a pull hand it a commit's tree; a merge hands it the tree the
    merge produced (:mod:`provisa.core.env_merge`). Both trees are already narrowed to what this
    apply carries, and ``current`` is this environment's own projection read on this connection.
    ``came``: the files of the views the caller kept generated, as they came
    (:func:`provisa.api.admin._generated_view.keeping_generated`), for the report to name.
    """
    from provisa.core.env_conflicts import against_base
    from provisa.core.env_identity import readdressed, renames  # it imports this module

    schema = org_schema(org_id, env)
    scope = PROJECTED if seed else PROJECTED - SEEDED_AT_CREATION
    from provisa.core.generated_views import GeneratedViews, ViewsNotGenerated, uncompiled_views

    # Asked first: it refuses a load that renames a table to where it cannot be (DeployError).
    whole = _retiring_what_it_lacks(incoming, current, ref, await uncompiled_views(conn, schema))

    # REQ-1556: which of this environment's own work the incoming tree carries away. Asked against
    # the commit the two lines last shared, because ``current`` alone cannot say whether an object
    # that differs is one the incoming model changed or one somebody changed HERE -- and for a
    # fast-forward pull, where nothing diverged, the second is a local edit no commit ever holds.
    conflicts = against_base(org_id, base_sha, incoming, current) if base_sha else []

    delta = _diff(current, incoming, renames(incoming, current))
    incoming = whole
    moves = renames(incoming, current)
    current = readdressed(current, moves, incoming)
    rows = _decompose(
        incoming,
        _moved_ids(await _existing_ids(conn, schema), moves),
        await _roles_after(conn, schema, incoming),
    )
    await _check_procedures(org_id, env, rows, delta)
    if "roles" not in scope:
        # REQ-2208: a load that leaves the environment's roles as they are (REQ-1539) leaves the
        # tags on them too; the tree's role files, and so their tags, are out of its scope.
        rows["tag_assignments"].extend(await _role_tags_here(conn, schema))
    await _refuse_taken_by_agent_triggers(conn, schema, rows["scheduled_triggers"])
    if apply or agent_right is not None:  # REQ-2465: a plan may be asked which agents it changes
        _ask_for_agents(incoming, current, agent_right)

    # REQ-2190: the catalog's views apply a naming rule too, in PostgreSQL's regex engine.
    names = [row["table_name"] for row in rows.get("registered_tables", [])]
    for rule in rows.get("naming_rules", []):
        await refuse_divergent_rule(conn, rule["pattern"], rule["replacement"], names)

    ordered = [t for t in org_metadata.sorted_tables if t.name in scope]
    # REQ-2438: the metrics are compiled as the environment's next build compiles them, over its
    # own rows once written; one the load brings or breaks refuses it whole.
    from provisa.api.admin._metric_compile import MetricCheck
    from provisa.api.admin.materialize_right import views_held
    from provisa.compiler.metric_expand import MetricNotCompiled
    from provisa.core.repositories import function as function_repo
    from provisa.core.repositories import scheduled_trigger as trigger_repo
    from provisa.entitlements.dropped import drop_agent, drop_agent_from_role_defaults

    brought = {_name_of(p)[0] for p in [*delta.added, *delta.changed] if table_of(p) == "metrics"}
    from provisa.api.admin._generated_view import replaced_definitions

    regenerated: list[str] = []
    kept_generated: list[str] = []
    try:
        # The check and the writes it judges are one transaction, a caller's own or this one, so
        # a refusal leaves nothing written whoever calls. A plan makes the same writes and takes
        # them back, so what it reports and refuses is what the load does; it records no change.
        async with (
            contextlib.nullcontext() if apply else model_change.committed_by_caller(),
            conn.transaction(),
        ):
            async with conn.in_schema(schema):
                compiled = await MetricCheck.begin(conn)
                views = await views_held(conn)
                contracts = await function_repo.freshness_contracts(conn)
                triggers = await trigger_repo.run_as_role(conn)
                generated = await GeneratedViews.begin(conn)
                await _remove_parts_of_agents(conn, incoming, current)
            await _apply(conn, ordered, schema, rows, delta)
            if apply:  # a sequence moves whether or not its transaction is taken back
                await _resync_sequences(conn, ordered, schema)
            async with conn.in_schema(schema):
                await _leave_classes(conn)
                # REQ-2219: a removed agent leaves the lists that name it. A load that writes the
                # roles writes their own lists as the tree states them; one that leaves the
                # environment's roles as they are (REQ-1539) takes the agent out of theirs.
                for path in (p for p in delta.removed if table_of(p) == "agents"):
                    await drop_agent(conn, _name_of(path)[0], set_by=model_change.actor())
                    if "roles" not in scope:
                        await drop_agent_from_role_defaults(conn, _name_of(path)[0])
                await compiled.require(conn, saved=brought)
                # Before the views are asked for: a definition written again is another query.
                regenerated = await generated.settle(conn)
                kept_generated = await replaced_definitions(conn, dict(came or {}))
                if apply:
                    await _ask_for_views(conn, views, view_right)
                    await function_repo.ask_for_freshness_contracts(conn, contracts, contract_right)
                    await trigger_repo.ask_for_roles(conn, triggers, contract_right)
            if not apply:
                raise _TakenBack
    except _TakenBack:
        pass
    except ViewsNotGenerated as refused:
        raise DeployError(
            [f"view {name}: {why}" for name, why in refused.broken.items()]
        ) from refused
    except MetricNotCompiled as refused:
        raise DeployError(
            [
                f"metric {name!r} does not compile against the model this load makes: {why}"
                for name, why in refused.broken.items()
            ]
        ) from refused
    return DeployReport(
        env or "prod", ref, seed, delta, base_sha, conflicts, regenerated, kept_generated
    )


#: What the store holds of a command whose file leaves these out: ``tracked_functions``' defaults.
_COMMAND_DEFAULTS = {
    "source_id": "",
    "schema_name": "public",
    "function_name": "",
    "kind": "mutation",
}


async def _check_procedures(
    org_id: str, env: str | None, rows: dict[str, list[dict[str, Any]]], delta: DeployDelta
) -> None:  # REQ-205
    """Hold each command this load brings or changes that calls a stored procedure to its source's
    catalog, as its registration is (``executor.procedure_catalog.checked``), ``rows`` taking the
    catalog's binding. :class:`DeployError` naming each that is refused. An environment with no
    runtime here, or a source it cannot read, keeps its commands, held to the catalog when called."""
    from provisa.core.procedure import BINDING_KEY

    touched = [*delta.added, *delta.changed]
    names = {_name_of(p)[0] for p in touched if table_of(p) == COMMANDS_DIR}
    calling = {
        row["name"]: row
        for row in rows["tracked_functions"]
        if row["name"] in names and BINDING_KEY in (row.get("binding") or {})
    }
    if not calling:
        return
    from provisa.api.app import state
    from provisa.api.org_runtime import runtime_key
    from provisa.executor.procedure_catalog import checked

    runtime = state.org_registry.get(runtime_key(org_id, env))
    found, problems = await checked(
        [{**_COMMAND_DEFAULTS, **row} for row in calling.values()],
        {row["id"]: row["type"] for row in rows["sources"]},
        None if runtime is None else runtime.source_pools.now("a load checks its procedures"),
        {_name_of(p)[0] for p in touched if table_of(p) == "sources"},
    )
    if problems:
        raise DeployError(problems)
    for name, held in found.items():
        calling[name].update(binding=held.binding, arguments=held.arguments)


async def _leave_classes(conn: "Connection") -> None:
    """REQ-2281 (amended 2026-12-29): a removed adopted view leaves its entity's Class, as deleting
    it does (:func:`provisa.core.repositories.table.delete`). The load wrote the Class and the refs
    of the views it retired as their files held them; a view that left before is as it was."""
    from provisa.core.repositories import glossary as glossary_repo

    t = org.registered_tables
    removed = await conn.execute_core(
        select(t.c.id).where(t.c.golden_record.is_not(None), t.c.retired.is_(True)).order_by(t.c.id)
    )
    for (table_id,) in removed.fetchall():
        await glossary_repo.resync_table_refs(conn, table_id)


async def _remove_parts_of_agents(
    conn: "Connection", incoming: dict[str, dict[str, Any]], current: dict[str, dict[str, Any]]
) -> None:
    """Remove what goes with each agent this load removes, as deleting it does: what people
    approved for it and set of it are for that agent, not the next of its name (REQ-2471)."""
    from provisa.core.repositories.integrity import ObjectRef, remove_parts

    for path in sorted(current.keys() - incoming.keys()):
        if table_of(path) == "agents":
            await remove_parts(conn, ObjectRef("agent", _name_of(path)[0]))


async def _refuse_taken_by_agent_triggers(
    conn: "Connection", schema: str, triggers: list[dict[str, Any]]
) -> None:
    """:class:`DeployError` naming each of ``triggers`` whose id an agent trigger of this
    environment has: a load leaves that one as it is (REQ-2471), so both cannot be held."""
    t = _scoped(org.scheduled_triggers, schema)
    held = await conn.execute_core(select(t.c.id).where(t.c.kind == AGENT_TRIGGER))
    taken = {r[0] for r in held.fetchall()} & {row["id"] for row in triggers}
    if taken:
        raise DeployError(
            [
                f"the trigger id {i!r} is an agent trigger's of this environment"
                for i in sorted(taken)
            ]
        )


def _retiring_what_it_lacks(
    incoming: dict[str, dict[str, Any]],
    current: dict[str, dict[str, Any]],
    ref: str,
    uncompiled: Collection[tuple[str, str, str]],
) -> dict[str, dict[str, Any]]:
    """``incoming`` with each model object ``current`` holds and it lacks kept, RETIRED (REQ-2248,
    amended 2026-11-15: deploy and undo retire a model object; they no longer delete it).

    A table, tag or metric whose file the tree lacks keeps its file, retired by the acting person;
    a column or relationship a table's file lacks is kept in it, retired; and what a retired object
    stands on (its domain, terms, edge targets) is kept with it. The merge's own rule
    (:func:`provisa.core.env_merge.merged_tree`), every path chosen and removals on: a tree this
    applies is the whole statement of the model. A file the tree carries unretired is written
    unretired, so an undo to a commit that holds it restores the same object (identity is the
    path). A merge hands over a tree that already holds all of ``current``: nothing changes."""
    from provisa.core.env_merge import merged_tree  # env_merge imports land from this module

    return merged_tree(
        incoming,
        current,
        set(incoming) | set(current),
        True,
        by=model_change.actor(),
        why=f"removed by a deploy of {ref}",
        uncompiled=uncompiled,
    )


def _diff(
    current: dict[str, dict], incoming: dict[str, dict], moves: Mapping[str, str]
) -> DeployDelta:
    """What the load does, by path. A table it renames (``moves``) is changed, at its new path, and
    so is each file that referred to it by the old one: nothing is removed."""
    delta = DeployDelta()
    renamed = set(moves.values())
    current = {
        **{p: b for p, b in current.items() if p not in moves},
        **{new: current[old] for old, new in moves.items()},
    }
    for path in sorted(set(current) | set(incoming)):
        if path not in current:
            delta.added.append(path)
        elif path not in incoming:
            delta.removed.append(path)
        elif path in renamed or current[path] != incoming[path]:
            delta.changed.append(path)
        else:
            delta.unchanged += 1
    return delta


def table_of(path: str) -> str:
    """Which table a path's entity lives in. The first segment decides, because every root kind
    directory is a reserved keyword a domain cannot take."""
    if path == NAMING_PATH:
        return "naming_rules"
    head = path.split("/", 1)[0]
    if head in _ROOT_DIRS:
        return _ROOT_DIRS[head]
    return "domains" if path.endswith(f"domain{SUFFIX}") else "registered_tables"


_COMMAND_TABLES: frozenset[str] = frozenset({"tracked_functions", "tracked_webhooks"})


def in_scope(path: str, scope: frozenset[str]) -> bool:
    """Whether ``path``'s entity is one this apply carries.

    Which registry a command file belongs to is a fact about its BODY, not its path -- REQ-1526
    gives both registries one address space, ``commands/<name>`` -- so ``table_of`` can only name
    the directory, and a directory is never in a scope of table names. The two registries are
    therefore in scope together or not at all; without this every command file is filtered out of
    the tree while ``_apply`` still clears both registries, and a deploy deletes the target's
    commands and writes none back.
    """
    table = table_of(path)
    if table == COMMANDS_DIR:
        return _COMMAND_TABLES <= scope
    return table in scope


# --------------------------------------------------------------------------------------------
# Reading the tree back into rows
# --------------------------------------------------------------------------------------------


def _name_of(path: str) -> list[str]:
    """The unquoted segments a root-kind path addresses, less its directory and extension."""
    return [_unsegment(s) for s in path[: -len(SUFFIX)].split("/")[1:]]


def _domain_of(path: str) -> str:
    """The domain a table's file sits in.

    A table at the tree root belongs to the seeded no-domain row, whose id is the empty string --
    ``registered_tables.domain_id`` is NOT NULL and ``domains`` always holds ``''`` (schema.sql), so
    the root is an address like any other and not an absence.
    """
    parts = path.split("/")
    return "/".join(_unsegment(p) for p in parts[:-2])


def _split(body: dict[str, Any], *children: str) -> tuple[dict[str, Any], dict[str, list]]:
    """An entity file's own columns, and the child collections nested inside it."""
    nested = {name: list(body.get(name) or []) for name in children}
    return {k: v for k, v in body.items() if k not in children}, nested


class _Ids:
    """Surrogate keys, handed out once per entity and reused where the schema already has one."""

    def __init__(self, existing: dict[str, dict[str, int]]) -> None:
        self._existing = existing
        self._next: dict[str, int] = {}

    def of(self, table: str, key: str) -> int:
        known = self._existing.get(table, {}).get(key)
        if known is not None:
            return known
        start = max([*self._existing.get(table, {}).values(), 0]) + 1
        nxt = self._next.get(table, start)
        self._next[table] = nxt + 1
        return nxt


async def _existing_ids(conn: "Connection", schema: str) -> dict[str, dict[str, int]]:
    """The surrogate each root entity already holds in this schema, addressed the way the tree
    addresses it. A deploy keeps them: rows outside this module reference a registered table, and a
    file that did not change must not renumber the thing it describes."""
    from provisa.core.env_project import _table_paths

    tables = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(select(_scoped(org.registered_tables, schema)))
        ).fetchall()
    ]
    terms = [
        dict(r._mapping)
        for r in (await conn.execute_core(select(_scoped(org.glossary_terms, schema)))).fetchall()
    ]
    commands: dict[str, int] = {}
    for table in (org.tracked_functions, org.tracked_webhooks):
        for row in (await conn.execute_core(select(_scoped(table, schema)))).fetchall():
            commands[f"{table.name}/{dict(row._mapping)['name']}"] = dict(row._mapping)["id"]
    paths = _table_paths(tables)
    # REQ-2208: a row rule keeps its serial, which a tag on it names.
    rules = {
        _rule_key(
            _rule_owner(
                None if r["table_id"] is None else paths[r["table_id"]],
                r["domain_id"],
                r["action_name"],
                r["tag_id"],
            ),
            r["role_id"],
            r["rights"],
        ): r["id"]
        for r in (
            dict(row._mapping)
            for row in (await conn.execute_core(select(_scoped(org.rls_rules, schema)))).fetchall()
        )
    }
    return {
        "registered_tables": {p: i for i, p in paths.items()},
        "glossary_terms": {t["name"]: t["id"] for t in terms},
        "commands": commands,
        "rls_rules": rules,
    }


def _moved_ids(
    existing: dict[str, dict[str, int]], moves: Mapping[str, str]
) -> dict[str, dict[str, int]]:
    """``existing`` with each table a load renames, and the row rules on it, addressed where the
    load holds it: they keep their surrogates."""

    def rule(key: str) -> str:
        owner, *rest = key.split("|")  # a path holds no "|": its segments are quoted
        kind, _, path = owner.partition(":")
        return "|".join((f"{kind}:{moves.get(path, path)}" if kind == "table" else owner, *rest))

    return {
        **existing,
        "registered_tables": {moves.get(p, p): i for p, i in existing["registered_tables"].items()},
        "rls_rules": {rule(k): i for k, i in existing["rls_rules"].items()},
    }


async def _role_tags_here(conn: "Connection", schema: str) -> list[dict[str, Any]]:  # REQ-2208
    """The tags on this environment's roles, as rows to write back, less their serials."""
    table = _scoped(org.tag_assignments, schema)
    result = await conn.execute_core(select(table).where(table.c.object_type == "role"))
    return [{k: v for k, v in dict(r._mapping).items() if k != "id"} for r in result.fetchall()]


def _rule_owner(
    table_path: str | None, domain_id: str | None, action_name: str | None, tag_id: str | None
) -> str:  # REQ-2208
    """The file a row rule is written in, as the rule's surrogate is addressed: its table's path,
    its command's, its tag's, or its domain's."""
    if table_path is not None:
        return f"table:{table_path}"
    if action_name is not None:
        return f"command:{action_name}"
    if tag_id is not None:
        return f"tag:{tag_id}"
    return f"domain:{domain_id}"


def _rule_key(owner: str, role_id: Any, rights: Any) -> str:  # REQ-2208
    """A row rule's address: a role holds a right in one rule on a target (REQ-2188)."""
    return f"{owner}|{role_id}|{rights}"


def _rule_fragment(role_id: Any, rights: Any) -> str:  # REQ-2208
    """The fragment a tag on a row rule names it by in the rule's file (env_project._fragment)."""
    return f"#rule:{role_id}:{rights}"


async def _roles_after(
    conn: "Connection", schema: str, incoming: dict[str, dict[str, Any]]
) -> frozenset[str]:
    """The roles the environment will hold once this tree is applied.

    A load that seeds writes the tree's roles, so those are the ones a row policy may name. Every
    other load leaves the environment's roles as they are (REQ-1539) and its tree holds no role
    file in scope, so a policy is checked against the roles ALREADY HERE: a policy naming a role
    this environment does not define is a reference to nothing, whatever the tree's author had.
    """
    seeded = frozenset(_name_of(p)[0] for p in incoming if table_of(p) == "roles")
    if seeded:
        return seeded
    result = await conn.execute_core(select(_scoped(org.roles, schema).c.id))
    return frozenset(row[0] for row in result.fetchall())


def _registered_twice(tree: dict[str, dict[str, Any]], table_paths: list[str]) -> list[str]:
    """Each table two files of the tree register: what a text merge of two renames leaves."""
    from provisa.core.env_identity import registration  # it imports this module

    first: dict[tuple[str, str, str], str] = {}
    problems: list[str] = []
    for path in table_paths:
        held = registration(path, tree[path])
        if held is not None and first.setdefault(held, path) != path:
            problems.append(f"{first[held]!r} and {path!r} both register {'.'.join(held)!r}")
    return problems


def _decompose(  # noqa: C901 -- allow-complex: one branch per projected kind, and the inverse of
    # a projection is only readable when its kinds are read in the same order the projection wrote
    # them; splitting it into per-kind helpers would hide that correspondence without removing a
    # single branch.
    tree: dict[str, dict[str, Any]],
    existing: dict[str, dict[str, int]],
    roles: frozenset[str],
) -> dict[str, list[dict[str, Any]]]:
    """Every row the tree describes, with references resolved and surrogates assigned.

    Nothing is written here. A tree that does not hold raises before a statement is issued, which is
    what lets the caller show a report and apply exactly what it showed.

    EVERY reference is checked and EVERY one that resolves to nothing is collected, so the refusal
    is a report of the whole tree (REQ-1496, REQ-1502) rather than its first defect, and never the
    database's foreign-key error halfway through an apply. ``roles`` is the set a row policy may
    name -- see :func:`_roles_after`.
    """
    ids = _Ids(existing)
    problems: list[str] = []
    # The tree belongs to the caller, who holds it to show a report and may deploy it again. Nothing
    # below reads a file twice, but the splitting does pop nested keys off the bodies it is handed.
    tree = deepcopy(tree)
    rows: dict[str, list[dict[str, Any]]] = {name: [] for name in PROJECTED}

    table_paths = sorted(p for p in tree if table_of(p) == "registered_tables")
    term_paths = sorted(p for p in tree if table_of(p) == "glossary_terms")
    table_id = {p: ids.of("registered_tables", p) for p in table_paths}
    problems.extend(_registered_twice(tree, table_paths))
    term_id = {p: ids.of("glossary_terms", _name_of(p)[0]) for p in term_paths}

    known_sources = {_name_of(p)[0] for p in tree if table_of(p) == "sources"}
    known_domains = {_domain_id_of(p) for p in tree if table_of(p) == "domains"}
    known_commands = {_name_of(p)[0] for p in tree if table_of(p) == COMMANDS_DIR}

    def resolve_table(path: str, inside: str, what: str) -> int:
        if path not in table_id:
            problems.append(
                f"{inside!r} names {path!r} as its {what}, and the tree holds no such table; a "
                f"merge that deleted it on one side and kept the reference on the other produces "
                f"exactly this, and it is refused whole rather than loaded with a dangling edge"
            )
            return 0  # never written: the tree is refused once every reference is checked
        return table_id[path]

    def resolve_term(path: str, inside: str) -> int:
        if path not in term_id:
            problems.append(
                f"{inside!r} names the glossary term {path!r}, which the tree does not hold"
            )
            return 0  # never written: the tree is refused once every reference is checked
        return term_id[path]

    def named(inside: str, what: str, value: Any, known: set[str] | frozenset[str]) -> None:
        """Report ``value`` when ``inside`` names it as its ``what`` and nothing by that name is
        in ``known``. An absent value names nothing."""
        if value is not None and value not in known:
            problems.append(f"{inside!r} names the {what} {value!r}, which the tree does not hold")

    def policies(
        entries: list[dict[str, Any]], inside: str, owner: str, **scope: Any
    ) -> dict[str, int]:
        """The file's row rules into rows, each given its surrogate; returns the rules by the
        fragment a tag in the same file names one by (REQ-2208)."""
        by_fragment: dict[str, int] = {}
        for policy in entries:
            if policy.get("role_id") not in roles:
                problems.append(
                    f"{inside!r} carries a row policy for the role {policy.get('role_id')!r}, "
                    f"which this environment does not define"
                )
            rights = policy.get("rights", "R")
            rule_id = ids.of("rls_rules", _rule_key(owner, policy.get("role_id"), rights))
            by_fragment[_rule_fragment(policy.get("role_id"), rights)] = rule_id
            rows["rls_rules"].append(
                {
                    "table_id": None,
                    "domain_id": None,
                    "action_name": None,
                    "tag_id": None,
                    **policy,
                    **scope,
                    "id": rule_id,
                }
            )
        return by_fragment

    for path in sorted(tree):
        table = table_of(path)
        body = tree[path]

        if table == "domains":
            own, nested = _split(body, "row_policies", "tags")
            domain = _domain_id_of(path)
            rows["domains"].append({**own, "id": domain})
            domain_rules = policies(
                nested["row_policies"],
                path,
                _rule_owner(None, domain, None, None),
                domain_id=domain,
            )
            rows["tag_assignments"].extend(  # its own tags, and (REQ-2208) its row rules'
                _tags(nested["tags"], path, problems, domain_id=domain, rule_ids=domain_rules)
            )

        elif table == "registered_tables":
            own, nested = _split(
                body,
                "columns",
                "relationships",
                "row_policies",
                "write_grants",
                "glossary",
                "glossary_values",
                "groundings",
                "class_term",
                "meta_links",
                "tags",
            )
            tid = table_id[path]
            domain = _domain_of(path)
            if domain not in known_domains:
                problems.append(
                    f"{path!r} sits in the domain {domain!r}, and the tree holds no "
                    f"domain{SUFFIX} for it"
                )
            named(path, "source", own.get("source_id"), known_sources)
            rows["registered_tables"].append({**own, "id": tid, "domain_id": domain})
            tname = own.get("table_name", "")
            for column in nested["columns"]:
                col = column.copy()
                entity_rules = col.pop("entity_rules", None)  # REQ-2281: carried column rules
                rows["table_columns"].append({**col, "table_id": tid, "domain_id": domain})
                if entity_rules is not None:
                    rows["entity_column_rules"].append(
                        {
                            "table_name": tname,
                            "column_name": col["column_name"],
                            "rules": entity_rules,
                        }
                    )
            # A relationship tag names its edge the way the projection wrote it: alias, else id.
            rel_ids = {
                (rel.get("alias") or rel["id"]): rel["id"] for rel in nested["relationships"]
            }
            for rel in nested["relationships"]:
                target = rel.pop("target", None)
                via = rel.pop("via", None)
                rows["relationships"].append(
                    {
                        **rel,
                        "source_table_id": tid,
                        "target_table_id": (
                            None if target is None else resolve_table(target, path, "target")
                        ),
                        "via_table_id": (
                            None if via is None else resolve_table(via, path, "via table")
                        ),
                    }
                )
            table_rules = policies(
                nested["row_policies"], path, _rule_owner(path, None, None, None), table_id=tid
            )
            for grant in nested["write_grants"]:  # REQ-2074
                if grant.get("role_id") not in roles:
                    problems.append(
                        f"{path!r} carries a write restriction for the role {grant.get('role_id')!r}, "
                        "which this environment does not define"
                    )
                rows["table_write_grants"].append({**grant, "table_id": tid})
            for ref in nested["glossary"]:
                rows["glossary_term_refs"].append(
                    {
                        "table_id": tid,
                        "column_name": ref["column_name"],
                        "term_id": resolve_term(ref["term"], path),
                    }
                )
            for ref in nested["glossary_values"]:  # REQ-2385: a term bound at a column value
                rows["glossary_term_value_refs"].append(
                    {
                        "table_id": tid,
                        "column_name": ref["column_name"],
                        "value": ref["value"],
                        "term_id": resolve_term(ref["term"], path),
                    }
                )
            for grounding in nested["groundings"]:  # REQ-2281: a column's confirmed role
                term = grounding.pop("term")
                rows["entity_groundings"].append(
                    {**grounding, "table_id": tid, "term_id": resolve_term(term, path)}
                )
            for ref in nested["class_term"]:  # REQ-2130: the table's own class_term_id
                rows["registered_tables"][-1].update(
                    class_term_id=resolve_term(ref["term"], path),
                    class_term_derived=bool(ref.get("derived", False)),
                )
            for link in nested["meta_links"]:
                rows["table_meta_links"].append(
                    {
                        "source_table_id": tid,
                        "target_table_id": resolve_table(link["target"], path, "meta link"),
                    }
                )
            rows["tag_assignments"].extend(
                _tags(
                    nested["tags"],
                    path,
                    problems,
                    table_id=tid,
                    rel_ids=rel_ids,
                    rule_ids=table_rules,
                )
            )

        elif table == "glossary_terms":
            own, nested = _split(body, "edges", "experts", "commands", "domains", "tags", "entity")
            gid = term_id[path]
            rows["glossary_terms"].append({**own, "id": gid})
            for block in nested["entity"]:  # REQ-2281 (amended 2026-12-03): the term's entity
                block_own, block_nested = _split(block, "aliases")
                # The entity's name is its term's, which a rename of the term may not change.
                name = block_own.pop("name")
                if name != _name_of(path)[0]:
                    problems.append(
                        f"{path!r} holds the entity {name!r}, which is not its term's name"
                    )
                block_own["canonical"] = [
                    {
                        "table_id": resolve_table(c["table"], path, "canonical source"),
                        "column_name": c["column_name"],
                    }
                    for c in block_own.get("canonical") or []
                ]
                # REQ-2281 (amended 2026-12-08): an alias list's table by its path; a block that
                # states none takes the column's schema default, no lists.
                if "alias_lists" in block_own:
                    block_own["alias_lists"] = [
                        {
                            "table_id": resolve_table(a["table"], path, "alias list"),
                            **{k: v for k, v in a.items() if k != "table"},
                        }
                        for a in block_own["alias_lists"]
                    ]
                rows["entities"].append({**block_own, "name": name, "term_id": gid})
                for alias in block_nested["aliases"]:
                    rows["entity_aliases"].append({**alias, "entity": name})
            for edge in nested["edges"]:
                rows["glossary_term_edges"].append(
                    {
                        "from_term_id": gid,
                        "to_term_id": resolve_term(edge["to"], path),
                        "rel_type": edge["rel_type"],
                    }
                )
            for expert in nested["experts"]:
                rows["glossary_term_experts"].append({**expert, "term_id": gid})
            for link in nested["commands"]:  # REQ-2178
                linkable = known_commands | shipped_kinds().keys()
                named(path, "linked command", link.get("command_name"), linkable)
                rows["glossary_term_commands"].append({**link, "term_id": gid})
            for domain in nested["domains"]:
                rows["glossary_term_domains"].append({**domain, "term_id": gid})
            rows["tag_assignments"].extend(_tags(nested["tags"], path, problems, term_id=gid))

        elif table == "tags":
            own, nested = _split(body, "values", "row_policies", "tags")
            tag = _name_of(path)[0]
            rows["tags"].append({**own, "id": tag})
            tag_rules = policies(  # REQ-1384
                nested["row_policies"], path, _rule_owner(None, None, None, tag), tag_id=tag
            )
            rows["tag_assignments"].extend(  # REQ-2208: tags on the tag's row rules
                _tags(nested["tags"], path, problems, rule_ids=tag_rules, rules_only=True)
            )
            for value in nested["values"]:
                rows["tag_param_values"].append({**value, "tag_id": tag})

        elif table == "sources":
            own, nested = _split(body, "tags")
            source = _name_of(path)[0]
            rows["sources"].append({**own, "id": source})
            rows["tag_assignments"].extend(_tags(nested["tags"], path, problems, source_id=source))

        elif table == "data_products":
            own, nested = _split(body, "tags", "tables", "commands")
            product = _name_of(path)[0]
            if own.get("domain_id") not in known_domains:
                problems.append(
                    f"{path!r} names the domain {own.get('domain_id')!r}, and the tree holds no "
                    f"domain{SUFFIX} for it"
                )
            rows["data_products"].append({**own, "id": product})
            # REQ-1634: its members, a table by its path and a command by its name.
            for member in nested["tables"]:
                rows["data_product_tables"].append(
                    {
                        "product_id": product,
                        "table_id": resolve_table(member["table"], path, "member table"),
                    }
                )
            for member in nested["commands"]:
                named(path, "member command", member.get("command_name"), known_commands)
                rows["data_product_commands"].append({**member, "product_id": product})
            rows["tag_assignments"].extend(
                _tags(nested["tags"], path, problems, product_id=product)
            )

        elif table == "kafka_sources":
            own, nested = _split(body, "topics")
            source = _name_of(path)[0]
            rows["kafka_sources"].append({**own, "id": source})
            for topic in nested["topics"]:
                rows["kafka_topics"].append({**topic, "source_id": source})

        elif table == "api_sources":
            own, nested = _split(body, "endpoints")
            source = _name_of(path)[0]
            rows["api_sources"].append({**own, "id": source})
            for endpoint in nested["endpoints"]:
                rows["api_endpoints"].append({**endpoint, "source_id": source})

        elif table == "erd_layouts":  # REQ-2189
            own, nested = _split(body, "domains", "tables")
            name = _name_of(path)[0]
            rows["erd_layouts"].append({**own, "name": name})
            for domain in nested["domains"]:
                named(path, "domain", domain.get("domain_id"), known_domains)
                rows["erd_layout_domains"].append({**domain, "layout_name": name})
            for placed in nested["tables"]:
                at = placed.pop("table")
                rows["erd_layout_tables"].append(
                    {**placed, "layout_name": name, "table_id": resolve_table(at, path, "table")}
                )

        elif table == "calendars":
            name, version = _name_of(path)
            rows["calendars"].append({**body, "name": name, "version": version})

        elif table == "connectors":  # REQ-2221
            rows["connectors"].append({**body, "name": _name_of(path)[0]})

        elif table == COMMANDS_DIR:
            own, nested = _split(body, "tags", "row_policies", "glossary")
            name = _name_of(path)[0]
            registry = "tracked_functions" if _FUNCTION_MARKER in own else "tracked_webhooks"
            rows[registry].append(
                {**own, "name": name, "id": ids.of("commands", f"{registry}/{name}")}
            )
            command_rules = policies(
                nested["row_policies"], path, _rule_owner(None, None, name, None), action_name=name
            )
            rows["tag_assignments"].extend(
                _tags(nested["tags"], path, problems, command_name=name, rule_ids=command_rules)
            )
            for ref in nested["glossary"]:  # REQ-1159: its output columns' terms
                rows["glossary_term_refs"].append(
                    {
                        "command_name": name,
                        "column_name": ref["column_name"],
                        "term_id": resolve_term(ref["term"], path),
                    }
                )

        elif table == "column_rules":  # REQ-2278
            rows["column_rules"].append(_column_rule(path, body, roles, problems))

        elif table == "naming_rules":
            for order, rule in enumerate(body.get("rules") or [], start=1):
                rows["naming_rules"].append({**rule, "id": order})

        elif table == "agents":  # REQ-2465
            own, nested = _split(body, "tags")
            name = _name_of(path)[0]
            rows["agents"].append(_agent(path, {**own, "name": name}, problems))
            for domain in (own.get("domain_id"), *(own.get("other_domains") or [])):
                named(path, "domain", domain, known_domains)
            for role in own.get("roles") or []:
                if role not in roles:
                    problems.append(
                        f"{path!r} is granted to the role {role!r}, which this environment does "
                        "not define"
                    )
            for command in own.get("commands") or []:
                named(path, "command", command, known_commands | shipped_kinds().keys())
            rows["tag_assignments"].extend(_tags(nested["tags"], path, problems, agent_name=name))

        else:
            # metrics, property_graphs, roles, materialized_views, stores, regions, triggers -- a flat kind keyed
            # by its path.
            key = "name" if table in ("metrics", "property_graphs") else "id"
            own, nested = (body, {"tags": []})
            if table in ("metrics", "roles"):  # REQ-2208: a metric's and a role's tags
                own, nested = _split(body, "tags")
            entry = {**own, key: _name_of(path)[0]}
            if table == "roles":
                for parent in entry.get("parents") or []:  # REQ-2155
                    named(path, "parent role", parent, roles)
                rows["tag_assignments"].extend(
                    _tags(nested["tags"], path, problems, role_id=entry["id"])
                )
            elif table == "metrics":
                rows["tag_assignments"].extend(
                    _tags(nested["tags"], path, problems, metric_name=entry["name"])
                )
                # REQ-2243: the term the metric names, by its path.
                named_term = entry.pop("term", None)
                entry["term_id"] = None if named_term is None else resolve_term(named_term, path)
            elif table == "scheduled_triggers" and (
                entry.get("kind") == AGENT_TRIGGER or entry.get("agent") or entry.get("person")
            ):
                # REQ-2471: as scheduled_trigger.refuse_acting_for_another refuses it.
                problems.append(
                    f"{path!r} is a trigger that acts for a person, and only that person saves "
                    "one, in the environment it runs in"
                )
            elif table == "property_graphs":  # REQ-2515
                from provisa.gql.pgq.declaring import declaration_problem

                named(path, "domain", entry.get("domain_id"), known_domains)
                why = declaration_problem(
                    entry["name"], str(entry.get("domain_id")), str(entry.get("definition"))
                )
                if why is not None:
                    problems.append(f"{path!r} holds no property graph: {why}")
            rows[table].append(entry)

    # REQ-1363: the domain files state a tree. A parent that is no domain of this tree, or a
    # domain that is its own ancestor, is refused with the rest, by name.
    from provisa.security.domain_tree import parent_map, tree_problem

    not_a_tree = tree_problem(parent_map(rows["domains"]))
    if not_a_tree is not None:
        problems.append(not_a_tree)
    problems.extend(_rights_in_two_rules(rows["rls_rules"]))  # REQ-2188
    from provisa.core.repositories.agent import AgentCircle, circle_of

    uses = {a["name"]: a["commands"] for a in rows["agents"] if a}  # REQ-2478
    problems.extend(str(AgentCircle(c)) for n in sorted(uses) if (c := circle_of(uses, n)))
    if problems:
        raise DeployError(problems)
    return rows


def _column_rule(
    path: str, body: dict[str, Any], roles: frozenset[str], problems: list[str]
) -> dict[str, Any]:  # REQ-2278
    """A column rule's file back into its row: its key and role are what its path names
    (:func:`provisa.core.env_project.column_rule_path`), its action and mask its body."""
    from pydantic import ValidationError

    from provisa.core.env_project import COLUMN_RULE_KEYS
    from provisa.core.models import ColumnRuleModel

    named = _name_of(path)
    if len(named) != 3 or named[0] not in COLUMN_RULE_KEYS:
        problems.append(
            f"{path!r} is not a column rule's address: column-rules/<tag|classification>/<key>/"
            f"<role>{SUFFIX}"
        )
        return {}
    kind, key, role_id = named
    if role_id not in roles:
        problems.append(
            f"{path!r} is a column rule for the role {role_id!r}, which this environment does "
            "not define"
        )
    try:
        rule = ColumnRuleModel.model_validate(
            {**body, "tag_id": None, "classification": None, COLUMN_RULE_KEYS[kind]: key}
            | {"role_id": role_id}
        )
    except ValidationError as exc:
        problems.append(f"{path!r} is not a column rule: {exc.errors()[0]['msg']}")
        return {}
    return {
        "tag_id": rule.tag_id,
        "classification": rule.classification,
        "role_id": rule.role_id,
        "action": rule.action,
        "mask": None if rule.mask is None else rule.mask.model_dump(exclude_none=True),
    }


def _agent(path: str, body: dict[str, Any], problems: list[str]) -> dict[str, Any]:  # REQ-2465
    """An agent's file back into its row, held to what its admin save holds one to."""
    from pydantic import ValidationError

    from provisa.core.models import Agent

    try:
        return Agent.model_validate(body).model_dump()
    except ValidationError as exc:
        problems.append(f"{path!r} is not an agent: {exc.errors()[0]['msg']}")
        return {}


def _domain_id_of(path: str) -> str:
    """The domain a ``domain.yaml`` describes: its directory, unquoted."""
    # The root ``domain.yaml`` is the seeded no-domain row, id ``''`` -- the same row the tables
    # beside it point at. It is a real domain with a real file, not a missing one.
    return "/".join(_unsegment(p) for p in path.split("/")[:-1])


def _tags(  # noqa: C901 -- allow-complex: one branch per kind of object a tag may be on, the
    # inverse of the projection's routing; splitting it would separate each kind from its refusal.
    entries: list[dict[str, Any]],
    path: str,
    problems: list[str],
    *,
    table_id: int | None = None,
    source_id: str | None = None,
    command_name: str | None = None,
    product_id: str | None = None,
    term_id: int | None = None,
    rel_ids: dict[str, str] | None = None,
    role_id: str | None = None,
    metric_name: str | None = None,
    agent_name: str | None = None,
    domain_id: str | None = None,
    rule_ids: dict[str, int] | None = None,
    rules_only: bool = False,
) -> list[dict[str, Any]]:
    """Nested tag entries back into ``tag_assignments`` rows.

    REQ-2208: ``#rule:<role>:<rights>`` names one of the file's row rules (``rule_ids``, by that
    fragment); ``rules_only`` is a file whose only taggable parts are its row rules (a tag's).
    REQ-1375 (amended 2026-12-08): a domain's file carries the domain's own tags beside its row
    rules'.

    ``on`` is REQ-1385's fragment and says which PART of the entity carries the tag; its absence
    says the entity itself does. ``object_key`` is recomputed rather than read, because the stored
    one embeds a serial that means nothing in the tree it arrived from.
    """
    out: list[dict[str, Any]] = []
    for entry in entries:
        body = {k: v for k, v in entry.items() if k not in ("on", "at")}
        fragment = entry.get("on")
        if fragment is not None and fragment.startswith("#rule:"):  # REQ-2208
            rule = (rule_ids or {}).get(fragment)
            if rule is None:
                problems.append(
                    f"{path!r} carries a tag on {fragment!r}, and the file holds no such row rule"
                )
                continue
            body |= {
                "object_type": "rls_rule",
                "rls_rule_id": rule,
                "object_key": f"rls_rule:{rule}",
            }
            body.setdefault("base_tag_id", body["tag_id"])
            out.append(body)
            continue
        if rules_only:
            problems.append(
                f"{path!r} carries a tag on {fragment or 'the file itself'!r}; the only parts of "
                f"it a tag may be on are its row rules (#rule:)"
            )
            continue
        if domain_id is not None and fragment is not None:
            problems.append(
                f"{path!r} carries a tag on {fragment!r}, but the only parts of a domain a "
                f"fragment can name are its row rules (#rule:); a domain tag is on the domain itself"
            )
            continue
        whole = (role_id, metric_name, agent_name)
        if any(w is not None for w in whole) and fragment is not None:
            problems.append(
                f"{path!r} carries a tag on {fragment!r}, but a role, a metric or an agent has no "
                f"parts a fragment can name; its tag is on it itself"
            )
            continue
        if domain_id is not None:  # REQ-1375 (amended 2026-12-08)
            body |= {
                "object_type": "domain",
                "domain_id": domain_id,
                "object_key": f"domain:{domain_id}",
            }
            body.setdefault("base_tag_id", body["tag_id"])
            out.append(body)
            continue
        if agent_name is not None:  # REQ-2465
            body |= {
                "object_type": "agent",
                "agent_name": agent_name,
                "object_key": f"agent:{agent_name}",
            }
            body.setdefault("base_tag_id", body["tag_id"])
            out.append(body)
            continue
        if role_id is not None:
            body |= {"object_type": "role", "role_id": role_id, "object_key": f"role:{role_id}"}
            body.setdefault("base_tag_id", body["tag_id"])
            out.append(body)
            continue
        if metric_name is not None:
            body |= {
                "object_type": "metric",
                "metric_name": metric_name,
                "object_key": f"metric:{metric_name}",
            }
            body.setdefault("base_tag_id", body["tag_id"])
            out.append(body)
            continue
        if command_name is not None and fragment is not None:
            if not fragment.startswith("#field:"):
                problems.append(
                    f"{path!r} carries a tag on {fragment!r}, but the only parts of a command a "
                    f"fragment can name are its output columns (#field:)"
                )
                continue
            column = fragment[len("#field:") :]  # REQ-1159: a command's output column
            body |= {
                "object_type": "command_column",
                "command_name": command_name,
                "column_name": column,
                "object_key": f"command_column:{command_name}:{column}",
            }
            body.setdefault("base_tag_id", body["tag_id"])
            out.append(body)
            continue
        if product_id is not None and fragment is not None:
            problems.append(
                f"{path!r} carries a tag on {fragment!r}, but a data product has no parts a "
                f"fragment can name; a product tag is on the product itself"
            )
            continue
        if term_id is not None and fragment is not None:  # REQ-2145
            problems.append(
                f"{path!r} carries a tag on {fragment!r}, but a term has no parts a fragment can "
                f"name; a term tag is on the term itself"
            )
            continue
        if term_id is not None:
            body |= {"object_type": "term", "term_id": term_id, "object_key": f"term:{term_id}"}
        elif product_id is not None:
            body |= {
                "object_type": "product",
                "product_id": product_id,
                "object_key": f"product:{product_id}",
            }
        elif fragment is None and command_name is not None:
            body |= {
                "object_type": "command",
                "command_name": command_name,
                "object_key": f"command:{command_name}",
            }
        elif fragment is None and table_id is not None:
            body |= {
                "object_type": "table",
                "table_id": table_id,
                "object_key": f"table:{table_id}",
            }
        elif fragment is None:
            body |= {
                "object_type": "source",
                "source_id": source_id,
                "object_key": f"source:{source_id}",
            }
        elif fragment.startswith("#field:"):
            column = fragment[len("#field:") :]
            body |= {
                "object_type": "column",
                "table_id": table_id,
                "column_name": column,
                "object_key": f"column:{table_id}:{column}",
            }
        elif fragment.startswith("#rel:"):
            # The projection names the edge by alias, else id; the row is keyed by its id.
            rel = (rel_ids or {}).get(fragment[len("#rel:") :])
            if rel is None:
                problems.append(
                    f"{path!r} carries a tag on {fragment!r}, and the file holds no such "
                    f"relationship"
                )
                continue
            body |= {
                "object_type": "relationship",
                "relationship_id": rel,
                "object_key": f"relationship:{rel}",
            }
        else:
            problems.append(
                f"{path!r} carries a tag on {fragment!r}, which is not an address the model gives a "
                f"part of an entity; the fragments a tag may name are #field:, #rel: and #rule:"
            )
            continue
        body.setdefault("base_tag_id", body["tag_id"])
        out.append(body)
    return out


# --------------------------------------------------------------------------------------------
# Applying
# --------------------------------------------------------------------------------------------


def _writable_columns(table: Table) -> set[str]:
    """The columns a deploy supplies. An identity-only table's bindings are not among them: they are
    this environment's own, and the tree has nothing to say about them (REQ-1491)."""
    names = {c.name for c in table.columns}
    if table.name in IDENTITY_ONLY:
        return names - binding_columns(table.name)
    if table.name in RUNTIME_COLUMNS:
        return names - RUNTIME_COLUMNS[table.name]
    return names


async def _own_record(conn: "Connection", table: Table, key: str) -> dict[Any, dict[str, Any]]:
    """REQ-2281 (amended 2026-12-14): what this environment recorded in ``table``'s own columns
    (``RUNTIME_COLUMNS``), by ``key``: read before the table is cleared and written back on the row
    of the same key, as the tree has nothing to say about it."""
    own = sorted(RUNTIME_COLUMNS[table.name])
    read = await conn.execute_core(select(table.c[key], *(table.c[c] for c in own)))
    return {r[0]: dict(zip(own, r[1:], strict=True)) for r in read.fetchall()}


async def _apply(
    conn: "Connection",
    ordered: list[Table],
    schema: str,
    rows: dict[str, list[dict[str, Any]]],
    delta: DeployDelta,
) -> None:
    """Clear each table of the scope, then write what the tree holds, parents before children.

    The clear is how a whole tree is written, not a removal of objects: a root keeps its surrogate
    (:class:`_Ids`), and an object the tree lacks is in it retired (:func:`_retiring_what_it_lacks`,
    REQ-2248), so every model row written before is written again.

    An identity-only row is never deleted, for REQ-1491's reason: the binding it holds is a fact
    this environment established, and a model that stopped naming the source is not evidence that
    the credential should be destroyed. The row simply goes unreferenced.
    """
    del delta  # the report is computed from the projection; the write is unconditional per table
    keys = {t.name: next(iter(t.primary_key.columns)).name for t in ordered}
    recorded = {
        t.name: await _own_record(conn, _scoped(t, schema), keys[t.name])
        for t in ordered
        if t.name in RUNTIME_COLUMNS
    }
    for table in reversed(ordered):
        if table.name in IDENTITY_ONLY:
            continue
        scoped = _scoped(table, schema)
        clear = delete(scoped)
        if table is org.scheduled_triggers:  # REQ-2471: the tree holds no agent trigger
            clear = clear.where(scoped.c.kind != AGENT_TRIGGER)
        await conn.execute_core(clear)
    for table in ordered:
        scoped = _scoped(table, schema)
        writable = _writable_columns(table)
        payload = [
            {k: v for k, v in row.items() if k in writable} for row in rows.get(table.name, [])
        ]
        if table.name in IDENTITY_ONLY:
            await _upsert_identity(conn, scoped, payload)
            continue
        if table.name in recorded:
            # A row this environment did not hold has no record yet: its columns' defaults.
            held, key = recorded[table.name], keys[table.name]
            payload = [{**r, **held[r[key]]} if r[key] in held else r for r in payload]
        # Grouped by which columns each row actually sets: a multi-row INSERT takes its column
        # list from the first row, so one file that omits an optional key would blank that column
        # for every file after it that set one. A key absent from a group takes the server default.
        for shape in sorted({frozenset(row) for row in payload}, key=sorted):
            await _insert_rows(conn, scoped, [r for r in payload if frozenset(r) == shape])


async def _upsert_identity(conn: "Connection", table: Table, rows: list[dict[str, Any]]) -> None:
    """An identity-only kind: update what is here, insert what is not, delete nothing.

    A row this deploy introduces is marked unbound (REQ-1491, REQ-1942): a tree carries no
    connection, and an empty host is not an absent one -- the connection builder would read the
    column defaults as localhost. Re-copy from parent, or a connection of its own, binds it.
    """
    key = next(iter(table.primary_key.columns)).name
    present = {
        dict(r._mapping)[key] for r in (await conn.execute_core(select(table.c[key]))).fetchall()
    }
    # REQ-1942: a source bound to a synthetic store holds the store's type; the type the tree
    # gives it is the model's, kept in its binding until the binding is restored.
    synthetic: dict[Any, dict] = {}
    if table.name == "sources":
        held = await conn.execute_core(
            select(table.c[key], table.c.synthetic).where(table.c[BINDING_COLUMN] == SYNTHETIC)
        )
        synthetic = {r[0]: r[1] for r in held.fetchall()}
    inserts = []
    for row in rows:
        if row[key] in present:
            values = {k: v for k, v in row.items() if k != key}
            if row[key] in synthetic and "type" in values:
                values["synthetic"] = {**synthetic[row[key]], "model_type": values.pop("type")}
            if values:
                await conn.execute_core(
                    table.update().where(table.c[key] == row[key]).values(**values)
                )
        else:
            inserts.append({**row, BINDING_COLUMN: UNBOUND})
    await _insert_rows(conn, table, inserts)
