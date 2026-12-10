"""Proxmox VE (read-only API token, e.g. role PVEAuditor). Config:

proxmox:
  url: https://pve.example.lan:8006
  pin: "AA:BB:..."            # SHA-256 cert fingerprint (self-signed); token is sent only after it matches
  retired_guests: []          # vmids stopped on purpose
Secret: proxmox_token  ("user@realm!tokenid=secret")
"""
import re
import time
import urllib.parse

from collector import net

AREA, SRC = "Infra", "Proxmox"


class Api:
    def __init__(self, cfg):
        self.base, self.pin = cfg.get("proxmox.url").rstrip("/"), cfg.get("proxmox.pin")
        self.hdr = {"Authorization": "PVEAPIToken=" + (cfg.secret("proxmox_token") or "")}

    def get(self, path):
        return net.pinned_request(f"{self.base}/api2/json{path}", self.pin, self.hdr)["data"]


def fetch(api, days=1.0):
    """Everything evaluate() needs, for the first node."""
    since = int(time.time() - days * 86400)
    node = api.get("/nodes")[0]["node"]
    guests = []
    for kind in ("qemu", "lxc"):
        for g in api.get(f"/nodes/{node}/{kind}") or []:
            guests.append({k: g.get(k) for k in ("vmid", "name", "status", "uptime")})
    runs = []
    for t in api.get(f"/nodes/{node}/tasks?typefilter=vzdump&limit=1") or []:
        log = api.get(f"/nodes/{node}/tasks/{urllib.parse.quote(t['upid'], safe='')}/log?limit=5000") or []
        per = {}
        for ln in (x.get("t", "") for x in log):
            m = re.search(r"(Starting|Finished) Backup of VM (\d+)", ln)
            if m:
                per.setdefault(m[2], {})["finished" if m[1] == "Finished" else "started"] = True
        runs.append({"start": t.get("starttime"), "status": t.get("status"), "guests": per})
    tasks = api.get(f"/nodes/{node}/tasks?since={since}&limit=500") or []
    return {
        "status": api.get(f"/nodes/{node}/status"),
        "guests": sorted(guests, key=lambda g: g["vmid"]),
        "storage": api.get(f"/nodes/{node}/storage") or [],
        "disks": api.get(f"/nodes/{node}/disks/list") or [],
        "updates": [u.get("Package") for u in (api.get(f"/nodes/{node}/apt/update") or [])],
        "tasks_failed": [{"type": t.get("type"), "id": t.get("id"), "status": t.get("status")}
                         for t in tasks if t.get("status") not in (None, "OK")],
        "backup_runs": runs,
    }


def evaluate(d, rep, retired=(), now=None):
    now = now or time.time()
    s = d["status"]
    mem = s["memory"]["used"] / s["memory"]["total"] * 100
    rep.add("ACT" if mem > 95 else "WATCH" if mem > 85 else "OK", AREA, SRC,
            f"host RAM {mem:.0f} %, load {float(s['loadavg'][0]):.1f}, up {s['uptime'] / 86400:.0f} d")
    for g in d["guests"]:
        if g["vmid"] in retired:
            continue
        up = g.get("uptime") or 0
        if g["status"] != "running":
            rep.add("ACT", AREA, SRC, f"{g['vmid']} {g['name']} is {g['status']}")
        elif s["uptime"] - up > 3600 and up < 86400:
            rep.add("WATCH", AREA, SRC, f"{g['vmid']} {g['name']} restarted {up / 3600:.1f} h ago (host up longer)")
    rep.detail("Proxmox guests", ["id", "name", "status", "up h"],
               [[g["vmid"], g["name"], g["status"], round((g.get("uptime") or 0) / 3600)] for g in d["guests"]])
    rep.data["proxmox"] = {"ram_pct": round(mem, 1), "load": float(s["loadavg"][0]), "updates": d["updates"],
                           "guests": {g["name"]: {"status": g["status"], "uptime_h": round((g.get("uptime") or 0) / 3600, 1)}
                                      for g in d["guests"]}}
    for st in d["storage"]:
        if st.get("total"):
            pct = st["used"] / st["total"] * 100
            if pct > 80:
                rep.add("ACT" if pct > 90 else "WATCH", AREA, SRC, f"storage {st['storage']} {pct:.0f} % full")
    runs = d["backup_runs"]
    if not runs or (now - (runs[0]["start"] or 0)) > 26 * 3600 or runs[0]["status"] != "OK":
        rep.add("ACT", AREA, SRC, "nightly backup missing, old or failed")
    else:
        age = now - runs[0]["start"]
        running = {str(g["vmid"]) for g in d["guests"]
                   if g["status"] == "running" and (g.get("uptime") or 0) > age and g["vmid"] not in retired}
        missing = sorted(running - {k for k, v in runs[0]["guests"].items() if v.get("finished")})
        rep.add("WATCH" if missing else "OK", AREA, SRC, f"backup OK ({len(runs[0]['guests'])} guests)"
                + (f", not in last run: {', '.join(missing)}" if missing else ""))
    failed = {}
    for t in d["tasks_failed"]:
        failed.setdefault(f"{t['type']} {t['id'] or ''}".strip(), []).append(t["status"])
    for k, v in failed.items():
        rep.add("WATCH", AREA, SRC, f"failed task {k} x{len(v)}: {str(v[0])[:80]}")
    for dsk in d["disks"]:
        if dsk.get("health") not in ("PASSED", "OK"):
            rep.add("ACT", AREA, SRC, f"disk {dsk.get('devpath')} health {dsk.get('health')}")
        elif isinstance(dsk.get("wearout"), int) and dsk["wearout"] < 30:
            rep.add("WATCH", AREA, SRC, f"disk {dsk.get('devpath')} {dsk['wearout']} % life left")
    if d["updates"]:
        key = [u for u in d["updates"] if u in ("pve-manager", "proxmox-ve") or "kernel" in (u or "")]
        rep.add("WATCH", AREA, SRC, f"{len(d['updates'])} updates pending" + (f" (incl. {', '.join(key)})" if key else ""))


def run(cfg, rep):
    evaluate(fetch(Api(cfg)), rep, set(cfg.get("proxmox.retired_guests", []) or []))
