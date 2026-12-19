#!/bin/sh
# ============================================================================
# X55 Platform v1.2 temporary-entry TEMPLATE — NOT INSTALLED, NOT EXECUTABLE.
# Do not copy over any existing entries/<game>.sh.
# This placeholder is for the future real-device phase only, after:
#   1. read-only audit (tools/rocknix_readonly_audit.py) on X55 is completed;
#   2. the user explicitly releases X55/WSL and allows a temporary entry;
#   3. a real x55-run wrapper exists (not part of the v1.1 offline prototype).
# Keep the original production entry intact; prefer a terminal-only trial first.
# ============================================================================
set -eu

# FUTURE PLACEHOLDER PATHS — fill only from the on-device audit.
PLATFORM_TEST=/storage/x55-port-tests/platform-test
X55_RUN="$PLATFORM_TEST/bin/x55-run"
GAME_ID="REPLACE_WITH_VERIFIED_GAME_ID"
HOST_ID="REPLACE_WITH_VERIFIED_HOST_ID"

exec "$X55_RUN" \
  --state-dir "$PLATFORM_TEST/state" \
  --game "$GAME_ID" \
  --host "$HOST_ID" \
  --temporary-entry
