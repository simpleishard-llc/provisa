# Copyright (c) 2026 Kenneth Stott
# Canary: bf73ea72-367a-421c-b5ac-431c446665f6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an agent offers the person using it (REQ-2465).

An agent narrows and never widens. It is offered only to a person entitled to it, within the roles
it is granted to (REQ-2219), and what it names is offered only as far as the person's own rights reach: a command or a domain they may not use is
left out and they are offered the rest.
"""

# Requirements: REQ-2465

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Reach:
    """What the person asking may use, by the rules that hold everywhere else."""

    #: Whether they are entitled to an agent, by its row (entitlements.runtime.reaches_agent).
    agent: Callable[[Mapping[str, Any]], bool]
    domain: Callable[[str], bool]
    command: Callable[[str], bool]


def granted(agent: Mapping[str, Any], roles: Iterable[str]) -> bool:
    """Whether one of ``roles`` is granted the use of ``agent``."""
    return not set(roles).isdisjoint(agent["roles"])


def offered(agent: Mapping[str, Any], reach: Reach) -> dict[str, Any] | None:
    """``agent`` as the person of ``reach`` is offered it, or None when they are not entitled to it.

    Its instructions, skills and roles are its owners' to read and are not part of the offer."""
    if not reach.agent(agent):
        return None
    return {
        "name": agent["name"],
        "domain_id": agent["domain_id"],
        "purpose": agent["purpose"],
        "domains": [d for d in (agent["domain_id"], *agent["other_domains"]) if reach.domain(d)],
        "commands": [c for c in agent["commands"] if reach.command(c)],
        "opening_message": agent["opening_message"],
        "suggested_questions": list(agent["suggested_questions"]),
        "chat_page": agent["chat_page"],
    }
