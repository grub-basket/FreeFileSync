"""Tests for configuration files: migration, merging, global settings. Each test states the CORRECT behaviour, so it fails on an engine that has the bug.

Usage (inside run_sandboxed.sh, see README.md):   python3 config_test.py [test name ...]
    FFS_CONFIG_DRIVER=<path>   config_driver made by build_config.sh
The global_* tests drive a copy of the calls in application.cpp (see config_driver.cpp), not application.cpp itself.
"""
import os
import re
import subprocess
from xml.sax.saxutils import escape
import regression_test as base
from ffstest import Scenario, Result, now

DRIVER = os.environ.get("FFS_CONFIG_DRIVER", "/Volumes/RAMDisk/_claude-test-ffs-data-safety/config/config_driver")
base.TESTS.clear()
test, expect = base.test, base.expect


def run(s, *args):
    r = subprocess.run([DRIVER, *map(str, args)], capture_output=True, text=True, errors="replace", timeout=120, env={**os.environ, **s.env})
    return Result(r.returncode, r.stdout + r.stderr)


def compare_xml(variant):
    return f"<Compare><Variant>{variant}</Variant><Symlinks>Exclude</Symlinks><IgnoreTimeShift/></Compare>"


def filter_xml(include="*", exclude=""):
    items = lambda text: "".join(f"<Item>{escape(x)}</Item>" for x in text.split("|") if x)
    return (f'<Filter><Include>{items(include)}</Include><Exclude>{items(exclude)}</Exclude><SizeMin Unit="None">0</SizeMin>'
            f'<SizeMax Unit="None">0</SizeMax><TimeSpan Type="None">0</TimeSpan></Filter>')


def sync19_xml(variant, custom=None):
    """as written by FreeFileSync 12.5 (XmlFormat 19). custom: (LeftOnly, RightOnly, LeftNewer, RightNewer, Different, Conflict)"""
    names = ("LeftOnly", "RightOnly", "LeftNewer", "RightNewer", "Different", "Conflict")
    cust = "<CustomDirections>" + "".join(f"<{n}>{d}</{n}>" for n, d in zip(names, custom)) + "</CustomDirections>" if custom else ""
    return (f"<Synchronize><Variant>{variant}</Variant>{cust}<DetectMovedFiles>false</DetectMovedFiles>"
            f'<DeletionPolicy>Permanent</DeletionPolicy><VersioningFolder Style="Replace"/></Synchronize>')


MIRROR23 = ('<Synchronize><Differences LeftOnly="right" LeftNewer="right" RightNewer="right" RightOnly="right"/>'
            '<DeletionPolicy>Permanent</DeletionPolicy><VersioningFolder Style="Replace"/></Synchronize>')


def config(s, name, fmt, compare, sync, pairs, filt=None):
    """pairs: [(left, right, extra xml)]"""
    batch = name.endswith(".ffs_batch")
    text = (f'<?xml version="1.0" encoding="utf-8"?><FreeFileSync XmlType="{"BATCH" if batch else "GUI"}" XmlFormat="{fmt}"><Notes/>'
            f"{compare_xml(compare)}{sync}{filt or filter_xml()}<FolderPairs>"
            + "".join(f"<Pair><Left>{l}</Left><Right>{r}</Right>{x}</Pair>" for l, r, x in pairs) +
            '</FolderPairs><Errors Ignore="false" Retry="0" Delay="5"/><PostSyncCommand Condition="Completion"/><LogFolder/>'
            '<EmailNotification Condition="Always"/><GridViewType>Action</GridViewType>'
            + ('<Batch><ProgressDialog Minimized="false" AutoClose="true"/><ErrorDialog>Cancel</ErrorDialog><PostSyncAction>None</PostSyncAction></Batch>' if batch else "")
            + "</FreeFileSync>")
    return s.write(name, text)


def two_pairs(s, extra2):
    """the same content in two pairs; pair 1 uses the global settings, pair 2 has its own ones"""
    t = now() - 100000
    for p in "12":
        s.write(f"L{p}/right-newer.txt", "old left", t); s.write(f"R{p}/right-newer.txt", "NEW right!", t + 50000)
        s.write(f"L{p}/left-newer.txt", "NEW left!", t + 50000); s.write(f"R{p}/left-newer.txt", "old right", t)
    return [(s.root / "L1", s.root / "R1", ""), (s.root / "L2", s.root / "R2", extra2)]


def plan(r, pair):
    block = r.out.split(f"PAIR    {pair}\n")[1].split("PAIR    ")[0]
    return {m[2]: m[1] for m in re.finditer(r"^PLAN    (\S+) file (\S+) ", block, re.M)}


# ------------------------------------------------ migration of XmlFormat < 20 (app-config-rts-6) ------------------------------------------------
@test
def migrate_update_content_with_time_pair():
    """Global 'File content' + 'Update', pair 2 compares by time: 12.5 left a newer file on the right alone in pair 2."""
    s = Scenario("mig-update-content")
    c = config(s, "old.ffs_gui", 19, "Content", sync19_xml("Update"), two_pairs(s, compare_xml("TimeAndSize")))
    r = run(s, "sync", 0, c)
    expect("CFG-WARNING" not in r.out, "test setup: warning", r)
    expect(plan(r, 1) == {"right-newer.txt": "overwrite-right", "left-newer.txt": "overwrite-right"}, "pair 1 (content) should overwrite both", r)
    expect(plan(r, 2) == {"right-newer.txt": "nothing", "left-newer.txt": "overwrite-right"}, "pair 2: the newer right file must be left alone", r)


@test
def migrate_update_content_with_time_pair_batch():
    """the same as an unattended batch job"""
    s = Scenario("mig-update-batch")
    c = config(s, "old.ffs_batch", 19, "Content", sync19_xml("Update"), two_pairs(s, compare_xml("TimeAndSize")))
    r = run(s, "batch", 1, c)
    expect(r.rc == 0 and s.read("R1/right-newer.txt") == "old left", "test setup: the batch job should have run", r)
    expect(s.read("R2/right-newer.txt") == "NEW right!", "the newer file on the right was overwritten", r)


@test
def migrated_file_keeps_the_meaning():
    """The converted config replaces the old file, so a second start must give the same plan as the first."""
    s = Scenario("mig-second-start")
    c = config(s, "old.ffs_gui", 19, "Content", sync19_xml("Update"), two_pairs(s, compare_xml("TimeAndSize")))
    run(s, "sync", 0, c)
    expect('XmlFormat="23"' in c.read_text(), "test setup: the file should have been converted")
    r = run(s, "sync", 0, c)
    expect(plan(r, 2).get("right-newer.txt") == "nothing", "pair 2: the newer right file must be left alone", r)


@test
def migrate_custom_size_with_time_pair():
    """Custom: newer left -> right, newer right -> left, different -> right."""
    s = Scenario("mig-custom-size")
    cust = ("right", "left", "right", "left", "right", "none")
    c = config(s, "old.ffs_gui", 19, "Size", sync19_xml("Custom", cust), two_pairs(s, compare_xml("TimeAndSize")))
    r = run(s, "sync", 0, c)
    expect(plan(r, 2) == {"right-newer.txt": "overwrite-left", "left-newer.txt": "overwrite-right"}, "pair 2: wrong directions", r)


@test
def migrate_custom_time_with_content_pair():
    """The other way round: global 'File time', different -> do nothing, pair 2 compares by content."""
    s = Scenario("mig-custom-content")
    cust = ("right", "right", "right", "right", "none", "none")
    c = config(s, "old.ffs_gui", 19, "TimeAndSize", sync19_xml("Custom", cust), two_pairs(s, compare_xml("Content")))
    r = run(s, "sync", 0, c)
    expect(plan(r, 2) == {"right-newer.txt": "nothing", "left-newer.txt": "nothing"}, "pair 2: different files must be left alone", r)


@test
def migrate_custom_without_different_gives_no_warning():
    """<Different> may be missing if the global comparison is by time: a warning would stop an unattended batch job"""
    s = Scenario("mig-custom-missing")
    sync = sync19_xml("Custom", ("right", "left", "right", "left", "none", "none")).replace("<Different>none</Different>", "")
    c = config(s, "old.ffs_gui", 19, "TimeAndSize", sync, two_pairs(s, compare_xml("Content")))
    r = run(s, "sync", 0, c)
    expect(r.rc == 0 and "CFG-WARNING" not in r.out, "unexpected warning", r)


@test
def migrate_update_time_with_content_pair():
    s = Scenario("mig-update-time")
    c = config(s, "old.ffs_gui", 19, "TimeAndSize", sync19_xml("Update"), two_pairs(s, compare_xml("Content")))
    r = run(s, "sync", 0, c)
    expect(plan(r, 1) == {"right-newer.txt": "nothing", "left-newer.txt": "overwrite-right"}, "pair 1", r)
    expect(plan(r, 2) == {"right-newer.txt": "overwrite-right", "left-newer.txt": "overwrite-right"}, "pair 2: 12.5 copied different files", r)


@test
def migrate_pair_with_own_sync_settings():
    """already correct before the fix: must stay so"""
    s = Scenario("mig-own-sync")
    c = config(s, "old.ffs_gui", 19, "Content", sync19_xml("Update"), two_pairs(s, compare_xml("TimeAndSize") + sync19_xml("Update")))
    r = run(s, "sync", 0, c)
    expect(plan(r, 2) == {"right-newer.txt": "nothing", "left-newer.txt": "overwrite-right"}, "pair 2", r)


# ------------------------------------------------ merging configurations (app-config-rts-7) ------------------------------------------------
def merge_setup(s, filter1, filter2=None):
    s.write("L1/docs/a.txt", "a"); s.write("R1/docs/a.txt", "a", (s.root / "L1/docs/a.txt").stat().st_mtime)
    s.write("R1/docs/photo.jpg", "only on the right, filtered out by *.txt")
    s.write("L2/b.txt", "b"); s.write("R2/keep.txt", "x")
    c1 = config(s, "one.ffs_gui", 23, "TimeAndSize", MIRROR23, [(s.root / "L1", s.root / "R1", filter_xml("docs/"))], filter1)
    c2 = config(s, "two.ffs_gui", 23, "TimeAndSize", MIRROR23, [(s.root / "L2", s.root / "R2", "")], filter2)
    return c1, c2


@test
def merge_keeps_global_include_filter():
    """Global include *.txt AND pair include docs/: opened together with another config, photo.jpg must stay out of scope, or the user must be told."""
    s = Scenario("merge-include")
    c1, c2 = merge_setup(s, filter_xml("*.txt"))
    alone = run(s, "sync", 0, c1)
    expect("photo.jpg" not in alone.out, "test setup: filtered out when opened alone", alone)
    r = run(s, "sync", 0, c1, c2)
    expect("delete-right" not in str(plan(r, 1)) or "CFG-WARNING" in r.out, "photo.jpg is scheduled for deletion without any warning", r)


@test
def merge_with_same_global_include_filter():
    """Both configs have the same global filter: this can be merged exactly."""
    s = Scenario("merge-same-global")
    c1, c2 = merge_setup(s, filter_xml("*.txt"), filter_xml("*.txt"))
    r = run(s, "sync", 0, c1, c2)
    expect("photo.jpg" not in r.out, "photo.jpg is in scope", r)


@test
def merge_without_include_filters_gives_no_warning():
    s = Scenario("merge-plain")
    c1, c2 = merge_setup(s, filter_xml("*", "*.jpg"))
    r = run(s, "sync", 0, c1, c2)
    expect("CFG-WARNING" not in r.out and "photo.jpg" not in r.out, "exclude filters merge exactly", r)


# ------------------------------------------------ GlobalSettings.xml (app-config-rts-8, -9) ------------------------------------------------
def global_settings(s, jobs=("own", "other")):
    g = s.root / "GlobalSettings.xml"
    expect(run(s, "global-session", g).rc == 0 and g.exists(), "test setup: can't create default settings")
    items = "".join(f'<Item LastSync="1000" Result="Success" Config="/jobs/{j}.ffs_batch" Log="" Items="1" Bytes="1" TotalTime="1" Errors="0" Warnings="0"/>' for j in jobs)
    text = re.sub(r"<Configurations ([^>]*?)/>", rf"<Configurations \1>{items}</Configurations>", g.read_text())
    text = text.replace('<LogFiles MaxAge="30"', '<LogFiles MaxAge="365"')
    expect(items in text and 'MaxAge="365"' in text, "test setup: unexpected format\n" + text)
    g.write_text(text)
    return g


@test
def global_unreadable_settings_are_not_lost():
    s = Scenario("global-broken")
    g = global_settings(s)
    broken = g.read_text().replace("</MainDialog>", "", 1)
    g.write_text(broken)
    r = run(s, "global-session", g)
    expect("LOAD-ERROR" in r.out, "test setup: should not load", r)
    kept = [p.name for p in s.root.iterdir() if p.is_file() and p.read_text() == broken]
    expect(kept, "the user's settings are gone, only defaults are left", r)


@test
def global_overlapping_batch_keeps_newer_settings():
    s = Scenario("global-overlap")
    g = global_settings(s)
    r = run(s, "global-overlap", g, "/jobs/own.ffs_batch", "/jobs/other.ffs_batch")
    text = g.read_text()
    last = {m[2]: m[1] for m in re.finditer(r'LastSync="(\d+)"[^>]*Config="/jobs/(\w+)', text)}
    expect(last.get("own") == "1500", f"own result missing: {last}", r)
    expect(last.get("other") == "2000", f"the other job's last sync was reset: {last}", r)
    expect('<VerifyCopiedFiles Enabled="true"' in text, "the option changed meanwhile was reset", r)


if __name__ == "__main__":
    base.main()
