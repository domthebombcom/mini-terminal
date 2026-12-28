#!/bin/bash
# Double-click on a Mac. Launchd uses a stable location outside Downloads and the repository.
set -euo pipefail
umask 077
unset PYTHONPATH PYTHONHOME
export PYTHONNOUSERSITE=1
export PATH="/opt/homebrew/bin:/usr/local/bin:/Library/Frameworks/Python.framework/Versions/Current/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
cd "$(dirname "$0")"
if [ "$(uname -s)" != Darwin ]; then
  echo "Use the foreground instructions in WATCH.md on Linux."
  exit 1
fi
home="$HOME/Library/Application Support/Mini Terminal"
app="$home/client"
if [ -L "$home" ] || [ -L "$app" ]; then
  echo "Use a private non-linked application directory."
  exit 1
fi
mkdir -p "$app"
chmod 700 "$home" "$app"
if [ ! -x "$app/.venv/bin/python" ]; then
  if ! python3 -c 'import sys; sys.exit(sys.version_info<(3,11))' 2>/dev/null; then
    echo "Install current Python 3 from https://www.python.org/downloads/macos/ then open Watch.command again."
    exit 1
  fi
  python3 -m venv "$app/.venv"
fi
if ! cmp -s requirements-direct.txt "$app/installed-core.txt" || ! cmp -s requirements-watch.txt "$app/installed-watch.txt"; then
  echo "Setting up the local Telegram and photo tools…"
  "$app/.venv/bin/python" -m pip install --disable-pip-version-check -r requirements-watch.txt
  cp requirements-direct.txt "$app/installed-core.txt"
  cp requirements-watch.txt "$app/installed-watch.txt"
fi
for file in inbox.py inbox_auth.py watch.py watch_store.py watch_sync.py watch_ocr.py; do
  if ! cmp -s "$file" "$app/$file"; then
    cp "$file" "$app/$file.tmp"
    mv "$app/$file.tmp" "$app/$file"
  fi
done
cd "$app"
exec .venv/bin/python watch.py "$@"
