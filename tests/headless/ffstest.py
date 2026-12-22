"""Scenario helper for the headless FreeFileSync driver.

Every scenario gets its own new folder below $FFS_TEST_BASE (default: /Volumes/FFSTEST/_claude-test-ffs).
Files are never deleted by the helper: Scenario.remove() moves them to <scenario>/_removed, which looks the same to the sync engine.
Run scripts through run_sandboxed.sh so that nothing outside the test folder can be written.
"""
import os
import re
import subprocess
import time
from pathlib import Path

BASE = Path(os.environ.get("FFS_TEST_BASE", "/Volumes/FFSTEST/_claude-test-ffs"))
DRIVER = os.environ.get("FFS_DRIVER", "/Volumes/RAMDisk/_claude-test-ffs-data-safety/base/ffs_headless")


class Result:
    def __init__(self, rc, out):
        self.rc, self.out = rc, out

    @property
    def plan(self):
        """[(operation, 'left path | right path')] of everything that is not 'equal'"""
        return [(m[1], m[2]) for m in re.finditer(r"^PLAN    (\S+) (.*)$", self.out, re.M) if m[1] != "equal"]

    def has(self, regex):
        return re.search(regex, self.out) is not None


class Scenario:
    def __init__(self, name):
        n = 0
        while (BASE / f"{name}-{n}").exists():
            n += 1
        self.root = BASE / f"{name}-{n}"
        self.L, self.R, self.trash = self.root / "L", self.root / "R", self.root / "trash"
        for d in (self.L, self.R, self.trash):
            d.mkdir(parents=True)
        self.removed = 0
        self.env = {"FFS_TEST_TRASH": str(self.trash), "FFS_TEST_ROOT": str(self.root)}

    def write(self, path, content, mtime=None):
        """path is relative to the scenario folder, e.g. 'L/sub/a.txt'; mtime in epoch seconds"""
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content if isinstance(content, bytes) else content.encode())
        if mtime is not None:
            os.utime(p, (mtime, mtime))
        return p

    def write_big(self, path, megabytes, mtime=None):
        """a file that takes long to read but uses hardly any disk space (sparse)"""
        p = self.write(path, b"big")
        os.truncate(p, megabytes * 1024 * 1024)
        if mtime is not None:
            os.utime(p, (mtime, mtime))
        return p

    def read(self, path):
        p = self.root / path
        return p.read_text() if p.is_file() else None

    def remove(self, path):
        """take an item away without deleting it"""
        self.removed += 1
        aside = self.root / "_removed" / str(self.removed)
        aside.mkdir(parents=True)
        os.rename(self.root / path, aside / Path(path).name)

    def tree(self, side):
        base = self.root / side
        return {str(p.relative_to(base)): (p.read_text(errors="replace") if p.is_file() else "<dir>")
                for p in sorted(base.rglob("*")) if not p.name.endswith((".ffs_db", ".ffs_lock"))}

    def run(self, *args, env=None, timeout=120, driver=None, **opts):
        cmd = [driver or DRIVER, f"left={self.L}", f"right={self.R}"] + [f"{k}={v}" for k, v in opts.items()] + list(args)
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout,
                           env={**os.environ, **self.env, **(env or {})})
        return Result(r.returncode, r.stdout + r.stderr)


def now():
    return int(time.time())
