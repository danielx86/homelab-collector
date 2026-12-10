"""UniFi Network (local View Only admin). Two areas: Infra (APs, channel load, connection success) and
Camera Wi-Fi (per camera: signal, retries, reconnects, AP changes since the last run). Config:

unifi:
  url: https://controller.example.lan:11443
  pin: "AA:BB:..."
  username: viewer
  site: default
cameras: {front: 192.0.2.10}
wifi: {signal_min: -75, retries_max: 50, busy_24ghz_pct: 70, success_min_pct: 98}
Secret: unifi_password. Session cookie cached in <state>/unifi_session.json (0600) to avoid the login rate limit.
"""
import json
import os
import time
from pathlib import Path

from collector import net


class Client:
    def __init__(self, cfg):
        self.base, self.pin = cfg.get("unifi.url").rstrip("/"), cfg.get("unifi.pin")
        self.site = cfg.get("unifi.site", "default")
        self.cookie, self.csrf = "", None
        self.cache = Path(cfg.get("state.dir", "/state")) / "unifi_session.json"
        try:
            s = json.loads(self.cache.read_text())
            if time.time() - s["t"] < 3600:
                self.cookie, self.csrf = s["cookie"], s["csrf"]
                if self._req("GET", "/proxy/network/api/self")[0] == 200:
                    return
        except Exception:  # noqa: BLE001
            self.cache.unlink(missing_ok=True)  # unreadable or stale cache: log in fresh
        self.cookie, self.csrf = "", None
        st, _ = self._req("POST", "/api/auth/login", {"username": cfg.get("unifi.username"),
                                                      "password": cfg.secret("unifi_password"), "rememberMe": False})
        if st != 200:
            raise RuntimeError(f"UniFi login failed: HTTP {st}" + (" (rate limited)" if st == 429 else ""))
        try:
            self.cache.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.cache, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"t": time.time(), "cookie": self.cookie, "csrf": self.csrf}, f)
        except OSError:
            pass

    def _req(self, method, path, body=None):
        h = {}
        if self.cookie:
            h["Cookie"] = self.cookie
        if self.csrf:
            h["X-CSRF-Token"] = self.csrf
        status, headers, raw = net.pinned_raw(self.base + path, self.pin, h, method, body)
        csrf = [v for k, v in headers if k.lower() in ("x-csrf-token", "x-updated-csrf-token")]
        if csrf:
            self.csrf = csrf[-1]
        cookies = [v.split(";", 1)[0] for k, v in headers if k.lower() == "set-cookie"]
        if cookies:
            self.cookie = "; ".join(cookies)
        return status, raw

    def get(self, path):
        st, raw = self._req("GET", "/proxy/network" + path.replace("{site}", self.site))
        if st != 200:
            raise RuntimeError(f"UniFi HTTP {st} for {path}")
        j = json.loads(raw)
        return j.get("data", j) if isinstance(j, dict) else j


def fetch(cfg):
    c = Client(cfg)
    return {"devices": c.get("/api/s/{site}/stat/device") or [], "clients": c.get("/api/s/{site}/stat/sta") or [],
            "connectivity": c.get("/v2/api/site/{site}/wifi-connectivity") or {}}


def evaluate(d, rep, cameras=None, wifi=None, prev_aps=None):
    w = {"signal_min": -75, "retries_max": 50, "busy_24ghz_pct": 70, "success_min_pct": 98, **(wifi or {})}
    names = {dv.get("mac"): dv.get("name") or dv.get("model") for dv in d["devices"]}
    for dv in d["devices"]:
        if dv.get("state") != 1:
            rep.add("ACT", "Infra", "UniFi", f"AP {dv.get('name')} offline")
        for r in dv.get("radio_table_stats") or []:
            if r.get("radio") == "ng" and (r.get("cu_total") or 0) > w["busy_24ghz_pct"]:
                rep.add("WATCH", "Infra", "UniFi", f"AP {dv.get('name')} 2.4 GHz {r['cu_total']} % busy")
    ratio = ((d["connectivity"] or {}).get("attempts") or {}).get("success_ratio")
    if isinstance(ratio, (int, float)) and ratio < w["success_min_pct"]:
        rep.add("WATCH", "Infra", "UniFi", f"Wi-Fi connection success {ratio:.0f} %")
    up_aps = sum(dv.get("state") == 1 for dv in d["devices"])
    rep.add("OK", "Infra", "UniFi", f"{up_aps}/{len(d['devices'])} APs up, {len(d['clients'])} clients")

    sta = {(c.get("ip") or c.get("last_ip")): c for c in d["clients"]}
    parts, aps = [], {}
    for cam, ip in (cameras or {}).items():
        c = sta.get(ip)
        if not c:
            rep.add("ACT", "Camera Wi-Fi", "UniFi", f"{cam} not connected to Wi-Fi")
            continue
        ap = names.get(c.get("ap_mac"), c.get("ap_mac"))
        sig, rt, up = c.get("signal"), c.get("wifi_tx_retries_percentage") or 0, (c.get("uptime") or 0) / 3600
        aps[cam] = ap
        parts.append(f"{cam} {ap} {sig} dBm {rt:.0f} % up {up:.0f} h")
        if sig is not None and sig < w["signal_min"]:
            rep.add("WATCH", "Camera Wi-Fi", "UniFi", f"{cam} weak signal {sig} dBm on {ap}")
        if rt > w["retries_max"]:
            rep.add("WATCH", "Camera Wi-Fi", "UniFi", f"{cam} retries {rt:.0f} % on {ap}")
        if up < 24:
            rep.add("WATCH", "Camera Wi-Fi", "UniFi", f"{cam} reconnected {up:.1f} h ago (Wi-Fi drop, roam or reboot)")
        prev = (prev_aps or {}).get(cam)
        if prev and prev != ap:
            rep.add("WATCH", "Camera Wi-Fi", "UniFi", f"{cam} moved AP {prev} -> {ap}")
    rep.state["camera_aps"] = aps
    rows, data = [], {}
    for cam, ip in (cameras or {}).items():
        c = sta.get(ip)
        if c:
            row = {"ap": names.get(c.get("ap_mac"), c.get("ap_mac")), "signal": c.get("signal"),
                   "retries_pct": c.get("wifi_tx_retries_percentage"), "uptime_h": round((c.get("uptime") or 0) / 3600, 1),
                   "tx_mbps": round((c.get("tx_rate") or 0) / 1000, 1), "rx_mbps": round((c.get("rx_rate") or 0) / 1000, 1),
                   "channel": c.get("channel"), "radio": c.get("radio")}
            data[cam] = row
            rows.append([cam, *row.values()])
    if rows:
        rep.detail("Camera Wi-Fi", ["camera", "AP", "signal dBm", "retries %", "uptime h", "tx Mbps", "rx Mbps", "channel", "radio"], rows,
                   "uptime = time since the camera last (re)connected; under 24 h means a drop, roam or reboot.")
    apr = []
    for dv in d["devices"]:
        cu = {r.get("radio"): r.get("cu_total") for r in dv.get("radio_table_stats") or []}
        apr.append([dv.get("name"), "up" if dv.get("state") == 1 else "DOWN", dv.get("num_sta"), cu.get("ng"), cu.get("na")])
    rep.detail("Access points", ["AP", "state", "clients", "2.4 GHz busy %", "5 GHz busy %"], apr)
    rep.data["unifi"] = {"cameras": data, "aps": {r[0]: {"clients": r[2], "busy_24": r[3], "busy_5": r[4]} for r in apr},
                         "connection_success_pct": ratio}
    if parts:
        rep.add("OK", "Camera Wi-Fi", "UniFi", "; ".join(parts))


def run(cfg, rep):
    evaluate(fetch(cfg), rep, cfg.get("cameras", {}), cfg.get("wifi", {}), rep.prev_state.get("camera_aps"))
