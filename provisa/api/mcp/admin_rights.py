# Copyright (c) 2026 Kenneth Stott
# Canary: 3e7a91c4-58d2-4b0f-a6c3-7f1e2d9b4085
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which admin mutations, queries and REST routes a set of rights may use (REQ-2246), read from the
checks the resolvers and handlers themselves make.

There is no list of actions and their rights: a handler's own code is the list. :func:`admits`
reads that code for one set of rights and answers whether every way through it is refused by a
rights check. It follows the calls a handler makes into the checks' own modules
(``provisa.api``, ``provisa.security``), deciding the branches the rights decide and taking both
sides of every other branch, so it never runs a handler and touches no data.

It errs one way only. A check it cannot decide -- one that depends on the object named, the
domain, who owns it -- is not a refusal, so the action is offered and the check when it runs
answers, as before. An action is left out only where the handler refuses these rights whatever it
is given.
"""

# Requirements: REQ-2246

from __future__ import annotations

import ast
import enum
import functools
import importlib
import inspect
import operator
import sys
import types
from collections.abc import Callable, ItemsView, Iterator, KeysView, ValuesView
from dataclasses import dataclass, field
from typing import Any

from provisa.security.rights import PLATFORM_RIGHTS


class _Marker:
    """A value known by what it is, not by what it holds."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return f"<{self.name}>"


# Nothing is known of the value.
_UNKNOWN = _Marker("unknown")
# The signed-in person's request, the resolver's info, the identity on them and its user id: each
# is there (never None, never a deployment's unsecured caller), and nothing else is known of it.
_REQUEST = _Marker("request")
_INFO = _Marker("info")
_IDENTITY = _Marker("identity")
_USER = _Marker("user id")
_PRESENT = (_REQUEST, _INFO, _IDENTITY, _USER)
# Something that counts as true, and something that counts as false: nothing else is known of it.
_HOLDS = _Marker("true")
_EMPTY = _Marker("false")
# A mutation's answer that says it was refused or failed (``MutationResult(success=False, ...)``).
_FAILED = _Marker("failed result")


class _OneOf(_Marker):
    """One of these words, which one depending on what is asked (the right the kind named needs)."""

    def __init__(self, words: frozenset[str]) -> None:
        self.words = words
        super().__init__(f"one of {sorted(words)}")


def _either_value(values: list[Any]) -> Any:
    """What is known of a value that is any of ``values``."""
    first = values[0]
    if all(v is first or (_known(v) and _known(first) and v == first) for v in values):
        return first
    words = [w for v in values for w in (v.words if isinstance(v, _OneOf) else [v])]
    return _OneOf(frozenset(words)) if all(isinstance(w, str) for w in words) else _UNKNOWN


_NOBODY = (None,)

# How far a check is followed through the functions that make it.
_DEPTH = 8

# The modules a check is made in. A call into any other is work, not a check.
_CHECK_MODULES = ("provisa.api.", "provisa.security.")

_CONSTANTS = (str, int, float, bool, tuple, frozenset, set, list, dict, type(None))

_COMPARE: dict[type, Callable[[Any, Any], Any]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
}
_NEGATIVE = (ast.NotEq, ast.NotIn, ast.IsNot)
_BINARY: dict[type, Callable[[Any, Any], Any]] = {
    ast.BitOr: operator.or_,
    ast.BitAnd: operator.and_,
    ast.Sub: operator.sub,
    ast.Add: operator.add,
}
_BUILTINS: dict[str, Callable[..., Any]] = {
    f.__name__: f for f in (set, frozenset, tuple, list, sorted, bool, len, str)
}
# Reads of a constant that change nothing.
_READS = frozenset({"get", "keys", "values", "items", "issubset", "issuperset", "isdisjoint"})
_READS |= {"union", "intersection", "difference"}


class _Refused(Exception):
    """Every way through the call is refused; ``error``: the name of what it raises."""

    def __init__(self, error: str) -> None:
        self.error = error
        super().__init__(error)


@dataclass
class _Ways:
    """How control may leave a block: past its end, returning one of ``values``, refused, or
    (``jumps``) to its loop's next item or end."""

    falls: bool = True
    jumps: bool = False
    values: list[Any] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def refused(self) -> bool:
        return not (self.falls or self.jumps or self.values) and bool(self.errors)


@functools.cache
def _definitions(module: str) -> dict[tuple[str, int], ast.AST]:
    """The functions of a module, by name and first line (a decorated one's first decorator)."""
    source = inspect.getsource(sys.modules[module])
    found: dict[tuple[str, int], ast.AST] = {}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            line = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            found[(node.name, line)] = node
    return found


def _definition(fn: types.FunctionType) -> Any:
    """The function's own code. A handler whose code cannot be read has unknown checks, which is an
    error in how it was built or shipped, never an action to offer or withhold by guess."""
    key = (fn.__code__.co_name, fn.__code__.co_firstlineno)
    node = _definitions(fn.__module__).get(key)
    if node is None:
        raise RuntimeError(f"the code of {fn.__module__}.{fn.__qualname__} cannot be read")
    return node


def _computed(act: Callable[..., Any], *values: Any) -> Any:
    """``act`` of ``values``, or nothing known when it takes no such values: a way through the
    code that values of these kinds do not go."""
    try:
        return act(*values)
    except TypeError:
        return _UNKNOWN


def _known(value: Any) -> bool:
    if isinstance(value, _Marker):
        return False
    if isinstance(value, (tuple, list, set, frozenset)):
        return not any(isinstance(v, _Marker) for v in value)
    return True


def _constant(name: str, value: Any) -> Any:
    """A module's name as a check may read it: a function, class, module or constant as it is.
    Anything else is state that changes while the server runs, and nothing is known of it."""
    if isinstance(value, (types.FunctionType, types.ModuleType, type, enum.Enum)):
        return value
    if isinstance(value, functools.partial) or not isinstance(value, _CONSTANTS):
        return _UNKNOWN
    if isinstance(value, (list, dict, set, bool, type(None))) and not name.isupper():
        return _UNKNOWN
    return value


class _Reader:
    """Reads the checks of functions for one set of rights."""

    def __init__(self, rights: frozenset[str]) -> None:
        self.rights = rights
        self._reading: set[Any] = set()
        self._read: dict[Any, Any] = {}

    # -- functions -------------------------------------------------------------------------------

    def call(self, fn: types.FunctionType, args: list[Any], kwargs: dict[str, Any]) -> Any:
        """The value ``fn`` returns for ``args``, ``_UNKNOWN`` where it depends on more than the
        rights. Raises :class:`_Refused` when every way through it is refused."""
        env = self._bound(fn, args, kwargs)
        key = (fn, tuple(sorted((k, repr(v)) for k, v in env.items())))
        if key in self._read:
            value = self._read[key]
            if isinstance(value, _Refused):
                raise _Refused(value.error)
            return value
        if key in self._reading or len(self._reading) >= _DEPTH:
            return _UNKNOWN
        self._reading.add(key)
        try:
            value = self._body(fn, env)
        except _Refused as refused:
            self._read[key] = refused
            raise
        finally:
            self._reading.discard(key)
        self._read[key] = value
        return value

    def _bound(self, fn: types.FunctionType, args: list[Any], kwargs: dict[str, Any]) -> dict:
        code = fn.__code__
        names = code.co_varnames[: code.co_argcount + code.co_kwonlyargcount]
        env: dict[str, Any] = {name: _UNKNOWN for name in code.co_varnames}
        positional = names[: code.co_argcount]
        defaults = fn.__defaults__ or ()
        for name, value in zip(positional[len(positional) - len(defaults) :], defaults):
            env[name] = value if isinstance(value, _CONSTANTS) else _UNKNOWN
        for name, value in (fn.__kwdefaults__ or {}).items():
            env[name] = value if isinstance(value, _CONSTANTS) else _UNKNOWN
        env.update(zip(positional, args))
        if code.co_flags & inspect.CO_VARARGS:
            env[code.co_varnames[len(names)]] = args[len(positional) :]
        env.update({k: v for k, v in kwargs.items() if k in names})
        return env

    def _body(self, fn: types.FunctionType, env: dict[str, Any]) -> Any:
        ways = self._block(_definition(fn).body, env, fn.__globals__)
        if ways.refused():
            raise _Refused(ways.errors[0])
        return _either_value([*ways.values, *([None] if ways.falls else [])])

    # -- statements ------------------------------------------------------------------------------

    def _block(self, body: list[ast.stmt], env: dict, scope: dict) -> _Ways:
        ways = _Ways()
        for statement in body:
            step = self._statement(statement, env, scope)
            ways.values += step.values
            ways.errors += step.errors
            ways.jumps = ways.jumps or step.jumps
            if not step.falls:
                ways.falls = False
                break
        return ways

    def _statement(self, node: ast.stmt, env: dict, scope: dict) -> _Ways:
        try:
            return self._step(node, env, scope)
        except _Refused as refused:
            return _Ways(falls=False, errors=[refused.error])

    def _step(self, node: ast.stmt, env: dict, scope: dict) -> _Ways:
        if isinstance(node, ast.Return):
            value = None if node.value is None else self._value(node.value, env, scope)
            if value is _FAILED:
                return _Ways(falls=False, errors=["MutationResult"])
            return _Ways(falls=False, values=[value])
        if isinstance(node, ast.Raise):
            return _Ways(falls=False, errors=[_error_name(node.exc)])
        if isinstance(node, (ast.Break, ast.Continue)):
            return _Ways(falls=False, jumps=True)
        if isinstance(node, ast.If):
            return self._branches(self._truth(node.test, env, scope), node, env, scope)
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            return self._loop(node, env, scope)
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                self._value(item.context_expr, env, scope)
                if item.optional_vars is not None:
                    self._assign(item.optional_vars, _UNKNOWN, env)
            return self._block(node.body, env, scope)
        if isinstance(node, ast.Try):
            return self._try(node, env, scope)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            self._import(node, env)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            env[node.name] = _UNKNOWN
        elif isinstance(node, ast.Assign):
            value = self._value(node.value, env, scope)
            for target in node.targets:
                self._assign(target, value, env)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            self._assign(node.target, self._value(node.value, env, scope), env)
        elif isinstance(node, ast.AugAssign):
            self._value(node.value, env, scope)
            self._assign(node.target, _UNKNOWN, env)
        elif isinstance(node, ast.Expr):
            self._value(node.value, env, scope)
        elif isinstance(node, ast.Match):
            return self._either([c.body for c in node.cases] + [[]], env, scope)
        return _Ways()

    def _branches(self, truth: bool | None, node: ast.If, env: dict, scope: dict) -> _Ways:
        if truth is not None:
            return self._block(node.body if truth else node.orelse, env, scope)
        return self._either([node.body, node.orelse], env, scope)

    def _either(self, bodies: list[list[ast.stmt]], env: dict, scope: dict) -> _Ways:
        """Any of ``bodies`` may run: every way out of each, and what they leave alike."""
        together = _Ways(falls=False)
        left: list[dict] = []
        for body in bodies:
            own = dict(env)
            ways = self._block(body, own, scope)
            together.values += ways.values
            together.errors += ways.errors
            together.jumps = together.jumps or ways.jumps
            if ways.falls:
                together.falls = True
                left.append(own)
        for name in {n for own in left for n in own}:
            env[name] = _either_value([own.get(name, _UNKNOWN) for own in left])
        return together

    def _loop(self, node: ast.For | ast.AsyncFor | ast.While, env: dict, scope: dict) -> _Ways:
        if not isinstance(node, ast.While):
            over = self._value(node.iter, env, scope)
            if not isinstance(over, _Marker) and isinstance(over, (tuple, list, set, frozenset)):
                ways = _Ways()
                for item in over:
                    self._assign(node.target, item, env)
                    step = self._block(node.body, env, scope)
                    ways.values += step.values
                    ways.errors += step.errors
                    if step.jumps:
                        return ways  # what follows may not run: nothing after it is certain
                    if not step.falls:
                        ways.falls = False
                        return ways
                return ways
            self._assign(node.target, _UNKNOWN, env)
        # It may run no time at all: no refusal inside it is certain.
        ways = self._either([node.body, []], env, scope)
        ways.jumps = False
        return ways

    def _try(self, node: ast.Try, env: dict, scope: dict) -> _Ways:
        ways = self._block(node.body, env, scope)
        if ways.refused():
            handler = _handler_of(node, ways.errors[0])
            if handler is not None:
                ways = self._block(handler.body, env, scope)
        else:
            # Something else may be raised inside it, and a handler may answer that.
            for handler in node.handlers:
                answered = self._block(handler.body, dict(env), scope)
                ways.values += answered.values
                ways.errors += answered.errors
                ways.falls = ways.falls or answered.falls
                ways.jumps = ways.jumps or answered.jumps
        after = self._block(node.finalbody, env, scope)
        if after.falls:
            return ways
        return after

    def _import(self, node: ast.Import | ast.ImportFrom, env: dict) -> None:
        module = node.module if isinstance(node, ast.ImportFrom) else None
        for alias in node.names:
            name = alias.asname or alias.name.split(".")[0]
            env[name] = _UNKNOWN
            # Only a check's own modules are read, whatever is loaded: the same rights read the
            # same answer in every process.
            if module is not None and f"{module}.".startswith(_CHECK_MODULES):
                held = getattr(importlib.import_module(module), alias.name, _UNKNOWN)
                env[name] = held if held is _UNKNOWN else _constant(alias.name, held)

    def _assign(self, target: ast.expr, value: Any, env: dict) -> None:
        if isinstance(target, ast.Name):
            env[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            known = isinstance(value, (tuple, list)) and len(value) == len(target.elts)
            for i, element in enumerate(target.elts):
                self._assign(element, value[i] if known else _UNKNOWN, env)
        elif isinstance(target, ast.Starred):
            self._assign(target.value, _UNKNOWN, env)
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
            env[target.value.id] = _UNKNOWN  # changed in place

    # -- expressions -----------------------------------------------------------------------------

    def _maybe(self, node: ast.expr, env: dict, scope: dict) -> Any:
        """An expression that may not be evaluated at all: a refusal inside it is not certain."""
        try:
            return self._value(node, env, scope)
        except _Refused:
            return _UNKNOWN

    def _truth(self, node: ast.expr, env: dict, scope: dict) -> bool | None:
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            held = self._truth(node.operand, env, scope)
            return None if held is None else not held
        if isinstance(node, ast.BoolOp):
            settles = isinstance(node.op, ast.Or)
            unknown = False
            for operand in node.values:
                try:
                    held = self._truth(operand, env, scope)
                except _Refused:
                    if not unknown:
                        raise
                    held = None
                if held is settles:
                    return settles
                unknown = unknown or held is None
            return None if unknown else not settles
        value = self._value(node, env, scope)
        if value is _EMPTY:
            return False
        if value in _PRESENT or value is _HOLDS:
            return True
        return None if isinstance(value, _Marker) else bool(value)

    def _value(self, node: ast.expr, env: dict, scope: dict) -> Any:
        read = getattr(self, f"_read_{type(node).__name__}", None)
        return _UNKNOWN if read is None else read(node, env, scope)

    def _read_Constant(self, node: ast.Constant, _env: dict, _scope: dict) -> Any:
        return node.value

    def _read_Await(self, node: ast.Await, env: dict, scope: dict) -> Any:
        return self._value(node.value, env, scope)

    def _read_NamedExpr(self, node: ast.NamedExpr, env: dict, scope: dict) -> Any:
        value = self._value(node.value, env, scope)
        self._assign(node.target, value, env)
        return value

    def _read_Name(self, node: ast.Name, env: dict, scope: dict) -> Any:
        if node.id in env:
            return env[node.id]
        return _constant(node.id, scope[node.id]) if node.id in scope else _UNKNOWN

    def _read_Attribute(self, node: ast.Attribute, env: dict, scope: dict) -> Any:
        return self._attribute(self._value(node.value, env, scope), node.attr)

    def _attribute(self, held: Any, name: str) -> Any:
        if held is _IDENTITY:
            return _USER if name == "user_id" else _UNKNOWN
        if held in (_REQUEST, _INFO, _UNKNOWN):
            return {"identity": _IDENTITY, "request": _REQUEST}.get(name, _UNKNOWN)
        if isinstance(held, (types.ModuleType, type)) and hasattr(held, name):
            return _constant(name, getattr(held, name))
        if isinstance(held, enum.Enum) and name in ("value", "name"):
            return getattr(held, name)
        return _UNKNOWN

    def _read_Subscript(self, node: ast.Subscript, env: dict, scope: dict) -> Any:
        held = self._value(node.value, env, scope)
        key = self._value(node.slice, env, scope)
        if not isinstance(held, dict) or not held:
            return _UNKNOWN
        if not _known(key):
            return _either_value(list(held.values()))
        return held.get(key, _UNKNOWN)

    def _read_Tuple(self, node: Any, env: dict, scope: dict) -> Any:
        if any(isinstance(e, ast.Starred) for e in node.elts):
            return _UNKNOWN
        return [self._value(e, env, scope) for e in node.elts]

    _read_List = _read_Set = _read_Tuple

    def _read_GeneratorExp(self, node: Any, env: dict, scope: dict) -> Any:
        own = dict(env)
        values: list[Any] = []

        def over(clauses: list[ast.comprehension]) -> bool:
            if not clauses:
                values.append(self._maybe(node.elt, own, scope))
                return True
            items = self._maybe(clauses[0].iter, own, scope)
            if isinstance(items, _Marker) or not isinstance(items, (tuple, list, set, frozenset)):
                return False
            for item in items:
                self._assign(clauses[0].target, item, own)
                tests = [self._truth(test, own, scope) for test in clauses[0].ifs]
                if None in tests:
                    return False
                if all(tests) and not over(clauses[1:]):
                    return False
            return True

        return values if over(node.generators) else _UNKNOWN

    _read_ListComp = _read_SetComp = _read_GeneratorExp

    def _read_IfExp(self, node: ast.IfExp, env: dict, scope: dict) -> Any:
        truth = self._truth(node.test, env, scope)
        if truth is not None:
            return self._value(node.body if truth else node.orelse, env, scope)
        one, other = self._maybe(node.body, env, scope), self._maybe(node.orelse, env, scope)
        return _either_value([one, other])

    def _read_BoolOp(self, node: ast.BoolOp, env: dict, scope: dict) -> Any:
        settles = isinstance(node.op, ast.Or)
        value: Any = _UNKNOWN  # `and`/`or` has two operands or more, so the loop sets it
        for operand in node.values:
            value = self._value(operand, env, scope)
            if isinstance(value, _Marker) and value not in _PRESENT:
                # Which operand it is cannot be known; whether it holds still may be.
                truth = self._truth(node, env, scope)
                return _UNKNOWN if truth is None else (_HOLDS if truth else _EMPTY)
            if (value in _PRESENT or bool(value)) is settles:
                return value
        return value

    def _read_UnaryOp(self, node: ast.UnaryOp, env: dict, scope: dict) -> Any:
        truth = self._truth(node, env, scope) if isinstance(node.op, ast.Not) else None
        return _UNKNOWN if truth is None else truth

    def _read_BinOp(self, node: ast.BinOp, env: dict, scope: dict) -> Any:
        left, right = (self._value(side, env, scope) for side in (node.left, node.right))
        act = _BINARY.get(type(node.op))
        if act is None or not (_known(left) and _known(right)):
            return _UNKNOWN
        if isinstance(node.op, (ast.BitOr, ast.BitAnd, ast.Sub)):
            sets = [set(v) if isinstance(v, list) else v for v in (left, right)]
            if not all(isinstance(v, (set, frozenset)) for v in sets):
                return _UNKNOWN
            return act(*sets)
        return act(left, right) if type(left) is type(right) else _UNKNOWN

    def _read_Compare(self, node: ast.Compare, env: dict, scope: dict) -> Any:
        left = self._value(node.left, env, scope)
        right = self._value(node.comparators[0], env, scope)
        op = node.ops[0]
        if len(node.ops) > 1:
            return _UNKNOWN
        if left in _PRESENT:
            # Somebody is there: never None.
            others = right if isinstance(op, (ast.In, ast.NotIn)) else [right]
            if isinstance(others, (tuple, list, set, frozenset)) and all(
                o in _NOBODY for o in others
            ):
                return isinstance(op, _NEGATIVE)
            return _UNKNOWN
        if isinstance(left, _OneOf) and isinstance(op, (ast.In, ast.NotIn)) and _known(right):
            among = {word in right for word in left.words}
            return _UNKNOWN if len(among) > 1 else among.pop() is isinstance(op, ast.In)
        if not (_known(left) and _known(right)):
            return _UNKNOWN
        if isinstance(op, (ast.Is, ast.IsNot)) and None not in (left, right):
            return _UNKNOWN
        return _computed(_COMPARE[type(op)], left, right)

    # -- calls -----------------------------------------------------------------------------------

    def _read_Call(self, node: ast.Call, env: dict, scope: dict) -> Any:
        if isinstance(node.func, ast.Name) and not (node.func.id in env or node.func.id in scope):
            return self._builtin(node, env, scope)
        if isinstance(node.func, ast.Attribute):
            held = self._value(node.func.value, env, scope)
            fn = self._attribute(held, node.func.attr)
        else:
            held, fn = _UNKNOWN, self._value(node.func, env, scope)
        args: list[Any] = []
        spread = any(k.arg is None for k in node.keywords)
        for a in node.args:
            value = self._value(a.value if isinstance(a, ast.Starred) else a, env, scope)
            if not isinstance(a, ast.Starred):
                args.append(value)
            elif isinstance(value, (tuple, list)):
                args += value
            else:
                spread = True
        kwargs = {k.arg: self._value(k.value, env, scope) for k in node.keywords if k.arg}
        if isinstance(fn, type):
            failed = fn.__name__ == "MutationResult" and kwargs.get("success") is False
            return _FAILED if failed else _UNKNOWN
        if isinstance(fn, types.FunctionType):
            return _UNKNOWN if spread else self._function(fn, args, kwargs)
        if isinstance(node.func, ast.Attribute):
            if node.func.attr not in _READS and isinstance(node.func.value, ast.Name):
                if isinstance(held, (list, set, dict)):
                    env[node.func.value.id] = _UNKNOWN  # changed in place
            return self._method(held, node.func.attr, args)
        return _UNKNOWN

    def _function(self, fn: types.FunctionType, args: list[Any], kwargs: dict[str, Any]) -> Any:
        fn = inspect.unwrap(fn)
        known = _GATES.get((fn.__module__, fn.__name__))
        if known is not None:
            return known(self, *args, **kwargs)
        # A lambda raises nothing itself: it is a value to hand on, never a check.
        if not fn.__module__.startswith(_CHECK_MODULES) or fn.__name__ == "<lambda>":
            return _UNKNOWN
        return self.call(fn, args, kwargs)

    def _method(self, held: Any, name: str, args: list[Any]) -> Any:
        if held in (_REQUEST, _INFO, _UNKNOWN) and name == "get" and args[:1] == ["request"]:
            return _REQUEST
        if name not in _READS or not _known(held) or not isinstance(held, _CONSTANTS):
            return _UNKNOWN
        if not all(_known(a) for a in args):
            return _UNKNOWN
        value = _computed(getattr(held, name), *args)
        return list(value) if isinstance(value, (KeysView, ValuesView, ItemsView)) else value

    def _builtin(self, node: ast.Call, env: dict, scope: dict) -> Any:
        name = node.func.id if isinstance(node.func, ast.Name) else ""
        args = [self._value(a, env, scope) for a in node.args]
        if name == "getattr" and len(args) >= 2 and isinstance(args[1], str):
            return self._attribute(args[0], args[1])
        if name in ("any", "all") and len(args) == 1 and isinstance(args[0], (list, tuple)):
            settles = name == "any"
            held = [None if isinstance(v, _Marker) else bool(v) for v in args[0]]
            if settles in held:
                return settles
            return _UNKNOWN if None in held else not settles
        if name in _BUILTINS and not node.keywords and all(_known(a) for a in args):
            return _computed(_BUILTINS[name], *args)
        return _UNKNOWN


def _error_name(raised: ast.expr | None) -> str:
    """The name of what a ``raise`` raises (a bare one: what is being handled)."""
    target = raised.func if isinstance(raised, ast.Call) else raised
    if isinstance(target, ast.Name):
        return target.id
    return target.attr if isinstance(target, ast.Attribute) else "Exception"


def _handler_of(node: ast.Try, error: str) -> ast.ExceptHandler | None:
    """The handler that answers a refusal raised as ``error``."""
    for handler in node.handlers:
        if handler.type is None:
            return handler
        names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        if {_error_name(n) for n in names} & {error, "Exception", "BaseException"}:
            return handler
    return None


# -- the checks every other check is made of --------------------------------------------------------


def _held(reader: _Reader, *_args: Any, **_kwargs: Any) -> frozenset[str]:
    return reader.rights


def _holds(reader: _Reader, _asked: Any, capability: Any, *_args: Any, **_kwargs: Any) -> Any:
    words = capability.words if isinstance(capability, _OneOf) else {capability}
    held = {word in reader.rights for word in words if isinstance(word, str)}
    return held.pop() if len(held) == 1 else _UNKNOWN


def _needs(error: str) -> Callable[..., None]:
    def check(reader: _Reader, asked: Any, capability: Any, *args: Any, **kwargs: Any) -> None:
        if _holds(reader, asked, capability) is False:
            raise _Refused(error)

    return check


def _domain_refusal(
    reader: _Reader, _identity: Any, _state: Any, rights: Any, *_args: Any, **_kwargs: Any
) -> Any:
    """``right_domain_refusal``: refused holding none of the rights; else the domains decide."""
    wanted = (rights,) if isinstance(rights, str) else rights
    if isinstance(wanted, _Marker) or not _known(wanted) or set(wanted) & reader.rights:
        return _UNKNOWN
    return "Missing capability"


def _reach(reader: _Reader, _identity: Any, _state: Any, right: Any) -> Any:
    return frozenset() if isinstance(right, str) and right not in reader.rights else _UNKNOWN


_CAPABILITIES = "provisa.api.admin.capabilities"
_PLATFORM_GUARD = "provisa.api.admin._platform_guard"
_GATES: dict[tuple[str, str], Callable[..., Any]] = {
    (_CAPABILITIES, "_identity_from_info"): lambda *_a, **_k: _IDENTITY,
    (_CAPABILITIES, "_resolved_capabilities"): _held,
    (_CAPABILITIES, "env_gate_capabilities"): _held,
    (_CAPABILITIES, "env_gate_capabilities_for"): _held,
    (_CAPABILITIES, "require_capability"): _needs("PermissionError"),
    (_CAPABILITIES, "require_capability_request"): _needs("ApiError"),
    (_CAPABILITIES, "has_capability"): _holds,
    (_CAPABILITIES, "has_capability_request"): _holds,
    ("provisa.api.admin.environments_router", "_assigned_in"): _held,
    (_CAPABILITIES, "right_domain_refusal"): _domain_refusal,
    (_CAPABILITIES, "right_reach"): _reach,
    # A signed-in person is asked about, never the caller of a deployment with no sign-in.
    (_PLATFORM_GUARD, "is_unsecured_user"): lambda *_a, **_k: False,
    (_PLATFORM_GUARD, "is_unsecured"): lambda *_a, **_k: False,
    (_PLATFORM_GUARD, "is_anonymous"): lambda *_a, **_k: False,
    (_PLATFORM_GUARD, "request_identity"): lambda *_a, **_k: _IDENTITY,
    (_CAPABILITIES, "no_rights_asked"): lambda *_a, **_k: False,
    (_PLATFORM_GUARD, "platform_rights"): lambda reader, *_a, **_k: reader.rights & PLATFORM_RIGHTS,
}


def check_gates() -> None:
    """Refuse a build in which a check named here is gone: every action resting on it would read
    as open to everyone."""
    for module, name in _GATES:
        if not isinstance(getattr(importlib.import_module(module), name, None), types.FunctionType):
            raise RuntimeError(f"the rights check {module}.{name} does not exist")


# -- the actions --------------------------------------------------------------------------------


def _asked(fn: types.FunctionType) -> dict[str, Any]:
    """What a handler is given: the signed-in person's request or info, and arguments that may be
    anything, one it has a default for included."""
    given: dict[str, Any] = dict.fromkeys(inspect.signature(fn).parameters, _UNKNOWN)
    for name, param in inspect.signature(fn).parameters.items():
        kind = str(param.annotation)
        if name == "info":
            given[name] = _INFO
        elif name == "request" and "Request" in kind:
            given[name] = _REQUEST
    return given


def _admits(reader: _Reader, fn: Any) -> bool:
    fn = inspect.unwrap(fn)
    try:
        reader.call(fn, [], _asked(fn))
    except _Refused:
        return False
    return True


def _dependencies(dependant: Any) -> Iterator[Any]:
    for sub in dependant.dependencies:
        if isinstance(sub.call, types.FunctionType):
            yield sub.call
        yield from _dependencies(sub)


@functools.lru_cache(maxsize=64)
def fields_of(kind: str, rights: frozenset[str]) -> frozenset[str]:
    """The admin schema's root fields of ``kind`` ("query" or "mutation") ``rights`` may use."""
    from provisa.api.mcp.admin_api import root_fields

    check_gates()
    reader = _Reader(rights)
    return frozenset(
        name
        for name, f in root_fields(kind).items()
        if _admits(reader, f.extensions["strawberry-definition"].base_resolver.wrapped_func)
    )


@functools.lru_cache(maxsize=64)
def routes_of(app: Any, rights: frozenset[str]) -> frozenset[tuple[str, str]]:
    """The admin REST routes of ``app`` ``rights`` may use, each its method and path."""
    from provisa.api.mcp.admin_api import action_routes

    check_gates()
    reader = _Reader(rights)
    return frozenset(
        (method, route.path)
        for method, route in action_routes(app)
        if all(_admits(reader, fn) for fn in (*_dependencies(route.dependant), route.endpoint))
    )
