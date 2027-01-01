#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: a82e413a-d585-4efb-8ef7-8d463e69cb4e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Check a built provisa wheel carries provisa._encoders (REQ-2194) and provisa-connectors (REQ-2267).

Usage: check-provisa-wheel.py WHEEL [--tag REGEX] [--import]

Exactly one wheel is named. It is a platform wheel (never py3-none-any), it holds the compiled
module (provisa/_encoders.<suffix>.so or .pyd), the built-in connectors' worker
(provisa/provisa-connectors, .exe on Windows) as an executable and their third-party notices, and
with --tag its platform tag matches REGEX. --import installs it, without its dependencies, into a
throwaway directory, imports provisa._encoders.pgwire and each compiled operation from there with
this interpreter and runs the worker, so run it on the wheel's own platform.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

MODULE = re.compile(r"provisa/_encoders(\.[\w-]+)?\.(so|pyd)")
NOTICES = "provisa/_encoders.THIRD_PARTY_NOTICES"
#: The built-in connectors' worker (rust/connectors).
PROGRAM = re.compile(r"provisa/provisa-connectors(\.exe)?")
#: The compiled operations of the warm request path (REQ-2404, rust/ops).
OPERATIONS = (
    "token",
    "plans",
    "bind",
    "pgexec",
    "audit",
    "redis",
    "http_graphql",
    "listener",
    "mysqlexec",
    "sqliteexec",
    "freshness",
    "graph",
)
PROBE = (
    "import importlib, provisa._encoders as e, provisa._encoders.pgwire as p; "
    "assert callable(p.encode_batch) and callable(p.encode_stream); "
    f"[importlib.import_module('provisa._encoders.' + name) for name in {OPERATIONS!r}]; "
    # REQ-2445: the module's threads, served by the same library.
    "import provisa._encoders.runtime as r; assert r.threads() == 0; "
    "print(e.__file__); "
    # The worker starts and says what it was not given.
    "import pathlib, provisa, shutil, subprocess; "
    "program = shutil.which('provisa-connectors', path=str(pathlib.Path(provisa.__file__).parent)); "
    "done = subprocess.run([program], capture_output=True, text=True); "
    "assert done.returncode == 1 and done.stderr.startswith('provisa-connectors: '), done"
)


def check(wheel: Path, tag: str | None) -> list[str]:
    """What is wrong with ``wheel``; empty when nothing is."""
    problems = []
    name = wheel.name
    if not re.fullmatch(r"provisa-[^-]+-cp312-cp312-[\w.]+\.whl", name):
        problems.append(f"{name} is not a cp312 platform wheel")
    if tag is not None and not re.fullmatch(rf"provisa-[^-]+-cp312-cp312-{tag}\.whl", name):
        problems.append(f"{name}'s platform tag is not {tag}")
    members = zipfile.ZipFile(wheel).infolist()
    names = [m.filename for m in members]
    modules = [n for n in names if MODULE.fullmatch(n)]
    if len(modules) != 1:
        problems.append(f"expected one compiled provisa._encoders module, found {modules}")
    programs = [m for m in members if PROGRAM.fullmatch(m.filename)]
    if len(programs) != 1:
        found = [m.filename for m in programs]
        problems.append(f"expected one provisa/provisa-connectors program, found {found}")
    elif not (programs[0].filename.endswith(".exe") or programs[0].external_attr >> 16 & 0o111):
        problems.append(f"{programs[0].filename} is not executable")
    if NOTICES not in names:
        problems.append(f"{NOTICES} is missing")
    return problems


def import_check(wheel: Path) -> None:
    with tempfile.TemporaryDirectory() as target:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--quiet",
                "--no-deps",
                "--target",
                target,
                str(wheel),
            ],
            check=True,
        )
        subprocess.run(
            [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {target!r}); {PROBE}"],
            check=True,
        )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check a built provisa wheel carries provisa._encoders."
    )
    parser.add_argument("wheels", nargs="+", type=Path)
    parser.add_argument("--tag")
    parser.add_argument("--import", dest="do_import", action="store_true")
    args = parser.parse_args()
    if len(args.wheels) != 1 or not args.wheels[0].is_file():
        print(f"expected one provisa wheel, got {[str(w) for w in args.wheels]}", file=sys.stderr)
        return 1
    wheel = args.wheels[0]
    problems = check(wheel, args.tag)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    if args.do_import:
        import_check(wheel)
    print(f"OK: {wheel.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
