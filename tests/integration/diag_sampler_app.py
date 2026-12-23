"""TEMPORARY diagnostic: the deployed app with a thread sampler (removed before the fix lands)."""

import json
import os
import sys
import threading
import time

from main import app  # noqa: F401

_IDLE = {"wait", "select", "poll", "get", "_worker", "accept", "sleep", "_recv", "acquire"}


def _sample() -> None:
    out = open(os.environ["DIAG_OUT"], "a", buffering=1)
    me = threading.get_ident()
    while True:
        names = {t.ident: t.name for t in threading.enumerate()}
        now = time.time()
        for ident, frame in sys._current_frames().items():
            if ident == me or frame.f_code.co_name in _IDLE:
                continue
            stack = []
            f = frame
            while f is not None:
                stack.append(
                    f"{f.f_code.co_filename.split('/provisa/')[-1][-60:]}:{f.f_code.co_name}"
                )
                f = f.f_back
            ours = [s for s in stack if "site-packages" not in s and "lib/python" not in s]
            out.write(
                json.dumps([now, names.get(ident, "?"), stack[0], ours[:6], ours[-6:]]) + "\n"
            )
        time.sleep(0.002)


threading.Thread(target=_sample, name="diag-sampler", daemon=True).start()
