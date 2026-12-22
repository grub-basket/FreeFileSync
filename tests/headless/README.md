# Headless engine tests (macOS)

The published FreeFileSync source is the Linux build with a GTK/wxWidgets GUI. These files build only the sync engine
(`Source/base`, native file access, `zen`) on macOS with small shims, so that compare + sync can be tested on real folders.

- `build.sh <output dir> [source root] [extra flags]` builds the driver `ffs_headless` (see the comment at the top of `ffs_headless.cpp` for its options).
- `run_sandboxed.sh <test folder> <command>` runs a command that can write only below one `_claude-test-*` folder.
- `ffstest.py` is the scenario helper, `smoke_test.py` the basic check.

Not covered: GUI, FTP, SFTP, Google Drive, the real recycle bin (replaced by a folder), Linux-kernel-specific calls, and all Windows/macOS-specific code, which is not in the published source.
