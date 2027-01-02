# Copyright (c) 2026 Kenneth Stott
# Canary: 8f9f5490-f36a-47e2-bf9e-338c6805c12d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Resolved domain policy — single source of truth for the `naming.use_domains` feature.

Tri-state via ``use_domains``:
  * ``None``  — inert: every new branch falls through to the default (pre-feature) behavior.
  * ``False`` — single-domain mode: all registrations stored under ``default_domain``;
                explicit foreign domains are a hard error; domain hidden from names/UI/access.
  * ``True``  — namespaced mode: ``domain_id`` required on every registration.

Set at config load via :func:`configure`. ``core`` must not import ``api`` state, so this module
is the shared policy that ``config_loader``, repositories, and compilers all read.

PER-ORG (REQ-1266): the mode is a tenant setting, so the policy is keyed by the org whose request
is running. ``core`` cannot import the ``current_org`` ContextVar (it lives in ``api``), so the API
layer installs a resolver via :func:`set_scope_resolver` at startup and every read below resolves
through it. With no resolver installed — an installed single-tenant deployment, the CLI, unit
tests — every read and write lands on the one unscoped policy, which is what those callers mean.
An org's policy is its own settings only (REQ-1327, ``org_settings.own_domain_policy``), set by its
runtime's build, so no org's mode is ever written unscoped by the server; an org whose runtime is
not built yet reads the unscoped, inert policy.
"""

# Requirements: REQ-154, REQ-367, REQ-418, REQ-432, REQ-433, REQ-1266, REQ-1929

from __future__ import annotations

import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from sqlglot.expressions import Expr

#: Provisa's own domains, which hold its catalog, operations and ontology rather than a model's
#: data (provisa-ui/src/lib/internalDomains.ts names the same). REQ-2141 (amended 2026-12-08):
#: never part of the ontology -- no term derives from or is grounded in their tables
#: (provisa.core.glossary.table_excluded_from_ontology); their data stays queryable.
INTERNAL_DOMAIN_IDS = ("meta", "ops", "ontology")
#: REQ-2281: the Entities domain, in every org. Kept like the system domains (never deleted, kept
#: across a replace-mode load) but a business domain held by ordinary domain rights, unlike them: no
#: capability opens it and its hubs are business tables (:func:`kept_domain_ids`).
ENTITIES_DOMAIN_ID = "entities"
_SYSTEM_DOMAIN_IDS = ["", *INTERNAL_DOMAIN_IDS]


@dataclass
class _DomainPolicy:
    use_domains: bool | None = None
    default_domain: str = "default"


# Scope key None is the unscoped policy: what the CLI and unit tests, which bind no org, read and
# write, and what an org reads before its runtime's build sets its own.
_policies: dict[str | None, _DomainPolicy] = {None: _DomainPolicy()}
_scope_resolver: Callable[[], str | None] | None = None


def set_scope_resolver(resolver: Callable[[], str | None] | None) -> None:  # REQ-1266
    """Install the function that names the org whose policy the current context reads.

    Called once by the API layer with the ``current_org`` ContextVar getter. Passing ``None``
    uninstalls it, returning the module to its unscoped, single-tenant behavior.
    """
    global _scope_resolver
    _scope_resolver = resolver


def _scope() -> str | None:
    return _scope_resolver() if _scope_resolver is not None else None


@dataclass
class _Window:
    """A policy that the context which opened it reads alone, while it is open (:func:`trial`,
    :func:`staged`). Configuring inside the window changes this one object, so work that the context
    starts inside it (a task, a thread, each carrying a copy of the context) reads the same policy.
    Once the window closes, that work reads the scope's policy again: a copy of a context made
    inside the window does not keep a policy that has since gone."""

    policy: _DomainPolicy
    #: The scope the window was opened in. Work of another org, bound inside it, reads its own.
    scope: str | None
    open: bool = True
    #: Whether :func:`configure` was called inside the window.
    configured: bool = False


# REQ-2222: the policy of a dry run in progress, seen by that dry run alone.
_window: ContextVar[_Window | None] = ContextVar("provisa_domain_policy_window", default=None)


@contextmanager
def _opened(*, keep: bool) -> Iterator[None]:
    held = _Window(replace(_current()), _scope())
    token = _window.set(held)
    try:
        yield
        if keep and held.configured:
            _policies[held.scope] = held.policy
    finally:
        held.open = False
        _window.reset(token)


@contextmanager
def trial() -> Iterator[None]:  # REQ-2222
    """Within this block :func:`configure` changes the policy for the current context only, and
    the change ends with the block: an apply configures the policy before it writes anything, and
    a dry run of one must not change what the org's other requests read."""
    with _opened(keep=False):
        yield


@contextmanager
def staged() -> Iterator[None]:  # REQ-1266, REQ-2006
    """A runtime build's window: as :func:`trial`, and when the block ends normally the policy it
    configured last becomes the scope's, in one write.

    A build sets the org's own mode, and a demo's rebuild its configuration's before that
    (``app._build_org_runtime``). Two builds of one org's environments run at once (a sandbox's
    open, REQ-2006), and each reads its own window's policy, never the other's in-between value.
    Neither do the org's requests meanwhile. A block that configures nothing writes nothing (the
    scope's stays as it was), and one that raises leaves the scope's as it was."""
    with _opened(keep=True):
        yield


def _open_window() -> _Window | None:
    held = _window.get()
    if held is not None and held.open and held.scope == _scope():
        return held
    return None


def _current() -> _DomainPolicy:
    """The policy for the current scope, or the unscoped one before the scope's is set."""
    held = _open_window()
    if held is not None:
        return held.policy
    policy = _policies.get(_scope())
    return policy if policy is not None else _policies[None]


def configure(use_domains: bool | None, default_domain: str) -> None:  # REQ-154, REQ-432, REQ-433
    """Set the resolved policy for the current scope, before any registration."""
    held = _open_window()
    if held is not None:
        held.policy = _DomainPolicy(use_domains, default_domain)
        held.configured = True
        return
    _policies[_scope()] = _DomainPolicy(use_domains, default_domain)


def snapshot() -> tuple[bool | None, str]:  # REQ-1266
    """The current scope's resolved policy, for a caller that must carry it forward unchanged."""
    policy = _current()
    return policy.use_domains, policy.default_domain


def reset() -> None:
    """Restore the inert policy: the current scope, and the deployment-wide one it falls back to.

    Test isolation. A scoped entry left behind would outlive the test that wrote it, and the
    deployment-wide entry is what an unconfigured scope reads.
    """
    _policies.pop(_scope(), None)
    _policies[None] = _DomainPolicy()


def reset_all() -> None:  # REQ-1266
    """Drop every org's policy. Only a process teardown between deployments means this."""
    _policies.clear()
    _policies[None] = _DomainPolicy()


def use_domains() -> bool | None:  # REQ-471
    return _current().use_domains


def default_domain() -> str:  # REQ-471
    return _current().default_domain


def active() -> bool:  # REQ-471
    """True when the feature is engaged; gates every new code path."""
    return _current().use_domains is not None


def single_domain() -> bool:  # REQ-471
    return _current().use_domains is False


def resolve_domain_id(requested: str | None) -> str:  # REQ-367, REQ-418, REQ-432, REQ-433
    """Resolve the domain_id to store for a registration.

    Inert: returns ``requested or ""`` — the default (pre-feature) behavior.
    Namespaced (True): ``requested`` required.
    Single-domain (False): falsy ``requested`` coerces to ``default_domain``; a truthy
    value other than ``default_domain`` is a hard error.
    """
    policy = _current()
    if policy.use_domains is None:
        return requested or ""
    if policy.use_domains:
        if not requested:
            raise ValueError("domain_id is required when naming.use_domains=true")
        return requested
    if requested and requested != policy.default_domain:
        raise ValueError(
            f"naming.use_domains=false: cannot register domain {requested!r}; "
            f"only {policy.default_domain!r} is permitted"
        )
    return policy.default_domain


class TableDomainRequired(ValueError):  # REQ-1531, REQ-433
    """A table registration names no domain. Every table sits in a domain; refused by name."""

    code = "schema.table_domain_required"

    def __init__(self, table: str) -> None:
        super().__init__(f"Table {table!r} names no domain: every table is registered in a domain")
        self.table = table


class TablesOutsideDefaultDomain(RuntimeError):  # REQ-1919, REQ-2400
    """A configuration turns domains off while a domain other than the default one holds tables.
    Refused, naming each table and its domain: the apply moves none."""


class PlacedOutsideOneDomain(ValueError):  # REQ-1919
    """A configuration that states no domain mode, applied to an org with domains off, places
    objects in other domains. Refused, naming each, with the two ways to apply it."""

    def __init__(self, placed: list[str], default_domain: str) -> None:
        super().__init__(
            f"domains are off in this org, so everything sits in domain {default_domain!r}, and the "
            f"configuration places these in another: {', '.join(placed)}. Either map their domains "
            f"to {default_domain!r} (an import's domain map), or state naming.use_domains: true in "
            "the file to turn domains on"
        )


#: The one model name no table takes: JSON:API serves a domain's commands under
#: /data/jsonapi/<domain>/commands/<name>, so a table of that name would share the path (REQ-1929).
RESERVED_TABLE_NAME = "commands"


#: What the names Provisa writes into a statement of its own begin with (REQ-266): the name a
#: governed relation reads its table by, its change log's, the versions of a bitemporal table's.
RESERVED_PREFIX = "_provisa_"

#: The names governance and the stages after it read a relation of their own by, over a table's
#: columns: a column of that name could be taken for the relation (ClickHouse reads a qualifier as
#: a column first), so no source column is registered under one, aliased or not.
#: ``test_reserved_names`` holds it to the names the code writes.
OWN_RELATIONS = frozenset(
    RESERVED_PREFIX + name
    for name in (
        "source",
        "base",
        "log",
        "marker",
        "kept",
        "ranked",
        "version",
        "history",
        "v",
        "parent_keys",  # a nested read's parents' values, matched once (transpiler.nested_reads)
        "counted",  # the table a nested read counts a parent's rows in (transpiler.nested_reads)
        "has_many",  # that count's answer, read beside the parent's rows (transpiler.nested_reads)
        "target",  # a write's target while a row rule is bound to it (write_admission)
        "rule",  # a row rule's own relation in a write, numbered (write_admission)
        "listed",  # a table a row rule names the columns of, numbered (rule_column_lists)
        "position",  # which of a frame's keys a row is, beside the key columns (store_connection)
        "value",  # a value a join asked for, compared with the table's column (store_connection)
        "merge_key",  # a matched row's key as it stood, numbered, beside its columns (kept_mutations)
    )
)

#: The prefix of the internal name a governed relation carries a column's value under, for an
#: approved join on it (REQ-603) or a write's key. It begins with :data:`RESERVED_PREFIX`, so a
#: name a person writes that begins with it is refused as any reserved one is (REQ-266).
KEY_MARK = f"{RESERVED_PREFIX}key_{secrets.token_hex(4)}__"
#: The same as any process of the deployment makes it.
_KEY_MARKS = re.compile(rf"{RESERVED_PREFIX}key_[0-9a-f]{{8}}__")


#: This process's secret: what every metadata key governance reads a mark of its own under ends
#: with (:func:`trusted_mark`). Written nowhere.
_MARK_SECRET = secrets.token_hex(16)


def trusted_mark(name: str) -> str:  # REQ-039
    """The metadata key a mark governance trusts on a tree node is read under: ``name`` keyed
    with this process's secret, as the view mark is. No statement's text, and no tree kept or
    pickled by another process, carries it; a tree this process marked keeps it, copied or kept."""
    return f"{name}_{_MARK_SECRET}"


#: REQ-039: on a write a surface built (a GraphQL mutation's): its columns are named as they are
#: registered, never by the name one is published under.
STORED_NAMES = trusted_mark("provisa_stored_names")


def is_trusted_mark(key: str) -> bool:  # REQ-039
    """Whether ``key`` is a metadata key made by :func:`trusted_mark` in this process."""
    return key.endswith(f"_{_MARK_SECRET}")


def without_key_marks(text: str) -> str:  # REQ-039
    """``text`` with :data:`KEY_MARK` taken out of every name in it: ``"<mark>id"`` reads
    ``"id"``. No text that leaves the server carries it: an error, a log, a span and an audit
    row (``security.redaction``), an EXPLAIN, a statement shown, a request's statistics. So with the
    secret of the mark Provisa raises an error with (``pg_error``, REQ-2087)."""
    from provisa.core.pg_error import without_secret

    return without_secret(_KEY_MARKS.sub("", text))


def value_without_key_marks(value: Any) -> Any:  # REQ-039
    """:func:`without_key_marks` over every string inside ``value``, a dict's keys included."""
    if isinstance(value, str):
        return without_key_marks(value)
    if isinstance(value, dict):
        return {value_without_key_marks(k): value_without_key_marks(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(value_without_key_marks(v) for v in value)
    return value


def reserved_name(name: str) -> bool:  # REQ-266
    """Whether ``name`` begins with :data:`RESERVED_PREFIX` to any engine: in any letter case,
    and in any spelling an engine compares equal -- MySQL and SQL Server tell no accent or width
    apart in an identifier and pass over a control character, MySQL reads ``\u00df`` as s, and an
    upper-case fold takes ``\u0131`` and ``\u017f`` for I and S."""
    import unicodedata

    if name.isascii() and name.isprintable():
        return name.lower().startswith(RESERVED_PREFIX)
    plain = "".join(
        char
        for char in unicodedata.normalize("NFKD", name)
        if unicodedata.category(char) not in ("Mn", "Cf", "Cc")
    )
    plain = plain.replace("\u00df", "s").replace("\u1e9e", "s")
    return plain.upper().lower().startswith(RESERVED_PREFIX)


def reserved_name_message(what: str, name: str) -> str:
    """Why ``name`` is refused as a ``what`` name."""
    return (
        f"{what} name {name!r} is reserved: names beginning with {RESERVED_PREFIX} are Provisa's "
        "own. Use another name."
    )


class ReservedPrefixName(ValueError):  # REQ-266
    """A table, a column or a temporary table is given a name Provisa keeps for itself, or an
    administrator's predicate uses one."""

    code = "schema.name_reserved_prefix"

    def __init__(self, what: str, name: str, instead: str = "") -> None:
        super().__init__(reserved_name_message(what, name) + instead)
        self.table = name


class ReservedSourceColumn(ReservedPrefixName):  # REQ-266
    """A source's column is registered under its own name, which begins with Provisa's prefix."""

    code = "schema.source_column_reserved_prefix"

    def __init__(self, name: str) -> None:
        super().__init__(
            "Column",
            name,
            " To register a source column of that name, give it another one: set its alias "
            "(`alias` in a configuration, the column's alias in the admin UI).",
        )


def refuse_reserved_name(what: str, *names: str | None) -> None:  # REQ-266
    """Refuse a ``what`` whose name or alias is one of Provisa's own, as given or once the SQL
    naming convention has applied (:class:`ReservedPrefixName`)."""
    from provisa.compiler.naming import apply_sql_name

    for name in names:
        if name and (reserved_name(name) or reserved_name(apply_sql_name(name))):
            raise ReservedPrefixName(what, name)


def refuse_reserved_column(name: str, alias: str | None) -> None:  # REQ-266
    """Refuse a registered column whose name in SQL is one of Provisa's own. A source names its
    columns as it likes (Provisa's own Neo4j export writes ``_provisa_id``), so one whose name in
    the source begins with the prefix is registered under an alias that does not
    (:class:`ReservedSourceColumn` says so) -- except under a name governance itself reads a
    relation by (:data:`OWN_RELATIONS`), which an engine could take for that relation."""
    refuse_reserved_name("Column", alias)
    # ``_provisa_source_0``: one of several relations a statement reads (mv.view_reinject).
    if name.casefold().rstrip("0123456789").rstrip("_") in OWN_RELATIONS:
        raise ReservedPrefixName("Column", name)
    if alias:
        return
    try:
        refuse_reserved_name("Column", name)
    except ReservedPrefixName:
        raise ReservedSourceColumn(name) from None


def refuse_reserved_names_in(sql: str, what: str = "SQL") -> None:  # REQ-266
    """Refuse an administrator's SQL -- a view's, a row rule's, a write grant's, any predicate's or
    expression's -- that gives or reads one of Provisa's own names (:class:`ReservedPrefixName`),
    as a statement that does is refused: it becomes part of every statement it applies to.
    ``what`` says whose SQL it is. SQL that cannot be read is refused as such (a ValueError)."""
    from sqlglot.errors import TokenError
    from sqlglot.tokens import TokenType

    from provisa.pgcatalog_core.pg_text import pg_tokens

    try:
        tokens = pg_tokens(sql)
    except TokenError as exc:
        raise ValueError(f"{what} does not parse: {exc}") from exc
    for token in tokens:
        if token.token_type in (TokenType.VAR, TokenType.IDENTIFIER) and reserved_name(token.text):
            raise ReservedPrefixName(what, token.text)


def refuse_reserved_names_of(tree: "Expr", what: str) -> None:  # REQ-266, REQ-913
    """:func:`refuse_reserved_names_in` of an administrator's SQL already read as ``tree``: the
    check where it is applied."""
    from sqlglot.expressions import Identifier

    for identifier in tree.find_all(Identifier):
        if reserved_name(identifier.name):
            raise ReservedPrefixName(what, identifier.name)


class ReservedTableName(ValueError):  # REQ-1929
    """A table is named ``commands``, the name JSON:API keeps for a domain's commands."""

    code = "schema.table_name_reserved"

    def __init__(self, table: str) -> None:
        super().__init__(
            f"Table name {table!r} is reserved: a domain's commands are served under "
            f"'{RESERVED_TABLE_NAME}'. Register the table under another name or alias."
        )
        self.table = table


#: The registered model as one property graph, which GRAPH_TABLE reads by this name (REQ-2515).
MODEL_GRAPH = "provisa_graph"


class ReservedGraphName(ReservedTableName):  # REQ-2515
    """A table is given the name of the registered model's own graph."""

    code = "schema.table_name_is_model_graph"

    def __init__(self, table: str) -> None:
        ValueError.__init__(
            self,
            f"Table name {table!r} is reserved: it is the registered model's own graph, which "
            "GRAPH_TABLE reads. Register the table under another name or alias.",
        )
        self.table = table


def require_table_name(table: str, alias: str | None) -> None:  # REQ-1929
    """Refuse a table whose name or alias is ``commands`` in any case once the SQL naming
    convention has applied (:class:`ReservedTableName`), is the model's own graph's
    (:class:`ReservedGraphName`), or begins with Provisa's own prefix (:class:`ReservedPrefixName`). Every path that saves a table asks."""
    from provisa.compiler.naming import apply_sql_name

    refuse_reserved_name("Table", table, alias)
    for name in (table, alias):
        if name and apply_sql_name(name).casefold() == RESERVED_TABLE_NAME:
            raise ReservedTableName(name)
        if name and apply_sql_name(name).casefold() == MODEL_GRAPH:
            raise ReservedGraphName(name)


def table_domain_id(requested: str | None, table: str) -> str:  # REQ-1531, REQ-433
    """The domain a table is registered into. Every table sits in a domain: an empty domain is
    refused (:class:`TableDomainRequired`) on every path that saves one -- a single or bulk
    registration, a source's register step, the Wikidata starter and class tables, a
    configuration import or apply. In single-domain mode the one domain is used."""
    if not requested and not single_domain():
        raise TableDomainRequired(table)
    return resolve_domain_id(requested)


def command_domain_id(requested: str | None, name: str) -> str:  # REQ-1531
    """The domain a command or webhook is saved into. Every one sits in a domain: an empty
    domain is refused, by every path that saves one. In single-domain mode the one domain is
    used, as for a table."""
    if not requested and not single_domain():
        raise ValueError(f"{name!r} names no domain: a command or webhook sits in a domain")
    return resolve_domain_id(requested)


def import_default() -> str:  # REQ-471
    """Domain id for dynamic importers (hasura/fk introspection) that carry no domain info.

    Inert preserves the ``"default"`` literal these paths used; once the
    feature is engaged they fall under the configured ``default_domain``.
    """
    if not active():
        return "default"
    return _current().default_domain


def system_domain_ids() -> list[str]:  # REQ-471
    """Domain ids always preserved across replace-mode reloads."""
    ids = list(_SYSTEM_DOMAIN_IDS)
    policy = _current()
    if policy.use_domains is False:
        ids.append(policy.default_domain)
    return ids


def system_like_domain_ids() -> list[str]:  # REQ-2281
    """The domains grouped as system in every domain list and left out of every picker that puts
    something into a domain: the system domains and the Entities domain. A listing rule only:
    access to Entities stays the ordinary domain rights, so nothing that grants or gates reads this."""
    return [*system_domain_ids(), ENTITIES_DOMAIN_ID]


def is_system_like_domain(domain_id: str) -> bool:  # REQ-2281
    return domain_id in system_like_domain_ids()


def kept_domain_ids() -> list[str]:  # REQ-471, REQ-2281
    """Domain ids never deleted and always preserved across replace-mode reloads: the system
    domains and the Entities domain, which every org holds."""
    return system_like_domain_ids()
