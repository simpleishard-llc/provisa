# Copyright (c) 2026 Kenneth Stott
# Canary: 4c1e8f37-2b9d-4a60-8e15-7d3a90b6c2f8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The REQ-913 scanner: SQL text manipulation in the query pipeline's Python modules.

REQ-913 (amended 2026-12-02): within the query pipeline SQL is built and changed as SQLGlot
expressions. A text step is allowed only as one of the named steps, and each carries an inline
``# REQ-913: <step> <why>`` comment. This module finds the text steps; the guard test
(``test_req_913_sql_text_guard.py``) compares them with the ratchet list of known sites.

Detection reads each file with :mod:`ast` (never by grepping text), and decides SQL-ness by these
heuristics:

- **SQL-shaped text.** A string literal (or the literal parts of an f-string) is SQL-shaped when it
  holds an upper-case SQL keyword as a word (``SELECT``, ``FROM``, ``WHERE``, ``CAST``, ``CASE``,
  ``AND``, ``NULL`` ...), a ``::type`` cast, or a call opening ``name(`` before an f-string
  placeholder (the form-library shape ``f"date_trunc('day', {x})"``). Lower-case prose
  does not match, so ordinary messages and identifiers do not.
- **SQL-named value.** A variable, attribute or parameter is SQL text when its name contains
  ``sql`` or is one of ``query``, ``stmt``, ``statement``, ``template``, ``tmpl``, ``ddl``,
  ``dml`` (or ends ``_query``/``_stmt``/``_template``). A call to ``.sql(...)`` is rendered SQL.
- **Messages are not SQL.** An f-string, format or concatenation inside a ``raise``, an
  ``assert`` message, a logging call (``log``/``logger``/``logging``... ``.debug/.info/...``),
  ``warnings.warn``, a pgwire CommandComplete tag (``send_command_complete``,
  :data:`_PROTOCOL_MESSAGES`), or a ``__repr__``/``__str__`` is a message, never flagged. So is a docstring
  set by assignment (``f.__doc__ = ...``) and the prose field of a polyfill grid record
  (:data:`MESSAGE_FIELDS`: a ``Refusal``'s message, a ``Feature``'s summary, a ``Limitation``'s
  text), each a sentence a person reads and no engine runs.
- **A data-type spelling is not SQL.** An f-string that is only a data-type name with its
  parameters (``f"decimal({precision},{scale})"``, ``f"timestamp({params[0]})"``,
  ``f"array({data_type})"``) spells a model column's type, not a statement: its name is one of
  :data:`TYPE_NAMES`, it has no other text, and each parameter is an integer literal or an
  expression over names that read as type parameters (``_TYPE_PARAM``). A spelling inside a
  statement's keywords (``CAST(x AS decimal(...))``), over SQL text or a value
  (``array({inner_sql})``, ``array({col})``), or a call to any other function stays flagged.
- **Text in another language is not SQL.** Each scope of :data:`NON_SQL` writes or reads text in
  another query, diagram or message language (SPARQL, Cypher, Mermaid, XPath, a pgwire tag, a JSON
  request body) whose words or names overlap SQL's keywords or SQL-named values;
  its sites are not flagged. Each entry names the language and why the text is not SQL.

Kinds of site:

- ``regex-edit``: ``re.sub``/``re.subn`` or a compiled pattern's ``.sub``/``.subn`` over SQL text
  (SQL-named subject, rendered SQL subject, or an SQL-shaped pattern).
- ``regex-read``: ``re.search/match/fullmatch/findall/finditer/split`` (or a compiled pattern's) over
  SQL text, as above.
- ``str-replace``: ``.replace(old, new)`` (two or three arguments, so not SQLGlot's one-argument
  ``node.replace``) on SQL text, or whose old/new literal is SQL-shaped.
- ``fstring``: an f-string whose literal parts are SQL-shaped.
- ``format``: ``"...".format(...)`` or ``"..." % ...`` on an SQL-shaped literal.
- ``concat``: ``+`` with an SQL-shaped string literal operand, or ``" AND ".join(...)`` with an
  SQL-shaped separator.
- ``reparse``: a SQLGlot parse (``parse_one``, ``parse``, ``maybe_parse``, ``transpile``) of text
  rendered by ``.sql()`` or built here (f-string, format, concatenation).
- ``parse-text``: a SQLGlot parse of a text value. Allowed only as a named step (the client's
  statement or an administrator's rule read once, a template parsed once); otherwise it is a stage
  parsing what another stage wrote. A parse of a plain literal is a template and not flagged.
- ``rendered-read``: a decision read from rendered SQL: a string method on ``.sql()``'s result
  (``x.sql().upper()``, ``.split(...)``...) or ``... in x.sql()``.

Not detected (documented limits): substring tests on SQL variables (``"X" in sql``, the read-only
walk gates REQ-913 allows), SQL built by ``str.join`` with a comma separator, and identifiers quoted
by hand with no keyword in the literal.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

# The named allowed text steps (REQ-913, amended 2026-12-02 in c49d681152; the 2026-11-04 text
# names the client statement and the administrator rule read once).
ALLOWED_STEPS: dict[str, str] = {
    "template": "a polyfill or dialect form authored as SQL text, parsed once into a template "
    "whose holes take argument nodes",
    "writer": "a form SQLGlot cannot parse, written once at final emission by a writer node",
    "walk-test": "a read-only text test that only decides whether to walk the tree",
    "client-utility": "a client utility statement SQLGlot reads only as a command (SET, SHOW, "
    "FETCH, DECLARE, COPY, DO), read as text once",
    "client-statement": "the client's statement, read once where it enters the pipeline",
    "admin-rule": "an administrator's rule, read once where it enters the pipeline",
}

# The pipeline modules REQ-913 governs (the 2026-12-02 audit's areas).
PIPELINE_PACKAGES = (
    "provisa/compiler",
    "provisa/transpiler",
    "provisa/pgwire",
    "provisa/executor",
    "provisa/federation",
    "provisa/mv",
    "provisa/cypher",
    "provisa/gql",
    "provisa/sparql",
    # The connector packages (docs/arch/connector-read-tree.md: text only at a process boundary).
    "provisa/qdrant",
    "provisa/codesource",
    "provisa/codehost",
    "provisa/jdbc_source",
    "provisa/kafka",
    "provisa/api/data/materialization.py",
    # REQ-913 (amended 2026-12-05, 7423922394): the entity builders, the vector search and the
    # reference library build their engine statements as trees too.
    "provisa/entities",
    "provisa/vector",
    "provisa/reference_library",
    # The region ops views the engine defines over a region's stores, and the telemetry scan the
    # native engine's otel.signals.traces view reads: engine statements built as trees.
    "provisa/api/region_ops_views.py",
    "provisa/observability/native_traces.py",
)

# Source-native query text (Cypher for a graph source, SPARQL for an endpoint, a source's own SQL
# dialect sent as written): not the pipeline's SQL (the audit's "not violations").
EXCLUDED_PREFIXES = (
    "provisa/cypher/sql_to_cypher",
    "provisa/sparql/source.py",
    "provisa/sparql/wikidata.py",
    "provisa/executor/native_sql_command.py",
    "provisa/cypher/query_template_filter.py",
    # Not SQL: Cypher and SPARQL text, and a module of Cypher error messages.
    "provisa/cypher/printer.py",
    "provisa/cypher/parser.py",
    "provisa/cypher/params.py",
    "provisa/cypher/expr_parser.py",
    "provisa/sparql/reasoning.py",
    "provisa/gql/mistakes.py",
)


@dataclass(frozen=True)
class NonSql:
    """A scope whose flagged text is in another language than SQL. ``kinds``: only these kinds of
    site (None: every kind), so a SQL site in the same scope is still flagged. ``target``: only a
    site in a statement assigning this name. ``scope`` matches the site's scope and any scope
    nested in it."""

    path: str
    scope: str
    language: str
    why: str
    kinds: frozenset[str] | None = None
    target: str | None = None

    def covers(self, path: str, scope: str, kind: str, assigned: frozenset[str]) -> bool:
        return (
            path == self.path
            and (scope == self.scope or scope.startswith(self.scope + "."))
            and (self.kinds is None or kind in self.kinds)
            and (self.target is None or self.target in assigned)
        )


NON_SQL: tuple[NonSql, ...] = (
    NonSql(
        "provisa/reference_library/extract.py",
        "_read_html",
        "XPath",
        "writes the XPath predicate (self::script or self::style ...) selecting the HTML elements a "
        "document drops before its text is read; no engine reads it",
    ),
    NonSql(
        "provisa/federation/duckdb_pg_xml.py",
        "_with_document_node",
        "XPath",
        "writes the XPath count(path) of a node set for lxml to evaluate over an xml value's "
        "document; no engine reads it",
    ),
    NonSql(
        "provisa/sparql/pushdown.py",
        "pushed_filter",
        "SPARQL",
        "writes one SPARQL FILTER expression (STR(?var), ?var IN (...)) sent to a SPARQL endpoint",
    ),
    NonSql(
        "provisa/sparql/pushdown.py",
        "wrapped",
        "SPARQL",
        "reads the endpoint's SPARQL query template's prologue and writes the narrowed SPARQL query "
        "(SELECT * WHERE { ... } FILTER(...) LIMIT n); a parse of SQL text in its scope "
        "(parse-text) stays flagged",
        kinds=frozenset({"fstring", "regex-read"}),
    ),
    NonSql(
        "provisa/executor/explain.py",
        "build_explain_mermaid",
        "Mermaid",
        "writes a Mermaid flowchart of the plan for the UI to draw; no engine reads it",
    ),
    NonSql(
        "provisa/executor/plan_stats.py",
        "build_plan_mermaid",
        "Mermaid",
        "writes a Mermaid flowchart of the plan for the UI to draw; no engine reads it",
    ),
    NonSql(
        "provisa/cypher/merge_writer.py",
        "written_merge",
        "Cypher",
        "writes the Cypher read (MATCH ... RETURN v.p AS key) of a MERGE's leading MATCHes, run by "
        "the Cypher reader",
    ),
    NonSql(
        "provisa/cypher/merge_writer.py",
        "_merge_part",
        "Cypher",
        "the RETURN items (v.p AS key) of the Cypher read of a MERGE pattern; any SQL text in the "
        "same function stays flagged",
        kinds=frozenset({"fstring"}),
        target="returned",
    ),
    NonSql(
        "provisa/cypher/write_translator.py",
        "_reads_apart",
        "Cypher",
        "writes each unrelated MATCH pattern's own Cypher read (MATCH ... WHERE ...) of a MERGE",
    ),
    NonSql(
        "provisa/cypher/write_translator.py",
        "WriteTranslator.matched_reads",
        "Cypher",
        "writes the RETURN items (v.p, or 1 AS row) of the Cypher read of a relationship CREATE's "
        "leading MATCHes, run by the Cypher reader",
        kinds=frozenset({"fstring"}),
    ),
    NonSql(
        "provisa/codehost/pgfront.py",
        "ArrowResult.status",
        "pgwire",
        "the CommandComplete tag (SELECT n) the sidecar reports for a read's rows; no engine reads it",
    ),
    NonSql(
        "provisa/codesource/service_ops.py",
        "metric",
        "JSON",
        "matches a metric's name from a developer service's JSON request body, which is not SQL",
        kinds=frozenset({"regex-read"}),
    ),
    NonSql(
        "provisa/codesource/service_ops.py",
        "audit",
        "JSON",
        "matches an audit event's name from a developer service's JSON request body, not SQL",
        kinds=frozenset({"regex-read"}),
    ),
)

#: The prose field of each polyfill grid record (``provisa.transpiler.polyfill``): the record's
#: name, and the field's position and keyword. The field is a sentence a person reads (a refused
#: client's message, a feature's documented summary, a limitation's documented text); no engine
#: runs it, so text there is a message, as in a ``raise``.
MESSAGE_FIELDS: dict[str, tuple[int, str]] = {
    "Refusal": (1, "message"),
    "Feature": (2, "summary"),
    "Limitation": (0, "text"),
}
_MESSAGE_MODULE = "provisa.transpiler.polyfill"

_KEYWORDS = (
    "SELECT|FROM|WHERE|JOIN|INSERT|UPDATE|DELETE|MERGE|GROUP BY|ORDER BY|HAVING|LIMIT|OFFSET|UNION|"
    "INTERSECT|EXCEPT|CASE|WHEN|THEN|ELSE|END|CAST|TRY_CAST|COALESCE|NULLIF|AND|OR|NOT|NULL|IS|IN|"
    "EXISTS|DISTINCT|OVER|PARTITION BY|VALUES|SET|WITH|ON|AS|LATERAL|INTERVAL|TRUE|FALSE|ARRAY|ROW|"
    "BETWEEN|LIKE|ILIKE|ASC|DESC|USING|RETURNING|FILTER|WITHIN GROUP|SETTINGS|FORMAT"
)
_SQL_KEYWORD = re.compile(rf"(?<![A-Za-z0-9_])(?:{_KEYWORDS})(?![A-Za-z0-9_])")
_PROSE = re.compile(r"\b[a-z]{2,}\s+[a-z]{2,}\s+[a-z]{2,}\s+[a-z]{2,}\b")
_SQL_CAST = re.compile(r"::\s*[A-Za-z_\"]|/\*")
_CALL_OPEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\(")
_SQL_NAME = re.compile(
    r"sql|^(query|stmt|statement|template|tmpl|ddl|dml|written|rendered|form|body)$"
    r"|_(query|stmt|template|written|form|body)$",
    re.IGNORECASE,
)
_CONSTANT_NAME = re.compile(r"^_?[A-Z][A-Z0-9_]*$")
_LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
_LOG_OWNERS = re.compile(r"^_?(log|logger|logging|LOG|LOGGER|_logger|log_|warnings)$")
#: Calls whose argument is a wire protocol message, not a statement: a pgwire CommandComplete tag
#: (``SELECT n``) names the command a result answers; no engine reads it.
_PROTOCOL_MESSAGES = {"send_command_complete"}
_REGEX_EDIT = {"sub", "subn"}
_REGEX_READ = {"search", "match", "fullmatch", "findall", "finditer", "split"}
_PARSE_FUNCS = {"parse_one", "maybe_parse", "transpile"}
_STR_METHODS = {
    "upper", "lower", "split", "rsplit", "startswith", "endswith", "strip", "lstrip", "rstrip",
    "find", "index", "count", "partition", "rpartition", "casefold", "replace",
}  # fmt: skip
#: Data-type names a model spells with parameters (``decimal(p,s)``, ``array(t)``); see
#: :func:`_type_spelling`.
TYPE_NAMES = frozenset(
    {"decimal", "numeric", "array", "map", "timestamp", "time", "varchar", "char", "varbinary"}
)
_HOLE = "\x00"  # a placeholder's place in a type spelling's text
_TYPE_ARG = rf"(?:{_HOLE}|\d+)"
_TYPE_SPELLING = re.compile(
    rf"\s*(?:{'|'.join(sorted(TYPE_NAMES))})\s*\(\s*{_TYPE_ARG}(?:\s*,\s*{_TYPE_ARG})*\s*\)\s*",
    re.IGNORECASE,
)
#: A name reading as a type parameter: a data type, a precision, scale or length, or the parameter
#: tuple of a parsed type.
_TYPE_PARAM = re.compile(r"(^|_)(type|precision|scale|length|width|params?)$", re.IGNORECASE)
_TYPE_PARAM_FUNCS = {"min", "max", "int", "str"}
_MARKER = re.compile(r"REQ-913:\s*([A-Za-z][A-Za-z-]*)\W+(.*)$")


def sql_shaped(text: str) -> bool:
    """Whether a literal reads as SQL text (see the module docstring)."""
    if _prose(text):
        return False
    return bool(_SQL_KEYWORD.search(text) or _SQL_CAST.search(text))


def _prose(text: str) -> bool:
    """Four lower-case words in a row: a message, not SQL."""
    return bool(_PROSE.search(text))


def _type_param(node: ast.AST) -> bool:
    """Whether a placeholder of a type spelling is a type parameter: an integer, a constant, a
    name reading as a type parameter, an item of one, or ``min``/``max``/``int``/``str`` of those."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, int) and not isinstance(node.value, bool)
    if isinstance(node, ast.Subscript):
        return _type_param(node.value)
    if isinstance(node, ast.Call):
        return (
            isinstance(node.func, ast.Name)
            and node.func.id in _TYPE_PARAM_FUNCS
            and not node.keywords
            and bool(node.args)
            and all(_type_param(a) for a in node.args)
        )
    name = _name_of(node)
    return bool(name and (_TYPE_PARAM.search(name) or _CONSTANT_NAME.match(name)))


def _type_spelling(node: ast.JoinedStr, tainted: frozenset[str] | set[str]) -> bool:
    """Whether an f-string is only a data-type name with its parameters (see the module
    docstring): no keyword, no other text, and every placeholder a type parameter that is not
    SQL text."""
    text = ""
    for part in node.values:
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            text += part.value
        elif isinstance(part, ast.FormattedValue):
            if part.format_spec is not None or not _type_param(part.value):
                return False
            if any(isinstance(n, ast.Name) and n.id in tainted for n in ast.walk(part.value)):
                return False
            text += _HOLE
        else:
            return False
    return bool(_TYPE_SPELLING.fullmatch(text))


def _fstring_shaped(node: ast.JoinedStr, tainted: frozenset[str] | set[str] = frozenset()) -> bool:
    parts = node.values
    literal = "".join(
        p.value for p in parts if isinstance(p, ast.Constant) and isinstance(p.value, str)
    )
    if _prose(literal) or _type_spelling(node, tainted):
        return False
    for i, part in enumerate(parts):
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            if sql_shaped(part.value):
                return True
            later = any(isinstance(q, ast.FormattedValue) for q in parts[i + 1 :])
            if later and _CALL_OPEN.search(part.value):
                return True
    return False


def _name_of(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_rendered(node: ast.AST) -> bool:
    """``x.sql(...)``: SQL rendered from a tree."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "sql"
    )


def _is_sql_text(node: ast.AST, tainted: frozenset[str] | set[str] = frozenset()) -> bool:
    """Whether an expression is SQL text by its name, its rendering, its literal shape, or a
    local assigned from SQL text earlier in the same function (``tainted``)."""
    if isinstance(node, ast.Name) and node.id in tainted:
        return True
    if _is_rendered(node):
        return True
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return sql_shaped(node.value)
    if isinstance(node, ast.JoinedStr):
        return _fstring_shaped(node, tainted)
    name = _name_of(node)
    return bool(name and _SQL_NAME.search(name))


def _is_built_text(node: ast.AST) -> bool:
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return True
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"format", "join"}
    )


@dataclass(frozen=True)
class Site:
    path: str
    scope: str
    kind: str
    line: int

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.path, self.scope, self.kind)


def _comments(source: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.COMMENT:
            out[tok.start[0]] = tok.string
    return out


def marker_step(comment: str) -> str | None:
    """The allowed step a ``# REQ-913: <step> <why>`` comment names, or None when it names none
    of :data:`ALLOWED_STEPS` or gives no why (at least three words)."""
    m = _MARKER.search(comment)
    if m is None:
        return None
    step, why = m.group(1).lower(), m.group(2)
    if step not in ALLOWED_STEPS or len(why.split()) < 3:
        return None
    return step


class _Scanner(ast.NodeVisitor):
    def __init__(self, path: str, source: str, tree: ast.Module) -> None:
        self.path = path
        self.lines = source.split("\n")  # not splitlines: it also splits on \x85 and friends
        self.comments = _comments(source)
        self.sites: list[Site] = []
        self._scope: list[str] = []
        self._stmt: list[ast.stmt] = []
        self._quiet = 0  # inside a message (raise, assert msg, log call, __repr__)
        self._sg_modules = {"sqlglot"}
        self._sg_funcs: set[str] = set()
        self._compiled: set[str] = set()
        self._re_modules = {"re", "regex"}
        self._tainted: list[set[str]] = [set()]
        self._records: dict[str, tuple[int, str]] = {}  # message records by local name
        self.excluded: Counter[int] = Counter()  # sites each NON_SQL entry left unflagged
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "sqlglot":
                        self._sg_modules.add(a.asname or a.name)
                    elif a.name in {"re", "regex"}:
                        self._re_modules.add(a.asname or a.name)
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and (node.module + ".").startswith(_MESSAGE_MODULE + ".")
            ):
                for a in node.names:
                    if a.name in MESSAGE_FIELDS:
                        self._records[a.asname or a.name] = MESSAGE_FIELDS[a.name]
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("sqlglot")
            ):
                for a in node.names:
                    if a.name in _PARSE_FUNCS | {"parse"}:
                        self._sg_funcs.add(a.asname or a.name)
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                f = node.value.func
                if isinstance(f, ast.Attribute) and f.attr == "compile":
                    for t in node.targets:
                        name = _name_of(t)
                        if name:
                            self._compiled.add(name)

        if path.startswith(_MESSAGE_MODULE.replace(".", "/") + "/"):
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.name in MESSAGE_FIELDS:
                    self._records[node.name] = MESSAGE_FIELDS[node.name]

    # -- scope and statement tracking --------------------------------------------------------
    def _scoped(self, node: ast.AST, name: str) -> None:
        self._scope.append(name)
        self._tainted.append(set())
        quiet = name in {"__repr__", "__str__"}
        self._quiet += quiet
        self.generic_visit(node)
        self._quiet -= quiet
        self._tainted.pop()
        self._scope.pop()

    def _sql(self, node: ast.AST) -> bool:
        return _is_sql_text(node, self._tainted[-1])

    def _taint(self, targets: list[ast.expr], value: ast.AST | None) -> None:
        """A local assigned from SQL text (or from an expression reading it) is SQL text for the
        rest of the function; a parse result is a tree, not text."""
        if value is None:
            return
        if isinstance(value, ast.Call) and isinstance(value.func, (ast.Attribute, ast.Name)):
            fname = _name_of(value.func)
            if fname in _PARSE_FUNCS or fname == "parse" or fname in self._sg_funcs:
                return
        if not any(
            self._sql(n)
            for n in ast.walk(value)
            if isinstance(n, (ast.Name, ast.Call, ast.JoinedStr))
        ):
            return
        for t in targets:
            for n in ast.walk(t):
                if isinstance(n, ast.Name):
                    self._tainted[-1].add(n.id)

    def visit_Assign(self, node: ast.Assign) -> None:
        if any(isinstance(t, ast.Attribute) and t.attr == "__doc__" for t in node.targets):
            # A docstring set by assignment: prose for a person, never SQL.
            self._quiet += 1
            self.generic_visit(node)
            self._quiet -= 1
            return
        self.generic_visit(node)
        self._taint(node.targets, node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.generic_visit(node)
        self._taint([node.target], node.value)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.generic_visit(node)
        self._taint([node.target], node.value)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_stmt(node, lambda: self._scoped(node, node.name))

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_stmt(node, lambda: self._scoped(node, node.name))

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._visit_stmt(node, lambda: self._scoped(node, node.name))

    def _visit_stmt(self, node: ast.stmt, body) -> None:
        self._stmt.append(node)
        body()
        self._stmt.pop()

    def generic_visit(self, node: ast.AST) -> None:
        if isinstance(node, ast.stmt) and not isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            self._stmt.append(node)
            super().generic_visit(node)
            self._stmt.pop()
            return
        super().generic_visit(node)

    def visit_Raise(self, node: ast.Raise) -> None:
        self._stmt.append(node)
        self._quiet += 1
        super().generic_visit(node)
        self._quiet -= 1
        self._stmt.pop()

    def visit_Assert(self, node: ast.Assert) -> None:
        self._stmt.append(node)
        self.visit(node.test)
        if node.msg is not None:
            self._quiet += 1
            self.visit(node.msg)
            self._quiet -= 1
        self._stmt.pop()

    # -- marking ------------------------------------------------------------------------------
    def _allowed(self, node: ast.AST) -> bool:
        first = getattr(node, "lineno", 0)
        last = getattr(node, "end_lineno", first) or first
        stmt = self._stmt[-1] if self._stmt else None
        start = min(first, stmt.lineno) if stmt is not None else first
        # A formatter wraps a long line in brackets and leaves its trailing comment on the
        # closing bracket's line: those lines belong to the site too.
        while last < len(self.lines) and self.lines[last].lstrip()[:1] in {")", "]", "}"}:
            last += 1
        for ln in range(start, last + 1):
            c = self.comments.get(ln)
            if c and marker_step(c):
                return True
        ln = start - 1  # the comment block directly above the statement
        while ln >= 1 and self.lines[ln - 1].lstrip().startswith("#"):
            if marker_step(self.lines[ln - 1]):
                return True
            ln -= 1
        return False

    def _assigned(self) -> frozenset[str]:
        """The names the innermost statement assigns."""
        stmt = self._stmt[-1] if self._stmt else None
        if isinstance(stmt, ast.Assign):
            targets = stmt.targets
        elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
            targets = [stmt.target]
        else:
            return frozenset()
        return frozenset(n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name))

    def _flag(self, node: ast.AST, kind: str) -> None:
        if self._quiet or self._allowed(node):
            return
        scope = ".".join(self._scope) or "<module>"
        assigned = self._assigned()
        for i, entry in enumerate(NON_SQL):
            if entry.covers(self.path, scope, kind, assigned):
                self.excluded[i] += 1
                return
        self.sites.append(Site(self.path, scope, kind, getattr(node, "lineno", 0)))

    # -- detection ----------------------------------------------------------------------------
    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        if isinstance(f, ast.Attribute):
            owner = _name_of(f.value)
            if (
                f.attr in _LOG_METHODS and owner and _LOG_OWNERS.match(owner)
            ) or f.attr in _PROTOCOL_MESSAGES:
                self._quiet += 1
                super().generic_visit(node)
                self._quiet -= 1
                return
            self._attr_call(node, f, owner)
        elif isinstance(f, ast.Name) and f.id in self._sg_funcs:
            self._parse_call(node)
        elif isinstance(f, ast.Name) and f.id in self._records:
            self._record_call(node, *self._records[f.id])
            return
        super().generic_visit(node)

    def _record_call(self, node: ast.Call, position: int, keyword: str) -> None:
        """A polyfill grid record: its prose field is a message (:data:`MESSAGE_FIELDS`), every
        other argument is scanned."""
        message = node.args[position] if len(node.args) > position else None
        for k in node.keywords:
            if k.arg == keyword:
                message = k.value
        self.visit(node.func)
        for arg in [*node.args, *(k.value for k in node.keywords)]:
            if arg is message:
                self._quiet += 1
                self.visit(arg)
                self._quiet -= 1
            else:
                self.visit(arg)

    def _attr_call(self, node: ast.Call, f: ast.Attribute, owner: str | None) -> None:
        attr = f.attr
        is_re = owner in self._re_modules
        is_compiled = bool(
            owner
            and (
                owner in self._compiled
                or owner == "pattern"
                or owner.endswith(("_RE", "_PATTERN", "_re", "_pattern"))
                or _CONSTANT_NAME.match(owner)
            )
        )
        if attr in _REGEX_EDIT | _REGEX_READ and (is_re or is_compiled):
            if is_re:
                pattern = node.args[0] if node.args else None
                subject = (
                    node.args[2]
                    if attr in _REGEX_EDIT
                    else (node.args[1] if len(node.args) > 1 else None)
                )
            else:
                pattern = None
                subject = (
                    node.args[1] if attr in _REGEX_EDIT else (node.args[0] if node.args else None)
                )
            pattern_sql = (
                isinstance(pattern, ast.Constant)
                and isinstance(pattern.value, str)
                and bool(_SQL_KEYWORD.search(pattern.value))
            )
            if pattern_sql or (subject is not None and self._sql(subject)):
                self._flag(node, "regex-edit" if attr in _REGEX_EDIT else "regex-read")
            return
        if attr in _PARSE_FUNCS or (attr == "parse" and owner in self._sg_modules):
            if attr != "transpile" or owner in self._sg_modules:
                self._parse_call(node)
            return
        if attr == "replace" and len(node.args) in (2, 3):
            old, new = node.args[0], node.args[1]
            if self._sql(f.value) or any(
                isinstance(a, ast.Constant) and isinstance(a.value, str) and sql_shaped(a.value)
                for a in (old, new)
            ):
                self._flag(node, "str-replace")
            elif _is_rendered(f.value):
                self._flag(node, "rendered-read")
            return
        if attr in _STR_METHODS and _is_rendered(f.value):
            self._flag(node, "rendered-read")
            return
        if (
            attr == "format"
            and isinstance(f.value, ast.Constant)
            and isinstance(f.value.value, str)
            and sql_shaped(f.value.value)
        ):
            self._flag(node, "format")
            return
        if (
            attr == "join"
            and isinstance(f.value, ast.Constant)
            and isinstance(f.value.value, str)
            and _SQL_KEYWORD.search(f.value.value)
        ):
            self._flag(node, "concat")

    def _parse_call(self, node: ast.Call) -> None:
        arg = (
            node.args[0]
            if node.args
            else next(
                (
                    k.value
                    for k in node.keywords
                    if k.arg in {"sql", "sql_or_expression", "expression"}
                ),
                None,
            )
        )
        if arg is None:
            return
        if isinstance(arg, ast.Constant):
            return  # a literal template
        if _is_rendered(arg) or _is_built_text(arg):
            self._flag(node, "reparse")
        else:
            self._flag(node, "parse-text")

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        if _fstring_shaped(node, self._tainted[-1]):
            self._flag(node, "fstring")
        super().generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        if (
            isinstance(node.op, ast.Mod)
            and isinstance(node.left, ast.Constant)
            and isinstance(node.left.value, str)
            and sql_shaped(node.left.value)
        ):
            self._flag(node, "format")
        elif isinstance(node.op, ast.Add) and any(
            isinstance(s, ast.Constant) and isinstance(s.value, str) and sql_shaped(s.value)
            for s in (node.left, node.right)
        ):
            self._flag(node, "concat")
        super().generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        if any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops) and any(
            _is_rendered(c) for c in node.comparators
        ):
            self._flag(node, "rendered-read")
        super().generic_visit(node)


def _scan(path: str, source: str) -> _Scanner:
    tree = ast.parse(source, filename=path)
    scanner = _Scanner(path, source, tree)
    scanner.visit(tree)
    return scanner


def scan_source(path: str, source: str) -> list[Site]:
    """The text-manipulation sites in one module's source, minus those carrying an allowed
    ``# REQ-913:`` step comment and those in a :data:`NON_SQL` scope."""
    return _scan(path, source).sites


def non_sql_counts(root: Path) -> Counter[int]:
    """How many sites each :data:`NON_SQL` entry (by index) leaves unflagged under ``root``."""
    counts: Counter[int] = Counter()
    for entry in {e.path for e in NON_SQL}:
        counts.update(_scan(entry, (root / entry).read_text(encoding="utf-8")).excluded)
    return counts


def pipeline_files(root: Path) -> list[Path]:
    out = []
    for pkg in PIPELINE_PACKAGES:
        entry = root / pkg
        # An entry is a package directory or one module (``.py``).
        files = [entry] if pkg.endswith(".py") else sorted(entry.rglob("*.py"))
        for p in files:
            rel = p.relative_to(root).as_posix()
            if not rel.startswith(EXCLUDED_PREFIXES):
                out.append(p)
    return out


def scan_tree(root: Path) -> Counter[tuple[str, str, str]]:
    """Site counts keyed by (path, scope, kind) over every pipeline module under ``root``."""
    counts: Counter[tuple[str, str, str]] = Counter()
    for p in pipeline_files(root):
        rel = p.relative_to(root).as_posix()
        for site in scan_source(rel, p.read_text(encoding="utf-8")):
            counts[site.key] += 1
    return counts


def compare(
    found: Counter[tuple[str, str, str]], ratchet: dict[tuple[str, str, str], int]
) -> tuple[list[str], list[str]]:
    """(new sites, stale ratchet entries). A key over its listed count, or not listed, is new; a
    listed key under its count (or gone) is stale: the list must shrink with the code."""
    new, stale = [], []
    for key, n in sorted(found.items()):
        listed = ratchet.get(key, 0)
        if n > listed:
            new.append(f"{key[0]} {key[1]} {key[2]}: {n} found, {listed} listed")
    for key, listed in sorted(ratchet.items()):
        n = found.get(key, 0)
        if n < listed:
            stale.append(f"{key[0]} {key[1]} {key[2]}: {n} found, {listed} listed")
    return new, stale
