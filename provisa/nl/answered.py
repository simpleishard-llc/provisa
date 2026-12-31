# Copyright (c) 2026 Kenneth Stott
# Canary: e93c9bf6-6166-4fb3-a1cc-acaf8557b3d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How an NL answer was reached (REQ-2427 (5)): the tables its statement used, the joins it
followed, the row security applied for the reader's role, the served columns it leaves out, and
what was sent to the model.

The first four are read from the statement the pipeline governed and from what its plan records as
enforced; the last is counted where each prompt is sent. None of it is the model's account.
"""

# Requirements: REQ-2427, REQ-2473

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from provisa.nl.left_out import Shown, left_out, shown

if TYPE_CHECKING:
    from provisa.nl.context_terms import QuestionContext


@dataclass
class ModelInput:
    """What the job sent to the model to have one query generated, beside the question."""

    tables_named: int = 0  # tables sent by name, for the model to choose among
    tables_described: int = 0  # tables sent with their columns and relationships
    attempts: int = 0  # generations asked for
    # Attempts whose query failed as it ran. The next prompt carried the error, whose text is the
    # engine's and can quote a value of a row.
    run_errors: int = 0
    # REQ-2473: the terms and cited passages the question was read with; None: none was sent.
    context: QuestionContext | None = None

    def to_dict(self) -> dict:
        return {
            "tables_named": self.tables_named,
            "tables_described": self.tables_described,
            "attempts": self.attempts,
            "run_errors": self.run_errors,
            "terms": 0 if self.context is None else len(self.context.terms),
            "passages": 0 if self.context is None else len(self.context.passages),
        }


_model_input: ContextVar[ModelInput | None] = ContextVar("provisa_nl_model_input", default=None)


def bind_model_input(tables_named: int) -> ModelInput:
    """Bind a fresh :class:`ModelInput` for the query about to be generated, and return it."""
    sent = ModelInput(tables_named=tables_named)
    _model_input.set(sent)
    return sent


def note_described(tables: int) -> None:
    """The prompts being sent describe ``tables`` tables."""
    sent = _model_input.get()
    if sent is not None:
        sent.tables_described = tables


def note_context(context: QuestionContext) -> None:
    """The prompts being sent carry ``context``'s terms and passages."""
    sent = _model_input.get()
    if sent is not None:
        sent.context = context


def note_attempts(attempts: int) -> None:
    """``attempts`` more prompts were sent."""
    sent = _model_input.get()
    if sent is not None:
        sent.attempts += attempts


def note_run_error() -> None:
    """The query just generated failed as it ran."""
    sent = _model_input.get()
    if sent is not None:
        sent.run_errors += 1


class CountedLLM:
    """``llm``, each prompt it is sent counted in the bound :class:`ModelInput`."""

    def __init__(self, llm: Any) -> None:
        self._llm = llm

    async def complete(self, prompt: str) -> str:
        note_attempts(1)
        return await self._llm.complete(prompt)


@dataclass
class Account:
    """What the statements of one branch's query used and what governance enforced on them."""

    role: str
    tables: list[str] = field(default_factory=list)
    joins: list[dict] = field(default_factory=list)
    row_rules: bool = False
    limited: list[dict] = field(default_factory=list)
    named: dict[int, str] = field(default_factory=dict)  # each of ``tables`` by its id
    # REQ-2473: the columns read, as the model's SQL names them ("*": every one), each with its
    # table's id, or None where the statement does not say whose it is.
    columns: set[tuple[int | None, str]] = field(default_factory=set)
    # The columns of each of ``tables`` the role is served, and those of them the result shows.
    served: dict[int, list[str]] = field(default_factory=dict)
    shown: Shown = field(default_factory=Shown)

    def add(self, plan: Any, statement: Any, app_state: Any) -> None:
        """Add ``statement``, the tree ``plan`` governed, as its asker wrote it: before governance
        read each table through its row rule, so a table only a rule reads is not in it."""
        import sqlglot.expressions as exp

        from provisa.compiler.naming import table_id_of
        from provisa.compiler.stage2 import context_table_map
        from provisa.security.rights import Capability, has_capability, require_role

        if plan.audit is None:
            # Every surface a person asks through binds who asks, and a statement governed for
            # someone always has its record: without one, what was enforced is not known.
            raise RuntimeError("the answer's governed plan holds no audit record")
        ctx = plan.ctx
        table_map = context_table_map(ctx)
        served = _served(ctx)
        read = [table_id_of(table, table_map) for table in statement.find_all(exp.Table)]
        # In the order the statement names them, each once; a table the role is not served, by id
        # alone, is named nowhere in the account.
        names = _names([served[tid] for tid in dict.fromkeys(read) if tid in served])
        _extend(self.tables, names.values())
        self.named.update(names)
        self.columns |= _columns(statement, ctx, table_map)
        self.served.update({tid: list(_served_names(ctx, tid)) for tid in names})
        self.shown.add(
            shown(
                statement,
                lambda table: table_id_of(table, table_map),
                {tid: _spellings(ctx, tid) for tid in names},
            )
        )
        _extend(self.joins, _joins(statement, ctx, table_map, names))
        enforced: Any = plan.audit.enforced
        # The summary itself, or what resolves it for the audit's writer.
        row_filters = (enforced if isinstance(enforced, dict) else enforced())["row_filters"]
        # A rule on a table the role is not served, read beneath a view, limits the rows too: it
        # is said to, and its table is not named.
        self.row_rules = self.row_rules or bool(row_filters)
        # The rule's own text is only for who administers rules, as the rules' own list is.
        may_read_rules = has_capability(
            require_role(app_state.roles, self.role), Capability.ACCESS_CONFIG
        ) and not _holds_resolved_reference(self.role, app_state.roles)
        _extend(
            self.limited,
            (
                {
                    "table": name,
                    "rule": row_filters[str(tid)]["filter"] if may_read_rules else None,
                }
                for tid, name in names.items()
                if str(tid) in row_filters
            ),
        )

    def to_dict(self, sent: ModelInput, query: str, question: str) -> dict:
        """The account of ``query``, the statement run to answer ``question``, for which ``sent``
        was sent."""
        from provisa.security.rights import members_of

        return {
            "tables": self.tables,
            "joins": self.joins,
            "left_out": left_out(self.shown, question, self.named, self.served),
            "terms": []
            if sent.context is None
            else sent.context.used(self.named, self.columns, query),
            "by_name_only": sent.context is not None and sent.context.by_name_only,
            "model_input": sent.to_dict(),
            "row_security": {
                "roles": list(members_of(self.role)),
                "applied": self.row_rules,
                "tables": self.limited,
            },
        }


def _extend(into: list, more: Any) -> None:
    for item in more:
        if item not in into:
            into.append(item)


def _holds_resolved_reference(role: str, roles: dict[str, dict]) -> bool:
    """Whether the rules recorded for ``role`` can hold what a ``${secret:...}`` or ``${env:...}``
    reference resolved to: several roles asked as one have each role's constants written into
    their rules (security/meta_role._inlined). The rules' own list shows the reference only."""
    from provisa.security.rights import is_meta_role_id, members_of, require_role

    return is_meta_role_id(role) and any(
        "${" in str(value)
        for member in members_of(role)
        for value in (require_role(roles, member).get("session_vars") or {}).values()
    )


def _served(ctx: Any) -> dict[int, Any]:
    """Every table the role is served, by its id: its own, and those a relationship reaches."""
    metas = [*ctx.tables.values(), *(join.target for join in ctx.joins.values())]
    return {meta.table_id: meta for meta in metas}


def _served_names(ctx: Any, table_id: int) -> dict[str, str]:
    """The columns of the table the role is served, as the model's SQL names them, each with the
    name its source gives it."""
    return {
        ctx.physical_to_sql[(table_id, physical)]: physical
        for physical, _type in ctx.aggregate_columns[table_id]
    }


def _spellings(ctx: Any, table_id: int) -> dict[str, str]:
    """The table's served columns by each name a statement calls them by, casefolded: the source's
    own, in a statement compiled from another language, and the model's SQL's."""
    names = _served_names(ctx, table_id)
    return {
        **{physical.casefold(): name for name, physical in names.items()},
        **{name.casefold(): name for name in names},
    }


def _columns(statement: Any, ctx: Any, table_map: Any) -> set[tuple[int | None, str]]:
    """The columns ``statement`` reads (:attr:`Account.columns`)."""
    import sqlglot.expressions as exp

    from provisa.compiler.naming import table_id_of

    # A name two scopes give to two tables says neither's.
    ids: dict[str, set[int | None]] = {}
    for table in statement.find_all(exp.Table):
        ids.setdefault(table.alias_or_name.casefold(), set()).add(table_id_of(table, table_map))
    out: set[tuple[int | None, str]] = set()
    for column in statement.find_all(exp.Column):
        held = ids.get(column.table.casefold(), {None})
        tid = next(iter(held)) if len(held) == 1 else None
        name = "*" if isinstance(column.this, exp.Star) else column.name
        out.add((tid, name.casefold()))
        # Compiled from another language, the statement names the column as its source does.
        out.update(
            (tid, sql.casefold())
            for (owner, physical), sql in ctx.physical_to_sql.items()
            if physical == name and tid in (owner, None)
        )
    if any(
        isinstance(e, exp.Star) for select in statement.find_all(exp.Select) for e in select.selects
    ):
        out.add((None, "*"))
    return out


def _names(metas: list[Any]) -> dict[int, str]:
    """Each table's name in the model's SQL, with its domain where two would read alike."""
    from collections import Counter

    from provisa.compiler.naming import domain_to_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name

    held = Counter(semantic_table_name(meta) for meta in metas)
    return {
        meta.table_id: name
        if held[name := semantic_table_name(meta)] == 1
        else f"{domain_to_sql_name(meta.domain_id)}.{name}"
        for meta in metas
    }


def _joins(statement: Any, ctx: Any, table_map: Any, names: dict[int, str]) -> list[dict]:
    """The column equalities ``statement`` relates two tables by, in the order it writes them. A
    pair it relates by a condition of another kind is given with no columns."""
    from provisa.compiler.join_guard import NOT_EQUALITY, UNREGISTERED, unrelated_tables
    from provisa.compiler.naming import table_id_of

    # With no relationship registered, the join guard answers every pair the statement relates:
    # it reads a column through derived tables, CTEs and correlated subqueries to its table.
    pairs = unrelated_tables(
        statement,
        resolve_table_id=lambda table: table_id_of(table, table_map),
        columns_of=lambda tid: {
            name
            for column, _type in ctx.aggregate_columns.get(tid, [])
            for name in (column, ctx.physical_to_sql.get((tid, column), column))
        },
        registered=frozenset(),
        exempt_table=lambda _tid: False,
        same_remote_source=lambda _a, _b: False,
    )
    pairs = [p for p in pairs if p.left_table in names and p.right_table in names]
    equated = {(p.left_table, p.right_table) for p in pairs if p.reason == UNREGISTERED}
    out: list[dict] = []
    for p in pairs:
        if p.reason == UNREGISTERED:
            left, right = (
                (tid, ctx.physical_to_sql.get((tid, column), column))
                for tid, column in ((p.left_table, p.left_column), (p.right_table, p.right_column))
            )
            if left == right:
                continue  # a row read again by its own key is no join
        elif p.reason == NOT_EQUALITY and (p.left_table, p.right_table) not in equated:
            left, right = (p.left_table, None), (p.right_table, None)
        else:
            continue
        out.append(
            {
                "left": {"table": names[left[0]], "column": left[1]},
                "right": {"table": names[right[0]], "column": right[1]},
            }
        )
    return out
