#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: 5f0c1b7e-8a34-4d62-9c1e-3b7d2e90a614
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Run uvicorn so that a backend which cannot start ends the launch.

``uvicorn --reload`` never looks at its child: when the app fails to import or its lifespan
fails, the child exits non-zero (1 for an exception raised while importing, uvicorn's
startup-failure code 3 for a lifespan failure) and the reloader goes on watching files with
nothing running. ``--workers`` already stops on code 3.

The first server only: once a reload has happened, a failed start is a bad edit, and the reloader
keeps waiting for the next one.

Usage: serve_backend.py uvicorn main:app [uvicorn options]. The word ``uvicorn`` is required so
the command line still matches ``pgrep -f "uvicorn main:app"``, which is how the profilers
(scripts/ci/lanes/pyspy-watch.sh) find a backend. The launch scripts end a backend by the pid they
recorded (scripts/own-processes.sh).
"""

from __future__ import annotations

import faulthandler
import importlib
import logging
import os
import signal
import sys
from pathlib import Path

from uvicorn.config import STARTUP_FAILURE
from uvicorn.supervisors import ChangeReload

logger = logging.getLogger("uvicorn.error")


def register_faulthandler() -> bool:
    """With PROVISA_FAULTHANDLER=1 (start-ui-install.sh --faulthandler), ``kill -USR1 <pid>`` writes
    every thread's stack to stderr, the backend log, without stopping the process. Off otherwise."""
    if os.environ.get("PROVISA_FAULTHANDLER") != "1":
        return False
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    print(
        f"faulthandler: kill -USR1 {os.getpid()} dumps all thread stacks here",
        file=sys.stderr,
        flush=True,
    )
    return True


# Module level: uvicorn's reload child re-imports this file, so it registers too.
register_faulthandler()


class EndOnFailedFirstStart(ChangeReload):
    """The reloader, stopping when the first server exits non-zero on its own."""

    reloaded = False
    first_start_failed = False

    def restart(self) -> None:
        self.reloaded = True
        super().restart()

    def should_restart(self) -> list[Path] | None:
        exitcode = self.process.exitcode  # None while it runs, negative if a signal ended it
        if not self.reloaded and exitcode is not None and exitcode > 0:
            logger.error("The backend failed to start; stopping the reloader.")
            self.first_start_failed = True
            raise StopIteration
        return super().should_restart()

    def shutdown(self) -> None:
        super().shutdown()
        if self.first_start_failed:
            sys.exit(STARTUP_FAILURE)


def main() -> None:
    if sys.argv[1:2] != ["uvicorn"]:
        raise SystemExit("usage: serve_backend.py uvicorn main:app [uvicorn options]")
    # By module path: the package attribute ``uvicorn.main`` is the click command, not this module.
    cli = importlib.import_module("uvicorn.main")
    cli.ChangeReload = EndOnFailedFirstStart
    cli.main(args=sys.argv[2:])


if __name__ == "__main__":
    main()
