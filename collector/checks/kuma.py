"""Uptime Kuma, read from a public status page (no login). Config:

kuma:
  url: http://kuma.example.lan:3001
  status_page: homelab
A monitor down right now = WATCH (Kuma alerts on it itself); 24 h uptime per monitor goes into the details.
"""
from collector import net

AREA, SRC = "Infra", "Uptime Kuma"


def fetch(cfg):
    base, slug = cfg.get("kuma.url").rstrip("/"), cfg.get("kuma.status_page")
    return {"page": net.get_json(f"{base}/api/status-page/{slug}"),
            "beats": net.get_json(f"{base}/api/status-page/heartbeat/{slug}")}


def evaluate(d, rep):
    names = {str(m["id"]): (g["name"], m["name"]) for g in d["page"]["publicGroupList"] for m in g["monitorList"]}
    hb, up = d["beats"].get("heartbeatList", {}), d["beats"].get("uptimeList", {})
    rows, down, data = [], [], {}
    for mid, (grp, name) in names.items():
        beats = hb.get(mid) or []
        last = beats[-1]["status"] if beats else None
        downs = sum(1 for b in beats if b.get("status") == 0)
        u = up.get(f"{mid}_24")
        if last == 0:
            down.append(name)
        data[name] = {"group": grp, "up_now": last == 1, "uptime_24h_pct": round(u * 100, 2) if u is not None else None,
                      "down_beats_recent": downs}
        if last != 1 or downs or (u is not None and u < 1):
            rows.append([grp, name, {0: "DOWN", 1: "up", 2: "pending", 3: "maintenance"}.get(last, "?"),
                         f"{u * 100:.2f}" if u is not None else "?", downs])
    for n in down:
        rep.add("WATCH", AREA, SRC, f"{n} is down now")
    rep.add("OK" if not down else "WATCH", AREA, SRC,
            f"{len(names) - len(down)}/{len(names)} status-page monitors up; {len(rows)} with any downtime in 24 h")
    rep.detail("Uptime Kuma monitors with downtime (24 h)", ["group", "monitor", "now", "uptime 24 h %", "down beats (recent)"],
               rows or [["-", "none", "", "", ""]])
    rep.data["kuma"] = data


def run(cfg, rep):
    evaluate(fetch(cfg), rep)
