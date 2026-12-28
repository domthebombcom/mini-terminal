#!/bin/bash
set -eu
umask 077
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3,11))' 2>/dev/null; then
  echo "Install Python 3.11 or newer from https://www.python.org/downloads/macos/ then reopen Inbox.command."
  exit 1
fi
if [ ! -x .venv-inbox/bin/python ]; then
  python3 -m venv .venv-inbox
fi
if ! cmp -s requirements-direct.txt .venv-inbox/installed.txt; then
  .venv-inbox/bin/python -m pip install --disable-pip-version-check -r requirements-direct.txt
  cp requirements-direct.txt .venv-inbox/installed.txt
fi
exec .venv-inbox/bin/python direct.py "$@"
