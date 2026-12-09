"""Process liveness and pid-reuse check."""

import logging
import os
import sys
from typing import NamedTuple, Optional

import psutil

log = logging.getLogger(__name__)

# A process may start up to this long after the record's `started_at` before its pid counts as reused:
# the agent stamps `started_at` itself, so it can differ slightly from the operating system's start time,
# and the wall clock may have been stepped since.
START_TOLERANCE_S = 5.0
# Two reads of one process's start time (seconds) differ by less than this.
IDENTITY_TOLERANCE_S = 0.01


class ProcessStatus(NamedTuple):
    # The pid no longer runs (or is a zombie): final.
    gone: bool
    # The identity (see `start_identity`), captured at first sighting; None while it is unknown.
    identity: Optional[float]
    # The pid looks reused, but a clock step could explain it: the caller confirms with a later check.
    suspect: bool = False


def _uses_boot_ticks() -> bool:
    return sys.platform.startswith("linux") and os.path.exists("/proc/self/stat")


def parse_start_ticks(stat_text: str) -> int:
    """The start time, in clock ticks since boot, from the text of `/proc/<pid>/stat` (field 22).

    The name in field 2 may contain spaces and parentheses, so fields are counted after the last `)`.
    """
    fields = stat_text[stat_text.rindex(")") + 2 :].split()
    return int(fields[22 - 3])


def start_identity(pid: int, create_time: float) -> float:
    """What identifies the process across checks, independent of the wall clock where possible.

    On Linux that is the start time in ticks since boot, which a clock step does not move; elsewhere
    psutil's `create_time()` (seconds since the epoch).
    """
    if _uses_boot_ticks():
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as stat_file:
            return parse_start_ticks(stat_file.read())
    return create_time


def same_identity(first: float, second: float) -> bool:
    if _uses_boot_ticks():
        return first == second
    return abs(first - second) <= IDENTITY_TOLERANCE_S


def check_process(pid: int, started_at_ms: float, identity: Optional[float] = None) -> ProcessStatus:
    """Whether `pid` is still the process that wrote the record.

    Gone means the pid no longer runs (or is a zombie). A pid that belongs to another process is only
    `suspect`. At first sighting (`identity` is None) the pid is suspect if the process started after
    `started_at_ms`; its identity is then returned, and later checks compare against it.
    A process that cannot be inspected counts as running.
    """
    try:
        process = psutil.Process(pid)
        if process.status() == psutil.STATUS_ZOMBIE:
            return ProcessStatus(True, identity)
        create_time = process.create_time()
        current = start_identity(pid, create_time)
    except (psutil.NoSuchProcess, psutil.ZombieProcess, FileNotFoundError):
        return ProcessStatus(True, identity)
    except (psutil.AccessDenied, OSError, ValueError):
        log.debug("cannot inspect pid %d", pid)
        return ProcessStatus(False, identity)

    if identity is None:
        if create_time * 1000 > started_at_ms + START_TOLERANCE_S * 1000:
            return ProcessStatus(False, None, True)
        return ProcessStatus(False, current)
    return ProcessStatus(False, identity, not same_identity(current, identity))
