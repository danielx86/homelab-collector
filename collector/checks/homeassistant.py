"""Home Assistant (long-lived token). Three areas, all entity ids from config:

homeassistant:
  url: http://ha.example.lan:8123
  expect_states: {binary_sensor.door: [on, off]}   # entity -> allowed states (WATCH otherwise)
  disabled_on_purpose: []                          # automations allowed to be off
weather_chain:                                     # any break = ACT (Area "Weather chain")
  automation: automation.weather_alerts
  api_status: binary_sensor.weather_api_status     # must be "on"
  feed_updated: sensor.weather_last_updated        # its last_updated must be < max_feed_age_min old
  max_feed_age_min: 60
  active_count: sensor.weather_alerts              # shown in the OK line
  must_be_available: [media_player.speaker]
  notify_services: [mobile_app_phone]
  update_entity: update.weather_integration        # "on" = WATCH (update available)
alert_chain:                                       # Area "Alert chain": person alerts that weren't pushed
  frigate_url: http://nvr.example.lan:5000
  push_automation: automation.person_alert_push
  cameras: [front]                                 # cameras whose person alerts should push
  enable_switch: input_boolean.person_alerts       # gate: off = not pushed on purpose
  garage_sensor: binary_sensor.garage_door         # gate: changed < garage_quiet_min before
  garage_quiet_min: 10
  cooldown_s: 60
  cooldown_scope: all                              # all = one cooldown shared by every camera; camera = per camera
Secret: homeassistant_token
"""
import datetime as dt
import time
import urllib.parse

from collector import net
from collector.ws import WebSocket


class Api:
    def __init__(self, cfg):
        self.base = cfg.get("homeassistant.url").rstrip("/")
        self.token = cfg.secret("homeassistant_token") or ""
        self.hdr = {"Authorization": "Bearer " + self.token}

    def get(self, path):
        return net.get_json(self.base + path, self.hdr, timeout=90)

    def ws(self, msg):
        w = WebSocket(self.base.replace("http", "ws", 1) + "/api/websocket")
        try:
            w.recv()
            w.send({"type": "auth", "access_token": self.token})
            if w.recv().get("type") != "auth_ok":
                raise RuntimeError("HA websocket auth failed")
            w.send({"id": 1, **msg})
            while True:
                r = w.recv()
                if r.get("id") == 1:
                    return r.get("result")
        finally:
            w.close()

    @staticmethod
    def _iso(t):
        return urllib.parse.quote(dt.datetime.fromtimestamp(t, dt.UTC).isoformat())

    def history_attrs(self, entity, a, b):
        h = self.get(f"/api/history/period/{self._iso(a)}?end_time={self._iso(b)}&filter_entity_id={entity}"
                     "&significant_changes_only=0")
        # attribute-only changes move last_updated, not last_changed
        return [(dt.datetime.fromisoformat(r.get("last_updated") or r["last_changed"]).timestamp(), r.get("attributes", {}))
                for r in (h[0] if h else [])]

    def history(self, entity, a, b):
        h = self.get(f"/api/history/period/{self._iso(a)}?end_time={self._iso(b)}&filter_entity_id={entity}"
                     "&significant_changes_only=0&minimal_response&no_attributes")
        return [(dt.datetime.fromisoformat(r["last_changed"]).timestamp(), r["state"]) for r in (h[0] if h else [])]

    def runs(self, entity, a, b):
        return sorted(dt.datetime.fromisoformat(x["when"]).timestamp()
                      for x in self.get(f"/api/logbook/{self._iso(a)}?end_time={self._iso(b)}&entity={entity}")
                      if (x.get("message") or "").startswith("triggered"))


# ---- HA core (Area Infra)

def evaluate_core(states, issues, rep, expect=None, disabled=()):
    active = [i for i in issues if not i.get("dismissed_version") and not i.get("ignored")]
    if active:
        rep.add("WATCH", "Infra", "Home Assistant", f"{len(active)} repairs: " + ", ".join(i["issue_id"][:50] for i in active[:4]))
    for e, ok in (expect or {}).items():
        v = states.get(e, {}).get("state")
        if v not in [str(x).lower() if isinstance(x, bool) else str(x) for x in ok]:
            rep.add("WATCH", "Infra", "Home Assistant", f"{e} = {v}")
    off = sorted(e for e, s in states.items() if e.startswith("automation.") and s["state"] != "on" and e not in disabled)
    if off:
        rep.add("WATCH", "Infra", "Home Assistant", f"automations not on: {', '.join(off)}")
    if not active and not off:
        rep.add("OK", "Infra", "Home Assistant", f"no repairs, {sum(e.startswith('automation.') for e in states)} automations on")


# ---- Weather chain (Area Weather chain): any break is ACT

def evaluate_weather(states, notify, rep, wc, now=None):
    now = now or time.time()
    g = lambda e: states.get(e, {}).get("state", "missing")
    bad = []
    if wc.get("automation") and g(wc["automation"]) != "on":
        bad.append(f"automation is {g(wc['automation'])}")
    if wc.get("api_status") and g(wc["api_status"]) != "on":
        bad.append(f"weather API status {g(wc['api_status'])}")
    age = None
    if wc.get("feed_updated"):
        lu = states.get(wc["feed_updated"], {}).get("last_updated")
        age = (now - dt.datetime.fromisoformat(lu).timestamp()) / 60 if lu else None
        if age is None or age > wc.get("max_feed_age_min", 60):
            bad.append(f"feed last updated {age:.0f} min ago" if age is not None else "feed sensor missing")
    for e in wc.get("must_be_available", []):
        if g(e) in ("unavailable", "unknown", "missing"):
            bad.append(f"{e} {g(e)}")
    for svc in wc.get("notify_services", []):
        if svc not in notify:
            bad.append(f"notify.{svc} missing (phone app logged out?)")
    for b in bad:
        rep.add("ACT", "Weather chain", "Home Assistant", b)
    if wc.get("update_entity") and g(wc["update_entity"]) == "on":
        rep.add("WATCH", "Weather chain", "Home Assistant", "weather integration update available")
    if not bad:
        n = g(wc["active_count"]) if wc.get("active_count") else "?"
        rep.add("OK", "Weather chain", "Home Assistant",
                f"feed fresh ({age:.0f} min), {n} active alerts, outputs available, automation on" if age is not None
                else "outputs available, automation on")


# ---- Alert chain (Area Alert chain)

def _state_at(hist, t, default=None):
    s = default
    for when, st in hist:
        if when <= t:
            s = st
    return s


def analyze_alerts(reviews, runs, enable_hist, garage_hist, ac):
    """rows: one per person alert on ac['cameras']; why_not explains a missing push (gate) or is 'unexplained'."""
    cams = set(ac.get("cameras", []))
    garage_changes = [w for i, (w, s) in enumerate(garage_hist) if i == 0 or s != garage_hist[i - 1][1]]
    per_cam = ac.get("cooldown_scope", "all") == "camera"
    rows, last_push = [], {}
    for r in sorted(reviews, key=lambda x: x["start_time"]):
        if r.get("severity") != "alert" or "person" not in r["data"]["objects"] or r["camera"] not in cams:
            continue
        t, t_end = r["start_time"], (r.get("end_time") or r["start_time"]) + 15
        pushed = any(t <= x <= t_end for x in runs)
        why = []
        if not pushed:
            if _state_at(enable_hist, t, "on") != "on":
                why.append("alerts switched off")
            gc = [w for w in garage_changes if w <= t]
            if gc and t - gc[-1] < ac.get("garage_quiet_min", 10) * 60:
                why.append("garage changed just before")
            lp = last_push.get(r["camera"] if per_cam else "*")
            if lp and t - lp < ac.get("cooldown_s", 60):
                why.append("cooldown")
        else:
            last_push[r["camera"] if per_cam else "*"] = t
        rows.append({"t": t, "camera": r["camera"], "pushed": pushed, "why": why, "id": r["id"]})
    detections = [r for r in reviews if r.get("severity") == "detection" and "person" in r["data"]["objects"]
                  and r["camera"] in cams]
    return rows, detections


def evaluate_wind(hist, rep, now_attrs):
    """hist: [(ts, attrs)] of the weather entity overnight. Wind explains motion noise (trees, decorations)."""
    speeds = [a.get("wind_speed") for _, a in hist if isinstance(a.get("wind_speed"), (int, float))]
    unit = now_attrs.get("wind_speed_unit", "")
    per_hour = {}
    for t, at in hist:
        if isinstance(at.get("wind_speed"), (int, float)):
            h = dt.datetime.fromtimestamp(t).strftime("%m-%d %H:00")
            per_hour[h] = max(per_hour.get(h, 0), at["wind_speed"])
    rows = [[h, f"{v:.0f}"] for h, v in sorted(per_hour.items())]
    rep.detail(f"Wind overnight 18:00-08:00, max per hour ({unit})", ["hour", "wind"], rows or [["-", "no data"]],
               f"max {max(speeds):.0f} {unit}, now {now_attrs.get('wind_speed')} {unit}. Over ~15 {unit} expect more "
               "recording on outdoor cameras (trees, decorations); check before proposing a mask." if speeds else "")
    rep.data["wind"] = {"max": max(speeds) if speeds else None, "now": now_attrs.get("wind_speed"), "unit": unit}


def evaluate_alerts(rows, detections, rep):
    unexplained = [x for x in rows if not x["pushed"] and not x["why"]]
    for x in unexplained:
        hm = dt.datetime.fromtimestamp(x["t"]).strftime("%H:%M:%S")  # container local time (TZ env)
        rep.add("WATCH", "Alert chain", "Home Assistant",
                f"{hm} {x['camera']} person alert not pushed and no gate explains it (review {x['id']})")
    gated = {}
    for x in rows:
        for w in x["why"]:
            gated[w] = gated.get(w, 0) + 1
    rep.add("WATCH" if unexplained else "OK", "Alert chain", "Home Assistant",
            f"{len(rows)} person alerts, {sum(x['pushed'] for x in rows)} pushed; held back by gates: "
            + (", ".join(f"{k} x{v}" for k, v in gated.items()) or "none")
            + f"; person detections without alert: {len(detections)}")
    rep.detail("Person alerts last 24 h", ["time", "camera", "pushed", "why not pushed", "review id"],
               [[dt.datetime.fromtimestamp(x["t"]).strftime("%m-%d %H:%M:%S"), x["camera"], "yes" if x["pushed"] else "no",
                 ", ".join(x["why"]) or ("UNEXPLAINED" if not x["pushed"] else ""), x["id"]] for x in rows]
               or [["-", "none", "", "", ""]],
               "Gates: alerts switched off (input_boolean), garage door changed < 10 min before (people at the cars), "
               "cooldown (alert_chain.cooldown_s / cooldown_scope). UNEXPLAINED = Frigate alerted, nothing held it back, but no push ran: look at HA traces.")
    rep.detail("Person detections without alert (street / outside zones)", ["time", "camera", "review id"],
               [[dt.datetime.fromtimestamp(r["start_time"]).strftime("%m-%d %H:%M:%S"), r["camera"], r["id"]]
                for r in detections] or [["-", "none", ""]])
    rep.data["alert_chain"] = {"alerts": len(rows), "pushed": sum(x["pushed"] for x in rows),
                               "unexplained": [x["id"] for x in rows if not x["pushed"] and not x["why"]],
                               "gated": {w: sum(w in x["why"] for x in rows) for w in {w for x in rows for w in x["why"]}},
                               "detections_without_alert": len(detections)}


def _reviews(frigate_url, a, b):
    out, before = [], b
    while True:
        page = net.get_json(f"{frigate_url.rstrip('/')}/api/review?after={a:.0f}&before={before:.0f}&limit=500")
        out += page
        if len(page) < 500:
            return out
        before = min(r["start_time"] for r in page)


def run(cfg, rep):
    api = Api(cfg)
    states = {s["entity_id"]: s for s in api.get("/api/states")}
    issues = (api.ws({"type": "repairs/list_issues"}) or {}).get("issues", [])
    evaluate_core(states, issues, rep, cfg.get("homeassistant.expect_states", {}),
                  set(cfg.get("homeassistant.disabled_on_purpose", []) or []))
    wc = cfg.get("weather_chain")
    if wc:
        notify = next((d["services"] for d in api.get("/api/services") if d["domain"] == "notify"), {})
        rep.section("Weather chain", "Home Assistant", evaluate_weather, states, notify, rep, wc)
    we = cfg.get("homeassistant.weather_entity")
    if we:
        def wind():
            b = time.time()
            ev = dt.datetime.fromtimestamp(b).replace(hour=18, minute=0, second=0, microsecond=0)
            if ev.timestamp() > b - 12 * 3600:
                ev -= dt.timedelta(days=1)
            evaluate_wind(api.history_attrs(we, ev.timestamp(), min(b, ev.timestamp() + 14 * 3600)), rep,
                          states.get(we, {}).get("attributes", {}))
        rep.section("Recording", "Home Assistant", wind)
    ac = cfg.get("alert_chain")
    if ac:
        def alerts():
            b = time.time()
            a = b - 86400
            rows, det = analyze_alerts(
                _reviews(ac["frigate_url"], a, b), api.runs(ac["push_automation"], a, b + 60),
                api.history(ac["enable_switch"], a - 86400, b) if ac.get("enable_switch") else [],
                [h for h in api.history(ac["garage_sensor"], a - 86400, b) if h[1] in ("on", "off")]
                if ac.get("garage_sensor") else [], ac)
            evaluate_alerts(rows, det, rep)
        rep.section("Alert chain", "Home Assistant", alerts)
