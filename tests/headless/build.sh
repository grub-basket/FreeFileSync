#!/bin/bash
# Build the headless engine test driver on macOS.
#   build.sh <output dir> [source root] [extra compiler flags, e.g. -fsanitize=address]
#   FFS_BUILD_FTP=1 also compiles the FTP support: paths "ftp://user@127.0.0.1:<port>/dir" then work like in the real program (see ftp_test.cpp)
# The source root defaults to this checkout; pass another one to build e.g. the unmodified upstream engine with this driver.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
out="$1"; src="${2:-$here/../..}"; extra="${3:-}"
src="$(cd "$src" && pwd)"; brew=/opt/homebrew
ftp="${FFS_BUILD_FTP:-0}"; ftpFlags=""; ftpLibs=""
if [ "$ftp" = 1 ]; then ftpFlags="-DFFS_TEST_FTP"; ftpLibs="-L$brew/opt/openssl@3/lib -lssl -lcrypto -lssh2 -lcurl"; fi
extra="$extra $ftpFlags"
mkdir -p "$out/obj"
export here out src extra brew
compile() {
    f="$1"; o="$out/obj/$(echo "${f#$src/}" | tr '/ ' '__').o"
    if [ "$f" = "$here/ffs_headless.cpp" ] || [ "$f" = "$here/macos_shim/stubs.cpp" ]; then o="$out/obj/$(basename "$f").o"; fi
    # shellcheck disable=SC2086
    clang++ -std=c++26 -O1 -g -DNDEBUG $extra -include "$here/macos_shim/shim.h" -include "$src/zen/i18n.h" -DWXINTL_NO_GETTEXT_MACRO -DZEN_HEADLESS_TEST \
        -I"$here/macos_shim" -I"$src" -I"$src/zenXml" -I$brew/opt/openssl@3/include -I$brew/include -I$brew/include/glib-2.0 -I$brew/lib/glib-2.0/include \
        -Wno-everything -c "$f" -o "$o"
}
export -f compile
{
    for b in algorithm binary comparison db_file dir_lock file_hierarchy multi_rename parallel_scan path_filter speed_test structures synchronization versioning; do echo "$src/FreeFileSync/Source/base/$b.cpp"; done
    echo "$src/FreeFileSync/Source/afs/abstract.cpp"; echo "$src/FreeFileSync/Source/afs/native.cpp"
    for z in file_access file_io file_path file_traverser format_unit legacy_compiler process_exec resolve_path shutdown thread zlib_wrap zstring; do echo "$src/zen/$z.cpp"; done
    if [ "$ftp" = 1 ]; then for f in FreeFileSync/Source/afs/ftp FreeFileSync/Source/afs/init_curl_libssh2 libcurl/curl_wrap zen/open_ssl zen/argon2; do echo "$src/$f.cpp"; done; fi
    echo "$here/macos_shim/stubs.cpp"; echo "$here/ffs_headless.cpp"
} | tr '\n' '\0' | xargs -0 -P 16 -I{} bash -c 'compile "$1"' _ {}
clang++ $extra -o "$out/ffs_headless" "$out"/obj/*.o -L$brew/lib -lglib-2.0 -lgobject-2.0 -lgio-2.0 -lz $ftpLibs
echo "built $out/ffs_headless"
