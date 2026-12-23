# FreeFileSync 14.14 with data-safety fixes (unofficial)

This is an unofficial, modified copy of the FreeFileSync 14.14 source code. It fixes bugs that can lose files, delete the wrong files, or report a successful sync that wasn't one.

It is not made, checked or endorsed by the developer of FreeFileSync. For the real program, go to the [official FreeFileSync website](https://freefilesync.org/). For help with it, use the [official FreeFileSync forum](https://freefilesync.org/forum/).

## What you find here

- **The [issues of this repository](https://github.com/grub-basket/FreeFileSync/issues)** describe 49 bugs found in the published source of version 14.14, one issue per bug. Each one says how to reproduce it, where it is in the code, and how it was checked.
- **The branch `data-safety-fixes`** contains the fixes and the tests, one commit per change. The branch `master` is the original 14.14.
- **There are no ready-made programs here.** The published source is the Linux version. A fixed Windows or macOS app can't be built from it.

The issues stay open even if the bug is fixed in this copy, because it is still in the official version 14.14. The labels show the state here: `fixed here`, `partly fixed here` or `not fixed`.

## Before you use this code

Treat it as a proposal, not as a finished product:

- The changed windows and dialogs were never compiled, because wxWidgets was missing on the test computer.
- Nothing was run on Linux. The sync engine was built and tested on macOS with small replacements for the Linux parts.
- FTP and Google Drive were tested against stand-ins, never against a real server or account. SFTP was only read.
- Power cuts, full disks and unplugged drives were simulated.

Security was not part of this review.

## Test results

Each test states the correct behaviour, so it fails if the bug is there. This table shows how many tests fail on the original version 14.14 and with the fixes:

| Test program | Tests | Original 14.14 | With the fixes |
|---|---|---|---|
| Sync engine, `regression_test.py` | 122 | 90 fail, 11 of them because they need code that only exists here | 4 fail |
| Folder locks, `lock_test.py` | 12 | 7 fail | 0 fail |
| FTP, `ftp_test.cpp` | 26 | 22 fail | 0 fail |
| Google Drive, `gdrive_test.cpp` | 24 | 18 fail | 4 fail |
| Settings and job files, `config_test.py` | 26 | 13 fail and 6 can't run, of the first 22 | 0 fail |
| RealTimeSync, `monitor_test.cpp` | 12 | 9 fail, of the first 11 | 0 fail |

The tests that still fail belong to bugs that are not fixed or only partly fixed. Several tests can cover the same bug.

The [guide to the tests](tests/headless/README.md) explains how to build and run them on macOS.

## Changes you would notice

- After a crashed sync, the next one waits about 8 seconds before it takes over the lock.
- An FTP folder with more files than the server is willing to list gives an error instead of an incomplete list.
- Hidden files on some FTP servers become visible. A first Mirror to such a server can therefore delete hidden files that exist only there.
- Google Drive files with the same name in one folder, or with a slash in the name, give an error instead of being skipped or mixed up.
- RealTimeSync repeats a failed sync, with pauses that grow up to one hour.

## How this was made

The bugs were found and fixed with Claude Code, an AI coding tool by Anthropic. Most of them were reproduced with a test on the original source. The issues say so where a bug was only read in the code. The developer of FreeFileSync has not confirmed them.

## License

The license of FreeFileSync applies without changes, see [`License.txt`](License.txt). The source files under `FreeFileSync` and `zen` were modified on 2026-12-21, and the folder `tests` was added. The commit history shows every change. The original source comes from the [FreeFileSync source mirror by hkneptune](https://github.com/hkneptune/FreeFileSync).
