import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import threading

import pytest

from perfzy.network import ios


class DeviceCondition:
    def __init__(self):
        self.groups = [
            {"identifier": "SlowNetworkCondition", "name": "Network", "isActive": False,
             "activeProfile": "", "profiles": [
                 {"identifier": "SlowNetwork3GGood", "name": "3G Good", "description": "Device preset"},
                 {"identifier": "SlowNetwork100PctLoss", "name": "100% Loss", "description": "Offline"}]},
            {"identifier": "ThermalCondition", "name": "Thermal", "isActive": False,
             "activeProfile": "", "profiles": [{"identifier": "ThermalHot", "name": "Hot"}]},
        ]
        self.set_calls = []
        self.clear_calls = 0
        self.connected = []
        self.disconnected = 0
        self.loop_ids = set()
        self.thread_ids = set()
        self.set_mode = "ok"
        self.ignore_clear = False
        self.list_override = None

    def record_loop(self):
        self.loop_ids.add(id(asyncio.get_running_loop()))
        self.thread_ids.add(threading.get_ident())

    def activate(self, profile, group_index=0):
        for group in self.groups:
            group["isActive"] = False
            group["activeProfile"] = ""
        self.groups[group_index]["isActive"] = True
        self.groups[group_index]["activeProfile"] = profile

    async def list(self):
        self.record_loop()
        if self.list_override is not None:
            return deepcopy(self.list_override)
        return deepcopy(self.groups)

    async def set(self, identifier):
        self.record_loop()
        self.set_calls.append(identifier)
        if self.set_mode == "decline":
            return
        self.activate(identifier)
        if self.set_mode == "reply_error":
            raise RuntimeError("enable reply lost")
        if self.set_mode == "timeout":
            await asyncio.sleep(60)

    async def clear(self):
        self.record_loop()
        self.clear_calls += 1
        if not self.ignore_clear:
            for group in self.groups:
                group["isActive"] = False
                group["activeProfile"] = ""


@pytest.fixture
def device(monkeypatch):
    condition = DeviceCondition()

    @asynccontextmanager
    async def connection(udid):
        condition.connected.append(udid)
        try:
            yield condition
        finally:
            condition.disconnected += 1

    monkeypatch.setattr(ios, "_connection", connection)
    return condition


@pytest.fixture
def backend(device):
    result = ios.IosBackend({"device_id": "ios:test-device", "timeout_seconds": 1})
    yield result
    result.close()


def test_probe_lists_only_device_network_presets_without_enabling(device, backend):
    result = backend.probe()
    assert [profile["id"] for profile in result["profiles"]] == [
        "SlowNetwork3GGood", "SlowNetwork100PctLoss"]
    assert result["ready"] and result["verified"]
    assert result["scope"] == "整台 iOS 设备"
    assert result["custom_parameters"] is False
    assert device.set_calls == [] and device.clear_calls == 0
    assert device.connected == ["test-device"]
    assert device.disconnected == 1
    assert backend._thread is None


@pytest.mark.parametrize("group_index,profile", [(0, "SlowNetwork3GGood"), (1, "ThermalHot")])
def test_existing_condition_is_reported_and_never_taken_over(device, backend, group_index, profile):
    device.activate(profile, group_index)
    result = backend.probe()
    assert result["ready"] is False
    assert "其他工具" in result["blocked_reason"]
    with pytest.raises(RuntimeError, match="其他工具"):
        backend.open()
    assert device.set_calls == [] and device.clear_calls == 0
    assert device.groups[group_index]["activeProfile"] == profile
    assert backend._thread is None


def test_persistent_connection_switches_presets_and_confirms_restore(device, backend):
    assert backend.open()["active"] is False
    first = backend.apply({"native_id": "SlowNetwork3GGood"})
    assert first["active"] and first["verified"]
    assert backend.snapshot()["native_id"] == "SlowNetwork3GGood"
    second = backend.apply({"native_id": "SlowNetwork100PctLoss"})
    assert second["native_id"] == "SlowNetwork100PctLoss"
    assert backend.apply({"native_id": ""})["active"] is False
    assert device.clear_calls == 1
    assert device.connected == ["test-device"] and device.disconnected == 0
    assert len(device.loop_ids) == 1
    assert threading.get_ident() not in device.thread_ids
    backend.close()
    backend.close()
    assert device.disconnected == 1 and device.clear_calls == 1


def test_close_restores_its_confirmed_condition_and_ends_connection(device, backend):
    backend.open()
    backend.apply({"native_id": "SlowNetwork3GGood"})
    backend.close()
    assert device.groups[0]["isActive"] is False
    assert device.clear_calls == 1 and device.disconnected == 1
    assert backend._thread is None


def test_unavailable_and_non_network_profile_ids_are_rejected(device, backend):
    backend.open()
    for identifier in ("arbitrary-delay", "ThermalHot"):
        with pytest.raises(RuntimeError, match="不在当前设备"):
            backend.apply({"native_id": identifier})
    assert device.set_calls == [] and device.clear_calls == 0


def test_successful_reply_requires_device_state_confirmation(device, backend):
    backend.open()
    device.set_mode = "decline"
    with pytest.raises(RuntimeError, match="尚未确认"):
        backend.apply({"native_id": "SlowNetwork3GGood"})
    assert backend.snapshot()["active"] is False
    assert device.clear_calls == 0


def test_lost_enable_reply_after_mutation_rolls_back(device, backend):
    backend.open()
    device.set_mode = "reply_error"
    with pytest.raises(RuntimeError, match="enable reply lost"):
        backend.apply({"native_id": "SlowNetwork3GGood"})
    assert device.clear_calls == 1
    assert backend.snapshot()["active"] is False


def test_enable_timeout_rolls_back_its_partial_mutation(device, backend):
    backend.open()
    device.set_mode = "timeout"
    with pytest.raises(RuntimeError, match="超时"):
        backend.apply({"native_id": "SlowNetwork3GGood"})
    assert device.clear_calls == 1
    assert backend.snapshot()["active"] is False


@pytest.mark.parametrize("group_index,profile", [(0, "SlowNetwork100PctLoss"), (1, "ThermalHot")])
def test_external_takeover_is_preserved_even_during_close(device, backend, group_index, profile):
    backend.open()
    backend.apply({"native_id": "SlowNetwork3GGood"})
    device.activate(profile, group_index)
    with pytest.raises(RuntimeError, match="其他工具"):
        backend.snapshot()
    with pytest.raises(RuntimeError, match="其他工具"):
        backend.close()
    assert device.clear_calls == 0
    assert device.groups[group_index]["activeProfile"] == profile
    assert device.disconnected == 1 and backend._thread is None


def test_external_stop_is_detected_by_snapshot(device, backend):
    backend.open()
    backend.apply({"native_id": "SlowNetwork3GGood"})
    device.groups[0]["isActive"] = False
    device.groups[0]["activeProfile"] = ""
    with pytest.raises(RuntimeError, match="已被系统"):
        backend.snapshot()
    backend.close()
    assert device.clear_calls == 0


def test_restore_failure_is_reported_and_connection_still_closes(device, backend):
    backend.open()
    backend.apply({"native_id": "SlowNetwork3GGood"})
    device.ignore_clear = True
    with pytest.raises(RuntimeError, match="尚未确认"):
        backend.close()
    assert device.disconnected == 1 and backend._thread is None


def test_missing_network_state_is_never_reported_as_confirmed_normal(device, backend):
    backend.open()
    device.list_override = []
    with pytest.raises(RuntimeError, match="网络条件状态"):
        backend.apply({"native_id": ""})
    assert device.clear_calls == 0


def test_connection_error_leaves_no_control_thread(monkeypatch):
    @asynccontextmanager
    async def failed_connection(udid):
        raise RuntimeError("developer service unavailable")
        yield

    monkeypatch.setattr(ios, "_connection", failed_connection)
    backend = ios.IosBackend({"serial": "test-device"})
    with pytest.raises(RuntimeError, match="developer service unavailable"):
        backend.open()
    assert backend._thread is None
    backend.close()


def test_loop_initialization_failure_is_reported_without_unawaited_coroutine(monkeypatch, backend):
    def failed_loop():
        raise OSError("local transport unavailable")

    monkeypatch.setattr(ios.asyncio, "new_event_loop", failed_loop)
    with pytest.raises(RuntimeError, match="local transport unavailable"):
        backend.probe()
    assert backend._thread is None


def test_unknown_activation_state_blocks_modification(device, backend):
    del device.groups[1]["isActive"]
    with pytest.raises(RuntimeError, match="未返回条件启用状态"):
        backend.open()
    assert device.set_calls == [] and device.clear_calls == 0
