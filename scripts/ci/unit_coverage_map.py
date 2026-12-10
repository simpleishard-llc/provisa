# Copyright (c) 2026 Kenneth Stott
# Canary: 49767e2a-19be-42f9-ba1e-9208166d1592
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The unit coverage map: which unit test files execute a line of each provisa source file.

Focused tests pick the tests a change can break. Selecting by static imports picks almost every
unit test (core.config_loader imports codesource.source, so most modules reach codesource.builtin);
the map selects by what each test ran instead. The nightly (nightly-main.yml, job coverage-map)
runs tests/unit in the Unit shards with coverage per test (``--cov-context=test``), then:

``shard DATA OUT``   reads one shard's coverage data file and writes its part of the map:
                     {provisa source file: [unit test files]}, paths relative to the repo root.
                     Lines run outside a test (module import at collection) carry the empty
                     context and are not attributed to any test.
``merge SHA OUT PART...``  unions the shards' parts into the artifact:
                     {"sha": SHA, "files": {provisa source file: [unit test files]}}.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PACKAGE = "provisa/"


def _test_file(context: str) -> str:
    """The test file of a pytest-cov test context ("tests/unit/test_x.py::T::t[p]|run")."""
    return context.split("::", 1)[0]


def _source_path(measured: str, root: Path) -> str | None:
    """The measured file relative to the repo root, when it is provisa source."""
    path = Path(measured)
    if not path.is_relative_to(root):
        return None
    rel = path.relative_to(root).as_posix()
    return rel if rel.startswith(PACKAGE) else None


def shard_map(data_file: Path, root: Path = REPO) -> dict[str, list[str]]:
    from coverage import CoverageData

    data = CoverageData(basename=str(data_file))
    data.read()
    mapping: dict[str, list[str]] = {}
    for measured in data.measured_files():
        rel = _source_path(measured, root)
        if rel is None:
            continue
        tests = {
            _test_file(context)
            for contexts in data.contexts_by_lineno(measured).values()
            for context in contexts
            if context
        }
        if tests:
            mapping[rel] = sorted(tests)
    return mapping


def merge(sha: str, parts: list[dict[str, list[str]]]) -> dict:
    files: dict[str, set[str]] = {}
    for part in parts:
        for source, tests in part.items():
            files.setdefault(source, set()).update(tests)
    return {"sha": sha, "files": {source: sorted(files[source]) for source in sorted(files)}}


def main(argv: list[str]) -> int:
    command, *args = argv
    if command == "shard":
        data_file, out = args
        mapping = shard_map(Path(data_file))
        if not mapping:
            print(f"{data_file}: no provisa line ran under a test context", file=sys.stderr)
            return 1
        Path(out).write_text(json.dumps(mapping, sort_keys=True))
        print(f"{len(mapping)} provisa files in {out}")
        return 0
    if command == "merge":
        sha, out, *part_files = args
        if not part_files:
            print("merge: no shard parts given", file=sys.stderr)
            return 1
        result = merge(sha, [json.loads(Path(p).read_text()) for p in part_files])
        Path(out).write_text(json.dumps(result, indent=1, sort_keys=True))
        tests = {t for ts in result["files"].values() for t in ts}
        print(f"{len(result['files'])} provisa files, {len(tests)} unit test files, at {sha}")
        return 0
    print(f"unknown command {command!r}: shard DATA OUT | merge SHA OUT PART...", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
