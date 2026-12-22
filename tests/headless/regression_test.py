"""Regression tests for the data-safety audit. Each test states the CORRECT behaviour, so it fails on an engine that has the bug.

Usage (inside run_sandboxed.sh, see README.md):   python3 regression_test.py [test name ...]
    FFS_DRIVER=<path>    engine build to test
    FFS_TEST_VOL2=<dir>  folder on another volume, for the cross-volume cases
"""
import os
import sys
import traceback
from pathlib import Path
from ffstest import Scenario, now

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
    s.write_big("L/big.bin", 200, now()); s.write("R/big.bin", b"old", now() - 5000)
    r = s.run("cancel=LOG Verifying", verify=1, **MIRROR)
    expect(r.rc == 2, "test setup: the sync should have been cancelled", r)
    expect((s.R / "big.bin").exists(), "neither the old nor the new version is left", r)


@test
def source_changed_during_verify_keeps_a_copy():
    s = Scenario("verify-changed")
    src = s.write_big("L/log.txt", 100, now()); s.write("R/log.txt", b"old", now() - 5000)
    r = s.run(f"hook=LOG Verifying::printf more >> '{src}'", verify=1, **MIRROR)
    expect((s.R / "log.txt").exists(), "neither the old nor the new version is left", r)


@test
def failed_verify_keeps_old_version():
    """The old version may only be removed after the new one was verified; nothing else may be left behind."""
    for how in ("cancel", "changed"):
        for src, trg, delete in (("L", "R", "permanent"), ("R", "L", "permanent"), ("L", "R", "versioning"), ("L", "R", "recycler")):
            s = Scenario("verify-old")
            f = s.write_big(f"{src}/log.txt", 100, now()); s.write(f"{trg}/log.txt", b"old", now() - 5000)
            r = s.run("cancel=LOG Verifying" if how == "cancel" else f"hook=LOG Verifying::printf more >> '{f}'", verify=1,
                      variant="mirror" if src == "L" else "twoway",  # twoway without database: newer file wins
                      delete=delete, versdir=s.root / "V", versstyle="file")
            expect("Verifying" in r.out, "test setup: nothing was verified", r)
            expect((s.root / trg / "log.txt").read_bytes() == b"old", f"the old version is gone ({how}, {src} -> {trg}, {delete})", r)
            expect(not list(s.trash.iterdir()), "the old version was moved to the recycle bin without need", r)
            expect(not [n for n in s.tree(trg) if "ffs_tmp" in n], "temporary file left behind", r)
            expect(not (s.root / "V").exists() or not list((s.root / "V").rglob("*.txt*")), "the old version was archived without need", r)


def move_away_while_copying(s, f):
    """hook: once the new file has some data, take the source away: it is still copied to the end, but can't be opened for verification"""
    return f"hook=LOG Updating::until find '{s.R}' -type f -size +100k | grep -q .; do :; done; mv '{f}' '{s.root}/gone'"


@test
def verify_works_after_retry():
    for opts in (dict(), dict(failsafe=0)):
        for old in ("old", None):
            s = Scenario("verify-retry")
            f = s.write_big("L/log.txt", 50 if old else 100, now())
            if old:
                s.write("R/log.txt", old, now() - 5000)
                hooks = [move_away_while_copying(s, f), f"hook=ERROR::mv '{s.root}/gone' '{f}'"]
            else:  # a new file whose source is gone is no error: change the source instead
                hooks = [f"hook=LOG Verifying::printf more >> '{f}'"]
            r = s.run(*hooks, "onerror=retry:2", verify=1, **MIRROR, **opts)
            expect(r.has("ERROR .*verification"), "test setup: the first verification should have failed", r)
            expect((s.R / "log.txt").exists() and (s.R / "log.txt").read_bytes() == f.read_bytes(), "the retry did not copy the file", r)
            expect(not [n for n in s.tree("R") if "ffs_tmp" in n], "temporary file left behind", r)


@test
def cancelled_verify_without_failsafe_copy_keeps_a_copy():
    """Without temporary file the old version is deleted first, so an unverified new version must be kept, but never a wrong one."""
    for opts in (dict(failsafe=0), dict(right="cloud:")):
        s = Scenario("verify-direct")
        if "right" in opts:
            opts["right"] += str(s.R)
        s.write_big("L/big.bin", 100, now()); s.write("R/big.bin", b"old", now() - 5000)
        r = s.run("cancel=LOG Verifying", verify=1, **opts, **MIRROR)
        expect(r.rc == 2, "test setup: the sync should have been cancelled", r)
        expect((s.R / "big.bin").exists(), "neither the old nor the new version is left", r)
        expect((s.R / "big.bin").read_bytes() == (s.L / "big.bin").read_bytes(), "the new version is incomplete", r)


@test
def source_error_during_verify_without_failsafe_copy():
    """Read error on source: keep the only copy. With versioning a retry must not replace the archived old version."""
    s = Scenario("verify-direct-err")
    f = s.write_big("L/a.bin", 50, now()); s.write("R/a.bin", b"old", now() - 5000)
    r = s.run(move_away_while_copying(s, f),verify=1, failsafe=0, **MIRROR)
    expect("Verifying" in r.out and "errors=1" in r.out, "test setup: only the verification should have failed", r)
    expect((s.R / "a.bin").exists() and (s.R / "a.bin").stat().st_size == (s.root / "gone").stat().st_size, "the only copy was deleted", r)

    s = Scenario("verify-direct-vers")
    f = s.write_big("L/a.bin", 50, now()); s.write("R/a.bin", b"old", now() - 5000)
    r = s.run(move_away_while_copying(s, f),f"hook=ERROR::mv '{s.root}/gone' '{f}'", "onerror=retry:1", verify=1, failsafe=0, variant="mirror", delete="versioning", versdir=s.root / "V", versstyle="replace")
    expect("Verifying" in r.out and "ERROR" in r.out, "test setup: the first verification should have failed", r)
    expect((s.root / "V/a.bin").read_bytes() == b"old", "the archived old version was replaced", r)
    expect((s.R / "a.bin").exists(), "the retry did not copy the file", r)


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


@test
def deleted_source_folder_and_link_are_still_no_error():
    s = Scenario("source-dir-deleted")
    s.write("L/a/first.txt", "x"); s.write("L/b/f.txt", "x"); (s.L / "link").symlink_to("nowhere")
    r = s.run(f"hook=LOG Creating folder .*/a::mv '{s.L}/b' '{s.L}/link' '{s.root}/trash/'", variant="update", delete="permanent", symlinks="link")
    expect("not existing" in r.out and "errors=0" in r.out and set(s.tree("R")) == {"a", "a/first.txt"}, "should be ignored", r)


@test
def vanished_source_volume_is_an_error_for_symlinks():
    s = Scenario("source-gone-links")
    for i in range(20):
        (s.L / f"l{i:02}").symlink_to("nowhere")
    r = s.run(f"hook=LOG Creating symbolic link .*l05::mv '{s.L}' '{s.root}/unplugged'", locks=0, symlinks="link", **MIRROR)
    copied = len(os.listdir(s.R))
    expect(0 < copied < 20, "test setup: the folder should have vanished half-way", r)
    expect("errors=0" not in r.out, f"only {copied} of 20 links were copied, but no error was reported", r)


@test
def vanished_source_keeps_links_and_directly_overwritten_files():
    """If the source is gone, the version on the target must not be deleted in preparation of an update that can't work."""
    for name, opts in (("link", dict(symlinks="link")), ("file", dict(failsafe=0))):
        s = Scenario("source-gone-update")
        s.write("L/0.txt", "x")
        if name == "link":
            (s.L / "z").symlink_to("new"); (s.R / "z").symlink_to("old")
            os.utime(s.R / "z", (now() - 5000, now() - 5000), follow_symlinks=False)
        else:
            s.write("L/z", "longer than before", now()); s.write("R/z", "old", now() - 5000)
        r = s.run(f"hook=LOG Synchronizing::mv '{s.L}' '{s.root}/unplugged'", locks=0, **opts, **MIRROR)
        expect("Updating" in r.out and "errors=0" not in r.out, "test setup: the update should have failed", r)
        expect(os.path.lexists(s.R / "z"), f"the old version of the {name} is gone", r)


@test
def vanished_source_during_move_keeps_target_file():
    """A move that fails is replaced by delete + copy. Without source nothing can be copied, so nothing may be deleted."""
    for back in (False, True):
        s = Scenario("source-gone-move")
        s.write("L/old/a.txt", "precious", now() - 5000); s.write("L/keep.txt", "x", now() - 5000)
        s.run(variant="twoway", delete="permanent")
        expect(s.read("R/old/a.txt") == "precious", "test setup: first sync failed")
        (s.L / "new").mkdir(); os.rename(s.L / "old/a.txt", s.L / "new/a.txt"); s.remove("L/old")
        hooks = [f"hook=LOG Synchronizing::mv '{s.L}' '{s.root}/unplugged'"]
        if back:  # reconnected while the error message is shown
            hooks += [f"hook=ERROR::mv '{s.root}/unplugged' '{s.L}'", "onerror=retry:1"]
        r = s.run(*hooks, locks=0, variant="twoway", delete="permanent")
        expect(r.has("PLAN    move-right-to"), "test setup: no move detected", r)
        if back:
            expect("errors=0" in r.out and s.read("R/new/a.txt") == "precious" and not (s.R / "old").exists(), "the retry should have finished the move", r)
        else:
            expect("errors=0" not in r.out, "no error was reported", r)
            expect("precious" in (s.read("R/old/a.txt"), s.read("R/new/a.txt")), "the target file was deleted although the source is gone", r)
            os.rename(s.root / "unplugged", s.L)
            r = s.run(variant="twoway", delete="permanent")
            expect(s.read("R/new/a.txt") == "precious" and s.read("R/old/a.txt") is None, "the next sync should finish the move", r)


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
    expect((s.R / "link.txt").is_symlink() and s.read("R/real/real.txt") == "new", "the link was replaced instead of followed", r)


@test
def first_sync_to_missing_folder_without_permission_support():
    """'Copy permissions' must be ignored for a device that has none, for the base folder as for every other item."""
    s = Scenario("perms-remote")
    s.write("L/sub/a.txt", "x")
    r = s.run(right=f"remote:{s.root}/new/base", perms=1, variant="update")
    expect("errors=0" in r.out and s.read("new/base/sub/a.txt") == "x", "the first sync failed", r)


@test
def first_sync_to_missing_folder_copies_permissions():
    s = Scenario("perms-local")
    s.write("L/a.txt", "x"); os.chmod(s.L, 0o750)
    r = s.run(right=s.root / "new/base", perms=1, variant="update")
    expect(s.read("new/base/a.txt") == "x" and (s.root / "new/base").stat().st_mode & 0o777 == 0o750, "base folder permissions not copied", r)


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
