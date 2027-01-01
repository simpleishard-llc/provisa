# Copyright (c) 2026 Kenneth Stott
# Canary: c1f712fa-161d-41a9-b12d-321b9f58f840
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One kept plan for every value a statement's text is sent with (REQ-1877, A QUERY IS PREPARED
ONCE PER SHAPE).

A statement whose values are bound (``$1``, a Cypher ``$name``) is kept whatever its values are.
One whose values are written in its text was kept per text, so ``id = 5`` and ``id = 6`` were two
statements. Here the second is read as ``id = $1`` with 6 beside it, which is the first kind: it is
planned, governed and kept as any statement with placeholders is, so no rule, filter or mask has a
way to read the value, and every later stage binds it.

A value is taken out only where it can decide nothing (:func:`operands`): the operand of a
comparison, an IN or a BETWEEN that stands by itself in a WHERE, against a registered column of a
type the value is written in. A date or a timestamp with no offset is such a value too, in strict
ISO form, a ``DATE`` or ``TIMESTAMP`` literal included (REQ-1877, amended 2026-12-14): it is
bound as its column's own type (a ``date``, a naive ``datetime``, which every driver binds),
where its source compares the bound value as it compares the text (:data:`_BOUND_ALIKE`,
:meth:`Operand.bound`). Everything else stays in the text, so in the key: a LIMIT, a position, a
cast's or a function's argument, a uuid and an instant (a timestamptz column's value, until every
engine's driver binds them), a date or a timestamp of any other source, a moment its text
names (``today``, ``now``, ``infinity``, ``epoch``), a form the session's DateStyle or TimeZone
reads, a join
condition, the value of a relationship's constant side or of a junction's type column, a condition
on a table that takes parameters, the length of an IN list, a condition inside an expression the
statement writes twice or leaves unnamed (:func:`_written_twice`).

A shape is proven before it is kept, and the proof costs a request nothing until a second value of
the shape arrives: the first request is planned on its own text, as ever. The second is planned
with its values bound, and that plan must be, value for value, the first one's statement
(:meth:`ShapeRequest.answer`). From the third on nothing is planned. A shape that fails -- a rule,
the translator or a writer read the value -- is kept per text, and says so once in the log."""

# Requirements: REQ-1877, REQ-913

from __future__ import annotations

import contextvars
import dataclasses
import datetime
import logging
import re
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

import sqlglot.expressions as exp

from provisa.core.numeric_type import numeric_size

if TYPE_CHECKING:
    from provisa.pgwire.governed_plan import ModelView

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Typed:
    """The value of a typed literal, ``DATE '...'`` or ``TIMESTAMP '...'``: its type and its text."""

    type: Literal["date", "timestamp"]
    text: str


Value = str | int | float | Decimal | Typed
#: A value as it is bound against its column.
Bound = str | int | float | Decimal | datetime.date
Language = Literal["sql", "cypher"]

#: More values than this and the statement is kept per text: each is a bound value of the driver's
#: statement, and drivers hold a statement to a number of them (SQL Server's 2100 is the least).
MAX_VALUES = 500

# -- the values a text holds ---------------------------------------------------------------------

# ASCII digits alone: the parser reads another script's digit as a name's letter.
_NUMBER = r"(?P<number>[0-9]+(?:\.[0-9]+)?)(?![\w.]) | \d[\w.]*"
_TOKENS: dict[str, re.Pattern[str]] = {
    "sql": re.compile(
        rf"""
          (?P<string>'(?:[^']|'')*')
        | "(?:[^"]|"")*"
        | (?P<comment>--[^\n]* | /\*.*?\*/)
        | \$(?P<placeholder>[0-9]+)
        | (?P<word>[^\W\d][\w$]*)
        | {_NUMBER}
        """,
        re.VERBOSE | re.DOTALL,
    ),
    "cypher": re.compile(
        rf"""
          (?P<string>'(?:[^'\\]|\\.)*' | "(?:[^"\\]|\\.)*")
        | `[^`]*`
        | (?P<comment>//[^\n]* | /\*.*?\*/)
        | \$\w+
        | (?P<word>[^\W\d]\w*)
        | {_NUMBER}
        """,
        re.VERBOSE | re.DOTALL,
    ),
}
_COMPARISON = re.compile(r"(?:^|[^-+*/<>=~!@#%^&|?])(=|<>|!=|<=|>=|<|>)\s*$")
_LIST_OPENS = re.compile(r"^\s*[(\[]\s*$")
_LIST_GOES_ON = re.compile(r"^\s*,\s*$")
#: The words that type the string after them (``DATE '2024-01-01'``), by their value's type.
_TYPED_LITERALS: dict[str, Literal["date", "timestamp"]] = {
    "DATE": "date",
    "TIMESTAMP": "timestamp",
}
#: What the name of a lifted Cypher value starts with.
LIFTED = "provisa_lifted_"


@dataclass(frozen=True)
class StatementText:
    """A statement's text around the values written where a comparison's operand stands."""

    language: Language
    gaps: tuple[str, ...]
    tokens: tuple[str, ...]
    #: The highest ``$N`` the client wrote: the lifted values are numbered after it.
    placeholders: int

    def key(self) -> tuple[Any, ...]:
        """The text with its values taken out, each by its kind."""
        return (self.gaps, self.kinds(range(len(self.tokens))))

    def kinds(self, positions: Iterable[int]) -> tuple[str, ...]:
        """The kind of value written at each position. A whole number and a fractional one are one
        kind in SQL, where the column's type says what is bound; a Cypher parameter is translated
        by its own type."""
        kinds = (_kind(self.tokens[i]) for i in positions)
        return tuple("n" if self.language == "sql" and k in "if" else k for k in kinds)

    def text(self, positions: Collection[int]) -> str:
        """The text with a placeholder at each of ``positions``, every other value as written."""
        out = [self.gaps[0]]
        lifted = 0
        for i, token in enumerate(self.tokens):
            if i in positions:
                lifted += 1
                out.append(self.name(lifted))
            else:
                out.append(token)
            out.append(self.gaps[i + 1])
        return "".join(out)

    def name(self, nth: int) -> str:
        """How the text names its ``nth`` lifted value, counted from 1."""
        if self.language == "cypher":
            return f"${LIFTED}{nth}"
        return f"${self.placeholders + nth}"


def _kind(token: str) -> str:
    """``s`` a string, ``d`` and ``t`` a ``DATE`` and a ``TIMESTAMP`` literal, ``i`` and ``f`` a
    whole and a fractional number."""
    if token[0] in "'\"":
        return "s"
    if token[0].isalpha():
        return "d" if _TYPED_LITERALS[token.split(" ", 1)[0]] == "date" else "t"
    return "f" if "." in token else "i"


def _unquoted(token: str) -> str:
    quote = token[0]
    return token[1:-1].replace(quote * 2, quote) if quote == "'" else token[1:-1]


def value_of(token: str) -> Value:
    """The value a token spells."""
    kind = _kind(token)
    if kind == "s":
        return _unquoted(token)
    if kind in "dt":
        word, string = token.split(" ", 1)
        return Typed(_TYPED_LITERALS[word], _unquoted(string))
    return int(token) if kind == "i" else Decimal(token)


def split(text: str, language: Language) -> StatementText | None:
    """``text`` around its values, or None for one with none, with more than :data:`MAX_VALUES`,
    or written in a form this reading does not cover (a string with a prefix or a dollar quote, a
    comment inside a comment, a backslash in a string)."""
    if "\\" in text or (language == "cypher" and LIFTED in text):
        return None
    gaps: list[str] = []
    tokens: list[str] = []
    taken = 0  # where the text not yet in a gap starts
    end = 0  # where the token before this one ended
    word = ""  # the word just before this token, upper-cased; '' when it was no word
    # What the last value stood in: "list" (an IN's), "low" (a BETWEEN's first), or nothing.
    inside = ""
    placeholders = 0
    # The word token just read, when it may type a string after it: where it starts, and the
    # reading as it was before it (the word, what the last value stood in, where the token before
    # it ended).
    typing: tuple[str, int, str, str, int] | None = None
    for token in _TOKENS[language].finditer(text):
        before = text[end : token.start()]
        kind = token.lastgroup
        if "'" in before or '"' in before or ("$" in before and language == "sql"):
            return None  # an unterminated string, or a dollar quote
        typed = ""  # the word that types this string, as it is written into its token
        if kind == "string" and typing is not None and before and before.isspace():
            typed, at, word, inside, end = typing
            before = text[end:at]
        typing = None
        if kind == "comment":
            if "/*" in token.group()[2:]:
                return None  # PostgreSQL nests them
        elif kind == "placeholder":
            placeholders = max(placeholders, int(token.group()[1:]))
        if kind in ("string", "number"):
            if kind == "string" and not typed and not before and word:
                return None  # E'...', B'...', U&'...' and the like
            start = token.start() if not typed else end + len(before)
            stands = before
            if kind == "number" and before.rstrip().endswith("-"):
                stands = before.rstrip()[:-1]
                if not stands.endswith((" ", "(", ",")):
                    stands = ""  # ``a -1`` and ``=-1``: the sign is an operator's
                else:
                    start = end + len(stands)
            after_word = word
            if _COMPARISON.search(stands):
                now = "value"
            elif after_word == "IN" and _LIST_OPENS.match(stands):
                now = "list"
            elif inside == "list" and not after_word and _LIST_GOES_ON.match(stands):
                now = "list"
            elif after_word == "BETWEEN" and stands.isspace():
                now = "low"
            elif inside == "low" and after_word == "AND" and stands.isspace():
                now = "value"
            elif language == "cypher" and after_word and stands.strip() == ":":
                now = "value"  # a property map's
            else:
                now = ""
            if now and not (kind == "number" and text[token.start() - 1] == "."):
                gaps.append(text[taken:start])
                tokens.append(
                    re.sub(r"\s", "", text[start : token.end()])
                    if kind == "number"
                    else f"{typed} {token.group()}"
                    if typed
                    else token.group()
                )
                taken = token.end()
                inside = now
            else:
                inside = ""
            word = ""
        else:
            if kind == "word":
                spelled = token.group().upper()
                if language == "sql" and spelled in _TYPED_LITERALS:
                    typing = (spelled, token.start(), word, inside, end)
                word = spelled
                if not (inside == "low" and word == "AND"):
                    inside = ""
            elif kind != "comment":
                word = ""
                inside = ""
        end = token.end()
    rest = text[end:]
    if "'" in rest or '"' in rest or "`" in rest or ("$" in rest and language == "sql"):
        return None
    if not tokens or len(tokens) > MAX_VALUES:
        return None
    gaps.append(text[taken:])
    return StatementText(language, tuple(gaps), tuple(tokens), placeholders)


# -- where a value decides nothing ----------------------------------------------------------------


#: A date, then a time to seconds with up to six digits of their fraction after a space or a 'T':
#: ISO 8601's forms every engine reads alike whatever its DateStyle. A time with an offset is not
#: one of them: it stays in the text.
_MOMENT = re.compile(
    r"(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})"
    r"(?:[ T](?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})"
    r"(?:\.(?P<fraction>[0-9]{1,6}))?)?"
)


def _moment(text: str) -> datetime.date | None:
    """The date (a ``date``) or the date and time with no offset (a naive ``datetime``) ``text``
    writes in strict ISO form; None for any other text, one with an offset included, and for a day
    or a time no calendar or clock holds, whose refusal is the engine's to give."""
    found = _MOMENT.fullmatch(text)
    if found is None:
        return None
    day = (int(found["year"]), int(found["month"]), int(found["day"]))
    try:
        if found["hour"] is None:
            return datetime.date(*day)
        return datetime.datetime(
            *day,
            int(found["hour"]),
            int(found["minute"]),
            int(found["second"]),
            int((found["fraction"] or "").ljust(6, "0")),
        )
    except ValueError:
        return None


@dataclass(frozen=True)
class Operand:
    """What a lifted value is compared with: the type its column is registered as."""

    kind: Literal["text", "integer", "decimal", "double", "date", "timestamp"]
    #: An integer's range; a decimal's digits before and after its point.
    low: int = 0
    high: int = 0
    #: A moment's first and last day bound alike (:data:`_CLICKHOUSE_DAYS`); None: every day.
    days: tuple[datetime.date, datetime.date] | None = None

    def bound(self, value: Value) -> Bound | None:
        """``value`` as it is bound against the column, or None for one the column's own type does
        not hold: the statement is then kept on its text."""
        if self.kind in _MOMENTS:
            return self._moment(value)
        if isinstance(value, Typed):
            return None
        if self.kind == "text" or isinstance(value, str):
            return value if self.kind == "text" and isinstance(value, str) else None
        if self.kind == "integer":
            return value if isinstance(value, int) and self.low <= value <= self.high else None
        digits = Decimal(value)
        if self.kind == "double":
            near = float(digits)
            return near if Decimal(repr(near)) == digits else None
        _sign, spelled, exponent = digits.as_tuple()
        assert isinstance(exponent, int)  # a token spells a finite number
        after = max(0, -exponent)
        before = max(0, len(spelled) - after)
        return digits if before <= self.low and after <= self.high else None

    def _moment(self, value: Value) -> datetime.date | None:
        """``value`` against a date or a timestamp column, where it reads as the engine reads its
        text whatever the session's settings; None everywhere else:

        - a date against a date column, and against a timestamp column as its midnight;
        - a timestamp with no offset against a timestamp column. PostgreSQL drops an offset given
          to one and DuckDB does not; and a time against a date column is not read alike either."""
        if isinstance(value, Typed):
            typed, text = value.type, value.text
        elif isinstance(value, str):
            typed, text = None, value
        else:
            return None
        moment = _moment(text)
        if moment is None or typed == "date" and isinstance(moment, datetime.datetime):
            return None
        timed = isinstance(moment, datetime.datetime)
        if self.days is not None:
            day = moment.date() if isinstance(moment, datetime.datetime) else moment
            if not self.days[0] <= day <= self.days[1]:
                return None
        if self.kind == "date":
            return None if timed or typed == "timestamp" else moment
        return moment if timed else datetime.datetime(moment.year, moment.month, moment.day)


_INTEGERS = {
    "smallint": Operand("integer", -(2**15), 2**15 - 1),
    "integer": Operand("integer", -(2**31), 2**31 - 1),
    "bigint": Operand("integer", -(2**63), 2**63 - 1),
}
_VARYING = frozenset({"varchar", "character varying", "text"})
_MOMENTS = {"date": Operand("date"), "timestamp": Operand("timestamp")}
#: The days a ClickHouse date column compares a bound ``Date32`` as it compares the text: the
#: engine reads the text as the column's own type, ``Date`` or ``Date32``, and binds a ``Date32``,
#: each saturating a day outside its range, ``Date`` outside 1970-01-01..2149-06-06 and ``Date32``
#: outside 1900-01-01..2299-12-31. Registration records neither as the column's own type
#: (``column_typing``), so the narrower, ``Date``'s, holds for both; a day outside it stays in the
#: text (REQ-1877, amended 2026-12-21).
_CLICKHOUSE_DAYS = (datetime.date(1970, 1, 1), datetime.date(2149, 6, 6))
_EVERY_DAY = frozenset({"date", "timestamp"})
#: The engine products a moment is bound on, by the engine's runtime name and its backend's
#: ``engine_kind``: the product, which a dialect does not tell apart. openGauss, CockroachDB,
#: YugabyteDB and Greenplum speak PostgreSQL's dialect and MotherDuck DuckDB's (its runtime is
#: ``motherduck`` on a ``duckdb`` store); no test runs the moment forms on any of them against
#: their text, so each compares a moment as its text alone (REQ-1877, amended 2026-12-21). The
#: ClickHouse engine is not keyed here: see :func:`_product`.
_PRODUCTS: dict[tuple[str, str], str] = {
    ("postgres", "postgres"): "postgresql",
    ("duckdb", "duckdb"): "duckdb",
}
#: The ClickHouse engine's runtime name. Its selection key (``clickhouse`` or
#: ``clickhouse-server``) does not say what it runs: its runtime is built from the engine URL
#: whichever key selected it (``ClickHouseBackend._new_runtime``).
_CLICKHOUSE = "clickhouse"
#: The moments an engine product (:data:`_PRODUCTS`) compares bound as it compares them written in
#: the text, in every session zone, by the kind of source the column is read from, and the days it
#: does so on (None: every day). Each pair is one a test runs every moment form of, on and beyond
#: each edge, against its text (REQ-1877, amended 2026-12-21); a product or a source not listed
#: compares a moment as its text alone:
#:
#: - PostgreSQL on PostgreSQL: tests/integration/test_statement_shape_on_postgres.py;
#: - DuckDB on DuckDB: tests/unit/test_statement_shape.py (``_duck``); DuckDB on PostgreSQL,
#:   through its postgres extension: tests/integration/test_statement_shape_on_postgres.py;
#: - chDB on ClickHouse, a date (``Date`` or ``Date32``) on :data:`_CLICKHOUSE_DAYS`:
#:   tests/unit/test_statement_shape_source_moments.py. Not a timestamp: DateTime('<zone>')
#:   registers as one, reads a literal in the column's zone and a bound DateTime64 in the session's.
#:
#: Not ClickHouse on PostgreSQL (tests/integration/test_statement_shape_on_postgres.py): it sends
#: the text to PostgreSQL and compares a bound value itself, on the column it mounts as a
#: ``Date32`` and a ``DateTime64(6)``; a timestamp, bound in the session's zone, answered otherwise
#: than its text on 2024-01-01, and a date did on rows before 1900-01-02, whatever day was bound.
#: Not SQL Server's datetime, which a bound datetime2 compares to at another precision, nor
#: Oracle's, whose literal its NLS format reads, on any engine.
_BOUND_ALIKE: dict[
    tuple[str, str], tuple[frozenset[str], tuple[datetime.date, datetime.date] | None]
] = {
    ("postgresql", "postgresql"): (_EVERY_DAY, None),
    ("duckdb", "duckdb"): (_EVERY_DAY, None),
    ("duckdb", "postgresql"): (_EVERY_DAY, None),
    ("chdb", "clickhouse"): (frozenset({"date"}), _CLICKHOUSE_DAYS),
}
_COMPARES = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
_HOLDS = (exp.And, exp.Or, exp.Not, exp.Paren)


def _operand_of(registered: Any, platform: str | None, engine: Any) -> Operand | None:
    """The operand a column registered as ``registered`` (``result_shape.RegisteredType``) on a
    source of kind ``platform`` takes, read by ``engine`` (``state.federation_engine``), or None
    for a type a value's own form does not say (json, char(n)), or one not every engine's driver
    binds yet (a uuid, a timestamptz). A date or a timestamp is one only where the engine compares
    it, read from that kind of source, bound as it compares its text (:data:`_BOUND_ALIKE`), and
    where the source's own type, when recorded, is that type too as registration maps it."""
    from provisa.core.ir_types import to_ir, type_name

    native = registered.native
    name = str(registered).strip().lower()
    # Every spelling of a moment by its type: ``timestamp(3) with time zone`` is an instant, not a
    # ``timestamp``, and ``timestamp without time zone`` is one.
    moment = to_ir(name)
    if moment in _MOMENTS:
        # REQ-1877: a source kind not known, no engine bound, a product no test runs
        # (:data:`_PRODUCTS`) or a pair not listed: a moment is compared as its text alone.
        if platform is None or engine is None:
            return None
        product = _product(engine)
        if product is None:
            return None
        moments, days = _BOUND_ALIKE.get((product, platform), (frozenset(), None))
        if moment not in moments or native is not None and to_ir(native, platform) != moment:
            return None
        return dataclasses.replace(_MOMENTS[moment], days=days)
    held = type_name(name)
    if native is not None and type_name(native) not in _VARYING:
        return None
    if held in _VARYING:
        return Operand("text")
    if name in _INTEGERS:
        return _INTEGERS[name]
    if name in ("double", "double precision"):
        return Operand("double")
    if name.startswith(("numeric", "decimal")):
        size = numeric_size(name.replace("decimal", "numeric", 1))
        return None if size is None else Operand("decimal", size[0] - size[1], size[1])
    return None


def _product(engine: Any) -> str | None:
    """The engine product ``engine`` runs on, of those a moment is bound on, else None.

    - The ClickHouse engine runs its runtime (:func:`_clickhouse_kind`): chDB, or a ClickHouse
      server, which compares a moment as its text alone (REQ-1877, amended 2026-12-21).
    - The DuckDB engine reads its replicas, landed sources and views where its materialization
      store is: one on a MotherDuck store reads them in MotherDuck, attached and read in place
      (``DuckDBFederationRuntime._store_is_file``), which compares a moment as its text alone
      (REQ-1877, amended 2026-12-22). Which of a statement's tables are read there is decided per
      read (a busy table is promoted to a replica, a view's read may be answered from its copy),
      so the engine is MotherDuck for every table it reads."""
    if engine.name == _CLICKHOUSE:
        from provisa.transpiler import clickhouse_case_fold

        return "chdb" if _clickhouse_kind(engine) == clickhouse_case_fold.EMBEDDED else None
    product = _PRODUCTS.get((engine.name, engine.engine.backend.engine_kind))
    if product == "duckdb" and _store_scheme(engine) == _MOTHERDUCK:
        return None
    return product


#: The scheme of a MotherDuck database's DSN.
_MOTHERDUCK = "motherduck"


def _clickhouse_kind(engine: Any) -> str:
    """The ClickHouse product the ClickHouse engine ``engine`` runs: its runtime's ``engine_kind``
    once built, the statements running on it whatever the engine URL says after; before, the
    runtime its engine URL builds, which is the one the statement's run builds."""
    built = engine.engine.backend._runtime
    if built is not None:
        return built.engine_kind
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
    from provisa.federation.engine import configured_engine_url

    with _engine_read():
        return ClickHouseFederationRuntime.engine_kind_of(configured_engine_url())


def _store_scheme(engine: Any) -> str:
    """The scheme of the materialization store the engine ``engine`` reads its store tables from:
    its runtime's attached store once built, else the store it attaches (``materialize_store``)."""
    from sqlalchemy import make_url

    with _engine_read():
        built = engine.engine.backend._runtime
        dsn = built._store_dsn() if built is not None else engine.engine.materialize_store()
        return make_url(dsn).get_backend_name()


class _EngineUnread(Exception):
    """A read of the engine's own settings (its store, its URL) failed with ``error`` while a
    shape's values were read: told apart from a statement not read with its values bound, and
    raised to the request as ``error`` (:meth:`ShapeRequest._lifts`)."""

    def __init__(self, error: Exception) -> None:
        super().__init__(str(error))
        self.error = error


@contextmanager
def _engine_read() -> Iterator[None]:
    """A read of the engine's own settings, whose error is an :class:`_EngineUnread` while a
    shape's values are read, and itself anywhere else."""
    try:
        yield
    except Exception as exc:
        if proving():
            raise _EngineUnread(exc) from exc
        raise


class UntypedSource(LookupError):
    """A published table's source has no known kind: the build types every source it reads
    before any reader of its tables runs (``app._rebuild_schemas_impl``), so this is that
    guarantee broken, and fails the request on every surface (REQ-1877)."""


@dataclass(frozen=True)
class Registered:
    """What a role's statements read their columns' types from."""

    table_map: Mapping[str, int]
    ctx: Any
    types: dict
    #: The tables of a live-only source: the engine's read of one is cut from the statement with
    #: the values in it (``federation.live_only``), and refused where a condition holds none.
    live_only: frozenset[int]
    #: Each table's source kind (``SourceType``), which says how its source reads a moment.
    platforms: Mapping[int, str]
    #: The engine the statement runs on (``state.federation_engine``), whose binder a moment is
    #: compared through too; None where none is bound.
    engine: Any

    @classmethod
    def of(cls, view: "ModelView") -> "Registered":
        from provisa.core.source_registry import is_live_only
        from provisa.pgwire.governed_plan import role_governance

        state = view.state
        platforms = _platforms(state)
        return cls(
            role_governance(state, view.surface, view.role_id, view.statement).table_map,
            view.surface.context,
            state.schema_build_cache["column_types"],
            frozenset(
                table["id"] for table in state.tables if is_live_only(platforms[table["id"]])
            ),
            platforms,
            state.federation_engine,
        )


def _platforms(state: Any) -> dict[int, str]:
    """Each published table's source kind. The build types every source it reads, from the
    registered source rows, before any reader of its tables runs (``app._rebuild_schemas_impl``);
    a view's is the typed ``derived`` source (``startup_seed``). A table whose source is not typed
    breaks that guarantee, and is named (:class:`UntypedSource`)."""
    untyped = sorted(
        f"{table['id']} (source {table['source_id']!r})"
        for table in state.tables
        if table["source_id"] not in state.source_types
    )
    if untyped:
        raise UntypedSource(
            f"tables published from a source of no known kind: {', '.join(untyped)}"
        )
    return {table["id"]: state.source_types[table["source_id"]] for table in state.tables}


class _Columns:
    """The registered columns a statement's conditions name, read off ``tree`` while it is held."""

    def __init__(self, tree: Any, registered: Registered) -> None:
        self._table_map = registered.table_map
        self._ctx = ctx = registered.ctx
        self._types = registered.types
        self._live_only = registered.live_only
        self._platforms = registered.platforms
        self._engine = registered.engine
        self._ctes = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
        self._read: dict[int, dict[str, Operand]] = {}
        self._decides = set(_deciding_columns(ctx))
        self._as_written = _written_twice(tree)

    def operand(self, node: Any) -> Operand | None:
        """The operand the value ``node`` is, or None for one that may decide something."""
        condition = _condition(node)
        if condition is None or id(condition[1]) in self._as_written:
            return None
        column = condition[0]
        table = self._table(column)
        if table is None:
            return None
        from provisa.compiler.naming import table_id_of

        table_id = table_id_of(table, self._table_map)
        if table_id is None:
            return None
        return self._of(table_id).get(column.name.lower())

    def _table(self, column: Any) -> Any:
        select = column.find_ancestor(exp.Select)
        while select is not None:
            source = select.args.get("from_")
            if source is None:
                return None
            held = [source.this, *(join.this for join in select.args.get("joins") or [])]
            if not column.table:
                found = held[0] if len(held) == 1 else None
            else:
                name = column.table.lower()
                found = next((h for h in held if h.alias_or_name.lower() == name), None)
            if found is not None:
                cte = not found.args.get("db") and found.name.lower() in self._ctes
                return found if isinstance(found, exp.Table) and not cte else None
            if not column.table:
                return None
            select = select.parent_select
        return None

    def _of(self, table_id: int) -> dict[str, Operand]:
        read = self._read.get(table_id)
        if read is None:
            read = self._read[table_id] = self._operands(table_id)
        return read

    def _operands(self, table_id: int) -> dict[str, Operand]:
        from provisa.compiler.result_shape import table_columns

        ctx = self._ctx
        if ctx.parameter_names.get(table_id) or ctx.native_filter_columns.get(table_id):
            return {}  # REQ-1986: what it is asked is an argument of its read
        if table_id in self._live_only:
            return {}  # REQ-2000: what it is asked is sent to its source
        computed = {
            *ctx.virtual_columns.get(table_id, {}),
            *ctx.row_virtual_columns.get(table_id, {}),
        }
        out: dict[str, Operand] = {}
        for name, registered in table_columns(table_id, ctx, self._types).items():
            operand = _operand_of(registered, self._platforms.get(table_id), self._engine)
            lowered = name.lower()
            if operand is None or name in computed or (table_id, lowered) in self._decides:
                continue
            out[lowered] = operand
        return out


def _deciding_columns(ctx: Any) -> Iterator[tuple[int, str]]:
    """The columns a rule or a route reads the compared value of: the one a relationship with a
    constant source joins on (``join_guard`` admits the constant alone), and a junction's type
    column (``mv.view_reinject`` answers the read from that type's view)."""
    for join in ctx.joins.values():
        via = join.via
        deciding = [] if join.source_constant is None else [(join.target, join.target_column)]
        if via is not None and via.type_column is not None:
            deciding += [(via.table, via.type_column), (via.table, via.type_attribute)]
        for table, column in deciding:
            if column is None:
                continue
            yield table.table_id, column.lower()
            served = ctx.physical_to_sql.get((table.table_id, column))
            if served is not None:
                yield table.table_id, served.lower()


def _condition(node: Any) -> tuple[Any, Any] | None:
    """The column ``node`` is compared with and the WHERE it is compared in, when the comparison
    stands by itself in one."""
    parent = node.parent
    if isinstance(parent, _COMPARES):
        other = parent.expression if node.arg_key == "this" else parent.this
    elif isinstance(parent, exp.In):
        other = parent.this if node.arg_key == "expressions" else None
    elif isinstance(parent, exp.Between) and not parent.args.get("symmetric"):
        other = parent.this if node.arg_key in ("low", "high") else None
    else:
        return None
    above = parent.parent
    while isinstance(above, _HOLDS):
        above = above.parent
    if not isinstance(above, exp.Where) or not isinstance(other, exp.Column):
        return None
    return other, above


#: What a query reads its rows from and by. An engine is done with it before it groups, orders or
#: selects anything; an expression anywhere else may be one it matches with another.
_READS = frozenset({"this", "expression", "with_", "from_", "joins", "laterals", "where"})


def _in_expression(where: Any) -> Literal["named", "unnamed"] | None:
    """Whether the condition ``where`` is inside an expression a query computes of its rows (a
    subquery in its select list, an aggregate's FILTER), and whether the engine names a column by
    that expression's text."""
    found: Literal["named", "unnamed"] | None = None
    node = where
    while (above := node.parent) is not None:
        if isinstance(above, exp.Query) and node.arg_key not in _READS:
            if node.arg_key == "expressions" and not isinstance(node, exp.Alias):
                return "unnamed"
            found = "named"
        node = above
    return found


def _written_twice(tree: Any) -> set[int]:
    """The conditions of ``tree`` (by ``id``) whose values stay in the text, for the engine reads
    how the expression around them is written. It takes two expressions written alike for one, so
    that a statement may group by the first and select, order by or filter on the second, wherever
    either stands; a value numbered in each makes two of them. Expressions alike hold conditions on
    the same columns, so each condition that shares its columns with another's stays as written,
    whatever its values. So does one in a selected expression without a name: the engine names the
    column by its text."""
    held: dict[frozenset[str], list[int]] = {}
    kept: set[int] = set()
    for where in tree.find_all(exp.Where):
        inside = _in_expression(where)
        if inside is None:
            continue
        if inside == "unnamed":
            kept.add(id(where))
        columns = frozenset(column.name.lower() for column in where.find_all(exp.Column))
        held.setdefault(columns, []).append(id(where))
    kept.update(one for alike in held.values() if len(alike) > 1 for one in alike)
    return kept


def operands(tree: Any, registered: Registered) -> dict[int, Operand]:
    """For each numbered placeholder of ``tree`` that decides nothing, the operand it is."""
    columns = _Columns(tree, registered)
    found: dict[int, Operand | None] = {}
    for node in tree.find_all(exp.Parameter):
        if not node.name.isdigit():
            continue
        number = int(node.name)
        operand = columns.operand(node)
        if number in found and found[number] != operand:
            operand = None
        found[number] = operand
    return {number: operand for number, operand in found.items() if operand is not None}


@dataclass(frozen=True)
class _WrittenText(StatementText):
    """A statement written with its values bound, each numbered: its one gap."""

    def text(self, positions: Collection[int]) -> str:
        assert len(positions) == len(self.tokens)  # a value left in it is in the gap
        return self.gaps[0]


@dataclass(frozen=True)
class LiftedTree:
    """A statement a surface built with its caller's values in it, read as its shape: ``tree``
    binds each value that decides nothing, ``text`` is its rendering."""

    tree: Any
    text: StatementText
    operands: dict[int, Operand]


def lifted_tree(tree: Any, registered: Registered) -> LiftedTree | None:
    """``tree``, a statement binding no value, by its shape; None where every value decides its
    plan. ``tree`` is not changed. For a language whose text names no value to bind (SPARQL)."""
    own = tree.copy()
    columns = _Columns(own, registered)
    tokens: list[str] = []
    found: dict[int, Operand] = {}
    for node in list(own.find_all(exp.Literal, exp.Cast)):
        token = _typed_token(node) if isinstance(node, exp.Cast) else _plain_token(node)
        if token is None:
            continue
        operand = columns.operand(node)
        if operand is None:
            continue
        found[len(tokens)] = operand
        tokens.append(token)
        node.replace(exp.Parameter(this=exp.Literal.number(len(tokens))))
    if not tokens or len(tokens) > MAX_VALUES:
        return None
    text = _WrittenText("sql", (own.sql(dialect="postgres"),), tuple(tokens), 0)
    return LiftedTree(own, text, found)


def _plain_token(literal: Any) -> str | None:
    """A literal as a token, where its text is its value: no backslash, no exponent."""
    held = literal.this
    if literal.is_string:
        plain = "\\" not in held
    else:
        plain = held.isascii() and held.replace(".", "", 1).isdigit() and held[-1] != "." != held[0]
    return literal.sql(dialect="postgres") if plain else None


#: The types a cast of a string is a typed literal of, by the word that writes the literal.
_CAST_TYPES = {exp.DataType.Type.DATE: "DATE", exp.DataType.Type.TIMESTAMP: "TIMESTAMP"}


def _typed_token(cast: Any) -> str | None:
    """A cast of a plain string to a date or a timestamp as the token of its typed literal
    (``DATE '2024-01-01'``), which a statement's tree holds as that cast."""
    word = _CAST_TYPES.get(cast.to.this)
    if (
        word is None
        or type(cast) is not exp.Cast
        or cast.to.expressions
        or not isinstance(cast.this, exp.Literal)
    ):
        return None
    string = _plain_token(cast.this) if cast.this.is_string else None
    return None if string is None else f"{word} {string}"


# -- a statement's text with its values back in it ------------------------------------------------


def _written(token: str) -> str:
    """A token as PostgreSQL text writes it: a typed literal as the cast a statement's tree
    renders it as."""
    value = value_of(token)
    if isinstance(value, Typed):
        cast = exp.cast(exp.Literal.string(value.text), value.type)
        return cast.sql(dialect="postgres", copy=False)
    return "'" + value.replace("'", "''") + "'" if isinstance(value, str) else token


# -- the shape ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Seen:
    """What the proof compares with of the first plan of a shape, made on its own text. Never the
    plan's own slot: the shape's slot is in the registry that slot names, which the collector does
    not see into, so the old model would be held past every rebuild (REQ-2149)."""

    tokens: tuple[str, ...]
    compared: Any


@dataclass(frozen=True)
class _Lifts:
    """Which of a shape's values are bound, each with its column's type."""

    operands: tuple[tuple[int, Operand], ...]

    def values(self, tokens: Sequence[str]) -> tuple[Bound, ...] | None:
        """``tokens``' lifted values as they are bound; None when a column does not hold one."""
        bound = [operand.bound(value_of(tokens[i])) for i, operand in self.operands]
        values = tuple(value for value in bound if value is not None)
        return values if len(values) == len(bound) else None


_PER_TEXT = "per text"
_PROVEN = "proven"

#: Set while a shape's plan is made for its proof. A refusal of it refuses no request: the request
#: is then planned, and refused where it is to be, on the text its caller sent.
_PROVING: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "provisa_shape_proof", default=False
)


def proving() -> bool:
    """Whether what is now being governed is a shape's proof, never a request's own statement."""
    return _PROVING.get()


@contextmanager
def _proof() -> Iterator[None]:
    token = _PROVING.set(True)
    try:
        yield
    finally:
        _PROVING.reset(token)


@dataclass(frozen=True)
class Lifted:
    """What a request binds in its shape's plan."""

    values: tuple[Bound, ...]
    #: The same values as the caller wrote them, for what reports the statement as sent.
    written: tuple[str, ...]
    #: How many placeholders the client's own values number, before these.
    after: int

    def numbered(self) -> dict[int, str]:
        """``written`` by the number each has in the statement, numbered after the client's."""
        return {self.after + i: text for i, text in enumerate(self.written, 1)}


class ShapeRequest:
    """One request's statement, planned by its shape."""

    def __init__(self, text: StatementText, slot: Callable[..., Any]) -> None:
        self.text = text
        self._slot = slot

    async def answer(
        self,
        *,
        own: Callable[[], Awaitable[tuple[Any, bool]]],
        analyse: Callable[[], Awaitable[dict[int, Operand]]],
        by_shape: Callable[[tuple[int, ...]], Awaitable[Any]],
        same: Callable[[Any, Any, Lifted], bool],
        compared: Callable[[Any], Any],
    ) -> tuple[Any, Lifted | None]:
        """The request's plan, and the values it binds in it; None: the plan is of its own text.

        ``own`` plans the request on its own text and says whether the plan may be kept.
        ``analyse`` gives the positions whose value decides nothing. ``by_shape`` plans, and
        keeps, the statement with the values at those positions bound. ``same``: whether that
        plan is the first one's statement with the first one's values in it, given what
        ``compared`` takes of the first one: what is kept of it until the proof."""
        shape = self._slot("shape", self.text.key())
        known = shape.cached()
        if known is None:
            return await self._first(shape, own, compared), None
        if known is _PER_TEXT:
            return (await own())[0], None
        first: _Seen | None = None
        if isinstance(known, _Seen):
            first = known
            known = await self._lifts(analyse)
            shape.keep(known)
            if known is _PER_TEXT:
                return (await own())[0], None
        assert isinstance(known, _Lifts)
        lifted = self._lifted(known, self.text.tokens)
        if lifted is None:
            return (await own())[0], None
        positions = tuple(i for i, _operand in known.operands)
        text = self.text.text(positions)
        # The values left in the text are in this key: a plan is proven for them as they are.
        proof = self._slot("proof", text, self.text.kinds(positions))
        proven = proof.cached()
        if (
            proven is None
            and first is not None
            and self._with(first.tokens).text(positions) == text
        ):
            proven = first
        if proven is None:
            return await self._first(proof, own, compared), None
        if isinstance(proven, _Seen):
            made = await self._proven(proven, known, positions, by_shape, same)
            proof.keep(_PER_TEXT if made is None else _PROVEN)
            if made is None:
                return (await own())[0], None
            return made, lifted
        if proven is _PER_TEXT:
            return (await own())[0], None
        return await by_shape(positions), lifted

    async def _first(
        self,
        slot: Any,
        own: Callable[[], Awaitable[tuple[Any, bool]]],
        compared: Callable[[Any], Any],
    ) -> Any:
        made, shared = await own()
        if shared:
            slot.keep(_Seen(self.text.tokens, compared(made)))
        return made

    async def _lifts(self, analyse: Callable[[], Awaitable[dict[int, Operand]]]) -> "_Lifts | str":
        try:
            with _proof():
                found = await analyse()
        except UntypedSource:
            raise  # REQ-1877: a broken guarantee fails the request, as it does on every surface
        except _EngineUnread as unread:
            raise unread.error  # REQ-1877: so does an engine store or URL not read, by its own error
        except Exception as exc:  # allow-ble: REQ-1877, a statement its reader refuses with its values bound is kept per text; it is planned on its own text next, where any error of its own is raised
            return self._per_text(f"it is not read with its values bound: {exc}")
        if not found:
            return self._per_text("each of its values decides its plan")
        return _Lifts(tuple(sorted(found.items())))

    async def _proven(
        self,
        first: _Seen,
        lifts: _Lifts,
        positions: tuple[int, ...],
        by_shape: Callable[[tuple[int, ...]], Awaitable[Any]],
        same: Callable[[Any, Any, Lifted], bool],
    ) -> Any:
        """The shape's plan when it is the first request's own with its values in it, else None."""
        theirs = self._lifted(lifts, first.tokens)
        if theirs is None:
            self._per_text("its first request's value is not one its column holds")
            return None
        try:
            with _proof():
                made = await by_shape(positions)
        except Exception as exc:  # allow-ble: REQ-1877, a statement refused with its values bound is kept per text; it is planned on its own text next, where any error of its own is raised
            self._per_text(f"it is refused with its values bound: {exc}")
            return None
        if same(made, first.compared, theirs):
            return made
        self._per_text("a rule or a writer read a value of it")
        return None

    def _per_text(self, why: str) -> str:
        log.info("statement kept per text: %s: %s", why, "?".join(self.text.gaps))
        return _PER_TEXT

    def _lifted(self, lifts: _Lifts, tokens: Sequence[str]) -> Lifted | None:
        values = lifts.values(tokens)
        if values is None:
            return None
        written = tuple(_written(tokens[i]) for i, _operand in lifts.operands)
        return Lifted(values, written, self.text.placeholders)

    def _with(self, tokens: tuple[str, ...]) -> StatementText:
        return dataclasses.replace(self.text, tokens=tokens)


def now(answer: Awaitable[Any]) -> Any:
    """``answer`` for a surface on a thread of its own, whose steps await nothing."""
    running = answer.__await__()
    try:
        next(running)
    except StopIteration as done:
        return done.value
    raise AssertionError("a step of a synchronous surface waited")
