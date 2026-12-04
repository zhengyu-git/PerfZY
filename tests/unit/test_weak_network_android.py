"""Mocked ownership and recovery checks. These never connect to a real device."""
from __future__ import annotations

import io
import subprocess
import threading
from types import SimpleNamespace

import psutil
import pytest

from perfzy.network import android


class RelayProcess:
    pid = 45123

    def __init__(self, state, command):
        self.state = state
        self.command = command
        self.port = int(command[-1])
        self.stdout = io.StringIO("")
        self.dead = False
        self.created = 1720000000.25

    def poll(self):
        return 0 if self.dead else None

    def terminate(self):
        self.state.actions.append("terminate relay")
        self.dead = True

    def kill(self):
        self.state.actions.append("kill relay")
        self.dead = True

    def wait(self, timeout=None):
        return 0

    def create_time(self):
        return self.created

    def exe(self):
        return self.command[0]

    def cmdline(self):
        return self.command

    def net_connections(self, kind):
        if self.dead:
            return []
        local = SimpleNamespace(ip="127.0.0.1", port=self.port)
        rows = [SimpleNamespace(status=psutil.CONN_LISTEN, laddr=local, raddr=())]
        if self.state.connected:
            rows.append(SimpleNamespace(status=psutil.CONN_ESTABLISHED, laddr=local,
                                        raddr=SimpleNamespace(ip="127.0.0.1", port=55000)))
        return rows


@pytest.fixture
def phone(monkeypatch, tmp_path):
    tool_root = tmp_path / "tools" / "gnirehtet"
    tool_root.mkdir(parents=True)
    (tool_root / "gnirehtet.exe").touch()
    (tool_root / "gnirehtet.apk").touch()
    adb = tmp_path / "tools" / "adb.exe"
    adb.touch()
    monkeypatch.setattr(android, "RESOURCE_ROOT", tmp_path)
    monkeypatch.setattr(android, "find_tool", lambda name: str(adb))
    state = SimpleNamespace(
        mapping=None, vpn=False, connected=False, authorized=True, always_on="null",
        connectivity="NetworkAgentInfo [WIFI CONNECTED]", interfaces="1: lo: <UP>",
        actions=[], process=None, after_start=None, before_start=None, offline=False,
        start_error=False, force_stop_fails=False, mapping_race=False,
    )

    def popen(command, **kwargs):
        assert command[1] == "relay", "Unexpected subprocess creation in device-free test"
        state.actions.append("start relay")
        state.process = RelayProcess(state, command)
        return state.process

    def run(command, **kwargs):
        if command[0] == str(adb):
            assert command[1:3] == ["-s", "phone-one"]
            arguments = command[3:]
            if state.offline:
                raise RuntimeError("device offline")
            if arguments == ["get-state"]:
                output = "device"
            elif arguments == ["reverse", "--list"]:
                output = f"UsbFfs {android.MAPPING} {state.mapping}" if state.mapping else ""
            elif arguments[:2] == ["reverse", "--no-rebind"]:
                state.actions.append("create mapping")
                if state.mapping_race:
                    state.mapping = "tcp:44444"
                    raise RuntimeError("cannot rebind existing socket")
                state.mapping = arguments[-1]
                output = ""
            elif arguments == ["reverse", "--remove", android.MAPPING]:
                state.actions.append("remove mapping")
                state.mapping = None
                output = ""
            elif arguments == ["shell", "settings", "get", "secure", "always_on_vpn_app"]:
                output = state.always_on
            elif arguments == ["shell", "dumpsys", "activity", "services", android.PACKAGE]:
                output = "ServiceRecord{abc u0 com.genymobile.gnirehtet/.GnirehtetService}" if state.vpn else ""
            elif arguments == ["shell", "dumpsys", "connectivity"]:
                output = state.connectivity
            elif arguments == ["shell", "ip", "-o", "link", "show"]:
                output = state.interfaces
            elif arguments == ["shell", "am", "force-stop", android.PACKAGE]:
                state.actions.append("force-stop VPN")
                if state.force_stop_fails:
                    raise RuntimeError("force-stop failed")
                state.vpn = False
                state.connected = False
                output = ""
            else:
                pytest.fail(f"Unexpected ADB command {arguments}")
        elif command[1] == "start":
            state.actions.append("request VPN")
            if state.before_start:
                state.before_start()
            if state.start_error:
                raise RuntimeError("APK installation failed")
            state.vpn = state.authorized
            state.connected = state.authorized
            if state.after_start:
                state.after_start()
            output = "Starting activity"
        elif command[1] == "stop":
            state.actions.append("stop VPN")
            output = "Starting activity"
        else:
            pytest.fail(f"Unexpected command {command}")
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(android.subprocess, "Popen", popen)
    monkeypatch.setattr(android.subprocess, "run", run)
    monkeypatch.setattr(android.psutil, "Process", lambda pid: state.process)
    return state


def test_open_requires_tunnel_and_service_then_close_restores_in_order(phone):
    saved = []
    relay = android.AndroidRelay({
        "device_id": "android:phone-one", "dns": "223.5.5.5,1.1.1.1",
        "recovery_callback": lambda record: saved.append((list(phone.actions), record)),
    })
    journal = []
    phone.before_start = lambda: journal.append(relay.snapshot()["recovery"])
    assert relay.open() == phone.process.pid
    assert relay.snapshot()["active"]
    assert journal[0]["vpn_started"] and journal[0]["mapping_created"]
    assert journal[0]["port"] == phone.process.port
    assert journal[0]["serial"] == "phone-one"
    mapping_record = next(row for row in saved if row[1].get("mapping_created"))
    assert "create mapping" not in mapping_record[0]
    vpn_record = next(row for row in saved if row[1].get("vpn_started"))
    assert "request VPN" not in vpn_record[0]
    relay.close()
    assert phone.actions[-4:] == ["stop VPN", "force-stop VPN", "remove mapping", "terminate relay"]
    assert not phone.vpn and phone.mapping is None
    assert relay.snapshot()["recovery"] == {}
    assert saved[-1][1] == {}
    assert "recovery_callback" not in relay.config
    relay.close()
    assert phone.actions.count("stop VPN") == 1


@pytest.mark.parametrize("existing", ["always_on", "vpn", "connectivity", "interfaces"])
def test_existing_vpn_is_preserved(phone, existing):
    values = {
        "always_on": "org.example.vpn", "vpn": True,
        "connectivity": "NetworkAgentInfo [type: VPN state: CONNECTED]",
        "interfaces": "8: tun0: <POINTOPOINT,UP> mtu 1500",
    }
    setattr(phone, existing, values[existing])
    relay = android.AndroidRelay({"serial": "phone-one"})
    with pytest.raises(RuntimeError, match="VPN|Gnirehtet"):
        relay.open()
    assert phone.actions == []
    assert relay.snapshot()["recovery"] == {}


def test_existing_mapping_is_preserved(phone):
    phone.mapping = "tcp:44444"
    relay = android.AndroidRelay({"serial": "phone-one"})
    with pytest.raises(RuntimeError, match="已有 Gnirehtet"):
        relay.open()
    assert phone.mapping == "tcp:44444"
    assert phone.actions == []


def test_mapping_created_by_other_tool_during_start_is_not_removed(phone):
    phone.mapping_race = True
    relay = android.AndroidRelay({"serial": "phone-one"})
    with pytest.raises(RuntimeError, match="恢复未完成"):
        relay.open()
    assert phone.mapping == "tcp:44444"
    assert "request VPN" not in phone.actions
    assert "remove mapping" not in phone.actions
    assert phone.process.dead
    assert relay.snapshot()["recovery"]


def test_successful_start_command_without_permission_cannot_activate(phone):
    phone.authorized = False
    stop = threading.Event()
    phone.after_start = stop.set
    relay = android.AndroidRelay({"serial": "phone-one"}, stop_event=stop)
    with pytest.raises(InterruptedError):
        relay.open()
    assert not relay.snapshot()["active"]
    assert relay.snapshot()["recovery"] == {}
    assert phone.actions[-4:] == ["stop VPN", "force-stop VPN", "remove mapping", "terminate relay"]


def test_relay_socket_without_phone_vpn_times_out_and_is_restored(phone, monkeypatch):
    phone.authorized = False
    phone.after_start = lambda: setattr(phone, "connected", True)
    stop = SimpleNamespace(is_set=lambda: False, wait=lambda seconds: None)
    relay = android.AndroidRelay({"serial": "phone-one"}, stop_event=stop)
    monkeypatch.setattr(relay, "_wait_for_relay", lambda: None)
    ticks = iter([0, 1, 61])
    monkeypatch.setattr(android.time, "monotonic", lambda: next(ticks))
    with pytest.raises(TimeoutError, match="未建立手机 VPN"):
        relay.open()
    assert not relay.snapshot()["active"]
    assert phone.mapping is None and phone.process.dead


def test_failed_journal_prevents_phone_changes_and_terminates_owned_relay(phone):
    def save(record):
        if record.get("mapping_created"):
            raise OSError("disk full")

    relay = android.AndroidRelay({"serial": "phone-one", "recovery_callback": save})
    with pytest.raises(OSError, match="disk full"):
        relay.open()
    assert "create mapping" not in phone.actions
    assert "request VPN" not in phone.actions
    assert phone.process.dead


def test_cancel_before_open_has_no_device_mutation(phone):
    stop = threading.Event()
    stop.set()
    relay = android.AndroidRelay({"serial": "phone-one"}, stop_event=stop)
    with pytest.raises(InterruptedError):
        relay.open()
    assert phone.actions == []


def test_start_failure_closes_own_mapping_and_relay(phone):
    phone.start_error = True
    relay = android.AndroidRelay({"serial": "phone-one"})
    with pytest.raises(RuntimeError, match="APK installation failed"):
        relay.open()
    assert phone.mapping is None and phone.process.dead
    assert relay.snapshot()["recovery"] == {}


def test_disconnect_is_visible_and_failed_cleanup_retains_recovery(phone):
    relay = android.AndroidRelay({"serial": "phone-one"})
    relay.open()
    phone.connected = False
    assert not relay.poll()["active"]
    assert "断开" in relay.snapshot()["connection"]
    phone.offline = True
    with pytest.raises(RuntimeError, match="offline"):
        relay.close()
    snapshot = relay.snapshot()
    assert snapshot["recovery"]["vpn_started"]
    assert snapshot["connection"] == "网络恢复未完成"
    assert phone.process.dead
    phone.offline = False
    relay.close()
    assert relay.snapshot()["recovery"] == {}


def test_failed_force_stop_does_not_claim_restored(phone):
    relay = android.AndroidRelay({"serial": "phone-one"})
    relay.open()
    phone.force_stop_fails = True
    with pytest.raises(RuntimeError, match="force-stop"):
        relay.close()
    assert relay.snapshot()["recovery"]["vpn_started"]
    assert phone.mapping
    assert phone.process.dead


def test_recover_uses_persisted_identity_and_cleans_up(phone):
    relay = android.AndroidRelay({"serial": "phone-one"})
    relay.open()
    record = relay.snapshot()["recovery"]
    result = android.recover({"recovery": record})
    assert result == {"restored": True, "serial": "phone-one", "port": record["port"]}
    assert not phone.vpn and phone.mapping is None and phone.process.dead


def test_recover_does_not_terminate_reused_pid(phone):
    relay = android.AndroidRelay({"serial": "phone-one"})
    relay.open()
    record = relay.snapshot()["recovery"]
    phone.process.created += 100
    android.recover(record)
    assert not phone.process.dead
    assert phone.mapping is None


def test_recover_preserves_changed_mapping_and_vpn(phone):
    relay = android.AndroidRelay({"serial": "phone-one"})
    relay.open()
    record = relay.snapshot()["recovery"]
    phone.mapping = "tcp:44444"
    with pytest.raises(RuntimeError, match="改属其他会话"):
        android.recover(record)
    assert phone.mapping == "tcp:44444" and phone.vpn
    assert "stop VPN" not in phone.actions


@pytest.mark.parametrize("record", [{}, {"owner": "another"}, {
    "owner": "PerfZY", "backend": "android_gnirehtet", "port": True,
    "serial": "phone-one", "mapping": android.MAPPING,
}])
def test_recover_rejects_unowned_or_invalid_records(phone, record):
    with pytest.raises(ValueError):
        android.recover(record)
    assert phone.actions == []


def test_missing_dependencies_are_reported_without_starting(phone, monkeypatch):
    monkeypatch.setattr(android, "find_tool", lambda name: None)
    relay = android.AndroidRelay({"serial": "phone-one"})
    result = relay.probe()
    assert not result["ready"] and not result["adb"]
    assert result["gnirehtet"] and result["apk"]
    assert phone.actions == []
