# Copyright (c) 2026 Kenneth Stott
# Canary: 5b8e2d41-7c93-4a06-9f1e-3d6a0c4b8e72
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Relationship proposals from matching key names and types (REQ-2262, amended 2026-12-10, A SHARED
NAME IS NO EVIDENCE).

Two columns that merely share a name are no evidence of a relationship. The evidence is a column
name that joins a table's name to a common key word (:data:`KEY_WORDS`): the table's name or its
singular, an optional ``_``, then the key word. Such a column is proposed to refer to that table's
single-column primary key, the two in one type group (:func:`provisa.discovery.columns.type_groups`),
when the key is named by that key word (``employee_id`` and ``employeeid`` to ``employees.id``,
``employee_code`` to ``employees.code``) or is itself the table's name and that key word
(``employee_id`` to ``employees.employee_id``). A column whose name holds no table name (``id``,
``code``, ``name``) is never proposed on its name.

A table's own key is also proposed to refer to another table's key when the referring table's name
is that table's name or singular with only a modeling prefix or suffix (:data:`MODELING_PREFIXES`,
:data:`MODELING_SUFFIXES`): ``dim_pet.id`` to ``pets.id``. A name that adds a word of its own
(``pet_visits``) names another kind of thing, so ``pet_visits.id`` never refers to ``pets.id``.

Nothing is read from a source and no model is asked: the proposals come from the registered columns
alone, so they work across sources.
"""

# Requirements: REQ-2262

from __future__ import annotations

from collections.abc import Iterable, Sequence

from provisa.discovery.columns import ColumnFacts, TableFacts
from provisa.discovery.context import singulars
from provisa.discovery.direction import Proposal, from_answer

#: The confidence a name and type match is proposed at: below a declared foreign key's 1.0.
CONFIDENCE = 0.9

#: The common key words a referring column's name ends in (REQ-2262, amended 2026-12-10).
KEY_WORDS = ("id", "key", "code", "no", "num", "number", "uuid", "guid")

#: The modeling affixes a table's name may carry and still name the table it models (REQ-2262,
#: amended 2026-12-10).
MODELING_PREFIXES = ("dim_", "fact_", "stg_", "raw_", "int_", "v_", "vw_")
MODELING_SUFFIXES = ("_dim", "_view", "_v", "_snapshot", "_history", "_current")

_SEPARATORS = ("_", "")


def _names(table: TableFacts) -> set[str]:
    """``table``'s name and alias, lower case."""
    return {table.table_name.lower(), (table.alias or table.table_name).lower()}


def _stems(table: TableFacts) -> set[str]:
    """The names a column may name ``table`` by: its name or alias, or their singulars."""
    return {stem for name in _names(table) for stem in singulars(name)}


def _key_word(table: TableFacts, key: ColumnFacts) -> str | None:
    """The common key word ``table``'s key ``key`` is named by: the key's name when it is one, or
    the key word after the table's own name (``employee_id`` of ``employees``); None when the
    key's name is neither (``name``, ``sku``)."""
    k = key.name.lower()
    if k in KEY_WORDS:
        return k
    for stem in _stems(table):
        for sep in _SEPARATORS:
            for word in KEY_WORDS:
                if k == f"{stem}{sep}{word}":
                    return word
    return None


def _referring_names(table: TableFacts, key: ColumnFacts) -> set[str]:
    """The column names that name ``table``'s key ``key``: the table's name or singular, an
    optional ``_``, and the key's key word. None for a key named by no key word."""
    word = _key_word(table, key)
    if word is None:
        return set()
    return {f"{stem}{sep}{word}" for stem in _stems(table) for sep in _SEPARATORS}


def _models(referring: TableFacts, keyed: TableFacts) -> bool:
    """Whether ``referring``'s name is ``keyed``'s name or singular with only a modeling prefix or
    suffix (``dim_pet`` of ``pets``)."""
    stems = _stems(keyed)
    for name in _names(referring):
        bare = {name[len(p) :] for p in MODELING_PREFIXES if name.startswith(p)}
        bare |= {name[: -len(s)] for s in MODELING_SUFFIXES if name.endswith(s)}
        if bare & stems:
            return True
    return False


def _single_key(table: TableFacts) -> ColumnFacts | None:
    pk = table.primary_key
    return table.column(pk[0]) if len(pk) == 1 else None


def _matches(referring: TableFacts, keyed: TableFacts) -> Iterable[Proposal]:
    key = _single_key(keyed)
    if key is None or referring.table_id == keyed.table_id:
        return
    names = _referring_names(keyed, key)
    own = _single_key(referring)
    modelled = own is not None and _models(referring, keyed)
    for col in referring.columns:
        if not (col.groups & key.groups):
            continue
        if col.name.lower() in names:
            why = f"name and type match the primary key {keyed.shown}.{key.shown}"
        elif modelled and own is not None and col.name == own.name:
            why = f"the key of a model of {keyed.shown} matches its primary key {key.shown}"
        else:
            continue
        yield from_answer(
            "key_names",
            (referring.table_id, col.name),
            (keyed.table_id, key.name),
            "many-to-one",
            CONFIDENCE,
            why,
            f"{referring.table_name}-{col.name}-to-{keyed.table_name}",
        )


def key_name_proposals(
    source: Sequence[TableFacts], target: Sequence[TableFacts] | None, *, either_way: bool
) -> list[Proposal]:
    """Each column of a source table named and typed as the primary key of a target table (the
    target set None: the source set). ``either_way``: a target table's column referring to a
    source table's key too."""
    targets = source if target is None else target
    pairs = [(a, b) for a in source for b in targets]
    if either_way:
        pairs += [(b, a) for a in source for b in targets]
    seen: set[tuple[int, str, int, str]] = set()
    out: list[Proposal] = []
    for referring, keyed in pairs:
        for p in _matches(referring, keyed):
            if p.edge not in seen:
                seen.add(p.edge)
                out.append(p)
    return out
