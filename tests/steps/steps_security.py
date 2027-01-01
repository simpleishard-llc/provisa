# Copyright (c) 2026 Kenneth Stott
# Canary: 943cd618-b0f6-477e-9007-4d306c4ede8a
# Canary: {canary}
#
# This source code is licensed under the Business Source License 1.1

"""BDD steps for REQ-039 — Schema visibility enforcement,
REQ-040 — SQL enforcement layer (RLS injection + column stripping),
REQ-531 — Predicate guard rejecting masked columns from WHERE/HAVING (V005),
REQ-554 — Default row cap (DEFAULT_SAMPLE_SIZE) for roles lacking full_results,
REQ-594 — AuthMiddleware skip-path exemptions bypass the bearer-token gate,
REQ-740 — Masking SELECT expressions only; WHERE/JOIN ON use physical unmasked columns,
REQ-741 — Column masking output uses ANSI SQL dialects independent of source type,
REQ-742 — Type-aware masking validation at config load time,
REQ-743 — Masking constant expressions emit syntactically valid SQL for their type,
REQ-744 — Masking preserves query structure (ORDER BY, LIMIT, GROUP BY unchanged; immutable transformation),
REQ-745 — Role-based masking: different roles see different masks for the same column, and
REQ-746 — Capability enforcement via check_capability and has_capability functions,
REQ-747 — SQL validator bypass for remote same-source relationship pairs."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from pytest_bdd import given, when, then, scenarios

from provisa.security.visibility import visible_tables
from tests.served_columns import is_column_visible, visible_column_names
from provisa.security.rights import (
    Capability,
    InsufficientRightsError,
    check_capability,
    has_capability,
)
from provisa.compiler.rls import build_rls_context
from provisa.compiler.sql_gen import (
    ColumnRef,
    CompilationContext,
    CompiledQuery,
    TableMeta,
)
from tests.sql_text import validate_sql
from provisa.compiler.sampling import (
    apply_sampling_if_needed,
)
from provisa.compiler.stage2 import GovernanceContext, build_governance_context, resolve_row_cap
from tests.sql_text import apply_governance
from provisa.security.masking import (
    MaskingRule,
    MaskType,
    MaskingValidationError,
    UNIVERSAL_REGEX_REPLACE,
    build_mask_expression,
    validate_masking_rule,
)

from provisa.auth.middleware import AuthMiddleware, _SKIP_PATHS
from tests.helpers import (
    ALL_DATA_CAPABILITIES,
    governance_for_role,
    governed_for_role,
    unscoped_role,
)

scenarios("../features/REQ-039.feature")
scenarios("../features/REQ-040.feature")
scenarios("../features/REQ-531.feature")
scenarios("../features/REQ-554.feature")
scenarios("../features/REQ-594.feature")
scenarios("../features/REQ-740.feature")
scenarios("../features/REQ-741.feature")
scenarios("../features/REQ-742.feature")
scenarios("../features/REQ-743.feature")
scenarios("../features/REQ-745.feature")
scenarios("../features/REQ-746.feature")
scenarios("../features/REQ-747.feature")
scenarios("../features/REQ-748.feature")
scenarios("../features/REQ-749.feature")


@pytest.fixture
def shared_data() -> dict:
    return {}


def _build_tables() -> list[dict]:
    """Two tables across two domains with mixed column visibility."""
    return [
        {
            "id": 1,
            "source_id": "pg1",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "orders",
            "columns": [
                {"column_name": "id", "visible_to": ["admin", "analyst"]},
                {"column_name": "amount", "visible_to": ["admin"]},
                {"column_name": "secret", "visible_to": ["admin"]},
            ],
        },
        {
            "id": 2,
            "source_id": "pg1",
            "domain_id": "internal",
            "schema_name": "public",
            "table_name": "payroll",
            "columns": [
                {"column_name": "id", "visible_to": ["admin"]},
                {"column_name": "salary", "visible_to": ["admin"]},
            ],
        },
    ]


@given("a user without rights to a table or column")
def user_without_rights(shared_data: dict) -> None:
    # analyst can only access the 'sales' domain and only a subset of columns.
    shared_data["role"] = {"id": "analyst", "description": "Test role.", "domain_access": ["sales"]}
    shared_data["catalog"] = _build_tables()
    # Sanity: the role genuinely lacks rights to at least one table/column.
    assert not is_column_visible(shared_data["catalog"][0], "amount", "analyst")


@when("the user accesses the SDL or query builder")
def user_accesses_sdl(shared_data: dict) -> None:
    role = shared_data["role"]
    catalog = shared_data["catalog"]
    # Visibility layer is what backs both the SDL projection and query builder.
    exposed = visible_tables(catalog, role)
    shared_data["exposed_tables"] = exposed
    shared_data["exposed_table_names"] = {t["table_name"] for t in exposed}
    shared_data["exposed_columns"] = {
        t["table_name"]: {c["column_name"] for c in t["columns"]} for t in exposed
    }


@then("unauthorized tables and columns do not appear and are rejected at parse time")
def unauthorized_hidden_and_rejected(shared_data: dict) -> None:
    role_id = shared_data["role"]["id"]
    catalog = shared_data["catalog"]
    exposed_names = shared_data["exposed_table_names"]
    exposed_columns = shared_data["exposed_columns"]

    # Unauthorized table (different domain) does not appear in the SDL/query builder.
    assert "payroll" not in exposed_names
    # Authorized table (in-domain, with at least one visible column) appears.
    assert "orders" in exposed_names

    # Unauthorized columns do not appear on the authorized table.
    assert exposed_columns["orders"] == {"id"}
    assert "amount" not in exposed_columns["orders"]
    assert "secret" not in exposed_columns["orders"]

    # Parse-time rejection: visibility predicates used by the compiler return False
    # for unauthorized references, so the compiler refuses them before execution.
    orders = next(t for t in catalog if t["table_name"] == "orders")
    payroll = next(t for t in catalog if t["table_name"] == "payroll")

    assert is_column_visible(orders, "id", role_id) is True
    assert is_column_visible(orders, "amount", role_id) is False
    assert is_column_visible(orders, "secret", role_id) is False
    # Entire unauthorized table exposes no columns to this role.
    assert visible_column_names(payroll, role_id) == set()
    # And references the role cannot see are rejected (would raise/deny at parse time).
    assert is_column_visible(payroll, "salary", role_id) is False


# ---------------------------------------------------------------------------
# REQ-040 — SQL enforcement layer: RLS injection + column stripping
# ---------------------------------------------------------------------------


def _orders_meta() -> TableMeta:
    return TableMeta(
        table_id=1,
        field_name="orders",
        type_name="Orders",
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name="orders",
    )


@given("a query submitted by a user with restricted rights")
def query_with_restricted_rights(shared_data: dict) -> None:
    # The restricted role 'analyst' has an RLS rule scoping the orders table
    # and only authorized columns are visible.
    role_id = "analyst"
    shared_data["role_id"] = role_id

    # Catalog metadata for the table being queried.
    table = {
        "id": 1,
        "source_id": "pg",
        "domain_id": "sales",
        "schema_name": "public",
        "table_name": "orders",
        "columns": [
            {"column_name": "id", "visible_to": ["admin", "analyst"]},
            {"column_name": "region", "visible_to": ["admin", "analyst"]},
            {"column_name": "amount", "visible_to": ["admin"]},  # unauthorized
        ],
    }
    shared_data["table"] = table

    # RLS rules: analyst is restricted to their region.
    shared_data["rls_rules"] = [
        {
            "description": "Test rule.",
            "table_id": 1,
            "role_id": "analyst",
            "filter_expr": "region = 'us'",
        },
        {"description": "Test rule.", "table_id": 1, "role_id": "admin", "filter_expr": "1=1"},
    ]

    # The (naive) compiled query a user might submit, selecting all columns.
    ctx = CompilationContext()
    ctx.tables = {"orders": _orders_meta()}
    ctx.joins = {}
    shared_data["ctx"] = ctx

    shared_data["compiled"] = CompiledQuery(
        sql='SELECT "id", "region", "amount" FROM "public"."orders"',
        params=[],
        root_field="orders",
        columns=[
            ColumnRef(alias=None, column="id", field_name="id", nested_in=None),
            ColumnRef(alias=None, column="region", field_name="region", nested_in=None),
            ColumnRef(alias=None, column="amount", field_name="amount", nested_in=None),
        ],
        sources={"pg"},
    )

    # Confirm the role really is restricted: cannot see 'amount'.
    assert not is_column_visible(table, "amount", role_id)


@when("the executor processes the query")
def executor_processes_query(shared_data: dict) -> None:
    role_id = shared_data["role_id"]
    ctx = shared_data["ctx"]
    compiled = shared_data["compiled"]

    # 1. Build the RLS context for this role and govern the statement (compiler/stage2): the
    # row filter is ANDed in and a column the role is not served is dropped from the projection.
    rls = build_rls_context(shared_data["rls_rules"], role_id)
    assert rls.has_rules(), "restricted role must carry RLS rules"
    gov = build_governance_context(
        role_id, rls, {}, ctx, [shared_data["table"]], unscoped_role(role_id, "full_results")
    )
    # A statement naming the column the role is not served is refused before anything is sent:
    # the column is in no relation the role reads (REQ-039).
    with pytest.raises(PermissionError) as refused:
        apply_governance(compiled.sql, gov)
    shared_data["refusal"] = str(refused.value)
    # A statement reading every column of the table (a star) reads the role's governed relation:
    # the served columns only, the row filter applied.
    shared_data["enforced_sql"] = apply_governance('SELECT * FROM "public"."orders"', gov)

    # 2. Strip unauthorized columns: only visible columns survive enforcement.
    allowed = visible_column_names(shared_data["table"], role_id)
    shared_data["allowed_columns"] = allowed
    shared_data["surviving_columns"] = {c.column for c in compiled.columns if c.column in allowed}


@then("RLS WHERE clauses are injected and unauthorized columns are stripped before execution")
def rls_injected_columns_stripped(shared_data: dict) -> None:
    """The unauthorized column is stripped by construction: governance replaces the table with
    the role's governed relation, which holds only the served columns and the row filter, so the
    column is in no statement the engine runs. Naming it is refused (V003), as REQ-039 (amended
    2026-11-04, a hidden column is refused in every clause) says, rather than dropped from the
    projection; the statement text is asserted on its tree, not as a fixed SQL string, since
    REQ-040 says what is executed, not how the statement is spelled."""
    import sqlglot
    import sqlglot.expressions as exp

    from provisa.compiler.governed_relation import SOURCE_NAME

    enforced_sql = shared_data["enforced_sql"]
    allowed = shared_data["allowed_columns"]
    surviving = shared_data["surviving_columns"]

    assert shared_data["refusal"] == "[V003] Column 'amount' is not visible to this role"

    # RLS predicate is present in the executable SQL; the unauthorized column is stripped.
    tree = sqlglot.parse_one(enforced_sql, read="postgres")
    (relation,) = [s for s in tree.find_all(exp.Subquery) if s.alias == "orders"]
    assert relation.this.named_selects == ["id", "region"], enforced_sql
    where = relation.this.args.get("where")
    # The emitted predicate, not a row rule: the rule names the table; the relation reads it as
    # SOURCE_NAME, a name a rule may not use (REQ-266).
    region = sqlglot.parse_one(f'"{SOURCE_NAME}"."region" = \'us\'', read="postgres")
    assert where is not None and any(n == region for n in where.this.walk()), enforced_sql
    assert all(t.find_ancestor(exp.Subquery) is relation for t in tree.find_all(exp.Table))

    # Unauthorized column is never exposed to the restricted role.
    assert "amount" not in allowed
    assert "amount" not in surviving

    # Authorized columns survive enforcement.
    assert allowed == {"id", "region"}
    assert surviving == {"id", "region"}

    # The stripped column does not leak into the executable SQL projection.
    assert '"amount"' not in enforced_sql


# ---------------------------------------------------------------------------
# REQ-531 — Predicate guard: masked columns rejected from WHERE/HAVING (V005)
# ---------------------------------------------------------------------------


def _users_meta() -> TableMeta:
    return TableMeta(
        table_id=1,
        field_name="users",
        type_name="Users",
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name="users",
    )


@given("a query with a masked column in a WHERE or HAVING clause")
def query_with_masked_predicate(shared_data: dict) -> None:
    # 'email' on the 'users' table is masked for this role.
    mask = MaskingRule(mask_type=MaskType.regex, pattern=r".+@", replace="***@")
    gov_ctx = GovernanceContext(
        rls_rules={},
        masking_rules={(1, "email"): (mask, "varchar")},
        visible_columns={},
        table_map={"users": 1},
        all_columns={1: [("id", "integer"), ("email", "varchar")]},
        limit_ceiling=None,
        sample_size=None,
    )
    shared_data["gov_ctx"] = gov_ctx

    ctx = CompilationContext()
    ctx.tables = {"users": _users_meta()}
    ctx.joins = {}
    shared_data["ctx"] = ctx

    # Domain access '*' so V001 doesn't pre-empt V005 — we want to exercise V005.
    shared_data["role"] = {"id": "analyst", "description": "Test role.", "domain_access": ["*"]}

    # A binary-search style filter on a masked column — the attack V005 blocks.
    shared_data["where_sql"] = "SELECT id FROM users WHERE email = 'victim@example.com'"
    # The equivalent inference attempt routed through HAVING.
    shared_data["having_sql"] = (
        "SELECT id FROM users GROUP BY id HAVING email = 'victim@example.com'"
    )

    # Confirm the predicate column genuinely carries a masking rule.
    assert (1, "email") in gov_ctx.masking_rules


@when("the query is parsed")
def parse_masked_predicate_query(shared_data: dict) -> None:
    ctx = shared_data["ctx"]
    gov_ctx = shared_data["gov_ctx"]
    role = shared_data["role"]

    shared_data["where_violations"] = validate_sql(shared_data["where_sql"], ctx, gov_ctx, role, [])
    shared_data["having_violations"] = validate_sql(
        shared_data["having_sql"], ctx, gov_ctx, role, []
    )


@then("it is rejected at parse time before execution via V005 validation")
def rejected_via_v005(shared_data: dict) -> None:
    where_violations = shared_data["where_violations"]
    having_violations = shared_data["having_violations"]

    where_codes = {v.code for v in where_violations}
    having_codes = {v.code for v in having_violations}

    # The masked column in WHERE is rejected with the predicate-guard code.
    assert "V005" in where_codes, f"expected V005, got {where_codes}"
    # The same protection applies to HAVING.
    assert "V005" in having_codes, f"expected V005, got {having_codes}"

    # The violation identifies the offending masked column.
    where_v005 = next(v for v in where_violations if v.code == "V005")
    having_v005 = next(v for v in having_violations if v.code == "V005")
    assert "email" in where_v005.message
    assert "email" in having_v005.message

    # Rejection means a non-empty violation set is returned before any execution.
    assert len(where_violations) >= 1
    assert len(having_violations) >= 1

    # A query without the masked predicate must NOT trigger V005 — proving the
    # guard is specific to masked columns appearing in WHERE/HAVING.
    clean_violations = validate_sql(
        "SELECT id FROM users",
        shared_data["ctx"],
        shared_data["gov_ctx"],
        shared_data["role"],
        [],
    )
    assert "V005" not in {v.code for v in clean_violations}


# ---------------------------------------------------------------------------
# REQ-554 — Default row cap for roles lacking the full_results capability
# ---------------------------------------------------------------------------


@given("a role without the full_results capability")
def role_without_full_results(shared_data: dict) -> None:
    # An ordinary role carrying no capabilities at all — definitively lacks
    # FULL_RESULTS and must therefore receive the default row cap.
    role = {"id": "viewer", "description": "Test role.", "capabilities": [], "domain_access": ["*"]}
    assert not has_capability(role, Capability.FULL_RESULTS)
    shared_data["role"] = role

    # The Stage 2 row cap mechanism must resolve a concrete cap for this role.
    cap = resolve_row_cap(role)
    assert cap is not None, "unprivileged role must receive a default row cap"
    assert cap > 0
    shared_data["expected_cap"] = cap

    # A FULL_RESULTS role is the negative control: it must receive NO cap.
    privileged = {
        "id": "power",
        "description": "Test role.",
        "capabilities": [Capability.FULL_RESULTS.value],
    }
    assert has_capability(privileged, Capability.FULL_RESULTS)
    assert resolve_row_cap(privileged) is None
    shared_data["privileged_role"] = privileged


@when("a query is executed")
def query_executed_for_cap(shared_data: dict) -> None:
    # An uncapped user query (no LIMIT clause) is what the requirement protects.
    # The statement as the compiler builds it, carrying its tree (REQ-913).
    from tests.sql_text import compiled_query

    compiled = compiled_query(
        'SELECT "id" FROM "public"."orders"',
        root_field="orders",
        columns=[ColumnRef(alias=None, column="id", field_name="id", nested_in=None)],
        sources={"pg"},
    )
    shared_data["original_sql"] = compiled.sql

    # Stage 2 row cap path applied for the unprivileged role.
    governed = apply_sampling_if_needed(compiled, shared_data["role"])
    shared_data["governed_sql"] = governed.sql

    # Same path for the privileged FULL_RESULTS role (negative control).
    privileged_governed = apply_sampling_if_needed(compiled, shared_data["privileged_role"])
    shared_data["privileged_sql"] = privileged_governed.sql


@then("results are capped at DEFAULT_SAMPLE_SIZE rows via the Stage 2 row cap mechanism")
def results_capped_at_default(shared_data: dict) -> None:
    cap = shared_data["expected_cap"]
    governed_sql = shared_data["governed_sql"]
    original_sql = shared_data["original_sql"]

    # The original query carried no LIMIT — proving the cap was injected, not pre-set.
    assert "LIMIT" not in original_sql.upper()

    # The governed SQL now carries a LIMIT equal to the resolved Stage 2 row cap.
    upper = governed_sql.upper()
    assert "LIMIT" in upper, f"expected LIMIT in governed SQL: {governed_sql}"
    assert str(cap) in governed_sql, f"expected cap {cap} in governed SQL: {governed_sql}"

    # The cap matches the configured default row limit.
    from provisa.compiler.sql_gen import _get_default_row_limit

    assert cap == _get_default_row_limit(), (
        f"cap {cap} does not match _get_default_row_limit() {_get_default_row_limit()}"
    )

    # Negative control: the FULL_RESULTS role's query is NOT capped.
    assert "LIMIT" not in shared_data["privileged_sql"].upper()


# ---------------------------------------------------------------------------
# REQ-594 — AuthMiddleware skip-path exemptions bypass the bearer-token gate
# ---------------------------------------------------------------------------


def _make_request(path: str) -> MagicMock:
    """Build a minimal Starlette-like request with the given path and NO identity.

    The absence of `state.identity` is critical: it proves that skip paths do
    not require a JWT — a non-skip path would 401 here.
    """
    request = MagicMock()
    request.url.path = path
    # A real Starlette state object so getattr(state, "identity", None) is None.
    from starlette.datastructures import State

    request.state = State()
    return request


@given("a request to /billing/signup, /billing/webhook, /health, /docs, or /openapi.json")
def request_to_skip_path(shared_data: dict) -> None:
    # The canonical skip-path set must match the requirement exactly.
    # Swagger/OpenAPI relocated under /data/openapi/ so the UI owns /docs.
    # REQ-1355: the set moved onto AuthMiddleware, which also owns the liveness probes and the
    # pre-login public reads. Every entry is an unauthenticated hole, so the assertion stays exact.
    expected = {
        "/billing/signup",
        "/billing/webhook",
        "/health",
        # REQ-1913: the UI server (its own process, no identity) asks for the operator settings
        # it runs on. The answer is its proxy timeout — a number, no data.
        "/internal/ui-server-settings",
        "/live",
        "/ready",
        "/data/openapi/docs",
        "/data/openapi/redoc",
        "/data/openapi/openapi.json",
        "/auth/login",
        # REQ-1472: the break-glass credential exchange produces a token, so it cannot sit behind
        # the bearer gate any more than /auth/login can.
        "/auth/superuser-login",
        # REQ-1264 (REQ-594 amended 2026-11-27): before its first rotation the break-glass account
        # cannot obtain a token, so the password change checks the current password in its body.
        "/auth/superuser-password",
        "/auth/provider-type",
        "/auth/bootstrap-status",
        # REQ-1265: SAML web SSO runs before any token exists. /login sends the browser to the
        # IdP, the IdP posts the signed assertion to /acs, and /metadata is the SP's published
        # descriptor the IdP is configured from.
        "/auth/saml/login",
        "/auth/saml/acs",
        "/auth/saml/metadata",
        "/setup/status",
        # REQ-2006: the limits every demo sandbox runs under, the same on every node of the tier.
        # It reveals only what the hosted-sandbox page states, so no credential gates it.
        "/sandboxes/limits",
        # REQ-2006 (amended 2026-11-30): the sandbox supervisor's own processes call these before
        # any sign-in exists; each route refuses a request without the key the supervisor gave its
        # children (provisa/api/sandbox_process.py), so the key, not a token, protects them.
        "/internal/sandbox-process/open",
        "/internal/sandbox-process/warm",
        "/internal/sandbox-process/template",
        "/internal/sandbox-process/template/prepare",
        "/internal/sandbox-process/housekeep",
        # REQ-1486: an org's branding dresses its sign-in page, which renders before a token
        # exists. Both answer only what the org chose to show every visitor at its address.
        "/orgs/branding",
        "/orgs/branding/logo",
    }
    assert _SKIP_PATHS == expected

    # Build a request for every skip path, each with NO identity attached.
    shared_data["skip_paths"] = sorted(expected)
    shared_data["requests"] = {p: _make_request(p) for p in expected}

    # Confirm none of these requests carry an identity (no JWT context at all).
    for req in shared_data["requests"].values():
        assert getattr(req.state, "identity", None) is None


@when("AuthMiddleware processes the request")
def middleware_processes_skip_request(shared_data: dict) -> None:
    import asyncio

    results: dict[str, object] = {}

    middleware = AuthMiddleware(MagicMock())

    async def _run() -> None:
        for path, request in shared_data["requests"].items():
            # AuthMiddleware is pure ASGI (no dispatch method). _process() returns None
            # for skip paths — meaning __call__ delegates to self.app (call_next equivalent).
            # A non-None return value is an auth-rejection Response (401/403).
            result = await middleware._process(request)
            results[path] = result

    asyncio.run(_run())

    # call_next_invoked: True when _process returned None (skip path passes through)
    shared_data["results"] = results
    shared_data["sentinel_responses"] = {p: (results[p], None) for p in results}
    shared_data["call_next_invoked"] = {p: results[p] is None for p in results}


@then("the bearer-token gate is bypassed and no JWT is required")
def skip_path_bypasses_the_token_gate(shared_data: dict) -> None:
    results = shared_data["results"]
    call_next_invoked = shared_data["call_next_invoked"]

    for path in shared_data["skip_paths"]:
        # _process returns None for skip paths → __call__ delegates to self.app (pass-through).
        # A non-None result would be an auth rejection (401/403 JSONResponse).
        assert call_next_invoked[path] is True, f"{path}: call_next not invoked"
        result = results[path]
        assert result is None, f"{path}: response was not passthrough (got {result!r})"

        # No identity or role was resolved or attached for the skip path — proving the auth
        # gate was bypassed entirely rather than passing an anonymous principal through it.
        request = shared_data["requests"][path]
        assert getattr(request.state, "identity", None) is None
        assert getattr(request.state, "role", None) is None
        assert getattr(request.state, "active_org_id", None) is None

        # The bypass result is None (not a JSONResponse rejection).
        from starlette.responses import JSONResponse

        assert not isinstance(result, JSONResponse)


# ---------------------------------------------------------------------------
# REQ-740 — A masked column is its mask wherever the statement references it;
#           a WHERE/HAVING reference to it is refused (V005)
# ---------------------------------------------------------------------------

_CUSTOMERS_TABLE_ID = 10
_ORDERS_TABLE_ID = 11


def _customers_meta_740() -> TableMeta:
    return TableMeta(
        table_id=_CUSTOMERS_TABLE_ID,
        field_name="customers",
        type_name="Customers",
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name="customers",
    )


def _orders_meta_740() -> TableMeta:
    return TableMeta(
        table_id=_ORDERS_TABLE_ID,
        field_name="orders",
        type_name="Orders",
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name="orders",
    )


def _ctx_740() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables = {"orders": _orders_meta_740(), "customers": _customers_meta_740()}
    ctx.joins = {}
    return ctx


# REQ-2142: the universal call, lowered per engine with every match replaced; a value the pattern
# does not match reads as the full mask.
# Written inside the governed relation, so it reads the column under its source name (REQ-266).
_MASK_740 = (
    "PROVISA_REGEX_REPLACE(\"_provisa_source\".\"email\", '^(.{2}).*(@.*)$', '$1***$2', '****')"
)


@given("a column masked for a role and referenced in the select list and in a JOIN ON")
def masked_column_in_select_and_join(shared_data: dict) -> None:
    """'email' on customers is regex-masked for 'analyst'; the statement projects it and joins
    orders to customers on it."""
    role_id = "analyst"
    shared_data["role_id"] = role_id
    shared_data["ctx_740"] = _ctx_740()
    mask_rule = MaskingRule(
        mask_type=MaskType.regex,
        pattern=r"^(.{2}).*(@.*)$",
        replace="$1***$2",
    )
    shared_data["masking_rules_740"] = {
        (_CUSTOMERS_TABLE_ID, role_id): {"email": (mask_rule, "varchar")},
    }
    shared_data["sql_740"] = (
        'SELECT "orders"."id", "customers"."email" FROM "public"."orders" '
        'JOIN "public"."customers" ON "orders"."customer_email" = "customers"."email"'
    )


@when("the role runs the statement")
def role_runs_masked_statement(shared_data: dict) -> None:
    ctx = shared_data["ctx_740"]
    role_id = shared_data["role_id"]
    rules = shared_data["masking_rules_740"]
    shared_data["governed_740"] = governed_for_role(
        shared_data["sql_740"], ctx, role_id, masking_rules=rules
    )
    gov = governance_for_role(ctx, role_id, masking_rules=rules)
    raw_tables = [
        {
            "id": m.table_id,
            "source_id": m.source_id,
            "schema_name": m.schema_name,
            "table_name": m.table_name,
            "columns": [],
        }
        for m in ctx.tables.values()
    ]
    role = unscoped_role(role_id, "full_results")
    shared_data["violations_740"] = {
        clause: validate_sql(sql, ctx, gov, role, raw_tables, bypass_relationship_guard=True)
        for clause, sql in (
            (
                "WHERE",
                'SELECT "id" FROM "public"."customers" WHERE "email" LIKE \'%@example.com\'',
            ),
            (
                "HAVING",
                'SELECT COUNT(*) FROM "public"."customers" GROUP BY "id" '
                "HAVING MAX(\"email\") > 'a'",
            ),
        )
    }


@then("both references read the masked expression, so the join does not match on the real value")
def select_and_join_read_mask(shared_data: dict) -> None:
    """``customers`` is read through the role's governed relation, whose ``email`` is the mask
    of the real column and which exposes no other reading of it, so the select list and the JOIN
    ON both read the mask. Asserted on the tree: REQ-740 says what each reference reads, not
    where the mask is written, and governance by construction (REQ-039) writes it once, in the
    relation that replaces the table reference, rather than at each reference."""
    import sqlglot
    import sqlglot.expressions as exp

    governed = shared_data["governed_740"]
    tree = sqlglot.parse_one(governed, read="postgres")
    (customers,) = [s for s in tree.find_all(exp.Subquery) if s.alias == "customers"]
    mask = sqlglot.parse_one(_MASK_740, read="postgres")
    # The relation's only output is email, and it is the mask of the real column.
    (projection,) = customers.this.expressions
    assert projection.alias == "email" and projection.this == mask, governed
    # The real column is read nowhere but inside the mask.
    for col in customers.this.find_all(exp.Column):
        assert col.find_ancestor(exp.Anonymous) is not None, governed
    # The select list and the JOIN ON read the relation's email (the mask).
    outer = tree.args["joins"][0]
    assert outer.args["on"].expression == exp.column("email", table="customers", quoted=True)
    assert tree.expressions[1] == exp.column("email", table="customers", quoted=True), governed


@then("a WHERE or HAVING reference to the masked column is refused with V005")
def where_having_masked_refused(shared_data: dict) -> None:
    for clause, violations in shared_data["violations_740"].items():
        codes = [v.code for v in violations]
        assert codes == ["V005"], f"{clause}: expected exactly V005, got {violations}"


# ---------------------------------------------------------------------------
# REQ-741 — Masking output uses ANSI SQL dialects independent of source type
# ---------------------------------------------------------------------------


@given("a masked column in queries against different source types")
def masked_column_across_source_types(shared_data: dict) -> None:
    shared_data["regex_rule"] = MaskingRule(
        mask_type=MaskType.regex, pattern=r"^(.).*(@.*)$", replace="$1***$2"
    )
    shared_data["truncate_rule"] = MaskingRule(mask_type=MaskType.truncate, precision="month")
    shared_data["source_column_refs"] = {
        "postgresql": '"pg"."email"',
        "mysql": '"my"."email"',
        "snowflake": '"sf"."email"',
        "bigquery": '"bq"."email"',
    }


@when("build_mask_expression generates the mask")
def build_mask_expression_across_sources(shared_data: dict) -> None:
    regex_rule = shared_data["regex_rule"]
    truncate_rule = shared_data["truncate_rule"]
    shared_data["regex_outputs"] = {
        src: build_mask_expression(regex_rule, ref, "varchar")
        for src, ref in shared_data["source_column_refs"].items()
    }
    shared_data["truncate_outputs"] = {
        src: build_mask_expression(truncate_rule, ref, "timestamp")
        for src, ref in shared_data["source_column_refs"].items()
    }


@then(
    "output is the universal provisa_regex_replace and ANSI DATE_TRUNC regardless of source dialect"
)
def output_is_ansi_regardless_of_dialect(shared_data: dict) -> None:
    """Function names and the truncation unit are compared folded: SQL reads both case-insensitively,
    the transpiler matches the universal call by its folded name and lowers DATE_TRUNC per engine,
    and the mask is now built on the AST (REQ-913), which writes the function name and the unit
    upper-case. REQ-741 asks for one universal call and ANSI DATE_TRUNC, not a spelling of them.
    The pattern and replacement are compared as written."""
    regex_outputs = shared_data["regex_outputs"]
    truncate_outputs = shared_data["truncate_outputs"]
    call = f"{UNIVERSAL_REGEX_REPLACE}("

    for src, out in regex_outputs.items():
        assert out.lower().startswith(call), f"{src}: {out!r}"
    for src, out in truncate_outputs.items():
        assert out.lower().startswith("date_trunc('month'"), f"{src}: {out!r}"

    normalized_regex = {
        call + out[len(call) :].replace(shared_data["source_column_refs"][src], "<col>")
        for src, out in regex_outputs.items()
    }
    normalized_truncate = {
        out.replace(shared_data["source_column_refs"][src], "<col>").lower()
        for src, out in truncate_outputs.items()
    }
    # REQ-2142: the transpiler lowers the call per engine, every match replaced (REQ-263).
    assert normalized_regex == {f"{call}<col>, '^(.).*(@.*)$', '$1***$2', '****')"}
    assert normalized_truncate == {"date_trunc('month', <col>)"}


# ---------------------------------------------------------------------------
# REQ-742 — Type-aware masking validation at config load time
# ---------------------------------------------------------------------------


@given("a masking rule configured with an incompatible type")
def masking_rule_incompatible_type(shared_data: dict) -> None:
    shared_data["invalid_cases"] = [
        (MaskingRule(mask_type=MaskType.regex, pattern=".", replace="x"), "age", "integer"),
        (MaskingRule(mask_type=MaskType.truncate, precision="month"), "name", "varchar"),
    ]
    shared_data["valid_cases"] = [
        (
            MaskingRule(mask_type=MaskType.regex, pattern=".+@", replace="***@"),
            "email",
            "varchar",
        ),
        # REQ-742 (amended 2026-11-20): a NULL constant mask is allowed on a NOT NULL column.
        (MaskingRule(mask_type=MaskType.constant, value=None), "id", "integer"),
    ]


@when("config is loaded")
def masking_config_loaded(shared_data: dict) -> None:
    errors: list[Exception | None] = []
    for rule, col, dtype in shared_data["invalid_cases"]:
        try:
            validate_masking_rule(rule, col, dtype)
            errors.append(None)
        except MaskingValidationError as exc:
            errors.append(exc)
    shared_data["validation_errors"] = errors

    for rule, col, dtype in shared_data["valid_cases"]:
        validate_masking_rule(rule, col, dtype)
    shared_data["valid_accepted"] = True


@then("validation rejects the rule (e.g., regex on integer, truncate on varchar, NULL on NOT NULL)")
def validation_rejects_incompatible(shared_data: dict) -> None:
    errors = shared_data["validation_errors"]
    assert all(isinstance(e, MaskingValidationError) for e in errors), errors
    assert len(errors) == 2
    assert "integer" in str(errors[0])
    assert "varchar" in str(errors[1])
    assert shared_data["valid_accepted"] is True


# ---------------------------------------------------------------------------
# REQ-743 — Masking constant expressions emit syntactically valid SQL literals
# ---------------------------------------------------------------------------


@given("various constant mask values (null, boolean, numeric, string with apostrophe)")
def various_constant_mask_values(shared_data: dict) -> None:
    shared_data["constant_cases"] = [
        # A NULL mask is NULL of its column's declared type (#431, d0be12bd27): the unquoted
        # keyword, cast so a filter or join on the masked column compares as the column's type.
        (MaskingRule(mask_type=MaskType.constant, value=None), "varchar", "CAST(NULL AS VARCHAR)"),
        (MaskingRule(mask_type=MaskType.constant, value="O'Brien"), "varchar", "'O''Brien'"),
        (MaskingRule(mask_type=MaskType.constant, value="REDACTED"), "varchar", "'REDACTED'"),
        (MaskingRule(mask_type=MaskType.constant, value=42), "varchar", "'42'"),
        # REQ-2131 (amended 2026-11-20): a masked value keeps its column's type, so a constant on
        # a non-text column (numeric, boolean, MAX/MIN on an integer) reads as NULL.
        (MaskingRule(mask_type=MaskType.constant, value=42), "integer", "CAST(NULL AS INT)"),
        (
            MaskingRule(mask_type=MaskType.constant, value=3.14),
            "double",
            "CAST(NULL AS DOUBLE PRECISION)",
        ),
        (
            MaskingRule(mask_type=MaskType.constant, value="MAX"),
            "smallint",
            "CAST(NULL AS SMALLINT)",
        ),
        (MaskingRule(mask_type=MaskType.constant, value="MIN"), "integer", "CAST(NULL AS INT)"),
    ]


@when("build_mask_expression generates the SQL literal")
def build_constant_literals(shared_data: dict) -> None:
    shared_data["constant_outputs"] = [
        (build_mask_expression(rule, '"t"."c"', dtype), expected)
        for rule, dtype, expected in shared_data["constant_cases"]
    ]


@then(
    "output is syntactically valid (NULL keyword, TRUE/FALSE, numeric unquoted, strings single-quoted with escaped apostrophes)"
)
def constant_output_valid(shared_data: dict) -> None:
    for actual, expected in shared_data["constant_outputs"]:
        assert actual == expected, f"expected {expected!r}, got {actual!r}"

    outputs = {a for a, _ in shared_data["constant_outputs"]}
    assert "CAST(NULL AS VARCHAR)" in outputs and not any("'NULL'" in a for a in outputs)
    assert "'O''Brien'" in outputs and "'42'" in outputs
    assert not outputs & {"42", "3.14", "32767", "-2147483648"}


# ---------------------------------------------------------------------------
# REQ-745 — Role-based masking: different roles see different masks
# ---------------------------------------------------------------------------

_R745_TABLE_ID = 20


def _r745_ctx() -> CompilationContext:
    meta = TableMeta(
        table_id=_R745_TABLE_ID,
        field_name="users",
        type_name="Users",
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name="users",
    )
    ctx = CompilationContext()
    ctx.tables = {"users": meta}
    ctx.joins = {}
    return ctx


def _r745_compiled() -> CompiledQuery:
    return CompiledQuery(
        sql='SELECT "salary" FROM "public"."users"',
        params=[],
        root_field="users",
        columns=[ColumnRef(alias=None, column="salary", field_name="salary", nested_in=None)],
        sources={"pg"},
    )


@given("the same column with different masking rules per role")
def same_column_different_role_masks(shared_data: dict) -> None:
    shared_data["ctx_745"] = _r745_ctx()
    shared_data["compiled_745"] = _r745_compiled()

    regex_rule = MaskingRule(mask_type=MaskType.regex, pattern="^.*$", replace="hidden")
    # REQ-2131 (amended 2026-11-20): only NULL is a constant mask on a non-text column.
    constant_rule = MaskingRule(mask_type=MaskType.constant, value=None)

    shared_data["masking_rules_745"] = {
        (_R745_TABLE_ID, "analyst"): {"salary": (regex_rule, "varchar")},
        (_R745_TABLE_ID, "masked_viewer"): {"salary": (constant_rule, "integer")},
    }


@when("each role runs the same query")
def each_role_runs_query(shared_data: dict) -> None:
    ctx = shared_data["ctx_745"]
    rules = shared_data["masking_rules_745"]
    sql = shared_data["compiled_745"].sql
    for role_id in ("admin", "analyst", "masked_viewer"):
        shared_data[f"sql_{role_id}"] = governed_for_role(sql, ctx, role_id, masking_rules=rules)


@then("admin sees raw values; analyst sees regex mask; masked_viewer sees constant mask")
def role_specific_masks_applied(shared_data: dict) -> None:
    """Each role reads ``users`` through its own governed relation (REQ-039); admin's projects
    the raw column. Asserted on that relation, not as the submitted text: REQ-745 says what each
    role sees, and governance by construction reads every registered table through a governed
    relation, a role with no mask included."""
    import sqlglot
    import sqlglot.expressions as exp

    from provisa.compiler.governed_relation import SOURCE_NAME

    sql_admin = shared_data["sql_admin"]
    sql_analyst = shared_data["sql_analyst"]
    sql_viewer = shared_data["sql_masked_viewer"]

    (admin_users,) = [
        s
        for s in sqlglot.parse_one(sql_admin, read="postgres").find_all(exp.Subquery)
        if s.alias == "users"
    ]
    (salary,) = admin_users.this.expressions
    assert salary.alias == "salary" and salary.this == exp.column(
        "salary", table=SOURCE_NAME, quoted=True
    )
    assert "PROVISA_REGEX_REPLACE" not in sql_admin
    assert '"salary"' in sql_admin

    assert "PROVISA_REGEX_REPLACE" in sql_analyst
    assert 'AS "salary"' in sql_analyst

    assert "PROVISA_REGEX_REPLACE" not in sql_viewer
    # A constant mask on a non-text column reads as NULL of the column's declared type (#431,
    # d0be12bd27): a filter on the masked column compares as an integer and matches no row.
    (viewer_users,) = [
        s
        for s in sqlglot.parse_one(sql_viewer, read="postgres").find_all(exp.Subquery)
        if s.alias == "users"
    ]
    (masked,) = viewer_users.this.expressions
    assert masked.alias == "salary"
    assert isinstance(masked.this, exp.Cast) and isinstance(masked.this.this, exp.Null)
    assert masked.this.to.is_type(exp.DataType.Type.INT)

    assert len({sql_admin, sql_analyst, sql_viewer}) == 3


# ---------------------------------------------------------------------------
# REQ-746 — Capability enforcement via check_capability / has_capability
# ---------------------------------------------------------------------------


@given("a role with a specific capability (e.g., query_development)")
def role_with_specific_capability(shared_data: dict) -> None:
    shared_data["role_qd"] = {
        "id": "developer",
        "description": "Test role.",
        "capabilities": [Capability.QUERY_DEVELOPMENT.value],
    }
    shared_data["role_admin"] = {
        "id": "root",
        "description": "Test role.",
        "capabilities": ALL_DATA_CAPABILITIES,
    }
    assert has_capability(shared_data["role_qd"], Capability.QUERY_DEVELOPMENT)
    assert not has_capability(shared_data["role_qd"], Capability.SOURCE_REGISTRATION)


@when("check_capability is called for that capability")
def call_check_capability(shared_data: dict) -> None:
    role = shared_data["role_qd"]
    check_capability(role, Capability.QUERY_DEVELOPMENT)
    shared_data["granted_ok"] = True

    try:
        check_capability(role, Capability.SOURCE_REGISTRATION)
        shared_data["missing_raised"] = None
    except InsufficientRightsError as exc:
        shared_data["missing_raised"] = exc

    check_capability(shared_data["role_admin"], Capability.MASKING_CONFIG)
    shared_data["admin_ok"] = True


@then("no exception is raised; for missing capability, InsufficientRightsError is raised")
def capability_enforcement_result(shared_data: dict) -> None:
    assert shared_data["granted_ok"] is True
    assert shared_data["admin_ok"] is True

    exc = shared_data["missing_raised"]
    assert isinstance(exc, InsufficientRightsError)
    assert exc.required == Capability.SOURCE_REGISTRATION
    assert exc.role_id == "developer"


# ---------------------------------------------------------------------------
# REQ-747 — SQL validator bypass for remote same-source relationship pairs
# ---------------------------------------------------------------------------


def _remote_meta(table_id: int, table_name: str, schema_name: str, source_id: str) -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=table_name,
        type_name=table_name.capitalize(),
        source_id=source_id,
        catalog_name=source_id,
        schema_name=schema_name,
        table_name=table_name,
        domain_id="shop",
        source_type="graphql_remote",
    )


def _build_cross_source_747(shared_data: dict) -> None:
    local_meta = TableMeta(
        table_id=3,
        field_name="orders",
        type_name="Orders",
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name="orders",
        domain_id="sales",
        source_type="postgresql",
    )
    ctx_cross = CompilationContext()
    ctx_cross.tables = {
        "orders": local_meta,
        "products": _remote_meta(1, "products", "gql_shop", "gql-shop"),
    }
    ctx_cross.joins = {}
    shared_data["ctx_cross_747"] = ctx_cross
    gov_cross = GovernanceContext()
    gov_cross.table_map["public.orders"] = 3
    gov_cross.table_map["gql_shop.products"] = 1
    shared_data["gov_cross_747"] = gov_cross
    shared_data["sql_cross_source_747"] = (
        'SELECT "orders"."id", "p"."sku" '
        'FROM "public"."orders" '
        'LEFT JOIN "gql_shop"."products" AS "p" ON "p"."order_id" = "orders"."id"'
    )


@given("two remote tables from the same source_id with bypass_uncovered_relationships=True")
def two_remote_same_source_tables(shared_data: dict) -> None:
    meta_a = _remote_meta(1, "products", "gql_shop", "gql-shop")
    meta_b = _remote_meta(2, "categories", "gql_shop", "gql-shop")
    ctx = CompilationContext()
    ctx.tables = {"products": meta_a, "categories": meta_b}
    ctx.joins = {}
    shared_data["ctx_747"] = ctx

    gov = GovernanceContext()
    gov.table_map["gql_shop.products"] = 1
    gov.table_map["gql_shop.categories"] = 2
    shared_data["gov_747"] = gov
    shared_data["role_747"] = {
        "id": "admin",
        "description": "Test role.",
        "capabilities": ALL_DATA_CAPABILITIES,
        "domain_access": ["*"],
    }

    shared_data["sql_same_source_747"] = (
        'SELECT "p"."id", "c"."name" '
        'FROM "gql_shop"."products" AS "p" '
        'LEFT JOIN "gql_shop"."categories" AS "c" ON "c"."id" = "p"."category_id"'
    )
    _build_cross_source_747(shared_data)


@when("SQL validator checks the join")
def sql_validator_checks_join(shared_data: dict) -> None:
    shared_data["same_source_violations"] = validate_sql(
        shared_data["sql_same_source_747"],
        shared_data["ctx_747"],
        shared_data["gov_747"],
        shared_data["role_747"],
        [],
        bypass_uncovered_relationships=True,
    )
    shared_data["cross_source_violations"] = validate_sql(
        shared_data["sql_cross_source_747"],
        shared_data["ctx_cross_747"],
        shared_data["gov_cross_747"],
        shared_data["role_747"],
        [],
        bypass_uncovered_relationships=True,
    )
    shared_data["same_source_no_bypass"] = validate_sql(
        shared_data["sql_same_source_747"],
        shared_data["ctx_747"],
        shared_data["gov_747"],
        shared_data["role_747"],
        [],
        bypass_uncovered_relationships=False,
    )


@then("V002 violation is not raised; cross-source joins still require coverage")
def v002_bypassed_for_same_source(shared_data: dict) -> None:
    same_codes = {v.code for v in shared_data["same_source_violations"]}
    cross_codes = {v.code for v in shared_data["cross_source_violations"]}
    no_bypass_codes = {v.code for v in shared_data["same_source_no_bypass"]}

    assert "V002" not in same_codes, shared_data["same_source_violations"]
    assert "V002" in cross_codes
    assert "V002" in no_bypass_codes


# ---------------------------------------------------------------------------
# REQ-748 — Inverse relationship collision: distinct rel_types per direction
# ---------------------------------------------------------------------------


def _r748_nodes():
    from provisa.gql.label_map import NodeMapping

    pets_node = NodeMapping(
        label="Pets",
        type_name="Pets",
        domain_label=None,
        table_label="Pets",
        table_id=1,
        source_id="pg",
        id_column="id",
        pk_columns=[],
        catalog_name="postgresql",
        schema_name="public",
        table_name="pets",
        properties={"id": "id", "breedName": "breed_name"},
    )
    assignments_node = NodeMapping(
        label="Assignments",
        type_name="Assignments",
        domain_label=None,
        table_label="Assignments",
        table_id=2,
        source_id="shelter-pg",
        id_column="breedName",
        pk_columns=[],
        catalog_name="shelter_pg",
        schema_name="shelter",
        table_name="assignments",
        properties={"breedName": "breedName"},
    )
    return pets_node, assignments_node


def _r748_ctx_and_label_map():
    from provisa.gql.label_map import CypherLabelMap, RelationshipMapping

    pets_meta = TableMeta(
        table_id=1,
        field_name="pets",
        type_name="Pets",
        source_id="pg",
        catalog_name="postgresql",
        schema_name="public",
        table_name="pets",
    )
    assignments_meta = TableMeta(
        table_id=2,
        field_name="assignments",
        type_name="Assignments",
        source_id="shelter-pg",
        catalog_name="shelter_pg",
        schema_name="shelter",
        table_name="assignments",
    )
    ctx = CompilationContext()
    ctx.tables = {"pets": pets_meta, "assignments": assignments_meta}
    ctx.joins = {}
    ctx.aggregate_columns = {
        1: [("id", "integer"), ("breed_name", "varchar")],
        2: [("breedName", "varchar"), ("employee_id", "integer")],
    }

    pets_node, assignments_node = _r748_nodes()
    pets_to_assignments = RelationshipMapping(
        rel_type="IS_ASSIGNMENT",
        source_label="Pets",
        target_label="Assignments",
        join_source_column="breed_name",
        join_target_column="breedName",
        field_name="assignment",
        many=False,
    )
    assignments_to_pets = RelationshipMapping(
        rel_type="HAS_PETS",
        source_label="Assignments",
        target_label="Pets",
        join_source_column="breedName",
        join_target_column="breed_name",
        field_name="pets",
        many=True,
    )
    lm = CypherLabelMap(
        nodes={"Pets": pets_node, "Assignments": assignments_node},
        relationships={
            "IS_ASSIGNMENT::Pets→Assignments": pets_to_assignments,
            "HAS_PETS::Assignments→Pets": assignments_to_pets,
        },
        nodes_by_table={"Pets": ["Pets"], "Assignments": ["Assignments"]},
    )
    return ctx, lm


@given("two tables with inverse relationships sharing the same column names")
def two_tables_inverse_relationships(shared_data: dict) -> None:
    ctx, lm = _r748_ctx_and_label_map()
    shared_data["ctx_748"] = ctx
    shared_data["label_map_748"] = lm
    shared_data["sql_forward_748"] = (
        'SELECT "pets"."id", "a"."breedName" '
        'FROM "public"."pets" '
        'LEFT JOIN "shelter"."assignments" AS "a" ON "a"."breedName" = "pets"."breed_name"'
    )
    shared_data["sql_inverse_748"] = (
        'SELECT "a"."breedName", "p"."id" '
        'FROM "shelter"."assignments" AS "a" '
        'LEFT JOIN "public"."pets" AS "p" ON "p"."breed_name" = "a"."breedName"'
    )


@when("semantic_sql_to_cypher converts joins in both directions")
def convert_joins_both_directions(shared_data: dict) -> None:
    from provisa.cypher.sql_to_cypher import semantic_sql_to_cypher

    shared_data["cypher_forward"] = semantic_sql_to_cypher(
        shared_data["sql_forward_748"], shared_data["label_map_748"], shared_data["ctx_748"]
    )
    shared_data["cypher_inverse"] = semantic_sql_to_cypher(
        shared_data["sql_inverse_748"], shared_data["label_map_748"], shared_data["ctx_748"]
    )


@then("forward join emits correct rel_type; inverse join emits distinct rel_type")
def joins_emit_distinct_rel_types(shared_data: dict) -> None:
    forward = shared_data["cypher_forward"]
    inverse = shared_data["cypher_inverse"]

    assert forward is not None
    assert inverse is not None

    assert "IS_ASSIGNMENT" in forward, forward
    assert "HAS_PETS" not in forward, forward

    assert "HAS_PETS" in inverse, inverse
    assert "IS_ASSIGNMENT" not in inverse, inverse


# ---------------------------------------------------------------------------
# REQ-749 — Domain policy tri-state mode (legacy / single-domain / namespaced)
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_domain_policy():
    """Isolate every scenario from domain_policy global state."""
    from provisa.core import domain_policy

    domain_policy.reset()
    yield
    domain_policy.reset()


@given("a config with use_domains mode specified")
def config_with_use_domains_mode(shared_data: dict) -> None:
    shared_data["declared_domain"] = "sales"
    shared_data["default_domain"] = "global"


def _resolve_single_mode(shared_data: dict, declared: str, default: str) -> None:
    from provisa.core import domain_policy

    domain_policy.configure(False, default)
    shared_data["single_coerced"] = domain_policy.resolve_domain_id(None)
    shared_data["single_matching"] = domain_policy.resolve_domain_id(default)
    try:
        domain_policy.resolve_domain_id(declared)
        shared_data["single_foreign_error"] = None
    except ValueError as exc:
        shared_data["single_foreign_error"] = exc
    shared_data["single_system_ids"] = domain_policy.system_domain_ids()


def _resolve_namespaced_mode(shared_data: dict, declared: str, default: str) -> None:
    from provisa.core import domain_policy

    domain_policy.configure(True, default)
    shared_data["namespaced_stored"] = domain_policy.resolve_domain_id(declared)
    try:
        domain_policy.resolve_domain_id(None)
        shared_data["namespaced_missing_error"] = None
    except ValueError as exc:
        shared_data["namespaced_missing_error"] = exc


@when("the config is applied")
def process_config_tri_state(shared_data: dict) -> None:
    from provisa.core import domain_policy

    declared = shared_data["declared_domain"]
    default = shared_data["default_domain"]

    domain_policy.reset()
    shared_data["legacy_stored"] = domain_policy.resolve_domain_id(declared)
    shared_data["legacy_empty"] = domain_policy.resolve_domain_id(None)
    shared_data["legacy_active"] = domain_policy.active()

    _resolve_single_mode(shared_data, declared, default)
    _resolve_namespaced_mode(shared_data, declared, default)


@then(
    "domain_id is stored according to the tri-state mode (legacy/single/namespaced) and reload validates existing domains"
)
def domain_id_stored_per_mode(shared_data: dict) -> None:
    assert shared_data["legacy_stored"] == "sales"
    assert shared_data["legacy_empty"] == ""
    assert shared_data["legacy_active"] is False

    assert shared_data["single_coerced"] == "global"
    assert shared_data["single_matching"] == "global"
    assert isinstance(shared_data["single_foreign_error"], ValueError)
    assert "global" in shared_data["single_system_ids"]
    assert "meta" in shared_data["single_system_ids"]

    assert shared_data["namespaced_stored"] == "sales"
    assert isinstance(shared_data["namespaced_missing_error"], ValueError)
