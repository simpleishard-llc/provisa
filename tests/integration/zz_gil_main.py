# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 58d3c994-7368-432f-810d-20f6d01845db
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

import faulthandler
import gc
import multiprocessing
import os
import resource
import sys
import threading
import time

from tests.integration.both_listeners_main import app  # noqa: F401


def _tick():
    last = time.perf_counter()
    said = 0.0
    while True:
        faulthandler.dump_traceback_later(1.5, file=sys.stderr)
        time.sleep(0.02)
        now = time.perf_counter()
        if now - last > 0.5:
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6
            print(
                f"GILGAP pid={os.getpid()} {now - last:.2f}s rss={rss:.1f}GB",
                file=sys.stderr,
                flush=True,
            )
        last = now
        if now - said > 0.5:
            said = now
            with open("/proc/self/statm") as held:
                rss = int(held.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1e9
            print(f"RSSNOW {rss:.2f}", file=sys.stderr, flush=True)


_at = [0.0]


def _gc(phase, info):
    if phase == "start":
        _at[0] = time.perf_counter()
    elif (took := time.perf_counter() - _at[0]) > 0.5:
        print(
            f"FULLGC pid={os.getpid()} gen{info['generation']} {took:.2f}s",
            file=sys.stderr,
            flush=True,
        )


gc.callbacks.append(_gc)

if multiprocessing.parent_process() is not None:
    threading.Thread(target=_tick, daemon=True).start()
