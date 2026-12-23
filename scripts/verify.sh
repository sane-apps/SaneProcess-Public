#!/bin/bash
# This verifies the SaneProcess distribution. It never runs the target project's code.
set -eu
unset CDPATH RUBYOPT RUBYLIB BUNDLE_GEMFILE
cd -P -- "$(dirname "$0")/.."
for cmd in python3 ruby git; do
    command -v "$cmd" >/dev/null || { echo "Full verification needs $cmd on PATH." >&2; exit 1; }
done
/bin/bash -n scripts/init.sh
python3 -IB scripts/init_test.py
python3 -IB scripts/ctx_test.py
ruby --disable-gems scripts/guard_test.rb
printf 'SaneProcess checks passed.\n'
