# Copyright (c) 2026 Kenneth Stott
# Canary: 9a5d3e71-c84b-4f2a-a6e0-1b7f4c9d2e58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A file replaced whole, by any number of writers at once (REQ-2006, amended 2026-11-30).

Under process per sandbox a template's process and its sandboxes' processes, and the threads of
each, write the same marker and handoff files (a demo's ``requested`` marker, an org's declared
files). A writer stages its bytes in a file of its own beside the target -- named by its process
and a fresh id, never a name another writer also uses -- and renames it over the target in one
step. Every writer's rename succeeds; a reader sees one whole version, the last renamed."""

# Requirements: REQ-2006
from __future__ import annotations

import os
import uuid
from pathlib import Path


def replace_with(path: Path, data: bytes) -> None:
    """Make ``path`` hold ``data``: staged beside it under this writer's own name, then renamed
    over it atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.writing")
    try:
        staged.write_bytes(data)
        os.replace(staged, path)
    finally:
        # Gone after the rename; a write or rename that raised leaves no staged file behind.
        staged.unlink(missing_ok=True)
