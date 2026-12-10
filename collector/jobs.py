"""Jobs: nightly (quiet, per-area Kuma, Pushover only for new problems) and digest (weekly summary, always pushed).

Config:
nightly:
  report_path: reports/nightly/{date}.md     # in the git repo
  areas: {Infra: nightly_infra, Weather chain: nightly_weather_chain, ...}   # area -> Kuma push key
  report_url: https://github.com/owner/repo/blob/main/{path}                 # link in Pushover (optional)
digest:
  report_path: reports/digest-{date}.md
  kuma_key: digest
"""
import datetime as dt
import html
import json
import sys
from pathlib import Path

from collector import gitrepo
from collector.notify import healthchecks, kuma, pushover
from collector.report import norm

AREAS = ["Infra", "Weather chain", "Alert chain", "Recording", "Camera Wi-Fi", "Apps"]


def _state_file(cfg):
    return Path(cfg.get("state.dir", "/state")) / "nightly.json"


def run_all(cfg, prev_state=None):
    from collector.cli import CHECKS, run_checks
    return run_checks(cfg, list(CHECKS), prev_state)


def _commit(cfg, files, msg, rep):
    if not cfg.get("git.repo_url"):
        return ""
    repo = gitrepo.Repo(cfg)
    try:
        repo.sync()
        return repo.commit_files(files, msg)
    except Exception as e:  # noqa: BLE001
        rep.add("WATCH", "Infra", "collector", f"report not committed: {e}")
        print(f"WATCH collector: report not committed: {e}", file=sys.stderr)
        return ""
    finally:
        repo.close()


def _drift(cfg, rep):
    """Snapshot commits in the last 7 days = live config changed outside the repo."""
    if not cfg.get("git.repo_url") or not (Path(cfg.get("git.dir", "/reports")) / ".git").exists():
        return
    repo = gitrepo.Repo(cfg)
    try:
        out = repo.log_grep("^Nightly snapshot: live config changed")
    finally:
        repo.close()
    rep.add("WATCH" if out else "OK", "Infra", "Config drift",
            f"{len(out)} snapshot commits this week (live config changed outside the repo): " + "; ".join(out[:3])
            if out else "no live config changes outside the repo this week")


def _po_lines(lines):
    return "\n".join(f"{'<font color=\"#d00000\">❗</font>' if lv == 'ACT' else '•'} <b>{html.escape(src, False)}</b>: "
                     f"{html.escape(t, False)}" for lv, _a, src, t in lines)


def nightly(cfg, seed=False):
    sf = _state_file(cfg)
    prev = json.loads(sf.read_text()) if sf.exists() else {}
    rep = run_all(cfg, prev)
    _drift(cfg, rep)
    seen = set(prev.get("watch", []))

    def new(lines):
        return [x for x in lines if norm(f"{x[2]}: {x[3]}") not in seen]
    today = dt.date.today().isoformat()
    text = rep.markdown(f"Nightly check {today}").replace(
        "to watch.", f"to watch ({len(new(rep.by_level('WATCH')))} new since last run).", 1)
    print(text)
    rel = cfg.get("nightly.report_path", "reports/nightly/{date}.md").format(date=today)
    files = {rel: text}
    if cfg.get("nightly.data_path"):
        files[cfg.get("nightly.data_path").format(date=today)] = json.dumps(
            {"date": today, "lines": [list(x) for x in rep.sorted()], **rep.data}, indent=1, default=str) + "\n"
    _commit(cfg, files, f"Nightly check {today}", rep)
    act, watch = rep.by_level("ACT"), rep.by_level("WATCH")  # after the commit: a commit failure counts too
    new_watch = new(watch)
    rep.state["watch"] = sorted({norm(f"{x[2]}: {x[3]}") for x in watch})
    for area, key in (cfg.get("nightly.areas", {}) or {}).items():
        mine = [x for x in rep.sorted() if x[1] == area]
        bad = [x for x in mine if x[0] != "OK"]
        msg = f"{bad[0][0]} {bad[0][2]}: {bad[0][3]}" if bad else "OK"
        if len(bad) > 1:
            msg += f" (+{len(bad) - 1} more)"
        kuma.push(cfg, key, not any(x[0] == "ACT" for x in mine), msg)
    if (act or new_watch) and not seed:
        url = cfg.get("nightly.report_url")
        pushover.send(cfg, f"Ops nightly: {len(act)} act, {len(new_watch)} new watch", _po_lines(act + new_watch),
                      html=True, priority=1 if act else 0, url=url.format(path=rel) if url else None,
                      url_title="Full nightly report")
    healthchecks.ping(cfg, True, f"{len(act)} act, {len(watch)} watch")
    sf.parent.mkdir(parents=True, exist_ok=True)
    sf.write_text(json.dumps(rep.state, indent=1) + "\n")
    return 1 if act else 0


def digest(cfg):
    rep = run_all(cfg)
    _drift(cfg, rep)
    act, watch = rep.by_level("ACT"), rep.by_level("WATCH")
    today = dt.date.today().isoformat()
    text = rep.markdown(f"Ops digest {today}")
    print(text)
    rel = cfg.get("digest.report_path", "reports/digest-{date}.md").format(date=today)
    _commit(cfg, {rel: text}, f"Ops digest {today}", rep)
    kuma.push(cfg, cfg.get("digest.kuma_key", "digest"), True, f"{len(act)} act, {len(watch)} watch")
    url = cfg.get("nightly.report_url")
    title = "Ops weekly: all OK" if not act and not watch else f"Ops weekly: {len(act)} act, {len(watch)} watch"
    pushover.send(cfg, title, _po_lines(act + watch) or "Everything checked is OK.", html=True,
                  priority=1 if act else 0, url=url.format(path=rel) if url else None, url_title="Full report")
    return 1 if act else 0
