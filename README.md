# homelab-collector

Scheduled, read-only homelab health checks in one container. Reports to Uptime Kuma push monitors, Pushover (only
new problems), Healthchecks.io and a private git repo of markdown reports.

```
docker run --rm -v ./config:/config:ro -v ./secrets:/secrets:ro ghcr.io/danielx86/homelab-collector:latest selftest
```

No arguments = run the built-in schedule (supercronic). Config: see `config.example.yaml`. Secrets: one file per
secret in `/secrets` (names in `collector/cli.py`). Images: `latest` = newest release tag, `main` = newest commit.

Personal project; see CLAUDE.md for how it is built. MIT licensed.
