"""Uptime Kuma 2 socket.io client (Engine.IO v4 over the minimal websocket; login with username + password).

Config: kuma.url (http://host:port), kuma.username. Secret: kuma_password.
"""
import json
import time

from collector.ws import WebSocket


class Kuma:
    def __init__(self, cfg, timeout=60):
        url = cfg.get("kuma.url").rstrip("/").replace("http://", "ws://").replace("https://", "wss://")
        err = None
        for _ in range(3):  # Kuma sometimes never acks a login; a fresh connection usually works
            self.w = WebSocket(url + "/socket.io/?EIO=4&transport=websocket", cfg.get("kuma.pin"), timeout=timeout)
            self.n, self.events = 0, {}
            try:
                self._wait(lambda m: m.startswith("0"))
                self.w.send_text("40")
                self._wait(lambda m: m.startswith("40"))
                r = self.emit("login", {"username": cfg.get("kuma.username", "admin"),
                                        "password": cfg.secret("kuma_password") or "", "token": ""}, timeout=timeout)
            except (TimeoutError, OSError) as e:
                err = e
                self.close()
                continue
            if not r.get("ok"):
                self.close()
                raise RuntimeError(f"Kuma login failed: {r.get('msg')}")
            return
        raise RuntimeError(f"Kuma login: no answer after 3 tries ({err})")

    def _handle(self, m):
        if m == "2":
            self.w.send_text("3")
        elif m.startswith("42"):
            ev, *data = json.loads(m[2:])
            self.events[ev] = data[0] if data else None

    def _wait(self, pred, timeout=30):
        t0 = time.time()
        while time.time() - t0 < timeout:
            m = self.w.recv_text()
            if pred(m):
                return m
            self._handle(m)
        raise TimeoutError("Kuma did not answer")

    def emit(self, event, *args, timeout=30):
        self.n += 1
        nid = str(self.n)
        self.w.send_text("42" + nid + json.dumps([event, *args]))
        m = self._wait(lambda m: m.startswith("43" + nid + "["), timeout)
        return json.loads(m[2 + len(nid):])[0]

    def monitors(self, timeout=10):
        t0 = time.time()
        while "monitorList" not in self.events and time.time() - t0 < timeout:
            self._handle(self.w.recv_text())
        return self.events.get("monitorList") or {}

    def sync_status_page(self, slug):
        """One public group per monitor group (its children), like the original setup."""
        self.events.pop("monitorList", None)
        self.emit("getMonitorList")  # Kuma answers with a fresh monitorList event
        mons = list(self.monitors().values())
        kids = {}
        for m in mons:
            if m.get("parent"):
                kids.setdefault(m["parent"], []).append({"id": m["id"]})
        groups = [{"name": g["name"], "monitorList": kids.get(g["id"], [])}
                  for g in sorted(mons, key=lambda m: m["id"]) if g["type"] == "group"]
        cfg = self.emit("getStatusPage", slug)["config"]
        for k, v in (("footerText", ""), ("customCSS", ""), ("domainNameList", [])):
            cfg.setdefault(k, v)
        return self.emit("saveStatusPage", slug, cfg, cfg.get("icon") or "/icon.svg", groups)

    def close(self):
        self.w.close()
