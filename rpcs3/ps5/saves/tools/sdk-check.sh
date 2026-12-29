#!/usr/bin/env bash
# SDK confirmation for the shelf saves code.
#
# PS5SX3's title build uses the open PS5_PayloadSDK (mihawk-99 fork,
# pinned in tools/ps5/setup-toolchain.sh) + LLVM, NOT Sony's SDK.
# This script compiles every shelf saves source with that toolchain
# (object level, C++20) and links+runs a payload self-test ELF
# (tools/sdk_payload_main.cpp) against the real console APIs.
#
# Usage:
#   tools/sdk-check.sh [--sdk DIR] [--compile-only]
# SDK search order: $PS5_PAYLOAD_SDK, --sdk, ../../ps5-payload-sdk-1442,
# ../ps5-payload-sdk-1442, ./ps5-payload-sdk-1442, ~/ps5-payload-sdk-1442,
# /home/abc/ps5-14.42/ps5-payload-sdk-1442.
# The payload self-test needs elfldr listening on the console (:9021)
# and writes /data/ps5sx3-saves-sdk-test.txt; fetch it back over FTP.
set -euo pipefail

cd "$(dirname "$0")/.."
SDK="${PS5_PAYLOAD_SDK:-}"
ONLY_COMPILE=0
while (( $# )); do
	case "$1" in
		--sdk) SDK="$2"; shift 2 ;;
		--compile-only) ONLY_COMPILE=1; shift ;;
		*) echo "usage: $0 [--sdk DIR] [--compile-only]" >&2; exit 2 ;;
	esac
done
if [[ -z "$SDK" ]]; then
	for cand in ../../ps5-payload-sdk-1442 ../ps5-payload-sdk-1442 ./ps5-payload-sdk-1442 \
	            "$HOME/ps5-payload-sdk-1442" /home/abc/ps5-14.42/ps5-payload-sdk-1442 \
	            ../../ps5-payload-sdk ../ps5-payload-sdk; do
		if [[ -x "$cand/bin/prospero-clang++" ]]; then SDK="$cand"; break; fi
	done
fi
[[ -n "$SDK" && -x "$SDK/bin/prospero-clang++" ]] || { echo "no Prospero payload SDK found (set PS5_PAYLOAD_SDK or pass --sdk)" >&2; exit 2; }
SDK=$(cd "$SDK" && pwd)
CXX="$SDK/bin/prospero-clang++"
OUT=build/sdk-check
mkdir -p "$OUT/shim"
# The SDK ships zlib as <sys/zlib.h>; the shelf code includes <zlib.h>
# (in the title build that header comes from 3rdparty::zlib).
printf '#pragma once\n#include <sys/zlib.h>\n' > "$OUT/shim/zlib.h"

echo "== SDK: $SDK ($($CXX --version | head -1))"
CXXFLAGS=(-std=c++20 -Wall -Wextra -O1 -Ishelf -I"$OUT/shim" -I"$SDK/target/include")

echo "== object-compiling shelf sources for PS5 target"
for f in shelf_saves shelf_save_index shelf_save_editor shelf_save_scanner shelf_json; do
	"$CXX" "${CXXFLAGS[@]}" -c "shelf/$f.cpp" -o "$OUT/$f.o"
	echo "  OK shelf/$f.cpp"
done

if [[ $ONLY_COMPILE -eq 1 ]]; then
	echo "SDK COMPILE PASS (all shelf sources build for the PS5 target)"
	exit 0
fi

echo "== linking payload self-test ELF"
"$CXX" "${CXXFLAGS[@]}" -o "$OUT/sdk_payload.elf" \
	tools/sdk_payload_main.cpp "$OUT/shelf_saves.o" "$OUT/shelf_save_editor.o" \
	"$OUT/shelf_save_scanner.o" "$OUT/shelf_json.o"
ls -l "$OUT/sdk_payload.elf"
echo "SDK BUILD PASS"
echo "Run it: send $OUT/sdk_payload.elf to elfldr (:9021), then fetch"
echo "/data/ps5sx3-saves-sdk-test.txt over FTP (:2121)."
