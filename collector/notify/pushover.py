"""Pushover. Secrets 'pushover_app_token', 'pushover_user_key'. Returns None or an error string; never raises."""
import json
import urllib.parse
import urllib.request


def send(cfg, title, message, *, html=False, url=None, url_title=None, priority=0):
    tok, user = cfg.secret("pushover_app_token"), cfg.secret("pushover_user_key")
    if not tok or not user:
        return "not configured"
    data = {"token": tok, "user": user, "title": title[:250], "message": message[:1024], "priority": priority}
    if html:
        data["html"] = 1
    if url:
        data["url"], data["url_title"] = url, url_title or url
    try:
        r = urllib.request.urlopen("https://api.pushover.net/1/messages.json",
                                   urllib.parse.urlencode(data).encode(), timeout=20)
        return None if json.load(r).get("status") == 1 else "pushover status != 1"
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}"
