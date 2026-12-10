"""collector <job>. Jobs: selftest (phase 2); nightly, digest, snapshot arrive with the ported checks (phase 3)."""
import sys

from collector import __version__
from collector.config import Config

SECRETS = ["pushover_app_token", "pushover_user_key", "kuma_push_tokens", "healthchecks_ping_url"]


def selftest(cfg):
    """Config loads, secrets present (names only, values never shown)."""
    print(f"homelab-collector {__version__}")
    print(f"config: {cfg.path} ({len(cfg.data)} top-level keys)")
    for s in SECRETS:
        print(f"secret {s}: {'present' if cfg.has_secret(s) else 'missing'}")
    return 0


JOBS = {"selftest": selftest}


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
    return JOBS[argv[0]](cfg)
