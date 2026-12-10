from collector.checks import proxmox
from collector.report import Report

NOW = 1_000_000_000


def data(**over):
    d = {
        "status": {"memory": {"used": 50, "total": 100}, "loadavg": ["0.30"], "uptime": 10 * 86400},
        "guests": [{"vmid": 100, "name": "router", "status": "running", "uptime": 10 * 86400},
                   {"vmid": 101, "name": "nvr", "status": "running", "uptime": 10 * 86400}],
        "storage": [{"storage": "local", "used": 10, "total": 100}],
        "disks": [{"devpath": "/dev/sda", "health": "PASSED", "wearout": 90}],
        "updates": [],
        "tasks_failed": [],
        "backup_runs": [{"start": NOW - 3600, "status": "OK",
                         "guests": {"100": {"finished": True}, "101": {"finished": True}}}],
    }
    d.update(over)
    return d


def levels(rep):
    return [(lv, t) for lv, _, _, t in rep.lines]


def test_all_ok():
    rep = Report()
    proxmox.evaluate(data(), rep, now=NOW)
    assert all(lv == "OK" for lv, _ in levels(rep)), levels(rep)


def test_stopped_guest_is_act_unless_retired():
    g = [{"vmid": 100, "name": "router", "status": "stopped", "uptime": 0}]
    rep = Report()
    proxmox.evaluate(data(guests=g), rep, now=NOW)
    assert ("ACT", "100 router is stopped") in levels(rep)
    rep = Report()
    proxmox.evaluate(data(guests=g), rep, retired={100}, now=NOW)
    assert not rep.by_level("ACT")


def test_old_backup_is_act_and_missing_guest_is_watch():
    rep = Report()
    proxmox.evaluate(data(backup_runs=[{"start": NOW - 30 * 3600, "status": "OK", "guests": {}}]), rep, now=NOW)
    assert ("ACT", "nightly backup missing, old or failed") in levels(rep)
    rep = Report()
    proxmox.evaluate(data(backup_runs=[{"start": NOW - 3600, "status": "OK", "guests": {"100": {"finished": True}}}]),
                     rep, now=NOW)
    assert any(lv == "WATCH" and "not in last run: 101" in t for lv, t in levels(rep))


def test_restart_storage_disk_updates():
    g = [{"vmid": 100, "name": "router", "status": "running", "uptime": 2 * 3600}]
    rep = Report()
    proxmox.evaluate(data(guests=g, storage=[{"storage": "tank", "used": 95, "total": 100}],
                          disks=[{"devpath": "/dev/sdb", "health": "FAILED"}], updates=["pve-manager", "curl"],
                          backup_runs=[{"start": NOW - 3600, "status": "OK", "guests": {"100": {"finished": True}}}]),
                     rep, now=NOW)
    lv = levels(rep)
    assert any(x == "WATCH" and "restarted 2.0 h ago" in t for x, t in lv)
    assert ("ACT", "storage tank 95 % full") in lv
    assert ("ACT", "disk /dev/sdb health FAILED") in lv
    assert ("WATCH", "2 updates pending (incl. pve-manager)") in lv
