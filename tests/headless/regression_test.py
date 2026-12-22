"""Regression tests for the data-safety audit. Each test states the CORRECT behaviour, so it fails on an engine that has the bug.

Usage (inside run_sandboxed.sh, see README.md):   python3 regression_test.py [test name ...]
    FFS_DRIVER=<path>    engine build to test
    FFS_TEST_VOL2=<dir>  folder on another volume, for the cross-volume cases
"""
import csv
import io
import os
import re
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
def filter_change_reaches_siblings_of_nested_folder():
    """An excluded folder must not hide its siblings on any level, nor the siblings of its parent."""
    s = Scenario("refilter-nested")
    for d in ("p/a", "p/b", "q/a", "q/b"):
        s.write(f"R/{d}/x.txt", d)
    r = s.run("act=refilter:/p/a/|/p/b/|/q/a/", **MIRROR)
    expect(s.read("R/p/a/x.txt") == "p/a" and s.read("R/p/b/x.txt") == "p/b" and s.read("R/q/a/x.txt") == "q/a", "an excluded folder was deleted", r)
    expect(s.read("R/q/b/x.txt") is None, "the folder that is not excluded should be deleted", r)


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
def manual_delete_updates_direction_right_side():
    """Two way, other side: deleting the right copy of an in-sync file by hand must delete the left copy."""
    s = Scenario("mandel-right")
    t = now() - 1000
    for side in "LR":
        s.write(f"{side}/a.txt", "x", t); s.write(f"{side}/keep.txt", "k", t)
    s.run()
    r = s.run("act=delete:R:a.txt")
    expect(s.read("L/a.txt") is None and s.read("L/keep.txt") == "k", "deletion was not propagated", r)


@test
def manual_delete_updates_direction_symlink():
    s = Scenario("mandel-link")
    for side in (s.L, s.R):
        (side / "link").symlink_to("target"); os.utime(side / "link", (now() - 1000,) * 2, follow_symlinks=False)
    r = s.run("act=delete:R:link", symlinks="link", **MIRROR)
    expect((s.R / "link").is_symlink(), "the link is still missing after a 'successful' mirror sync", r)


@test
def manual_delete_of_folder_updates_children():
    """Two way: deleting an in-sync folder by hand must be propagated with all its contents."""
    s = Scenario("mandel-folder")
    t = now() - 1000
    for side in "LR":
        s.write(f"{side}/d/a.txt", "x", t); s.write(f"{side}/d/sub/b.txt", "y", t); s.write(f"{side}/keep.txt", "k", t)
    s.run()
    r = s.run("act=delete:L:d")
    expect(s.tree("R") == {"keep.txt": "k"}, "deletion was not propagated", r)
    expect(s.tree("L") == {"keep.txt": "k"}, "deletion was undone", r)


@test
def manual_delete_of_folder_keeps_new_file_on_other_side():
    """Two way: a file that exists only on the right was never in sync, so deleting its left parent folder must not delete it."""
    s = Scenario("mandel-folder-new")
    t = now() - 1000
    for side in "LR":
        s.write(f"{side}/d/a.txt", "x", t)
    s.run()
    s.write("R/d/new.txt", "only copy")
    r = s.run("act=delete:L:d")
    expect(s.read("R/d/new.txt") == "only copy", "the only copy of a new file was deleted", r)
    expect(s.read("R/d/a.txt") is None, "deletion was not propagated", r)


@test
def copy_to_symlink_creates_missing_parent():
    s = Scenario("copyto-link")
    s.write("L/sub/a.txt", "x"); (s.L / "sub/link").symlink_to("a.txt")
    r = s.run(f"act=copyto:L:sub/link:0:{s.root}/T", symlinks="link", plan=1, **MIRROR)
    expect("EXCEPTION" not in r.out, "crash", r)
    expect((s.root / "T/sub/link").is_symlink(), "link was not copied", r)


@test
def copy_to_symlink_failure_is_reported():
    """A symlink that can't be copied is an error message, not a crash."""
    s = Scenario("copyto-link-gone")
    (s.L / "link").symlink_to("a.txt"); (s.root / "T").mkdir()
    r = s.run(f"hook=LOG Creating symbolic link::mv '{s.L}/link' '{s.root}/link-aside'",
              f"act=copyto:L:link:0:{s.root}/T", symlinks="link", plan=1, **MIRROR)
    expect("HOOK" in r.out, "test setup: hook did not run", r)
    expect("EXCEPTION" not in r.out and "errors=1" in r.out, "the failure was not reported as an error", r)


@test
def copy_to_symlink_failure_keeps_existing_target():
    """'Copy to' with overwrite must not delete the existing target if the symlink can't be created."""
    s = Scenario("copyto-link-keep")
    (s.L / "link").symlink_to("a.txt"); s.write("T/link", "earlier copy")
    r = s.run(f"hook=LOG Creating symbolic link::mv '{s.L}/link' '{s.root}/link-aside'",
              f"act=copyto:L:link:1:{s.root}/T", symlinks="link", plan=1, **MIRROR)
    expect("HOOK" in r.out, "test setup: hook did not run", r)
    expect(s.tree("T") == {"link": "earlier copy"}, "the existing target was deleted, or something was left behind", r)


@test
def copy_to_symlink_overwrites_existing_target():
    s = Scenario("copyto-link-over")
    (s.L / "link").symlink_to("a.txt"); s.write("T/link", "earlier copy")
    r = s.run(f"act=copyto:L:link:1:{s.root}/T", symlinks="link", plan=1, **MIRROR)
    expect("errors=0" in r.out and os.listdir(s.root / "T") == ["link"], "copy failed, or a temporary item was left behind", r)
    expect((s.root / "T/link").is_symlink() and os.readlink(s.root / "T/link") == "a.txt", "the target was not replaced", r)


@test
def copy_to_symlink_without_overwrite_keeps_existing_target():
    s = Scenario("copyto-link-noover")
    (s.L / "link").symlink_to("a.txt"); s.write("T/link", "earlier copy")
    r = s.run(f"act=copyto:L:link:0:{s.root}/T", symlinks="link", plan=1, **MIRROR)
    expect(s.tree("T") == {"link": "earlier copy"} and "errors=1" in r.out, "the existing target should stay, with an error", r)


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
def read_error_on_right_protects_item_with_other_case():
    """The same with sides swapped, two way: an item that can't be read on the right was not deleted there."""
    s = Scenario("readerr-case-right")
    t = now() - 1000
    for side in "LR":
        s.write(f"{side}/abc.txt", "only good copy", t); s.write(f"{side}/keep.txt", "k", t)
    s.run(symlinks="follow")
    s.remove("R/abc.txt"); (s.R / "ABC.txt").symlink_to("missing-target")
    r = s.run(symlinks="follow")
    expect(s.read("L/abc.txt") == "only good copy", "the good copy was deleted", r)


def deleted_folder_with_unreadable_item(folder, side="R", **opts):
    """<folder> was in sync, then an item on <side> becomes a broken link and the other side's "F" is deleted"""
    other = "L" if side == "R" else "R"
    s = Scenario(f"readerr-parent-{side}")
    for f in ("F/a.txt", f"{folder}/item.txt", f"{folder}/b.txt", "keep.txt"):
        s.write("L/" + f, "x", now() - 1000)
    s.run(symlinks="follow", **opts)
    s.remove(f"{side}/{folder}/item.txt"); (s.root / side / folder / "item.txt").symlink_to("missing-target")
    s.remove(f"{other}/F")
    for n in range(2): #second run: folder must not be deleted after its other items are gone
        r = s.run(symlinks="follow", **opts)
        expect((s.root / side / folder / "item.txt").is_symlink(), f"run {n + 1}: unreadable item was deleted together with its folder", r)
        expect("errors=0" not in r.out, "test setup: item should not be readable", r)
        expect(not (s.root / side / "F/a.txt").exists() and not (s.root / side / folder / "b.txt").exists(), "the other items should be deleted", r)
        expect(not (s.root / other / "F").exists(), "the deleted folder came back", r)


@test
def read_error_protects_parent_folder_twoway():
    """An item that can't be read was never compared => don't delete it by deleting its folder."""
    for side in "RL":
        deleted_folder_with_unreadable_item("F", side)


@test
def read_error_protects_parent_folder_twoway_nested():
    for side in "RL":
        deleted_folder_with_unreadable_item("F/sub/deep", side)


@test
def read_error_protects_parent_folder_mirror():
    for folder in ("F", "F/sub/deep"):
        deleted_folder_with_unreadable_item(folder, **MIRROR)


@test
def read_error_does_not_block_new_folder():
    """One unreadable item in a new folder: all others are copied nevertheless."""
    for side, opts in (("L", {}), ("R", {}), ("L", MIRROR)):
        other = "L" if side == "R" else "R"
        s = Scenario("readerr-new-folder")
        s.write(f"{side}/new/a.txt", "a", now() - 1000); s.write(f"{side}/new/sub/b.txt", "b", now() - 1000)
        (s.root / side / "new/link").symlink_to("missing-target"); (s.root / side / "new/sub/link").symlink_to("missing-target")
        r = s.run(symlinks="follow", **opts)
        expect(s.read(f"{other}/new/a.txt") == "a" and s.read(f"{other}/new/sub/b.txt") == "b", "readable items were not copied", r)
        expect((s.root / side / "new/link").is_symlink() and not os.path.lexists(s.root / other / "new/link"), "unexpected change of the link", r)
        #folder exists on both sides now => sync normally
        s.remove(f"{side}/new/a.txt")
        s.write(f"{side}/new/c.txt", "c")
        r = s.run(symlinks="follow", delete="permanent", **{k: v for k, v in opts.items() if k != "delete"})
        expect(not (s.root / other / "new/a.txt").exists() and s.read(f"{other}/new/c.txt") == "c", "folder on both sides should sync normally", r)


@test
def read_error_protects_item_with_other_unicode_form():
    s = Scenario("readerr-unicode")
    (s.L / "Caf\u00e9.txt").symlink_to("missing-target")
    s.write("R/Cafe\u0301.txt", "only good copy")
    r = s.run(symlinks="follow", **MIRROR)
    expect(s.read("R/Cafe\u0301.txt") == "only good copy", "the good copy was deleted", r)


@test
def read_error_protects_item_in_folder_with_other_case():
    """Folder and file name differ; also a whole folder on the right is protected if its left counterpart can't be read."""
    s = Scenario("readerr-folder-case")
    (s.L / "Dir").mkdir()
    (s.L / "Dir/ABC").symlink_to("missing-target"); (s.L / "Dir/SUB").symlink_to("missing-target")
    s.write("R/dir/abc", "only good copy"); s.write("R/dir/sub/x.txt", "only good copy 2"); s.write("R/dir/extra.txt", "surplus")
    r = s.run(symlinks="follow", **MIRROR)
    files = sorted(v for v in s.tree("R").values() if v != "<dir>")
    expect(files == ["only good copy", "only good copy 2"], f"wrong files left: {files}", r)


@test
def read_error_protects_item_from_similar_name():
    """'ABC.txt' can't be read and 'abc.txt' is another file: it must not replace the right copy of 'ABC.txt'."""
    s = Scenario("readerr-similar")
    (s.L / "ABC.txt").symlink_to("missing-target"); s.write("L/abc.txt", "another file!", now())
    s.write("R/ABC.txt", "only good copy", now() - 5000)
    r = s.run(symlinks="follow", **MIRROR)
    expect(s.read("R/ABC.txt") == "only good copy", "the good copy was overwritten", r)


@test
def read_error_protects_item_with_same_case():
    s = Scenario("readerr-same")
    (s.L / "abc.txt").symlink_to("missing-target")
    s.write("R/abc.txt", "only good copy")
    r = s.run(symlinks="follow", **MIRROR)
    expect(s.read("R/abc.txt") == "only good copy", "the good copy was deleted", r)


@test
def read_error_keeps_db_entry_with_special_names():
    """The same as with '|' for all other characters that have a meaning in a filter phrase, e.g. at the begin or end only."""
    names = ["line\nbreak", "colon:", "colons::", " blank-left", "blank-right ", "tab\t", "star*", "*", "ques?tion", "back\\slash", "|", ":", "plain"]
    s = Scenario("readerr-special")
    for n in names:
        s.write(f"L/{n}/f.txt", "x"); s.write(f"L/sub/{n}/f.txt", "x")
    s.write("L/other.txt", "1")
    r = s.run()
    dirs = [d for n in names for d in (n, f"sub/{n}")]
    missing = [d for d in dirs if s.read(f"R/{d}/f.txt") != "x"]
    expect(not missing, f"test setup: not copied: {missing}", r)
    for d in dirs:
        for side in (s.L, s.R):
            os.chmod(side / d, 0)
    s.write("L/other.txt", "22", now() + 100)
    s.run()
    for d in dirs:
        for side in (s.L, s.R):
            os.chmod(side / d, 0o755)
    for d in dirs:
        s.remove(f"L/{d}/f.txt")
    r = s.run()
    undone = [d for d in dirs if s.read(f"R/{d}/f.txt") is not None or s.read(f"L/{d}/f.txt") is not None]
    expect(not undone, f"the deletion was undone instead of propagated: {undone}", r)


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
def unmounted_source_with_own_files_only_is_an_error():
    """FreeFileSync itself may have left a database or lock file in the mount point folder: still no proof that the volume is there."""
    for own in (".sync.ffs_db", "sync.ffs_lock", "a.txt.12ab.ffs_tmp"):
        s = Scenario("source-unmounted-own-files")
        for i in range(10):
            s.write(f"L/f{i:02}.txt", "x" * 1000)
        r = s.run(f"hook=LOG Synchronizing::mv '{s.L}' '{s.root}/unplugged'; mkdir '{s.L}'; touch '{s.L}/{own}'", locks=0, **MIRROR)
        expect("errors=0" not in r.out, f"{own}: only {len(s.tree('R'))} of 10 files were copied, but no error was reported", r)


@test
def empty_remote_source_is_no_error():
    """FTP, SFTP, Google Drive: there are no mount points, so a source folder may become empty."""
    s = Scenario("source-remote-empty")
    s.write("L/only.txt", "x")
    r = s.run(f"hook=LOG Synchronizing::mv '{s.L}/only.txt' '{s.root}/aside.txt'", left=f"remote:{s.L}", locks=0, variant="update", delete="permanent")
    expect("not existing" in r.out and "errors=0" in r.out and s.tree("R") == {}, "one deleted file should be ignored", r)


@test
def vanished_remote_source_is_an_error():
    s = Scenario("source-remote-gone")
    s.write("L/only.txt", "x")
    r = s.run(f"hook=LOG Synchronizing::mv '{s.L}' '{s.root}/gone'", left=f"remote:{s.L}", locks=0, variant="update", delete="permanent")
    expect("errors=0" not in r.out, "source folder is not accessible, but no error was reported", r)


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


def unsupported_move(name, *hooks, **opts):
    """a.txt was moved on the left (FTP, SFTP, Google Drive), but the target doesn't support moving it"""
    s = Scenario(name)
    s.write("L/old/a.txt", "precious", now() - 5000); s.write("L/old/b.txt", "b", now() - 5000); s.write("L/new/c.txt", "c", now() - 5000)
    s.run(left=f"remote:{s.L}", delete="permanent")
    expect(s.read("R/old/a.txt") == "precious", "test setup: first sync failed")
    os.rename(s.L / "old/a.txt", s.L / "new/a.txt")
    (s.root / "unplugged").mkdir()
    env = failing_system_call(s, """
        static int myRename(const char* from, const char* to)
        {
            if (!strcmp(from, "%s")) { fprintf(stderr, "TEST move not supported\\n"); errno = EXDEV; return -1; }
            return rename(from, to);
        }
        REPLACE(myRename, rename)""" % (s.R / "old/a.txt"))
    r = s.run(*(h.format(L=s.L, aside=s.root / "unplugged") for h in hooks), env=env, left=f"remote:{s.L}", locks=0, delete="permanent", **opts)
    expect(r.has("PLAN    move-right-to") and "TEST move not supported" in r.out, "test setup: the move should have been tried", r)
    return s, r


@test
def vanished_remote_source_during_move_keeps_target_file():
    """An empty remote folder is accepted as available, e.g. the disk behind an SFTP folder is not mounted: look for the source file itself."""
    unplug = "hook=LOG Synchronizing::mv '{L}'/* '{aside}/'"
    s, r = unsupported_move("source-remote-move", unplug)
    expect("precious" in (s.read("R/old/a.txt"), s.read("R/new/a.txt")), "the target file was deleted although the source is gone", r)
    expect("errors=1 " in r.out, "exactly one error should be reported", r)
    for d in ("old", "new"):
        os.rename(s.root / "unplugged" / d, s.L / d)
    r = s.run(left=f"remote:{s.L}", delete="permanent")
    expect(s.tree("R") == s.tree("L") and s.read("R/new/a.txt") == "precious", "the next sync should finish the move", r)

    s, r = unsupported_move("source-remote-move-back", unplug, "hook=^ERROR::mv '{aside}'/* '{L}/'", onerror="retry:1")
    expect("errors=0" in r.out and s.tree("R") == s.tree("L") and s.read("R/new/a.txt") == "precious", "the retry should have finished the move", r)


@test
def unsupported_move_with_existing_source_is_copy_and_delete():
    s, r = unsupported_move("source-remote-move-ok")
    expect("errors=0" in r.out and s.tree("R") == s.tree("L") and s.read("R/new/a.txt") == "precious", "copy + delete should have replaced the move", r)
    expect("items=2/2 bytes=8/8" in r.out, "wrong statistics", r)


@test
def unreadable_source_keeps_directly_overwritten_file():
    """Without temporary file the old version is deleted first: only after the source could really be read, not just found."""
    for opts in (dict(failsafe=0), dict(right="cloud:")):
        s = Scenario("source-unreadable")
        if "right" in opts:
            opts["right"] += str(s.R)
        f = s.write("L/a.txt", "new version", now()); s.write("R/a.txt", "old", now() - 5000)
        s.write("L/b.txt", "new version", now()); s.write("R/b.txt", "old", now() - 5000)
        s.write("L/empty.txt", "", now()); s.write("R/empty.txt", "old", now() - 5000)
        os.chmod(f, 0)
        try:
            r = s.run(**opts, **MIRROR)
        finally:
            os.chmod(f, 0o644)
        expect(s.read("R/a.txt") == "old", "the old version was deleted although the source can't be read", r)
        expect("errors=1 " in r.out, "exactly one error should be reported", r)
        expect("items=2/3 bytes=11/22" in r.out, "wrong progress: bytes read by the check must not count", r)
        expect(s.read("R/b.txt") == "new version" and s.read("R/empty.txt") == "", "the other files should be updated", r)
        r = s.run(**opts, **MIRROR)
        expect(s.read("R/a.txt") == "new version" and "errors=0" in r.out, "the next sync should work", r)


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


def pairs(s, count):
    """R1, R2, ... are archived by <count> folder pairs that share the versioning folder; L1, L2, ... stay empty"""
    for n in range(1, count + 1):
        (s.root / f"L{n}").mkdir()
        (s.root / f"R{n}").mkdir(exist_ok=True)
    s.L, s.R = s.root / "L1", s.root / "R1"
    more = {f"{side}{n}": s.root / f"{side[0].upper()}{n}" for n in range(2, count + 1) for side in ("left", "right")}
    return dict(more, variant="mirror", delete="versioning")


def files(folder):
    """{relative path: content} of all files, no matter where the folder is"""
    return {str(p.relative_to(folder)): p.read_text(errors="replace") for p in sorted(folder.rglob("*")) if p.is_file()}


@test
def versioning_of_three_pairs_time_stamp_styles():
    """Every colliding file gets its own time stamp, and a version keeps a name that the age/count limits understand."""
    stamp = r"\d{4}-\d\d-\d\d \d{6}"
    for style, pattern in (("file", rf"sub/x\.txt {stamp}\.txt"), ("folder", rf"{stamp}/sub/x\.txt")):
        s = Scenario(f"version-three-{style}")
        for p in "123":
            s.write(f"R{p}/sub/x.txt", f"content {p}")
        r = s.run(versdir=s.root / "V", versstyle=style, **pairs(s, 3))
        kept = files(s.root / "V")
        expect(sorted(kept.values()) == ["content 1", "content 2", "content 3"], f"a version was erased, left: {kept}", r)
        expect(all(re.fullmatch(pattern, name) for name in kept), f"unexpected names: {list(kept)}", r)


@test
def versioning_of_two_pairs_replace_style():
    """'Replace' has only one name per file: keep the version made first, and don't lose the second file."""
    s = Scenario("version-pairs-replace")
    for p in "12":
        s.write(f"R{p}/x.txt", f"content {p}")
    r = s.run(versdir=s.root / "V", versstyle="replace", **pairs(s, 2))
    expect(s.read("V/x.txt") == "content 1", f"wrong version: {s.tree('V')}", r)
    expect(s.read("R2/x.txt") == "content 2", "the second file is lost", r)
    expect("errors=1" in r.out, "the second file was not archived, but no error was reported", r)


@test
def versioning_of_names_that_differ_in_case():
    """Case-sensitive source, case-insensitive versioning folder: a.txt and A.txt are the same version path."""
    for style in ("file", "folder", "replace"):
        s = Scenario(f"version-case-{style}")
        v = other_volume(s)
        (VOL2 / "probe").write_text("")
        expect((VOL2 / "PROBE").exists(), "test setup: FFS_TEST_VOL2 must be case-insensitive")
        s.write("R/a.txt", "lower"); s.write("R/A.txt", "upper")
        expect(len(list(s.R.iterdir())) == 2, "test setup: FFS_TEST_BASE must be case-sensitive")
        r = s.run(variant="mirror", delete="versioning", versdir=v, versstyle=style)
        kept = list(files(v).values()) + list(files(s.R).values())
        expect({"lower", "upper"} <= set(kept), f"{style}: a version was erased, left: {kept}", r)
        if style != "replace":
            expect("errors=0" in r.out, f"{style}: should work without error", r)


@test
def versioning_of_names_that_differ_in_case_case_sensitive():
    """Case-sensitive versioning folder: no conflict, so no error either."""
    s = Scenario("version-case-sensitive")
    s.write("R/Sub/a.txt", "1"); s.write("R/sub/a.txt", "2"); s.write("R/b.txt", "3"); s.write("R/B.txt", "4")
    for n in range(2):
        r = s.run(variant="mirror", delete="versioning", versdir=s.root / "V", versstyle="replace")
        expect("errors=0" in r.out, "different files were taken for the same one", r)
        expect(files(s.root / "V") == {"Sub/a.txt": "1", "sub/a.txt": "2", "b.txt": "3", "B.txt": "4"}, "versions are missing", r)
        if n == 0: #second time: replace all of them
            s.write("R/Sub/a.txt", "1"); s.write("R/sub/a.txt", "2"); s.write("R/b.txt", "3"); s.write("R/B.txt", "4")


@test
def versioning_does_not_touch_version_with_same_time_stamp():
    """A second sync within the same second (or on another machine) must not replace the versions of the first."""
    for style in ("file", "folder"):
        s = Scenario(f"version-same-second-{style}")
        a = dict(variant="mirror", delete="versioning", versdir=s.root / "V", versstyle=style, time=now())
        s.write("R/x.txt", "first")
        s.run(**a)
        s.write("R/x.txt", "second")
        r = s.run(**a)
        expect(sorted(files(s.root / "V").values()) == ["first", "second"], f"left: {files(s.root / 'V')}", r)


@test
def versioning_of_same_file_twice_in_one_sync():
    """Two pairs with the same target: the second one archives the file that the first one has just created."""
    s = Scenario("version-same-source")
    s.write("L/x.txt", "new", now() - 100); s.write("R/x.txt", "old", now() - 5000)
    (s.root / "L2").mkdir()
    r = s.run(left2=s.root / "L2", right2=s.R, variant="mirror", delete="versioning", versdir=s.root / "V", versstyle="file")
    kept = sorted(files(s.root / "V").values())
    expect(kept == ["new", "old"], f"a version was erased, left: {kept}", r)


@test
def versioning_retry_after_error_uses_same_name():
    """Retrying the same file must finish its version instead of adding another one or failing with 'already existing'."""
    for style in ("file", "folder", "replace"):
        s = Scenario(f"version-retry-{style}")
        v = other_volume(s)
        s.write("R/sub/a.txt", "content"); os.chmod(s.R / "sub", 0o555) #copy to other volume works, but deleting the source fails
        try:
            r = s.run(variant="mirror", delete="versioning", versdir=v, versstyle=style, onerror="retry:2")
        finally:
            os.chmod(s.R / "sub", 0o755)
        expect(s.read("R/sub/a.txt") == "content", "test setup: source should not be deletable", r)
        expect(list(files(v).values()) == ["content"], f"{style}: expected exactly one version, found {files(v)}", r)


@test
def versioning_retry_does_not_replace_version_of_other_file():
    """a.txt fails, A.txt is archived, a.txt is tried again: both have the same name in a case-insensitive versioning folder."""
    s = Scenario("version-retry-other")
    v = other_volume(s)
    exe = compile_test(s, "versioning_retry_test", engine=True)
    lower, upper = s.write("R1/a.txt", "lower"), s.write("R2/A.txt", "upper")
    rc, out = run_exe(s, exe, v, "replace", f"chmod:0:{v}", f"{lower}:a.txt", f"chmod:755:{v}", f"{upper}:A.txt", f"{lower}:a.txt")
    expect(re.findall("^(?:ok|error)$", out, re.M) == ["error", "ok", "error"], "the retry should fail\n" + out)
    expect(list(files(v).values()) == ["upper"] and s.read("R1/a.txt") == "lower", f"a version was erased, left: {files(v)}\n" + out)


@test
def versioning_retry_is_not_blocked_by_failed_file():
    """a.txt leaves a partial version behind, then a second file with the same version path is rejected: this must not stop the retry of a.txt."""
    for style, other, results in (("replace", "a.txt", ["error", "error", "ok"]), ("replace", "A.txt", ["error", "error", "ok"]), ("file", "a.txt", ["error", "ok", "ok"])):
        s = Scenario("version-retry-blocked")
        v = other_volume(s)
        exe = compile_test(s, "versioning_retry_test", engine=True)
        first, second = s.write("R1/a.txt", "first"), s.write(f"R2/{other}", "second")
        rc, out = run_exe(s, exe, v, style, f"chmod:555:{s.root}/R1", f"{first}:a.txt", f"{second}:{other}", f"chmod:755:{s.root}/R1", f"{first}:a.txt")
        expect(re.findall("^(?:ok|error)$", out, re.M) == results, f"{style}, {other}: unexpected results\n" + out)
        kept = files(v)
        expect(sorted(kept.values()) == (["first"] if style == "replace" else ["first", "second"]), f"{style}, {other}: found {kept}\n" + out)
        expect(not first.exists() and second.exists() == (style == "replace"), f"{style}, {other}: wrong sources left\n" + out)


def locked_source(s, versdir, **opts):
    """archive the item in R/sub (style Replace), but make taking it out of its folder fail"""
    (s.L / "sub").mkdir()
    os.chmod(s.R / "sub", 0o555)
    try:
        return s.run(variant="mirror", delete="versioning", versdir=versdir, versstyle="replace", **opts)
    finally:
        os.chmod(s.R / "sub", 0o755)


@test
def failed_archive_keeps_previous_version():
    """Same volume: if the new version can't be moved to the versioning folder, the previous one must stay."""
    s = Scenario("version-fail")
    s.write("V/sub/a.txt", "version 1"); s.write("R/sub/a.txt", "version 2")
    r = locked_source(s, s.root / "V")
    expect(s.read("R/sub/a.txt") == "version 2" and "errors=0" not in r.out, "test setup: archiving should have failed", r)
    expect(files(s.root / "V") == {"sub/a.txt": "version 1"}, f"the previous version is gone: {files(s.root / 'V')}", r)


@test
def failed_archive_keeps_previous_version_symlink():
    s = Scenario("version-fail-link")
    for d, target in (("V", "version 1"), ("R", "version 2")):
        (s.root / d / "sub").mkdir(parents=True); (s.root / d / "sub/link").symlink_to(target)
    r = locked_source(s, s.root / "V", symlinks="link")
    expect(os.readlink(s.R / "sub/link") == "version 2" and "errors=0" not in r.out, "test setup: archiving should have failed", r)
    left = {p.name: os.readlink(p) for p in (s.root / "V/sub").iterdir()}
    expect(left == {"link": "version 1"}, f"the previous version is gone: {left}", r)


@test
def failed_archive_keeps_previous_version_other_volume():
    s = Scenario("version-fail-vol")
    v = other_volume(s)
    (v / "a.txt").write_text("version 1")
    os.chmod(s.write("R/a.txt", "version 2"), 0)
    r = s.run(variant="mirror", delete="versioning", versdir=v, versstyle="replace")
    expect((s.R / "a.txt").exists() and "errors=0" not in r.out, "test setup: archiving should have failed", r)
    expect(files(v) == {"a.txt": "version 1"}, f"the previous version is gone: {files(v)}", r)


@test
def versioning_replaces_previous_version():
    """Style Replace, files and symlinks, same and other volume: new version arrives, nothing else is left behind."""
    s = Scenario("version-replace-all")
    for v in (s.root / "V", other_volume(s)):
        (v / "sub").mkdir(parents=True)
        (v / "sub/a.txt").write_text("version 1"); (v / "sub/link").symlink_to("target 1")
        s.write("R/sub/a.txt", "version 2"); (s.R / "sub/link").symlink_to("target 2")
        r = s.run(variant="mirror", delete="versioning", versdir=v, versstyle="replace", symlinks="link")
        expect(s.tree("R") == {} and "errors=0" in r.out, "source not archived", r)
        expect(sorted(p.name for p in (v / "sub").iterdir()) == ["a.txt", "link"], "unexpected items", r)
        expect((v / "sub/a.txt").read_text() == "version 2" and os.readlink(v / "sub/link") == "target 2", "wrong version", r)


@test
def versioning_never_replaces_a_folder():
    s = Scenario("version-folder")
    s.write("V/a.txt/inner.txt", "keep"); s.write("R/a.txt", "file")
    r = s.run(variant="mirror", delete="versioning", versdir=s.root / "V", versstyle="replace")
    expect(files(s.root / "V") == {"a.txt/inner.txt": "keep"} and s.read("R/a.txt") == "file" and "errors=1" in r.out, "should be an error", r)


@test
def cancelled_archive_same_volume():
    s = Scenario("version-cancel-same")
    s.write("V/a.txt", "version 1"); s.write("R/a.txt", "version 2")
    r = s.run("cancel=LOG Moving file", variant="mirror", delete="versioning", versdir=s.root / "V", versstyle="replace")
    expect(r.rc == 2, "test setup: the sync should have been cancelled", r)
    state = (files(s.root / "V"), s.read("R/a.txt"))
    expect(state in (({"a.txt": "version 1"}, "version 2"), ({"a.txt": "version 2"}, None)), f"unexpected state: {state}", r)


@test
def version_count_limit():
    """The limit counts the versions of one file; a folder that is named like a time stamp doesn't change that."""
    s = Scenario("version-count")
    for sub in ("", "2012-05-15 131513/"):
        for day in (1, 2, 3):
            s.write(f"V/{sub}a.txt 2026-01-0{day} 120000.txt", f"{sub}{day}")
    s.write("V/2026-01-04 120000/b.txt", "b old"); s.write("V/2026-01-05 120000/b.txt", "b mid"); s.write("V/2026-01-06 120000/b.txt", "b new")
    s.write("R/other.txt", "x")
    r = s.run(variant="mirror", delete="versioning", versdir=s.root / "V", versstyle="file", countmax=2)
    left = set(files(s.root / "V").values())
    expect(left == {"2", "3", "2012-05-15 131513/2", "2012-05-15 131513/3", "b mid", "b new", "x"}, f"wrong versions left: {left}", r)


# ------------------------------------------------ native.cpp, file_io.cpp ------------------------------------------------
def failing_system_call(s, code):
    """environment for the driver: replace system calls (macOS only)"""
    src = s.write("inject/inject.c", """
        #include <errno.h>
        #include <fcntl.h>
        #include <limits.h>
        #include <stdio.h>
        #include <string.h>
        #include <unistd.h>
        #define REPLACE(fun, orig) __attribute__((used, section("__DATA,__interpose"))) static struct { const void* a; const void* b; } ip_##orig = {(const void*)fun, (const void*)orig};
        """ + code)
    lib = src.with_suffix(".dylib")
    subprocess.run(["clang", "-dynamiclib", "-o", lib, src], check=True, env={**os.environ, "TMPDIR": str(src.parent)})
    return {"DYLD_INSERT_LIBRARIES": str(lib)}


def failing_chown(s, folder):
    """e.g. source folder is owned by root, but the sync isn't started by root"""
    return failing_system_call(s, """
        static int myChown(const char* path, uid_t uid, gid_t gid)
        {
            const char* folder = strstr(path, "%s");
            if (folder && !strcmp(folder, "%s")) { errno = EPERM; return -1; }
            return chown(path, uid, gid);
        }
        REPLACE(myChown, chown)""" % (folder, folder))


@test
def folder_permissions_that_cannot_be_copied_are_an_error():
    s = Scenario("folder-perms")
    s.write("L/private/a.txt", "x")
    s.write("L/private/sub/b.txt", "y")
    env = failing_chown(s, "/R/private")
    r = s.run(env=env, perms=1, **MIRROR)
    expect("errors=1 " in r.out + " ", "folder was created with the wrong permissions: should be reported exactly once", r)
    expect(s.tree("R") == s.tree("L"), f"content of the folder was not copied: {s.tree('R')}", r)
    r = s.run(env=env, perms=1, **MIRROR)
    expect(s.tree("R") == s.tree("L") and "errors=0" in r.out, "next sync should have nothing to do", r)


@test
def base_folder_permissions_that_cannot_be_copied_are_an_error():
    s = Scenario("base-folder-perms")
    s.write("L/a.txt", "x")
    s.write("L/sub/b.txt", "y")
    env = failing_chown(s, "/R/new")
    r = s.run(right=s.R / "new", env=env, perms=1, **MIRROR)
    expect("errors=1 " in r.out + " ", "base folder was created with the wrong permissions: should be reported exactly once", r)
    expect(s.tree("R/new") == s.tree("L"), f"folder pair was skipped: {s.tree('R/new')}", r)
    r = s.run(right=s.R / "new", env=env, perms=1, **MIRROR)
    expect(s.tree("R/new") == s.tree("L") and "errors=0" in r.out, "next sync should have nothing to do", r)


@test
def failed_close_is_not_repeated():
    """After close() has failed the descriptor is gone: closing it again may hit a file that another thread has just opened."""
    s = Scenario("close-fails")
    s.write("L/a.txt", "x")
    env = failing_system_call(s, """
        static int failedFd = -1;
        static int myClose(int fd)
        {
            char path[PATH_MAX] = "";
            if (fd == failedFd && fcntl(fd, F_GETFD) == -1)
                fprintf(stderr, "TEST closed twice\\n");
            else if (failedFd == -1 && fcntl(fd, F_GETPATH, path) == 0 && strstr(path, "/R/a") && (fcntl(fd, F_GETFL) & O_ACCMODE) == O_WRONLY)
            {
                failedFd = fd;
                close(fd);
                errno = ENOSPC;
                fprintf(stderr, "TEST close failed\\n");
                return -1;
            }
            return close(fd);
        }
        REPLACE(myClose, close)""")
    r = s.run(env=env, **MIRROR)
    expect("TEST close failed" in r.out and "errors=0" not in r.out, "test setup: writing the file should have failed", r)
    expect("TEST closed twice" not in r.out, "close() was called twice for the same descriptor", r)
    expect(s.tree("R") == {}, f"incomplete file left behind: {s.tree('R')}", r)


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


def source_fails_after_deletion(s, path="L/x.bin"):
    """environment: the first block is read twice: 1. as a check before the old target is deleted 2. for the copy => the second read fails, just once"""
    return failing_system_call(s, """
        static int firstBlocks = 0;
        static ssize_t myRead(int fd, void* buf, size_t len)
        {
            char path[PATH_MAX] = "";
            if (fcntl(fd, F_GETPATH, path) == 0 && !strcmp(path, "%s") && lseek(fd, 0, SEEK_CUR) == 0 && ++firstBlocks == 2)
            {
                fprintf(stderr, "TEST read failed\\n");
                errno = EIO;
                return -1;
            }
            return read(fd, buf, len);
        }
        REPLACE(myRead, read)""" % os.path.realpath(s.root / path))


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
    r = s.run("act=dir:r:x.bin", env=source_fails_after_deletion(s), failsafe=0, delete="permanent")
    source_survives_next_sync(s, r)


@test
def db2_failed_direct_copy_versioning():
    s = Scenario("db2-fail-versioning")
    reverted_change(s)
    r = s.run("act=dir:r:x.bin", env=source_fails_after_deletion(s), failsafe=0, delete="versioning", versdir=s.root / "V")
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
    expect(r.rc == 2, "test setup: should have been cancelled", r)
    # the old target is gone: the complete, but unverified new one is kept (see cancelled_verify_without_failsafe_copy_keeps_a_copy)
    expect((s.R / "x.bin").exists() and (s.R / "x.bin").stat().st_size == 600 << 20, "no complete copy left on the right", r)
    r2 = s.run(delete="permanent")
    expect((s.L / "x.bin").exists() and (s.R / "x.bin").exists() and not r2.plan, "both sides are the same: nothing to do", r2)
    s.remove("R/x.bin")
    r3 = s.run(delete="permanent")
    expect(not (s.L / "x.bin").exists(), "a real deletion is not propagated any more", r3)


@test
def db2_cancel_during_verify_direct_copy_versioning():
    """With versioning the unverified new target is removed, so nothing is left on the right."""
    s = Scenario("db2-verify-direct-vers")
    reverted_change(s, megabytes=600)
    r = s.run("act=dir:r:x.bin", "cancel=LOG Verifying", verify=1, failsafe=0, delete="versioning", versdir=s.root / "V")
    source_survives_next_sync(s, r)


@test
def db2_failed_direct_copy_to_the_left():
    """The same with sides swapped."""
    s = Scenario("db2-fail-left")
    t = now() - 5000
    s.write("R/x.bin", "good old version", t); s.write("R/other.txt", "o", t)
    s.run()
    s.write("L/x.bin", "unwanted change", t + 1000)
    r = s.run("act=dir:l:x.bin", env=source_fails_after_deletion(s, "R/x.bin"), failsafe=0, delete="permanent")
    expect(not (s.L / "x.bin").exists(), "test setup: the overwrite should have failed after the target was deleted", r)
    r2 = s.run(delete="permanent")
    expect(s.read("L/x.bin") == s.read("R/x.bin") == "good old version", "the failed overwrite was taken for a deletion by the user\n" + r.out, r2)


def changed_link(name):
    """L/ln is in sync, then replaced on the right; the caller syncs with act=dir:r to bring back the left version"""
    s = Scenario(name)
    t = now() - 5000
    (s.L / "ln").symlink_to("good")
    os.utime(s.L / "ln", (t, t), follow_symlinks=False)
    s.write("L/other.txt", "o", t)
    s.run(symlinks="link")
    expect((s.R / "ln").is_symlink(), "test setup")
    s.remove("R/ln")
    (s.R / "ln").symlink_to("unwanted")
    return s


def link_survives_next_sync(s, r):
    expect((s.L / "ln").is_symlink() and not (s.R / "ln").is_symlink(), "test setup: the overwrite should have failed after the deletion", r)
    r2 = s.run(symlinks="link", delete="permanent")
    expect((s.L / "ln").is_symlink(), "the surviving link was deleted\n" + r.out, r2)
    expect((s.R / "ln").is_symlink() and os.readlink(s.R / "ln") == "good", "the link was not copied again", r2)
    names = sorted(p.name for side in (s.L, s.R) for p in side.iterdir() if p.suffix != ".ffs_db")
    expect(names == ["ln", "ln", "other.txt", "other.txt"], f"unexpected items: {names}", r2)


@test
def db2_failed_symlink_overwrite():
    """Without temporary name (fail-safe copy is off) the old link is deleted first."""
    s = changed_link("db2-link")
    r = s.run("act=dir:r:ln", f"hook=PHASE 3::chmod +a 'everyone deny add_file' '{s.R}'",
              f"hook=^ERROR::chmod -N '{s.R}'", failsafe=0, symlinks="link", delete="permanent")
    link_survives_next_sync(s, r)


@test
def db2_failed_symlink_creation_keeps_old_link():
    """Fail-safe copy: the old link may only be deleted after the new one was created."""
    s = changed_link("db2-link-keep")
    r = s.run("act=dir:r:ln", f"hook=PHASE 3::chmod +a 'everyone deny add_file' '{s.R}'",
              f"hook=^ERROR::chmod -N '{s.R}'", symlinks="link", delete="permanent")
    expect("errors=1" in r.out, "test setup: the overwrite should have failed", r)
    expect(os.path.lexists(s.R / "ln") and os.readlink(s.R / "ln") == "unwanted", "the old link is gone although the new one was not created", r)


@test
def db2_symlink_overwrite_leaves_nothing_behind():
    for opts in (dict(), dict(failsafe=0), dict(delete="versioning"), dict(perms=1)):
        s = changed_link("db2-link-ok")
        r = s.run("act=dir:r:ln", symlinks="link", **{"delete": "permanent", "versdir": s.root / "V", **opts})
        expect("errors=0" in r.out and os.readlink(s.R / "ln") == "good", f"{opts}: link was not updated", r)
        expect(not [p for p in s.R.iterdir() if "ffs_tmp" in p.name], f"{opts}: temporary item left behind", r)
        r = s.run(symlinks="link", delete="permanent")
        expect(not r.plan, f"{opts}: both sides should be in sync", r)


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
    r = s.run(env=source_fails_after_deletion(s), failsafe=0, delete="permanent")
    expect(not (s.R / "x.bin").exists(), "test setup", r)
    r = s.run(delete="permanent")
    expect(s.read("L/x.bin") == "v2!", "source lost", r)


@test
def db2_control_retry_after_deletion_ends_in_sync():
    """The second attempt succeeds: the database must know the item afterwards (a deletion on the right is then propagated)."""
    s = Scenario("db2-retry")
    reverted_change(s)
    r = s.run("act=dir:r:x.bin", f"hook=^ERROR::test ! -e '{s.R}/x.bin' && echo target is gone", env=source_fails_after_deletion(s),
              failsafe=0, delete="permanent", onerror="retry:2")
    expect(r.has("-> target is gone"), "test setup: the first attempt should have failed after the target was deleted", r)
    expect(s.read("R/x.bin") == "good old version" and "errors=0" in r.out, "retry failed", r)
    s.remove("R/x.bin")
    r = s.run(delete="permanent")
    expect(not (s.L / "x.bin").exists(), "a real deletion is not propagated any more", r)


# ------------------------------------------------ database-2b: ...and the database can't be updated on both sides either ------------------------------------------------
DB = ".sync.ffs_db"


def add_second_pair(s):
    """the source folder is also in sync with another folder => its database has two sessions"""
    (s.root / "R2").mkdir()
    r = s.run(right=s.root / "R2")
    expect((s.root / "R2/x.bin").exists() and "errors=0" in r.out, "test setup: sync of second pair failed", r)


def second_pair_still_knows_last_state(s):
    s.remove("R2/other.txt")
    r = s.run(right=s.root / "R2", delete="permanent")
    expect(not (s.L / "other.txt").exists(), "the session of the other folder pair is lost: deletion was not propagated", r)


def broken_target_database(name, hook, repair, right="", second_pair=False, before=None, **opts):
    """the target's database fails from the moment the overwrite has failed until the sync is over"""
    s = Scenario(name)
    reverted_change(s)
    if second_pair:
        add_second_pair(s)
    db = s.R / DB
    if before:
        before(db)
    r = s.run("act=dir:r:x.bin", f"hook=^ERROR::{hook.format(R=s.R, db=db, root=s.root)}", env=source_fails_after_deletion(s),
              right=f"{right}{s.R}", **{"delete": "permanent", **opts})
    repair(s, db)
    expect(not [p for p in (*s.L.iterdir(), *s.R.iterdir()) if "ffs_tmp" in p.name], "temporary file left behind", r)
    source_survives_next_sync(s, r)
    if second_pair:
        second_pair_still_knows_last_state(s)
    return r


def unlock(s, db):
    subprocess.run(["chflags", "nouchg", db], check=True)


@test
def db2_target_database_fails_to_load():
    for opts in (dict(failsafe=0), dict(right="cloud:"), dict(failsafe=0, second_pair=True), dict(right="cloud:", second_pair=True), dict(failsafe=0, onerror="cancel")):
        r = broken_target_database("db2-load", "chmod 000 '{db}'", lambda s, db: os.chmod(db, 0o644), **opts)
        expect(r.rc == (2 if "onerror" in opts else 1), "test setup: unexpected result", r)


@test
def db2_target_database_never_loaded():
    """The database can't be read during comparison either: the session is not known, but the source's database has only one."""
    broken_target_database("db2-never", "true", lambda s, db: os.chmod(db, 0o644), before=lambda db: os.chmod(db, 0), failsafe=0)


@test
def db2_target_database_fails_to_save():
    for opts in (dict(), dict(second_pair=True), dict(onerror="cancel")):
        broken_target_database("db2-save", "chflags uchg '{db}'", unlock, right="cloud:", **opts)


@test
def db2_target_database_temporary_file_fails():
    """Both databases are written as temporary files first. See db2_failed_rename_after_deletion for the way the overwrite fails."""
    s = Scenario("db2-save-temp")
    reverted_change(s)
    r = s.run("act=dir:r:x.bin", f"hook=PHASE 3::chmod +a 'everyone deny delete,file_inherit' '{s.R}'",
              f"hook=^ERROR::chmod -N '{s.R}' '{s.R}'/*; chmod +a 'everyone deny add_file' '{s.R}'", delete="permanent")
    subprocess.run(["chmod", "-N", s.R], check=True)
    source_survives_next_sync(s, r)


@test
def db2_target_database_missing_for_a_moment():
    """The target is not mounted any more, but its empty mount point is there: no database file, no error. Then the volume comes back."""
    def remount(s, db):
        s.remove(f"R/{DB}")
        os.rename(s.root / "aside.db", db)
    broken_target_database("db2-missing", "mv '{db}' '{root}/aside.db'", remount, failsafe=0)


def deletion_reports_error(s, path, failed_checks):
    """environment: the item is deleted, but the reply is lost, and so are the next replies to 'does it still exist?'"""
    return failing_system_call(s, """
        #include <sys/stat.h>
        static int failedChecks = 0;
        static int myUnlink(const char* path)
        {
            const int rc = unlink(path);
            if (!strcmp(path, "%(path)s") && rc == 0)
            {
                failedChecks = %(count)d;
                fprintf(stderr, "TEST deleted with error\\n");
                errno = EIO;
                return -1;
            }
            return rc;
        }
        static int myLstat(const char* path, struct stat* info)
        {
            if (!strcmp(path, "%(path)s") && failedChecks > 0) { --failedChecks; errno = EIO; return -1; }
            return lstat(path, info);
        }
        REPLACE(myUnlink, unlink)
        REPLACE(myLstat, lstat)""" % dict(path=s.root / path, count=failed_checks))


@test
def db2_deletion_that_works_but_reports_an_error():
    for failed_checks in (1, 1000):  # the check after the error: 1. finds out that the item is gone 2. fails, too
        s = Scenario("db2-lost-reply")
        reverted_change(s)
        r = s.run("act=dir:r:x.bin", env=deletion_reports_error(s, "R/x.bin", failed_checks), failsafe=0, delete="permanent")
        expect("TEST deleted with error" in r.out and "errors=1 " in r.out, "test setup", r)
        source_survives_next_sync(s, r)

        s = changed_link("db2-lost-reply-link")
        r = s.run("act=dir:r:ln", env=deletion_reports_error(s, "R/ln", failed_checks), failsafe=0, symlinks="link", delete="permanent")
        expect("TEST deleted with error" in r.out and "errors=1 " in r.out, "test setup", r)
        link_survives_next_sync(s, r)


@test
def db2_control_failed_deletion_keeps_database_entry():
    """The old target is still there: nothing was lost, so the last synchronous state stays known."""
    s = Scenario("db2-not-deleted")
    reverted_change(s)
    r = s.run("act=dir:r:x.bin", f"hook=PHASE 3::chflags uchg '{s.R}/x.bin'", failsafe=0, delete="permanent")
    unlock(s, s.R / "x.bin")
    expect("errors=1 " in r.out and s.read("R/x.bin") == "unwanted change", "test setup: the deletion should have failed", r)
    r = s.run(plan=1)
    expect(r.has("PLAN    overwrite-left"), "the change on the right is not recognized any more", r)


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
def db3_case_variant_folders_with_parallel_threads():
    """The first folder may have been created by another thread that did not get to update the item yet."""
    for i in range(5):
        s = Scenario("db3-parallel")
        case_insensitive_target(s)
        for n in range(20):
            s.write(f"L/{n}/Docs/a.txt", "a", now() - 5000)
            s.write(f"L/{n}/docs/b.txt", "b", now() - 5000)
        before = s.tree("L")
        r = s.run(delete="permanent", parallel=8)
        expect("errors=20" in r.out, "each second folder should be reported", r)
        s.run(delete="permanent", parallel=8)
        r = s.run(delete="permanent", parallel=8)
        expect(s.tree("L") == before, "source tree was changed", r)


@test
def db3_case_variant_folders_right_to_left():
    s = case_scenario("db3-left")
    s.L, s.R = s.R, s.L
    r = s.run(delete="permanent")
    expect("errors=1" in r.out, "should be reported", r)
    r = s.run(delete="permanent")
    source = s.tree("L")  # tree() goes by folder name
    expect({"Docs/a.txt", "docs/b.txt"} <= set(source), f"source tree was restructured: {sorted(source)}", r)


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


@test
def db5_control_broken_name_differing_in_case_still_matches():
    s = Scenario("db5-case")
    s.write("L/CAF%E9.txt", "new", now() - 1000)
    s.write("R/caf%E9.txt", "old", now() - 5000)
    r = s.run(env=latin1_env(), delete="permanent")
    expect(len([f for f in s.tree("R").values() if f == "new"]) == 1 and "old" not in s.tree("R").values(), "should be the same file", r)


@test
def db5_control_genuine_replacement_character():
    """U+FFFD itself is a valid character: different Unicode normal forms must still match."""
    s = Scenario("db5-genuine")
    s.write("L/\ufffd e\u0301.txt", "new", now() - 1000)
    s.write("R/\ufffd \u00e9.txt", "old", now() - 5000)
    r = s.run(delete="permanent")
    expect(list(s.tree("R").values()) == ["new"], f"should be the same file: {s.tree('R')}", r)


@test
def db5_mirror_does_not_overwrite_a_different_file():
    s = Scenario("db5-mirror")
    s.write("L/caf%E9.txt", "e acute", now() - 1000)
    s.write("R/caf%E8.txt", "e grave", now() - 5000)
    r = s.run(env=latin1_env(), variant="mirror", delete="permanent")
    expect("e grave" in s.tree("R").values() and r.has("used by more than one item"), "should be left alone as a conflict", r)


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
