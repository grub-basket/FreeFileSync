#!/bin/bash
# Run a command so that it can write ONLY below one test folder (macOS sandbox).
# A path bug in the engine, a test or a test hook then fails with "Operation not permitted" instead of damaging real files.
#   run_sandboxed.sh <writable test folder> <command> [args...]
set -euo pipefail
root="$(cd "$1" && pwd -P)"; shift
case "$root" in
    *_claude-test-*) ;;
    *) echo "refusing: '$root' is not a _claude-test-* folder" >&2; exit 64 ;;
esac
profile="(version 1)(allow default)(deny file-write*)(allow file-write* (subpath \"$root\") (literal \"/dev/null\") (literal \"/dev/tty\") (literal \"/dev/stdout\") (literal \"/dev/stderr\"))(deny network*)"
exec sandbox-exec -p "$profile" "$@"
