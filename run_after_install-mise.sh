#!/bin/bash
# Converge global mise tools and agent skill links against ~/.config/mise/conf.d/chezmoi.toml
# on every `chezmoi apply` (`chezmoi apply --exclude=scripts` for dotfiles-only).
# Both commands are local no-ops when disk state matches; upgrades stay manual
# (`mise -C ~ up`, `mise run upgrade-skills [name...]`).
set -euo pipefail

export PATH="$PATH:$HOME/.local/bin:${CARGO_HOME:-$HOME/.cargo}/bin"
if ! command -v mise >/dev/null 2>&1; then
    echo "install-mise: mise is not installed; skipping global tools and skills" >&2
    exit 0
fi

status=0
mise -C "$HOME" install || status=$?
if out="$(mise -C "$HOME" skills sync -g --prune)"; then
    printf '%s\n' "$out" | grep -v -e '^$' -e 'already linked' || true
else
    rc=$?
    [ -n "$out" ] && printf '%s\n' "$out"
    status=$rc
fi

exit "$status"
