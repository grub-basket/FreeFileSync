"""Regression tests for the data-safety audit. Each test states the CORRECT behaviour, so it fails on an engine that has the bug.

Usage (inside run_sandboxed.sh, see README.md):   python3 regression_test.py [test name ...]
    FFS_DRIVER=<path>    engine build to test
    FFS_TEST_VOL2=<dir>  folder on another volume, for the cross-volume cases
"""
import csv
import io
import os
import subprocess
import sys
import traceback
from pathlib import Path
from ffstest import DRIVER, Scenario, now

VOL2 = Path(os.environ.get("FFS_TEST_VOL2", "/Volumes/RAMDisk/_claude-test-ffs-data-safety/_claude-test-vol2"))
TESTS = {}
MIRROR = dict(variant="mirror", delete="permanent")


def test(f):
    TESTS[f.__name__] = f
    return f


def expect(cond, msg, r=None):
    if not cond:
        raise AssertionError(msg + ("\n" + r.out if r else ""))


def other_volume(s):
    """a new folder on the second volume, named after the scenario"""
    d = VOL2 / s.root.name
    n = 0
    while (VOL2 / f"{d.name}-{n}").exists():
        n += 1
    d = VOL2 / f"{d.name}-{n}"
    d.mkdir(parents=True)
    expect(d.stat().st_dev != s.root.stat().st_dev, "FFS_TEST_VOL2 must be on another volume")
    return d


# ------------------------------------------------ algorithm.cpp ------------------------------------------------
@test
def filter_change_reaches_all_sibling_folders():
    """Excluding folders after the comparison must exclude every matching folder, not only the first one."""
    s = Scenario("refilter")
    for d in "abc":
        s.write(f"R/{d}/x.txt", d)
    r = s.run("act=refilter:/a/|/b/", **MIRROR)
    expect(s.read("R/a/x.txt") == "a" and s.read("R/b/x.txt") == "b", "an excluded folder was deleted", r)
    expect(s.read("R/c/x.txt") is None, "the folder that is not excluded should be deleted", r)


@test
def exclude_via_context_menu_reaches_all_sibling_folders():
    s = Scenario("addexclude")
    for d in "abc":
        s.write(f"R/{d}/x.txt", d)
    r = s.run("act=exclude:/a/|/b/", **MIRROR)
    expect(s.read("R/b/x.txt") == "b", "an excluded folder was deleted", r)


@test
def filter_change_can_reactivate_later_folders():
    """Loosening a filter while an earlier folder stays excluded must bring the later folders back."""
    s = Scenario("reinclude")
    for d in "abc":
        s.write(f"L/{d}/x.txt", d)
    r = s.run("act=refilter:/a/|/b/|/c/", "act=refilter:/a/", **MIRROR)
    expect(s.tree("R") == {"b": "<dir>", "b/x.txt": "b", "c": "<dir>", "c/x.txt": "c"}, "folders are missing", r)


@test
def manual_delete_updates_direction_mirror():
    """Mirror: deleting the right copy of an equal file by hand must schedule a new copy, not 'do nothing'."""
    s = Scenario("mandel-mirror")
    t = now() - 1000
    s.write("L/a.txt", "x", t); s.write("R/a.txt", "x", t)
    r = s.run("act=delete:R:a.txt", **MIRROR)
    expect(s.read("R/a.txt") == "x", "the file is still missing after a 'successful' mirror sync", r)


@test
def manual_delete_updates_direction_twoway():
    """Two way: deleting the left copy of an in-sync file by hand must delete the right copy."""
    s = Scenario("mandel-twoway")
    t = now() - 1000
    s.write("L/a.txt", "x", t); s.write("R/a.txt", "x", t); s.write("L/keep.txt", "k", t); s.write("R/keep.txt", "k", t)
    s.run()
    r = s.run("act=delete:L:a.txt")
    expect(s.read("R/a.txt") is None and s.read("R/keep.txt") == "k", "deletion was not propagated", r)


@test
def copy_to_symlink_creates_missing_parent():
    s = Scenario("copyto-link")
    s.write("L/sub/a.txt", "x"); (s.L / "sub/link").symlink_to("a.txt")
    r = s.run(f"act=copyto:L:sub/link:0:{s.root}/T", symlinks="link", plan=1, **MIRROR)
    expect("EXCEPTION" not in r.out, "crash", r)
    expect((s.root / "T/sub/link").is_symlink(), "link was not copied", r)


# ------------------------------------------------ comparison.cpp ------------------------------------------------
@test
def read_error_protects_item_with_other_case():
    """An item that can't be read on the left must not make its right counterpart look like an extra file."""
    s = Scenario("readerr-case")
    (s.L / "ABC.txt").symlink_to("missing-target")
    s.write("R/abc.txt", "only good copy")
    r = s.run(symlinks="follow", **MIRROR)
    expect(s.read("R/abc.txt") == "only good copy", "the good copy was deleted", r)


@test
def read_error_protects_item_with_same_case():
    s = Scenario("readerr-same")
    (s.L / "abc.txt").symlink_to("missing-target")
    s.write("R/abc.txt", "only good copy")
    r = s.run(symlinks="follow", **MIRROR)
    expect(s.read("R/abc.txt") == "only good copy", "the good copy was deleted", r)


@test
def read_error_keeps_db_entry_with_pipe_in_name():
    """A folder that is unreadable on both sides in one run must keep its database entry, whatever characters its name has."""
    s = Scenario("readerr-pipe")
    s.write("L/a|b/f.txt", "x"); s.write("L/other.txt", "1")
    s.run()
    for side in (s.L, s.R):
        os.chmod(side / "a|b", 0)
    s.write("L/other.txt", "22", now() + 100)
    s.run()
    for side in (s.L, s.R):
        os.chmod(side / "a|b", 0o755)
    s.remove("L/a|b/f.txt")
    r = s.run()
    expect(s.read("R/a|b/f.txt") is None and s.read("L/a|b/f.txt") is None, "the deletion was undone instead of propagated", r)


# ------------------------------------------------ synchronization.cpp ------------------------------------------------
@test
def cancel_during_verify_keeps_a_copy():
    """Stopping while a copied file is verified must leave the old or the new version, not nothing."""
    s = Scenario("verify-cancel")
    s.write_big("L/big.bin", 1000, now()); s.write("R/big.bin", b"old", now() - 5000)
    r = s.run("cancel=LOG Verifying", verify=1, **MIRROR)
    expect(r.rc == 2, "test setup: the sync should have been cancelled", r)
    expect((s.R / "big.bin").exists(), "neither the old nor the new version is left", r)


@test
def source_changed_during_verify_keeps_a_copy():
    s = Scenario("verify-changed")
    src = s.write_big("L/log.txt", 500, now()); s.write("R/log.txt", b"old", now() - 5000)
    r = s.run(f"hook=LOG Verifying::printf more >> '{src}'", verify=1, **MIRROR)
    expect((s.R / "log.txt").exists(), "neither the old nor the new version is left", r)


@test
def verify_works_for_readonly_files_with_permissions():
    s = Scenario("verify-readonly")
    os.chmod(s.write("L/a.txt", "new", now()), 0o444); s.write("R/a.txt", "old", now() - 5000)
    r = s.run(verify=1, perms=1, **MIRROR)
    expect(s.read("R/a.txt") == "new", "read-only file can't be synced", r)


@test
def vanished_source_volume_is_an_error():
    """If the source base folder disappears during the sync, the uncopied files must be reported as errors."""
    s = Scenario("source-gone")
    for i in range(40):
        s.write(f"L/f{i:02}.txt", "x" * 1000)
    r = s.run(f"hook=LOG Creating file .*f10::mv '{s.L}' '{s.root}/unplugged'", locks=0, **MIRROR)
    copied = len([n for n in s.tree("R")])
    expect(0 < copied < 40, "test setup: the folder should have vanished half-way", r)
    expect("errors=0" not in r.out, f"only {copied} of 40 files were copied, but no error was reported", r)


@test
def vanished_source_volume_is_an_error_for_folders():
    s = Scenario("source-gone-dirs")
    for i in range(20):
        s.write(f"L/d{i:02}/f.txt", "x" * 1000)
    r = s.run(f"hook=LOG Creating folder .*d05::mv '{s.L}' '{s.root}/unplugged'", locks=0, **MIRROR)
    expect("errors=0" not in r.out, f"only {len(s.tree('R'))} of 40 items were created, but no error was reported", r)


@test
def unmounted_source_with_empty_mount_point_is_an_error():
    """Unmounting often leaves the empty mount point folder behind, so 'the base folder exists' proves nothing."""
    s = Scenario("source-unmounted")
    for i in range(40):
        s.write(f"L/f{i:02}.txt", "x" * 1000)
    r = s.run(f"hook=LOG Creating file .*f10::mv '{s.L}' '{s.root}/unplugged'; mkdir '{s.L}'", locks=0, **MIRROR)
    expect("errors=0" not in r.out, f"only {len(s.tree('R'))} of 40 files were copied, but no error was reported", r)


@test
def deleted_source_file_is_still_no_error():
    """One file deleted after the comparison is not a problem and must stay an information."""
    s = Scenario("source-file-deleted")
    for i in range(5):
        s.write(f"L/f{i}.txt", "x")
    r = s.run(f"hook=LOG Creating file .*f1::mv '{s.L}/f3.txt' '{s.root}/f3-aside.txt'", variant="update", delete="permanent")
    expect("errors=0" in r.out and set(s.tree("R")) == {"f0.txt", "f1.txt", "f2.txt", "f4.txt"}, "should be ignored", r)


# ------------------------------------------------ dir_lock.cpp ------------------------------------------------
@test
def lock_taken_over_by_someone_else_is_not_deleted():
    """After another instance has replaced our lock file, we must not delete that instance's lock at the end."""
    donor = Scenario("lock-donor")
    donor.write("L/a.txt", "x")
    donor.run(f"hook=LOG Creating file .*a.txt::cp '{donor.R}/sync.ffs_lock' '{donor.root}/other.lock'", variant="update")
    expect((donor.root / "other.lock").exists(), "test setup: no lock file found")
    s = Scenario("lock-stolen")
    s.write("L/a.txt", "x")
    r = s.run(f"hook=LOG Creating file .*a.txt::cp '{donor.root}/other.lock' '{s.R}/sync.ffs_lock'", variant="update")
    expect((s.R / "sync.ffs_lock").exists(), "the other instance's lock was deleted", r)


@test
def own_lock_is_released():
    s = Scenario("lock-own")
    s.write("L/a.txt", "x")
    r = s.run(variant="update")
    expect(s.read("R/a.txt") == "x" and not (s.R / "sync.ffs_lock").exists() and not (s.L / "sync.ffs_lock").exists(), "lock file left behind", r)


@test
def followed_symlink_update_with_versioning_on_other_volume():
    s = Scenario("follow-version")
    v = other_volume(s)
    s.write("R/real/real.txt", "old", now() - 5000); (s.R / "link.txt").symlink_to("real/real.txt")
    s.write("L/link.txt", "new", now()); s.write("L/real/real.txt", "old", (s.R / "real/real.txt").stat().st_mtime)
    r = s.run(variant="update", symlinks="follow", delete="versioning", versdir=v)
    expect(s.read("R/link.txt") == "new", "the file behind the link can't be updated", r)
    expect((v / "link.txt").read_text() == "old", "the old version was not archived", r)


# ------------------------------------------------ versioning.cpp ------------------------------------------------
@test
def versioning_of_two_pairs_keeps_both_files():
    """Two folder pairs that share a versioning folder must not erase each other's versions."""
    s = Scenario("version-pairs")
    for p in "12":
        (s.root / f"L{p}").mkdir(); s.write(f"R{p}/x.txt", f"content of pair {p}")
    a = dict(left2=s.root / "L2", right2=s.root / "R2", variant="mirror", delete="versioning", versdir=s.root / "V", versstyle="file")
    s.L, s.R = s.root / "L1", s.root / "R1"
    r = s.run(**a)
    kept = set(s.tree("V").values()) | {s.read("R1/x.txt"), s.read("R2/x.txt")}
    expect({"content of pair 1", "content of pair 2"} <= kept, f"a version was erased, left: {kept}", r)


@test
def versioning_retry_of_same_file_still_works():
    """The next sync may replace the version it wrote earlier (style Replace)."""
    s = Scenario("version-replace")
    a = dict(variant="mirror", delete="versioning", versdir=s.root / "V", versstyle="replace")
    s.write("L/a.txt", "v2", now() - 3000); s.write("R/a.txt", "v1", now() - 5000)
    s.run(**a)
    expect(s.read("V/a.txt") == "v1", "first version missing")
    s.write("L/a.txt", "v3!", now())
    r = s.run(**a)
    expect(s.read("V/a.txt") == "v2" and s.read("R/a.txt") == "v3!", "second version missing", r)


@test
def version_age_uses_file_time_stamp():
    """A user folder that is named like a time stamp must not make fresh versions look old."""
    s = Scenario("version-age")
    a = dict(variant="mirror", delete="versioning", versdir=s.root / "V", versstyle="file", maxage=30)
    s.write("R/2012-05-15 131513/a.txt", "keep me")
    r = s.run(**a)
    expect("keep me" in s.tree("V").values() or s.read("R/2012-05-15 131513/a.txt"), "the version was deleted seconds after it was made", r)


@test
def version_age_still_deletes_old_versions():
    s = Scenario("version-old")
    a = dict(variant="mirror", delete="versioning", versdir=s.root / "V", versstyle="file", maxage=30)
    s.write("V/a.txt 2012-05-15 131513.txt", "ancient"); s.write("V/2012-05-15 131513/b.txt", "ancient folder style")
    s.write("R/a.txt", "fresh"); s.write("R/b.txt", "fresh b")
    r = s.run(**a)
    left = set(s.tree("V").values()) - {"<dir>"}
    expect(left == {"fresh", "fresh b"}, f"wrong versions left: {left}", r)


@test
def cancelled_archive_keeps_previous_version():
    """Style Replace, other volume: a cancelled copy to the versioning folder must not cost the version already there."""
    s = Scenario("version-cancel")
    v = other_volume(s)
    (v / "big.bin").write_bytes(b"version 1")
    s.write_big("R/big.bin", 1000)
    r = s.run("cancel=LOG Moving file", variant="mirror", delete="versioning", versdir=v, versstyle="replace")
    expect(r.rc == 2, "test setup: the sync should have been cancelled", r)
    expect((s.R / "big.bin").exists(), "test setup: archiving should not have finished", r)
    expect((v / "big.bin").exists(), "the previous version is gone although nothing new was archived", r)


# ------------------------------------------------ zen/time.h, ui/main_dlg.cpp ------------------------------------------------
HERE = Path(__file__).resolve().parent
SRC = HERE / "../.."


def cut(path, begin, end):
    """the part of a source file from the line with 'begin' up to (without) the next line with 'end'"""
    text = (SRC / path).read_text()
    a = text.index(begin)
    return text[text.rindex("\n", 0, a) + 1: text.rindex("\n", a, text.index(end, a)) + 1]


def compile_test(s, name, extra=(), engine=False):
    """build tests/headless/<name>.cpp with the flags of build.sh inside the scenario folder"""
    brew, exe = "/opt/homebrew", s.root / name
    cmd = ["clang++", "-std=c++26", "-O1", "-g", "-DNDEBUG", *extra, "-include", str(HERE / "macos_shim/shim.h"), "-include", str(SRC / "zen/i18n.h"),
           "-DWXINTL_NO_GETTEXT_MACRO", "-DZEN_HEADLESS_TEST", f"-I{s.root}", f"-I{HERE}/macos_shim", f"-I{SRC}", f"-I{SRC}/zenXml",
           f"-I{brew}/opt/openssl@3/include", f"-I{brew}/include", f"-I{brew}/include/glib-2.0", f"-I{brew}/lib/glib-2.0/include", "-Wno-everything", str(HERE / f"{name}.cpp"), "-o", str(exe)]
    if engine:
        objs = Path(DRIVER).parent / "obj"
        cmd += [str(o) for o in sorted(objs.glob("*.o")) if o.name != "ffs_headless.cpp.o"]
        cmd += [f"-L{brew}/lib", "-lglib-2.0", "-lgobject-2.0", "-lgio-2.0", "-lz"]
    r = subprocess.run(cmd, capture_output=True, text=True, env={**os.environ, "TMPDIR": str(s.root)})
    expect(r.returncode == 0, f"test setup: {name} doesn't compile\n" + r.stderr[-6000:])
    return exe


def run_exe(s, exe, *args, **env):
    r = subprocess.run([str(exe), *map(str, args)], capture_output=True, env={**os.environ, **s.env, **env}) #no text=True: it changes "\r" to "\n"
    return r.returncode, (r.stdout + r.stderr).decode(errors="replace")


@test
def format_time_keeps_utc_components():
    """The time stamp sent to FTP and Google Drive must not depend on daylight saving of the local time zone."""
    s = Scenario("formattime")
    exe = compile_test(s, "format_time_test")
    expect(run_exe(s, exe, 1774751400, TZ="Europe/Berlin")[1].split() == ["20260329023000", "2026-03-29T02:30:00.000Z"], "Berlin: " + run_exe(s, exe, 1774751400, TZ="Europe/Berlin")[1])
    bad = {}
    for tz in ("UTC", "Europe/Berlin", "Europe/London", "America/New_York", "America/Los_Angeles", "Australia/Sydney", "America/Sao_Paulo", "America/Havana", "Asia/Beirut", "Asia/Kolkata", "Pacific/Apia"):
        rc, out = run_exe(s, exe, TZ=tz)
        if rc:
            bad[tz] = out.strip()
    expect(not bad, "wrong time stamps: " + "\n".join(f"{k}: {v}" for k, v in bad.items()))


@test
def csv_export_quotes_special_characters():
    s = Scenario("csv")
    (s.root / "csv_extract.inc").write_text(cut("FreeFileSync/Source/ui/main_dlg.cpp", "auto fmtValue = [&]", "//generate header"))
    exe = compile_test(s, "csv_test")
    for sep in ",;":
        row = ["plain", 'a",b.txt', 'say "hi".txt', "line\nbreak.txt", "cr\rx", '"', "a,b;c", ""]
        rc, out = run_exe(s, exe, sep, *row)
        got = list(csv.reader(io.StringIO(out, newline=""), delimiter=sep))
        expect(got == [row], f"read back: {got}")


def partial_sync(name, *more):
    s = Scenario(name)
    s.write("L/X/a.txt", "a"); s.write("L/X/b.txt", "excluded"); s.write("L/other.txt", "other")
    main_dlg = "FreeFileSync/Source/ui/main_dlg.cpp"
    (s.root / "partial_sync_extract.inc").write_text("namespace\n{\n" + cut(main_dlg, "//user expectations for partial sync:", "return output;") + "    return output;\n}\n}\n"
                                                     + "namespace\n{\n" + cut(main_dlg, "void appendInactive(", "void MainDialog::setLastOperationLog("))
    exe = compile_test(s, "partial_sync_test", ["-fsanitize=address"], engine=True)
    return s, lambda cmd: run_exe(s, exe, s.L, s.R, "X", "X/b.txt", cmd, *more, ASAN_OPTIONS="detect_container_overflow=0")


@test
def sync_selection_of_vanished_folder():
    """'Synchronize selection': excluded items that are destroyed because their folder is gone must not be accessed afterwards."""
    s, run = partial_sync("partial-gone")
    rc, out = run(f"mv '{s.L}/X' '{s.root}/X-aside'")
    expect("DONE" in out and "AddressSanitizer" not in out, "access to destroyed item\n" + "\n".join(out.splitlines()[:40]))


@test
def sync_selection_restores_excluded_items():
    s, run = partial_sync("partial-ok")
    rc, out = run("true")
    expect("DONE items=4 inactive=1" in out and s.tree("R") == {"X": "<dir>", "X/a.txt": "a"}, f"{s.tree('R')}\n" + out)


def main():
    names = sys.argv[1:] or list(TESTS)
    failed = []
    for n in names:
        try:
            TESTS[n]()
            print(f"ok    {n}")
        except Exception as e:
            failed.append(n)
            text = str(e) if isinstance(e, AssertionError) else traceback.format_exc()
            print(f"FAIL  {n}\n" + "\n".join("        " + line for line in text.splitlines()[: 200 if len(sys.argv) > 1 else 3]))
    print(f"{len(names) - len(failed)} passed, {len(failed)} failed")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
