# Headless engine tests (macOS)

The published FreeFileSync source is the Linux build with a GTK/wxWidgets GUI. These files build only the sync engine
(`Source/base`, native file access, `zen`) on macOS with small shims, so that compare + sync can be tested on real folders.

- `build.sh <output dir> [source root] [extra flags]` builds the driver `ffs_headless` (see the comment at the top of `ffs_headless.cpp` for its options).
- `run_sandboxed.sh <test folder>[:<another one>] <command>` runs a command that can write only below the given `_claude-test-*` folders, without network.
- `ffstest.py` is the scenario helper, `smoke_test.py` the basic check.
- `regression_test.py [test name ...]` has one test per data-safety bug. Each test states the correct behaviour, so it fails on an engine that has the bug.
- `build_config.sh <output dir> [source root]` builds `config_driver` (`config.cpp` + `base_tools.cpp` + the engine) into the output folder of a previous `build.sh` run.
  `config_test.py [test name ...]` uses it to test configuration files: migration of old formats, merging, `GlobalSettings.xml`.
- `ftp_test.cpp` has the FTP tests: a fake server on 127.0.0.1 that copies the reply texts of vsftpd and Pure-FTPd. It needs a driver built with `FFS_BUILD_FTP=1`
  (use a separate output dir) and `FFS_SANDBOX_LOCALHOST=1` for `run_sandboxed.sh`; see the comment at the top of the file.
- `lock_test.py [test name ...]` tests the directory locks (`dir_lock.cpp`) with hand-made lock files and suspended processes; takes about three minutes.
- `monitor_test.cpp` tests when RealTimeSync starts its command (`RealTimeSync/monitor.cpp`), with a fake folder watcher; see its header for the build command and the test names.

Settings (environment variables):

- `FFS_DRIVER`: the engine build to test.
- `FFS_CONFIG_DRIVER`: the `config_driver` for `config_test.py`.
- `FFS_TEST_BASE`: where scenario folders are created. Use a case-sensitive volume, otherwise two names that differ only in case can't be tested.
- `FFS_TEST_VOL2`: a folder on a different volume, for moves between volumes.

Example:

    ./build.sh <build folder>
    export FFS_DRIVER=<build folder>/ffs_headless
    export FFS_TEST_BASE=/Volumes/<case-sensitive volume>/_claude-test-ffs
    export FFS_TEST_VOL2=/Volumes/<another volume>/_claude-test-vol2
    mkdir -p "$FFS_TEST_BASE" "$FFS_TEST_VOL2"
    ./run_sandboxed.sh "$FFS_TEST_BASE:$FFS_TEST_VOL2" python3 regression_test.py

Always set these variables: the default paths in the scripts belong to the computer the tests were written on.
Use throwaway volumes, for example disk images made with `hdiutil create`.

A folder path `remote:<local path>` or `cloud:<local path>` is handled by a stand-in for FTP/SFTP or Google Drive (see `macos_shim/stubs.cpp`): a different device type without permissions, whose files are stored in the local folder.

Google Drive: `gdrive_test.cpp` runs the real `afs/gdrive.cpp` and the real engine against a fake Drive inside the process (no network, no account).
Build it with `build_gdrive_test.sh <output dir>`, run it with `FFS_TEST_BASE=<test folder> run_gdrive_test.sh <output dir>/gdrive_test [test name ...]`.
The fake follows Google's documentation. It can't show how the real service behaves.
Known issues: a test whose bug is documented, but not fixed, is listed with a reason in `KNOWN_ISSUES` at the end of the file. It still runs; a failure is printed as
`KNOWN  <name>: <reason>` and doesn't count, but if it passes, `UNEXPECTED PASS` is printed and counts as a failure, so that the entry gets removed.

Not covered: GUI, real FTP servers, SFTP, the real Google Drive service, the real recycle bin (replaced by a folder), Linux-kernel-specific calls, and all Windows/macOS-specific code, which is not in the published source.
