"""TEMPORARY diagnostic: the deployed app, telling each module first imported (removed next)."""

import json
import os
import sys
import threading
import time

from main import app  # noqa: F401

_OUT = os.open(os.environ["DIAG_OUT"], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)


def _hook(event: str, args: tuple) -> None:
    if event != "import":
        return
    stack, frame = [], sys._getframe(1)
    while frame is not None:
        name = frame.f_code.co_filename
        if "importlib" not in name:
            stack.append(f"{name[-70:]}:{frame.f_lineno} {frame.f_code.co_name}")
        frame = frame.f_back
    row = [time.time(), threading.current_thread().name, str(args[0]), stack[:9]]
    os.write(_OUT, (json.dumps(row) + "\n").encode())


sys.addaudithook(_hook)
