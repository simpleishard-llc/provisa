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
whose text orders and matches as PostgreSQL orders and matches the address. What is not read as
PostgreSQL reads it, whatever the reason, is :class:`AddressUndecided`, which refuses the write."""

from __future__ import annotations

import ipaddress
import re

import sqlglot.expressions as exp

from provisa.core.ir_types import SUBTYPES, subtype_named
from provisa.transpiler.native_subtype import COMPARISONS, marked, subtype_marker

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
_TEXT_READERS = (exp.Like, exp.ILike, exp.DPipe, exp.Concat, exp.Lower, exp.Upper, exp.Length)
_TEXT_TYPES = (exp.DataType.Type.TEXT, exp.DataType.Type.VARCHAR)


class AddressUndecided(ValueError):
    """A check over a supplied address whose answer is not known before the write."""


def is_address(subtype: str | None) -> bool:
    """Whether the values of ``subtype`` compare as addresses and not as their text."""
    return subtype is not None and SUBTYPES[subtype].semantics in _ADDRESSES


def supplied_address(value: exp.Expr, subtype: str) -> exp.Expr:
    """``value``, supplied for a column of ``subtype``, marked for :func:`addresses_keyed`."""
    return subtype_marker(value, subtype)


def _network(text: str, subtype: str) -> ipaddress.IPv4Interface | ipaddress.IPv6Interface:
    if _NETWORK.fullmatch(text) is None:
        raise AddressUndecided(text)
    try:
        found = ipaddress.ip_interface(text)
    except ValueError as exc:
        raise AddressUndecided(text) from exc
    if subtype == "cidr" and found.ip != found.network.network_address:
        raise AddressUndecided(text)  # bits set to the right of the mask: no cidr
    return found


def _mac_digits(text: str, subtype: str) -> str:
    said = text.lower()
    digits = re.sub(r"[:.-]", "", said)
    if _MAC.fullmatch(said) is None or (subtype == "macaddr" and len(digits) != 12):
        raise AddressUndecided(text)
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
                raise AddressUndecided(named)  # of one address type to another: another value
            return read
    if isinstance(value, exp.Coalesce):
        reads = [_read(operand, subtype) for operand in (value.this, *value.expressions)]
        return next((read for read in reads if read is not None), None)
    raise AddressUndecided(value.key)


def _keyed(value: exp.Expr, subtype: str) -> exp.Expr:
    read = _read(value, subtype)
    return exp.null() if read is None else exp.Literal.string(_key(*read))


def _text(value: exp.Expr, subtype: str) -> exp.Expr:
    """``value`` where its text is read: as it is, where that is how every engine holds it."""
    read = _read(value, subtype)
    if read is None:
        return exp.null()
    if read[0] != _canonical(*read):
        raise AddressUndecided(read[0])
    return exp.Literal.string(read[0])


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


def addresses_keyed(check: exp.Expr) -> exp.Expr:
    """``check`` with each supplied address in it (:func:`supplied_address`) gone: each comparison
    of one is of keys, and what tests one for NULL or reads its text has the text. Any other use
    of one is :class:`AddressUndecided`."""
    tree = exp.Paren(this=check.copy())  # so that the check itself may be replaced
    for marker in list(tree.find_all(exp.Anonymous)):
        found = marked(marker)
        if found is None or marker.root() is not tree:
            continue  # no address, or one a comparison has been given the key of
        value, subtype = found
        if not is_address(subtype):
            raise AddressUndecided(subtype)
        node: exp.Expr = marker
        while (above := node.parent) is not None and above is not tree and _hands_on(above):
            node = above
        reader = node.parent
        operands = None if reader is None else _operands(reader)
        if operands is not None:
            for operand in operands:
                operand.replace(_keyed(operand, subtype))
        elif isinstance(reader, exp.Is) and isinstance(reader.expression, exp.Null):
            node.replace(exp.null() if _read(node, subtype) is None else exp.true())
        elif isinstance(reader, _TEXT_READERS) or (
            isinstance(reader, exp.Cast) and _text_type(reader.to)
        ):
            node.replace(_text(node, subtype))
        else:
            raise AddressUndecided(subtype)
    return tree.this


__all__ = ["AddressUndecided", "addresses_keyed", "is_address", "supplied_address"]
