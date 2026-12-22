"""Does the headless engine behave like FreeFileSync at all? Run before trusting any other scenario."""
import os
import sys
from ffstest import Scenario, now

failures = []


def check(name, ok, detail=""):
    print(("ok    " if ok else "FAIL  ") + name + ("" if ok else f"   {detail}"))
    if not ok:
        failures.append(name)


s = Scenario("smoke-twoway")
s.write("L/a.txt", "one"); s.write("L/sub/b.txt", "two"); s.write("R/onlyR.txt", "old")
r = s.run()
#rc 1: the first two-way sync warns that there is no database yet
check("first sync copies both ways", r.rc == 1 and "errors=0 warnings=1" in r.out and s.tree("L") == s.tree("R") and len(s.tree("L")) == 4, r.out)
s.remove("L/a.txt"); s.write("R/sub/b.txt", "changed", now() + 60)
r = s.run()
check("deletion propagates", s.read("R/a.txt") is None, r.out)
check("deleted file is in the (fake) recycle bin", len(list(s.trash.iterdir())) >= 1, r.out)
check("update propagates", s.read("L/sub/b.txt") == "changed", r.out)
s.root.joinpath("L/onlyR.txt").rename(s.root / "L/moved.txt")
r = s.run()
check("rename is detected as a move", ("move-right-from" in r.out or "rename-right" in r.out) and s.read("R/moved.txt") == "old", r.out)
s.write("L/moved.txt", "left edit", now() + 100); s.write("R/moved.txt", "right edit!", now() + 200)
r = s.run()
check("edits on both sides are a conflict", "conflict" in r.out and s.read("L/moved.txt") == "left edit" and s.read("R/moved.txt") == "right edit!", r.out)

s = Scenario("smoke-mirror")
s.write("L/a.txt", "one"); s.write("R/extra.txt", "x")
r = s.run(variant="mirror", delete="permanent")
check("mirror", s.tree("R") == {"a.txt": "one"}, r.out)

s = Scenario("smoke-version")
s.write("L/a.txt", "new content", now()); s.write("R/a.txt", "old", now() - 1000)
r = s.run(variant="mirror", delete="versioning", versdir=s.root / "V", versstyle="file")
check("versioning keeps the overwritten file", list(s.tree("V").values()) == ["old"], r.out)

s = Scenario("smoke-content")
s.write("L/a.txt", "aaa", now()); s.write("R/a.txt", "bbb", now())
r = s.run(cmp="content", variant="mirror", delete="permanent", verify=1)
check("content comparison sees a same-size, same-date difference", s.read("R/a.txt") == "aaa", r.out)

try:
    open("/Users/Shared/ffs-sandbox-escape", "w").close()
    check("sandbox blocks writes outside the test folder", False)
except OSError as e:
    check("sandbox blocks writes outside the test folder", e.errno == 1, str(e))

print(f"{len(failures)} failures")
sys.exit(bool(failures))
