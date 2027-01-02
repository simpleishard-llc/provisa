# Copyright (c) 2026 Kenneth Stott
# Canary: b82826e3-0439-4489-9325-c443e1e8f9ab
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The freshness contract a command declares, so that a table may be judged fresh by it (REQ-858).

Such a command only reads. It takes one text argument, the table it is asked about
(``source_id.schema.table``), and returns, within the call, one row of one value: a version token
Provisa keeps beside each build and compares, never interprets. With the contract the command
declares how often it may be called, how long one call may take, and the role it is called as.
"""

# Requirements: REQ-858

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

if TYPE_CHECKING:
    from provisa.core.models import Function, Webhook

#: How a function is carried out when it takes a relation and never a value on its own
#: (``executor.function_dispatch``): it cannot be asked about one table by name.
_TAKES_RELATIONS = frozenset({"http", "grpc"})


#: What a model holds that runs as a role it names.
RunsAsRole = Literal["command", "trigger"]


class ContractRight(Protocol):
    """Asked for each command a write stores with a contract its store did not hold, and each
    trigger that runs as a role (REQ-1003): its name, the role it runs as and which of the two it
    is. It raises where the writer may not act as that role."""

    def __call__(self, name: str, role: str, what: RunsAsRole = "command", /) -> None: ...


#: What of a stored command says nothing of what a call to it runs, or as whom.
_NOT_THE_CALL = frozenset({"id", "created_at", "updated_at", "description", "hints", "domain_id"})


class ContractNotAsked(PermissionError):
    """A write with no one to ask brought a contract, or a trigger, its store did not hold."""


class FreshnessContract(BaseModel):
    """What a command that answers for a table's freshness declares of its calls."""

    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)

    #: The least time between two calls about one table, in seconds.
    min_interval: float = Field(gt=0)
    #: The longest one call may take, in seconds. One that takes longer has failed.
    time_limit: float = Field(gt=0)
    #: The role it is called as, whoever's read asked for the answer.
    role: str = Field(min_length=1)


def check(command: "Function | Webhook") -> None:
    """Refuse, at load, a contract the command cannot keep, naming why."""
    if command.freshness_contract is None:
        return
    refused = unkept(command.name, command.freshness_contract, command.model_dump())
    if refused is not None:
        raise ValueError(refused)


def unkept(name: str, contract: FreshnessContract | None, command: Mapping[str, Any]) -> str | None:
    """Why the command ``name`` cannot keep ``contract``, or None. ``command`` is its definition as
    stored; a webhook's has no ``impl_kind`` and no ``output_columns``."""
    from provisa.core.void_command import is_void

    if contract is None:
        return None
    takes = command["arguments"]
    if command["kind"] != "query":
        reason = "it is not read-only (kind: query)"
    elif len(takes) != 1 or not _names_a_table(takes[0]):
        reason = "it does not take exactly one text argument, the table it is asked about"
    elif command.get("impl_kind") in _TAKES_RELATIONS:
        reason = "a command of its kind takes a relation, not the name of a table (use a webhook)"
    elif is_void(dict(command)):
        reason = "it returns nothing"
    else:
        return None
    return f"command {name!r} declares the freshness contract, but {reason}"


def _names_a_table(argument: Mapping[str, Any]) -> bool:
    # A webhook's argument is always a value, and its stored form says no arg_kind.
    return argument.get("arg_kind", "column_value") == "column_value" and _is_text(argument["type"])


def _is_text(declared: str) -> bool:
    from provisa.core.ir_types import is_ir_type, to_ir

    return is_ir_type(declared) and to_ir(declared) == "text"


def of(command: Mapping[str, Any]) -> FreshnessContract | None:
    """The contract a loaded command declares; None for one that declares none, as a system command
    and an agent, which have no such setting, never do."""
    held = command.get("freshness_contract")
    return None if held is None else FreshnessContract.model_validate(held)


def require_right(
    held: Mapping[str, Any] | None, stored: Mapping[str, Any], right: ContractRight | None
) -> None:
    """THE ONE RULE for storing a command that declares the contract: it will be called as the
    contract's role, so storing it is acting as that role. ``right`` is asked, unless the store
    held the command, what it runs and its contract included, exactly so (``held``, its row
    before; ``stored``, its row now). With nobody to ask (None) any other is refused, by name."""
    contract = of(stored)
    if contract is None:
        return
    if held is not None and call_of(held) == call_of(stored):
        return
    if right is None:
        raise ContractNotAsked(
            f"command {stored['name']!r} declares a freshness contract this store did not hold, "
            f"and nobody was asked whether they may have it called as role {contract.role!r}"
        )
    right(stored["name"], contract.role)


def call_of(command: Mapping[str, Any]) -> dict[str, Any]:
    """What of a stored command says what a call to it runs, and as whom."""
    return {k: v for k, v in command.items() if k not in _NOT_THE_CALL}


def refusal(
    *,
    named: str,
    probe_type: str | None,
    freshness_command: str | None,
    is_view: bool,
    change_signal: str,
    commands: Mapping[str, Mapping[str, Any]],
) -> str | None:
    """Why the table ``named`` cannot be judged by ``freshness_command``, or None. ``commands``
    are the registered commands and webhooks, by name; ``change_signal`` is the table's own, or its
    source's where it has none."""
    if probe_type != "command":
        if freshness_command is None:
            return None
        return f"{named} names a freshness command; its probe_type must be 'command'"
    if is_view:
        return f"{named} is a view: its freshness follows its inputs, not a command"
    if freshness_command is None:
        return f"{named} has probe_type 'command' and names no freshness_command"
    if change_signal not in ("probe", "ttl_probe"):
        return (
            f"{named}: change signal {change_signal!r} asks no command; with a freshness command "
            "it is 'probe' or 'ttl_probe'"
        )
    command = commands.get(freshness_command)
    if command is None:
        return f"{named}: its freshness command {freshness_command!r} is not registered"
    if of(command) is None:
        return (
            f"{named}: command {freshness_command!r} does not declare the freshness contract, so "
            "it cannot say whether the table is fresh"
        )
    return None
