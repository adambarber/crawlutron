#!/bin/sh
# Review gate: PASS needs Reach, Design, Walk-past as labels; the one gh call is here, grammar in .py.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ "$#" -ne 1 ]; then
    printf 'usage: ticket_arch_review.sh <issue-number>\n' >&2
    exit 2
fi
number=$1
if ! record=$(gh issue view "$number" --json body,comments 2>/dev/null); then
    printf 'FAIL: issue #%s not found (gh could not read it)\n' "$number"
    exit 1
fi
printf '%s' "$record" | "${PYTHON:-$root/.venv/bin/python}" "$root/scripts/ticket_arch_review.py" "$number"
