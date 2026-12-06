#!/bin/sh
set -eu
case_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
engine=${SIM_YS_ROOT:-$(cd "$case_dir/../../.." && pwd)}
out=${1:-"$case_dir/run"}

core_lib=""
for cand in \
  "$engine/lib/libsim_ys_core.dylib" \
  "$engine/build_cmake/lib/libsim_ys_core.dylib" \
  "$engine/lib/libsim_ys_core.so" \
  "$engine/build_cmake/lib/libsim_ys_core.so"; do
  if [ -f "$cand" ]; then
    core_lib="$cand"
    break
  fi
done

if [ -n "$core_lib" ]; then
  lib_dir=$(CDPATH='' cd -- "$(dirname -- "$core_lib")" && pwd)
  cc -O3 -std=c99 -Wall -Wextra -Werror \
    -I"$engine/include" -I"$engine/devices/power" \
    "$case_dir/run.c" "$engine/devices/power/diode_pwl.c" \
    "$core_lib" -Wl,-rpath,"$lib_dir" -Wl,-rpath,@loader_path/../lib \
    -lm -o "$out"
else
  printf 'Missing libsim_ys_core in %s/lib or %s/build_cmake/lib; build sim_ys_core first.\n' "$engine" "$engine" >&2
  exit 1
fi
