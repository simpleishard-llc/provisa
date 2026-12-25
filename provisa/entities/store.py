# Copyright (c) 2026 Kenneth Stott
# Canary: 6ae8976b-f2d6-44f9-8e97-8bfca531f092
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: the entities model store -- entities, their rules, canonical sources, aliases, the
formatting rules columns add and the exclusions stewards made. The control plane holds what was
declared; the hubs and links are built from it on the serving engine
(:mod:`provisa.entities.build`).

An entity is created from a glossary term and shares its name and definition; its name is
org-wide. Its value sources are its term's groundings (:mod:`provisa.entities.groundings`), so a
term becomes an entity only once it has a name or identifier grounding (amended 2026-12-01).

Aliases are stored normalized by the entity's name rules. The rules are one PostgreSQL expression
built as a tree (:func:`provisa.entities.normalize.normalized_select`); the control plane is
PostgreSQL (REQ-2014), so an alias is normalized by the same expression its values meet on the
engine.
"""

# Requirements: REQ-2281, REQ-2374

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, literal_column, select, update
from sqlglot import exp
from sqlglot.errors import ParseError

from provisa.core.schema_org import (
    entities,
    entity_aliases,
    entity_column_rules,
    entity_exclusions,
    glossary_terms,
    registered_tables,
    table_columns,
)
from provisa.entities.blocking import validate_keys
from provisa.entities.model import (
    DEFAULT_BLOCK_SIZE_LIMIT,
    DISCLOSURES,
    KEY_ROLE,
    KINDS,
    SURVIVORSHIP,
    Entity,
    AliasesRefused,
    EntityRefused,
)
from provisa.entities.reading import in_one_reading, once
from provisa.entities.normalize import (
    NAME_RULES,
    effective_rules,
    normalize_expr,
    normalized_select,
    validate_rules,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from provisa.core.database import Connection


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _check_disclosure(disclosure: str) -> None:
    if disclosure not in DISCLOSURES:
        raise EntityRefused(
            f"Disclosure {disclosure!r} is not one of {', '.join(sorted(DISCLOSURES))}",
            "entity.bad_disclosure",
            disclosure=disclosure,
        )


def _check_fuzzy_threshold(threshold: float | None) -> None:
    if threshold is not None and not 0 < threshold < 1:
        raise EntityRefused(
            f"A fuzzy-matching threshold is a similarity between 0 and 1, not {threshold!r}",
            "entity.bad_fuzzy_threshold",
            threshold=str(threshold),
        )


def _check_name_frequency_threshold(threshold: float | None) -> None:
    """REQ-2372: a name frequency threshold is a share of the entity's name rows."""
    if threshold is not None and not 0 < threshold < 1:
        raise EntityRefused(
            f"A name frequency threshold is a share of the name rows between 0 and 1, not "
            f"{threshold!r}",
            "entity.bad_name_frequency_threshold",
            threshold=str(threshold),
        )


def _check_block_size_limit(limit: int) -> None:
    """REQ-2374: a block size limit is a count of rows, at least 2 (a block of one row compares
    nothing)."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 2:
        raise EntityRefused(
            f"A block size limit is a whole number of rows of at least 2, not {limit!r}",
            "entity.bad_block_size_limit",
            limit=str(limit),
        )


def _check_kind(kind: str) -> None:
    """REQ-2281 (amended 2026-12-03): an entity is resolved or keyed."""
    if kind not in KINDS:
        raise EntityRefused(
            f"Kind {kind!r} is not one of {', '.join(KINDS)}", "entity.bad_kind", kind=kind
        )


def _check_survivorship(rule: str) -> None:
    if rule not in SURVIVORSHIP:
        raise EntityRefused(
            f"Survivorship {rule!r} is not one of {', '.join(sorted(SURVIVORSHIP))}",
            "entity.bad_survivorship",
            survivorship=rule,
        )


def normalization_of(raw: Any) -> dict:
    """An entity's normalization in its stored shape, each list validated:
    ``{"name": [...], "identifier": {kind: [...]}}``; a role it leaves out keeps the rules the
    requirement states (``normalize.NAME_RULES``, ``IDENTIFIER_KIND_RULES``)."""
    if not isinstance(raw, dict) or set(raw) - {"name", "identifier"}:
        raise EntityRefused(
            'Normalization is {"name": [rules], "identifier": {kind: [rules]}}',
            "entity.bad_normalization",
        )
    out: dict[str, Any] = {}
    if "name" in raw:
        out["name"] = list(validate_rules(raw["name"] or []))
    identifiers = raw.get("identifier") or {}
    if not isinstance(identifiers, dict):
        raise EntityRefused(
            "Identifier rules are declared per identifier kind", "entity.bad_normalization"
        )
    out["identifier"] = {
        str(kind): list(validate_rules(rules or [])) for kind, rules in sorted(identifiers.items())
    }
    return out


@once
async def _entity_names(conn: "Connection") -> list[tuple[str, int]]:
    """Every entity's name and term, retired ones included: a name stays taken."""
    rows = (await conn.execute_core(select(entities.c.name, entities.c.term_id))).fetchall()
    return [(r.name, r.term_id) for r in rows]


async def refuse_term(conn: "Connection", term_id: int, name: str) -> None:
    """Refuse, by name, glossary term ``term_id`` named ``name`` where it can be no entity whatever
    roles its groundings take: its name is reserved or taken, or it is grounded only on library
    tables. What :func:`create_entity` asks of a term, and what the terms offered by + Entity are
    listed with (:func:`term_refusals`)."""
    from provisa.entities.groundings import refuse_library_grounding_only
    from provisa.entities.text.builtin import is_builtin

    if is_builtin(name):
        # REQ-2282 (amended 2026-12-02): text_<type> is a built-in text entity's name.
        raise EntityRefused(
            f"{name!r} is the name of a built-in text entity",
            "entity.name_reserved",
            name=name,
        )
    for taken, of_term in await _entity_names(conn):
        if taken == name or of_term == term_id:
            raise EntityRefused(
                f"An entity named {taken!r} already exists: entity names are org-wide",
                "entity.name_taken",
                name=taken,
            )
    # REQ-2281 (amended 2026-12-16): a term grounded only on library tables has no data grounding.
    await refuse_library_grounding_only(conn, term_id)


@in_one_reading
async def term_refusals(
    conn: "Connection", terms: "Iterable[tuple[int, str]]"
) -> dict[int, EntityRefused | None]:
    """REQ-2281 (amended 2026-12-24, AN ENTITY CAN ALSO BE STARTED FROM THE ENTITIES PAGE): for
    each term (its id and name), the refusal Make an entity would answer whatever roles were
    confirmed, or None for a term that can become an entity."""
    from provisa.entities.groundings import refuse_without_usable_grounding

    out: dict[int, EntityRefused | None] = {}
    for term_id, name in terms:
        try:
            await refuse_term(conn, term_id, name)
            await refuse_without_usable_grounding(conn, term_id, name)
        except EntityRefused as refusal:
            out[term_id] = refusal
        else:
            out[term_id] = None
    return out


async def create_entity(
    conn: "Connection",
    term_id: int,
    *,
    normalization: "dict | None" = None,
    disclosure: str = "count",
    survivorship: str = "most_complete",
    fuzzy_threshold: float | None = None,
    name_frequency_threshold: float | None = None,
    blocking_keys: "list[str] | None" = None,
    block_size_limit: int = DEFAULT_BLOCK_SIZE_LIMIT,
    kind: str = "resolved",
    by: str | None,
) -> str:
    """Create the entity of glossary term ``term_id``; its name is the term's. Refused when the
    term does not exist or is retired, when an entity of that name exists (names are org-wide,
    and a term is one entity at most), or when the term has no text grounding, a name or an
    identifier whose column is text (REQ-2281, amended 2026-12-02). A keyed entity (amended
    2026-12-03) needs none: it is refused unless the term has exactly one authoritative key
    grounding, whose table becomes its one canonical source; a resolved one is refused with an
    authoritative key grounding. Returns the entity's name."""
    from provisa.entities.groundings import (
        refuse_key_on_resolved,
        refuse_without_authoritative_key,
        refuse_without_name_or_identifier,
    )

    _check_kind(kind)
    stored = normalization_of(normalization or {})
    _check_disclosure(disclosure)
    _check_survivorship(survivorship)
    _check_fuzzy_threshold(fuzzy_threshold)
    _check_name_frequency_threshold(name_frequency_threshold)
    keys = None if blocking_keys is None else list(validate_keys(blocking_keys))
    _check_block_size_limit(block_size_limit)
    term = (
        await conn.execute_core(
            select(glossary_terms.c.name, glossary_terms.c.retired).where(
                glossary_terms.c.id == term_id
            )
        )
    ).fetchone()
    if term is None or term.retired:
        raise EntityRefused(
            f"No glossary term {term_id} to make an entity of",
            "entity.term_not_found",
            termId=term_id,
        )
    await refuse_term(conn, term_id, term.name)
    canonical: list[dict] = []
    if kind == "keyed":
        key = await refuse_without_authoritative_key(conn, term_id)
        # The authoritative source is the keyed entity's one canonical source.
        canonical = [{"table_id": int(key["table_id"]), "column_name": key["column_name"]}]
    else:
        await refuse_without_name_or_identifier(conn, term_id)
        await refuse_key_on_resolved(conn, term_id)
    await conn.execute_core(
        entities.insert().values(
            name=term.name,
            term_id=term_id,
            normalization=stored,
            disclosure=disclosure,
            survivorship=survivorship,
            fuzzy_threshold=fuzzy_threshold,
            name_frequency_threshold=name_frequency_threshold,
            blocking_keys=keys,
            block_size_limit=block_size_limit,
            canonical=canonical,
            closed=False,
            kind=kind,
            created_by=by,
            created_at=_now(),
        )
    )
    return term.name


def _entity_row(row: Any) -> dict:
    out = dict(row._mapping)
    out["normalization"] = dict(out["normalization"] or {})
    out["canonical"] = list(out["canonical"] or [])
    out["attribute_survivorship"] = dict(out["attribute_survivorship"])
    out["alias_lists"] = list(out["alias_lists"])
    out["crosswalks"] = list(out["crosswalks"])
    out["value_sources"] = list(out["value_sources"])
    return out


def _entity_select():
    return select(
        entities,
        glossary_terms.c.definition,
    ).join(glossary_terms, entities.c.term_id == glossary_terms.c.id)


async def get_entity(conn: "Connection", name: str) -> dict | None:
    """The entity ``name`` with its term's definition, or None."""
    row = (await conn.execute_core(_entity_select().where(entities.c.name == name))).fetchone()
    return None if row is None else _entity_row(row)


async def list_entities(conn: "Connection") -> list[dict]:
    """Every entity in service, by name."""
    rows = (
        await conn.execute_core(
            _entity_select().where(entities.c.retired.is_(False)).order_by(entities.c.name)
        )
    ).fetchall()
    return [_entity_row(r) for r in rows]


async def _require(conn: "Connection", name: str) -> dict:
    entity = await get_entity(conn, name)
    if entity is None:
        raise EntityRefused(f"No entity {name!r}", "entity.not_found", name=name)
    return entity


async def record_value_sources(conn: "Connection", name: str, held: Iterable[str]) -> None:
    """REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): add every column entity
    ``name`` reads values from now to those its builds have read from (``value_sources``), so a
    value it keeps is judged by the column it came from after that column stops feeding it; and
    each source its hub and values rows name (``held``, ``runner.held_sources``) that no column
    is known for, with none, so its values are withheld. A built-in text entity reads its names
    from the text columns scanned now, recorded as its found names' sources
    (``found.record_found_sources``)."""
    from provisa.entities.governance import entity_value_sources
    from provisa.entities.groundings import entity_sources
    from provisa.entities.text.builtin import is_builtin

    if is_builtin(name):
        from provisa.entities.text.found import record_found_sources
        from provisa.entities.text.scope import load_targets

        scanned = [(t.table_id, t.column_name) for t in await load_targets(conn)]
        await record_found_sources(conn, name, scanned)
        return
    entity = await _require(conn, name)
    listed = [int(a["table_id"]) for a in entity["alias_lists"]]
    tables = {
        int(r.id): {"id": int(r.id), "table_name": r.table_name}
        for r in (
            await conn.execute_core(
                select(registered_tables.c.id, registered_tables.c.table_name).where(
                    registered_tables.c.id.in_(listed)
                )
            )
        ).fetchall()
    }
    sources = entity_value_sources(
        entity,
        await entity_sources(conn, name),
        tables,
        (),  # only a built-in text entity holds found names (plans.load_plans), recorded above
    )
    recorded = [
        {"ref": ref, "table_id": table_id, "column_name": column}
        for ref, columns in sorted(sources.items())
        for table_id, column in sorted(columns)
    ]
    recorded += [
        {"ref": ref, "table_id": None, "column_name": None}
        for ref in sorted(set(held))
        if not sources.get(ref)
    ]
    recorded += [r for r in entity["value_sources"] if r["table_id"] is None and r not in recorded]
    if recorded != entity["value_sources"]:
        await conn.execute_core(
            update(entities).where(entities.c.name == name).values(value_sources=recorded)
        )


async def update_entity(
    conn: "Connection",
    name: str,
    *,
    normalization: "dict | None" = None,
    disclosure: str | None = None,
    survivorship: str | None = None,
    fuzzy_threshold: float | None = None,
    no_fuzzy: bool = False,
    name_frequency_threshold: float | None = None,
    no_name_frequency: bool = False,
    blocking_keys: "list[str] | None" = None,
    default_blocking: bool = False,
    block_size_limit: int | None = None,
    canonical: "list[dict] | None" = None,
    closed: bool | None = None,
    attribute_survivorship: "dict[str, str] | None" = None,
    alias_lists: "list[dict] | None" = None,
    crosswalks: "list[dict] | None" = None,
) -> None:
    """Change an entity's normalization, disclosure, survivorship rule, fuzzy-matching threshold,
    name frequency threshold, blocking keys, block size limit, canonical sources, whether it is
    closed or the survivorship rule of each of its attributes (``attribute_survivorship``,
    {attribute name: rule}, replacing the rules chosen before; REQ-2281 amended 2026-12-07) or its
    alias lists (``alias_lists``, as :func:`check_alias_lists` returns them, replacing the lists
    before; amended 2026-12-08) or its cross-reference adapters (``crosswalks``, as
    :func:`provisa.entities.crosswalk_store.check_crosswalks` returns them, replacing those before;
    amended 2026-12-20); None leaves one as it is. ``no_fuzzy`` turns fuzzy matching off, ``no_name_frequency`` lets every
    equal name merge, ``default_blocking`` blocks by the roles' defaults (REQ-2374)."""
    await _require(conn, name)
    values: dict[str, Any] = {}
    if normalization is not None:
        values["normalization"] = normalization_of(normalization)
    if disclosure is not None:
        _check_disclosure(disclosure)
        values["disclosure"] = disclosure
    if survivorship is not None:
        _check_survivorship(survivorship)
        values["survivorship"] = survivorship
    if no_fuzzy:
        values["fuzzy_threshold"] = None
    elif fuzzy_threshold is not None:
        _check_fuzzy_threshold(fuzzy_threshold)
        values["fuzzy_threshold"] = fuzzy_threshold
    if no_name_frequency:
        values["name_frequency_threshold"] = None
    elif name_frequency_threshold is not None:
        _check_name_frequency_threshold(name_frequency_threshold)
        values["name_frequency_threshold"] = name_frequency_threshold
    if default_blocking:
        values["blocking_keys"] = None
    elif blocking_keys is not None:
        values["blocking_keys"] = list(validate_keys(blocking_keys))
    if block_size_limit is not None:
        _check_block_size_limit(block_size_limit)
        values["block_size_limit"] = block_size_limit
    if canonical is not None:
        values["canonical"] = await _check_canonical(conn, name, canonical)
    if closed is not None:
        values["closed"] = bool(closed)
    if attribute_survivorship is not None:
        values["attribute_survivorship"] = await _check_attribute_survivorship(
            conn, name, attribute_survivorship
        )
    if alias_lists is not None:
        values["alias_lists"] = alias_lists
    if crosswalks is not None:
        values["crosswalks"] = crosswalks
    if closed is not None or canonical is not None:
        held = await _require(conn, name)
        if values.get("closed", held["closed"]) and not values.get("canonical", held["canonical"]):
            raise EntityRefused(
                f"Entity {name!r} is closed only with canonical sources to mint its hub rows",
                "entity.closed_without_canonical",
                entity=name,
            )
    if values:
        await conn.execute_core(update(entities).where(entities.c.name == name).values(**values))


async def _check_attribute_survivorship(
    conn: "Connection", name: str, chosen: dict[str, str]
) -> dict[str, str]:
    """REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): a steward's survivorship rule per
    attribute, each naming one of the entity's attributes (derived from its term,
    :func:`provisa.entities.groundings.entity_attributes`) and one of :data:`SURVIVORSHIP`; anything
    else is refused by name."""
    from provisa.entities.groundings import entity_attributes

    entity = await _require(conn, name)
    held = {a["attribute"] for a in await entity_attributes(conn, entity["term_id"])}
    for attribute, rule in chosen.items():
        if attribute not in held:
            raise EntityRefused(
                f"Entity {name!r} has no attribute {attribute!r}: its attributes come from its "
                "term",
                "entity.unknown_attribute",
                entity=name,
                attribute=attribute,
            )
        _check_survivorship(rule)
    return dict(sorted(chosen.items()))


async def watermark_columns(conn: "Connection", table_ids: "set[int]") -> dict[int, str | None]:
    """Each of ``table_ids``' watermark column (REQ-260), None where it declares none."""
    if not table_ids:
        return {}
    rows = await conn.execute_core(
        select(registered_tables.c.id, registered_tables.c.watermark_column).where(
            registered_tables.c.id.in_(table_ids)
        )
    )
    return {r.id: r.watermark_column for r in rows.fetchall()}


async def _check_canonical(conn: "Connection", name: str, listed: list[dict]) -> list[dict]:
    """REQ-2281 (amended 2026-12-01): canonical sources are name and identifier groundings of the
    entity, in precedence, each once. Anything else is refused by name. A keyed entity's one
    canonical source is its authoritative key (amended 2026-12-03), and nothing else."""
    from provisa.entities.groundings import entity_kind, entity_sources

    keyed = await entity_kind(conn, name) == "keyed"
    roles = (KEY_ROLE,) if keyed else ("name", "identifier")
    sources = {
        (s["table_id"], s["column_name"]): s
        for s in await entity_sources(conn, name)
        if s["role"] in roles
    }
    if keyed and [(int(i["table_id"]), str(i["column_name"])) for i in listed] != list(sources):
        raise EntityRefused(
            f"Entity {name!r} is keyed: its one canonical source is its authoritative key",
            "entity.keyed_canonical",
            entity=name,
        )
    out: list[dict] = []
    for item in listed:
        key = (int(item["table_id"]), str(item["column_name"]))
        if key not in sources:
            raise EntityRefused(
                f"Column {key[1]!r} of table {key[0]} is no name or identifier source of "
                f"entity {name!r}",
                "entity.canonical_not_source",
                entity=name,
                tableId=key[0],
                column=key[1],
            )
        if any((o["table_id"], o["column_name"]) == key for o in out):
            raise EntityRefused(
                f"Column {key[1]!r} of table {key[0]} is listed twice",
                "entity.canonical_repeated",
                tableId=key[0],
                column=key[1],
            )
        out.append({"table_id": key[0], "column_name": key[1]})
    return out


async def _alias_list_column(
    conn: "Connection", address: Any, readable: "frozenset[str] | None"
) -> Any:
    """The registered column at ``address`` (``domain.table.column``) a caller reaching
    ``readable`` domains (None: every one) may read: its table's id, domain and name, its name and
    its data type. A column of a withdrawn table, of a domain the caller cannot read, or none at
    all, is refused by its address."""
    text = address if isinstance(address, str) else ""
    table_address, _, column = text.rpartition(".")
    row = None
    if table_address and column:
        row = (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.domain_id,
                    registered_tables.c.table_name,
                    table_columns.c.column_name,
                    table_columns.c.data_type,
                )
                .join(table_columns, table_columns.c.table_id == registered_tables.c.id)
                .where(
                    (registered_tables.c.domain_id + "." + registered_tables.c.table_name)
                    == table_address,
                    table_columns.c.column_name == column,
                    registered_tables.c.withdrawn.is_(False),
                )
            )
        ).fetchone()
    if row is None or (readable is not None and row.domain_id not in readable):
        raise EntityRefused(
            f"No column {address!r} you can read: an alias list names columns as "
            "domain.table.column",
            "entity.alias_list_column_not_found",
            address=str(address),
        )
    return row


def _numeric(data_type: str | None) -> bool:
    """Whether a column of ``data_type`` holds numbers (an integer, decimal or floating type)."""
    if data_type is None:
        return False
    try:
        built = exp.DataType.build(data_type, dialect="postgres")
    except ParseError:  # a type name no dialect parses is no numeric type
        return False
    return built.is_type(*exp.DataType.NUMERIC_TYPES)


async def check_alias_lists(
    conn: "Connection", name: str, listed: Any, readable: "frozenset[str] | None"
) -> list[dict]:
    """REQ-2281 (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS; AN ALIAS LIST MAY CARRY
    A SCORE): entity ``name``'s alias lists as stored, from ``listed``: each ``{"canonical",
    "alias", "score", "cutoff"}``, its columns named ``domain.table.column`` among those a caller
    reaching ``readable`` domains may read, or a list the entity holds already, unchanged (one in
    a domain the caller cannot read is kept as stored). Refused by name: a column that does not
    resolve, columns of two tables, the canonical column as its own alias, a parameterized table
    (amended 2026-12-09), a score column that is not numeric, a cutoff without a score column
    or outside 0 to 1, and a list given twice."""
    from provisa.entities.groundings import parameterized_tables

    entity = await _require(conn, name)
    if not isinstance(listed, list):
        raise EntityRefused(
            "Alias lists are a list of {canonical, alias, score, cutoff}",
            "entity.bad_alias_lists",
        )
    held = [dict(h) for h in entity["alias_lists"]]
    out: list[dict] = []
    for item in listed:
        if not isinstance(item, dict):
            raise EntityRefused(
                "Alias lists are a list of {canonical, alias, score, cutoff}",
                "entity.bad_alias_lists",
            )
        if "table_id" in item:
            # A list the entity holds, sent back as stored (as one in a domain the caller cannot
            # read is shown to it).
            kept = {k: item.get(k) for k in _ALIAS_LIST_KEYS}
            if kept not in held:
                raise EntityRefused(
                    f"Entity {name!r} holds no such alias list; name a new one by its columns",
                    "entity.alias_list_not_held",
                    entity=name,
                )
            stored = kept
        else:
            canonical = await _alias_list_column(conn, item.get("canonical"), readable)
            alias = await _alias_list_column(conn, item.get("alias"), readable)
            score = (
                None
                if item.get("score") is None
                else await _alias_list_column(conn, item["score"], readable)
            )
            columns = [c for c in (canonical, alias, score) if c is not None]
            if len({c.id for c in columns}) > 1:
                raise EntityRefused(
                    "An alias list's columns are of one table: "
                    + ", ".join(f"{c.domain_id}.{c.table_name}.{c.column_name}" for c in columns),
                    "entity.alias_list_tables_differ",
                    entity=name,
                )
            if canonical.column_name == alias.column_name:
                raise EntityRefused(
                    f"Column {item.get('alias')!r} cannot be its own canonical column",
                    "entity.alias_list_same_column",
                    address=str(item.get("alias")),
                )
            parameters = (await parameterized_tables(conn, [canonical.id])).get(canonical.id)
            if parameters:
                raise EntityRefused(
                    f"Table {canonical.table_name!r} is parameterized (by "
                    f"{', '.join(parameters)}), so it cannot be an alias list",
                    "entity.alias_list_requires_parameters",
                    table=canonical.table_name,
                    parameters=", ".join(parameters),
                )
            if score is not None and not _numeric(score.data_type):
                raise EntityRefused(
                    f"Score column {item['score']!r} is {score.data_type or 'of no known type'}, "
                    "not numeric",
                    "entity.alias_list_score_not_numeric",
                    address=str(item["score"]),
                    dataType=score.data_type,
                )
            cutoff = item.get("cutoff")
            if cutoff is not None:
                if score is None:
                    raise EntityRefused(
                        "A cutoff needs a score column to compare",
                        "entity.alias_list_cutoff_without_score",
                    )
                if (
                    isinstance(cutoff, bool)
                    or not isinstance(cutoff, (int, float))
                    or not (0 <= cutoff <= 1)
                ):
                    raise EntityRefused(
                        f"A cutoff is a score from 0 to 1, not {cutoff!r}",
                        "entity.alias_list_bad_cutoff",
                        cutoff=str(cutoff),
                    )
            stored = {
                "table_id": int(canonical.id),
                "canonical_column": canonical.column_name,
                "alias_column": alias.column_name,
                "score_column": None if score is None else score.column_name,
                "cutoff": None if cutoff is None else float(cutoff),
            }
        if stored in out:
            raise EntityRefused(
                f"Alias list {stored['alias_column']!r} of {stored['canonical_column']!r} is "
                "given twice",
                "entity.alias_list_repeated",
                entity=name,
            )
        out.append(stored)
    return out


#: The keys of a stored alias list.
_ALIAS_LIST_KEYS = ("table_id", "canonical_column", "alias_column", "score_column", "cutoff")


async def alias_list_places(conn: "Connection", lists: list[dict]) -> dict[int, Any]:
    """The registered tables of ``lists`` by id: domain, name, source and schema, and whether
    withdrawn. A table no longer registered is absent."""
    ids = sorted({int(a["table_id"]) for a in lists})
    if not ids:
        return {}
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.domain_id,
                registered_tables.c.table_name,
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.withdrawn,
            ).where(registered_tables.c.id.in_(ids))
        )
    ).fetchall()
    return {r.id: r for r in rows}


async def normalize_value(conn: "Connection", rules: "Iterable[str]", value: str) -> str | None:
    """``value`` normalized by ``rules`` on the control plane; None when it normalizes to
    nothing. The statement is built as a tree and rendered once in PostgreSQL (REQ-913)."""
    return await conn.fetchval(normalized_select(rules).sql(dialect="postgres"), value)


async def _normalized(conn: "Connection", rules: list[str], value: str) -> str:
    out = await normalize_value(conn, rules, value)
    if out is None:
        raise EntityRefused(
            f"{value!r} normalizes to nothing under the entity's rules", "entity.empty_value"
        )
    return out


def _name_rules(entity: dict) -> list[str]:
    # REQ-2281 (amended 2026-12-01): the requirement's name rules, unless the entity declares
    # its own.
    return list(entity["normalization"].get("name", NAME_RULES))


async def _write_alias(
    conn: "Connection", name: str, rules: list[str], alias: str, values: dict[str, Any]
) -> None:
    """Write ``alias`` of entity ``name`` as written, keyed by its fold under ``rules``.

    REQ-2281 (amended 2026-12-04, AN ALIAS KEEPS ITS OWN TEXT): an alias already written that the
    entity's current rules fold the same is this alias and is replaced, so a change to the fold or
    the rules leaves no row behind under the old fold."""
    folded = await _normalized(conn, rules, alias)
    async with conn.transaction():
        await conn.execute_core(
            delete(entity_aliases).where(
                (entity_aliases.c.entity == name)
                & entity_aliases.c.alias_text.is_not(None)
                & (_fold("alias_text", rules) == folded)
            )
        )
        await conn.upsert(
            entity_aliases,
            {"entity": name, "alias": folded, "alias_text": alias, **values, "created_at": _now()},
            index_elements=["entity", "alias"],
            update_columns=[
                "alias_text",
                "canonical",
                "canonical_text",
                "negative",
                "reason",
                "created_by",
                "created_at",
            ],
        )


def _fold(column: str, rules: list[str] | tuple[str, ...]) -> Any:
    """``column`` of entity_aliases folded by ``rules``, as a SQL expression: the rules' tree
    rendered once in PostgreSQL, the control plane's dialect (REQ-2014, REQ-913)."""
    folded = normalize_expr(exp.column(column), rules)
    return literal_column(folded.sql(dialect="postgres"))


async def add_alias(
    conn: "Connection", name: str, alias: str, *, canonical: str, by: str | None
) -> None:
    """Name ``alias`` matches as name ``canonical`` does. Both are stored as written and folded by
    the entity's name rules each time they are read (REQ-2281, amended 2026-12-04)."""
    entity = await _require(conn, name)
    rules = _name_rules(entity)
    await _write_alias(
        conn,
        name,
        rules,
        alias,
        {
            "canonical": await _normalized(conn, rules, canonical),
            "canonical_text": canonical,
            "negative": False,
            "reason": None,
            "created_by": by,
        },
    )


async def add_negative_alias(
    conn: "Connection", name: str, alias: str, *, reason: str, by: str | None
) -> None:
    """``alias`` never matches entity ``name`` anywhere. Stored as written, folded on read."""
    entity = await _require(conn, name)
    await _write_alias(
        conn,
        name,
        _name_rules(entity),
        alias,
        {
            "canonical": None,
            "canonical_text": None,
            "negative": True,
            "reason": _reason(reason),
            "created_by": by,
        },
    )


async def remove_alias(conn: "Connection", name: str, alias: str) -> bool:
    """Remove the alias of entity ``name`` written ``alias``. A row stored before aliases kept
    their own text is named by its stored text, the name its refusal gives it."""
    result = await conn.execute_core(
        delete(entity_aliases).where(
            (entity_aliases.c.entity == name)
            & (
                (entity_aliases.c.alias_text == alias)
                | (entity_aliases.c.alias_text.is_(None) & (entity_aliases.c.alias == alias))
            )
        )
    )
    return (result.rowcount or 0) > 0


def _without_text_refused(name: str, rows: list[Any]) -> None:
    """REQ-2281 (amended 2026-12-04): a row stored before aliases kept their own text has nothing
    to fold; it is refused by name, never matched by a fold of a fold."""
    stale = sorted(r.alias for r in rows if r.alias_text is None)
    if stale:
        raise AliasesRefused(
            name,
            EntityRefused(
                f"Entity {name!r} has aliases stored before aliases kept their own text: "
                f"{', '.join(repr(a) for a in stale)}; remove them and add them again, or reset "
                "the store",
                "entity.alias_without_text",
                entity=name,
                aliases=", ".join(stale),
            ),
        )


async def aliases(conn: "Connection", name: str) -> list[dict]:
    """Entity ``name``'s aliases and negative aliases as written."""
    rows = (
        await conn.execute_core(
            select(entity_aliases)
            .where(entity_aliases.c.entity == name)
            .order_by(entity_aliases.c.alias_text)
        )
    ).fetchall()
    _without_text_refused(name, rows)
    return [
        {
            **{k: v for k, v in r._mapping.items() if k not in ("alias_text", "canonical_text")},
            "alias": r.alias_text,
            "canonical": r.canonical_text,
        }
        for r in rows
    ]


def folded_aliases(name: str, rows: list[Any]) -> tuple[dict[str, str], frozenset[str]]:
    """Entity ``name``'s aliases (fold -> canonical fold) and negative aliases (folds), from rows
    carrying ``alias_text``, ``negative``, ``alias_fold`` and ``canonical_fold``.

    Two aliases written apart that the current rules fold together are one alias: they agree, or
    the entity is refused, naming both to a role shown them (:class:`AliasesRefused`)."""
    _without_text_refused(name, rows)
    held: dict[str, tuple[str | None, str]] = {}
    for r in rows:
        if r.alias_fold is None or (not r.negative and r.canonical_fold is None):
            raise AliasesRefused(
                name,
                EntityRefused(
                    f"Alias {r.alias_text!r} of entity {name!r} folds to nothing under its name "
                    "rules",
                    "entity.empty_value",
                    entity=name,
                    alias=r.alias_text,
                ),
            )
        meaning = None if r.negative else r.canonical_fold
        if r.alias_fold in held and held[r.alias_fold][0] != meaning:
            raise AliasesRefused(
                name,
                EntityRefused(
                    f"Aliases {held[r.alias_fold][1]!r} and {r.alias_text!r} of entity {name!r} "
                    "fold together under its name rules but mean different things; remove one",
                    "entity.aliases_fold_together",
                    entity=name,
                    alias=r.alias_text,
                    other=held[r.alias_fold][1],
                ),
            )
        held[r.alias_fold] = (meaning, r.alias_text)
    return (
        {fold: meaning for fold, (meaning, _) in held.items() if meaning is not None},
        frozenset(fold for fold, (meaning, _) in held.items() if meaning is None),
    )


async def _aliases_for_build(
    conn: "Connection", name: str, rules: list[str]
) -> tuple[dict[str, str], frozenset[str]]:
    """Entity ``name``'s aliases folded by its current name ``rules`` (REQ-2281, amended
    2026-12-04, AN ALIAS KEEPS ITS OWN TEXT)."""
    rows = (
        await conn.execute_core(
            select(
                entity_aliases.c.alias,
                entity_aliases.c.alias_text,
                entity_aliases.c.negative,
                _fold("alias_text", rules).label("alias_fold"),
                _fold("canonical_text", rules).label("canonical_fold"),
            )
            .where(entity_aliases.c.entity == name)
            .order_by(entity_aliases.c.alias_text)
        )
    ).fetchall()
    return folded_aliases(name, rows)


def _reason(reason: str | None) -> str:
    if reason is None or not reason.strip():
        raise EntityRefused("A reason is required", "entity.reason_required")
    return reason.strip()


async def exclude(
    conn: "Connection",
    name: str,
    hub_key: str,
    *,
    domain_id: str | None = None,
    table_name: str | None = None,
    column_name: str | None = None,
    raw_value: str | None = None,
    reason: str,
    by: str | None,
) -> int:
    """Exclude one link (its domain, table, column and raw value to ``hub_key``) or, with those
    four None, the whole hub entity ``hub_key``. Returns the exclusion's id."""
    await _require(conn, name)
    return await conn.insert_returning(
        entity_exclusions,
        {
            "entity": name,
            "hub_key": hub_key,
            "domain_id": domain_id,
            "table_name": table_name,
            "column_name": column_name,
            "raw_value": raw_value,
            "reason": _reason(reason),
            "excluded_by": by,
            "excluded_at": _now(),
        },
        returning="id",
    )


async def reverse_exclusion(
    conn: "Connection", exclusion_id: int, *, reason: str, by: str | None
) -> bool:
    """Reverse an active exclusion; the row is kept with the reversal recorded."""
    result = await conn.execute_core(
        update(entity_exclusions)
        .where((entity_exclusions.c.id == exclusion_id) & (entity_exclusions.c.reversed.is_(False)))
        .values(reversed=True, reversal_reason=_reason(reason), reversed_by=by, reversed_at=_now())
    )
    return (result.rowcount or 0) > 0


async def exclusions(conn: "Connection", name: str) -> list[dict]:
    """Every exclusion of entity ``name``, reversed ones included, oldest first."""
    rows = (
        await conn.execute_core(
            select(entity_exclusions)
            .where(entity_exclusions.c.entity == name)
            .order_by(entity_exclusions.c.id)
        )
    ).fetchall()
    return [dict(r._mapping) for r in rows]


async def active_exclusions(conn: "Connection", name: str) -> list[dict]:
    return [e for e in await exclusions(conn, name) if not e["reversed"]]


async def set_column_rules(
    conn: "Connection", table_name: str, column_name: str, rules: list[str]
) -> None:
    """The formatting rules column ``table_name.column_name`` adds to its entity's."""
    effective_rules((), rules)  # refuses a meaning rule by name
    await conn.upsert(
        entity_column_rules,
        {
            "table_name": table_name,
            "column_name": column_name,
            "rules": list(validate_rules(rules)),
        },
        index_elements=["table_name", "column_name"],
        update_columns=["rules"],
    )


async def column_rules(conn: "Connection") -> dict[tuple[str, str], list[str]]:
    rows = (await conn.execute_core(select(entity_column_rules))).fetchall()
    return {(r.table_name, r.column_name): list(r.rules or []) for r in rows}


async def canonical_refs(conn: "Connection", canonical: list[dict]) -> tuple[str, ...]:
    """The canonical sources as ``<table>.<column>`` source refs, in precedence."""
    if not canonical:
        return ()
    rows = (
        await conn.execute_core(
            select(registered_tables.c.id, registered_tables.c.table_name).where(
                registered_tables.c.id.in_(sorted({int(c["table_id"]) for c in canonical}))
            )
        )
    ).fetchall()
    names = {r.id: r.table_name for r in rows}
    return tuple(
        f"{names[int(c['table_id'])]}.{c['column_name']}"
        for c in canonical
        if int(c["table_id"]) in names
    )


async def entity_for_build(conn: "Connection", name: str) -> Entity:
    """Entity ``name`` as a build reads it."""
    entity = await _require(conn, name)
    rules = _name_rules(entity)
    folded, negative = await _aliases_for_build(conn, name, rules)
    normalization = entity["normalization"]
    return Entity(
        name=name,
        name_rules=tuple(rules),
        identifier_rules={
            kind: tuple(rules) for kind, rules in (normalization.get("identifier") or {}).items()
        },
        aliases=folded,
        negative_aliases=negative,
        disclosure=entity["disclosure"],
        survivorship=entity["survivorship"],
        fuzzy_threshold=entity["fuzzy_threshold"],
        name_frequency_threshold=entity["name_frequency_threshold"],
        # REQ-2374: NULL is the design's "declares none": the roles' defaults block it.
        blocking_keys=(None if entity["blocking_keys"] is None else tuple(entity["blocking_keys"])),
        block_size_limit=int(entity["block_size_limit"]),
        canonical=await canonical_refs(conn, entity["canonical"]),
        closed=bool(entity["closed"]),
        kind=entity["kind"],
    )
