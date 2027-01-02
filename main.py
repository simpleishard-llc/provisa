# Copyright (c) 2026 Kenneth Stott
# Canary: 0b22329f-1002-4c71-89f3-fda1a402e402
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

import faulthandler
import gc
import os
import signal
import sys
from pathlib import Path

# REQ-1867: swap asyncio's default event loop for uvloop (libuv via Cython) before anything else
# creates a loop — must run before create_app()/uvicorn start the app's own loop, and works
# regardless of how the ASGI server was launched (uvicorn's own --loop flag would require every
# launch command/deployment manifest to opt in; installing the policy here doesn't). No Windows
# wheels, so this is a no-op there rather than an ImportError (matches this project's existing
# "chdb; sys_platform != 'win32'" platform gate in pyproject.toml).
if sys.platform != "win32":
    import uvloop

    uvloop.install()

_env_file = Path(__file__).parent / ".env"
if _env_file.exists():
    for _line in _env_file.read_text().splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _, _v = _line.partition("=")
            if not os.environ.get(_k.strip()):
                os.environ[_k.strip()] = _v.strip()

# What the import and the app's creation make lives as long as the process: a collection meanwhile
# walks all of it and frees nothing, and they were a fifth of a process's start (REQ-2006: a demo's
# visitor waits on one). Kept out of every later collection too.
gc.disable()

# Imported after the .env load above, not before: create_app() reads configuration at import time,
# so hoisting this to the top would build the app from an environment the loop had not filled yet.
# Importing provisa also points zoneinfo at the pinned tzdata package, not the host's zoneinfo
# (PYTHONTZPATH empty; provisa/__init__.py), so every zone comes from the encoders' IANA release.
from provisa.api.app import create_app  # noqa: E402

# SIGUSR1 dumps every thread's Python stack to stderr. A server whose event loop is parked on a lock
# answers nothing over HTTP, and on macOS py-spy cannot attach to the hardened-runtime interpreter
# even as root, so an in-process dump is the one diagnostic that always works:  kill -USR1 <pid>
faulthandler.register(signal.SIGUSR1, all_threads=True)
# A crash in native code (SIGSEGV, SIGABRT, SIGBUS) writes the same stacks before the process ends.
# Docker Image run 49215650220: the demo tier ended while it opened a demo, and its log just stopped.
faulthandler.enable()

app = create_app()
gc.freeze()
gc.enable()
