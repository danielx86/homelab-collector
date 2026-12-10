import datetime as dt

from collector.checks import frigate, opnsense, pbs, unifi
from collector.report import Report

NOW = 1_000_000_000


def lv(rep):
    return [(x[0], x[1], x[3]) for x in rep.lines]


def test_pbs_stale_group_retired_and_gc():
    d = {"gc": [{"last-run-state": "OK"}], "prune": [{"last-run-state": "error"}],
         "usage": [{"store": "ds", "used": 85, "total": 100}], "failed_tasks": [],
         "groups": {"vm/100": NOW - 3600, "vm/101": NOW - 9 * 86400, "ct/102": NOW - 30 * 3600}}
    rep = Report()
    pbs.evaluate(d, rep, retired={"vm/101"}, now=NOW)
    out = lv(rep)
    assert ("WATCH", "Infra", "prune error") in out
    assert ("WATCH", "Infra", "datastore ds 85 % full") in out
    assert ("ACT", "Infra", "newest snapshot older than 26 h: ct/102") in out


def test_opnsense_gateway_and_alarms_and_leases():
    now = dt.datetime(2026, 1, 2, 12, tzinfo=dt.UTC)
    d = {"gateways": [{"name": "WAN_DHCP", "status_translated": "Online", "loss": "12.0 %"}],
         "gateway_log": [{"timestamp": "2026-01-02T08:00:00+00:00", "line": "Alarm: WAN_DHCP (x) -> loss"},
                         {"timestamp": "2025-12-30T08:00:00+00:00", "line": "Alarm: WAN_DHCP (x) -> loss"}],
         "leases": ["192.0.2.10"]}
    rep = Report()
    opnsense.evaluate(d, rep, cameras={"front": "192.0.2.10", "back": "192.0.2.11"}, now=now)
    out = lv(rep)
    assert ("ACT", "Infra", "gateway WAN_DHCP Online loss 12.0 %") in out
    assert ("WATCH", "Infra", "WAN alarms last 24 h: 1 (1 on WAN_DHCP)") in out
    assert ("WATCH", "Infra", "no DHCP lease for back") in out


def test_unifi_cameras_state_and_ap_move():
    d = {"devices": [{"mac": "m1", "name": "Hall", "state": 1, "radio_table_stats": [{"radio": "ng", "cu_total": 80}]}],
         "clients": [{"ip": "192.0.2.10", "ap_mac": "m1", "signal": -80, "wifi_tx_retries_percentage": 55,
                      "uptime": 3600}],
         "connectivity": {"attempts": {"success_ratio": 90}}}
    rep = Report()
    unifi.evaluate(d, rep, cameras={"front": "192.0.2.10", "back": "192.0.2.11"}, prev_aps={"front": "Garage"})
    out = [t for _, _, t in lv(rep)]
    for want in ("AP Hall 2.4 GHz 80 % busy", "Wi-Fi connection success 90 %", "back not connected to Wi-Fi",
                 "front weak signal -80 dBm on Hall", "front retries 55 % on Hall", "front moved AP Garage -> Hall"):
        assert want in out, (want, out)
    assert rep.state["camera_aps"] == {"front": "Hall"}


def test_frigate_down_camera_and_noisy_night():
    start = NOW - 8 * 3600           # 22:00 in the test's frame; evening_start = 18:00
    d = {"stats": {"cameras": {"front": {"camera_fps": 5}, "back": {"camera_fps": 0}, "spare": {"camera_fps": 0}},
                   "detectors": {"x": {"inference_speed": 20}}, "service": {"uptime": 86400, "storage": {}}},
         "evening_start": start - 4 * 3600,
         "recordings": {"front": [(start + h * 3600, 40 * 60) for h in range(8)], "back": []},
         "reviews": [{"camera": "front", "data": {"objects": ["person"]}}]}
    rep = Report()
    frigate.evaluate(d, rep, ignore={"spare"}, night_max={"front": 20, "back": 20})
    out = lv(rep)
    assert out[0][0] == "ACT" and "cameras down: back" in out[0][2]
    assert any(x[0] == "WATCH" and x[1] == "Recording" and x[2].startswith("front median 40") for x in out)
