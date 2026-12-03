#!/bin/sh
# Pre-commit / pre-push check for this public repo. Details: tools/check-public.py and SECURITY.md.
#   tools/check-public.sh            files git would commit (tracked + untracked, not ignored)
#   tools/check-public.sh --staged   exactly what is staged (tools/hooks/pre-commit uses this)
# Needs python3 and docker (for the pinned gitleaks image). Prints file names, line numbers and
# rule names only, never the matched text. The denylist stays on your machine (~/.irl-public-denylist).
set -eu
exec python3 -I "$(dirname "$0")/check-public.py" "$@"
