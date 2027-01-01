# Copyright (c) 2026 Kenneth Stott
# Canary: 0d6f3b52-7c1e-4a88-9f2b-51c7ae94d063
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The example questions of the Ask your data page (REQ-2427): written by the language model that
answers questions, for the tables, relationships, metrics and Context (REQ-2473) the reader's role
reaches in the chosen domains.

The model is sent what a question itself sends it -- the same schema block, metrics block and
Context block -- and no row data. It names the tables, fields and metrics each question reads, and
a question naming one the role is not served, or tables no registered relationship connects (such a
question has no answer, REQ-603), is dropped. The tables are those it names and, asked, those the
job's own table selection names for it.

The questions are kept in the response cache's store under the loaded model (``cache_tenant``) and
the glossary's version, by role, domains, language and language model: a page view after the first
asks nothing, and a changed model or scope asks again.
"""

# Requirements: REQ-2427, REQ-2473, REQ-2253, REQ-603

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from provisa.api.errors import ApiError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from provisa.llm.client import ProvisaLLMClient

log = logging.getLogger(__name__)

EXAMPLES = 3
#: The most tables described to the model, those with the most relationships first: three short
#: questions need no more, and a schema of thousands would not fit a request.
MAX_TABLES = 40
#: The most ontology terms looked up for the Context block, approved ones first.
MAX_TERM_NAMES = 200
#: The most tokens a reply may take. The questions take a few hundred; the rest is for a model that
#: reasons before it writes on a wire with no switch for it (OpenAI's gpt-5.5 spent 1,024 and
#: wrote nothing).
ANSWER_TOKENS = 8_192
#: Seconds the questions are kept. A changed model is another key, so this only bounds how long
#: those of a model no longer loaded take up room.
KEPT_S = 30 * 24 * 3600

_SYSTEM = (
    "You write example questions for a page where people ask their organization's data questions "
    "in plain words. Reply with JSON only."
)

_INSTRUCTIONS = """\
Write exactly {count} example questions a business reader would ask of the data described below.

- Write them in the language with the locale code "{language}".
- Each is one short question or request, under 12 words, in everyday words: no SQL, no underscores.
- They differ in kind where the data allows: the first a count or metric by a category, the second \
one that follows a relationship between two tables, the third a plain list.
- Use only the tables, fields, relationships and metrics described below. Everything a question \
mentions must be a field, table or metric that is there.
- You have seen no rows. Never name a specific value: no person, place, product, status or amount.
- Prefer what the organization works with over ids, keys and technical fields.

For each question list what answering it reads: "tables" as written after "Table" below, "fields" \
as table.column with that same table name, and "metrics" by name. Use an empty list for none.

Reply with one JSON object:
{{"examples": [{{"question": "...", "tables": ["..."], "fields": ["..."], "metrics": ["..."]}}]}}"""

_NAMES = {"type": "array", "items": {"type": "string"}}
_ANSWER = {
    "type": "object",
    "properties": {
        "examples": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "tables": _NAMES,
                    "fields": _NAMES,
                    "metrics": _NAMES,
                },
                "required": ["question", "tables", "fields", "metrics"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["examples"],
    "additionalProperties": False,
}


class ExamplesNotWritten(ApiError):
    """The language model did not answer, or not with questions. The log holds what it said."""

    def __init__(self) -> None:
        super().__init__(
            502, "nl.examples_not_written", "The language model did not write example questions"
        )


@dataclass(frozen=True)
class _Reach:
    """What the role reaches in the scope: what the model is told, and what its reply is held to.
    ``fields`` holds each table's columns by its SQL name, ``types`` its type name."""

    described: str
    fields: dict[str, frozenset[str]]
    types: dict[str, str]
    metrics: frozenset[str]
    surface: Any
    schema: Any


async def examples_for(
    app_state: Any,
    role: str,
    scope: frozenset[str] | None,
    language: str,
    llm: ProvisaLLMClient,
    admit: Callable[[], Awaitable[None]],
) -> list[str]:
    """The example questions for ``role`` within ``scope`` (REQ-2253; None: no selection), in
    ``language``. None are written when no language model is set up, or the role reaches no table
    or metric there. ``admit`` is called before the model is, and raises to refuse the call."""
    from provisa.cache.parts import kept_store
    from provisa.cache.tenancy import cache_tenant

    if llm.key_problem() is not None:
        return []
    store, tenant = kept_store(app_state), cache_tenant(app_state)
    key = await _key(app_state, role, scope, language, llm)
    held = await store.get(key, tenant_id=tenant)
    if held is not None:
        return json.loads(held.data)
    reach = await _reach(app_state, role, scope)
    if reach is None:
        return []
    await admit()
    questions = await _written(app_state, role, scope, language, llm, reach)
    await store.set(key, json.dumps(questions).encode(), KEPT_S, tenant_id=tenant)
    return questions


async def _key(
    app_state: Any,
    role: str,
    scope: frozenset[str] | None,
    language: str,
    llm: ProvisaLLMClient,
) -> str:
    """What the questions are kept under, beside the loaded model. The glossary has a version of
    its own: a write to a term advances no model stamp."""
    from provisa.core.repositories.glossary_version import glossary_version

    async with app_state.model_db.acquire() as conn:
        glossary = await glossary_version(conn)
    asked = [
        role,
        None if scope is None else sorted(scope),
        language,
        llm.vendor,
        llm.model,
        [str(part) for part in glossary],
    ]
    return f"nl-examples:{hashlib.sha256(json.dumps(asked).encode()).hexdigest()}"


async def _reach(app_state: Any, role: str, scope: frozenset[str] | None) -> _Reach | None:
    from provisa.api.data.endpoint_dev import _build_schema_block, _collect_nl_user_tables
    from provisa.api.flight.catalog import role_sees_metric
    from provisa.api.role_surface import role_surface
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name
    from provisa.nl.context_terms import read_context
    from provisa.nl.prompt import format_context, format_entities
    from provisa.nl.runner import _build_cypher_label_map
    from provisa.nl.schema_matcher import metric_entities
    from provisa.nl.scope import label_map_within, metrics_within, schema_within
    from provisa.security.rights import require_role

    surface = role_surface(app_state, role)
    if surface is None or surface.schema is None:
        return None  # the role is served no schema: there is nothing to ask about
    ctx = surface.context

    def sql_domain(domain_id: str | None) -> str:
        return domain_to_sql_name(domain_id) if domain_id else "default"

    every, user_nodes, _, _ = _collect_nl_user_tables(
        ctx, require_role(app_state.roles, role)["domain_access"], scope
    )
    related: dict[str, int] = {}
    for (source_type, _field), join in ctx.joins.items():
        for end in (source_type, join.target.type_name):
            related[end] = related.get(end, 0) + 1
    tables = sorted(
        (t for t in every if t.type_name in user_nodes),
        key=lambda t: (-related.get(t.type_name, 0), t.type_name),
    )[:MAX_TABLES]
    blocks: list[str] = []
    fields: dict[str, frozenset[str]] = {}
    types: dict[str, str] = {}
    for table in tables:
        block, columns = _build_schema_block([table], {table.type_name}, ctx, sql_domain, [], scope)
        name = f"{sql_domain(table.domain_id)}.{semantic_table_name(table)}".lower()
        blocks.append(block)
        (fields[name],) = (frozenset(held) for held in columns.values())
        types[name] = table.type_name
    # The metrics a question may use: those the role is granted, within the chosen domains.
    visible = [m for m in app_state.metrics.values() if role_sees_metric(app_state, role, m)]
    metrics = metrics_within(visible, ctx, scope, app_state.metrics)
    if not tables and not metrics:
        return None
    context = await read_context(
        app_state,
        role,
        await _term_names(app_state),
        scope,
        ctx,
        label_map_within(_build_cypher_label_map(ctx, role, app_state), scope),
        {m.name for m in metrics},
    )
    parts = [
        "\n".join(blocks),
        format_entities(metric_entities(metrics)),
        format_context(context, "sql", set(types.values())),
    ]
    return _Reach(
        described="\n\n".join(p for p in parts if p),
        fields=fields,
        types=types,
        metrics=frozenset(m.name.lower() for m in metrics),
        surface=surface,
        schema=schema_within(surface.schema, ctx, scope),
    )


async def _term_names(app_state: Any) -> str:
    """What the Context is read for, there being no question yet: the ontology's own words, so the
    terms given are the best of those the role may read here (``read_context`` leaves out the
    others and gives the few it gives any question)."""
    from provisa.reference_library.terms import in_service

    async with app_state.model_db.acquire() as conn:
        terms = await in_service(conn)
    ordered = sorted(terms.values(), key=lambda t: (t.status != "approved", t.id))
    return ", ".join(t.name for t in ordered[:MAX_TERM_NAMES])


async def _written(
    app_state: Any,
    role: str,
    scope: frozenset[str] | None,
    language: str,
    llm: ProvisaLLMClient,
    reach: _Reach,
) -> list[str]:
    """The model's questions that read only what ``reach`` holds, each once."""
    from provisa.discovery.analyzer import read_answer_list

    asked = _INSTRUCTIONS.format(count=EXAMPLES, language=language)
    try:
        answer = await llm.complete_detailed(
            f"{asked}\n\nDATA:\n{reach.described}",
            system=_SYSTEM,
            max_tokens=min(ANSWER_TOKENS, llm.limits().output_tokens),
            json_schema=_ANSWER,
            json_name="example_questions",
        )
    except Exception as exc:  # allow-ble: a vendor's client raises its own types; refused by name
        log.exception("NL examples: the language model %s:%s failed", llm.vendor, llm.model)
        raise ExamplesNotWritten from exc
    items = read_answer_list(answer.text, answer.cut_off).items
    if items is None:
        log.error(
            "NL examples: %s:%s answered no list (cut off: %s): %s",
            llm.vendor,
            llm.model,
            answer.cut_off,
            answer.text,
        )
        raise ExamplesNotWritten
    candidates: list[str] = []
    for item in items:
        why = _unusable(item, reach, role, app_state, scope)
        if why is not None:
            log.info("NL examples: left out %r: %s", item, why)
        elif item["question"].strip() not in candidates:
            candidates.append(item["question"].strip())
    unanswered = await asyncio.gather(
        *(_unanswered(question, reach, role, app_state, scope) for question in candidates)
    )
    questions = []
    for question, why in zip(candidates, unanswered, strict=True):
        if why is not None:
            log.info("NL examples: left out %r: %s", question, why)
        else:
            questions.append(question)
    return questions[:EXAMPLES]


async def _unanswered(
    question: str, reach: _Reach, role: str, app_state: Any, scope: frozenset[str] | None
) -> str | None:
    """Why ``question``, asked, would be Not available for want of a path (REQ-603): the tables
    the job's own table selection names for it (``select_question_tables``), read with the
    Context the job reads it with, connected as the job connects them. None when it would not."""
    from provisa.nl.context_terms import read_context
    from provisa.nl.paths import Unconnected
    from provisa.nl.runner import _build_cypher_label_map, _question_paths, select_question_tables
    from provisa.nl.scope import label_map_within

    ctx = reach.surface.context
    label_map = label_map_within(_build_cypher_label_map(ctx, role, app_state), scope)
    try:
        context = await read_context(
            app_state, role, question, scope, ctx, label_map, reach.metrics
        )
        selected = await select_question_tables(
            app_state, role, question, scope, ctx, label_map, context
        )
    except Exception as exc:  # allow-ble: a vendor's client raises its own types; refused by name
        log.exception("NL examples: the table selection for %r failed", question)
        raise ExamplesNotWritten from exc
    paths = _question_paths(reach.surface, role, app_state, scope, reach.schema, selected)
    return paths.reason if isinstance(paths, Unconnected) else None


def _unusable(
    item: Any, reach: _Reach, role: str, app_state: Any, scope: frozenset[str] | None
) -> str | None:
    """Why an example of the model's reply is not shown, or None for one that is."""
    from provisa.nl.paths import Unconnected
    from provisa.nl.runner import _question_paths

    # A wire that cannot be held to a JSON schema may answer another shape.
    if not isinstance(item, dict) or not isinstance(item.get("question"), str):
        return "it is no question"
    named: dict[str, list[str]] = {}
    for part in ("tables", "fields", "metrics"):
        names = item.get(part)
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            return f"it does not list its {part}"
        named[part] = [n.lower() for n in names]
    if not item["question"].strip():
        return "it is empty"
    if not named["tables"] and not named["metrics"]:
        return "it reads no table and no metric"
    for metric in named["metrics"]:
        if metric not in reach.metrics:
            return f"there is no metric {metric}"
    read = dict.fromkeys(named["tables"])
    for field in named["fields"]:
        table, _, column = field.rpartition(".")
        if column not in reach.fields.get(table, ()):
            return f"there is no field {field}"
        read[table] = None
    for table in read:
        if table not in reach.fields:
            return f"there is no table {table}"
    paths = _question_paths(
        reach.surface, role, app_state, scope, reach.schema, {reach.types[t] for t in read}
    )
    return paths.reason if isinstance(paths, Unconnected) else None
