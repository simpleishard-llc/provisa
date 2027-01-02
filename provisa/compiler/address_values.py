# Copyright (c) 2026 Kenneth Stott
# Canary: f7467cb1-3000-48e9-8e4d-c981be5f3300
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The addresses a write supplies, compared as addresses before it is sent (REQ-2171, REQ-2074).

An inet, a cidr and a macaddr are held as text, in which ``10.0.0.1`` comes before ``9.0.0.5`` and
is not ``10.0.0.1/32``. Write admission evaluates a check over the values a statement supplies, in
this process: here each comparison of a supplied address is given, in place of each operand, a key
whose text orders and matches as PostgreSQL orders and matches the address. A value that is not read
as PostgreSQL reads an address is :class:`AddressUnreadable`, which refuses the write. A test of an
address that is not known here is left undecided: :func:`answers` gives each answer the check may
have whichever way the test goes, and the write is refused where that decides it."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable

import sqlglot.expressions as exp

from provisa.core.ir_types import SUBTYPES, subtype_named
from provisa.transpiler.native_subtype import (
    COMPARISONS,
    OPERATORS,
    marked,
    operation_named,
    subtype_marker,
)

#: The semantics whose values are addresses: an inet and a cidr, a macaddr and a macaddr8.
_ADDRESSES = frozenset({"address", "mac"})
#: A dotted or a colon form and its mask: no netmask, no zone, no leading zero in the mask.
_NETWORK = re.compile(r"[0-9a-fA-F.:]+(/(0|[1-9][0-9]{0,2}))?")
_MAC = re.compile(
    r"[0-9a-f]{2}(?P<by>[:-])[0-9a-f]{2}((?P=by)[0-9a-f]{2}){4}(((?P=by)[0-9a-f]{2}){2})?"
    r"|[0-9a-f]{4}(\.[0-9a-f]{4}){2,3}"
    r"|[0-9a-f]{6}(?P<half>[:-])[0-9a-f]{6}"
    r"|[0-9a-f]{12}([0-9a-f]{4})?"
)
#: What reads an address as its text.
_TEXT_READERS = (
    exp.Like,
    exp.ILike,
    exp.DPipe,
    exp.Concat,
    exp.ConcatWs,
    exp.Lower,
    exp.Upper,
    exp.Length,
    exp.Left,
    exp.Right,
    exp.Substring,
    exp.StartsWith,
    exp.StrPosition,
    exp.Trim,
    exp.Reverse,
)
_TEXT_TYPES = (exp.DataType.Type.TEXT, exp.DataType.Type.VARCHAR)


class AddressUndecided(ValueError):
    """A test of a supplied address whose answer is not known before the write; its text says why."""


class AddressUnreadable(ValueError):
    """A value that is not read as an address, which PostgreSQL may take for none: whatever else the
    check says, the write is refused."""

    def __init__(self, subtype: str) -> None:
        super().__init__(f"a value it takes for one of type {subtype} is not written as one")


def is_address(subtype: str | None) -> bool:
    """Whether the values of ``subtype`` compare as addresses and not as their text."""
    return subtype is not None and SUBTYPES[subtype].semantics in _ADDRESSES


def supplied_address(value: exp.Expr, subtype: str) -> exp.Expr:
    """``value``, supplied for a column of ``subtype``, marked for :func:`addresses_keyed`."""
    return subtype_marker(value, subtype)


def _network(text: str, subtype: str) -> ipaddress.IPv4Interface | ipaddress.IPv6Interface:
    if _NETWORK.fullmatch(text) is None:
        raise AddressUnreadable(subtype)
    try:
        found = ipaddress.ip_interface(text)
    except ValueError as exc:
        raise AddressUnreadable(subtype) from exc
    if subtype == "cidr" and found.ip != found.network.network_address:
        raise AddressUnreadable(subtype)  # bits set to the right of the mask: no cidr
    return found


def _mac_digits(text: str, subtype: str) -> str:
    said = text.lower()
    digits = re.sub(r"[:.-]", "", said)
    if _MAC.fullmatch(said) is None or (subtype == "macaddr" and len(digits) != 12):
        raise AddressUnreadable(subtype)
    return digits


def _key(text: str, subtype: str) -> str:
    """A text that orders and matches as the address ``text`` does: an inet or a cidr by family,
    network, mask, then address; a MAC address by its bytes, one of six as PostgreSQL widens it."""
    if SUBTYPES[subtype].semantics == "mac":
        digits = _mac_digits(text, subtype)
        return f"mac:{digits if len(digits) == 16 else digits[:6] + 'fffe' + digits[6:]}"
    found = _network(text, subtype)
    network = found.network
    return (
        f"ip{found.version}:{int(network.network_address):032x}"
        f":{network.prefixlen:03d}:{int(found.ip):032x}"
    )


def _canonical(text: str, subtype: str) -> str:
    """The address ``text`` as PostgreSQL writes it: an inet without the mask of a single host."""
    if SUBTYPES[subtype].semantics == "mac":
        digits = _mac_digits(text, subtype)
        if subtype == "macaddr8" and len(digits) == 12:
            digits = digits[:6] + "fffe" + digits[6:]
        return ":".join(digits[i : i + 2] for i in range(0, len(digits), 2))
    found = _network(text, subtype)
    if subtype == "inet" and found.network.prefixlen == found.max_prefixlen:
        return str(found.ip)
    return found.with_prefixlen


def _bare(value: exp.Expr) -> exp.Expr:
    while isinstance(value, exp.Paren):
        value = value.this
    return value


def _text_type(of: exp.DataType) -> bool:
    """Whether ``of`` holds any text whole: a length would cut it."""
    return of.this in _TEXT_TYPES and not of.expressions


def _address_type(of: exp.DataType) -> str | None:
    named = subtype_named(of.sql(dialect="postgres"))
    return named if is_address(named) else None


def _hands_on(node: exp.Expr) -> bool:
    """Whether ``node`` gives the address it holds: in parentheses, by a choice or a cast to one."""
    if type(node) is exp.Cast:
        return _address_type(node.to) is not None
    return isinstance(node, (exp.Paren, exp.Coalesce))


def _read(value: exp.Expr, subtype: str) -> tuple[str, str] | None:
    """The text ``value``, an operand beside an address of ``subtype``, says and the subtype it is
    read by; None for a NULL. Undecided for what is no literal, no choice of literals and no cast
    of one to an address or to text."""
    value = _bare(value)
    found = marked(value)
    if found is not None:
        return _read(*found)
    if isinstance(value, exp.Null):
        return None
    if isinstance(value, exp.Literal) and value.is_string:
        return value.name, subtype
    if type(value) is exp.Cast:
        if _text_type(value.to):  # a session term, a preset: text of the column's base type
            return _read(value.this, subtype)
        named = _address_type(value.to)
        if named is not None:
            read = _read(value.this, named)
            if read is not None and read[1] != named:
                # of one address type to another: another value
                raise AddressUndecided(f"it casts a value of type {read[1]} to {named}")
            return read
    if isinstance(value, exp.Coalesce):
        reads = [_read(operand, subtype) for operand in (value.this, *value.expressions)]
        return next((read for read in reads if read is not None), None)
    raise AddressUndecided(
        f"it compares a value of type {subtype} with one that is not an address written out"
    )


def _keyed(value: exp.Expr, subtype: str) -> exp.Expr:
    read = _read(value, subtype)
    return exp.null() if read is None else exp.Literal.string(_key(*read))


def _text(value: exp.Expr, subtype: str) -> exp.Expr:
    """``value`` where its text is read: as it is, where that is how every engine holds it."""
    read = _read(value, subtype)
    if read is None:
        return exp.null()
    if read[0] != _canonical(*read):
        raise AddressUndecided(
            f"it reads the text of a value of type {subtype}, which is supplied in another "
            "spelling than the one it is held in"
        )
    return exp.Literal.string(read[0])


def _counted_from_one(value: exp.Expr | None) -> bool:
    return isinstance(value, exp.Literal) and value.is_int and int(value.name) > 0


def _reads_text(reader: exp.Expr | None) -> bool:
    """Whether ``reader`` is evaluated here over a text as PostgreSQL evaluates it: the evaluator
    takes the end of a text for a place before its first."""
    if isinstance(reader, exp.Right):
        return _counted_from_one(reader.expression)
    if isinstance(reader, exp.Substring):
        return _counted_from_one(reader.args.get("start"))
    if isinstance(reader, exp.Trim):
        return reader.args.get("position") is None  # the evaluator has no LEADING, no TRAILING
    return isinstance(reader, _TEXT_READERS) or (
        isinstance(reader, exp.Cast) and _text_type(reader.to)
    )


def _operands(node: exp.Expr) -> list[exp.Expr] | None:
    """The values ``node`` compares; None where it is no comparison decided here."""
    if isinstance(node, COMPARISONS):
        return [node.this, node.expression]
    if isinstance(node, exp.Between) and not node.args.get("symmetric"):
        return [node.this, node.args["low"], node.args["high"]]
    if isinstance(node, exp.In) and not any(
        node.args.get(part) for part in ("query", "unnest", "field")
    ):
        return [node.this, *node.expressions]
    return None


def _beside(at: exp.Expr) -> tuple[list[exp.Expr], bool]:
    """The values PostgreSQL reads as addresses for ``at``, an address, standing beside them, and
    whether what they stand in gives an address too."""
    node = at.parent
    if isinstance(node, OPERATORS):
        return [o for o in (node.this, node.args.get("expression")) if o is not None], False
    if isinstance(node, exp.Between):
        return [node.this, node.args["low"], node.args["high"]], False
    if isinstance(node, (exp.Nullif, exp.BitwiseAnd, exp.BitwiseOr)):
        return [node.this, node.expression], True
    if isinstance(node, (exp.Greatest, exp.Least, exp.Coalesce)):
        return [node.this, *node.expressions], True
    if isinstance(node, exp.Case):
        if at.arg_key == "this":
            return [branch.this for branch in node.args["ifs"]], False
        default = node.args.get("default")
        given = [branch.args["true"] for branch in node.args["ifs"]]
        return given if default is None else [*given, default], True
    if isinstance(node, (exp.Paren, exp.If)):
        return [], isinstance(node, exp.Paren) or at.arg_key == "true"
    return ([] if node is None else _operands(node) or []), False


def _readable(marker: exp.Expr, subtype: str) -> None:
    """:class:`AddressUnreadable` unless the address ``marker`` holds, and each written out where an
    address is read beside it, is one: PostgreSQL refuses one that is not, whether or not the
    answer needs it."""
    try:
        _keyed(marker, subtype)
    except AddressUndecided as exc:
        raise AddressUnreadable(subtype) from exc
    at, goes_on = marker, True
    while goes_on:
        beside, goes_on = _beside(at)
        # PostgreSQL has the operators of an inet for a cidr too, and reads an inet beside one.
        read_as = "inet" if subtype == "cidr" and isinstance(at.parent, OPERATORS) else subtype
        for value in beside:
            try:
                _keyed(value, read_as)
            except AddressUndecided:
                continue  # not written out: what it is, its own test says
        at = at.parent or at


def _decide(marker: exp.Expr, subtype: str, tree: exp.Expr) -> None:
    """Write the address ``marker`` holds as what reads it reads; :class:`AddressUndecided`, and
    nothing written, where what does is not known here."""
    node = marker
    while (above := node.parent) is not None and above is not tree and _hands_on(above):
        node = above
    reader = node.parent
    operands = None if reader is None else _operands(reader)
    if operands is not None:
        keys = [_keyed(operand, subtype) for operand in operands]
        for operand, key in zip(operands, keys, strict=True):
            operand.replace(key)
        return
    if isinstance(reader, exp.Is) and isinstance(reader.expression, exp.Null):
        node.replace(exp.null() if _read(node, subtype) is None else exp.true())
        return
    if _reads_text(reader):
        text = _text(node, subtype)
        # The evaluator gives NULL for a CONCAT_WS with one; PostgreSQL leaves it out.
        if not (isinstance(reader, exp.ConcatWs) and isinstance(text, exp.Null)):
            node.replace(text)
            return
    if isinstance(reader, exp.If):
        reader = reader.parent
    used = "it reads" if reader is None else f"it uses {operation_named(reader)} on"
    raise AddressUndecided(f"{used} a value of type {subtype}")


def addresses_keyed(check: exp.Expr) -> tuple[exp.Expr, str | None]:
    """``check`` with each supplied address in it (:func:`supplied_address`) gone: each comparison
    of one is of keys, and what tests one for NULL or reads its text has the text. An address in
    any other use is left marked, for :func:`answers`; beside the check, why the first is."""
    tree = exp.Paren(this=check.copy())  # so that the check itself may be replaced
    why: str | None = None
    for marker in list(tree.find_all(exp.Anonymous)):
        found = marked(marker)
        if found is None or marker.root() is not tree:
            continue  # no address, or one a comparison has been given the key of
        subtype = found[1]
        if not is_address(subtype):
            raise AddressUnreadable(subtype)
        try:
            _decide(marker, subtype, tree)
        except AddressUndecided as exc:
            _readable(marker, subtype)
            why = why or str(exc)
    return tree.this, why


#: An answer of a check: true, false, or None for NULL.
Answer = bool | None


def _first_given(values: list[exp.Expr], evaluated: Callable[[exp.Expr], Answer]) -> set[Answer]:
    """Each answer a COALESCE of ``values`` may give."""
    found: set[Answer] = set()
    for value in values:
        given = answers(value, evaluated)
        found |= given - {None}
        if None not in given:
            return found
    return found | {None}


def _branch_taken(case: exp.Case, evaluated: Callable[[exp.Expr], Answer]) -> set[Answer]:
    """Each answer a CASE of conditions may give."""
    found: set[Answer] = set()
    for branch in case.args["ifs"]:
        tested = answers(branch.this, evaluated)
        if True in tested:
            found |= answers(branch.args["true"], evaluated)
        if tested == {True}:
            return found
    default = case.args.get("default")
    return found | ({None} if default is None else answers(default, evaluated))


def _either(one: Answer, other: Answer, settles: bool) -> Answer:
    """An OR of two answers, which a true one ``settles``, or an AND, which a false one does."""
    if settles in (one, other):
        return settles
    return None if None in (one, other) else not settles


def answers(check: exp.Expr, evaluated: Callable[[exp.Expr], Answer]) -> set[Answer]:
    """Each answer ``check`` (:func:`addresses_keyed`) may give, a test of an address left marked in
    it, and one ``evaluated`` raises :class:`AddressUndecided` of, having any. So one that is not
    needed for the answer decides nothing, and one that is leaves more than one answer."""
    node = _bare(check)
    if not any(marked(held) for held in node.find_all(exp.Anonymous)):
        try:
            return {evaluated(node)}
        except AddressUndecided:
            return {True, False, None}
    if isinstance(node, (exp.And, exp.Or)):
        settles = isinstance(node, exp.Or)
        left, right = answers(node.this, evaluated), answers(node.expression, evaluated)
        return {_either(one, other, settles) for one in left for other in right}
    if isinstance(node, exp.Not):
        return {None if given is None else not given for given in answers(node.this, evaluated)}
    if isinstance(node, exp.Is) and (
        isinstance(node.expression, exp.Boolean)
        or isinstance(node.expression, exp.Null)
        and isinstance(_bare(node.this), (exp.Connector, exp.Not, exp.Is))  # of an answer
    ):
        sought = None if isinstance(node.expression, exp.Null) else node.expression.this
        found = not node.args.get("negate")  # IS NOT
        return {(given is sought) is found for given in answers(node.this, evaluated)}
    if isinstance(node, (exp.EQ, exp.NEQ)) and isinstance(node.expression, exp.Boolean):
        same = node.expression.this is isinstance(node, exp.EQ)
        return {None if given is None else given is same for given in answers(node.this, evaluated)}
    if isinstance(node, exp.Coalesce):
        return _first_given([node.this, *node.expressions], evaluated)
    if isinstance(node, exp.Case) and node.this is None:
        return _branch_taken(node, evaluated)
    return {True, False, None}


__all__ = [
    "AddressUndecided",
    "AddressUnreadable",
    "addresses_keyed",
    "answers",
    "is_address",
    "supplied_address",
]
