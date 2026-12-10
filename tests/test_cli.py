import os

from collector import cli


def test_selftest_runs(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("COLLECTOR_CONFIG", "config.example.yaml")
    monkeypatch.setenv("COLLECTOR_SECRETS", str(tmp_path))
    assert cli.main(["selftest"]) == 0
    out = capsys.readouterr().out
    assert "secret pushover_app_token: missing" in out


def test_unknown_job():
    assert cli.main(["nope"]) == 2
    assert os.path.exists("docker/crontab")


def test_missing_config_is_a_clear_error(monkeypatch, capsys):
    monkeypatch.setenv("COLLECTOR_CONFIG", "/nonexistent/config.yaml")
    assert cli.main(["selftest"]) == 3
    assert "config not found" in capsys.readouterr().err
