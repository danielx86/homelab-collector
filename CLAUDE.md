# homelab-collector

A **public** container image that runs read-only health checks against a homelab on a schedule and reports results to
Uptime Kuma (push monitors), Pushover (only new problems), Healthchecks.io (dead-man) and a private git repo
(markdown reports for a cloud reviewer). Built by GitHub Actions, published to `ghcr.io/danielx86/homelab-collector`,
run as a TrueNAS custom app.

## The one rule: this repo is public
- **No secrets, ever**: no tokens, passwords, API keys, ping URLs, push tokens. They live in files under `/secrets`
  mounted read-only at runtime. Code reads them with `config.secret("name")`, which never logs the value.
- **No site details in code**: no IPs, hostnames, domains, camera names, entity ids or baselines. They come from
  `/config/config.yaml` (example: `config.example.yaml`, fake values only). Tests use fake values too.
- **App names only in config** (owner's decision 2026-12-10): checks for individual apps/containers are generic types
  (`docker_container`, `http`, `tcp`, `ping`, `json_query`) driven by config entries; never write an app name
  (media apps, dashboards, agents) into code, tests, docs or commit messages. Product-specific API modules for core
  infrastructure (hypervisor, backup server, NAS, Wi-Fi controller, router, NVR, home automation) may be public.
- GitHub push protection is on; it is a safety net, not the plan. Check `git diff` before every commit.
- Commits use the GitHub noreply address (repo-local git config).

## Layout
| Path | What |
|---|---|
| `collector/cli.py` | Entry point: `collector <job>`; jobs: `selftest`, `check [name..]`, `nightly [--seed]`, `digest`, `snapshot [--dry-run]`; check registry `CHECKS` |
| `collector/mcp_server.py` | Ops API: MCP server (Streamable HTTP, JSON only) on `ops_api.port`; tools for checks, HA, Frigate, read-only infra APIs, Cloudflare, SSH, docs. Started next to supercronic by the entrypoint when config has `ops_api` |
| `collector/jobs.py` | nightly (per-area Kuma, Pushover only for ACT or a WATCH new vs `<state>/nightly.json`, Healthchecks ping, report committed) and digest |
| `collector/snapshot.py` | Live config (SSH files, HA automations/scenes/helpers/dashboards, UniFi APs/WLANs) into the private repo; commits only changes |
| `collector/gitrepo.py` | Clone/pull/commit/push of the private repo with a deploy key |
| `collector/net.py`, `collector/ws.py` | Pinned HTTPS (cert checked before credentials are sent), plain JSON GET, docker socket; minimal websocket client |
| `collector/config.py` | Loads `/config/config.yaml` (or `$COLLECTOR_CONFIG`) and secrets from `/secrets` (or `$COLLECTOR_SECRETS`) |
| `collector/report.py` | Report lines (ACT / WATCH / OK per area) and markdown rendering |
| `collector/notify/` | Outputs: `kuma.py`, `pushover.py`, `healthchecks.py` (all never raise; unconfigured = silently skipped) |
| `collector/checks/` | One module per source: generic (config-driven app checks), proxmox, pbs, truenas, unifi, opnsense, frigate, homeassistant (+ weather chain, alert chain). Each has `fetch` (I/O) / `evaluate` (pure, tested) / `run(cfg, rep)` and only reads |
| `docker/crontab` | fallback schedule; normally generated at start from config `schedule.times` (`collector crontab`) |
| `tests/` | pytest, no network: checks get fake HTTP responses |

## Levels
ACT = do something (Kuma area DOWN + Pushover), WATCH = keep an eye on it (Pushover only when new vs the previous
run, numbers ignored), OK = fine. A source that can't be reached is a WATCH, never a crash: one failing check must not
stop the run.

## Develop
```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
ruff check . && pytest -q
COLLECTOR_CONFIG=config.example.yaml COLLECTOR_SECRETS=/tmp/none python -m collector selftest
docker build -t collector:dev . && docker run --rm collector:dev selftest
```

## Release (CI/CD)
- Every push / PR: `.github/workflows/ci.yml` runs ruff + pytest + a test docker build.
- Push to `main`: image tagged `main` and `sha-<short>`. Tag `vX.Y.Z`: image tagged `X.Y.Z`, `X.Y`, `latest`.
- TrueNAS runs `:latest`; roll back by pinning an older `X.Y.Z` tag in the app.
- Dependabot keeps actions, pip and the base image current (PRs; CI must be green to merge).

## Runtime (TrueNAS custom app)
Mounts: `/config` (ro, config.yaml), `/secrets` (ro, one file per secret, dataset NOT shared over SMB), `/state` (rw,
last-run state), `/reports` (rw, git checkout of the private ops repo; pushed with a deploy key from `/secrets`).
Runs as uid 568 (TrueNAS `apps`; build arg APP_UID). No inbound ports.

## Working rules for Claude in this repo
- Checks, snapshot and reports are read-only against the homelab: never add a write call there. The **ops API**
  (`collector/mcp_server.py`, job `serve`) is the one place with writes, by the owner's decision (2026-12-10): writes are
  separate tools, audited to `<state>/ops-api-audit.log`, HA automation / Frigate config saves back up first, SSH only
  to `ops_api.ssh_hosts`, bearer token required. Keep new write tools in that pattern. Other documented exceptions:
  OPNsense log search is a POST that reads; the HA helper snapshot opens an options flow and aborts it (changes nothing).
- Unconfigured outputs are skipped silently: a trial run with no notification secrets sends nothing.
- Keep checks independent and wrapped (see `report.section`).
- Add/adjust a test with every check change; keep CI green before tagging.
- When porting from the private ops repo, move site values into `config.example.yaml` keys with fake defaults.
