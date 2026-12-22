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


# ------------------------------------------------ database-2: overwrite fails after the old target was deleted ------------------------------------------------
def reverted_change(s, name="x.bin", megabytes=0, **opts):
    """x is in sync, then changed on the right; the caller syncs with act=dir:r to bring back the old left version"""
    t = now() - 5000
    if megabytes:
        s.write_big(f"L/{name}", megabytes, t)
    else:
        s.write(f"L/{name}", "good old version", t)
    s.write("L/other.txt", "o", t)
    r = s.run(**opts)
    expect((s.R / name).exists() and "errors=0" in r.out, "test setup: first sync failed", r)
    s.write(f"R/{name}", "unwanted change", t + 1000)


def source_survives_next_sync(s, r1, name="x.bin", **opts):
    expect((s.L / name).exists() and not (s.R / name).exists(), "test setup: the overwrite should have failed after the target was deleted", r1)
    r2 = s.run(delete="permanent", **opts)
    expect((s.L / name).exists(), "the failed overwrite was taken for a deletion by the user: the only copy left was deleted\n" + r1.out + "-------- next sync:", r2)
    expect((s.R / name).exists(), "the file was not copied again", r2)


@test
def db2_cancelled_direct_copy():
    s = Scenario("db2-cancel")
    reverted_change(s, megabytes=1500)
    r = s.run("act=dir:r:x.bin", "hook=LOG Updating file::sleep 0.1", "cancel=STATUS Updating file", failsafe=0, delete="permanent")
    expect(r.rc == 2, "test setup: should have been cancelled", r)
    source_survives_next_sync(s, r)


@test
def db2_failed_direct_copy():
    """The source can't be read for a moment (locked, network drop)."""
    s = Scenario("db2-fail")
    reverted_change(s)
    r = s.run("act=dir:r:x.bin", f"hook=PHASE 3::chmod 000 '{s.L}/x.bin'", failsafe=0, delete="permanent")
    os.chmod(s.L / "x.bin", 0o644)
    source_survives_next_sync(s, r)


@test
def db2_failed_direct_copy_versioning():
    s = Scenario("db2-fail-versioning")
    reverted_change(s)
    r = s.run("act=dir:r:x.bin", f"hook=PHASE 3::chmod 000 '{s.L}/x.bin'", failsafe=0, delete="versioning", versdir=s.root / "V")
    os.chmod(s.L / "x.bin", 0o644)
    source_survives_next_sync(s, r)


@test
def db2_failed_rename_after_deletion():
    """Fail-safe copy: the temporary file is complete, the old target is deleted, then the rename fails.
    macOS only: an inherited ACL makes new files undeletable and unrenamable, while the older target can still be deleted."""
    s = Scenario("db2-rename")
    reverted_change(s)
    r = s.run("act=dir:r:x.bin", f"hook=PHASE 3::chmod +a 'everyone deny delete,file_inherit' '{s.R}'",
              f"hook=^ERROR::chmod -N '{s.R}' '{s.R}'/*", delete="permanent")
    source_survives_next_sync(s, r)


@test
def db2_cancel_during_verify():
    s = Scenario("db2-verify")
    reverted_change(s, megabytes=600)
    r = s.run("act=dir:r:x.bin", "cancel=LOG Verifying", verify=1, delete="permanent")
    if (s.R / "x.bin").exists():
        return  # verified before the old target was deleted: nothing to recover from
    source_survives_next_sync(s, r)


@test
def db2_cancel_during_verify_direct_copy():
    s = Scenario("db2-verify-direct")
    reverted_change(s, megabytes=600)
    r = s.run("act=dir:r:x.bin", "cancel=LOG Verifying", verify=1, failsafe=0, delete="permanent")
    source_survives_next_sync(s, r)


@test
def db2_failed_symlink_overwrite():
    s = Scenario("db2-link")
    t = now() - 5000
    (s.L / "ln").symlink_to("good")
    os.utime(s.L / "ln", (t, t), follow_symlinks=False)
    s.write("L/other.txt", "o", t)
    s.run(symlinks="link")
    expect((s.R / "ln").is_symlink(), "test setup")
    s.remove("R/ln")
    (s.R / "ln").symlink_to("unwanted")
    r = s.run("act=dir:r:ln", f"hook=PHASE 3::chmod +a 'everyone deny add_file' '{s.R}'",
              f"hook=^ERROR::chmod -N '{s.R}'", symlinks="link", delete="permanent")
    expect((s.L / "ln").is_symlink() and not (s.R / "ln").is_symlink(), "test setup: the overwrite should have failed after the deletion", r)
    r2 = s.run(symlinks="link", delete="permanent")
    expect((s.L / "ln").is_symlink(), "the surviving link was deleted\n" + r.out, r2)


@test
def db2_killed_during_direct_copy():
    """Crash or power loss in the middle of a direct copy: the truncated target must not replace the good source."""
    s = Scenario("db2-kill")
    reverted_change(s, megabytes=1500)
    r = s.run("act=dir:r:x.bin", "hook=LOG Updating file::sleep 0.1; kill -9 $PPID", failsafe=0, delete="permanent", locks=0)
    size = (s.R / "x.bin").stat().st_size if (s.R / "x.bin").exists() else -1
    r2 = s.run(delete="permanent", locks=0)
    expect((s.L / "x.bin").exists() and (s.L / "x.bin").stat().st_size == 1500 << 20,
           f"the good source was lost (right side after the crash: {size} bytes)\n" + r.out, r2)


@test
def db2_control_ordinary_update_is_a_conflict_afterwards():
    """If the source itself was changed, the next sync must not delete anything (already true today)."""
    s = Scenario("db2-ordinary")
    s.write("L/x.bin", "v1", now() - 5000)
    s.run()
    s.write("L/x.bin", "v2!", now() - 1000)
    r = s.run(f"hook=PHASE 3::chmod 000 '{s.L}/x.bin'", failsafe=0, delete="permanent")
    os.chmod(s.L / "x.bin", 0o644)
    expect(not (s.R / "x.bin").exists(), "test setup", r)
    r = s.run(delete="permanent")
    expect(s.read("L/x.bin") == "v2!", "source lost", r)


@test
def db2_control_retry_after_deletion_ends_in_sync():
    """The second attempt succeeds: the database must know the item afterwards (a deletion on the right is then propagated)."""
    s = Scenario("db2-retry")
    reverted_change(s)
    r = s.run("act=dir:r:x.bin", f"hook=PHASE 3::chmod 000 '{s.L}/x.bin'", f"hook=^ERROR::chmod 644 '{s.L}/x.bin'",
              failsafe=0, delete="permanent", onerror="retry:2")
    expect(s.read("R/x.bin") == "good old version", "retry failed", r)
    s.remove("R/x.bin")
    r = s.run(delete="permanent")
    expect(not (s.L / "x.bin").exists(), "a real deletion is not propagated any more", r)


# ------------------------------------------------ database-3: names that differ in case only ------------------------------------------------
def case_insensitive_target(s):
    s.R = other_volume(s)
    (s.R.parent / (s.R.name + "-Probe")).mkdir()
    expect((s.R.parent / (s.R.name + "-pROBE")).exists(), "FFS_TEST_VOL2 must be case-insensitive")


def case_scenario(name):
    """left: case-sensitive, right: case-insensitive"""
    s = Scenario(name)
    s.write("L/Docs/a.txt", "a", now() - 5000)
    s.write("L/docs/b.txt", "b", now() - 5000)
    expect(len(list(s.L.iterdir())) == 2, "FFS_TEST_BASE must be case-sensitive")
    case_insensitive_target(s)
    return s


@test
def db3_case_variant_folders_are_reported():
    s = case_scenario("db3-report")
    r = s.run()  # one warning is always there: "database file is not available"
    expect("errors=0 warnings=1" not in r.out, "two folders were merged into one without a word", r)


@test
def db3_case_variant_folders_survive_the_next_syncs():
    s = case_scenario("db3-twice")
    out = "".join(s.run(delete="permanent").out + "-------- next sync:\n" for _ in range(3))
    expect({"Docs/a.txt", "docs/b.txt"} <= set(s.tree("L")), f"source tree was restructured: {sorted(s.tree('L'))}\n" + out)


@test
def db3_filtered_file_in_case_variant_folder_survives():
    s = case_scenario("db3-filter")
    s.write("L/docs/private.key", "never copied anywhere")
    out = "".join(s.run(exclude="*.key", delete="permanent").out + "-------- next sync:\n" for _ in range(2))
    expect((s.L / "docs/private.key").exists(), "an excluded file without any other copy was deleted\n" + out)


@test
def db3_changed_file_in_case_variant_folder_survives():
    s = case_scenario("db3-change")
    s.run(delete="permanent")
    s.write("L/docs/b.txt", "changed b")
    s.write("L/docs/new.txt", "new")
    out = "".join(s.run(delete="permanent").out + "-------- next sync:\n" for _ in range(3))
    expect({"changed b", "new", "a"} <= set(s.tree("L").values()), f"content lost: {s.tree('L')}\n" + out)


@test
def db3_case_variant_files_are_kept():
    s = Scenario("db3-files")
    s.write("L/A.txt", "upper", now() - 5000)
    s.write("L/a.txt", "lower", now() - 5000)
    case_insensitive_target(s)
    out = "".join(s.run(delete="permanent").out + "-------- next sync:\n" for _ in range(3))
    expect((s.L / "A.txt").exists() and (s.L / "a.txt").exists(), "a file was lost\n" + out)
    expect((s.L / "A.txt").read_text() == "upper" and (s.L / "a.txt").read_text() == "lower", "a file was lost\n" + out)
    expect("errors=0" not in out.split("-------- next")[0], "no error reported\n" + out)


@test
def db3_control_folder_created_meanwhile_is_still_accepted():
    """forum topic 5266: someone else created the folder after the comparison (must keep working)"""
    s = Scenario("db3-meanwhile")
    s.write("L/d1/x.txt", "x")
    s.write("L/d2/y.txt", "y")
    r = s.run(f"hook=LOG Creating folder .*d1::mkdir '{s.R}/d2'")
    expect("errors=0" in r.out and s.read("R/d2/y.txt") == "y", "should be accepted", r)


# ------------------------------------------------ database-5: names with broken UTF-8 ------------------------------------------------
def latin1_env():
    """macOS file systems refuse such names, so a small library shows '%E9' on disk as byte 0xE9 to the engine (see latin1_names.c)"""
    lib = os.environ.get("FFS_LATIN1_LIB", "/Volumes/RAMDisk/_claude-test-ffs-data-safety/db/latin1_names.dylib")
    expect(Path(lib).exists(), "build latin1_names.c first")
    return {"DYLD_INSERT_LIBRARIES": lib}


@test
def db5_different_broken_names_are_different_files():
    s = Scenario("db5-pair")
    s.write("L/caf%E9.txt", "e acute", now() - 1000)
    s.write("R/caf%E8.txt", "e grave, only copy", now() - 5000)
    r = s.run(env=latin1_env(), delete="permanent")
    expect("e grave, only copy" in s.tree("R").values(), f"one file replaced a different one: {s.tree('R')}", r)


@test
def db5_same_size_and_time_is_not_equal():
    s = Scenario("db5-equal")
    t = now() - 5000
    s.write("L/caf%E9.txt", "aaaa", t)
    s.write("R/caf%E8.txt", "bbbb", t)
    r = s.run(env=latin1_env(), delete="permanent")
    expect(not r.has(r"PLAN    equal file"), "two different files are called equal", r)


@test
def db5_later_sync_with_database_is_safe():
    """With a database both files are new, so today this is a conflict already: nothing may be lost."""
    s = Scenario("db5-db")
    s.write("L/o.txt", "o", now() - 5000)
    s.run(env=latin1_env())
    s.write("L/caf%E9.txt", "e acute", now() - 1000)
    s.write("R/caf%E8.txt", "e grave, only copy", now() - 5000)
    r = s.run(env=latin1_env(), delete="permanent")
    expect("e grave, only copy" in s.tree("R").values() and "e acute" in s.tree("L").values(), "one file replaced a different one", r)


@test
def db5_different_broken_folder_names_are_different_folders():
    s = Scenario("db5-dir")
    s.write("L/caf%E9/f.txt", "e acute", now() - 1000)
    s.write("R/caf%E8/f.txt", "e grave, only copy", now() - 5000)
    r = s.run(env=latin1_env(), delete="permanent")
    expect("e grave, only copy" in s.tree("R").values(), f"one folder was merged into a different one: {s.tree('R')}", r)


@test
def db5_control_same_broken_name_still_matches():
    s = Scenario("db5-same")
    s.write("L/caf%E9.txt", "new", now() - 1000)
    s.write("R/caf%E9.txt", "old", now() - 5000)
    r = s.run(env=latin1_env(), delete="permanent")
    expect(r.has("overwrite-right") and s.read("R/caf%E9.txt") == "new", "files with the same name must be matched", r)


# ------------------------------------------------ database-6: symlink handling ------------------------------------------------
@test
def db6_follow_to_exclude_keeps_the_copy():
    s = Scenario("db6-mode")
    s.write("ext/f.txt", "f")
    (s.L / "data").symlink_to("../ext")
    s.write("L/o.txt", "o")
    s.run(symlinks="follow")
    expect(s.read("R/data/f.txt") == "f", "test setup")
    r = s.run(symlinks="exclude", delete="permanent")
    expect(s.read("R/data/f.txt") == "f", "excluding symlinks deleted the copy on the other side", r)


@test
def db6_file_link_follow_to_exclude_keeps_the_copy():
    s = Scenario("db6-file")
    s.write("ext/f.txt", "f")
    (s.L / "f.txt").symlink_to("../ext/f.txt")
    s.write("L/o.txt", "o")
    s.run(symlinks="follow")
    r = s.run(symlinks="exclude", delete="permanent")
    expect(s.read("R/f.txt") == "f", "excluding symlinks deleted the copy on the other side", r)


@test
def db6_folder_replaced_by_link_keeps_the_copy():
    """Same mode all the time (exclude is the default): the user moves a folder to another disk and leaves a link behind."""
    s = Scenario("db6-moved")
    s.write("L/data/f.txt", "f")
    s.write("L/o.txt", "o")
    s.run()
    os.rename(s.L / "data", s.root / "elsewhere")
    (s.L / "data").symlink_to("../elsewhere")
    r = s.run(delete="permanent")
    expect(s.read("R/data/f.txt") == "f", "an excluded link counts as a deleted folder", r)


@test
def db6_control_name_filter_keeps_the_copy():
    s = Scenario("db6-filter")
    s.write("L/data/f.txt", "f")
    s.write("L/o.txt", "o")
    s.run()
    r = s.run(exclude="/data", delete="permanent")
    expect(s.read("R/data/f.txt") == "f" and s.read("L/data/f.txt") == "f", "an excluded folder was changed", r)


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
