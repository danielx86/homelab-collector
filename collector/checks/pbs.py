"""Proxmox Backup Server (read-only token with Audit on /). Config:

pbs:
  url: https://backup.example.lan:8007
  pin: "AA:BB:..."
  retired_groups: []        # e.g. ["vm/101"]: old groups kept on purpose, not flagged as stale
  max_age_hours: 26
Secret: pbs_token  ("user@pbs!tokenid:secret")
"""
import time

from collector import net

AREA, SRC = "Infra", "PBS"


def fetch(cfg, days=1.0):
    base, pin = cfg.get("pbs.url").rstrip("/"), cfg.get("pbs.pin")
    hdr = {"Authorization": "PBSAPIToken=" + (cfg.secret("pbs_token") or "")}

    def get(path):
        return net.pinned_request(f"{base}/api2/json{path}", pin, hdr)["data"]

    since = int(time.time() - days * 86400)
    d = {"gc": get("/admin/gc") or [], "prune": get("/admin/prune") or [], "usage": get("/status/datastore-usage") or [],
         "failed_tasks": [{k: t.get(k) for k in ("worker_type", "worker_id", "status")}
                          for t in get(f"/nodes/localhost/tasks?limit=200&errors=true&since={since}") or []],
         "groups": {}}
    for ds in d["usage"]:
        for g in get(f"/admin/datastore/{ds['store']}/groups") or []:
            d["groups"][f"{g['backup-type']}/{g['backup-id']}"] = g.get("last-backup")
    return d


def evaluate(d, rep, retired=(), max_age_h=26, now=None):
    now = now or time.time()
    for g in d["gc"]:
        if g.get("last-run-state") not in (None, "OK") or g.get("still-bad"):
            rep.add("ACT", AREA, SRC, f"garbage collection {g.get('last-run-state')}, bad chunks {g.get('still-bad')}")
    for p in d["prune"]:
        if p.get("last-run-state") not in (None, "OK"):
            rep.add("WATCH", AREA, SRC, f"prune {p.get('last-run-state')}")
    for u in d["usage"]:
        if u.get("total"):
            pct = u["used"] / u["total"] * 100
            if pct > 80:
                rep.add("ACT" if pct > 90 else "WATCH", AREA, SRC, f"datastore {u['store']} {pct:.0f} % full")
    live = {k: v for k, v in d["groups"].items() if k not in retired}
    rep.detail("PBS backup groups", ["group", "newest snapshot age h"],
               [[k, f"{(now - (v or 0)) / 3600:.0f}"] for k, v in sorted(d["groups"].items())])
    rep.data["pbs"] = {"groups_age_h": {k: round((now - (v or 0)) / 3600, 1) for k, v in d["groups"].items()},
                       "usage_pct": {u["store"]: round(u["used"] / u["total"] * 100, 1) for u in d["usage"] if u.get("total")}}
    old = sorted(k for k, last in live.items() if now - (last or 0) > max_age_h * 3600)
    rep.add("ACT" if old else "OK", AREA, SRC, f"newest snapshot older than {max_age_h} h: {', '.join(old)}" if old
            else f"{len(live)} backup groups fresh")
    for t in d["failed_tasks"]:
        rep.add("WATCH", AREA, SRC, f"failed task {t.get('worker_type')} {t.get('worker_id') or ''} {t.get('status')}")


def run(cfg, rep):
    evaluate(fetch(cfg), rep, set(cfg.get("pbs.retired_groups", []) or []), cfg.get("pbs.max_age_hours", 26))
