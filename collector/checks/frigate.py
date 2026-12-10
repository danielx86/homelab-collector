"""Frigate NVR (unauthenticated internal API port). Config:

frigate:
  url: http://nvr.example.lan:5000
  ignore_cameras: []           # e.g. spare cameras that are unplugged
  storage_watch_pct: 80
recording_night_max: {front: 20}   # median recording minutes per hour 22:00-06:00 before a WATCH
Two areas: Infra (streams, detector, storage) and Recording (night motion noise, 24 h object counts).
"""
import datetime as dt
import time

from collector import net

SRC = "Frigate"


def fetch(cfg, now=None):
    base = cfg.get("frigate.url").rstrip("/")
    now = now or time.time()
    today6 = dt.datetime.fromtimestamp(now).replace(hour=6, minute=0, second=0, microsecond=0)
    if dt.datetime.fromtimestamp(now) < today6:
        today6 -= dt.timedelta(days=1)
    b = today6.timestamp()
    a = b - 8 * 3600
    rec = {}
    for cam in (cfg.get("recording_night_max", {}) or {}):
        rec[cam] = [(s["start_time"], s.get("duration", 0))
                    for s in net.get_json(f"{base}/api/{cam}/recordings?after={a:.0f}&before={b:.0f}")]
    return {"stats": net.get_json(f"{base}/api/stats"), "night_start": a, "recordings": rec,
            "reviews": net.get_json(f"{base}/api/review?after={now - 86400:.0f}&before={now:.0f}&limit=1000")}


def night_medians(d):
    out = {}
    for cam, segs in d["recordings"].items():
        per = [0.0] * 8
        for start, dur in segs:
            per[max(0, min(7, int((start - d["night_start"]) // 3600)))] += dur / 60
        out[cam] = (sorted(per)[4], max(per))
    return out


def evaluate(d, rep, ignore=(), storage_watch=80, night_max=None):
    st = d["stats"]
    cams = {c: v for c, v in st.get("cameras", {}).items() if c not in ignore}
    low = [c for c, v in cams.items() if v.get("camera_fps", 0) < 1]
    det = [round(v.get("inference_speed", 0)) for v in st.get("detectors", {}).values()]
    up = st.get("service", {}).get("uptime", 0) / 86400
    rep.add("ACT" if low else "OK", "Infra", SRC, (f"cameras down: {', '.join(low)}; " if low else
                                                    f"{len(cams)} cameras streaming; ") + f"detector {det} ms, up {up:.1f} d")
    for path, s in st.get("service", {}).get("storage", {}).items():
        if "recordings" in path and s.get("total"):
            pct = s["used"] / s["total"] * 100
            rep.add("WATCH" if pct > storage_watch else "OK", "Infra", SRC, f"recordings {s['used'] / 1024:.0f} GB ({pct:.0f} %)")
    med = night_medians(d)
    noisy = []
    for cam, (m, mx) in med.items():
        lim = (night_max or {}).get(cam)
        if lim is not None and m > lim:
            noisy.append(cam)
            rep.add("WATCH", "Recording", SRC, f"{cam} median {m:.0f} rec-min/h overnight (limit {lim}): motion noise? "
                                               f"sample latest.jpg?motion=1 and consider a mask")
    objs = {}
    for r in d["reviews"]:
        for o in r["data"]["objects"]:
            objs[f"{r['camera']}:{o}"] = objs.get(f"{r['camera']}:{o}", 0) + 1
    top = ", ".join(f"{k} {v}" for k, v in sorted(objs.items(), key=lambda kv: -kv[1])[:6]) or "none"
    parts = ", ".join(f"{c} {m:.0f} (max {mx:.0f})" for c, (m, mx) in med.items())
    rep.add("WATCH" if noisy else "OK", "Recording", SRC,
            f"night median rec-min/h 22-06: {parts or 'n/a'}. 24 h reviews: {len(d['reviews'])} ({top})")


def run(cfg, rep):
    evaluate(fetch(cfg), rep, set(cfg.get("frigate.ignore_cameras", []) or []), cfg.get("frigate.storage_watch_pct", 80),
             cfg.get("recording_night_max", {}))
