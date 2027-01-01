# Copyright (c) 2026 Kenneth Stott
# Canary: a94e6b17-0c3d-4f58-8b21-7d60e5f1c9b4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent's skill (REQ-2465): a folder in the Agent Skills format, kept in the agent's definition.

The folder's files are kept as they are written, each under its path in the folder, so that one is
taken from and given back to any other tool that reads the format, and so that it is versioned,
promoted and shown before an import with the agent it belongs to. ``SKILL.md`` is required: its
front matter names the skill, as the folder is named, and says when to use it.

This module imports nothing of Provisa: ``core.models`` imports it.
"""

# Requirements: REQ-2465

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, model_validator

SKILL_FILE = "SKILL.md"

# The format's own limits (agentskills.io/specification).
_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_NAME_MAX = 64
_DESCRIPTION_MAX = 1024
_FRONT_MATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def _front_matter(text: str) -> dict[str, Any]:
    found = _FRONT_MATTER.match(text)
    if found is None:
        raise ValueError(f"{SKILL_FILE} does not begin with front matter between two lines of ---")
    try:
        held = yaml.safe_load(found[1])
    except yaml.YAMLError as exc:
        raise ValueError(f"the front matter of {SKILL_FILE} is not YAML: {exc}") from exc
    if not isinstance(held, dict):
        raise ValueError(f"the front matter of {SKILL_FILE} names no name and no description")
    return held


def _inside(path: str) -> bool:
    """Whether ``path`` is a plain path below the skill's folder."""
    return (
        bool(path)
        and "\\" not in path
        and not path.startswith("/")
        and str(PurePosixPath(path)) == path
        and ".." not in PurePosixPath(path).parts
        and path != "."
    )


class Skill(BaseModel):
    """One skill: its folder's name and the text of each file in it, by its path in the folder."""

    model_config = ConfigDict(extra="forbid")

    name: str
    files: dict[str, str]

    @model_validator(mode="after")
    def _in_the_format(self) -> "Skill":
        if len(self.name) > _NAME_MAX or not _NAME.fullmatch(self.name):
            raise ValueError(
                f"skill name {self.name!r} must be lowercase letters and digits joined by single "
                f"hyphens, at most {_NAME_MAX} characters"
            )
        outside = sorted(p for p in self.files if not _inside(p))
        if outside:
            raise ValueError(f"skill {self.name!r}: {outside[0]!r} is no path in its folder")
        if SKILL_FILE not in self.files:
            raise ValueError(f"skill {self.name!r} has no {SKILL_FILE}")
        try:
            held = _front_matter(self.files[SKILL_FILE])
        except ValueError as exc:
            raise ValueError(f"skill {self.name!r}: {exc}") from exc
        if held.get("name") != self.name:
            raise ValueError(
                f"skill {self.name!r}: its {SKILL_FILE} names it {held.get('name')!r}; the two "
                "are the same"
            )
        said = held.get("description")
        if not isinstance(said, str) or not 0 < len(said.strip()) <= _DESCRIPTION_MAX:
            raise ValueError(
                f"skill {self.name!r}: its {SKILL_FILE} needs a description of at most "
                f"{_DESCRIPTION_MAX} characters, saying what it does and when to use it"
            )
        return self

    @property
    def description(self) -> str:
        """What it does and when to use it, on one line."""
        return " ".join(_front_matter(self.files[SKILL_FILE])["description"].split())
