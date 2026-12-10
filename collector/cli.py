"""collector <job>. Jobs: selftest, check <name>... ; nightly/digest/snapshot arrive as checks are ported."""
import sys

from collector import __version__
from collector.checks import frigate, generic, homeassistant, kuma, opnsense, pbs, proxmox, truenas, unifi
from collector.config import Config
from collector.report import Report

# name -> (area, source, run(cfg, rep)); a check is skipped when its config section is absent
CHECKS = {
    "generic": ("Apps", "checks", generic.run, "checks"),
    "proxmox": ("Infra", "Proxmox", proxmox.run, "proxmox"),
    "pbs": ("Infra", "PBS", pbs.run, "pbs"),
    "opnsense": ("Infra", "OPNsense", opnsense.run, "opnsense"),
    "unifi": ("Infra", "UniFi", unifi.run, "unifi"),
    "frigate": ("Infra", "Frigate", frigate.run, "frigate"),
    "truenas": ("Infra", "TrueNAS", truenas.run, "truenas"),
    "homeassistant": ("Infra", "Home Assistant", homeassistant.run, "homeassistant"),
    "kuma": ("Infra", "Uptime Kuma", kuma.run, "kuma.status_page"),
}

SECRETS = ["pushover_app_token", "pushover_user_key", "kuma_push_tokens", "healthchecks_ping_url", "proxmox_token",
           "pbs_token", "opnsense_key", "opnsense_secret", "unifi_password",
           "truenas_api_key", "homeassistant_token", "git_deploy_key", "ssh_key",
           "mcp_token", "ops_ssh_key", "cloudflare_api_token"]


def selftest(cfg):
    """Config loads, secrets present (names only, values never shown)."""
    print(f"homelab-collector {__version__}")
    print(f"config: {cfg.path} ({len(cfg.data)} top-level keys)")
    for s in SECRETS:
        print(f"secret {s}: {'present' if cfg.has_secret(s) else 'missing'}")
    return 0


def run_checks(cfg, names, prev_state=None):
    rep = Report(prev_state)
    for n in names:
        area, src, fn, key = CHECKS[n]
        if cfg.get(key) is None:
            continue
        rep.section(area, src, fn, cfg, rep)
    return rep


def check(cfg, names=()):
    """Run the named checks (default: all configured) and print the markdown report."""
    names = list(names) or list(CHECKS)
    unknown = [n for n in names if n not in CHECKS]
    if unknown:
        print(f"unknown check(s): {', '.join(unknown)}; known: {', '.join(CHECKS)}", file=sys.stderr)
        return 2
    rep = run_checks(cfg, names)
    print(rep.markdown("Checks"))
    return 1 if rep.by_level("ACT") else 0


def nightly(cfg, args=()):
    from collector import jobs
    return jobs.nightly(cfg, seed="--seed" in args)


def digest(cfg, args=()):
    from collector import jobs
    return jobs.digest(cfg)


def snapshot(cfg, args=()):
    from collector import snapshot as snap
    return snap.snapshot(cfg, dry="--dry-run" in args)


def serve(cfg, args=()):
    from collector import mcp_server
    return mcp_server.serve(cfg)


DEFAULT_TIMES = {"snapshot": "30 3 * * *", "nightly": "30 6 * * *", "digest": "0 8 * * 1"}


def crontab(cfg):
    """Print the supercronic crontab: config `schedule.times` (cron, container local time) over the defaults."""
    import re
    times = {**DEFAULT_TIMES, **(cfg.get("schedule.times") or {})}
    for job, expr in times.items():
        if job not in DEFAULT_TIMES or not re.fullmatch(r"[0-9*/,\-]+( [0-9*/,\-]+){4}", str(expr).strip()):
            raise SystemExit(f"schedule.times.{job}: bad job or cron expression {expr!r}")
        print(f"{str(expr).strip()}  python -m collector {job} --scheduled")
    return 0


JOBS = {"serve": serve, "crontab": crontab, "selftest": selftest, "check": check, "nightly": nightly, "digest": digest, "snapshot": snapshot}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in JOBS:
        print(f"usage: collector {{{','.join(JOBS)}}}", file=sys.stderr)
        return 2
    try:
        cfg = Config()
    except FileNotFoundError as e:
        print(f"config not found: {e.filename} (mount it at /config/config.yaml or set COLLECTOR_CONFIG)", file=sys.stderr)
        return 3
    if "--scheduled" in argv:  # from the crontab: run only jobs listed in config `schedule.enabled` (default: all)
        argv = [a for a in argv if a != "--scheduled"]
        enabled = cfg.get("schedule.enabled")
        if enabled is not None and argv[0] not in enabled:
            print(f"{argv[0]}: not in schedule.enabled, skipped")
            return 0
    return JOBS[argv[0]](cfg, *([argv[1:]] if argv[0] in ("check", "nightly", "digest", "snapshot") else []))
