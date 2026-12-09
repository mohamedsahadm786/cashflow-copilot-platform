#!/bin/sh
# Remove files no process ever imports or reads from a virtualenv's site-packages (6.4,
# ADR-040). Build stage only; the runtime image copies the pruned venv.
#   prune-venv /app/.venv
# What goes, and why it is safe:
#   temporalio/bridge/{sdk-core,src}, Cargo.*  the Rust sources the wheel's prebuilt
#                                               temporal_sdk_bridge .so was compiled from
#   *.c *.pyx *.pxd *.pxi                       C / Cython sources of already-compiled modules
#   *.pyi                                       type stubs: read by type checkers only
#   */tests/                                    the packages' own test suites (not `testing`,
#                                               which some packages import at run time)
# The smoke test (scripts/images_smoke.py) imports every process's entry point afterwards.
set -eu
venv="$1"
site="$(echo "$venv"/lib/python3*/site-packages)"
test -d "$site"
before="$(du -sk "$site" | cut -f1)"
rm -rf "$site/temporalio/bridge/sdk-core" "$site/temporalio/bridge/src" \
       "$site"/temporalio/bridge/Cargo.toml "$site"/temporalio/bridge/Cargo.lock
find "$site" -type f \( -name '*.c' -o -name '*.pyx' -o -name '*.pxd' -o -name '*.pxi' -o -name '*.pyi' \) -delete
find "$site" -depth -type d -name tests -exec rm -rf {} +
after="$(du -sk "$site" | cut -f1)"
echo "prune-venv: site-packages ${before} KiB -> ${after} KiB ($(( (before - after) / 1024 )) MiB removed)"
