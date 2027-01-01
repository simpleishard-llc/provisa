# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3cd16f50-0e14-464d-8db0-404db017684c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The app image's msodbcsql18 step asks again for a download Microsoft refused.

packages.microsoft.com answered 429 to both signing keys and failed the packaging build (run
53144037487). The step's own shell text runs here, with curl against a local server and stand-ins
for apt-get, gpg and odbcinst, and with its absolute paths under a temporary root.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

KEYS = ("/keys/microsoft.asc", "/keys/microsoft-2025.asc")
LIST = "/config/debian/13/prod.list"


def _step() -> str:
    """The shell command of the Dockerfile's one RUN that installs msodbcsql18."""
    text = re.sub(r"\\\n", " ", (REPO / "Dockerfile").read_text())
    (step,) = [
        line for line in text.splitlines() if line.startswith("RUN ") and "msodbcsql18" in line
    ]
    return step.removeprefix("RUN ")


@dataclass
class _Microsoft:
    """A stand-in for packages.microsoft.com that refuses each path's first request with 429."""

    url: str
    asked: Counter[str] = field(default_factory=Counter)


@pytest.fixture
def microsoft() -> Iterator[_Microsoft]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            site.asked[self.path] += 1
            body = f"body of {self.path}\n".encode()
            self.send_response(429 if site.asked[self.path] == 1 else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    site = _Microsoft(f"http://127.0.0.1:{server.server_port}")
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield site
    server.shutdown()
    thread.join()
    server.server_close()


@dataclass
class _Ran:
    code: int
    output: str
    root: Path

    @property
    def keyring(self) -> str:
        return (self.root / "usr/share/keyrings/microsoft-prod.gpg").read_text()

    @property
    def apt(self) -> list[str]:
        return (self.root / "apt.log").read_text().splitlines()


def _run(root: Path, site: _Microsoft, refused: str = "") -> _Ran:
    """Runs the step under ``root``; curl fails at once for the address ending in ``refused``."""
    for folder in ("usr/share/keyrings", "etc/apt/sources.list.d", "var/lib/apt/lists", "tmp"):
        (root / folder).mkdir(parents=True)
    (root / "etc/os-release").write_text("VERSION_ID=13\n")
    curl = shutil.which("curl")
    assert curl is not None, "this test runs the step's real curl"
    stand_ins = {
        "apt-get": f'echo "$*" >> "{root}/apt.log"',
        "odbcinst": "exit 0",
        # gpg refuses empty input, as the real one does ("no valid OpenPGP data found").
        "gpg": 'data=$(cat); [ -n "$data" ] || exit 2; echo "$data"',
        "curl": (f'case "$* " in *"{refused} "*) exit 22 ;; esac\n' if refused else "")
        + f'exec "{curl}" "$@"',
    }
    bin_dir = root / "bin"
    bin_dir.mkdir()
    for name, body in stand_ins.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)
    step = _step().replace("https://packages.microsoft.com", site.url)
    step = re.sub(r"(?<![\w.:/}])/(usr|etc|var|tmp)/", rf"{root}/\1/", step)
    done = subprocess.run(
        ["/bin/sh", "-c", step],
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "no_proxy": "127.0.0.1"},
        capture_output=True,
        text=True,
        timeout=90,
    )
    return _Ran(done.returncode, done.stdout + done.stderr, root)


def test_a_download_refused_once_with_429_is_asked_for_again(tmp_path, microsoft):
    ran = _run(tmp_path, microsoft)
    assert ran.code == 0, ran.output
    assert microsoft.asked == {path: 2 for path in (*KEYS, LIST)}
    assert ran.keyring == "".join(f"body of {key}\n" for key in KEYS)
    apt_list = tmp_path / "etc/apt/sources.list.d/mssql-release.list"
    assert apt_list.read_text() == f"body of {LIST}\n"


@pytest.mark.parametrize("key", KEYS)
def test_a_key_that_never_arrives_fails_the_build(tmp_path, microsoft, key):
    """The keyring holds both keys or the image is not built. Everything else is answered at once,
    so the one missing key is all that can fail the step."""
    microsoft.asked.update((*KEYS, LIST))
    ran = _run(tmp_path, microsoft, refused=key)
    assert ran.code != 0, ran.output


def test_the_packages_are_asked_for_again_too(tmp_path, microsoft):
    """The driver's index and package come from the host that refused the keys."""
    ran = _run(tmp_path, microsoft)
    assert ran.code == 0, ran.output
    fetches = [line for line in ran.apt if re.search(r"(^| )(update|install)( |$)", line)]
    assert any("msodbcsql18" in line for line in fetches)
    for line in fetches:
        assert "-o Acquire::Retries=5" in line, line
