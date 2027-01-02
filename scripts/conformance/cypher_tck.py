# Copyright (c) 2026 Kenneth Stott
# Canary: 4e9c1a73-2d58-4b06-8f21-7a3c5e9d1b84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The openCypher TCK against Provisa's Cypher over HTTP (REQ-2167).

Reads the TCK's feature files (fetched at a pinned tag, never vendored), runs each scenario's query
against ``POST /data/cypher`` and compares its answer with the scenario's expectation. Writes:

* a JSON document -- suite, version, totals, pass rate and every failing scenario with its reason
  -- uploaded as the run's ``conformance-cypher.json``, and read by
  scripts/conformance/fill_docs.py into docs/conformance/cypher.md;
* the same as Markdown, for the job summary.

A scenario whose setup builds a graph (``having executed`` a CREATE, a named graph) runs its
setup and its query in one Bolt session (cypher_tck_bolt), a named graph's setup being its CREATE
script from the TCK's graphs directory; one that declares a test procedure has the procedure
declared as a command of the fixture model (cypher_tck_procedures) and calls it. Without a Bolt
session such a setup cannot run: a Provisa graph's labels and relationship types are the model's,
fixed when it is declared, not created by a statement. Every other scenario passes or fails; a
failure is data. An error the scenario expects (a SyntaxError, a TypeError, ...) passes when the query is
refused; the error's type is not compared, since Provisa names its own. A scenario run in a Bolt
session has its side effects (``the side effects should be``, ``no side effects``) compared
exactly with the side effects of its query as the TCK defines them: the difference between the
TCK's observation queries run before and after it in the same session (cypher_tck_bolt.effects),
not a summary's counters, which count what was written rather than what changed.

Log lines (by_design.log_lines), printed to stdout after the files are written, so the result is
readable from the job log without the artifact; names escape backslash, newline, CR and colon with
a backslash:

    CONFORMANCE-COUNTS surface=<surface> passed=<n> by_design=<n> documented_limit=<n> failed=<n> total=<n>
    CONFORMANCE-GROUP <group name>                  (one per skipped-by-design group)
    CONFORMANCE-FAILURE <feature> :: <scenario>     (one per failed case)

The exit status is non-zero only when the suite did not run (no scenario passed or failed), or
when the run passed its deadline.

Progress and timings go to stderr: a line every PROGRESS_EVERY scenarios, one for each scenario
slower than SLOW_SECONDS, a ``::warning::`` for a scenario still running after STALL_SECONDS, and
at the end the time each kind of scenario took and the slowest ones. CONFORMANCE_DEADLINE_SECONDS
bounds the run inside its step's timeout: past it the runner stops, names the scenario in progress
in an ``::error::`` and in the Markdown, and writes no JSON, since an unfinished run has no score.

Usage: cypher_tck.py <features dir> <version> <base url> <role> <out.json> <out.md>
"""

# Requirements: REQ-2167

from __future__ import annotations

import fnmatch
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import by_design
import cypher_tck_bolt as bolt
import cypher_tck_procedures as procedures

# --- the feature files -------------------------------------------------------------------------


@dataclass
class Step:
    keyword: str
    text: str
    doc: str | None = None
    table: list[list[str]] | None = None


@dataclass
class Scenario:
    feature: str
    name: str
    steps: list[Step] = field(default_factory=list)


_STEP = re.compile(r"^\s*(Given|When|Then|And|But)\s+(.*?)\s*:?\s*$")


#: Gherkin's escapes in a table cell: \\ for a backslash, \| for a bar, \n for a newline.
_CELL_ESCAPES = {"\\": "\\", "|": "|", "n": "\n"}


def _cells(line: str) -> list[str]:
    inner = line.strip()[1:-1]
    cells, cur, quote = [], [], None
    chars = iter(inner)
    for ch in chars:
        if ch == "\\":
            # A cell's own escape, undone before the value is read (a Cypher string's escapes
            # are tck_value's): \\\\ in a cell is the two characters \\ of the value's text.
            nxt = next(chars, "")
            cur.append(_CELL_ESCAPES.get(nxt, ch + nxt))
            continue
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
            cur.append(ch)
        elif ch == "|":
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    cells.append("".join(cur).strip())
    return cells


def parse_feature(path: Path) -> list[Scenario]:
    lines = path.read_text().splitlines()
    feature = ""
    out: list[Scenario] = []
    outline: Scenario | None = None
    current: Scenario | None = None
    current_steps: list[Step] = []
    i = 0
    while i < len(lines):
        raw = lines[i]
        line = raw.strip()
        if line.startswith("Feature:"):
            feature = line[len("Feature:") :].strip()
        elif line.startswith("Scenario Outline:") or line.startswith("Scenario:"):
            name = line.split(":", 1)[1].strip()
            current = Scenario(feature, name)
            if line.startswith("Scenario Outline:"):
                outline, current = current, None
                current_steps = outline.steps
            else:
                outline = None
                out.append(current)
                current_steps = current.steps
        elif line.startswith("Examples:"):
            i += 1
            rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            assert outline is not None
            header, *values = rows
            for n, row in enumerate(values):
                bound = dict(zip(header, row, strict=True))

                def put(text: str | None, bound=bound) -> str | None:
                    if text is None:
                        return None
                    for k, v in bound.items():
                        text = text.replace(f"<{k}>", v)
                    return text

                out.append(
                    Scenario(
                        feature,
                        f"{outline.name} #{n + 1}",
                        [
                            Step(
                                s.keyword,
                                put(s.text) or "",
                                put(s.doc),
                                [[put(c) or "" for c in r] for r in s.table] if s.table else None,
                            )
                            for s in outline.steps
                        ],
                    )
                )
            continue
        elif (m := _STEP.match(raw)) and (current is not None or outline is not None):
            step = Step(m.group(1), m.group(2))
            if i + 1 < len(lines) and lines[i + 1].strip() == '"""':
                i += 2
                doc: list[str] = []
                while lines[i].strip() != '"""':
                    doc.append(lines[i])
                    i += 1
                step.doc = "\n".join(doc).strip()
            elif i + 1 < len(lines) and lines[i + 1].strip().startswith("|"):
                rows = []
                while i + 1 < len(lines) and lines[i + 1].strip().startswith("|"):
                    i += 1
                    rows.append(_cells(lines[i]))
                step.table = rows
            current_steps.append(step)
        i += 1
    return out


# --- TCK values --------------------------------------------------------------------------------


class _Value:
    """A reader of the TCK's value notation: Cypher literals, nodes, relationships and paths."""

    def __init__(self, text: str) -> None:
        self.s = text
        self.i = 0

    def ws(self) -> None:
        while self.i < len(self.s) and self.s[self.i].isspace():
            self.i += 1

    def peek(self) -> str:
        self.ws()
        return self.s[self.i] if self.i < len(self.s) else ""

    def eat(self, ch: str) -> None:
        if self.peek() != ch:
            raise ValueError(f"expected {ch!r} at {self.i} in {self.s!r}")
        self.i += 1

    def read(self) -> Any:
        ch = self.peek()
        if ch == "[":
            return self._list_or_relationship()
        if ch == "{":
            return self._map()
        if ch == "(":
            return ("node", self._element(")"))
        if ch == "<":
            # A path: to the > after its last node, outside any (, [ or { (an arrow's > is in
            # none, but follows a ] or -, never a node's closing ")").
            self.i += 1
            start = self.i
            depth = 0
            while True:
                c = self.s[self.i]
                if c in "([{":
                    depth += 1
                elif c in ")]}":
                    depth -= 1
                elif c == ">" and depth == 0 and self.s[start : self.i].rstrip().endswith(")"):
                    break
                self.i += 1
            self.i += 1
            return ("path", self.s[start : self.i - 1])
        if ch in "'\"":
            return self._string(ch)
        # A number (1e-305 and .5 included) before a word, or the word's e reads as the number's.
        word = re.match(
            r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?(?![A-Za-z_])|-?[A-Za-z0-9_.+]+",
            self.s[self.i :],
        )
        if word is None:
            raise ValueError(f"unreadable value at {self.i} in {self.s!r}")
        tok = word.group(0)
        self.i += len(tok)
        low = tok.lower()
        if low == "null":
            return None
        if low in ("true", "false"):
            return low == "true"
        if low in ("nan",):
            return math.nan
        if low in ("inf", "infinity"):
            return math.inf
        if low in ("-inf", "-infinity"):
            return -math.inf
        if re.fullmatch(r"-?\d+", tok):
            return int(tok)
        if re.fullmatch(r"-?0x[0-9a-fA-F]+", tok):
            return int(tok, 16)
        return float(tok)

    def _string(self, quote: str) -> str:
        self.i += 1
        out = []
        while self.s[self.i] != quote:
            if self.s[self.i] == "\\":
                self.i += 1
                code = self.s[self.i]
                if code in "uU":
                    width = 4 if code == "u" else 8
                    out.append(chr(int(self.s[self.i + 1 : self.i + 1 + width], 16)))
                    self.i += width
                else:
                    escapes = {"n": "\n", "t": "\t", "b": "\b", "f": "\f", "r": "\r"}
                    out.append(escapes.get(code, code))
            else:
                out.append(self.s[self.i])
            self.i += 1
        self.i += 1
        return "".join(out)

    def _list_or_relationship(self) -> Any:
        self.eat("[")
        if self.peek() == ":":
            self.i -= 1
            return ("relationship", self._element("]"))
        items = []
        while self.peek() != "]":
            items.append(self.read())
            if self.peek() == ",":
                self.i += 1
        self.eat("]")
        return items

    def _map(self) -> dict:
        self.eat("{")
        out = {}
        while self.peek() != "}":
            key = re.match(r"\s*`?([A-Za-z_][A-Za-z0-9_]*)`?\s*:", self.s[self.i :])
            if key is None:
                raise ValueError(f"unreadable map key at {self.i} in {self.s!r}")
            self.i += key.end()
            out[key.group(1)] = self.read()
            if self.peek() == ",":
                self.i += 1
        self.eat("}")
        return out

    def _element(self, close: str) -> str:
        start = self.i
        depth = 0
        while True:
            ch = self.s[self.i]
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
                if depth == 0 and ch == close:
                    self.i += 1
                    return self.s[start : self.i]
            self.i += 1


def tck_value(text: str) -> Any:
    reader = _Value(text)
    value = reader.read()
    reader.ws()
    if reader.i != len(reader.s):
        raise ValueError(f"trailing text in {text!r}")
    return value


def _same(expected: Any, got: Any, ignore_list_order: bool) -> bool:
    if isinstance(expected, tuple):
        # A node, relationship or path: as a session's Bolt answer gives it (cypher_tck_bolt).
        kind, text = expected
        return bolt.same_element(bolt.expected_element(kind, text, tck_value), got, _same)
    if expected is None or isinstance(expected, bool):
        return got is expected or got == expected and type(got) is type(expected)
    if isinstance(expected, int):
        return type(got) is int and got == expected
    if isinstance(expected, float):
        if not isinstance(got, (int, float)) or isinstance(got, bool):
            return False
        if math.isnan(expected):
            return isinstance(got, float) and math.isnan(got)
        return math.isclose(float(got), expected, rel_tol=1e-9, abs_tol=1e-12)
    if isinstance(expected, str):
        return got == expected
    if isinstance(expected, list):
        if not isinstance(got, list) or len(got) != len(expected):
            return False
        if ignore_list_order:
            rest = list(got)
            for e in expected:
                hit = next((n for n, g in enumerate(rest) if _same(e, g, True)), None)
                if hit is None:
                    return False
                rest.pop(hit)
            return True
        return all(_same(e, g, False) for e, g in zip(expected, got, strict=True))
    if isinstance(expected, dict):
        return (
            isinstance(got, dict)
            and set(got) == set(expected)
            and all(_same(v, got[k], ignore_list_order) for k, v in expected.items())
        )
    return False


# --- running a scenario ------------------------------------------------------------------------

#: A setup that builds a graph: Provisa's graph is the model's, so the scenario cannot run --
#: unless a Bolt session is configured, in which a setup's statements (or a named graph's script)
#: build the session's own graph (REQ-2167, amended 2026-10-27).
_NOT_RUN = (("having executed", "builds its graph with a statement"),)

#: What a session scenario's outcome is marked with, for its adapted group (by_design/cypher.yaml).
IN_A_SESSION = "[in a session]"
EMPTY_GRAPH = "[in a session, empty graph]"
NAMED_GRAPH = "[in a session, named graph]"
#: What a scenario whose test procedure became a command is marked with, before a session's mark.
AS_A_COMMAND = "[procedure as a command]"

_PROCEDURE = "there exists a procedure "
_NAMED = re.compile(r"^the ([\w-]+) graph$")

#: The TCK's graphs directory, beside its features (main sets it): a named graph's CREATE script
#: is graphs/<name>/<name>.cypher.
_GRAPHS: dict[str, Path] = {}


def named_graph(text: str) -> str | None:
    """The CREATE script of the named graph a ``the <name> graph`` step names, as a session runs
    it (its closing semicolon is the script's, no part of the statement); None for any other
    step."""
    m = _NAMED.match(text)
    if m is None:
        return None
    if "graphs" not in _GRAPHS:
        raise ValueError(f"no TCK graphs directory to read the {m.group(1)} graph from")
    script = _GRAPHS["graphs"] / m.group(1) / f"{m.group(1)}.cypher"
    if not script.is_file():
        raise ValueError(f"the TCK has no named graph {m.group(1)} ({script})")
    return script.read_text().strip().rstrip(";").rstrip()


def procedure(scenario: Scenario) -> procedures.Procedure | None:
    """The test procedure a scenario's setup declares, or None."""
    for step in _setup_steps(scenario):
        if step.text.startswith(_PROCEDURE):
            return procedures.parse(step.text[len(_PROCEDURE) :], step.table, tck_value)
    return None


#: A refusal of a setup's write that waits on another piece of work, named so.
_WAITS = (
    ("has one CREATE clause", "waits on step 2c (multi-CREATE)"),
    ("MERGE", "waits on step 4a landing (MERGE)"),
    ("DETACH", "waits on write form"),
    ("REMOVE", "waits on write form"),
    ("a SET must say", "waits on write form"),
    ("Cannot parse SET assignment", "waits on write form"),
)


def _setup_steps(scenario: Scenario) -> list[Step]:
    """The Given/And steps before ``executing query``: an ``And`` after it (``And the side effects
    should be``, ``And no side effects``) checks the query's answer, not its graph."""
    out: list[Step] = []
    for step in scenario.steps:
        if step.text.startswith("executing query"):
            break
        if step.keyword in ("Given", "And"):
            out.append(step)
    return out


#: The TCK's side effects (tck/README.adoc, "Side effects of executing a query").
SIDE_EFFECTS = (
    "+nodes",
    "-nodes",
    "+relationships",
    "-relationships",
    "+properties",
    "-properties",
    "+labels",
    "-labels",
)


def side_effects(expected: dict[str, int], measured: dict[str, int]) -> str | None:
    """None when a query's side effects, ``measured`` as the TCK observes them (the difference of
    its observation queries before and after the query, cypher_tck_bolt.effects), are exactly the
    ``expected`` ones (each one not named is zero); else what differs."""
    differs = [
        f"{name} {measured.get(name, 0)}, expected {expected.get(name, 0)}"
        for name in SIDE_EFFECTS
        if measured.get(name, 0) != expected.get(name, 0)
    ]
    differs += [
        f"{name}: no such side effect" for name in sorted(set(expected) - set(SIDE_EFFECTS))
    ]
    return "; ".join(differs) or None


def _session_scenario(scenario: Scenario) -> str | None:
    """How a scenario runs in a Bolt session, when one is configured: NAMED_GRAPH for a named
    TCK graph, IN_A_SESSION for a setup that builds its graph, EMPTY_GRAPH for an empty graph its
    query or control query matches (MATCH) or merges (MERGE) a pattern on (the session's graph
    alone is empty); None to run it over HTTP. A
    test procedure is the fixture model's command, called over either."""
    if not bolt.configured():
        return None
    texts = [s.text for s in _setup_steps(scenario)]
    if any(_NAMED.match(t) for t in texts):
        return NAMED_GRAPH
    if any(t.startswith("having executed") for t in texts):
        return IN_A_SESSION
    # The query and its control query: a MERGE matches its pattern before it creates it, and a
    # control query reads what the query made (Temporal4: CREATE, then MATCH (n)); on an empty
    # graph either one matches the session's graph, never the model's.
    read = "\n".join(
        s.doc or ""
        for s in scenario.steps
        if s.text.startswith(("executing query", "executing control query"))
    )
    if "an empty graph" in texts and re.search(r"\b(?:MATCH|MERGE)\b", read, re.I):
        return EMPTY_GRAPH
    return None


def _waiting(reason: str) -> str:
    for marker, waits in _WAITS:
        if marker in reason and reason.startswith(("refused (400): setup:", "refused (400):")):
            return f"{waits}: {reason}"
    return reason


@dataclass
class Outcome:
    feature: str
    scenario: str
    status: str  # passed | failed | not_run (skipped by design if a group names it, else failed)
    reason: str = ""


#: The credential every request presents (main sets it from its argument): the job user's
#: "Bearer <token>", as the instance's password auth takes it.
_CREDENTIAL: dict[str, str] = {}


def _post(base: str, role: str, query: str, params: dict) -> tuple[int, Any]:
    req = urllib.request.Request(
        f"{base}/data/cypher",
        data=json.dumps({"query": query, "variables": params}).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role, **_CREDENTIAL},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"null")


def _clear(base: str, authorization: str) -> None:
    """Empty the graph session of the principal ``authorization`` signs in: a principal has one
    graph session on every client (REQ-2176), so a scenario starts from the TCK's empty graph only
    once what earlier scenarios made in it is dropped."""
    req = urllib.request.Request(
        f"{base}/data/cypher/session", headers={"Authorization": authorization}, method="DELETE"
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        resp.read()


def _rows(body: Any) -> tuple[list[str], list[list[Any]]]:
    columns = list(body.get("columns") or [])
    rows = body.get("rows") or []
    return columns, [[r.get(c) for c in columns] if isinstance(r, dict) else r for r in rows]


def run(scenario: Scenario, base: str, role: str) -> Outcome:
    session = _session_scenario(scenario)
    setups: list[str] = []
    declared = False

    def out(status: str, reason: str = "") -> Outcome:
        marks = [AS_A_COMMAND] if declared else []
        if session is not None:
            reason = _waiting(reason) if status == "failed" else reason
            marks.append(session)
        return Outcome(scenario.feature, scenario.name, status, " ".join([reason, *marks]).strip())

    # The scenario's control query: run after its query, in the same graph session, its answer
    # what the steps after it check.
    control = next(
        (s.doc or "" for s in scenario.steps if s.text.startswith("executing control query")), None
    )

    def ask(query: str, params: dict) -> tuple[int, Any]:
        if session is None:
            asked = _post(base, role, query, params)
            if control is not None and asked[0] < 400 and isinstance(asked[1], dict):
                asked[1]["control"] = _post(base, role, control, {})
            return asked
        if control is None:
            return bolt.run(setups, query, params)
        return bolt.run(setups, query, params, control)

    _clear(base, _CREDENTIAL["Authorization"] if session is None else bolt.authorization())
    params: dict = {}
    query: str | None = None
    answer: tuple[int, Any] | None = None
    checked = False
    for step in scenario.steps:
        text = step.text
        if step.keyword == "Given" or (step.keyword == "And" and query is None):
            if text in ("an empty graph", "any graph"):
                continue
            if session is not None and text.startswith("having executed"):
                setups.append(step.doc or "")
                continue
            if session is not None and (script := named_graph(text)) is not None:
                setups.append(script)
                continue
            if text.startswith(_PROCEDURE):
                try:
                    procedures.declare(
                        procedures.parse(text[len(_PROCEDURE) :], step.table, tck_value)
                    )
                except procedures.NotACommand as exc:
                    return out("failed", f"its test procedure is no command: {exc}")
                declared = True
                continue
            if text == "parameters are" and step.table:
                params = {r[0]: tck_value(r[1]) for r in step.table}
                continue
            why = next((w for marker, w in _NOT_RUN if text.startswith(marker)), None)
            return out("not_run", f"its setup {why or 'uses a named TCK graph'}")
        if text.startswith("executing query"):
            query = step.doc or ""
            continue
        assert query is not None
        if answer is None:
            answer = ask(query, params)
        if text.startswith("executing control query"):
            status, body = answer
            if status >= 400:
                detail = (body or {}).get("detail") if isinstance(body, dict) else body
                return out("failed", f"refused ({status}): {str(detail)[:200]}")
            # An HTTP control answer is its own (status, body); a session's is its rows.
            held = body["control"]
            answer = held if isinstance(held, tuple) else (200, held)
            continue
        status, body = answer
        if "should be raised" in text:
            if status >= 400:
                return out("passed")
            return out("failed", f"expected {text.split(' should')[0][2:]}; the query ran")
        if text == "no side effects" or text.startswith("the side effects should be"):
            if session is None:
                # An HTTP answer carries no summary counters; only a Bolt run's are compared.
                continue
            if status >= 400:
                return out("failed", f"refused ({status}): {str(body)[:200]}")
            expected = {r[0]: int(r[1]) for r in step.table or []}
            differs = side_effects(expected, body["effects"])
            if differs:
                return out("failed", f"side effects differ: {differs}")
            checked = True
            continue
        if text.startswith("the result should be"):
            if status >= 400:
                detail = (body or {}).get("detail") if isinstance(body, dict) else body
                return out("failed", f"refused ({status}): {str(detail)[:200]}")
            columns, rows = _rows(body)
            if text == "the result should be empty":
                if rows:
                    return out("failed", f"{len(rows)} row(s) returned")
                checked = True
                continue
            assert step.table is not None
            header, *expected_raw = step.table
            if columns != header:
                return out("failed", f"columns {columns} != {header}")
            try:
                expected = [[tck_value(c) for c in r] for r in expected_raw]
            except ValueError as exc:
                return out("failed", f"expected value unreadable: {exc}")
            ignore = "ignoring element order" in text
            ordered = "in order" in text
            if len(rows) != len(expected):
                return out("failed", f"{len(rows)} row(s), expected {len(expected)}")
            if ordered:
                good = all(
                    all(_same(e, g, ignore) for e, g in zip(er, gr, strict=True))
                    for er, gr in zip(expected, rows, strict=True)
                )
            else:
                rest = list(rows)
                good = True
                for er in expected:
                    hit = next(
                        (
                            n
                            for n, gr in enumerate(rest)
                            if all(_same(e, g, ignore) for e, g in zip(er, gr, strict=True))
                        ),
                        None,
                    )
                    if hit is None:
                        good = False
                        break
                    rest.pop(hit)
            if good:
                checked = True
                continue
            if _below_the_microsecond(header, expected_raw) or _builds_below_the_microsecond(query):
                return out(
                    "failed", f"expects digits below the microsecond; rows differ: got {rows[:3]}"
                )
            return out("failed", f"rows differ: got {rows[:3]}")
    if checked:
        return out("passed")
    return out("failed", "the scenario states no expectation this runner reads")


_SUB_MICROSECOND = re.compile(r"\.\d{6}\d*[1-9]")


def _below_the_microsecond(header: list[str], rows: list[list[str]]) -> bool:
    """Whether an expected result writes digits below the microsecond: a fraction of a second
    past six digits, or a nanosecond count that is not a whole number of microseconds."""
    for row in rows:
        for column, cell in zip(header, row, strict=True):
            if _SUB_MICROSECOND.search(cell):
                return True
            if "nanosecond" in column.lower() and cell.lstrip("-").isdigit() and int(cell) % 1000:
                return True
    return False


#: A temporal constructor's nanosecond count, or a temporal string's fraction of a second.
_NANOSECOND_KEY = re.compile(r"\bnanosecond\s*:\s*(\d+)", re.I)
_SUB_MICROSECOND_STRING = re.compile(r"'[^']*\d:\d\d(?::\d\d)?\.\d{6}\d*[1-9][^']*'")


def _builds_below_the_microsecond(query: str) -> bool:
    """Whether a query builds temporal values that differ below the microsecond (REQ-2173,
    amended 2026-10-27, NANOSECONDS PRESENTED AS ZERO): a constructor's nanosecond count that is
    not a whole number of microseconds, or a temporal string with digits past the sixth. Held to
    microsecond precision, such values are one value, so a scenario ordering or comparing them
    expects the digits below the microsecond."""
    if any(int(n) % 1000 for n in _NANOSECOND_KEY.findall(query)):
        return True
    return bool(_SUB_MICROSECOND_STRING.search(query))


def in_running_order(scenarios: list[Scenario]) -> list[int]:
    """The scenarios' indexes in the order they run: every scenario that declares no test
    procedure first, as read, so one that calls an unknown procedure meets none; then those that
    do, each procedure's together, so the model is put once per procedure declared."""
    first: dict[Any, int] = {}
    keyed: list[tuple[int, int, int]] = []
    for n, s in enumerate(scenarios):
        try:
            proc = procedure(s)
        except procedures.NotACommand:
            proc = ("unread", n)  # its run says why, wherever it runs
        if proc is None:
            keyed.append((0, n, n))
        else:
            keyed.append((1, first.setdefault(proc, n), n))
    return [n for *_, n in sorted(keyed)]


# --- progress, timings and the deadline ------------------------------------------------------

#: A progress line every this many scenarios; a line for each scenario slower than SLOW_SECONDS;
#: a warning for one still running after STALL_SECONDS; the slowest SLOWEST in the summary.
PROGRESS_EVERY = 250
SLOW_SECONDS = 5.0
STALL_SECONDS = 120.0
SLOWEST = 15
#: How often the run checks its deadline and the scenario in progress.
POLL_SECONDS = 5.0


def _say(*lines: str) -> None:
    """Progress and timings, on stderr: stdout carries the log lines (by_design.log_lines)."""
    for line in lines:
        print(line, file=sys.stderr, flush=True)


def kind(scenario: Scenario) -> str:
    """How a scenario runs, for its timing: ``procedure`` (its test procedure declared in the
    model first), ``session`` (over Bolt) or ``http``."""
    try:
        if procedure(scenario) is not None:
            return "procedure"
    except procedures.NotACommand:
        pass
    return "http" if _session_scenario(scenario) is None else "session"


@dataclass
class Progress:
    """Where a run is: the scenario in progress and since when, and each finished one's time."""

    total: int
    started: float = field(default_factory=time.monotonic)
    done: int = 0
    current: Scenario | None = None
    current_since: float = 0.0
    timings: list[tuple[float, str, str]] = field(default_factory=list)  # seconds, kind, case

    def begin(self, scenario: Scenario) -> None:
        self.current_since = time.monotonic()
        self.current = scenario

    def end(self, scenario: Scenario, how: str) -> None:
        took = time.monotonic() - self.current_since
        self.current = None
        self.done += 1
        case = f"{scenario.feature} :: {scenario.name}"
        self.timings.append((took, how, case))
        if took >= SLOW_SECONDS:
            _say(f"slow: {took:.1f}s ({how}) {case}")
        if self.done % PROGRESS_EVERY == 0:
            _say(f"[{self.done}/{self.total}] {time.monotonic() - self.started:.0f}s elapsed")

    def in_progress(self) -> str:
        scenario = self.current
        if scenario is None:
            return "no scenario in progress"
        took = time.monotonic() - self.current_since
        return f"in progress for {took:.0f}s: {scenario.feature} :: {scenario.name}"

    def unfinished(self, deadline: float) -> str:
        return (
            f"the TCK run passed its deadline of {deadline:.0f}s with {self.done} of "
            f"{self.total} scenarios run; {self.in_progress()}"
        )

    def timing_lines(self) -> list[str]:
        lines = [f"timings: {self.done} scenarios in {time.monotonic() - self.started:.0f}s"]
        for how in sorted({h for _, h, _ in self.timings}):
            took = [t for t, h, _ in self.timings if h == how]
            lines.append(
                f"timings: {how}: {len(took)} scenarios, {sum(took):.0f}s, "
                f"{sum(took) / len(took):.2f}s each"
            )
        for took, how, case in sorted(self.timings, reverse=True)[:SLOWEST]:
            lines.append(f"timings: slowest {took:.1f}s ({how}) {case}")
        return lines


def _run_all(
    scenarios: list[Scenario],
    base: str,
    role: str,
    outcomes: list[Outcome | None],
    progress: Progress,
    failure: list[BaseException],
) -> None:
    try:
        for n in in_running_order(scenarios):
            s = scenarios[n]
            how = kind(s)
            progress.begin(s)
            try:
                outcomes[n] = run(s, base, role)
            except (OSError, ValueError, KeyError) as exc:
                outcomes[n] = Outcome(s.feature, s.name, "failed", f"runner: {exc}")
            progress.end(s, how)
    except BaseException as exc:  # re-raised on the main thread
        failure.append(exc)


def run_within(
    scenarios: list[Scenario],
    base: str,
    role: str,
    outcomes: list[Outcome | None],
    progress: Progress,
    deadline: float,
) -> bool:
    """Run every scenario into ``outcomes``; False when ``deadline`` seconds (0: none) passed
    first. The scenarios run on a daemon thread, so a scenario that never returns cannot hold the
    run past its deadline, and one running past STALL_SECONDS is named while it runs."""
    failure: list[BaseException] = []
    worker = threading.Thread(
        target=_run_all,
        args=(scenarios, base, role, outcomes, progress, failure),
        name="cypher-tck",
        daemon=True,
    )
    worker.start()
    warned: Scenario | None = None
    while worker.is_alive():
        left = deadline - (time.monotonic() - progress.started) if deadline else None
        if left is not None and left <= 0:
            return False
        worker.join(min(left, POLL_SECONDS) if left is not None else POLL_SECONDS)
        current = progress.current
        if (
            current is not None
            and current is not warned
            and time.monotonic() - progress.current_since >= STALL_SECONDS
        ):
            warned = current
            print(f"::warning::a TCK scenario is {progress.in_progress()}", flush=True)
    if failure:
        raise failure[0]
    return True


# --- the report --------------------------------------------------------------------------------


def select_scenarios(scenarios: list[Scenario], spec: str) -> list[Scenario]:
    """The scenarios of the features a comma-separated list of globs selects (REQ-2167). A glob
    matches a feature by its full name ("Merge1 - Merge node") or by its prefix before " - "
    ("Merge1"), case-sensitively. An empty spec selects every scenario; a spec that selects no
    feature is an error naming it."""
    globs = [g.strip() for g in spec.split(",") if g.strip()]
    if not spec.strip():
        return scenarios
    if not globs:
        raise ValueError(f"feature filter {spec!r} names no feature glob")
    chosen = [
        s
        for s in scenarios
        if any(
            fnmatch.fnmatchcase(s.feature, g)
            or fnmatch.fnmatchcase(s.feature.split(" - ", 1)[0], g)
            for g in globs
        )
    ]
    if not chosen:
        raise ValueError(f"feature filter {spec!r} matches no TCK feature")
    return chosen


def report(outcomes: list[Outcome], version: str, filter: str = "") -> dict:
    """The run as the conformance page reads it (REQ-2167, amended 2026-10-27 and 2026-10-28):
    each scenario is passed, skipped by design or failed. One not run, or failed, because of a
    designed limitation is skipped by design in a group that names its decision
    (by_design/cypher.yaml) and is out of the pass rate; one with no decision behind it is
    failed."""
    passed = sum(o.status == "passed" for o in outcomes)
    unmet = [
        {"feature": o.feature, "scenario": o.scenario, "reason": o.reason}
        for o in outcomes
        if o.status in ("failed", "not_run")
    ]
    declared = by_design.groups("cypher")
    failures, excluded = by_design.classify(unmet, declared)
    # A scenario run in a session is adapted: its group says what its setup became.
    adapted = by_design.adapted(
        [
            {
                "feature": o.feature,
                "scenario": o.scenario,
                "reason": o.reason,
                "outcome": o.status,
            }
            for o in outcomes
            if o.status in ("passed", "failed")
        ],
        declared,
        excluded,
    )
    doc = {
        "surface": "cypher",
        "suite": "openCypher TCK",
        "version": version,
        **by_design.outcomes(passed, excluded, failures),
        "adapted": adapted,
    }
    if filter.strip():
        doc["filter"] = filter
    return doc


def markdown(doc: dict) -> str:
    lines = [
        f"## Cypher conformance: {doc['suite']} {doc['version']}",
        "",
        *([f"Filtered to features: `{doc['filter']}`", ""] if "filter" in doc else []),
        by_design.counts_line(doc, "scenarios"),
        "",
        "### Skipped by design",
        "",
        *by_design.table(doc["by_design_groups"], requirement=True),
        "",
        *by_design.cases_lines(doc["by_design_groups"]),
        "",
        "### Adapted",
        "",
        *by_design.adapted_lines(doc["adapted"]),
        "",
        "### Failed",
        "",
        "| Feature | Scenario | Reason |",
        "| --- | --- | --- |",
        *(
            f"| {f['feature']} | {f['scenario']} | {f['reason'].replace('|', '/')} |"
            for f in doc["failures"]
        ),
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    features, version, base, role, authorization, out_json, out_md = argv
    _CREDENTIAL["Authorization"] = authorization
    # The named graphs' CREATE scripts, beside the features (tck/graphs).
    _GRAPHS["graphs"] = Path(features).resolve().parent / "graphs"
    # A Bolt session for the scenarios whose setup builds their graph (REQ-2167, amended
    # 2026-10-27): the job's Bolt endpoint and the TCK session user's token, from the job's env.
    if os.environ.get("CONFORMANCE_BOLT_URI"):
        bolt.configure(os.environ["CONFORMANCE_BOLT_URI"], os.environ["CONFORMANCE_SESSION_TOKEN"])
    # The fixture model a test procedure is declared in, as a command, and the instance's
    # org_admin that puts it (REQ-2167, amended 2026-10-27; REQ-1264).
    if os.environ.get("CONFORMANCE_MODEL"):
        procedures.configure(
            base,
            Path(os.environ["CONFORMANCE_MODEL"]),
            os.environ["CONFORMANCE_ADMIN_USER"],
            os.environ["CONFORMANCE_ADMIN_PASSWORD"],
            # Its callers: the runner's role over HTTP and the Bolt session's.
            (role, bolt.EMPTY_ROLE),
        )
    scenarios = [s for p in sorted(Path(features).rglob("*.feature")) for s in parse_feature(p)]
    # CONFORMANCE_FEATURES: comma-separated feature-name globs; empty runs the whole suite.
    spec = os.environ.get("CONFORMANCE_FEATURES", "")
    scenarios = select_scenarios(scenarios, spec)
    outcomes: list[Outcome | None] = [None] * len(scenarios)
    progress = Progress(len(scenarios))
    deadline = float(os.environ.get("CONFORMANCE_DEADLINE_SECONDS") or 0)
    if not run_within(scenarios, base, role, outcomes, progress, deadline):
        unfinished = progress.unfinished(deadline)
        print(f"::error::{unfinished}", flush=True)
        Path(out_md).write_text(
            f"## Cypher conformance: unfinished\n\n{unfinished}\n\n"
            + "\n".join(f"    {line}" for line in progress.timing_lines())
            + "\n"
        )
        _say(*progress.timing_lines())
        return 1
    _say(*progress.timing_lines())
    doc = report([o for o in outcomes if o is not None], version, spec)
    Path(out_json).write_text(json.dumps(doc, indent=2) + "\n")
    Path(out_md).write_text(markdown(doc))
    print("\n".join(by_design.log_lines(doc)), flush=True)
    if not doc["total"]:
        return 1
    # REQ-2167: at its baseline, a failed scenario fails the job.
    return 1 if by_design.baseline_failed("cypher", doc["failed"]) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
