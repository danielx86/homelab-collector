"""Uptime Kuma push monitors. Tokens: secret 'kuma_push_tokens' (JSON {key: token}). Never raises."""
import json
import urllib.parse
import urllib.request


def push(cfg, key, ok=True, msg="OK"):
    try:
        tokens = json.loads(cfg.secret("kuma_push_tokens") or "{}")
        base = cfg.get("kuma.url")
        if not base or key not in tokens:
            return "not configured"
        q = urllib.parse.urlencode({"status": "up" if ok else "down", "msg": msg[:250]})
        urllib.request.urlopen(f"{base}/api/push/{tokens[key]}?{q}", timeout=15)
        return None
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}"
