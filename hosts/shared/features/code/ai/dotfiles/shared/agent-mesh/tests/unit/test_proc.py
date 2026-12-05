import os
import subprocess
import sys
import time

import psutil
import pytest

from agent_mesh import proc
from agent_mesh.proc import ProcessStatus, check_process

NOW_MS = time.time() * 1000
ONE_DAY_MS = 86_400_000


def test_own_process_is_alive_and_gets_an_identity():
    status = check_process(os.getpid(), NOW_MS)
    assert status.gone is False
    assert status.suspect is False
    assert status.identity == proc.start_identity(os.getpid(), psutil.Process().create_time())


def test_later_check_with_the_identity_is_alive():
    first = check_process(os.getpid(), NOW_MS)
    assert check_process(os.getpid(), 0, first.identity) == ProcessStatus(False, first.identity)


def test_exited_child_is_gone():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    assert check_process(child.pid, NOW_MS).gone is True


def test_pid_that_started_after_started_at_is_suspected_of_reuse():
    start_ms = psutil.Process().create_time() * 1000
    assert check_process(os.getpid(), start_ms - 60_000) == ProcessStatus(False, None, True)


def test_start_within_the_tolerance_is_not_reused():
    start_ms = psutil.Process().create_time() * 1000
    assert check_process(os.getpid(), start_ms - 4_000) == check_process(os.getpid(), NOW_MS)


def test_a_different_identity_makes_the_pid_suspect_not_gone():
    own = proc.start_identity(os.getpid(), psutil.Process().create_time())
    assert check_process(os.getpid(), NOW_MS, own - 5) == ProcessStatus(False, own - 5, True)


def test_the_own_identity_is_not_suspect():
    own = proc.start_identity(os.getpid(), psutil.Process().create_time())
    assert check_process(os.getpid(), NOW_MS, own) == ProcessStatus(False, own, False)


def test_start_ticks_are_parsed_after_the_last_parenthesis():
    # Field 2 (the name) may hold spaces and parentheses; the start time is field 22.
    stat = "42 (a) b) c) S 1 42 42 0 -1 4194560 1 0 0 0 1 2 0 0 20 0 1 0 123456 4096 5 18446744073709551615"
    assert proc.parse_start_ticks(stat) == 123456


def test_on_linux_the_identity_is_boot_ticks_that_ignore_the_wall_clock(monkeypatch):
    if not sys.platform.startswith("linux") or not os.path.exists("/proc/self/stat"):
        pytest.skip("needs /proc")
    first = check_process(os.getpid(), NOW_MS)
    # A stepped wall clock changes create_time(), but not the ticks.
    monkeypatch.setattr(psutil.Process, "create_time", lambda self: 1.0)
    assert check_process(os.getpid(), 0, first.identity) == ProcessStatus(False, first.identity, False)


def test_boot_ticks_identity_is_compared_exactly(monkeypatch):
    monkeypatch.setattr(proc, "_uses_boot_ticks", lambda: True)
    assert proc.same_identity(100, 100)
    assert not proc.same_identity(100, 101)


def test_pid_1_is_inspectable_or_counts_as_running():
    # On darwin, or in a sandbox, psutil may raise AccessDenied for pid 1; the check must treat that as
    # running rather than fail. A started_at in the future keeps the result independent of the clock.
    status = check_process(1, NOW_MS + ONE_DAY_MS)
    assert status.gone is False


def test_access_denied_counts_as_running(monkeypatch):
    def deny(pid):
        raise psutil.AccessDenied(pid)

    monkeypatch.setattr(psutil, "Process", deny)
    assert check_process(123, NOW_MS, 5.0) == ProcessStatus(False, 5.0)


def test_zombie_is_gone(monkeypatch):
    def zombie(pid):
        raise psutil.ZombieProcess(pid)

    monkeypatch.setattr(psutil, "Process", zombie)
    assert check_process(123, NOW_MS).gone is True
