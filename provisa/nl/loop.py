# Copyright (c) 2026 Kenneth Stott
# Canary: 2993be7f-f2a1-4130-bce7-19634ebffdd4
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Single generation loop: LLM → compile-validate → refine (Phase AV, REQ-356).

Each iteration:
  1. build_prompt → send to LLM
  2. validate via compiler(query) → CompileResult
  3. If valid: return (query, None)
  4. If invalid: pass error to next iteration
  5. After max_iterations: return (None, last_error)
"""

# Requirements: REQ-355, REQ-356

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from provisa.nl.prompt import NlTarget, build_prompt

if TYPE_CHECKING:
    import sqlglot.expressions as exp

    from provisa.gql.label_map import CypherLabelMap
    from graphql import DocumentNode, GraphQLSchema

log = logging.getLogger(__name__)

MAX_ITERATIONS = 5


@dataclass
class CompileResult:
    """Result of compiler validation for a generated query."""

    valid: bool
    error: str | None = None


class LLMClient:  # REQ-464
    """Minimal LLM client interface.

    Concrete implementations wrap Anthropic SDK or any chat-completion API.
    """

    async def complete(self, prompt: str) -> str:
        raise NotImplementedError


async def generation_loop(  # REQ-355, REQ-356
    nl_query: str,
    target: NlTarget,
    schema_sdl: str,
    compiler: Callable[[str], CompileResult | Awaitable[CompileResult]],
    llm: LLMClient,
    max_iterations: int = MAX_ITERATIONS,
    relevant_entities: str = "",
    best_effort: bool = False,
) -> tuple[str | None, str | None]:
    """Run a single generate→validate loop for one target language.

    Args:
        nl_query: User's natural-language question.
        target: "cypher" | "graphql" | "sql".
        schema_sdl: Role-scoped GraphQL SDL string.
        compiler: Callable that validates a query string → CompileResult.
        llm: LLM client used to generate query text.
        max_iterations: Maximum number of generate-validate cycles.
        best_effort: non-strict -- a retry whose error says the language cannot express part of
            the question answers with the closest query it can (build_prompt).

    Returns:
        (valid_query, None) on success, or (None, last_error) on exhaustion.
    """
    prior_error: str | None = None

    for iteration in range(max_iterations):
        prompt = build_prompt(
            nl_query, target, schema_sdl, prior_error, relevant_entities, best_effort=best_effort
        )
        try:
            generated = await llm.complete(prompt)
        except Exception as exc:
            log.warning("LLM call failed on iteration %d for %s: %s", iteration, target, exc)
            prior_error = f"LLM error: {exc}"
            continue

        generated = generated.strip()
        # No target's prompt permits NOT_APPLICABLE (REQ-355/356) — treat a stray one as an
        # ordinary invalid generation and retry with corrective feedback, same as any compile
        # failure, instead of bailing out on the LLM's first non-compliant response.
        if generated == "NOT_APPLICABLE":
            prior_error = (
                "NOT_APPLICABLE is not a valid response — this language can express the "
                "question. Generate the actual query."
            )
            continue
        # Strip leading "cypher" keyword some LLMs emit for Cypher queries
        if target == "cypher" and generated.lower().startswith("cypher "):
            generated = generated[7:].lstrip()
        # A compiler may be async when validation runs the real downstream compile (the strict
        # chain compiles the GraphQL to SQL and parses it), so the loop refines against the same
        # SQL the panel will show rather than against a syntax check the SQL never sees.
        compiled = compiler(generated)
        result = await compiled if inspect.isawaitable(compiled) else compiled

        if result.valid:
            return generated, None

        prior_error = result.error
        log.debug(
            "Iteration %d/%d failed for %s: %s", iteration + 1, max_iterations, target, prior_error
        )

    return None, prior_error


# ---------------------------------------------------------------------------
# Compiler validators (thin wrappers over existing pipeline)
# ---------------------------------------------------------------------------


def make_cypher_compiler(  # REQ-464
    label_map: "CypherLabelMap | None" = None,
) -> Callable[[str], CompileResult]:
    """Return a compiler callable that validates Cypher syntax. With the role's ``label_map``, an
    unbound name that is a bound variable's property is offered as it in the refusal the model is
    given back (REQ-778). A query naming no label or type where it reaches one is refused with how
    to name it (REQ-2376: a generated query has no wildcard)."""
    from provisa.cypher.named_references import wildcard_problem
    from provisa.cypher.parser import CypherParseError, parse_cypher

    def _compile(query: str) -> CompileResult:
        try:
            ast = parse_cypher(query, label_map)
        except CypherParseError as exc:
            return CompileResult(valid=False, error=str(exc))
        problem = wildcard_problem(ast)
        if problem is not None:
            return CompileResult(valid=False, error=problem)
        return CompileResult(valid=True)

    return _compile


#: Where a GraphQL document can begin, for finding the query inside a response that has prose
#: around it: an operation, an anonymous query or a fragment.
_GRAPHQL_STARTS = ("query", "{", "fragment", "mutation", "subscription")


def _query_lines_within(response: str) -> tuple[int, int] | None:
    """The lines ``[start, end)`` of ``response`` that parse as a GraphQL document by themselves,
    when the whole response does not: the first line a document can begin on, to the longest run
    after it that parses. None when no such run exists (the response is a broken query, not a
    query with text around it).

    Used only to name the text around the query in the correction the model is given back
    (REQ-355): the response itself stays the thing judged, so a query with prose around it is
    refused, never extracted."""
    from graphql import parse as gql_parse
    from graphql.error import GraphQLSyntaxError

    lines = response.splitlines()
    for start, line in enumerate(lines):
        if not line.lstrip().startswith(_GRAPHQL_STARTS):
            continue
        for end in range(len(lines), start, -1):
            try:
                gql_parse("\n".join(lines[start:end]))
            except GraphQLSyntaxError:
                continue
            return start, end
    return None


def _excerpt(text: str, limit: int = 160) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


def _prose_correction(response: str, schema: GraphQLSchema) -> CompileResult | None:
    """The correction for a response that is a GraphQL query with text before or after it, naming
    that text and giving the query part's own error with it, so the next attempt fixes both. None
    when the response holds no parseable query (an ordinary syntax error)."""
    found = _query_lines_within(response)
    if found is None:
        return None
    start, end = found
    lines = response.splitlines()
    before = "\n".join(lines[:start]).strip()
    after = "\n".join(lines[end:]).strip()
    parts = ["Return only the GraphQL query: no explanation, reasoning, notes or markdown fences."]
    if before:
        parts.append(
            f"The response had text before the query (lines 1-{start}): {_excerpt(before)!r}."
        )
    if after:
        parts.append(
            f"The response had text after the query (from line {end + 1}): {_excerpt(after)!r}."
        )
    inner = _validate_graphql_document("\n".join(lines[start:end]), schema)
    if not inner.valid:
        parts.append(f"The query itself also failed: {inner.error}")
    return CompileResult(valid=False, error=" ".join(parts))


def _root_list_types(schema: GraphQLSchema) -> dict[str, str]:
    """Each root field that lists a table's rows -> its row type's name. A group-by row (it has a
    ``groupKey``) and the non-list root fields (aggregates, by-key lookups) are not table lists."""
    from graphql import GraphQLList, GraphQLObjectType, get_nullable_type, get_named_type

    roots: dict[str, str] = {}
    query_type = schema.query_type
    if query_type is None:
        return roots
    for name, field in query_type.fields.items():
        if not isinstance(get_nullable_type(field.type), GraphQLList):  # type: ignore[arg-type]
            continue
        row = get_named_type(field.type)
        if isinstance(row, GraphQLObjectType) and "groupKey" not in row.fields:
            roots[name] = row.name
    return roots


def _paths_from(schema: GraphQLSchema, root_type: str, table_types: set[str]) -> dict[str, str]:
    """Shortest relationship path from ``root_type`` to each table type it reaches, as dotted
    field names (breadth first: a relationship field is one whose type is a table's row type)."""
    from graphql import GraphQLObjectType, get_named_type

    paths = {root_type: ""}
    frontier = [root_type]
    while frontier:
        following: list[str] = []
        for type_name in frontier:
            node = schema.get_type(type_name)
            if not isinstance(node, GraphQLObjectType):
                continue
            for field_name, field in node.fields.items():
                target = get_named_type(field.type).name  # type: ignore[union-attr]
                if target in table_types and target not in paths:
                    prefix = paths[type_name]
                    paths[target] = f"{prefix}.{field_name}" if prefix else field_name
                    following.append(target)
        frontier = following
    return paths


def _root_reaching(schema: GraphQLSchema, root_names: list[str]) -> str | None:
    """The sentence naming a root field from which every table the listed root fields read is
    reachable through relationship fields, with the path to each; None when there is none."""
    roots = _root_list_types(schema)
    wanted = {roots[name]: name for name in root_names if name in roots}
    if len(wanted) < 2:
        return None
    table_types = set(roots.values())
    best: tuple[int, str, dict[str, str]] | None = None
    for root_name, root_type in sorted(roots.items()):
        paths = _paths_from(schema, root_type, table_types)
        if not all(t in paths for t in wanted):
            continue
        length = sum(paths[t].count(".") + 1 for t in wanted if paths[t])
        if best is None or length < best[0]:
            best = (length, root_name, paths)
    if best is None:
        return None
    _, root_name, paths = best
    reaches = ", ".join(
        f"{root_name}.{paths[t]} reaches {wanted[t]}"
        if paths[t]
        else f"{root_name} itself lists {wanted[t]}"
        for t in sorted(wanted, key=lambda t: wanted[t])
    )
    return (
        f"Root the query at {root_name}: every table the query lists is reachable from there "
        f"through relationship fields ({reaches})."
    )


def _validate_graphql_document(query: str, schema: GraphQLSchema) -> CompileResult:
    """Parse, schema-validate and single-root-check one GraphQL response."""
    from graphql import parse as gql_parse
    from graphql import validate as gql_validate
    from graphql.error import GraphQLSyntaxError

    try:
        doc = gql_parse(query)
    except GraphQLSyntaxError as exc:
        prose = _prose_correction(query, schema)
        if prose is not None:
            return prose
        return CompileResult(valid=False, error=f"Parse error: {exc}")
    errors = gql_validate(schema, doc)
    if errors:
        return CompileResult(valid=False, error="; ".join(str(e) for e in errors))
    return _check_single_root_field(doc, schema)


def _check_single_root_field(doc: DocumentNode, schema: GraphQLSchema) -> CompileResult:
    """One question is one query: reject a document with more than one root field.

    Everything downstream of the generated GraphQL is single-query shaped — the strict chain
    renders one semantic SQL statement, and the gRPC/JSON:API/OpenAPI branches synthesize one
    request. A document with two root fields compiles to two SQL statements, which the SQL
    branch then shows as one unparseable statement while the protocol branches silently answer
    only the first field. Caught here so the generation loop feeds it back and the model
    rewrites the question as a single field (a join or a group_by), instead of the split
    surfacing as a downstream parse error.
    """
    from graphql import FieldNode, OperationDefinitionNode

    operations = [d for d in doc.definitions if isinstance(d, OperationDefinitionNode)]
    if len(operations) != 1:
        return CompileResult(
            valid=False,
            error=(
                f"The document defines {len(operations)} operations. Return exactly one query "
                "operation answering the whole question."
            ),
        )
    roots = operations[0].selection_set.selections
    if len(roots) != 1:
        field_names = [s.name.value for s in roots if isinstance(s, FieldNode)]
        error = (
            f"The query selects {len(roots)} root fields ({', '.join(field_names)}). Return "
            "exactly one root field: join the tables through a nested relationship field, or use "
            "the type's _group_by/_aggregate field, rather than listing each table separately."
        )
        # A relationship field is followed only in the direction its type declares it, so the
        # root that joins the tables may be one the question never names (REQ-355: the error is
        # the correction signal; naming the root that reaches them is what lets the next attempt
        # converge instead of re-rooting at a table that reaches none of the others).
        reaching = _root_reaching(schema, field_names)
        if reaching is not None:
            error = f"{error} {reaching}"
        return CompileResult(valid=False, error=error)
    return CompileResult(valid=True)


def make_graphql_compiler(schema: GraphQLSchema) -> Callable[[str], CompileResult]:  # REQ-464
    """Return a compiler callable that validates a GraphQL query against schema."""

    def _compile(query: str) -> CompileResult:
        return _validate_graphql_document(query, schema)

    return _compile


def make_sql_compiler() -> Callable[[str], CompileResult]:  # REQ-464
    """Return a compiler callable that validates SQL syntax and GROUP BY semantics via sqlglot."""
    import sqlglot

    def _compile(query: str) -> CompileResult:
        try:
            parsed = sqlglot.parse(query, dialect="postgres")
            if not parsed or parsed[0] is None:
                return CompileResult(valid=False, error="Empty or unparseable SQL")
        except Exception as exc:
            return CompileResult(valid=False, error=str(exc))

        for stmt in parsed:
            if stmt is None:  # an empty statement between semicolons
                return CompileResult(valid=False, error="Empty or unparseable SQL")
            checked = check_sql_tree(stmt)
            if not checked.valid:
                return checked
        return CompileResult(valid=True)

    return _compile


def check_sql_tree(stmt: "exp.Expr") -> CompileResult:  # REQ-464, REQ-913
    """The GROUP BY and DISTINCT-json_agg checks of :func:`make_sql_compiler`, on a statement's
    tree: a statement the compiler built is checked as the tree it is, never re-read from text."""
    from provisa.nl.sql_group_by import check_distinct_json_agg, check_group_by_semantics

    error = check_group_by_semantics(stmt) or check_distinct_json_agg(stmt)
    if error:
        return CompileResult(valid=False, error=error)
    return CompileResult(valid=True)
