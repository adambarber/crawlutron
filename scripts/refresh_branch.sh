#!/usr/bin/env bash
set -euo pipefail

# The two documents are pure functions of the tree: a conflict in either is
# mechanical, so take upstream and let the generator own the numbers.
GENERATED="docs/gate-exemption-live.md docs/module-graph.md"

is_generated() {
    case " ${GENERATED} " in
    *" $1 "*) return 0 ;;
    *) return 1 ;;
    esac
}

# A rebase in progress is a directory, not a flag; both backends are checked.
in_rebase() {
    [ -d "$(git rev-parse --git-dir)/rebase-merge" ] ||
        [ -d "$(git rev-parse --git-dir)/rebase-apply" ]
}

finish_rebase() {
    while in_rebase; do
        conflicted=$(git diff --name-only --diff-filter=U)
        if [ -n "$conflicted" ]; then
            for path in $conflicted; do
                if ! is_generated "$path"; then
                    echo "refresh: SEMANTIC conflict in $path — a writer is needed" >&2
                    git rebase --abort
                    return 2
                fi
                # During a rebase --ours is the UPSTREAM side, not this branch.
                git checkout --ours -- "$path"
                git add -- "$path"
            done
        fi
        if ! GIT_EDITOR=: git rebase --continue; then
            # An emptied commit stops the rebase with nothing left to resolve.
            if in_rebase && [ -z "$(git diff --name-only --diff-filter=U)" ]; then
                GIT_EDITOR=: git rebase --skip
            fi
        fi
    done
    return 0
}

git fetch --quiet origin main

if git merge-base --is-ancestor origin/main HEAD; then
    echo "refresh: already current with origin/main"
else
    if git rebase origin/main; then
        echo "refresh: rebased cleanly onto origin/main"
    else
        finish_rebase || exit $?
        echo "refresh: rebased; generated-document conflicts resolved mechanically"
    fi
fi

# The regenerated file must be committed or the drift gate reds in CI, and a
# commit must cite a ticket: the action takes no arguments by design.
.venv/bin/python -m scripts.fix_generated_docs_hook

if [ -n "$(git status --porcelain)" ]; then
    ticket=$(git log -1 --format=%B HEAD | grep -oE '#[0-9]+' | head -n1 || true)
    if [ -z "$ticket" ]; then
        echo "refresh: documents regenerated but HEAD cites no issue;" >&2
        echo "refresh: a writer must commit the regenerated documents" >&2
        exit 3
    fi
    git add docs/gate-exemption-live.md docs/module-graph.md
    git commit -q -m "docs: regenerate the generated documents after the rebase ($ticket)"
    echo "refresh: committed the regenerated documents as ($ticket)"
fi

# A rebase rewrites mtimes and voids any clearance, so the re-measure runs here
# or the clearance it produces belongs to a head main has already left behind.
.venv/bin/python -m pytest -q --cov=crawlutron --cov-report=
.venv/bin/python -m scripts.coverage_gate
.venv/bin/python -m scripts.coverage_floor_gate

echo "refresh: rebased, documents current, coverage measured and cleared"
