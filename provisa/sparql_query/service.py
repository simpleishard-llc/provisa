# Copyright (c) 2026 Kenneth Stott
# Canary: 6d0f3b94-27ae-4c58-9b1d-f4a85e20c7b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A command called from SPARQL through a SERVICE clause (REQ-2402, amended 2026-12-11)::

    SERVICE <urn:provisa:command:provisa.shortest_path> {
      [] provisa:start_label "Customer" ; provisa:start_key "1" ;
         provisa:end_label "Product" ; provisa:end_key "7"
    }

The IRI names the command by its SPARQL command binding, and each triple gives one argument, a
literal, by name (``provisa:`` is declared for every query, as <urn:provisa:>). The clause answers the
command's rows: each declared output column binds the variable of its own name (``?step``). No
other service is called, and SILENT, which would hide a refusal, is refused.
"""

# Requirements: REQ-2402

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, NoReturn
from urllib.parse import unquote

from rdflib import BNode, Literal, URIRef
from rdflib.plugins.sparql.algebra import traverse, triples
from rdflib.plugins.sparql.parser import ServiceGraphPattern
from rdflib.plugins.sparql.parserutils import CompValue

from provisa.gql.translator_types import CypherTranslateError

COMMAND_NAMESPACE = "urn:provisa:command:"
ARGUMENT_NAMESPACE = "urn:provisa:"
ARGUMENT_PREFIXES = {"provisa": ARGUMENT_NAMESPACE}


def _never_evaluated(clause: Any, ctx: Any) -> NoReturn:
    raise NotImplementedError("a SERVICE clause is compiled, never evaluated by rdflib")


# rdflib keeps a SERVICE clause's source text to send to its endpoint, and finds it by scanning the
# whole query, where the scan takes the # of an IRI (or of a string) for a comment: a clause on one
# line with ``PREFIX p: <http://host/vocab#>`` was not found, and the query refused as no SPARQL. No
# clause is ever sent here. A clause with an evaluation function is parsed without the scan.
ServiceGraphPattern.setEvalFn(_never_evaluated)


class ServiceRefused(CypherTranslateError):
    """A SERVICE clause that is no call of a command; the message names why."""


@dataclass(frozen=True)
class CommandCall:
    """A command bound to the arguments a SERVICE clause gives it: its SPARQL name, a value for
    each argument it declares, in order, and its output columns (name, xsd datatype)."""

    name: str
    values: list[Any]
    columns: list[tuple[str, str]]

    @property
    def iri(self) -> str:
        return f"<{COMMAND_NAMESPACE}{self.name}>"


#: A command's SPARQL name and the arguments given by name -> its call, or its refusal.
Commands = Callable[[str, dict[str, Any]], CommandCall]


def _value(argument: str, term: Any) -> Any:
    """An argument's literal as a command takes it: a boolean or number as itself, any other as
    its text."""
    if not isinstance(term, Literal):
        raise ServiceRefused(f"The argument provisa:{argument} of a SERVICE takes a literal value")
    value = term.toPython()
    if isinstance(value, Decimal):
        return float(value)
    return value if isinstance(value, bool | int | float) else str(term)


def _arguments(service: CompValue) -> dict[str, Any]:
    """The arguments the clause's triples give, by name."""
    parts = service.graph.part or []
    if any(part.name != "TriplesBlock" for part in parts):
        raise ServiceRefused(
            f"SERVICE <{service.term}> holds its arguments alone: [] provisa:ARGUMENT value ; ..."
        )
    given: dict[str, Any] = {}
    for s, p, o in (triple for part in parts for triple in triples(part.triples)):
        if not isinstance(s, BNode):
            raise ServiceRefused(
                f"SERVICE <{service.term}>: write its arguments as [] provisa:ARGUMENT value ; ..."
            )
        if not isinstance(p, URIRef) or not str(p).startswith(ARGUMENT_NAMESPACE):
            raise ServiceRefused(
                f"SERVICE <{service.term}>: {p.n3()} names no argument; write provisa:ARGUMENT"
            )
        name = unquote(str(p).removeprefix(ARGUMENT_NAMESPACE))
        if name in given:
            raise ServiceRefused(f"SERVICE <{service.term}>: provisa:{name} is given twice")
        given[name] = _value(name, o)
    return given


def _call(service: CompValue, commands: Commands) -> CommandCall:
    iri = str(service.term)
    if not isinstance(service.term, URIRef) or not iri.startswith(COMMAND_NAMESPACE):
        raise ServiceRefused(
            f"SERVICE {service.term.n3()} is not supported; a SERVICE calls a command, "
            f"<{COMMAND_NAMESPACE}NAME>"
        )
    if service.silent:
        raise ServiceRefused(f"SERVICE SILENT <{iri}> is not supported: a refusal is never hidden")
    return commands(unquote(iri.removeprefix(COMMAND_NAMESPACE)), _arguments(service))


def put_calls(algebra: CompValue, commands: Commands) -> list[str]:
    """Replace each SERVICE clause of ``algebra`` with the command call it is, and answer the
    columns the calls bind, in order."""
    columns: list[str] = []

    def put(node: Any) -> CompValue | None:
        if not isinstance(node, CompValue) or node.name != "ServiceGraphPattern":
            return None
        call = _call(node, commands)
        columns.extend(name for name, _ in call.columns)
        return CompValue("CommandCall", call=call)

    traverse(algebra, visitPre=put)
    return list(dict.fromkeys(columns))
