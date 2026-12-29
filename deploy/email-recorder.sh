#!/usr/bin/env bash
# The email recorder's installer: see deploy/app.sh.
exec "$(dirname "${BASH_SOURCE[0]}")/app.sh" email-recorder "$@"
