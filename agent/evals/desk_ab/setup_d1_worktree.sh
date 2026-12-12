#!/usr/bin/env bash
# Create the pinned archive without modifying the current branch or an existing tree.
set -euo pipefail

if [[ $# != 1 ]]; then
    printf 'Usage: %s <new-worktree-path>\n' "$0" >&2
    exit 2
fi
target=$1
if [[ "$target" != /* ]]; then
    target="$PWD/$target"
fi
if [[ -e "$target" || -L "$target" ]]; then
    printf 'D1 destination already exists: %s\n' "$target" >&2
    exit 2
fi
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
revision=$(git -C "$repo" rev-parse --verify '46d1e0808^{commit}')
git -C "$repo" -c core.hooksPath=/dev/null worktree add --detach -- "$target" "$revision"
git -C "$target" rev-parse --verify HEAD
