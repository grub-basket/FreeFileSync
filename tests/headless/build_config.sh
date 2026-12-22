#!/bin/bash
# Build config_driver (config.cpp + base_tools.cpp + headless engine) on macOS.
#   build_config.sh <output dir> [source root]
# The output dir must already contain an engine build of the same source root made by build.sh (its object files are reused).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
out="$1"; src="$(cd "${2:-$here/../..}" && pwd)"; brew=/opt/homebrew
mkdir -p "$out/obj_config"
flags=(-std=c++26 -O1 -g -DNDEBUG -include "$here/macos_shim/shim.h" -include "$src/zen/i18n.h" -DWXINTL_NO_GETTEXT_MACRO -DZEN_HEADLESS_TEST
    -I"$here/macos_shim_wx" -I"$here/macos_shim" -I"$src" -I"$src/zenXml"
    -I$brew/opt/openssl@3/include -I$brew/include -I$brew/include/glib-2.0 -I$brew/lib/glib-2.0/include -Wno-everything)
clang++ "${flags[@]}" -c "$here/config_driver.cpp"                 -o "$out/obj_config/config_driver.o"
clang++ "${flags[@]}" -c "$src/FreeFileSync/Source/base_tools.cpp" -o "$out/obj_config/base_tools.o"
objs=(); for o in "$out"/obj/*.o; do case "$o" in */ffs_headless.cpp.o) ;; *) objs+=("$o") ;; esac; done
clang++ -o "$out/config_driver" "$out"/obj_config/*.o "${objs[@]}" -L$brew/lib -lglib-2.0 -lgobject-2.0 -lgio-2.0 -lz
echo "built $out/config_driver"
