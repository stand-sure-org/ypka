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

case "${1:-}" in
install)
  : "${PYXIS_SIGN:?set PYXIS_SIGN to the SHA-1 of the signing identity}"
  commit="$(git -C "$repo" rev-parse --verify "${2:?which commit?}^{commit}")"
  git -C "$repo" merge-base --is-ancestor "$commit" origin/main ||
    { echo "$commit is not on origin/main" >&2; exit 2; }
  release="$root/releases/$commit"
  if [ ! -e "$release/.ready" ]; then
    mkdir -p "$release"
    git -C "$repo" archive "$commit" | tar -x -C "$release"
    (cd "$release" && uv sync --locked --no-dev --quiet)
    touch "$release/.ready"
  fi
  ln -sfn "$release" "$root/current"
  pyxis install "$release/packaging/email-recorder.pyxis.toml" --sign "$PYXIS_SIGN"
  ;;
remove)
  pyxis uninstall "$root/current/packaging/email-recorder.pyxis.toml"
  echo "Stopped. What it recorded is still in ypka's email directory (snapshots.db)."
  ;;
*)
  echo "usage: $0 install <commit> | remove" >&2
  exit 2
  ;;
esac
