#!/bin/sh
# No args: run the schedule. With args: run one job, e.g. `docker run ... selftest`.
set -e
if [ "$#" -eq 0 ]; then
  exec supercronic -passthrough-logs /app/docker/crontab
fi
exec python -m collector "$@"
