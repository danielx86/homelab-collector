# homelab-collector

Read-only health checks for a homelab (hypervisor, backup server, NAS, router, Wi-Fi controller, NVR, home automation,
plus config-driven checks for any app), run on a schedule in one small container. Results go to a markdown report in a
private git repo (for a person or an AI reviewer), Uptime Kuma push monitors, Pushover (only new problems) and
Healthchecks.io.

```sh
docker run --rm -v ./config:/config:ro -v ./secrets:/secrets:ro ghcr.io/danielx86/homelab-collector:latest selftest
docker run --rm -v ./config:/config:ro -v ./secrets:/secrets:ro ghcr.io/danielx86/homelab-collector:latest check
```

## Jobs
| Job | Schedule (built-in crontab) | Does |
|---|---|---|
| `selftest` | - | config + which secrets are present (never their values) |
| `check [names]` | - | run checks, print the report, send nothing |
| `snapshot [--dry-run]` | 03:30 daily | copy live config (SSH `cat`, HA, UniFi) into the private repo; commit only changes |
| `nightly [--seed]` | 06:30 daily | all checks; per-area Kuma push; Pushover for ACT or a WATCH new since last run; report committed |
| `digest` | Mon 08:00 | all checks + config drift of the week; always pushed |
| `serve` | always (if config has `ops_api`) | ops API: MCP server for Claude Code on port 8765 (bearer token). Reads + audited writes (HA, NVR, SSH, docs, daily review, dashboard files, app logs, Kuma monitors, guest snapshots) |

No arguments = run the schedule (supercronic); config `schedule.enabled` picks which scheduled jobs run, `schedule.times` sets when (cron, container local time; read at container start). `collector crontab` prints the result.
Outputs without their secret are skipped, so a trial run with no notification secrets is silent.

## Mounts
| Path | Mode | What |
|---|---|---|
| `/config/config.yaml` | ro | everything site-specific; see `config.example.yaml` |
| `/secrets/<name>` | ro | one file per secret (list in `collector/cli.py` `SECRETS`); keep it off any file share |
| `/state` | rw | last-run state (new-problem tracking, Wi-Fi AP memory, UniFi session, SSH known_hosts) |
| `/reports` | rw | checkout of the private repo (cloned on first run, pushed with `git_deploy_key`) |

Connect Claude Code: `claude mcp add --transport http homelab http://<host>:<port>/mcp --header "Authorization: Bearer <mcp_token>"`.

Runs as uid 568 (TrueNAS `apps`; build arg APP_UID) (give it read on `/secrets` + `/config`, write on `/state` + `/reports`). No inbound ports.
Images: `latest` = newest release tag, `main` = newest commit, `vX.Y.Z` per release.

Personal project; see CLAUDE.md for how it is built. MIT licensed.
