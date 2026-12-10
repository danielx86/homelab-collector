"""OPNsense (API key of a user with status/log/lease page privileges only). Config:

opnsense:
  url: https://router.example.lan
  pin: "AA:BB:..."
  wan_gateway: WAN_DHCP        # gateway whose trouble is ACT (others: WATCH)
cameras: {front: 192.0.2.10}   # shared: each needs a DHCP lease
Secrets: opnsense_key, opnsense_secret
The only POST is the log viewer's search call, which reads.
"""
import base64
import datetime as dt

from collector import net

AREA, SRC = "Infra", "OPNsense"


def fetch(cfg):
    base, pin = cfg.get("opnsense.url").rstrip("/"), cfg.get("opnsense.pin")
    auth = base64.b64encode(f"{cfg.secret('opnsense_key')}:{cfg.secret('opnsense_secret')}".encode()).decode()
    hdr = {"Authorization": "Basic " + auth}
    return {
        "gateways": net.pinned_request(base + "/api/routes/gateway/status", pin, hdr).get("items", []),
        "gateway_log": net.pinned_request(base + "/api/diagnostics/log/core/gateways", pin, hdr, method="POST",
                                          body={"current": 1, "rowCount": 300, "searchPhrase": ""}).get("rows", []),
        "leases": [r["address"] for r in net.pinned_request(base + "/api/dnsmasq/leases/search", pin, hdr).get("rows", [])],
    }


def evaluate(d, rep, wan="WAN_DHCP", cameras=None, now=None):
    now = now or dt.datetime.now().astimezone()
    for gw in d["gateways"]:
        loss = float(str(gw.get("loss", "0")).split()[0].rstrip("%") or 0)
        if gw.get("status_translated") != "Online" or loss > 5:
            rep.add("ACT" if gw.get("name") == wan else "WATCH", AREA, SRC,
                    f"gateway {gw.get('name')} {gw.get('status_translated')} loss {gw.get('loss')}")
    since = now - dt.timedelta(days=1)
    alarms = [r for r in d["gateway_log"] if "Alarm:" in (r.get("line") or "") and "-> none" not in r["line"]
              and dt.datetime.fromisoformat(r["timestamp"]) > since]
    v4 = [r for r in alarms if f"{wan} " in r["line"] or f"{wan} (" in r["line"]]
    rep.add("WATCH" if v4 else "OK", AREA, SRC, f"WAN alarms last 24 h: {len(alarms)} ({len(v4)} on {wan})")
    missing = [n for n, ip in (cameras or {}).items() if ip not in d["leases"]]
    if missing:
        rep.add("WATCH", AREA, SRC, f"no DHCP lease for {', '.join(missing)}")


def run(cfg, rep):
    evaluate(fetch(cfg), rep, cfg.get("opnsense.wan_gateway", "WAN_DHCP"), cfg.get("cameras", {}))
