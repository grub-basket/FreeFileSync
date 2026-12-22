#!/bin/bash
# Run a command so that it can write ONLY below the given test folder(s) (macOS sandbox).
# A path bug in the engine, a test or a test hook then fails with "Operation not permitted" instead of damaging real files.
#   run_sandboxed.sh <writable test folder>[:<another one>] <command> [args...]
#   FFS_SANDBOX_LOCALHOST=1 also allows network connections within this machine (for the fake FTP server); everything else stays blocked
set -euo pipefail
allow=""
IFS=':' read -r -a roots <<< "$1"; shift
for r in "${roots[@]}"; do
    root="$(cd "$r" && pwd -P)"
    case "$root" in
        *_claude-test-*) allow="$allow (subpath \"$root\")" ;;
        *) echo "refusing: '$root' is not a _claude-test-* folder" >&2; exit 64 ;;
    esac
done
profile="(version 1)(allow default)(deny file-write*)(allow file-write* $allow (literal \"/dev/null\") (literal \"/dev/tty\") (literal \"/dev/stdout\") (literal \"/dev/stderr\"))(deny network*)"
if [ "${FFS_SANDBOX_LOCALHOST:-0}" = 1 ]; then
    profile="$profile(allow network-bind network-inbound (local ip \"localhost:*\"))(allow network-outbound (remote ip \"localhost:*\"))"
fi
exec sandbox-exec -p "$profile" "$@"
