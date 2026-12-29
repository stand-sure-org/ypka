#!/usr/bin/env bash
# Install or remove the email recorder on this Mac.
#   deploy/email-recorder.sh install <commit on origin/main>
#   deploy/email-recorder.sh remove          stops it; what it recorded stays
# PYXIS_SIGN: SHA-1 of the signing identity. PYXIS_DIR: where pyxis is.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
root="$HOME/.local/share/ypka-recorder"
pyxis_dir="${PYXIS_DIR:-$HOME/services/pyxis}"

pyxis() { (cd "$pyxis_dir" && deno task pyxis "$@"); }

label="org.stand-sure.ypka-email-recorder"
log="$HOME/Library/Logs/ypka-email-recorder.log"

point_current_at() { # in one step, so a look that starts now finds the old release or the new one
  ln -sfn "$1" "$root/.current.new"
  mv -fh "$root/.current.new" "$root/current"
}

build() { # prints a finished release of the commit; an unfinished one is never used again
  local commit="$1" ready release
  for ready in "$root/releases/$commit".*/.ready; do
    [ -e "$ready" ] && { dirname "$ready"; return; }
  done
  mkdir -p "$root/releases"
  release="$(mktemp -d "$root/releases/$commit.XXXXXX")" # stays here: a venv can't be moved
  git -C "$repo" archive "$commit" | tar -x -C "$release"
  (cd "$release" && uv sync --locked --no-dev --no-editable --quiet) >&2
  touch "$release/.ready"
  echo "$release"
}

case "${1:-}" in
install)
  : "${PYXIS_SIGN:?set PYXIS_SIGN to the SHA-1 of the signing identity}"
  commit="$(git -C "$repo" rev-parse --verify "${2:?which commit?}^{commit}")"
  git -C "$repo" merge-base --is-ancestor "$commit" refs/remotes/origin/main ||
    { echo "$commit is not on origin/main" >&2; exit 2; }
  release="$(set -e; build "$commit")"
  mkdir -p "$(dirname "$log")"
  (umask 077 && touch "$log") && chmod 600 "$log"
  before="$(readlink "$root/current" || true)"
  point_current_at "$release"
  if ! pyxis install "$release/packaging/email-recorder.pyxis.toml" --sign "$PYXIS_SIGN"; then
    # pyxis puts the old job back; put the code it runs back too
    if [ -n "$before" ]; then point_current_at "$before"; else unlink "$root/current"; fi
    echo "Not installed; everything is as it was." >&2
    exit 1
  fi
  ;;
remove)
  if [ ! -e "$HOME/Library/LaunchAgents/$label.plist" ]; then
    echo "It is not installed."
    exit 0
  fi
  pyxis uninstall "$repo/packaging/email-recorder.pyxis.toml"
  echo "Stopped. What it recorded is still in ypka's email directory (snapshots.db)."
  ;;
*)
  echo "usage: $0 install <commit> | remove" >&2
  exit 2
  ;;
esac
