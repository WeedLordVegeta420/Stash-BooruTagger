#!/bin/sh
# Runs Stash BooruTagger as an unprivileged user. Started as root (the image's default), it first
# gives /data and /models to that user (PUID / PGID, default 1000:1000), so files copied in with
# `docker cp` and bind-mounted folders are writable, then drops root. Started with `--user` (or
# `user:` in compose), it runs as that user directly and the folders must already be writable.
set -e
if [ "$(id -u)" = "0" ]; then
  PUID="${PUID:-1000}"
  PGID="${PGID:-1000}"
  find /data /models \( ! -user "$PUID" -o ! -group "$PGID" \) -exec chown "$PUID:$PGID" {} +
  export HOME=/tmp
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
exec "$@"
