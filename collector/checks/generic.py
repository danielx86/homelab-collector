"""Generic checks driven entirely by config (app names live only in config):

checks:
  - {type: http, name: web, url: http://host:port/health, expect: 200, area: Apps}
  - {type: tcp, name: broker, host: host, port: 1883}
  - {type: docker_container, name: app, container: compose-app-1}
  - {type: json_query, name: thing, url: http://host/api, path: a.b.c, op: ">", value: 3}
Failures are WATCH (or ACT with `level: ACT`); the area defaults to "Apps".
"""
import socket
import urllib.error
import urllib.request

from collector import net

OPS = {">": lambda a, b: a > b, "<": lambda a, b: a < b, ">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b,
       "==": lambda a, b: a == b, "!=": lambda a, b: a != b}


def _dig(data, dotted):
    for part in dotted.split("."):
        data = data[int(part)] if isinstance(data, list) else data[part]
    return data


def check_one(c, docker_sock="/var/run/docker.sock"):
    """Return (ok, detail). Never raises."""
    t = c.get("type")
    try:
        if t == "http":
            try:
                with urllib.request.urlopen(c["url"], timeout=c.get("timeout", 15)) as r:
                    code = r.status
            except urllib.error.HTTPError as e:
                code = e.code
            ok = code == c.get("expect", 200)
            return ok, f"HTTP {code}"
        if t == "tcp":
            with socket.create_connection((c["host"], int(c["port"])), timeout=c.get("timeout", 5)):
                return True, "port open"
        if t == "docker_container":
            d = net.docker_get(f"/containers/{c['container']}/json", docker_sock)
            if d is None:
                return False, "container not found"
            st = d["State"]
            health = (st.get("Health") or {}).get("Status")
            ok = st.get("Status") == "running" and health in (None, "healthy")
            return ok, f"{st.get('Status')}" + (f", {health}" if health else "") + f", restarts {d.get('RestartCount', 0)}"
        if t == "json_query":
            v = _dig(net.get_json(c["url"], timeout=c.get("timeout", 15)), c["path"])
            ok = OPS[c.get("op", "==")](v, c["value"])
            return ok, f"{c['path']} = {v}"
        return False, f"unknown check type {t!r}"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {str(e)[:100]}"


def run(cfg, rep):
    sock = cfg.get("docker.socket", "/var/run/docker.sock")
    checks = cfg.get("checks", []) or []
    bad = []
    for c in checks:
        ok, detail = check_one(c, sock)
        if not ok:
            bad.append(c["name"])
            rep.add(c.get("level", "WATCH"), c.get("area", "Apps"), c["name"], detail)
    if checks:
        rep.add("OK" if not bad else "WATCH", "Apps", "checks", f"{len(checks) - len(bad)}/{len(checks)} generic checks passed")
