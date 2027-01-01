# Copyright (c) 2026 Kenneth Stott
# Canary: 8c2f4e61-7a93-4d05-b1e8-3f6a9d2c7b14
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an audit row records about how a statement was governed and answered.

A row names the model in force (the REQ-1914 stamp) and what was enforced on the statement, so
that what a person was shown can be checked against the rules that applied when they were shown
it. The summary is taken from the statement's own governance — the same object the governance
stage applied — once, where it was decided:

* ``row_filters``: per table, the role's row filter as governed (session terms unresolved) and
  the NAMES of the session variables it reads. Never their values: those are per-person data.
* ``masks``: per table, each masked column and the kind of mask applied.
* ``row_cap`` / ``table_caps`` / ``sample``: the row limits applied to a read (a write has none).
* ``write``: for a data write, the table written, the columns written, and whether the role's
  row filter governed it (narrowed the rows it touched and checked the rows it left).

``data_age`` is taken at the terminal, from how the rows were answered: a response-cache hit
gives the entry's age, a read as of a time gives that time, a read of replicas gives each replica
read and when the build it was read from completed (``replicas``), a read of a view's stored rows
the same of the view (``views``), a read of a table or view whose rows the process held in memory
names it with when those rows were read (``in_memory``), a live read gives nothing (current at
``logged_at``). A cached answer gives what it was read from as its entry kept it, for the replicas
and views may have been built again since, and the region whose data that was (``cached_region``):
the row's own region is the one that answered, from its cache."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from provisa.core import identity_caches

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext


def _mask_kind(rule: Any) -> str:
    kind = getattr(rule, "mask_type", None)
    if kind is None:
        raise TypeError(f"a masking rule without a mask type: {rule!r}")
    return str(getattr(kind, "value", kind))


def enforced_summary(
    gov: "GovernanceContext",
    table_ids: Iterable[int] | None,
    tree: Any = None,
) -> dict[str, Any]:
    """What ``gov`` enforced on a statement over ``table_ids`` (None: every table it governs);
    ``tree`` is the statement, read only to describe a write."""
    tids = None if table_ids is None else set(table_ids)

    def _in(tid: int) -> bool:
        return tids is None or tid in tids

    from provisa.compiler.rls import rule_text
    from provisa.core.session_terms import setting_name

    def _variables(rule: Any) -> list[str]:
        """The session variables ``rule`` reads, off its tree."""
        return sorted({n for node in rule.walk() if (n := setting_name(node)) is not None})

    row_filters = {
        # The rule rendered for the record: provenance shows it, nothing reads it back (REQ-913).
        str(tid): {"filter": rule_text(rule), "session_variables": _variables(rule)}
        for tid, rule in sorted(gov.rls_rules.items())
        if _in(tid)
    }
    masks: dict[str, dict[str, str]] = {}
    for (tid, column), (rule, _dtype) in sorted(gov.masking_rules.items()):
        if _in(tid):
            masks.setdefault(str(tid), {})[column] = _mask_kind(rule)

    # The columns the role could see in each table read. Dropped from the row when its model
    # commit is proven (the commit holds them); kept when it is not (provisa/audit/writer.py).
    visible = {
        str(tid): sorted(cols if cols is not None else (c for c, _ in gov.all_columns.get(tid, [])))
        for tid, cols in sorted(gov.visible_columns.items())
        if _in(tid)
    }
    summary: dict[str, Any] = {
        "row_filters": row_filters,
        "masks": masks,
        "visible_columns": visible,
    }
    write = _write_summary(tree, gov) if tree is not None else None
    if write is not None:
        summary["write"] = write
    else:
        summary["row_cap"] = gov.limit_ceiling
        summary["table_caps"] = {
            str(tid): cap for tid, cap in sorted(gov.table_ceilings.items()) if _in(tid)
        }
        summary["sample"] = gov.sample_size
    return summary


def _write_summary(tree: Any, gov: "GovernanceContext") -> dict[str, Any] | None:
    from provisa.compiler.write_admission import is_write, written_columns, written_table_id

    if not is_write(tree):
        return None
    table_id = written_table_id(tree, gov)
    return {
        "table": table_id,
        "columns": sorted(written_columns(tree, gov, table_id)),
        "row_filter": table_id in gov.rls_rules,
    }


# The summaries GraphQL rows were given, kept for the governance inputs in force: every request of
# a role between two model builds has the same inputs, and a governance build per row put a
# whole-model build on the audit writer's thread for every record, holding the GIL in a burst each
# batch. The inputs are replaced, never changed in place, when a build or a meta-role changes
# them, so their identities name them. Only one model's inputs are kept: the model's (masking
# rules, tables, relationships) for every role, then each role's own (row filters, compilation
# context, role); a row with other inputs replaces them. They are kept by the model's table list,
# and go with it when the model is replaced or its runtime let go (REQ-2149): kept until the next
# row, they held a replaced model's context, a second whole names table among it.
_KEPT_PER_ROLE = 4096  # distinct table sets one role's requests read
_PerRole = dict[str, tuple[tuple, dict[tuple[int, ...], dict]]]
_kept: dict[int, tuple[tuple, _PerRole]] = identity_caches.registered({})
_kept_lock = threading.Lock()


def _same(a: tuple, b: tuple) -> bool:
    return len(a) == len(b) and all(x is y for x, y in zip(a, b))


def _kept_summaries(role_id: str, model: tuple, own: tuple) -> dict[tuple[int, ...], dict]:
    """The role's kept summaries for these inputs, emptied of any kept for others."""
    _rules, tables, _relationships = model
    with _kept_lock:
        held = _kept.get(id(tables))
        if held is None or not _same(held[0], model):
            held = (model, {})
            _kept.clear()
            identity_caches.keep(_kept, tables, held)
        roles = held[1]
        entry = roles.get(role_id)
        if entry is None or not _same(entry[0], own):
            entry = roles[role_id] = (own, {})
        return entry[1]


def enforced_for_request(
    state: Any, role_id: str, surface: Any
) -> Callable[[tuple[int, ...]], dict]:
    """For an audit row whose statement's governance object is not at hand (a GraphQL request,
    whose fields were governed one by one): the role's governance on ``surface``, the one the
    request held — that surface's model, whatever is in force by now; every input captured here,
    on the request thread — built when the row is written, over the tables the request read."""
    from provisa.pgwire.governed_plan import governance_reader
    from provisa.security.rights import require_role

    model = state if surface.model is None else surface.model
    rls, ctx = surface.rls, surface.context
    masking_rules = model.masking_rules
    tables = getattr(model, "tables", [])
    relationships = getattr(model, "relationships", None)
    role = require_role(model.roles, role_id)
    governance = governance_reader(state, surface, role_id)

    def _summary(table_ids: tuple[int, ...]) -> dict:
        kept = _kept_summaries(role_id, (masking_rules, tables, relationships), (rls, ctx, role))
        summary = kept.get(table_ids)
        if summary is not None:
            return summary
        summary = enforced_summary(governance(), table_ids)
        with _kept_lock:
            if len(kept) >= _KEPT_PER_ROLE:
                kept.clear()
            kept[table_ids] = summary
        return summary

    return _summary


def _region_of(plan: Any) -> str:
    """The region whose data ``plan``'s rows are, read from where it keeps them (REQ-1922)."""
    from provisa.core import process_region

    return process_region.region() if plan.answered_in is None else plan.answered_in


def _in_memory(key: tuple[str, str, str], read_at: Any) -> dict[str, str]:
    """A table or view whose rows held in memory a read was answered from (REQ-1920): a table
    named as a replica is, a view by its key as a stored view is."""
    from provisa.compiler.view_expand import view_key
    from provisa.core.models import DERIVED_SOURCE_ID

    source, schema, table = key
    named = (
        {"view": view_key(schema, table)}
        if source == DERIVED_SOURCE_ID
        else {"source": source, "schema": schema, "table": table}
    )
    return {**named, "read_at": read_at.isoformat()}


def _replica(key: Sequence[str], built_at: datetime, *, past: bool) -> dict[str, Any]:
    """A replica a read was answered from, and when the build it was read from completed."""
    return {
        "source": key[0],
        "schema": key[1],
        "table": key[2],
        "built_at": built_at.isoformat(),
        **({"past_freshness": True} if past else {}),
    }


def answered_from(
    age: dict[str, Any] | None, replicas: Sequence[tuple[Sequence[str], int, bool]]
) -> dict[str, Any]:
    """The data age ``age`` of a record made when its read was kept, of a later request of it, which
    the compiled adapter answered from ``replicas`` (REQ-2404): each its key, when its build
    completed in microseconds since 1970, and whether it was past its freshness with its refresh
    failed. In the order a record of several statements gives them (:func:`merged_age`)."""
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    read = [
        _replica(key, epoch + timedelta(microseconds=built_us), past=past)
        for key, built_us, past in replicas
    ]
    return {**(age or {}), "replicas": sorted(read, key=lambda r: tuple(r.values()))}


def read_from(plan: Any) -> dict[str, Any]:
    """What ``plan``'s rows were read from: the region whose data they are, each replica and each stored view with when the build it was read from completed, and each table or
    view answered from its rows held in memory with when those were read (UTC, ISO 8601). Its audit
    row and its response-cache entry both record it. A replica read from its last completed copy
    because its refresh failed is marked past its freshness (REQ-860, amended 2026-12-14)."""
    past = plan.replicas_past_freshness
    return {
        "region": _region_of(plan),
        "replicas": [
            _replica(key, built_at, past=key in past)
            for key, built_at in sorted(plan.replicas_read.items())
        ],
        "views": [
            {"view": view, "built_at": built_at.isoformat()}
            for view, built_at in sorted(plan.views_read.items())
        ],
        # In the order a record of several statements gives them (merged_age).
        "in_memory": sorted(
            (_in_memory(key, at) for key, at in plan.held_read.items()),
            key=lambda held: tuple(held.values()),
        ),
    }


#: The parts of a data age that list what was read, each with when its build completed or, for
#: rows held in memory, when they were read.
_BUILDS = ("replicas", "views", "in_memory")


def _builds(read: dict[str, Any]) -> dict[str, Any]:
    return {kind: list(read[kind]) for kind in _BUILDS if read[kind]}


def cached_age(age_seconds: int, reads: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """The data age of a record the response cache answered: its entry's age, and what the entry
    says the answer was read from. ``reads``: that of each statement the record is of
    (:func:`read_from`) -- one, or every field of a GraphQL request."""
    age = merged_age(
        [
            {"cache_age_seconds": age_seconds, "cached_region": read["region"], **_builds(read)}
            for read in reads
        ]
    )
    assert age is not None  # a record is of at least one statement
    return age


def merged_age(ages: Iterable[dict[str, Any] | None]) -> dict[str, Any] | None:
    """The data age of a record of several statements (a GraphQL request, of its fields): every
    replica and view any of them read, the age of the oldest cached answer among them, and each
    region and as-of time, several separated by commas as their routes are. None: all were live."""
    held = [age for age in ages if age]
    merged: dict[str, Any] = {}
    cached = [age["cache_age_seconds"] for age in held if "cache_age_seconds" in age]
    if cached:
        merged["cache_age_seconds"] = max(cached)
    for name in ("cached_region", "as_of"):
        said = sorted({age[name] for age in held if name in age})
        if said:
            merged[name] = ",".join(said)
    for kind in _BUILDS:
        builds: list[dict[str, str]] = []
        for age in held:
            builds += [build for build in age.get(kind, []) if build not in builds]
        if builds:
            merged[kind] = sorted(builds, key=lambda build: tuple(build.values()))
    return merged or None


def data_age(plan: Any, cache_entry: Any, statement: int = 0) -> dict[str, Any] | None:
    """How old the rows a plan was answered with are, as far as the terminal can see: the age of
    the response-cache entry it was served from (``cache_entry``, None when it was not) and what
    that entry was read from, the replicas and stored views it read itself, a read as of a stated
    time; None for a live read. ``statement``: which of the entry's statements the plan's is."""
    if cache_entry is not None:
        # Never the plan's own: residency may have run before the entry was found, and says what
        # the replicas are now.
        age = cached_age(cache_entry.age_seconds, [cache_entry.reads[statement]])
    else:
        age = _builds(read_from(plan))
    as_of = getattr(plan, "cache_as_of", None)
    if as_of is not None:
        age["as_of"] = as_of
    return age or None
