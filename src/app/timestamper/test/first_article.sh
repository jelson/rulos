#!/bin/bash
#
# Design verification for the first unit of a new or revised LectroTIC-4 board.
# factory.sh proves that one unit was built right; this proves the design works,
# by running every suite in full on a freshly provisioned unit. No arguments.
#
# Fixture requirements: those of factory.sh, plus dfu-util and sudo for the
# firmware-update phases.
#
# Steps: factory.sh (build, flash over SWD, per-unit verification, factory
# reset), then the full regression suite with no phase allowed to skip, the
# utility suite and the control suite, then a factory reset so the unit ends on
# saved defaults. Exits nonzero at the first suite that fails.

set -euo pipefail
cd "$(dirname "$0")"

./factory.sh

echo; echo "======== full regression ========"
python3 regression_test.py --strict

echo; echo "======== utilities ========"
python3 util_test.py

echo; echo "======== control path ========"
python3 control_test.py --uart "$(echo /dev/serial/by-id/usb-Black_Magic*-if02)"

echo; echo "======== factory reset to shipping defaults ========"
python3 ../util/tsctl.py reset

echo; echo "======== FIRST ARTICLE PASS: $(python3 ../util/tsctl.py idn) ========"
