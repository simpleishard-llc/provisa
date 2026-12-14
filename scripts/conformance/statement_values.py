# Copyright (c) 2026 Kenneth Stott
# Canary: 91188062-9921-4b64-a56b-5b88f0e92676
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Conformance (functions) leg's engine runs statements with values (REQ-913): the leg's engine,
at $PROVISA_ENGINE_URL, lands a small table and reads it back by the statements the integration
tests of the URL engines run (tests/integration/engine_statement_values.py). The legs named by
``statement-values`` in function_legs.yaml run it: the integration lanes do not install those
engines' SQLAlchemy dialects. It fails when any statement answers otherwise, naming each."""

# Requirements: REQ-913

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.integration.engine_statement_values import answers, expected  # noqa: E402


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", required=True)
    engine = parser.parse_args(argv[1:]).engine
    got = asyncio.run(answers(engine))
    wrong = 0
    for (name, terminal), ids in expected(engine).items():
        answer = got[name, terminal]
        wrong += answer != ids
        verdict = "ok" if answer == ids else f"WRONG, expected {ids}"
        print(f"{engine} {name} {terminal}: {answer} {verdict}", flush=True)
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
