import datetime as dt

from collector.checks import homeassistant as ha
from collector.checks import truenas
from collector.report import Report

NOW = 1_000_000_000


def iso(t):
    return dt.datetime.fromtimestamp(t, dt.UTC).isoformat()


def test_core_repairs_expected_states_and_disabled():
    states = {"automation.a": {"state": "on"}, "automation.b": {"state": "off"}, "automation.c": {"state": "off"},
              "binary_sensor.door": {"state": "unavailable"}}
    rep = Report()
    ha.evaluate_core(states, [{"issue_id": "x"}], rep, {"binary_sensor.door": ["on", "off"]}, {"automation.c"})
    out = [x[3] for x in rep.lines]
    assert "1 repairs: x" in out and "binary_sensor.door = unavailable" in out and "automations not on: automation.b" in out


def test_weather_chain_breaks_are_act():
    states = {"automation.w": {"state": "off"}, "binary_sensor.api": {"state": "on"},
              "sensor.upd": {"state": "x", "last_updated": iso(NOW - 2 * 3600)}, "media_player.s": {"state": "unavailable"}}
    wc = {"automation": "automation.w", "api_status": "binary_sensor.api", "feed_updated": "sensor.upd",
          "must_be_available": ["media_player.s"], "notify_services": ["mobile_app_phone"]}
    rep = Report()
    ha.evaluate_weather(states, {}, rep, wc, now=NOW)
    acts = [x[3] for x in rep.lines if x[0] == "ACT"]
    assert len(acts) == 4 and "feed last updated 120 min ago" in acts


def test_weather_chain_ok():
    states = {"automation.w": {"state": "on"}, "sensor.upd": {"state": "x", "last_updated": iso(NOW - 300)}}
    rep = Report()
    ha.evaluate_weather(states, {"mobile_app_phone": {}}, rep,
                        {"automation": "automation.w", "feed_updated": "sensor.upd", "notify_services": ["mobile_app_phone"]},
                        now=NOW)
    assert rep.lines[0][0] == "OK"


def test_alert_chain_gates_and_unexplained():
    ac = {"cameras": ["front"], "garage_quiet_min": 10, "cooldown_s": 60}
    rv = lambda i, t, cam="front", sev="alert": {"id": i, "start_time": t, "end_time": t + 10, "camera": cam,
                                                "severity": sev, "data": {"objects": ["person"]}}
    reviews = [rv("pushed", NOW), rv("cool", NOW + 30), rv("garage", NOW + 1000), rv("mystery", NOW + 5000),
               rv("other-cam", NOW + 6000, cam="back"), rv("det", NOW + 7000, sev="detection")]
    rows, det = ha.analyze_alerts(reviews, [NOW + 2], [], [(NOW + 900, "on")], ac)
    why = {r["id"]: r["why"] for r in rows}
    assert why == {"pushed": [], "cool": ["cooldown"], "garage": ["garage changed just before"], "mystery": []}
    rep = Report()
    ha.evaluate_alerts(rows, det, rep)
    assert sum(1 for x in rep.lines if x[0] == "WATCH" and "mystery" in x[3]) == 1


def test_truenas_pool_alert_replication_temp():
    d = {"alerts": [{"level": "CRITICAL", "formatted": "disk failed"}, {"level": "INFO", "formatted": "fyi"}],
         "pools": [{"name": "tank", "status": "DEGRADED", "healthy": False, "allocated": 1, "size": 10}],
         "replication": [{"name": "r1", "state": {"state": "FINISHED", "datetime": {"$date": (NOW - 40 * 3600) * 1000}}}],
         "disk_temps": {"sda": 52, "sdb": 40}, "jobs_failed": []}
    rep = Report()
    truenas.evaluate(d, rep, now=NOW)
    out = [(x[0], x[3]) for x in rep.lines]
    assert ("ACT", "alert CRITICAL: disk failed") in out and ("ACT", "pool tank DEGRADED") in out
    assert ("ACT", "replication r1 last ran 40 h ago") in out and ("ACT", "disk sda 52 °C") in out
    assert not any("fyi" in t for _, t in out)


def test_kuma_status_page():
    from collector.checks import kuma
    d = {"page": {"publicGroupList": [{"name": "G", "monitorList": [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]}]},
         "beats": {"heartbeatList": {"1": [{"status": 1}], "2": [{"status": 1}, {"status": 0}]},
                   "uptimeList": {"1_24": 1, "2_24": 0.98}}}
    rep = Report()
    kuma.evaluate(d, rep)
    assert ("WATCH", "Infra", "Uptime Kuma", "b is down now") in rep.lines
    assert rep.data["kuma"]["b"]["uptime_24h_pct"] == 98.0 and "### Uptime Kuma" in rep.markdown("t")


def test_wind_detail():
    rep = Report()
    ha.evaluate_wind([(NOW, {"wind_speed": 9}), (NOW + 3600, {"wind_speed": 21})], rep, {"wind_speed": 5, "wind_speed_unit": "mph"})
    assert rep.data["wind"]["max"] == 21


def test_cooldown_scope_per_camera():
    from collector.checks.homeassistant import analyze_alerts
    rv = [{"id": "a", "camera": "c1", "start_time": 1000, "end_time": 1005, "severity": "alert", "data": {"objects": ["person"]}},
          {"id": "b", "camera": "c2", "start_time": 1020, "end_time": 1025, "severity": "alert", "data": {"objects": ["person"]}}]
    base = {"cameras": ["c1", "c2"], "cooldown_s": 60}
    rows, _ = analyze_alerts(rv, [1001], [(0, "on")], [], base)
    assert rows[1]["why"] == ["cooldown"]
    rows, _ = analyze_alerts(rv, [1001], [(0, "on")], [], {**base, "cooldown_scope": "camera"})
    assert rows[1]["why"] == []
