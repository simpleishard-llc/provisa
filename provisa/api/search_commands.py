# Copyright (c) 2026 Kenneth Stott
# Canary: 1c2f72c4-f0b2-4b39-8560-873437b6780a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The search reads as system commands (REQ-1008, amended 2026-12-02).

``provisa.search_catalog(query, k)``, ``provisa.search_terms(query, limit)``,
``provisa.search_reference_library(question, k)`` and
``provisa.generate_explore_queries(question, domains)`` are built-ins (core/system_commands.yaml),
called on every protocol through the one command invocation (``invoke_tracked_function``), which
admits the caller first. Each reads as the caller. The MCP and Polly tools of the same names only
call them (api/mcp/tool_commands.py) and read the rows back into the tool's answer with the
``*_from_rows`` readers here. A value that is itself a list or a mapping is one JSON text column,
as SQL clients read it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from provisa.api.engine_error_names import client_value
from provisa.api.errors import ApiError
from provisa.api.json_response import dumps, loads

if TYPE_CHECKING:
    from provisa.nl.job import BranchResult, NlTarget


def _require_text(argument: str, value: str) -> str:
    """``value`` stripped; a blank one is the caller's error, answered by name on every surface."""
    if not value or not value.strip():
        raise ApiError(
            400, "commands.argument_required", f"{argument} is required", argument=argument
        )
    return value.strip()


def _require_positive(argument: str, value: int) -> int:
    """``value`` when it is 1 or more; anything less is the caller's error."""
    if value <= 0:
        raise ApiError(
            400,
            "commands.positive_integer_required",
            f"{argument} must be a positive integer",
            argument=argument,
        )
    return value


# -- search_catalog ---------------------------------------------------------------------------


async def search_catalog(state: Any, role: str, nl_text: str, k: int = 5) -> list[dict]:
    """Semantic bottom-up catalog search, resolved up to authoritative table branches.

    Embeds ``nl_text``, finds the nearest chunks (schema/table/column), keeps only hits
    in domains ``role`` may access, then resolves each up to its parent table via
    describe_table — returning the full column list + FKs + a schema breadcrumb, plus
    which leaf matched. Deduplicated by table, best (closest) match wins.
    """
    from provisa.api import catalog_commands
    from provisa.api.mcp import tools

    tools.require_role(role, state)
    _require_text("query", nl_text)
    _require_positive("k", k)

    from provisa.compiler.naming import domain_to_sql_name

    index = await tools._get_index(state)
    # Over-fetch so role/domain filtering + table dedup still yields k branches.
    hits = await index.search(nl_text.strip(), max(k * 6, k))

    # Hits carry semantic schema names (the index is built over the semantic catalog), so
    # normalize the role's allowed domains to the same semantic form before comparing.
    allowed = {d if d == "*" else domain_to_sql_name(d) for d in tools._role_domains(state, role)}
    # REQ-2376: a search is a wildcard -- it reaches only the domain filter's selection.
    in_selection = catalog_commands.wildcard_schemas(state, role)
    results: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for h in hits:
        if h.table is None:  # schema-tier hit has no table branch to resolve to
            continue
        if "*" not in allowed and h.schema not in allowed:
            continue
        key = (h.schema, h.table)
        if key in seen:
            continue
        seen.add(key)
        try:
            branch = await catalog_commands.describe_table(state, role, h.schema, h.table)
        except PermissionError:
            continue  # not visible to this role — skip, don't fail the search
        except ApiError as missing:
            if missing.code != "schema.table_not_found":
                raise
            continue  # the index names a table this role is not served — skip it
        if not in_selection(h.schema):  # read only once found in the role's context
            continue
        # The index covers every column; a hit on a column this role is not served would name
        # it in ``matched_on``.
        if h.column is not None and h.column not in {c["name"] for c in branch["columns"]}:
            continue
        results.append(
            {
                "schema": h.schema,
                "table": h.table,
                "breadcrumb": f"{h.schema} > {h.table}",
                "matched_on": {"level": h.level, "column": h.column},
                "score": round(1.0 - float(h.distance), 4),  # cosine similarity
                "branch": branch,
            }
        )
        if len(results) >= k:
            break
    return results


async def search_catalog_command(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.search_catalog(query, k)``: one row per table found, its branch
    (columns, foreign keys) as JSON."""
    return [
        {
            "schema": r["schema"],
            "table": r["table"],
            "breadcrumb": r["breadcrumb"],
            "matched_level": r["matched_on"]["level"],
            "matched_column": r["matched_on"]["column"],
            "score": r["score"],
            "branch": json.dumps(r["branch"], default=str),
        }
        for r in await search_catalog(state, role, str(args["query"]), k=int(args["k"]))
    ]


def catalog_from_rows(rows: list[dict]) -> list[dict]:
    """``provisa.search_catalog``'s rows back as the MCP tool answers them."""
    return [
        {
            "schema": r["schema"],
            "table": r["table"],
            "breadcrumb": r["breadcrumb"],
            "matched_on": {"level": r["matched_level"], "column": r["matched_column"]},
            "score": r["score"],
            "branch": json.loads(r["branch"]),
        }
        for r in rows
    ]


# -- search_terms -----------------------------------------------------------------------------

#: The columns of a term hit that hold a list, each one JSON text in a row.
_TERM_LISTS = (
    "commands",
    "refs",
    "bindings",
    "experts",
    "domains",
    "paths",
    "links_not_grounding",
)


async def search_terms(state: Any, role: str, query: str, *, limit: int = 25) -> list[dict]:
    """Business-ontology term lookup (REQ-1387): the vocabulary an agent may see.

    Matches term names and definitions among approved terms, whether or not any data is tied to
    them, and defined drafts on a path to data holding an approved term; each hit carries its status,
    grounding, physical refs, experts and its paths down to data, an undefined term on them an
    anonymous hop, and its links that conduct no grounding (REQ-2385) with the other term's
    grounding. ``commands`` are those that carry it out and that the role may call (REQ-2178), by
    the names ``list_commands`` gives them. An approved term no data is tied to has grounding ``not_grounded`` and no refs, bindings
    or paths.
    """
    from provisa.api.catalog_commands import list_commands
    from provisa.api.mcp.tools import require_role

    role = require_role(role, state)
    _require_text("query", query)
    _require_positive("limit", limit)
    from provisa.core.env_authority import domains_within
    from provisa.core.repositories import glossary as glossary_repo
    from provisa.security.rights import domain_access_for_claims
    from provisa.security.selected_domains import narrowed, wildcard_narrowed

    # REQ-1591: an agent reaches the vocabulary of the domains its ROLE reaches, by the same ANY
    # rule the admin list uses. The role name is the whole identity on this surface, so its
    # domain_access is read directly rather than through a request's claims. ``None`` back from
    # domains_within is an unlimited role — the one place that decides what ``*`` means.
    allowed = domains_within(sorted(domain_access_for_claims([role], state.roles)))
    commands = {
        c["command"]: {"name": c["name"], "mcp": c["mcp"]} for c in list_commands(state, role)
    }
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        return await glossary_repo.search_terms(
            conn,
            query.strip(),
            limit=limit,
            commands=commands,
            # REQ-2253: an AI-assisted call searches only the selected domains' vocabulary.
            # REQ-2376: a search is a wildcard, reaching only the domain filter's selection.
            domains=wildcard_narrowed(narrowed(None if allowed is None else frozenset(allowed))),
        )


async def search_terms_command(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.search_terms(query, limit)``: one row per term, its commands,
    refs, bindings, experts, domains, paths and links_not_grounding as JSON."""
    return terms_to_rows(
        await search_terms(state, role, str(args["query"]), limit=int(args["limit"]))
    )


def terms_to_rows(found: list[dict]) -> list[dict]:
    """Term hits as ``provisa.search_terms``'s rows: each list column JSON text."""
    return [
        {k: json.dumps(v, default=str) if k in _TERM_LISTS else v for k, v in t.items()}
        for t in found
    ]


def terms_from_rows(rows: list[dict]) -> list[dict]:
    """``provisa.search_terms``'s rows back as the MCP tool answers them."""
    return [{k: json.loads(v) if k in _TERM_LISTS else v for k, v in r.items()} for r in rows]


# -- search_reference_library -----------------------------------------------------------------


async def search_reference_library(state: Any, role: str, question: str, k: int = 5) -> list[dict]:
    """The reference library's passages that best answer ``question`` (REQ-2185), from the kept
    documents ``role`` may read: those whose domains it reads, and every ``*`` document, with
    their neighbours (retrieve.retrieve_with_neighbours). Each carries what citing it takes -- the
    document, its section or page, its full heading path, the quoted text -- and how it was
    reached."""
    from provisa.api.mcp.tools import require_role
    from provisa.reference_library.retrieve import search_for_role

    role = require_role(role, state)
    _require_text("question", question)
    _require_positive("k", k)
    return await search_for_role(state, role, question, k=k)


async def search_reference_library_command(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.search_reference_library(question, k)``: one row per passage."""
    return await search_reference_library(state, role, str(args["question"]), k=int(args["k"]))


# -- generate_explore_queries -----------------------------------------------------------------

#: The surface whose answer is notebook cells, not one query.
NOTEBOOK = "notebook"


async def generate_explore_queries(  # REQ-1852
    state: Any, role: str, question: str, domains: list[str] | None = None
) -> dict:
    """Generate ready-to-run queries for EVERY Explore query surface from one natural-language
    question, using the SAME pipeline Ask your data runs (REQ-355..359) — an LLM call of
    its own that resolves table selection, joins, and aggregation shape, not a guess. Use this
    (never graphql_field_names/cypher_field_names plus hand-built SQL/filters) for anything beyond
    browsing one table's plain columns: aggregation, GROUP BY, a business-term filter, or a
    question spanning more than one table. graphql_field_names/cypher_field_names remain the
    right, cheaper choice only for a flat single-table query with no aggregation.

    Returns {target: {"query": ..., "error": ...}} for sql/graphql/cypher/grpc/jsonapi/openapi,
    and for the three surfaces built on those (REQ-2114): nl (the question itself, for Ask
    your data), python (a Python-tab script reading the SQL through provisa_client)
    and notebook (``"cells"`` in place of ``"query"``: the Notebook tab's cells running the SQL).
    The python and notebook entries carry the sql entry's error when it has one.
    A target with `error` set could not answer this question on that surface — say so plainly to
    the user rather than guessing a query for it. For every OTHER target, its `query` string is
    already the exact, complete value to navigate with: for jsonapi/openapi it IS the full
    deep-link path/method (do not reassemble it from schema/table names — see REQ-1851), for grpc
    it IS the exact rpc call signature, for sql/graphql/cypher it IS the query text. Use it
    verbatim; never rewrite, simplify, or re-derive it yourself.

    ``domains`` (REQ-2253): the domains to work within, intersected with the role's; ``None`` is
    every domain the role reaches."""
    branches = await _generated(state, role, question, domains)
    queries: dict[str, dict] = {
        target: {"query": branch.query, "error": client_value(branch.error)}
        for target, branch in branches.items()
    }
    return {**queries, **science_surfaces(question, queries.get("sql"))}


async def _generated(
    state: Any, role: str, question: str, domains: list[str] | None
) -> "dict[NlTarget, BranchResult]":
    """What the one query generator made of ``question``: each language's query, run, or why it
    has none. An agent's settings that are the generator's own bind it
    (``agents.contract.GENERATOR_SETTINGS``, REQ-2465): what its queries may use, and
    the languages it writes them in."""
    from provisa.agents import mcp_address
    from provisa.api.mcp.tools import require_role

    require_role(role, state)
    from provisa.core.org_secrets import read_org_api_keys
    from provisa.core.org_settings import resolve_org_config
    from provisa.llm.client import ProvisaLLMClient
    from provisa.nl.job import NlJob, make_job_store, new_job_id
    from provisa.nl.runner import run_nl_job

    # Same per-role NL rate limit /query/nl enforces (REQ-370) — this tool drives the identical
    # LLM pipeline, so it must not become an unlimited-cost bypass of that limit.
    limiter = getattr(state, "rate_limiter", None)
    nl_limit = state.config.nl.rate_limit if getattr(state, "config", None) else None
    if limiter and nl_limit and role:
        allowed, retry_after = await limiter.allow(f"rl:nl:{role}", nl_limit, 60.0)
        if not allowed:
            # REQ-370: the caller's own limit, answered as /query/nl answers it: 429 + Retry-After.
            seconds = max(1, int(retry_after + 0.999))
            raise ApiError(
                429,
                "commands.nl_rate_limited",
                f"NL query rate limit exceeded: retry in {seconds}s",
                headers={"Retry-After": str(seconds)},
                seconds=seconds,
            )

    job_store = make_job_store()
    job_id = new_job_id()
    from provisa.agents.contract import ANY_JOIN, STRICT
    from provisa.nl.runner import choice_in_force

    served = mcp_address.current()
    settings = {} if served is None else served.settings
    # REQ-603: the agent's choice. Where no agent has one nobody can change it, so the widest the
    # role may use: a refusal would name a choice nobody can make.
    choice = choice_in_force(settings.get(STRICT, ANY_JOIN), role, state)
    await job_store.put(NlJob(job_id=job_id, nl_query=question, role=role, strict=choice))

    cfg = await resolve_org_config(state.model_db)
    api_keys = await read_org_api_keys(state.model_db)
    # ProvisaLLMClient duck-types LLMClient's complete() (same pattern nl_router.py's own
    # untyped `llm` param relies on) rather than subclassing it.
    llm: Any = ProvisaLLMClient("sql_generation", config=cfg, api_keys=api_keys)

    from provisa.nl.scope import selected_scope
    from provisa.security.selected_domains import narrowed
    from provisa.security.rights import require_role as _role_of

    # REQ-2465: at an agent's address, its domains bound the ones asked for.
    scope = narrowed(selected_scope(_role_of(state.roles, role), domains))
    await run_nl_job(
        job_id,
        question,
        role,
        state,
        job_store,
        llm,
        choice=choice,
        deliver=None,
        scope=scope,
        languages=settings.get("languages"),
    )

    job = await job_store.get(job_id)
    if job is None:
        raise ValueError("NL job vanished from its own job store")
    return job.branches


#: The languages whose result is a table of rows, in the order the answer is taken from them.
_ANSWERING: "tuple[NlTarget, ...]" = ("sql", "cypher")


def _page_of(result: Any) -> Any:
    """A query's ``result`` as it is shown: its rows, as many as every tool's answer holds
    (``mcp.max_rows``), or the document its protocol answers with (GraphQL's data, say)."""
    from provisa.api.mcp.tools import _page_size, capped_rows

    if not (isinstance(result, dict) and {"columns", "rows"} <= result.keys()):
        return result
    return capped_rows(result["rows"], _page_size(None), columns=list(result["columns"]))


def _rows_read(page: dict) -> int:
    """How many rows of an answering language's ``page`` the agent's model reads: the page's own,
    or none of a result delivered to the results store (REQ-1194, REQ-1224), whose handle is the
    answer and says where its rows went and how many (``provisa.nl.executor.execute``)."""
    return 0 if "redirect" in page else page["row_count"]


async def answer_with_rows(
    state: Any, role: str, question: str, domains: list[str] | None = None
) -> dict:
    """The question answered by the one query generator, for an agent's chat (REQ-2465): the rows
    of the query it ran, so that nothing is asked or run twice.

    ``answer`` is what the agent is told: the rows and the query they are of, the handle of the
    delivery that sent them to the results store (REQ-1194, REQ-1224), or why there are none.
    ``detail`` is for the page alone: each language's query with its own rows, how the answer was
    reached, how long it took and its route; without an answer, the languages alone."""
    branches = await _generated(state, role, question, domains)
    languages: dict[NlTarget, dict[str, Any]] = {
        target: {
            "query": branch.query,
            "error": client_value(branch.error),
            "result": None if branch.query is None else _page_of(branch.result),
        }
        for target, branch in branches.items()
    }
    by: NlTarget | None = next(
        (t for t in _ANSWERING if t in branches and branches[t].query is not None), None
    )
    if by is None:
        unanswered = {"how": None, "elapsed_ms": None, "route": None}
        return {
            "answer": {"error": client_value(branches["sql"].error)},
            "detail": {"queries": languages, **unanswered},
        }
    how, page = branches[by].how, languages[by]["result"]
    if how is not None:
        # The agent's model reads the rows it answers from, and the account of what it was sent
        # says so.
        how = {**how, "model_input": {**how["model_input"], "rows": _rows_read(page)}}
    return {
        "answer": {"language": by, "query": branches[by].query, **page},
        "detail": {
            "queries": languages,
            "how": how,
            "elapsed_ms": branches[by].elapsed_ms,
            "route": branches[by].route,
        },
    }


def science_surfaces(question: str, sql: dict | None) -> dict[str, dict]:
    """The Natural Language, Python and Notebook surfaces of one question (REQ-2114): the question
    as asked, and the SQL the NL pipeline built for it, read through provisa_client."""
    surfaces: dict[str, dict] = {"nl": {"query": question, "error": None}}
    statement = (sql or {}).get("query")
    error = (sql or {}).get("error") or (None if statement else "no SQL was built for it")
    if error:
        surfaces["python"] = {"query": None, "error": client_value(error)}
        surfaces[NOTEBOOK] = {"cells": None, "error": client_value(error)}
        return surfaces
    surfaces["python"] = {
        "query": (
            "import provisa_client\n"
            "provisa_client.sign_in()\n"
            f"df = provisa_client.query({statement!r})\n"
            "df"
        ),
        "error": None,
    }
    # REQ-2071 (amended 2026-12-01): every notebook kernel is handed provisa_client's cell
    # magics and the signed-in user before its first cell, so the cell carries no setup.
    surfaces[NOTEBOOK] = {"cells": [f"%%sql\n{statement}"], "error": None}
    return surfaces


def domain_list(domains: list[str] | None) -> str:
    """``domains`` as the command's argument writes them: comma-separated, empty for every one."""
    return ",".join(domains or [])


async def generate_explore_queries_command(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.generate_explore_queries(question, domains)``: ``domains`` is
    comma-separated domain ids, empty for every domain the caller reaches. One row per surface:
    target, query, cells (the notebook's, as JSON) and error. ``with_rows``: the answer itself
    instead, one row whose ``answer`` and ``detail`` are JSON (:func:`answer_with_rows`)."""
    from provisa.vector.text_runtime import names_list

    within = names_list(args["domains"])
    if args["with_rows"]:
        found = await answer_with_rows(
            state, role, str(args["question"]), None if within is None else sorted(within)
        )
        return [{part: dumps(held).decode() for part, held in found.items()}]
    found = await generate_explore_queries(
        state, role, str(args["question"]), None if within is None else sorted(within)
    )
    return [
        {
            "target": target,
            "query": entry.get("query"),
            "cells": None if entry.get("cells") is None else json.dumps(entry["cells"]),
            "error": client_value(entry["error"]),
        }
        for target, entry in found.items()
    ]


def answer_from_rows(rows: list[dict]) -> tuple[dict, dict]:
    """The answer and its detail of ``provisa.generate_explore_queries`` called with_rows."""
    return loads(rows[0]["answer"]), loads(rows[0]["detail"])


def explore_from_rows(rows: list[dict]) -> dict:
    """``provisa.generate_explore_queries``'s rows back as the MCP tool answers them."""
    return {
        r["target"]: (
            {
                "cells": None if r["cells"] is None else json.loads(r["cells"]),
                "error": client_value(r["error"]),
            }
            if r["target"] == NOTEBOOK
            else {"query": r["query"], "error": client_value(r["error"])}
        )
        for r in rows
    }
