#!/usr/bin/env bash
# Runs installer/gh-clap-clinic in a throwaway repo with stub git and gh, the
# answers read from stdin. Used by tests/test_installer.py and by the bash 3.2
# CI job; works on bash 3.2.
#
#   tests/run_installer.sh <installer> <empty output dir> < answers
#
# Writes <output dir>/repo/.github/workflows/clap-clinic.yml and
# <output dir>/repo/.github/clap-clinic.json.
set -euo pipefail
installer=$1
out=$2
mkdir -p "$out/repo" "$out/bin"

# git: only "rev-parse --show-toplevel" is used. The repo path comes from
# the environment, so no character in it can break the stub.
cat > "$out/bin/git" <<'STUB'
#!/bin/sh
[ "$1 $2" = "rev-parse --show-toplevel" ] && { printf '%s\n' "$STUB_REPO"; exit 0; }
echo "stub git: unexpected $*" >&2; exit 1
STUB
# gh: records every call, one per line, in <output dir>/gh-calls. "api"
# succeeds unless STUB_GH_API_FAILS is set; anything else (setting secrets is
# declined in the answers) fails.
cat > "$out/bin/gh" <<'STUB'
#!/bin/sh
printf '%s\n' "$*" >> "$STUB_GH_LOG"
[ "$1" = api ] && [ -z "${STUB_GH_API_FAILS:-}" ] && exit 0
echo "stub gh: unexpected $*" >&2; exit 1
STUB
: > "$out/gh-calls"
chmod +x "$out/bin/git" "$out/bin/gh"

STUB_REPO="$out/repo" STUB_GH_LOG="$out/gh-calls" PATH="$out/bin:$PATH" bash "$installer" init
