"""Tests for dir_lock.cpp with hand-made lock files: whose lock may be removed, and when?
Each test states the CORRECT behaviour. Same settings and usage as regression_test.py; takes about two minutes.

    ./run_sandboxed.sh ... python3 lock_test.py [test name ...]
"""
import os
import signal
import socket
import struct
import subprocess
import threading
import time
import uuid
import zlib
import ffstest
import regression_test
from ffstest import Scenario
from regression_test import expect, test

regression_test.TESTS.clear()  # only the tests of this file
USER = "tester"                # see macos_shim/stubs.cpp


def lock_bytes(pid, sid, user=USER, host=None):
    """same format as serialize() in dir_lock.cpp; host is part of LockInformation::computerName"""
    def text(b):
        return struct.pack("<i", len(b)) + b
    host = host or socket.gethostname()
    data = b"FreeFileSync\0" + struct.pack("<i", 3) + text(uuid.uuid4().bytes) + text(f"Linux {host}.".encode()) + text(user.encode())
    data += struct.pack("<QQ", sid, pid)
    return data + struct.pack("<I", zlib.crc32(data)) + b"x"


class Owner:
    """stands for a living instance that holds the lock of a folder: adds its life signs once per second"""
    def __init__(self, path):
        self.path, self.content, self.stop = path, path.read_bytes(), threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.wait(1):
            try:
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND)  # never creates the file
            except FileNotFoundError:
                continue
            os.write(fd, b" ")
            os.close(fd)

    def has_lock(self):
        try:
            return self.path.read_bytes().rstrip(b" ") == self.content.rstrip(b" ")
        except FileNotFoundError:
            return False

    def release(self, s):
        self.stop.set()
        self.thread.join()
        if self.path.exists():
            s.remove(self.path.relative_to(s.root))


def start(s, *args, user=USER, **popen):
    cmd = [ffstest.DRIVER, f"left={s.L}", f"right={s.R}", "variant=update"] + list(args)
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                            env={**os.environ, **s.env, "FFS_TEST_USER": user}, **popen)


def wait_for(cond, seconds, msg):
    end = time.time() + seconds
    while not cond():
        expect(time.time() < end, "test setup: " + msg)
        time.sleep(0.05)


def dead_pid():
    p = subprocess.Popen(["/usr/bin/true"])
    p.wait()
    return p.pid


def living_lock_is_respected(name, make_lock=None, preexec=None):
    s = Scenario(name)
    s.write("L/a.txt", "x")
    lock = s.R / "sync.ffs_lock"
    if make_lock:
        lock.write_bytes(make_lock())
    p = start(s, preexec_fn=(lambda: lock.write_bytes(preexec())) if preexec else None)  # Popen returns after preexec_fn has run
    owner = Owner(lock) if lock.exists() else None
    expect(owner, "the lock of a running instance was deleted at once")
    time.sleep(16)  # longer than DETECT_ABANDONED_INTERVAL
    kept, copied = owner.has_lock(), s.read("R/a.txt")
    owner.release(s)
    out, _ = p.communicate(timeout=60)
    expect(kept and copied is None, f"the lock of a running instance was {'kept' if kept else 'deleted'}; copied while it was running: {copied is not None}")
    expect("errors=0" in out and s.read("R/a.txt") == "x","the sync should run after the lock is gone\n" + out)


@test
def living_lock_of_root_process_is_respected():
    """kill(pid, 0) fails with EPERM for a process of root (sudo FreeFileSync has the same user name in the lock): it is alive."""
    living_lock_is_respected("lock-root", lambda: lock_bytes(pid=1, sid=os.getsid(1)))


@test
def root_process_is_not_mistaken_for_a_crashed_one():
    """No life signs, but the process of root exists: only the full waiting time for abandoned locks may end the lock."""
    s = Scenario("lock-rootsilent")
    s.write("L/a.txt", "x")
    (s.R / "sync.ffs_lock").write_bytes(lock_bytes(pid=1, sid=os.getsid(1)))
    t = time.time()
    r = s.run(variant="update")
    expect(s.read("R/a.txt") == "x" and 11 < time.time() - t < 30, f"should be removed after 12 seconds, not {time.time() - t:.1f}", r)


@test
def living_lock_of_computer_with_same_name_is_respected():
    """Another computer or container with the same host and user name: its process id means nothing here."""
    living_lock_is_respected("lock-samehost", lambda: lock_bytes(pid=dead_pid(), sid=1))


@test
def living_lock_of_container_with_same_ids_is_respected():
    """Two containers: even process id and session id can be the same."""
    living_lock_is_respected("lock-sameids", preexec=lambda: lock_bytes(os.getpid(), os.getsid(0)))


@test
def lock_of_crashed_local_process_is_resolved_quickly():
    """Faster than the 12 seconds for other computers, but not at once: see living_lock_of_computer_with_same_name_is_respected."""
    s = Scenario("lock-crashed")
    s.write("L/a.txt", "x")
    (s.R / "sync.ffs_lock").write_bytes(lock_bytes(pid=dead_pid(), sid=1))
    t = time.time()
    r = s.run(variant="update")
    print(f"      (took {time.time() - t:.1f} s)")
    expect(s.read("R/a.txt") == "x" and time.time() - t < 10, "took too long", r)


@test
def abandoned_lock_of_other_computer_is_removed():
    s = Scenario("lock-abandoned")
    s.write("L/a.txt", "x")
    (s.R / "sync.ffs_lock").write_bytes(lock_bytes(pid=1, sid=1, host="other-computer"))
    t = time.time()
    r = s.run(variant="update")
    expect(s.read("R/a.txt") == "x" and 11 < time.time() - t < 30, "should be removed after 12 seconds", r)


@test
def damaged_abandoned_lock_is_removed():
    s = Scenario("lock-damaged")
    s.write("L/a.txt", "x")
    (s.R / "sync.ffs_lock").write_bytes(b"\0" * 50)
    r = s.run(variant="update")
    expect(s.read("R/a.txt") == "x" and not (s.R / "sync.ffs_lock").exists(), "should be removed", r)


@test
def no_life_signs_for_the_lock_of_someone_else():
    s = Scenario("lock-lifesign")
    s.write("L/a.txt", "x")
    (s.root / "other.lock").write_bytes(lock_bytes(pid=1, sid=1, host="other-computer"))
    r = s.run(f"hook=LOG Creating file .*a.txt::cp '{s.root}/other.lock' '{s.R}/sync.ffs_lock'; sleep 11; cp '{s.R}/sync.ffs_lock' '{s.root}/after.lock'", variant="update")
    before, after = (s.root / "other.lock").read_bytes(), (s.root / "after.lock").read_bytes()
    expect(before == after, f"{len(after) - len(before)} life signs were added to the other instance's lock", r)


@test
def life_signs_continue_while_own_lock_is_unreadable():
    """A read error is no proof that the lock was taken over: without life signs others would remove our valid lock."""
    s = Scenario("lock-unreadable")
    s.write("L/a.txt", "x")
    lock = s.R / "sync.ffs_lock"
    r = s.run(f"hook=LOG Creating file .*a.txt::cp '{lock}' '{s.root}/before.lock'; chmod 200 '{lock}'; sleep 11; chmod 666 '{lock}'; cp '{lock}' '{s.root}/after.lock'", variant="update")
    before, after = (s.root / "before.lock").read_bytes(), (s.root / "after.lock").read_bytes()
    expect(after == before + b" " * (len(after) - len(before)) and len(after) - len(before) in (2, 3), f"{len(after) - len(before)} life signs in 11 seconds", r)
    expect(not lock.exists(), "own lock was not released", r)


@test
def partly_written_lock_of_someone_else_is_not_deleted():
    s = Scenario("lock-partial")
    s.write("L/a.txt", "x")
    (s.root / "other.lock").write_bytes(lock_bytes(pid=1, sid=1, host="other-computer")[:20])
    r = s.run(f"hook=LOG Creating file .*a.txt::cp '{s.root}/other.lock' '{s.R}/sync.ffs_lock'", variant="update")
    expect((s.R / "sync.ffs_lock").exists() and not (s.L / "sync.ffs_lock").exists(), "wrong locks left", r)


@test
def missing_lock_file_is_no_problem_at_release():
    s = Scenario("lock-missing")
    s.write("L/a.txt", "x")
    r = s.run(f"hook=LOG Creating file .*a.txt::mv '{s.R}/sync.ffs_lock' '{s.root}/aside.lock'", variant="update")
    expect("RESULT" in r.out and r.rc == 1 and s.read("R/a.txt") == "x", "crash?", r)


@test
def stalled_instance_does_not_release_the_new_owners_lock():
    """Two real processes: A is suspended, B takes over after 12 seconds, A wakes up and finishes first."""
    s = Scenario("lock-stalled")
    s.write("L/a.txt", "x")
    held = [s.root / "a-held", s.root / "b-held"]
    a = start(s, f"hook=LOG Creating file .*a.txt::touch '{held[0]}'; sleep 1", user="anna")
    wait_for(held[0].exists, 30, "A does not sync")
    os.kill(a.pid, signal.SIGSTOP)
    s.write("L/b.txt", "y")  # work for B: a.txt may be copied already
    b = start(s, f"hook=LOG Creating file .*b.txt::touch '{held[1]}'; sleep 8", user="ben")
    try:
        wait_for(held[1].exists, 60, "B never got the lock")
        locks = [s.L / "sync.ffs_lock", s.R / "sync.ffs_lock"]
        expect(all(f.exists() for f in locks), "test setup: B has no lock")
        os.kill(a.pid, signal.SIGCONT)
        out_a, _ = a.communicate(timeout=60)
        b_running, left = b.poll() is None, [f.parent.name for f in locks if f.exists()]
        out_b, _ = b.communicate(timeout=60)
    finally:
        for p in (a, b):
            if p.poll() is None:
                p.kill()  # also ends a suspended process
    expect(b_running, "test setup: B was too fast")
    expect(left == ["L", "R"], f"A deleted B's locks, left: {left}\nA:\n{out_a}\nB:\n{out_b}")
    expect(not any(f.exists() for f in locks), "B should remove its own locks")


if __name__ == "__main__":
    regression_test.main()
