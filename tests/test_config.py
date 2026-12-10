from pathlib import Path

from collector.config import Config
from collector.report import Report, norm


def test_config_and_secret(tmp_path):
    (tmp_path / "c.yaml").write_text("kuma:\n  url: http://x\n")
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "pushover_user_key").write_text("  abc \n")
    cfg = Config(tmp_path / "c.yaml", tmp_path / "s")
    assert cfg.get("kuma.url") == "http://x"
    assert cfg.get("missing.key", 5) == 5
    assert cfg.secret("pushover_user_key") == "abc"
    assert cfg.secret("nope") is None


def test_section_turns_errors_into_watch():
    rep = Report()
    rep.section("Infra", "Thing", lambda: 1 / 0)
    assert rep.lines[0][0] == "WATCH" and "ZeroDivisionError" in rep.lines[0][3]


def test_norm_ignores_numbers():
    assert norm("patio retries 41 %") == norm("patio retries 43.5 %")


def test_example_config_has_no_private_ranges():
    text = Path("config.example.yaml").read_text()
    for bad in ("10.", "192.168.", "172.16."):
        assert bad not in text
