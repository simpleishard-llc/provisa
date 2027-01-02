# Copyright (c) 2026 Kenneth Stott
# Canary: 2c9f5a71-e3b8-4d06-8a4f-6b1d0e7c3f95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Cypher label map and a Cypher statement's translation, kept so a repeated request does not
rebuild them (REQ-1877).

Both are pure functions of the registry. The label map (``CypherLabelMap.from_schema``) names
every registered table and column; the translation (parse, Cypher -> SQL, graph rewrites, semantic
SQL) depends on the statement text and that map, never on a parameter's value — bound values
travel separately, in the order the translation names.

A translation is a plan: it is kept through ``provisa.pgwire.governed_plan``, the one mechanism
every surface keeps a plan with — the org's own size-bounded store, a key carrying the schema
generation and the role, and an entry that answers only while the registry objects it was built
from are still the same objects. A label map follows the same identity rule but is not an entry
of that store: it is as large as the registry, so it is held per org, role and domain-access
scope for exactly as long as the schema generation lasts, and never waits to be evicted
(:func:`kept_label_map`).

Every Cypher surface (HTTP, Bolt, Arrow Flight) reads both here. A label map is keyed by the
inputs it is built from, so two surfaces whose inputs agree share one map. A translation is keyed
by the surface as well, because each surface admits a statement by its own checks before it
translates it, and only an admitted statement is kept.

What is never kept: a write, a statement a surface answers without translating (procedures,
registered commands, catalog probes), and a statement that failed any check."""

# Requirements: REQ-1877

from __future__ import annotations

import datetime
import functools
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from provisa.compiler.params import spelled
from provisa.pgwire import statement_shape
from provisa.pgwire.governed_plan import ModelView, PlanSlot, planned, planned_now
from provisa.pgwire.statement_shape import Lifted

if TYPE_CHECKING:
    from provisa.gql.label_map import CypherLabelMap
    from provisa.gql.mistakes import UnservedHopRefused


async def record_unserved_hop(  # REQ-442, REQ-1386
    refused: UnservedHopRefused, cypher: str, role_id: str, state: Any
) -> None:
    """Write the denial record of a hop refused at translation, as the pipeline writes one for
    each statement governance refuses: ``cypher`` never reaches it, so the surface that
    translated it calls this before it answers."""
    from provisa.audit.pipeline import write_denial

    await write_denial(
        cypher, role_id, None, None, state, named=refused.table_ids, language="cypher"
    )


def _registry_anchors(state: Any) -> tuple[Any, ...]:
    """The registry objects a label map is built from, beyond the role's governance objects."""
    return _anchors_of(state.schema_build_cache, state)


def _anchors_of(registry: Any, state: Any) -> tuple[Any, ...]:
    return (
        registry.get("tables"),
        registry.get("relationships"),
        registry.get("column_types"),
        state.source_catalogs,
    )


def _access_key(domain_access: list[str] | None) -> list[str] | None:
    return None if domain_access is None else sorted(domain_access)


@dataclass(frozen=True)
class _KeptLabelMap:
    generation: tuple[Any, Any]
    anchors: tuple[Any, ...]
    label_map: CypherLabelMap


def label_map_key(
    role_id: str, domain_access: list[str] | None, cross_domain: bool, business_view: bool
) -> tuple[Any, ...]:
    """What a label map depends on besides the registry itself: the role (whose compilation
    context it is built from) and the scope it is built for. Not the person — every person acting
    as the role under the same domain access reads the same map."""
    access = None if domain_access is None else tuple(sorted(domain_access))
    return (role_id, access, cross_domain, business_view)


class GraphModel(ModelView):
    """The model as one request builds its label maps from it: what every plan is kept under
    (``pgwire.governed_plan.ModelView``) and the registry beside it, taken once, before any of them
    is read. ``context`` is the role's compilation context the request read before; ``statement``
    and ``surface``: as on :class:`ModelView`."""

    def __init__(
        self, state: Any, role_id: str, context: Any, statement: str = "", surface: Any = None
    ) -> None:
        super().__init__(state, role_id, statement, surface)
        self.registry = state.schema_build_cache
        self.anchors = (*self.anchors, *_anchors_of(self.registry, state))
        # False: a rebuild has replaced the context since the request read it.
        self.current = context is self.surface.context

    def masked(self) -> dict[int, frozenset[str]]:
        """By table id, each column the role does not read as it is stored (REQ-665): through a mask
        or a fake of its own, or, for a set of held roles, where any of them reads it so or is not
        served it, whichever row it is of."""
        from provisa.compiler.rls import PLAIN

        out: dict[int, set[str]] = {}
        for (table_id, reader), columns in self.masking_rules.items():
            if reader == self.role_id:
                out.setdefault(table_id, set()).update(columns)
        rls = self.surface.rls
        if rls is None:  # a role holding no row rules has none, and is no set of held roles
            return {table_id: frozenset(columns) for table_id, columns in out.items()}
        for table_id, reads in rls.member_reads.items():
            for column, treatments in reads.columns.items():
                if any(rank != PLAIN for rank, _, _ in treatments):
                    out.setdefault(table_id, set()).add(column)
        return {table_id: frozenset(columns) for table_id, columns in out.items()}


def kept_label_map(
    model: GraphModel,
    *,
    domain_access: list[str] | None,
    cross_domain: bool,
    business_view: bool,
    build: Callable[[], CypherLabelMap],
) -> CypherLabelMap:
    """The role's label map for these inputs, built by ``build`` only when none is kept.

    ``build`` reads the context ``model`` was made with and ``model.registry``, and no other part
    of the model. ``domain_access`` is the access the map is scoped to, ``cross_domain`` whether it
    is built with the whole registry (each table's whole key and modeling role), ``business_view``
    whether system-domain nodes are dropped. The map is shared by every request it answers: callers
    read it, never mutate it.

    Kept in the org's ``cypher_label_maps`` under the plan store's own rule
    (``pgwire.governed_plan``): a map answers only for the schema generation it was built in and
    only while the registry objects it was built from are still the same objects, and nothing is
    kept while a rebuild is in progress, when the generation moved during the build, or of a
    context a rebuild had replaced before it. Unlike a plan it does not sit in the size-bounded
    store until evicted — it is as large as the registry and has one entry per role scope, so the
    generation is its whole lifetime: keeping a new generation's map drops every older one."""
    if not model.current:
        return build()
    maps = model.state.cypher_label_maps
    key = label_map_key(model.role_id, domain_access, cross_domain, business_view)
    kept = maps.get(key)
    if (
        isinstance(kept, _KeptLabelMap)
        and kept.generation == model.generation
        and len(kept.anchors) == len(model.anchors)
        and all(a is b for a, b in zip(kept.anchors, model.anchors))
    ):
        return kept.label_map
    label_map = build()
    if model.may_keep():
        for stale in [k for k, v in list(maps.items()) if v.generation != model.generation]:
            maps.pop(stale, None)
        maps[key] = _KeptLabelMap(model.generation, model.anchors, label_map)
    return label_map


@dataclass(frozen=True)
class CypherTranslation:
    """One admitted Cypher read, translated: everything a request needs short of its own values."""

    # REQ-913: the semantic statement as the translator built it, the tree the pipeline governs.
    # Shared by every request it is kept for: never changed (:meth:`statement` copies it).
    semantic: Any
    # $name parameters in the positional order the SQL binds them.
    ordered_params: tuple[str, ...]
    # Every $name the statement references: each request must supply all of them.
    param_names: tuple[str, ...]
    # RETURN alias -> graph kind, read by row assembly. Shared: never mutated.
    graph_vars: dict[str, Any]
    # REQ-2426: the relationships the statement names that were left out for its reader
    # (gql.left_out), server-side only.
    left_out: tuple[Any, ...]
    # REQ-394: the returned columns that hold node ids (graph_analytics.node_numbers.numbered).
    node_ids: frozenset[str] = field(default=frozenset(), kw_only=True)
    # REQ-2448: a composed command's rows, by the parameter they are bound to
    # (compiler.given_rows). A translation holding any is this request's alone, never kept.
    rows: Mapping[str, str] = field(default_factory=dict, kw_only=True)

    def bind(self, params: dict[str, Any]) -> list[Any]:
        """This request's values in binding order; an unsupplied parameter is refused."""
        from provisa.cypher.params import bind_params

        from provisa.gql.temporal import bindable

        named = dict(zip(self.param_names, bind_params(list(self.param_names), params)))
        named.update(self.rows)
        return [
            named[name] if name in named else bindable(params.get(name))
            for name in self.ordered_params
        ]

    @functools.cached_property
    def text(self) -> str:
        """The semantic statement's rendering, its key in the pipeline (REQ-913): written once
        per kept translation, never per request."""
        return self.semantic.sql(dialect="postgres")

    @functools.cached_property
    def checks(self) -> tuple[str, ...]:
        """The walks' own checks in the statement, which the relationship guard knows each by its
        text (REQ-603): found once per kept translation."""
        from provisa.compiler.walk_checks import checks_of

        return checks_of(self.semantic)

    def statement(self, values: list[Any]) -> Any:  # noqa: ANN401 -- an EntryStatement
        """This request's statement as the pipeline takes it (REQ-913,
        ``compiler.params.EntryStatement``): the shared semantic tree and its rendering, with
        ``values`` (from :meth:`bind`) beside them. Neither copied nor rendered per request: the
        pipeline never changes the tree and copies it only to govern it (REQ-1877)."""
        from provisa.compiler.params import EntryStatement
        from provisa.compiler.walk_checks import recall

        recall(self.checks)
        return EntryStatement(self.semantic, self.text, tuple(values), cypher=True)


def parameter_shape(params: dict[str, Any]) -> list[tuple[str, ...]]:
    """The shape, not the values: which parameters are supplied and as what type -- a temporal
    value as its kind (a local time or date time, one with an offset) and its zone, which its
    translation is made for (REQ-2173), so a local value is never answered as a zoned one's; and
    maps as the type each key is read as (given_maps.shape)."""
    from provisa.gql.given_maps import shape
    from provisa.gql.temporal import value_kind, value_zone

    return sorted(
        (
            name,
            type(value).__name__,
            value_kind(value) or shape(value),
            value_zone(value) or "",
        )
        for name, value in params.items()
    )


@dataclass(frozen=True)
class _ShapedTranslation(CypherTranslation):
    """A request's translation where its statement is planned by its shape (REQ-1877,
    ``pgwire.statement_shape``): ``shape``'s, kept for every value, and the values this request's
    text writes, bound beside its own."""

    shape: CypherTranslation
    lifted: Lifted

    @classmethod
    def of(cls, shape: CypherTranslation, lifted: Lifted) -> "_ShapedTranslation":
        return cls(
            shape.semantic,
            shape.ordered_params,
            shape.param_names,
            shape.graph_vars,
            shape.left_out,
            shape,
            lifted,
            node_ids=shape.node_ids,
        )

    @property
    def text(self) -> str:  # pyright: ignore[reportIncompatibleVariableOverride]
        return self.shape.text

    @property
    def checks(self) -> tuple[str, ...]:  # pyright: ignore[reportIncompatibleVariableOverride]
        return self.shape.checks

    def bind(self, params: dict[str, Any]) -> list[Any]:
        """The client's values as the shape binds them, then the lifted ones as their columns'
        own types (a date, a timestamp): a client's temporal parameter is bound as the
        text its placeholder is cast from, and these have no cast."""
        named = zip(_lifted_names(len(self.lifted.values)), self.lifted.values)
        values = self.shape.bind({**params, **dict(named)})
        for number, nth in _lifted_numbers(self.shape).items():
            values[number - 1] = self.lifted.values[nth]
        return values

    def statement(self, values: list[Any]) -> Any:  # noqa: ANN401 -- an EntryStatement
        from provisa.compiler.params import EntryStatement
        from provisa.compiler.walk_checks import recall

        recall(self.checks)
        written = {
            number: self.lifted.written[nth] for number, nth in _lifted_numbers(self.shape).items()
        }
        return EntryStatement(self.semantic, self.text, tuple(values), written, cypher=True)


def _lifted_names(count: int) -> list[str]:
    return [f"{statement_shape.LIFTED}{nth}" for nth in range(1, count + 1)]


def _lifted_numbers(translation: CypherTranslation) -> dict[int, int]:
    """The number in the statement of each value lifted from its text -> which of them it is."""
    start = len(statement_shape.LIFTED)
    return {
        number: int(name[start:]) - 1
        for number, name in enumerate(translation.ordered_params, 1)
        if name.startswith(statement_shape.LIFTED)
    }


def _as_translated(written: str, value: Any) -> str:  # noqa: ANN401 -- a bound value
    """A lifted value as its own text's translation writes it. REQ-409: a WHERE's date and time
    with no offset is written as the TIMESTAMP cast of its text, and a value bound as a timestamp
    (its column's type) is that timestamp; any other value is written as its text."""
    if not isinstance(value, datetime.datetime):
        return written
    from sqlglot import exp

    from provisa.gql.translator import _timestamp_literal

    text = written[1:-1].replace("''", "'")
    return _timestamp_literal(exp.Literal.string(text)).sql(dialect="postgres")


def _same_translation(made: Any, first: Any, theirs: Lifted) -> bool:
    """Whether the translation made with its values bound is ``first``, given its values back."""
    if not isinstance(made, CypherTranslation):
        return False
    lifted = _lifted_numbers(made)
    written = {
        number: _as_translated(theirs.written[nth], theirs.values[nth])
        for number, nth in lifted.items()
    }
    own = [
        (number, name) for number, name in enumerate(made.ordered_params, 1) if number not in lifted
    ]
    # The client's own parameters are numbered as if no other stood among them.
    written.update({number: f"${nth}" for nth, (number, _name) in enumerate(own, 1)})
    return (
        len(set(lifted.values())) == len(theirs.written)
        and tuple(name for _number, name in own) == first.ordered_params
        and made.graph_vars == first.graph_vars
        and spelled(made.text, written) == first.text
    )


#: What translates a statement's text with its parameters, and whether the translation is kept.
Translate = Callable[[str, dict[str, Any]], Awaitable[tuple[Any, bool]]]
TranslateNow = Callable[[str, dict[str, Any]], tuple[Any, bool]]


class TranslationRequest:
    """One request's view of the plan store: the translation kept, or the one it builds."""

    def __init__(
        self,
        state: Any,
        role_id: str,
        *,
        context: Any,
        surface: str,
        domain_access: list[str] | None,
        cypher: str,
        params: dict[str, Any],
        sent: str | None = None,
    ) -> None:
        """``context``: the role's compilation context the request took, which the statement is
        translated over. It anchors what these slots keep: a translation made with a context a
        rebuild has since replaced answers no later request. ``surface``: the name of the protocol
        asking. ``sent``: the text the client sent, for the record of a refusal, where ``cypher``
        is one made from it."""
        from provisa.security.selected_domains import wildcard_selection

        # REQ-2376: a translation is made for the domain filter's selection its wildcards reach.
        selection = wildcard_selection()
        self._state = state
        self._role_id = role_id
        self._context = context
        self._cypher = cypher
        self._sent = cypher if sent is None else sent
        self._params = params
        self._view: ModelView | None = None
        self._key = (
            surface,
            _access_key(domain_access),
            *(() if selection is None else (("provisa.wildcard_domains", sorted(selection)),)),
        )

    def _model(self) -> ModelView:
        """The model as this request found it, taken once, when it first looks for a kept
        translation: every slot is made under it (REQ-2396)."""
        if self._view is None:
            self._view = ModelView(self._state, self._role_id, self._sent)
        return self._view

    def _slot(self, *body: Any) -> PlanSlot:
        return PlanSlot(
            self._state,
            "cypher",
            self._role_id,
            self._key,
            *body,
            held=(self._context,),
            extra_anchors=(
                *_registry_anchors(self._state),
                self._state.relationships,
            ),
            view=self._model(),
        )

    async def planned(self, translate: Translate) -> Any:
        """The translation, made once however many requests miss on it at the same time
        (REQ-2404): ``translate`` answers it, or what this request is answered with in its place,
        and whether it is one to keep. Where the statement's own text writes values, they are
        bound in the translation kept for its shape (REQ-1877)."""

        async def kept(cypher: str, params: dict[str, Any]) -> tuple[Any, bool]:
            alone: list[Any] = []

            async def build() -> tuple[Any, bool]:
                made, shared = await translate(cypher, params)
                if not shared:
                    alone.append(made)
                return made, shared

            made = await planned(self._slot(cypher, parameter_shape(params)), build)
            return (alone[0], False) if alone else (made, True)

        return await self._by_shape(kept)

    def planned_now(self, translate: TranslateNow) -> Any:
        """:meth:`planned` for a surface that translates on its own thread."""

        async def kept(cypher: str, params: dict[str, Any]) -> tuple[Any, bool]:
            alone: list[Any] = []

            def build() -> tuple[Any, bool]:
                made, shared = translate(cypher, params)
                if not shared:
                    alone.append(made)
                return made, shared

            made = planned_now(self._slot(cypher, parameter_shape(params)), build)
            return (alone[0], False) if alone else (made, True)

        return statement_shape.now(self._by_shape(kept))

    async def _by_shape(
        self, kept: Callable[[str, dict[str, Any]], Awaitable[tuple[Any, bool]]]
    ) -> Any:
        params = self._params
        found = self._slot(self._cypher, parameter_shape(params)).cached()
        if found is not None:
            return found
        text = statement_shape.split(self._cypher, "cypher")
        if text is None or any(name.startswith(statement_shape.LIFTED) for name in params):
            return (await kept(self._cypher, params))[0]

        async def lifted(positions: Collection[int]) -> tuple[Any, bool]:
            values = [statement_shape.value_of(text.tokens[i]) for i in positions]
            # A parameter arrives as a float, never a Decimal: it is translated as one.
            given = [float(v) if isinstance(v, Decimal) else v for v in values]
            named = dict(zip(_lifted_names(len(given)), given))
            return await kept(text.text(positions), {**params, **named})

        async def by_shape(positions: tuple[int, ...]) -> Any:
            made, shared = await lifted(positions)
            return made if shared else None

        async def analyse() -> dict[int, statement_shape.Operand]:
            made, shared = await lifted(range(len(text.tokens)))
            if not shared:
                return {}
            return self._operands(made)

        made, values = await statement_shape.ShapeRequest(
            text, functools.partial(self._slot, parameter_shape(params))
        ).answer(
            own=lambda: kept(self._cypher, params),
            analyse=analyse,
            by_shape=by_shape,
            same=_same_translation,
            compared=lambda made: made,
        )
        return made if values is None else _ShapedTranslation.of(made, values)

    def _operands(self, made: CypherTranslation) -> dict[int, statement_shape.Operand]:
        """The values lifted from the statement's text that decide nothing, by their position."""
        registered = statement_shape.Registered.of(self._model())
        found = statement_shape.operands(made.semantic, registered)
        positions: dict[int, set[Any]] = {}
        for number, position in _lifted_numbers(made).items():
            positions.setdefault(position, set()).add(found.get(number))
        return {
            position: operand
            for position, held in positions.items()
            if len(held) == 1 and (operand := held.pop()) is not None
        }
