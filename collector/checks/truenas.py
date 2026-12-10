"""TrueNAS SCALE 25.04+ over the JSON-RPC websocket API (/api/current), API key of a read-only admin. Config:

truenas:
  url: wss://nas.example.lan/api/current
  pin: "AA:BB:..."
  disk_temp_watch: 45      # >  = WATCH, > disk_temp_act = ACT
  disk_temp_act: 50
  replication_max_age_hours: 26
Secret: truenas_api_key
"""
import time

from collector.ws import WebSocket

AREA, SRC = "Infra", "TrueNAS"


class Rpc:
    def __init__(self, cfg):
        self.w = WebSocket(cfg.get("truenas.url"), cfg.get("truenas.pin"))
        self.n = 0
        if self.call("auth.login_with_api_key", [cfg.secret("truenas_api_key") or ""]) is not True:
            raise RuntimeError("TrueNAS API key login failed")

    def call(self, method, params=None):
        self.n += 1
        self.w.send({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or []})
        while True:
            r = self.w.recv()
            if r.get("id") == self.n:
                if "error" in r:
                    raise RuntimeError(f"{method}: {str(r['error'].get('message') or r['error'])[:120]}")
                return r.get("result")


def fetch(cfg):
    rpc = Rpc(cfg)
    try:
        return {"alerts": rpc.call("alert.list"), "pools": rpc.call("pool.query"),
                "disk_temps": rpc.call("disk.temperatures"), "replication": rpc.call("replication.query"),
                "jobs_failed": rpc.call("core.get_jobs", [[["state", "=", "FAILED"],
                                                           ["time_finished", ">", {"$date": int((time.time() - 86400) * 1000)}]],
                                                          {"order_by": ["-id"], "limit": 20}])}
    finally:
        rpc.w.close()


def _ts(v):
    return v["$date"] / 1000 if isinstance(v, dict) and "$date" in v else 0


def evaluate(d, rep, temp_watch=45, temp_act=50, repl_max_h=26, now=None):
    now = now or time.time()
    for a in d["alerts"] or []:
        if a.get("level") != "INFO" and not a.get("dismissed"):
            rep.add("ACT" if a.get("level") in ("CRITICAL", "ERROR", "ALERT", "EMERGENCY") else "WATCH", AREA, SRC,
                    f"alert {a.get('level')}: {(a.get('formatted') or a.get('klass') or '')[:100]}")
    healthy = True
    for p in d["pools"] or []:
        pct = p["allocated"] / p["size"] * 100 if p.get("size") else 0
        if p.get("status") != "ONLINE" or not p.get("healthy"):
            healthy = False
            rep.add("ACT", AREA, SRC, f"pool {p['name']} {p.get('status')}")
        elif pct > 80:
            rep.add("ACT" if pct > 90 else "WATCH", AREA, SRC, f"pool {p['name']} {pct:.0f} % full")
        if (p.get("scan") or {}).get("errors"):
            healthy = False
            rep.add("ACT", AREA, SRC, f"pool {p['name']} scrub found {p['scan']['errors']} errors")
    done = 0
    for r in d["replication"] or []:
        st = r.get("state") or {}
        age = (now - _ts(st.get("datetime"))) / 3600
        if st.get("state") == "ERROR":
            rep.add("ACT", AREA, SRC, f"replication {r['name']} ERROR: {str(st.get('error'))[:100]}")
        elif age > repl_max_h:
            rep.add("ACT", AREA, SRC, f"replication {r['name']} last ran {age:.0f} h ago")
        else:
            done += 1
    for name, t in (d["disk_temps"] or {}).items():
        if isinstance(t, (int, float)) and t > temp_watch:
            rep.add("ACT" if t > temp_act else "WATCH", AREA, SRC, f"disk {name} {t:.0f} °C")
    rep.detail("TrueNAS pools and disks", ["pool", "status", "used %"],
               [[p["name"], p.get("status"), f"{p['allocated'] / p['size'] * 100:.0f}" if p.get("size") else "?"]
                for p in d["pools"] or []],
               "Disk temperatures °C: " + ", ".join(f"{k} {v:.0f}" for k, v in sorted((d["disk_temps"] or {}).items())
                                                   if isinstance(v, (int, float))))
    rep.data["truenas"] = {"pools_used_pct": {p["name"]: round(p["allocated"] / p["size"] * 100, 1)
                                              for p in d["pools"] or [] if p.get("size")},
                           "disk_temps": d["disk_temps"]}
    for j in d["jobs_failed"] or []:
        rep.add("WATCH", AREA, SRC, f"failed job {j.get('method')}")
    if healthy:
        rep.add("OK", AREA, SRC, f"{len(d['pools'] or [])} pools healthy; {done}/{len(d['replication'] or [])} replications current")


def run(cfg, rep):
    evaluate(fetch(cfg), rep, cfg.get("truenas.disk_temp_watch", 45), cfg.get("truenas.disk_temp_act", 50),
             cfg.get("truenas.replication_max_age_hours", 26))
