# Copyright (c) 2026 Kenneth Stott
# Canary: b15e8c07-94d2-4f6a-8a3e-0c7db2f961e4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The commands a role calls from SPARQL (REQ-2402): what a SERVICE clause names
(provisa.sparql_query.service), found by its SPARQL command binding (REQ-2168) and bound to its
arguments here. The call runs where a Cypher statement's composed call runs
(cypher_commands.put_command_rows), through the one command invocation."""

# Requirements: REQ-2402

from __future__ import annotations

from typing import Any

from provisa.sparql_query.service import CommandCall, Commands, ServiceRefused


def commands_of(state: Any, role_id: str) -> Commands:
    """The commands ``role_id`` calls in SPARQL, as the compiler asks for one."""
    from provisa.api.data.action_exec import bind_named_args, command_named
    from provisa.api.data.action_governance import contract_columns
    from provisa.core.models import queried_name
    from provisa.sparql_query.vocabulary import xsd_of

    def call(called: str, given: dict[str, Any]) -> CommandCall:
        name = command_named(state, role_id, "sparql", called)
        # Admitted first: nothing is told of a command the role may not use.
        values = list(bind_named_args(name, given, state, role_id).values())
        command = state.tracked_functions.get(name) or state.tracked_webhooks[name]
        if command["kind"] != "query":
            raise ServiceRefused(f"{called} changes data, and a SERVICE clause only reads")
        columns = contract_columns(command)
        if columns is None:
            raise ServiceRefused(
                f"{called} declares no output columns, so a SERVICE clause binds no variable to them"
            )
        return CommandCall(called, values, [(queried_name(c), xsd_of(c["type"])) for c in columns])

    return call
