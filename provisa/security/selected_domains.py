# Copyright (c) 2026 Kenneth Stott
# Canary: 653a45c8-8360-4f36-9dfe-21fbf208504e
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The domains an AI-assisted request works within (REQ-2253).

An AI-assisted feature -- the MCP chat's tool calls -- runs within the domains selected in the
domain filter, already intersected with the role's access (``provisa.nl.scope.selected_scope``).
That scope is bound here for the duration of one tool call, and every read the call makes asks it:
the catalog the tools list and describe, and the pipeline, which refuses a statement reading a
table of a domain outside it.

``None`` is no selection: the role's own surface, unchanged. It is what every request outside an
AI-assisted call sees, since nothing binds a scope for it.
"""

# Requirements: REQ-2253, REQ-2376

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Generator, Iterable

# REQ-2253: unbound is no selection (None) -- every request that is not an AI-assisted call keeps
# the role's own surface, so the default is the design's "no narrowing", not a stand-in value.
_SELECTED: ContextVar[frozenset[str] | None] = ContextVar("provisa_selected_domains", default=None)

# What a refusal calls the bound scope: who set it says so (REQ-2465: an agent's own domains).
_NAMED: ContextVar[str] = ContextVar(
    "provisa_selected_domains_named", default="the domains selected in the domain filter"
)


@contextmanager
def within(scope: frozenset[str] | None, *, named: str | None = None) -> Generator[None]:
    """Bind ``scope`` (raw domain ids, or None for no selection) for the block. ``named`` is what
    a refusal calls it, when it is not the domain filter's selection."""
    token = _SELECTED.set(scope)
    said = _NAMED.set(_NAMED.get() if named is None else named)
    try:
        yield
    finally:
        _NAMED.reset(said)
        _SELECTED.reset(token)


def named() -> str:
    """What a refusal calls the bound scope."""
    return _NAMED.get()


def current() -> frozenset[str] | None:
    """The bound scope, or None when no selection narrows this request."""
    return _SELECTED.get()


def admits(domain_id: str) -> bool:
    """Whether ``domain_id`` (a raw domain id) is inside the bound scope."""
    scope = _SELECTED.get()
    return scope is None or domain_id in scope


class OutsideSelectedDomains(PermissionError):
    """A statement reading a table of a domain outside the bound scope: a read refused, recorded as
    a refused write is (REQ-1386)."""


def refuse_outside(state: Any, table_ids: Iterable[int]) -> None:
    """Refuse a statement reading a registered table of a domain outside the bound scope.

    ``table_ids`` are the registered tables the statement reads, as the pipeline resolved them;
    their rows are ``state.tables``, read only when a scope is bound."""
    scope = _SELECTED.get()
    if scope is None:
        return
    ids = set(table_ids)
    for row in state.tables:
        if row["id"] in ids and row["domain_id"] not in scope:
            raise OutsideSelectedDomains(
                f"Table {row['table_name']!r} is in domain {row['domain_id']!r}, outside {named()}"
            )


def narrowed(allowed: frozenset[str] | None) -> frozenset[str] | None:
    """``allowed`` (a caller's domains, None for every domain) within the bound scope: the
    selection's domains it reaches, or ``allowed`` itself when no selection is bound."""
    scope = _SELECTED.get()
    if scope is None:
        return allowed
    return scope if allowed is None else scope & allowed


def admits_any(domains: Iterable[str]) -> bool:
    """Whether an object READ across ``domains`` is inside the bound scope: one of them is
    selected, or it is open to every domain (``"*"``, as a source naming none is)."""
    scope = _SELECTED.get()
    if scope is None:
        return True
    found = set(domains)
    return "*" in found or bool(found & scope)


def refuse_object(what: str, domains: Iterable[str]) -> None:
    """Refuse reading or changing ``what``, an object of ``domains``, unless every one is
    selected: changing an object of a domain outside the selection changes that domain. ``"*"``
    (an object of the whole org) is outside any selection; no domains (unscoped) is inside it."""
    scope = _SELECTED.get()
    if scope is None:
        return
    outside = sorted(set(domains) - scope)
    if outside:
        raise PermissionError(f"{what} is in domain {outside[0]!r}, outside {named()}")


def refuse_whole_org(what: str) -> None:
    """Refuse an act on ``what``, which spans every domain (the whole model, an environment's
    data), while a selection narrows the request."""
    if _SELECTED.get() is not None:
        raise PermissionError(f"{what} spans every domain, beyond {named()}")


# REQ-2376: the domains a request's WILDCARDS reach -- a Cypher node or relationship with no label
# or type, a variable-length walk of no type, a SPARQL pattern with an unbound predicate or class,
# a search, a catalog listing. Separate from the AI-assisted scope above, which refuses explicit
# references too: here an explicit reference is governed by the role alone, and only what the
# statement does not name is narrowed. Unbound is no selection (None): a request that sends none
# (an API client, another front door) keeps the role's own surface, as the design requires.
_WILDCARDS: ContextVar[frozenset[str] | None] = ContextVar("provisa_wildcard_domains", default=None)


@contextmanager
def wildcards_within(selection: frozenset[str] | None) -> Generator[None]:
    """Bind the navbar filter's ``selection`` (raw domain ids, None for none) as the domains the
    request's wildcards reach, for the block."""
    token = _WILDCARDS.set(selection)
    try:
        yield
    finally:
        _WILDCARDS.reset(token)


def wildcard_selection() -> frozenset[str] | None:
    """The bound wildcard selection, or None when none narrows this request."""
    return _WILDCARDS.get()


def wildcard_admits(domain_id: str | None) -> bool:
    """Whether a wildcard may reach an object of ``domain_id``: no selection is bound, the domain
    is selected, or it is a system domain (REQ-2376: system domains are always included). An
    object of no domain is the no-domain domain, whose id in a selection is ""."""
    selection = _WILDCARDS.get()
    if selection is None:
        return True
    from provisa.security.rights import SYSTEM_DOMAINS

    domain = domain_id or ""
    return domain in selection or domain in SYSTEM_DOMAINS


def wildcard_narrowed(allowed: frozenset[str] | None) -> frozenset[str] | None:
    """``allowed`` (a caller's domains, None for every domain) as far as a wildcard reaches: the
    domains of it :func:`wildcard_admits` admits, or ``allowed`` itself when no selection is
    bound. Every domain (None) narrows to the selection and the system domains."""
    selection = _WILDCARDS.get()
    if selection is None:
        return allowed
    from provisa.security.rights import SYSTEM_DOMAINS

    candidates = selection | SYSTEM_DOMAINS if allowed is None else allowed
    return frozenset(d for d in candidates if wildcard_admits(d))
