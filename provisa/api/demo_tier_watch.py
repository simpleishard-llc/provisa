# Copyright (c) 2026 Kenneth Stott
# Canary: e1d78274-4a98-4296-9c13-435cc3f19e78
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a tier the demo image's check runs was doing while it did not answer (REQ-2006).

Docker Image run 49190164019: every thread of the tier stood still for about 70 seconds, the
control plane ended the transactions they held open, and the open in progress was answered 500.
Nothing in the tier's log said whether its process or the whole machine had stopped. This watch,
in the check's own process, asks the tier ``/live`` on a timer. A tier that does not answer has
every thread's stack written to its log (SIGUSR1, main.py: written without the GIL, so a thread
that keeps it is named too), and the machine's memory is printed beside it. A watch that was
itself held up says so: then the machine stopped, not the tier. Either is also written to
:data:`FROZE` beside the tier's log, and the job keeps the logs of a run that has one, green or
red."""

# Requirements: REQ-2006

from __future__ import annotations

import signal
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

import httpx

#: How often the tier is asked, and how long it has to answer before its stacks are written.
_ASK_EVERY_S = 2.0
_ANSWER_WITHIN_S = 5.0
#: The file a freeze is recorded in, beside the tier's log: docker-image.yml keeps a run's logs by it.
FROZE = "froze.log"
#: The memory lines the check prints: the machine's, which a container's /proc shows.
_MEMINFO = ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree")
_VMSTAT = ("oom_kill", "pgmajfault", "pswpout")


def machine_memory(proc: Path = Path("/proc")) -> dict[str, int]:
    """The machine's memory in MiB and its counts of killed processes, major faults and pages
    swapped out since boot."""
    read = {}
    for line in (proc / "meminfo").read_text().splitlines():
        name, value = line.split(":", 1)
        if name in _MEMINFO:
            read[name] = int(value.split()[0]) // 1024
    for line in (proc / "vmstat").read_text().splitlines():
        name, value = line.split()
        if name in _VMSTAT:
            read[name] = int(value)
    return read


def peak_resident(pid: int, proc: Path = Path("/proc")) -> int | None:
    """The most memory process ``pid`` has had resident, in MiB; None once it has exited (the
    kernel gives a process that has ended no memory lines)."""
    try:
        lines = (proc / str(pid) / "status").read_text().splitlines()
    except (FileNotFoundError, ProcessLookupError):
        return None
    peak = next((line for line in lines if line.startswith("VmHWM:")), None)
    return None if peak is None else int(peak.split()[1]) // 1024


class TierWatch:
    """Watches the tier ``process`` at ``base`` on a thread of its own, from entry to exit."""

    def __init__(
        self,
        base: str,
        process: subprocess.Popen,
        froze: Path,
        *,
        ask_every: float = _ASK_EVERY_S,
        answer_within: float = _ANSWER_WITHIN_S,
        memory: Callable[[], dict[str, int]] = machine_memory,
        peak: Callable[[int], int | None] = peak_resident,
        say: Callable[[str], None] = lambda line: print(line, flush=True),
    ) -> None:
        self._base = base
        self._process = process
        self._froze = froze
        self._ask_every = ask_every
        self._answer_within = answer_within
        self._memory = memory
        self._peak_of = peak
        self._say = say
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="demo-tier-watch", daemon=True)
        self._least: dict[str, int] = {}
        self._peak: int | None = None
        self._longest = 0.0

    def __enter__(self) -> TierWatch:
        self._say(f"memory as the demos open: {self._memory()}")
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join()
        self._say(f"memory when the demos ended: {self._memory()}; least available: {self._least}")
        # Said of every run, green ones too: whether the tier grows with the demos opened.
        self._say(
            f"the tier's peak resident memory: {self._peak} MiB; "
            f"its longest wait for an answer: {self._longest:.1f}s"
        )

    def _record(self, line: str) -> None:
        """Say ``line``, of a freeze, and keep it in the freeze's own file."""
        self._say(line)
        with self._froze.open("a") as kept:
            kept.write(f"{line}\n")

    def _answers(self) -> bool:
        try:
            httpx.get(f"{self._base}/live", timeout=self._answer_within)
        except httpx.TransportError:
            return False
        return True

    def _run(self) -> None:
        silent_since: float | None = None
        asked = time.monotonic()
        while not self._stop.wait(self._ask_every):
            woke = time.monotonic()
            late = woke - asked - self._ask_every
            if late > self._answer_within:
                self._record(f"the watch itself was held up {late:.0f}s: the machine stopped")
            answered = self._answers()
            now = time.monotonic()
            memory = self._memory()
            if not self._least or memory["MemAvailable"] < self._least["MemAvailable"]:
                self._least = memory
            peak = self._peak_of(self._process.pid)
            if peak is not None:
                self._peak = peak
            self._longest = max(self._longest, now - (silent_since or woke))
            if answered:
                if silent_since is not None:
                    self._say(f"the tier answers again after {now - silent_since:.0f}s: {memory}")
                silent_since = None
            elif self._process.poll() is None:
                silent_since = woke if silent_since is None else silent_since
                self._record(
                    f"the tier has not answered for {now - silent_since:.0f}s; its threads are in "
                    f"its log: {memory}"
                )
                self._process.send_signal(signal.SIGUSR1)
            asked = time.monotonic()
