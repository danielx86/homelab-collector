"""Ops API: a small MCP server (Streamable HTTP, JSON responses, no SSE) so Claude Code on another machine can work
on the homelab with the collector's credentials and nothing installed locally.

Config:
ops_api:
  port: 8765
  ssh_hosts: [192.0.2.24, 192.0.2.10]     # hosts ssh_run may reach (root, key: secret ops_ssh_key)
  docs_dir: /reports                       # git checkout whose files read_doc serves (guides, reports, snapshots)
  guide: knowledge/OPS-GUIDE.md            # pointed to in the MCP instructions
Secrets: mcp_token (bearer token clients must send), ops_ssh_key (unrestricted SSH key for ssh_run).

Reads use the collector's read-only accounts. Writes (ha_request non-GET, ha_ws, frigate_request non-GET, ssh_run)
are separate tools so the client asks before each; every write is appended to <state>/ops-api-audit.log, and
Home Assistant automation / Frigate config saves back up the previous version to <state>/backups/ first.
"""
import base64
import datetime as dt
import hmac
import json
import os
import subprocess
import tempfile
import threading
import traceback
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from collector import __version__, net

MAX_OUT = 120_000  # characters per tool result


def _trim(s):
    s = s if isinstance(s, str) else json.dumps(s, indent=1, default=str)
    return s if len(s) <= MAX_OUT else s[:MAX_OUT] + f"\n... [truncated, {len(s)} chars total; narrow the query]"


class Ops:
    def __init__(self, cfg):
        self.cfg = cfg
        self.state = Path(cfg.get("state.dir", "/state"))
        self.lock = threading.Lock()
        self.synced = 0.0

    # ---- helpers
    def audit(self, tool, args, result):
        self.state.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"t": dt.datetime.now().isoformat(timespec="seconds"), "tool": tool, "args": args,
                           "result": str(result)[:300]}, default=str)
        with self.lock, open(self.state / "ops-api-audit.log", "a") as f:
            f.write(line + "\n")

    def backup(self, name, text):
        d = self.state / "backups"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{dt.datetime.now():%Y%m%d-%H%M%S}-{name}"
        p.write_text(text if isinstance(text, str) else json.dumps(text, indent=1))
        return str(p)

    def _file(self, root, path):
        """Resolve root/path inside a configured ops_api.files root (no escaping via .. or symlinks)."""
        roots = self.cfg.get("ops_api.files") or {}
        if root not in roots:
            raise ValueError(f"unknown root {root!r}; configured: {sorted(roots)}")
        base = Path(str(roots[root]).removesuffix(":ro")).resolve()
        target = (base / (path or "")).resolve()
        if target != base and base not in target.parents:
            raise ValueError("path escapes the root")
        return base, target

    def file_read(self, root, path=""):
        _, t = self._file(root, path)
        if t.is_dir():
            return "\n".join(sorted(f"{c.name}/" if c.is_dir() else c.name for c in t.iterdir()))
        return t.read_text(errors="replace")[:MAX_OUT]

    def file_write(self, root, path, text):
        if str((self.cfg.get("ops_api.files") or {}).get(root, "")).endswith(":ro"):
            raise ValueError(f"root {root!r} is read-only")
        base, t = self._file(root, path)
        if t == base or t.is_dir():
            raise ValueError("path must be a file")
        if len(text) > 500_000:
            raise ValueError("file too large")
        bak = self.backup(f"{root}-{str(t.relative_to(base)).replace('/', '_')}", t.read_text()) if t.exists() else None
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(text)
        self.audit("file_write", {"root": root, "path": path}, bak)
        return f"wrote {root}/{path} ({len(text)} chars); previous version: {bak or 'none (new file)'}"

    def _ha(self, method, path, body=None):
        base = self.cfg.get("homeassistant.url").rstrip("/")
        req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + (self.cfg.secret("homeassistant_token") or ""),
                                              "Content-Type": "application/json"}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                raw = r.read().decode()
                return r.status, raw
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="replace")

    # ---- tools
    def run_check(self, names=None):
        from collector.cli import CHECKS, run_checks
        names = names or list(CHECKS)
        return run_checks(self.cfg, names).markdown("Checks (live)")

    def ha_request(self, method="GET", path="/api/states", body=None):
        method = method.upper()
        if method != "GET" and path.startswith("/api/config/automation/config/"):
            st, old = self._ha("GET", path)
            if st == 200:
                self.backup("ha-automation-" + path.rsplit("/", 1)[-1] + ".json", old)
        st, raw = self._ha(method, path, body)
        if method != "GET":
            self.audit("ha_request", {"method": method, "path": path, "body": body}, st)
        return f"HTTP {st}\n{raw}"

    def ha_get(self, path):
        return self.ha_request("GET", path)

    def frigate_get(self, path, image=False):
        return self.frigate_request("GET", path, None, image)

    WS_READ = frozenset({"trace/list", "trace/get", "trace/contexts", "repairs/list_issues", "lovelace/config",
               "lovelace/dashboards/list", "config_entries/get", "validate_config", "search/related", "get_config",
               "get_states", "get_services", "config/entity_registry/list", "config/device_registry/list",
               "config/area_registry/list", "recorder/statistics_during_period", "logbook/get_events", "history/history_during_period"})

    def ha_ws_get(self, message):
        t = str(message.get("type", ""))
        if not (t in self.WS_READ or (t.endswith("/list") and t.split("/")[0].startswith(("input_", "counter", "timer", "schedule")))):
            raise ValueError(f"'{t}' is not a read-only command here; use ha_ws (needs approval)")
        from collector.checks.homeassistant import Api
        return Api(self.cfg).ws(message)

    def ha_ws(self, message):
        from collector.checks.homeassistant import Api
        res = Api(self.cfg).ws(message)
        if not str(message.get("type", "")).endswith(("/list", "/get", "get_config", "get_states", "get_services")):
            self.audit("ha_ws", message, "sent")
        return res

    def frigate_request(self, method="GET", path="/api/stats", body=None, image=False):
        base = self.cfg.get("frigate.url").rstrip("/")
        method = method.upper()
        if method != "GET" and path.startswith("/api/config/save"):
            with urllib.request.urlopen(base + "/api/config/raw", timeout=30) as r:
                self.backup("frigate-config.yml", r.read().decode())
        data = None if body is None else (body if isinstance(body, str) else json.dumps(body)).encode()
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "text/plain" if isinstance(body, str) else "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                raw, ctype, st = r.read(), r.headers.get("Content-Type", ""), r.status
        except urllib.error.HTTPError as e:
            raw, ctype, st = e.read(), e.headers.get("Content-Type", ""), e.code
        if method != "GET":
            self.audit("frigate_request", {"method": method, "path": path, "body": str(body)[:500]}, st)
        if image or ctype.startswith("image/"):
            return {"_image": base64.b64encode(raw).decode(), "mime": ctype.split(";")[0] or "image/jpeg"}
        return f"HTTP {st}\n{raw.decode(errors='replace')}"

    def proxmox_get(self, path):
        from collector.checks.proxmox import Api
        return Api(self.cfg).get(path)

    def app_logs(self, app, service="", lines=100, grep=""):
        """Last lines of a TrueNAS app container log (read-only API key, log follow subscription)."""
        import re
        import time

        from collector.checks.truenas import Rpc
        lines = max(1, min(int(lines or 100), 2000))
        rpc = Rpc(self.cfg)
        try:
            found = rpc.call("app.query", [[["name", "=", app]]])
            if not found:
                raise ValueError(f"no app {app!r}")
            ctrs = found[0].get("active_workloads", {}).get("container_details", [])
            pick = [c for c in ctrs if c.get("service_name") == (service or app)] or \
                   [c for c in ctrs if c.get("state") == "running"]
            if not pick:
                return f"no running container; services: {[c.get('service_name') for c in ctrs]}"
            c = pick[0]
            ev = "app.container_log_follow:" + json.dumps({"app_name": app, "container_id": c["id"], "tail_lines": lines})
            rpc.n += 1
            rpc.w.send({"jsonrpc": "2.0", "id": rpc.n, "method": "core.subscribe", "params": [ev]})
            out, t_last, t0 = [], None, time.time()
            rpc.w.s.settimeout(2)
            while time.time() - t0 < 20:
                try:
                    m = rpc.w.recv()
                except (TimeoutError, OSError):
                    break
                if m.get("id") == rpc.n and "error" in m:
                    raise RuntimeError(str(m["error"])[:200])
                if m.get("method") == "collection_update":
                    out.append(str((m["params"].get("fields") or {}).get("data", "")).rstrip("\n"))
                    t_last = time.time()
                    if len(out) >= lines:
                        break
                elif t_last and time.time() - t_last > 2:
                    break
        finally:
            rpc.w.close()
        if grep:
            out = [x for x in out if re.search(grep, x, re.IGNORECASE)]
        return f"{app}/{c.get('service_name')} ({c.get('state')}), last {len(out)} lines:\n" + "\n".join(out)

    def kuma_monitors(self):
        from collector.kuma_io import Kuma
        k = Kuma(self.cfg)
        try:
            mons = k.monitors()
        finally:
            k.close()
        names = {m["id"]: m["name"] for m in mons.values()}
        rows = [{"id": m["id"], "name": m["name"], "type": m["type"], "active": m.get("active"),
                 "group": names.get(m.get("parent")), "target": m.get("docker_container") or m.get("url") or m.get("hostname"),
                 "alerts": bool(m.get("notificationIDList"))} for m in sorted(mons.values(), key=lambda m: m["id"])]
        return json.dumps(rows, indent=1)

    def kuma_add_monitor(self, name, copy_from, changes=None):
        """Add a monitor by copying an existing one of the same kind (all Kuma 2 fields stay valid), then re-sync the
        status page groups."""
        from collector.kuma_io import Kuma
        k = Kuma(self.cfg)
        try:
            mons = k.monitors()
            by_name = {m["name"]: m for m in mons.values()}
            if name in by_name:
                raise ValueError(f"monitor {name!r} already exists (id {by_name[name]['id']})")
            if copy_from not in by_name:
                raise ValueError(f"no monitor {copy_from!r} to copy; see kuma_monitors")
            d = k.emit("getMonitor", by_name[copy_from]["id"])["monitor"]
            changes = dict(changes or {})
            group = changes.pop("group", None)
            if group is not None:
                gids = [m["id"] for m in mons.values() if m["type"] == "group" and m["name"] == group]
                if not gids:
                    raise ValueError(f"no group {group!r}")
                d["parent"] = gids[0]
            for f in ("id", "pushToken", "tags", "maintenance", "path", "pathName", "childrenIDs", "forceInactive",
                      "screenshot", "includeSensitiveData"):
                d.pop(f, None)
            if "notificationIDList" in d and isinstance(d["notificationIDList"], list):
                d["notificationIDList"] = {str(i): True for i in d["notificationIDList"]}
            d.update(changes)
            d["name"] = name
            r = k.emit("add", d)
            if not r.get("ok"):
                raise RuntimeError(f"Kuma add failed: {r.get('msg')}")
            sp = self.cfg.get("kuma.status_page")
            synced = k.sync_status_page(sp).get("ok") if sp else None
        finally:
            k.close()
        self.audit("kuma_add_monitor", {"name": name, "copy_from": copy_from, "changes": changes}, r)
        return f"added {name!r} (id {r.get('monitorID')}); status page synced: {synced}"

    def proxmox_snapshot(self, action, vmid=None, name="", description=""):
        """Snapshots with a separate token that may only snapshot (secret proxmox_snapshot_token). Names get the
        prefix 'ops-'; delete only works on 'ops-' snapshots."""
        from collector.checks.proxmox import Api
        if action == "list" and vmid is None:
            out = []
            for g in Api(self.cfg).get("/cluster/resources?type=vm"):
                snaps = Api(self.cfg).get(f"/nodes/{g['node']}/{g['type']}/{g['vmid']}/snapshot")
                out += [f"{g['vmid']} {g.get('name')}: {x['name']} {x.get('snaptime', '')}" for x in snaps if x["name"] != "current"]
            return "\n".join(out) or "no snapshots"
        g = [x for x in Api(self.cfg).get("/cluster/resources?type=vm") if str(x["vmid"]) == str(vmid)]
        if not g:
            raise ValueError(f"no guest {vmid}")
        g = g[0]
        path = f"/nodes/{g['node']}/{g['type']}/{g['vmid']}/snapshot"
        if action == "list":
            return json.dumps([x for x in Api(self.cfg).get(path) if x["name"] != "current"], indent=1)
        tok = self.cfg.secret("proxmox_snapshot_token")
        if not tok:
            raise RuntimeError("secret proxmox_snapshot_token missing")
        import re
        import urllib.parse
        snap = name if name.startswith("ops-") else "ops-" + name
        if not re.fullmatch(r"ops-[A-Za-z0-9_-]{1,36}", snap):
            raise ValueError("name: letters, digits, - and _ only (max 36)")
        hdr = {"Authorization": "PVEAPIToken=" + tok, "Content-Type": "application/x-www-form-urlencoded"}
        base, pin = self.cfg.get("proxmox.url").rstrip("/") + "/api2/json", self.cfg.get("proxmox.pin")
        if action == "create":
            body = urllib.parse.urlencode({"snapname": snap, "description": description or "ops API"}).encode()
            r = net.pinned_request(base + path, pin, hdr, "POST", body)
        elif action == "delete":
            r = net.pinned_request(f"{base}{path}/{snap}", pin, hdr, "DELETE")
        else:
            raise ValueError("action: list, create or delete")
        self.audit("proxmox_snapshot", {"action": action, "vmid": vmid, "name": snap}, r)
        return f"{action} {snap} on {g['type']} {vmid} ({g.get('name')}): task {(r or {}).get('data')}"

    def pbs_get(self, path):
        hdr = {"Authorization": "PBSAPIToken=" + (self.cfg.secret("pbs_token") or "")}
        return net.pinned_request(f"{self.cfg.get('pbs.url').rstrip('/')}/api2/json{path}", self.cfg.get("pbs.pin"), hdr)

    def truenas_call(self, method, params=None):
        from collector.checks.truenas import Rpc
        rpc = Rpc(self.cfg)
        try:
            return rpc.call(method, params or [])
        finally:
            rpc.w.close()

    def unifi_get(self, path):
        from collector.checks.unifi import Client
        return Client(self.cfg).get(path)

    def opnsense_request(self, path, body=None):
        auth = base64.b64encode(f"{self.cfg.secret('opnsense_key')}:{self.cfg.secret('opnsense_secret')}".encode()).decode()
        return net.pinned_request(self.cfg.get("opnsense.url").rstrip("/") + path, self.cfg.get("opnsense.pin"),
                                  {"Authorization": "Basic " + auth}, method="POST" if body is not None else "GET", body=body)

    def cloudflare_get(self, path):
        req = urllib.request.Request("https://api.cloudflare.com/client/v4" + path,
                                     headers={"Authorization": "Bearer " + (self.cfg.secret("cloudflare_api_token") or "")})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            return f"HTTP {e.code}\n{e.read().decode(errors='replace')}"

    def ssh_run(self, host, command, timeout=120):
        if host not in (self.cfg.get("ops_api.ssh_hosts", []) or []):
            raise ValueError(f"host {host} not in ops_api.ssh_hosts")
        key = self.cfg.secret("ops_ssh_key")
        if not key:
            raise RuntimeError("secret ops_ssh_key missing")
        fd, kf = tempfile.mkstemp(prefix="opskey-")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(key.strip() + "\n")
            r = subprocess.run(["ssh", "-i", kf, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                                "-o", f"UserKnownHostsFile={self.state / 'known_hosts'}", "-o", "StrictHostKeyChecking=accept-new",
                                f"root@{host}", command], capture_output=True, text=True, timeout=timeout, check=False)
        finally:
            Path(kf).unlink(missing_ok=True)
        self.audit("ssh_run", {"host": host, "command": command}, r.returncode)
        return f"exit {r.returncode}\n--- stdout\n{r.stdout}\n--- stderr\n{r.stderr}"

    def write_doc(self, path, text, message):
        """Commit one file to the reports repo: only knowledge/** and the review guide CLAUDE.md."""
        from collector import gitrepo
        if ".." in Path(path).parts or not (path.startswith("knowledge/") or path == "CLAUDE.md"):
            raise ValueError("write_doc may only write knowledge/** or CLAUDE.md")
        repo = gitrepo.Repo(self.cfg)
        try:
            with self.lock:
                repo.sync()
                sha = repo.commit_files({path: text}, message)
        finally:
            repo.close()
        self.audit("write_doc", {"path": path, "message": message}, sha)
        return f"committed {sha or '(no change)'}"

    def write_review(self, date, text):
        """Commit review/<date>.md only (for an unattended daily reviewer; no other path is possible)."""
        import datetime as dt

        from collector import gitrepo
        d = dt.date.fromisoformat(date)
        if abs((dt.date.today() - d).days) > 1:
            raise ValueError("date must be today or yesterday (YYYY-MM-DD)")
        if not text.strip() or len(text) > 200_000:
            raise ValueError("text must be non-empty markdown under 200 kB")
        path = f"review/{d.isoformat()}.md"
        repo = gitrepo.Repo(self.cfg)
        try:
            with self.lock:
                repo.sync()
                sha = repo.commit_files({path: text}, f"Review {d.isoformat()}")
        finally:
            repo.close()
        self.audit("write_review", {"path": path}, sha)
        return f"committed {path} {sha or '(no change)'}"

    def _fresh_docs(self):
        """Pull the docs checkout at most every 5 minutes so guides edited elsewhere show up."""
        import time
        if time.time() - self.synced < 300 or not self.cfg.get("git.repo_url"):
            return
        from collector import gitrepo
        repo = gitrepo.Repo(self.cfg)
        try:
            with self.lock:
                repo.sync()
            self.synced = time.time()
        except Exception as e:  # noqa: BLE001
            print(f"ops-api: docs pull failed: {e}", flush=True)
        finally:
            repo.close()

    def read_doc(self, path=""):
        self._fresh_docs()
        root = Path(self.cfg.get("ops_api.docs_dir", "/reports")).resolve()
        p = (root / path).resolve()
        if root not in p.parents and p != root:
            raise ValueError("path outside docs_dir")
        if ".git" in p.parts:
            raise ValueError("no .git access")
        if p.is_dir():
            return "\n".join(sorted(f"{x.name}/" if x.is_dir() else x.name for x in p.iterdir() if x.name != ".git"))
        return p.read_text(errors="replace")


S = {"type": "string"}
O = {"type": "object"}
TOOLS = [
    ("run_check", ("Run collector checks live and return the markdown report (read-only). names: any of proxmox, pbs, "
                  "truenas, opnsense, unifi, frigate, homeassistant, kuma, generic; omit for all."),
     {"names": {"type": "array", "items": S}}, []),
    ("read_doc", ("Read a file or list a folder of the reports repo: CLAUDE.md (review guide + baselines), knowledge/ "
                 "(OPS-GUIDE.md, reference docs, skills), nightly/, data/, snapshot/ (live config copies), review/."),
     {"path": S}, []),
    ("ha_get", ("Home Assistant REST GET (read-only): /api/states, /api/states/<id>, /api/history/period/<iso>?end_time=<iso>&"
                "filter_entity_id=<id>&minimal_response&no_attributes, /api/logbook/<iso>?end_time=<iso>&entity=<id>, "
                "/api/config/automation/config/<id>, /api/services."), {"path": S}, ["path"]),
    ("frigate_get", ("Frigate API GET (read-only): /api/stats, /api/config, /api/config/raw, /api/review?after=&before=, "
                     "/api/<cam>/recordings?after=&before=, /api/<cam>/latest.jpg?height=720&motion=1 (image)."),
     {"path": S, "image": {"type": "boolean"}}, ["path"]),
    ("ha_request", ("Home Assistant REST API, any method (use ha_get for reads). GET = read (/api/states, /api/states/<id>, /api/history/period/<iso>?end_time=..&"
                   "filter_entity_id=.., /api/logbook/<iso>?end_time=..&entity=.., /api/config/automation/config/<id>). "
                   "POST/DELETE = WRITE (save automation, call service /api/services/<domain>/<svc>); automation saves "
                   "back up the old config first."),
     {"method": S, "path": S, "body": O}, ["path"]),
    ("ha_ws_get", ("Home Assistant websocket, read-only commands only (one message without id): trace/list "
                   "{\"type\":\"trace/list\",\"domain\":\"automation\",\"item_id\":\"<automation id>\"}, trace/get (+run_id), "
                   "repairs/list_issues, lovelace/config, lovelace/dashboards/list, config_entries/get, validate_config, "
                   "search/related, entity/device/area registry list, input_*/list, logbook/get_events, "
                   "history/history_during_period, recorder/statistics_during_period."), {"message": O}, ["message"]),
    ("ha_ws", ("Home Assistant websocket command (one message without id), e.g. {\"type\":\"trace/list\",\"domain\":\"automation\"}, "
              "{\"type\":\"repairs/list_issues\"}, {\"type\":\"lovelace/config\",\"url_path\":\"my-dashboard\"}. "
              "Commands that change things are writes."), {"message": O}, ["message"]),
    ("frigate_request", ("Frigate API (no auth), any method (use frigate_get for reads). GET /api/stats, /api/config, /api/config/raw, /api/review?after=&before=, "
                        "/api/<cam>/recordings?after=&before=, /api/<cam>/latest.jpg?height=720&motion=1 (returned as an "
                        "image). POST /api/config/save?save_option=restart with body = full YAML string = WRITE (old "
                        "config backed up first)."), {"method": S, "path": S, "body": {}, "image": {"type": "boolean"}}, ["path"]),
    ("write_doc", ("Commit a file to the reports repo (knowledge/** or CLAUDE.md only), e.g. append to knowledge/CHANGELOG.md "
                  "after a change, or update a baseline in CLAUDE.md. Send the full new file text."),
     {"path": S, "text": S, "message": S}, ["path", "text", "message"]),
    ("write_review", ("Commit the daily review as review/<date>.md in the reports repo (only that path; date = today or "
                      "yesterday, YYYY-MM-DD). Send the full markdown."), {"date": S, "text": S}, ["date", "text"]),
    ("file_read", ("Read a file or list a folder in a configured file root (config ops_api.files), e.g. root "
                   "'homepage' path 'services.yaml'."), {"root": S, "path": S}, ["root"]),
    ("file_write", ("Write a whole text file in a configured file root (previous version backed up first). Send the "
                    "full new file text; read it first."), {"root": S, "path": S, "text": S}, ["root", "path", "text"]),
    ("app_logs", ("Last lines of a TrueNAS app's container log (read-only), e.g. app 'mealie', optional service "
                  "('postgres'), lines (default 100, max 2000), grep (regex filter)."),
     {"app": S, "service": S, "lines": {"type": "integer"}, "grep": S}, ["app"]),
    ("kuma_monitors", "List Uptime Kuma monitors: id, name, type, group, target, active, alerts.", {}, []),
    ("kuma_add_monitor", ("Add an Uptime Kuma monitor by copying an existing one of the same kind (copy_from = its name), "
                          "with changes, e.g. {\"docker_container\": \"ix-mealie-mealie-1\", \"group\": \"TrueNAS apps\"} or "
                          "{\"url\": \"http://...\"}; keeps the copied alerting. Re-syncs the status page."),
     {"name": S, "copy_from": S, "changes": O}, ["name", "copy_from"]),
    ("proxmox_snapshot", ("Proxmox guest snapshots: action list (vmid optional), create (vmid, name, description; name "
                          "gets prefix 'ops-', no RAM state) before a risky change, delete (only 'ops-' snapshots) "
                          "once the change is verified."),
     {"action": S, "vmid": {"type": "integer"}, "name": S, "description": S}, ["action"]),
    ("proxmox_get", "Proxmox VE API GET (read-only token), path after /api2/json, e.g. /nodes/pve/qemu, /cluster/resources.",
     {"path": S}, ["path"]),
    ("pbs_get", "Proxmox Backup Server API GET (read-only), path after /api2/json, e.g. /admin/datastore.", {"path": S}, ["path"]),
    ("truenas_call", "TrueNAS JSON-RPC call (read-only admin), e.g. pool.query, alert.list, disk.temperatures, app.query.",
     {"method": S, "params": {"type": "array"}}, ["method"]),
    ("unifi_get", ("UniFi Network API GET (view-only), {site} is filled in: /api/s/{site}/stat/sta, /api/s/{site}/stat/device, "
                  "/api/s/{site}/rest/wlanconf."), {"path": S}, ["path"]),
    ("opnsense_request", ("OPNsense API (limited read-only user). GET by default; body => POST for search endpoints, e.g. "
                         "/api/dnsmasq/leases/search, /api/routes/gateway/status, /api/diagnostics/log/core/gateways."),
     {"path": S, "body": O}, ["path"]),
    ("cloudflare_get", ("Cloudflare API GET (read-only token), path after /client/v4, e.g. /zones, /zones/<id>/dns_records, "
                       "/accounts/<id>/cfd_tunnel, /zones/<id>/rulesets."), {"path": S}, ["path"]),
    ("ssh_run", ("Run a shell command as root on an allowed host (Frigate LXC, cameras) over SSH. CAN CHANGE ANYTHING on "
                "that host: follow knowledge/OPS-GUIDE.md (back up first, ask the user before reboots/flashing/network/"
                "password changes). Cameras: BusyBox, use jct for JSON."), {"host": S, "command": S}, ["host", "command"]),
]

INSTRUCTIONS = ("Homelab ops API (homelab-collector). Before any work, read_doc('{guide}') for the rules and the map of the "
                "homelab, and read_doc('CLAUDE.md') for baselines. Reads are safe. ha_request/frigate_request with a "
                "non-GET method, state-changing ha_ws commands and ssh_run are WRITES: say what you will change, back it "
                "up, ask the user where the guide says to, verify after.")


def handle_rpc(ops, msg):
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None  # notification
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}}, "serverInfo": {"name": "homelab-ops", "version": __version__},
            "instructions": INSTRUCTIONS.format(guide=ops.cfg.get("ops_api.guide", "knowledge/OPS-GUIDE.md"))}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": n, "description": d, "inputSchema": {"type": "object", "properties": p, "required": r}}
            for n, d, p, r in TOOLS]}}
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in {t[0] for t in TOOLS}:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool {name}"}}
        try:
            out = getattr(ops, name)(**args)
            if isinstance(out, dict) and "_image" in out:
                content = [{"type": "image", "data": out["_image"], "mimeType": out["mime"]}]
            else:
                content = [{"type": "text", "text": _trim(out)}]
            return {"jsonrpc": "2.0", "id": mid, "result": {"content": content, "isError": False}}
        except Exception as e:  # noqa: BLE001
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=2)[-600:]}"}],
                "isError": True}}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def make_handler(ops, token):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, obj=None):
            body = json.dumps(obj).encode() if obj is not None else b""
            self.send_response(code)
            if obj is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authed(self):
            got = self.headers.get("Authorization", "")
            return bool(token) and hmac.compare_digest(got.encode(), f"Bearer {token}".encode())

        def do_GET(self):
            if self.path == "/health":
                return self._send(200, {"ok": True, "version": __version__})
            self._send(405, {"error": "use POST /mcp"})

        def do_DELETE(self):
            self._send(405)

        def do_POST(self):
            if self.path.split("?")[0] != "/mcp":
                return self._send(404, {"error": "not found"})
            if not self._authed():
                return self._send(401, {"error": "unauthorized"})
            try:
                msg = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            except ValueError:
                return self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            if isinstance(msg, list):
                out = [r for r in (handle_rpc(ops, m) for m in msg) if r is not None]
                return self._send(200, out) if out else self._send(202)
            r = handle_rpc(ops, msg)
            return self._send(202) if r is None else self._send(200, r)

        def log_message(self, fmt, *a):  # one line per request, no headers (token stays out of logs)
            print(f"ops-api {self.address_string()} {fmt % a}", flush=True)
    return H


def serve(cfg):
    token = cfg.secret("mcp_token")
    if not token:
        print("ops-api: secret mcp_token missing; not starting", flush=True)
        return 3
    port = int(cfg.get("ops_api.port", 8765))
    srv = ThreadingHTTPServer(("0.0.0.0", port), make_handler(Ops(cfg), token))
    print(f"ops-api: listening on :{port}", flush=True)
    srv.serve_forever()
    return 0
