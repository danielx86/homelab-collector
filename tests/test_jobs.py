import json

from collector import jobs, snapshot
from collector.config import Config
from collector.report import Report


def cfg_in(tmp_path, extra=""):
    (tmp_path / "c.yaml").write_text(f"state:\n  dir: {tmp_path / 'state'}\n{extra}")
    (tmp_path / "s").mkdir(exist_ok=True)
    return Config(tmp_path / "c.yaml", tmp_path / "s")


def fake_run(lines):
    def run_all(cfg, prev_state=None):
        rep = Report(prev_state)
        for x in lines:
            rep.add(*x)
        return rep
    return run_all


def test_nightly_new_watch_tracking(tmp_path, monkeypatch, capsys):
    cfg = cfg_in(tmp_path)
    sent = []
    monkeypatch.setattr(jobs.pushover, "send", lambda *a, **k: sent.append(a[1]))
    monkeypatch.setattr(jobs, "run_all", fake_run([("WATCH", "Infra", "X", "retries 41 %")]))
    assert jobs.nightly(cfg) == 0 and len(sent) == 1           # first time: new
    monkeypatch.setattr(jobs, "run_all", fake_run([("WATCH", "Infra", "X", "retries 44 %")]))
    assert jobs.nightly(cfg) == 0 and len(sent) == 1           # same line, other number: not new
    monkeypatch.setattr(jobs, "run_all", fake_run([("ACT", "Infra", "Y", "down")]))
    assert jobs.nightly(cfg) == 1 and len(sent) == 2           # ACT always pushes
    state = json.loads((tmp_path / "state" / "nightly.json").read_text())
    assert state["watch"] == []


def test_nightly_seed_sends_nothing(tmp_path, monkeypatch):
    cfg = cfg_in(tmp_path)
    sent = []
    monkeypatch.setattr(jobs.pushover, "send", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(jobs, "run_all", fake_run([("WATCH", "Infra", "X", "a")]))
    jobs.nightly(cfg, seed=True)
    assert not sent


def test_snapshot_secret_filter_and_drop():
    allow = {".rtsp.password": "default"}
    assert not snapshot.has_secret({"rtsp": {"password": "default"}}, allow)
    assert snapshot.has_secret({"rtsp": {"password": "hunter2"}}, allow)
    assert snapshot.has_secret({"wifi": {"psk": "x"}}, allow)
    d = {"image": {"running_mode": "night", "hflip": True}}
    snapshot._drop(d, "image.running_mode")
    assert d == {"image": {"hflip": True}}


def test_crontab_from_config(capsys):
    from collector.cli import crontab
    class C:
        def get(self, k):
            return {"nightly": "0 8 * * *"} if k == "schedule.times" else None
    crontab(C())
    out = capsys.readouterr().out
    assert "0 8 * * *  python -m collector nightly --scheduled" in out and "30 3 * * *  python -m collector snapshot" in out
