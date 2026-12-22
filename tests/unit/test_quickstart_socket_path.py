# Copyright (c) 2026 Kenneth Stott
# Canary: 2456df93-777a-40b2-bb62-15aac223ec31
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The clean-install check's case shell leaves the embedded PostgreSQL a socket path that fits.

pgserver opens its unix socket in the data directory, or under its runtime directory (TMPDIR when
XDG_RUNTIME_DIR names none) when that path is too long. Pip quick start run 51110256406 failed
every case with "Could not find a suitable socket path": its case directories were long enough
that both candidates passed the 107-byte limit. This runs pgserver's own choice in the case's
shell, under a case directory at least as long as that run's.
"""

# Requirements: REQ-1126

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tests.quickstart.harness import case_env

#: A case directory of pip quick start run 51110256406.
_CI_CASE = "/home/runner/work/_temp/quickstart/popen-gw1/test_quickstart_starts_the_dem0"

_PROBE = """
import sys
from pathlib import Path
from pixeltable_pgserver.postgres_server import PostgresServer
from pixeltable_pgserver.utils import find_suitable_socket_dir
print(find_suitable_socket_dir(Path(sys.argv[1]), PostgresServer.runtime_path))
"""


def test_the_embedded_postgres_finds_a_socket_path_in_a_ci_length_case(tmp_path: Path) -> None:
    case = tmp_path / ("c" * max(1, len(_CI_CASE) - len(str(tmp_path)) - 1))
    case.mkdir()
    with case_env(case) as env:
        pgdata = Path(env["HOME"]) / ".provisa" / "demo" / "control-pg"
        pgdata.mkdir(parents=True)
        probe = subprocess.run(
            [sys.executable, "-c", _PROBE, str(pgdata)],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    assert probe.returncode == 0, probe.stderr
