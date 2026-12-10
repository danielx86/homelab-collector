#!/bin/bash
# No args: run the schedule (supercronic) and, if config has ops_api, the ops API; the container exits (and is
# restarted by its restart policy) when either stops. With args: run one job, e.g. `docker run ... selftest`.
set -e
if [ "$#" -gt 0 ]; then
  exec python -m collector "$@"
fi
python -m collector crontab > /tmp/crontab || cp /app/docker/crontab /tmp/crontab
cat /tmp/crontab
supercronic -passthrough-logs /tmp/crontab &
if python -c "from collector.config import Config; import sys; c = Config(); sys.exit(0 if c.get('ops_api') and c.has_secret('mcp_token') else 1)" 2>/dev/null; then
  python -m collector serve &
fi
wait -n
exit 1
