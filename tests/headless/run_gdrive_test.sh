#!/bin/bash
# Run gdrive_test in the sandbox, one process per test.
#   FFS_TEST_BASE=<_claude-test-* folder> run_gdrive_test.sh <path of gdrive_test> [test name ...]
# The full output of each test is saved as <FFS_TEST_BASE>/<test name>.log
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
exe="$1"; shift
if [ $# -eq 0 ]; then
    while IFS= read -r t; do set -- "$@" "$t"; done < <("$here/run_sandboxed.sh" "$FFS_TEST_BASE" "$exe" --list)
fi
failed=0
for t in "$@"; do
    log="$FFS_TEST_BASE/$t.log"
    "$here/run_sandboxed.sh" "$FFS_TEST_BASE" "$exe" "$t" > "$log" 2>&1 || failed=$((failed + 1))
    grep -E "^(PASS|FAIL|KNOWN|UNEXPECTED PASS|EXCEPTION)" "$log" || echo "CRASH $t, see $log"
done
echo "$failed failed"
[ "$failed" -eq 0 ]
