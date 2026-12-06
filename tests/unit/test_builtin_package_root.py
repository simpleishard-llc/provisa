# Copyright (c) 2026 Kenneth Stott
# Canary: 5c2e8a17-94d3-4f6b-b0a1-7e3d9c2f8b46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2267: a built-in code source's reader and host import the provisa the parent runs.

The image sets the wheel's provisa package aside and runs the source tree at /app/provisa from
/app (cloud-dev bind-mounts it there): provisa is importable only through the parent's sys.path
entry, not from site-packages. The reader and the host run isolated (-I), so they see none of the
parent's sys.path. Here the parent is a real process importing provisa from an overlay directory
(``app/provisa``, a link to this tree) that only its own sys.path names; the built-in's reader and
host must import provisa from that overlay, not from wherever site-packages would find one."""

# Requirements: REQ-2267
from __future__ import annotations

import json
import subprocess  # nosec B404 - argv-list invocation only
import sys
import textwrap
from pathlib import Path

import pytest

import provisa

pytestmark = pytest.mark.unit

#: The code: a module that imports provisa and fails at import unless it is the overlay's.
_CODE = textwrap.dedent(
    '''
    import os
    from dataclasses import dataclass

    import provisa

    _WANTED = os.path.join({overlay!r}, "provisa", "__init__.py")
    if provisa.__file__ != _WANTED:
        raise ImportError(f"provisa imported from {{provisa.__file__}}, not {{_WANTED}}")


    @dataclass
    class Pet:
        id: int


    def pets() -> list[Pet]:
        """@table"""
        return [Pet(1)]
    '''
)

#: The parent: imports provisa from the overlay only its sys.path names, reads the code with the
#: built-in's reader, and loads it in the built-in's host's environment.
_PARENT = textwrap.dedent(
    """
    import json, subprocess, sys
    from pathlib import Path

    overlay, code = sys.argv[1], Path(sys.argv[2])
    sys.path.insert(0, overlay)
    import provisa

    assert provisa.__file__.startswith(overlay), provisa.__file__
    from provisa.codesource import builtin
    from provisa.python.source import HOST

    manifest = builtin.read_code(code, "entry")
    env = builtin.host_command(code, "entry", manifest).env
    loaded = subprocess.run(
        [sys.executable, "-I", "-B", "-c",
         "import importlib.util, sys; spec = importlib.util.spec_from_file_location('h', sys.argv[1]); "
         "h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h); "
         "h.load(sys.argv[2], 'entry'); print(sys.modules['provisa'].__file__)",
         str(HOST), str(code)],
        capture_output=True, text=True, env=env, cwd=code,
    )
    print(json.dumps({
        "tables": sorted(e.name for e in manifest.exports),
        "host": loaded.stdout.strip(),
        "host_err": loaded.stderr,
    }))
    """
)


def test_reader_and_host_import_the_parents_overlay_provisa(tmp_path: Path) -> None:
    overlay = tmp_path / "app"
    overlay.mkdir()
    (overlay / "provisa").symlink_to(Path(provisa.__file__).parent, target_is_directory=True)
    code = tmp_path / "code"
    code.mkdir()
    (code / "entry.py").write_text(_CODE.format(overlay=str(overlay)))

    done = subprocess.run(  # nosec B603 - fixed argv
        [sys.executable, "-c", _PARENT, str(overlay), str(code)],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["tables"] == ["pets"]
    assert result["host"] == str(overlay / "provisa" / "__init__.py"), result["host_err"]
