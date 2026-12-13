#!/usr/bin/env bash
# Builds the template repo's files into DEST: everything in org-template/
# except this script, plus example-org-workflow.yml as the template's
# .github/workflows/git-swabbed.yml, so the template can't drift from it.
# Used by split-template.yml and by CI.
set -euo pipefail
dest=${1:?usage: org-template/build.sh DEST}
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$dest"
cp -a "$here/." "$dest/"
rm -f "$dest/build.sh"
mkdir -p "$dest/.github/workflows"
cp "$here/../example-org-workflow.yml" "$dest/.github/workflows/git-swabbed.yml"
