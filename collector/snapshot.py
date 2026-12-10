"""Snapshot job: copy live config into the private git repo; commit only when something changed. Read-only on every
system, with one documented exception: HA helper settings are read by opening an options flow and immediately
aborting it (HA has no read API for them; nothing is changed). Config:

snapshot:
  commit_message: "Nightly snapshot: live config changed"
  kuma_key: snapshot
  report_url: https://github.com/owner/repo/commit/{sha}       # optional, Pushover link
  ssh:                       # files read over SSH (key: secret ssh_key; user root unless `user:` given)
    - {host: 192.0.2.24, path: /config/config.yml, out: nvr/config.yml, require: "SECRET_PLACEHOLDER"}
    - {host: 192.0.2.10, path: /etc/app.json, out: cams/front.json, json: true, drop: [image.running_mode],
       allow_secrets: {".rtsp.password": "default"}}
  homeassistant:
    automations_dir: ha/automations
    automation_overrides: {"<automation id>": other/path.json}
    scenes_dir: ha/scenes
    helpers_file: ha/helpers.json
    integrations_file: ha/integrations.json
    dashboards_dir: ha/dashboards
    dashboard_overrides: {"<url_path>": other/path.json}
  unifi: {aps_file: unifi/aps.json, wlans_file: unifi/wlans.json}
"""
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from collector import gitrepo
from collector.notify import kuma, pushover

HELPER_DOMAINS = {"template", "statistics", "history_stats", "threshold", "derivative", "utility_meter", "integration",
                  "min_max", "group", "trend", "filter", "switch_as_x", "tod", "random", "generic_thermostat",
                  "generic_hygrostat", "mold_indicator", "combine"}
INPUT_LISTS = ["input_boolean", "input_number", "input_select", "input_text", "input_datetime", "input_button",
               "counter", "timer", "schedule"]
SECRETISH = re.compile(r"pass|psk|key|secret|preshared|x_", re.IGNORECASE)


def jdump(o, sort=False):
    return json.dumps(o, indent=1, ensure_ascii=False, sort_keys=sort) + "\n"


def has_secret(o, allow=None, path=""):
    if isinstance(o, dict):
        return any(has_secret(v, allow, f"{path}.{k}") for k, v in o.items())
    if path.rsplit(".", 1)[-1] in ("password", "token", "psk", "pass") and o not in ("", None):
        return (allow or {}).get(path) != o
    return False


def _drop(data, dotted):
    *parents, last = dotted.split(".")
    for p in parents:
        data = data.get(p, {}) if isinstance(data, dict) else {}
    if isinstance(data, dict):
        data.pop(last, None)


class Ssh:
    def __init__(self, cfg):
        key = cfg.secret("ssh_key")
        state = Path(cfg.get("state.dir", "/state"))
        state.mkdir(parents=True, exist_ok=True)
        fd, self.keyfile = tempfile.mkstemp(prefix="sshkey-")
        with os.fdopen(fd, "w") as f:
            f.write((key or "").strip() + "\n")
        self.opts = ["-i", self.keyfile, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                     "-o", f"UserKnownHostsFile={state / 'known_hosts'}", "-o", "StrictHostKeyChecking=accept-new"]

    def cat(self, user, host, path):
        r = subprocess.run(["ssh", *self.opts, f"{user}@{host}", f"cat {path}"], capture_output=True, text=True, timeout=60,
                           check=False)
        if r.returncode != 0 or not r.stdout.strip():
            raise RuntimeError(f"ssh {host} cat {path}: rc={r.returncode} {r.stderr.strip()[:120]}")
        return r.stdout

    def close(self):
        Path(self.keyfile).unlink(missing_ok=True)


def collect_ssh(cfg, outputs, errors):
    items = cfg.get("snapshot.ssh", []) or []
    if not items:
        return
    ssh = Ssh(cfg)
    try:
        for it in items:
            try:
                txt = ssh.cat(it.get("user", "root"), it["host"], it["path"])
                if it.get("require") and it["require"] not in txt:
                    raise RuntimeError(f"{it['out']}: expected placeholder missing; not saved")
                if it.get("json"):
                    data = json.loads(txt)
                    if has_secret(data, it.get("allow_secrets")):
                        raise RuntimeError(f"{it['out']}: has a password/token set; not saved")
                    for d in it.get("drop", []):
                        _drop(data, d)
                    txt = jdump(data)
                outputs[it["out"]] = txt
            except Exception as e:  # noqa: BLE001
                errors.append(str(e)[:200])
    finally:
        ssh.close()


def _existing_by_id(repo_dir, folder):
    m = {}
    for f in (repo_dir / folder).glob("*.json"):
        if ".bak" in f.name:  # hand-made backups share the live id; never overwrite them
            continue
        try:
            m[str(json.loads(f.read_text()).get("id"))] = str(f.relative_to(repo_dir))
        except (OSError, ValueError, AttributeError):
            continue  # not a snapshot file (no id): leave it alone
    return m


def collect_ha(cfg, outputs, repo_dir):
    from collector import net
    from collector.checks.homeassistant import Api
    h = cfg.get("snapshot.homeassistant") or {}
    if not h:
        return
    api = Api(cfg)
    states = api.get("/api/states")

    def conf(kind, ident):
        try:
            return api.get(f"/api/config/{kind}/config/{ident}")
        except Exception:  # noqa: BLE001  (404 = YAML-defined, not UI)
            return None

    if h.get("automations_dir"):
        by_id = {**_existing_by_id(repo_dir, h["automations_dir"]), **(h.get("automation_overrides") or {})}
        for s in states:
            eid, aid = s["entity_id"], s["attributes"].get("id")
            if eid.startswith("automation.") and aid and (c := conf("automation", aid)) is not None:
                outputs[by_id.get(str(aid)) or f"{h['automations_dir']}/{eid.split('.', 1)[1]}.json"] = jdump(c)
    if h.get("scenes_dir"):
        by_id = _existing_by_id(repo_dir, h["scenes_dir"])
        for s in states:
            eid, sid = s["entity_id"], s["attributes"].get("id")
            if eid.startswith("scene.") and sid and (c := conf("scene", sid)) is not None:
                outputs[by_id.get(str(sid)) or f"{h['scenes_dir']}/{eid.split('.', 1)[1]}.json"] = jdump(c)
    if h.get("integrations_file") or h.get("helpers_file"):
        entries = api.ws({"type": "config_entries/get"}) or []
        if h.get("integrations_file"):
            outputs[h["integrations_file"]] = jdump(sorted([e["domain"], e["title"], e["state"]] for e in entries))
        if h.get("helpers_file"):
            helpers = {}
            for e in entries:
                if e["domain"] not in HELPER_DOMAINS:
                    continue
                url = f"{api.base}/api/config/config_entries/options/flow"
                req = net.urllib.request.Request(url, json.dumps({"handler": e["entry_id"]}).encode(),
                                                 {**api.hdr, "Content-Type": "application/json"}, method="POST")
                f = json.load(net.urllib.request.urlopen(req, timeout=60))
                vals = {}
                for s in f.get("data_schema") or []:
                    for x in (s.get("schema", []) if s.get("type") == "expandable" else [s]):
                        vals[x["name"]] = x.get("description", {}).get("suggested_value")
                if f.get("flow_id"):  # abort the flow: nothing is changed
                    net.urllib.request.urlopen(net.urllib.request.Request(f"{url}/{f['flow_id']}", headers=api.hdr,
                                                                          method="DELETE"), timeout=60)
                helpers[f"{e['domain']}: {e['title']}"] = {k: v for k, v in vals.items() if v not in (None, "", [])}
            for dom in INPUT_LISTS:
                for item in api.ws({"type": f"{dom}/list"}) or []:
                    helpers[f"{dom}: {item.get('name', item.get('id'))}"] = item
            outputs[h["helpers_file"]] = jdump(dict(sorted(helpers.items())))
    if h.get("dashboards_dir"):
        for d in api.ws({"type": "lovelace/dashboards/list"}) or []:
            if d.get("mode") == "storage":
                url = d["url_path"]
                c = api.ws({"type": "lovelace/config", "url_path": url})
                if c is not None:
                    outputs[(h.get("dashboard_overrides") or {}).get(url, f"{h['dashboards_dir']}/{url}.json")] = jdump(c)


def collect_unifi(cfg, outputs):
    u = cfg.get("snapshot.unifi") or {}
    if not u:
        return
    from collector.checks.unifi import Client
    c = Client(cfg)
    keep = ("name", "model", "mac", "ip", "displayable_version", "radio_table", "led_override", "outdoor_mode_override",
            "config_network", "country_code", "afc_enabled", "atf_enabled")
    aps = [{k: d.get(k) for k in keep} for d in c.get("/api/s/{site}/stat/device") or []]
    wlans = [{k: v for k, v in w.items() if not SECRETISH.search(k)} for w in c.get("/api/s/{site}/rest/wlanconf") or []]
    if SECRETISH.search(json.dumps([list(w) for w in wlans])):
        raise RuntimeError("wlanconf still has a secret-like key; not saved")
    outputs[u["aps_file"]] = jdump(sorted(aps, key=lambda d: d["name"] or ""), True)
    outputs[u["wlans_file"]] = jdump(sorted(wlans, key=lambda w: w["name"]), True)


def snapshot(cfg, dry=False):
    outputs, errors = {}, []
    repo = gitrepo.Repo(cfg)
    try:
        repo.sync()
        for name, fn in (("ssh", lambda: collect_ssh(cfg, outputs, errors)), ("homeassistant", lambda: collect_ha(cfg, outputs, repo.dir)),
                         ("unifi", lambda: collect_unifi(cfg, outputs))):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                errors.append(f"{name}: {type(e).__name__}: {str(e)[:150]}")
        changed = {p: t for p, t in sorted(outputs.items())
                   if not (repo.dir / p).exists() or (repo.dir / p).read_text() != t}
        print(f"collected {len(outputs)} files; changed {len(changed)}; errors {len(errors)}")
        for p in changed:
            print("  changed", p)
        for e in errors:
            print("  ERROR", e)
        sha = ""
        if changed and not dry:
            msg = cfg.get("snapshot.commit_message", "Nightly snapshot: live config changed")
            sha = repo.commit_files(changed, msg + "\n\n" + "\n".join(changed))
    finally:
        repo.close()
    if dry:
        return 1 if errors else 0
    if changed or errors:
        parts = []
        if changed:
            parts.append(f"Live config differs from git, committed {sha}:\n" + "\n".join("• " + p for p in changed))
        if errors:
            parts.append("Errors:\n" + "\n".join("• " + e for e in errors))
        url = cfg.get("snapshot.report_url")
        pushover.send(cfg, "Ops snapshot", "\n".join(parts), priority=-1,
                      url=url.format(sha=sha) if url and sha else None, url_title="Commit")
    kuma.push(cfg, cfg.get("snapshot.kuma_key", "snapshot"), not errors, f"changed {len(changed)}, errors {len(errors)}")
    return 1 if errors else 0
