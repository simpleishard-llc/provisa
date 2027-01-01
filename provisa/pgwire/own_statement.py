# Copyright (c) 2026 Kenneth Stott
# Canary: 85b2fdd0-ebcf-43b0-9297-1d39e61ccf0f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement Provisa writes from one it has already judged, sent through the one pipeline (REQ-266).

A name beginning with ``_provisa_`` is refused in a statement a role sends (V008). Provisa sends the
pipeline statements of its own that hold such names, each written from a statement already judged:

- a client's catalog statement, addressed to the meta domain (``catalog_route.address``), whose
  forms of PostgreSQL's functions read relations of their own;
- the reads of a kept mutation (``kept_mutations``), cut out of a governed statement: a view's own
  rules stand in it under governance's names.

Such a statement is handed on as its tree, each reserved name in it marked as Provisa's
(:func:`own_tree`), and is never judged again as a client's text would be. Every other rule holds
on it as on any statement."""

# Requirements: REQ-203, REQ-266, REQ-913, REQ-2190

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.compiler.governed_relation import mark_own_names

if TYPE_CHECKING:
    from provisa.executor.redirect import Delivery
    from provisa.pgwire._pipeline import _Plan


def own_tree(tree: exp.Expr) -> exp.Expr:
    """``tree``, a statement Provisa wrote, as a new statement: a copy held as a parse of its text
    holds it, with nothing of what an earlier governance left on its nodes -- a relation it marked
    governed would be passed over, its table read with no row rule -- and each reserved name marked
    as Provisa's own."""
    from provisa.compiler.sql_validator import built_as_read

    own = tree.copy()
    for node in own.walk():
        node.meta.clear()
    own = built_as_read(own)
    mark_own_names(own)
    return own


async def govern_own_statement(
    tree: exp.Expr,
    role_id: str,
    *,
    params: list | None = None,
    session_vars: dict[str, str] | None = None,
    approved: bool = False,
    approval_rules: Mapping[int, Any] | None = None,
    answer: bool = False,
    deliver: "Delivery | None" = None,
    hints: str | None = None,
) -> "_Plan":
    """Govern and route ``tree``, a statement Provisa wrote from one it has judged, as ``role_id``.
    ``tree`` is read, never changed. Its plan is kept apart from that of a client's statement of
    the same words, which is judged by its own names. ``approved`` (REQ-203): it is a step of a
    statement the approval hook was asked for (``_pipeline._route_bounded``); any other is asked
    for as a statement of its own. ``approval_rules``: the row rules the hook's filter gave that
    statement, which its step is governed with; None where it added none. ``answer``: the
    statement's rows are a request's answer, buffered and served as the raw-SQL chokepoint serves one (``_pipeline._run_statements``, REQ-1897);
    ``deliver`` is the delivery that request forced, or None (REQ-1194). ``hints``: the
    ``-- @provisa`` lines the statement was shown with (:func:`hint_lines`), read ahead of it as
    the pipeline reads a client's text of the same words: its route hint (REQ-030), cache opt-in
    (REQ-544) and trace (REQ-1910); None: it was shown with none."""
    from provisa.pgwire import _pipeline
    from provisa.pgwire.governed_plan import OWN_STATEMENT

    given: dict[str, Any] = {}
    if params is not None:
        given["params"] = params
    if session_vars is not None:
        given["session_vars"] = session_vars
    if approval_rules is not None:
        given["approval_rules"] = approval_rules
    if answer:
        given |= {"deliver": deliver, "buffered": True, "serve_cached": True}
    token = OWN_STATEMENT.set(True)
    try:
        text = tree.sql(dialect="postgres")
        return await _pipeline._govern_and_route(
            text if hints is None else hints + text,
            role_id,
            parsed=lambda: own_tree(tree),
            approved=approved,
            **given,
        )
    finally:
        OWN_STATEMENT.reset(token)


def hint_lines(shown: str) -> str | None:  # REQ-030, REQ-544, REQ-1910
    """The ``-- @provisa`` hint lines ahead of ``shown``, a statement's text as Provisa showed it
    (``dev_queries``' comment prefix), each ending in a newline; None when it has none. Only the
    comment lines before the statement are its hints: its provisa-params line is not one (its
    values ride on its tree, ``params_of``), and nothing inside the statement is read."""
    from provisa.compiler.directives import _COMMENT_RE

    lines: list[str] = []
    for line in shown.splitlines():
        stripped = line.strip()
        if not stripped.startswith("--"):
            break
        if _COMMENT_RE.match(stripped):
            lines.append(f"{stripped}\n")
    return "".join(lines) if lines else None


async def refuse_reserved_names(
    tree: exp.Expr,
    text: str,
    role_id: str,
    state: Any,
    names_written: Collection[str] = (),
) -> None:
    """Refuse a client's statement (``tree``, read from ``text``) that uses one of Provisa's own
    names, or calls a function its role may not, before Provisa writes a statement of its own from
    it: V008 and V009, recorded as a denial, as the pipeline refuses it. ``names_written``: the
    functions Provisa wrote calls of into it before (``ClientStatement.names_written``)."""
    from provisa.audit.pipeline import write_denial
    from provisa.compiler.sql_validator import GovernanceRefused, reserved_name_violations
    from provisa.pgwire.call_rights import refuse_calls

    violations = reserved_name_violations(tree)
    if violations:
        await write_denial(text, role_id, None, None, state)
        raise GovernanceRefused(violations)
    # REQ-870: nor is what it calls judged again once it is Provisa's.
    await refuse_calls(tree, text, role_id, state, names_written=names_written)
