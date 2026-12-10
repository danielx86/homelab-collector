"""Healthchecks.io dead-man ping. Secret 'healthchecks_ping_url'. Never raises."""
import urllib.request


def ping(cfg, ok=True, msg=""):
    url = cfg.secret("healthchecks_ping_url")
    if not url:
        return "not configured"
    try:
        urllib.request.urlopen(urllib.request.Request(url + ("" if ok else "/fail"), data=msg.encode()[:10000]),
                               timeout=15)
        return None
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}"
