import json
from datetime import date, datetime, timedelta, timezone

from core.utils.device_status import DeviceStatus, device_state


def test_device_lifecycle_and_restart(tmp_path):
    setup = tmp_path / "households.yaml"
    setup.write_text("devices: {robi: {household: home}}")
    config = {"server": {"auth": {"households_file": str(setup)}}}
    path = tmp_path / "admin/devices.json"
    tracker = DeviceStatus(config, path)
    tracker.ota("ROBI", "1.2", "esp32", "127.0.0.1")
    tracker.connect("robi", "192.0.2.1")
    timer = tracker.timer
    tracker.connect("robi", "192.0.2.2")
    tracker.disconnect("robi", 1000, "client")
    tracker.turn("robi", {"ts": "2000-01-01T10:00:00"})
    assert tracker.snapshot()["robi"]["turns_today"] == 0
    tracker.turn("robi", {"ts": date.today().isoformat() + "T10:00:00", "latency": {"total": .9}})
    row = tracker.snapshot()["robi"]
    assert row["board"] == "esp32" and row["firmware"] == "1.2" and row["last_ota"]
    assert row["household"] == "home" and row["last_connect"] and row["last_disconnect"]
    assert row["online"] == 1 and row["close_side"] == "client" and row["close_code"] == 1000
    assert row["turns_today"] == 1 and row["latency"]["total"] == .9
    assert timer is tracker.timer
    tracker.flush()
    assert DeviceStatus(config, path).snapshot()["robi"] == dict(row, online=0)


def test_state_idle_between_wakeups():
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(hours=2)).isoformat()
    old = (now - timedelta(days=3)).isoformat()
    assert device_state({"online": 1, "last_connect": recent}, now)[0] == "talking"
    state, last = device_state({"online": 0, "last_ota": old, "last_disconnect": recent}, now)
    assert state == "idle" and last.isoformat() == recent
    assert device_state({"online": 0, "last_ota": old}, now)[0] == "offline"
    assert device_state({"online": 0}, now) == ("offline", None)
    assert device_state({"online": 0, "last_ota": "garbage"}, now) == ("offline", None)


def test_view_adds_state(tmp_path):
    tracker = DeviceStatus({}, tmp_path / "devices.json")
    tracker.ota("robi", "2.6.0-r14", "ai-chatbot-t25s", "192.0.2.1")
    row = tracker.view()["robi"]
    assert row["state"] == "idle" and row["last_seen"] == row["last_ota"]
    tracker.connect("robi", "192.0.2.1")
    assert tracker.view()["robi"]["state"] == "talking"
    tracker.flush()
    assert "state" not in json.loads((tmp_path / "devices.json").read_text())["robi"]
