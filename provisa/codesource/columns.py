# Copyright (c) 2026 Kenneth Stott
# Canary: 20cf0fe8-d299-49b4-bd42-fa5fd36cfa83
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A code source's ``@columns`` function, a batch column transform (REQ-2131).

The batched form of REQ-1924's column transform: a batch of rows in, one result per row out, in
order. Each of the function's parameters is one input column, a list of the batch's values; each
result is an object whose fields are the output columns. It is registered as a command of kind
``code_columns``, one at a time like every command, and applied to a projection's columns
(:mod:`provisa.codesource.columns_fold`).

It is stateless, so a statement's rows are cut into batches of :data:`BATCH` and the batches run
in parallel across the source's workers (``workers`` on the source), streamed as the rows are read
(:func:`provisa.codesource.columns_fold.apply`): adding workers raises throughput. What the function calls of Provisa's services -- its LLM service included (REQ-2105)
-- is metered and capped against the source as any of its calls is. A batch answered with a
different number of results than rows it was given is refused naming the function.
"""

# Requirements: REQ-2131

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.executor.pool import SourceVersions

#: The implementation kind a registered ``@columns`` function's command carries (REQ-885).
COLUMN_TRANSFORM = "code_columns"
#: The schema a code source's ``@columns`` functions are offered and registered under.
SCHEMA = "code"
#: Rows a call carries: the table row batch a code source's rows already travel in.
BATCH = 1000


class ColumnTransformRefused(ValueError):
    """A ``@columns`` function that cannot be registered or applied, said naming the function."""

    code = "query.column_transform_refused"

    def __init__(self, function: str, reason: str) -> None:
        super().__init__(f"column transform {function!r}: {reason}")
        self.params = {"function": function, "reason": reason}


def _fields(manifest: Any, export: Any) -> tuple:
    from provisa.codesource.manifest import Anonymous, Named

    shape = export.returns
    if isinstance(shape, Named):
        return manifest.types[shape.name].fields
    assert isinstance(shape, Anonymous)  # the manifest admits no other @columns result
    return shape.fields


def contract(manifest: Any, export: Any) -> tuple[list[dict], list[dict]]:
    """``export``'s input columns as a command's arguments, and its output columns as its output
    contract, each ``{name, type}`` in the IR's types."""
    from provisa.codesource.discovery import data_type

    arguments = [{"name": p.name, "type": data_type(p.shape.element)} for p in export.parameters]
    outputs = [{"name": f.name, "type": data_type(f.shape)} for f in _fields(manifest, export)]
    return arguments, outputs


def _columns_export(manifest: Any, function: str) -> Any:
    return next((e for e in manifest.exports if e.name == function and e.kind == "columns"), None)


async def _prepared(
    state: Any,  # the app state
    source_id: str,
    versions: SourceVersions | None,
) -> Any:
    """The source as its row holds it now, of the version the work is compiled under (REQ-1914);
    None for an admin asking what it offers."""
    from provisa.codesource.source import context_for, prepare
    from provisa.federation.registry_view import registered_source

    source = await registered_source(state, source_id, versions)
    if source is None:
        raise ColumnTransformRefused(source_id, f"source {source_id!r} is not registered")
    return await prepare(source.id, source.type.value, source.mapping, await context_for(state))


async def offered(state: Any, source_id: str) -> list[tuple[str, str]]:
    """The source's ``@columns`` functions, each ``(name, what it takes and gives)``."""
    prepared = await _prepared(state, source_id, None)
    out = []
    for export in prepared.manifest.exports:
        if export.kind != "columns":
            continue
        arguments, outputs = contract(prepared.manifest, export)
        said = (
            f"{', '.join(a['name'] for a in arguments)} -> {', '.join(o['name'] for o in outputs)}"
        )
        out.append((export.name, " — ".join(p for p in (said, export.description) if p)))
    return out


async def registration(state: Any, source_id: str, function: str) -> tuple[list[dict], list[dict]]:
    """The arguments and output columns a command registering ``function`` carries: what the
    function declares, not what a form sent. A function that is not one of the source's
    ``@columns`` functions is refused naming it."""
    prepared = await _prepared(state, source_id, None)
    export = _columns_export(prepared.manifest, function)
    if export is None:
        raise ColumnTransformRefused(
            function, f"source {source_id!r} has no @columns function {function!r}"
        )
    return contract(prepared.manifest, export)


@dataclass(frozen=True)
class Runner:
    """A registered column transform ready to run batches: its function, the row schema its
    results are read by, its parameters' names, and the source's workers."""

    function: str
    schema: str
    names: tuple[str, ...]
    prepared: Any

    @property
    def workers(self) -> int:
        return self.prepared.workers

    def run(self, slot: int, batch: Sequence[list]) -> list[dict]:
        """One batch (its input columns) on worker ``slot``: one result per row, in order. A batch
        answered with a different number of results than rows is refused naming the function."""
        answered = self.prepared.worker(slot).columns(
            self.function, batch, list(self.names), schema=self.schema
        )
        given = len(batch[0])
        if len(answered) != given:
            raise ColumnTransformRefused(
                self.function, f"it returned {len(answered)} results for a batch of {given} rows"
            )
        return answered


async def runner(state: Any, command: dict) -> Runner:
    """The registered column transform ``command`` (a ``state.column_transforms`` entry), prepared
    on its source to run batches."""
    from provisa.api.org_runtime import sources_of
    from provisa.codesource.arrow_rows import row_schema, schema_text

    function = command["function_name"]
    prepared = await _prepared(state, command["source_id"], sources_of(state))
    export = _columns_export(prepared.manifest, function)
    if export is None:
        raise ColumnTransformRefused(
            function,
            f"source {command['source_id']!r} no longer has a @columns function of that name",
        )
    schema = schema_text(row_schema(prepared.manifest, export))
    return Runner(function, schema, tuple(p.name for p in export.parameters), prepared)
