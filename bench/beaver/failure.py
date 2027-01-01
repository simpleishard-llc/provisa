# Copyright (c) 2026 Kenneth Stott
# Canary: 62e1acd2-235e-493c-a6ec-486351b26c7d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Says why a step failed without quoting it: the class of its last error and where in this repository
it was raised. A class is named only when it can be imported as one, and a place only when the file is
this repository's, since any other word of the output could be the dataset's."""

from __future__ import annotations

import importlib
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_RAISED = re.compile(r"^((?:[A-Za-z_]\w*\.)*)([A-Za-z_]\w*)(?::|$)")
_FRAME = re.compile(r'^\s+File "([^"]+)", line (\d+)')


def _is_error(module: str, name: str) -> bool:
    try:
        found = getattr(importlib.import_module(module), name, None)
    except ImportError:  # allow-ble: not a module, so the line names no error class
        return False
    return isinstance(found, type) and issubclass(found, BaseException)


def why(output: str) -> str:
    error = place = None
    for line in output.splitlines():
        if frame := _FRAME.match(line):
            path = Path(frame[1])
            path = path if path.is_absolute() else REPO / path
            inside = path.is_relative_to(REPO) and ".venv" not in path.parts and path.is_file()
            if inside:
                place = f"{path.relative_to(REPO)}:{frame[2]}"
        elif raised := _RAISED.match(line):
            if _is_error(raised[1].rstrip(".") or "builtins", raised[2]):
                error = raised[1] + raised[2]
    return f"{error or 'no error class named'} at {place or 'no line of this repository'}"


if __name__ == "__main__":
    sys.path.insert(0, str(REPO))
    print(why(Path(sys.argv[1]).read_text(errors="replace")))
