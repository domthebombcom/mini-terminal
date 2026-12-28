#!/bin/sh
set -eu
umask 077
cd /app
if [ -L /data ] || [ -L /data/private ] || ! grep -q ' /data ' /proc/self/mountinfo; then
  echo 'Mount a persistent volume at /data before starting.' >&2
  exit 1
fi
install -d -m 0700 -o watcher -g watcher /data/private
export HOME=/home/watcher
exec gosu watcher python /app/cloud.py
