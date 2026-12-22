#!/bin/bash
# Build gdrive_test (real afs/gdrive.cpp + engine, fake Google Drive inside the process) on macOS.
#   build_gdrive_test.sh <output dir> [source root]
# Reuses the engine objects of build.sh, which is called first with the same arguments.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
out="$1"; src="$(cd "${2:-$here/../..}" && pwd)"; brew=/opt/homebrew
"$here/build.sh" "$out" "$src"
mkdir -p "$out/obj-gdrive"
cc() {
    clang++ -std=c++26 -O1 -g -DNDEBUG -DZEN_TEST_OWN_CONCRETE_AFS -include "$here/macos_shim/shim.h" -include "$src/zen/i18n.h" -DWXINTL_NO_GETTEXT_MACRO -DZEN_HEADLESS_TEST \
        -I"$here/macos_shim" -I"$src" -I"$src/zenXml" -I$brew/opt/openssl@3/include -I$brew/include -I$brew/include/glib-2.0 -I$brew/lib/glib-2.0/include \
        -Wno-everything -c "$1" -o "$out/obj-gdrive/$(basename "$1").o"
}
cc "$here/gdrive_test.cpp" & p1=$!
cc "$src/zen/http.cpp" & p2=$!
cc "$here/macos_shim/stubs.cpp" & p3=$!
wait $p1; wait $p2; wait $p3
engine=()
for o in "$out"/obj/*.o; do case "$(basename "$o")" in ffs_headless.cpp.o|stubs.cpp.o) ;; *) engine+=("$o") ;; esac; done
clang++ -o "$out/gdrive_test" "${engine[@]}" "$out"/obj-gdrive/*.o -L$brew/lib -lglib-2.0 -lgobject-2.0 -lgio-2.0 -lz -lcurl
echo "built $out/gdrive_test"
