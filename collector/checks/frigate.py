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
    a = today6.timestamp() - 12 * 3600          # 18:00 the evening before
    b = min(now, a + 14 * 3600)                 # .. 08:00 (or now)
    rec = {}
    for cam in (cfg.get("recording_night_max", {}) or {}):
        rec[cam] = [(s["start_time"], s.get("duration", 0))
                    for s in net.get_json(f"{base}/api/{cam}/recordings?after={a:.0f}&before={b:.0f}")]
    return {"stats": net.get_json(f"{base}/api/stats"), "evening_start": a, "recordings": rec,
            "reviews": net.get_json(f"{base}/api/review?after={now - 86400:.0f}&before={now:.0f}&limit=1000")}


def hourly(d):
    """camera -> 14 recording-minute totals, hour 0 = 18:00 .. hour 13 = 07:00."""
    out = {}
    for cam, segs in d["recordings"].items():
        per = [0.0] * 14
        for start, dur in segs:
            per[max(0, min(13, int((start - d["evening_start"]) // 3600)))] += dur / 60
        out[cam] = per
    return out


def night_medians(d):
    """22:00-06:00 (hours 4..11): (median, max) per camera."""
    return {cam: (sorted(per[4:12])[4], max(per[4:12])) for cam, per in hourly(d).items()}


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
    hrs = hourly(d)
    if hrs:
        cams_h = list(hrs)
        rep.detail("Recording minutes per hour (18:00-08:00)", ["hour", *cams_h],
                   [[f"{(18 + i) % 24:02d}"] + [f"{hrs[c][i]:.0f}" for c in cams_h] for i in range(14)],
                   "Minutes of recorded (motion) video per camera per hour. Compare with the baselines in the reports repo guide.")
    rep.detail("Frigate cameras", ["camera", "camera fps", "detect fps", "process fps", "skipped fps"],
               [[c, v.get("camera_fps"), v.get("detection_fps"), v.get("process_fps"), v.get("skipped_fps")]
                for c, v in cams.items()])
    by = {}
    for r in d["reviews"]:
        for o in r["data"]["objects"]:
            k = (r["camera"], o)
            by.setdefault(k, [0, 0])[0 if r.get("severity") == "alert" else 1] += 1
    if by:
        rep.detail("Reviews last 24 h by camera and object", ["camera", "object", "alerts", "detections"],
                   [[c, o, a, n] for (c, o), (a, n) in sorted(by.items())])
    rep.data["frigate"] = {"rec_min_per_hour_from_18h": {c: [round(x, 1) for x in v] for c, v in hrs.items()},
                           "night_median_max": med, "cameras": {c: {k: v.get(k) for k in ("camera_fps", "detection_fps",
                                                                                     "process_fps", "skipped_fps")}
                                                                for c, v in cams.items()},
                           "reviews_24h": {f"{c}:{o}": v for (c, o), v in by.items()},
                           "detector_ms": det, "uptime_d": round(up, 2)}
    rep.add("WATCH" if noisy else "OK", "Recording", SRC,
            f"night median rec-min/h 22-06: {parts or 'n/a'}. 24 h reviews: {len(d['reviews'])} ({top})")


def run(cfg, rep):
    evaluate(fetch(cfg), rep, set(cfg.get("frigate.ignore_cameras", []) or []), cfg.get("frigate.storage_watch_pct", 80),
             cfg.get("recording_night_max", {}))
