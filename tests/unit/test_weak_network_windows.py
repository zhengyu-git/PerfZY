"""Packet-level tests using an owned fake driver, never the user's network."""
from __future__ import annotations

import ctypes
import ipaddress
import queue
import socket
import struct
import time
from types import SimpleNamespace

import pytest

from perfzy.network import windows as module


LOCAL, REMOTE = "192.0.2.10", "198.51.100.20"


def packet(outbound=True, *, protocol=17, port=50000, remote=REMOTE, payload=b"test"):
    source, destination = (LOCAL, remote) if outbound else (remote, LOCAL)
    ports = (port, 443) if outbound else (443, port)
    transport = struct.pack("!HH", *ports) + bytes(4 if protocol == 17 else 16)
    body = transport + payload
    header = bytearray(20)
    header[0], header[9] = 0x45, protocol
    struct.pack_into("!H", header, 2, 20 + len(body))
    header[12:16], header[16:20] = socket.inet_aton(source), socket.inet_aton(destination)
    address = module._Address()
    address.flags = (1 << 17) if outbound else 0
    return bytes(header) + body, address


def connection(pid=42, *, protocol=17, local=LOCAL, port=50000, remote=REMOTE):
    return SimpleNamespace(pid=pid, type=socket.SOCK_DGRAM if protocol == 17 else socket.SOCK_STREAM,
                           laddr=SimpleNamespace(ip=local, port=port),
                           raddr=SimpleNamespace(ip=remote, port=443) if remote else ())


class Driver:
    def __init__(self):
        self.packets, self.flows = queue.Queue(), queue.Queue()
        self.sent = []
        self.closed = False
        self.network_opened = False

    def open_flow(self):
        pass

    def open_network(self):
        self.network_opened = True

    def receive(self):
        item = self.packets.get(timeout=5)
        if isinstance(item, Exception):
            raise item
        return item

    def receive_flow(self):
        item = self.flows.get(timeout=5)
        if isinstance(item, Exception):
            raise item
        return item

    def send(self, raw, address):
        assert not self.closed
        self.sent.append((raw, address.outbound))

    def shutdown_receive(self):
        self.packets.put(OSError("receive closed"))
        self.flows.put(OSError("receive closed"))

    def close(self):
        self.closed = True


class Process:
    created = 10.
    running = True

    def create_time(self):
        return self.created

    def is_running(self):
        return self.running


def wait_for(predicate, timeout=2):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(.003)
    assert predicate()


@pytest.fixture
def running():
    driver, process = Driver(), Process()
    clock = [100.]
    backend = module.WindowsBackend({"pid": 42}, driver_factory=lambda _: driver,
                                    process_factory=lambda _: process,
                                    connections=lambda: [connection()], clock=lambda: clock[0])
    backend.probe = lambda: {"ready": True}
    backend.open()
    yield backend, driver, process, clock
    backend.close()


def advance(backend, clock, amount):
    clock[0] += amount
    with backend._condition:
        backend._condition.notify_all()


def test_packet_addresses_are_directional_and_ipv6_extensions_are_supported():
    raw, _ = packet()
    expected = module.PacketKey(17, LOCAL, 50000, REMOTE, 443)
    assert module.packet_key(raw, True) == expected
    assert module.packet_key(packet(False)[0], False) == expected
    header = bytearray(40)
    header[0], header[6] = 0x60, 0
    header[4:6] = (16).to_bytes(2, "big")
    header[8:24] = ipaddress.ip_address("2001:db8::1").packed
    header[24:40] = ipaddress.ip_address("2001:db8::2").packed
    extension = bytes([17, 0]) + bytes(6)
    udp = struct.pack("!HHHH", 50000, 443, 8, 0)
    value = module.packet_key(bytes(header) + extension + udp, True)
    assert value == module.PacketKey(17, "2001:db8::1", 50000, "2001:db8::2", 443)


def test_fragments_and_truncated_packets_stay_unattributed():
    raw = bytearray(packet()[0])
    raw[6:8] = (0x2000).to_bytes(2, "big")
    assert module.packet_key(bytes(raw), True) is None
    for length in (0, 1, 19, 20, len(raw) - 1):
        assert module.packet_key(packet()[0][:length], True) is None


def test_existing_udp_shared_port_is_not_attributed_until_flow_confirms_owner():
    ownership = module._Ownership(42)
    key = module.packet_key(packet()[0], True)
    ownership.refresh([connection(remote="", local="0.0.0.0"),
                       connection(pid=99, remote="", local="0.0.0.0")])
    assert not ownership.matches(key)
    ownership.observe(1, 42, 100, key)
    assert ownership.matches(key)
    ownership.observe(1, 99, 101, key)
    assert not ownership.matches(key)
    ownership.observe(2, 42, 100, key)
    assert not ownership.matches(key)


def test_closed_flow_cannot_be_revived_by_stale_table_snapshot():
    ownership = module._Ownership(42)
    key = module.packet_key(packet()[0], True)
    ownership.refresh([connection()])
    assert ownership.matches(key)
    ownership.observe(2, 42, 100, key)
    ownership.refresh([connection()])
    assert not ownership.matches(key)
    ownership.observe(1, 42, 200, key)
    assert ownership.matches(key)


def test_unrelated_process_traffic_passes_even_during_total_loss(running):
    backend, driver, _, _ = running
    backend.apply({"up": {"loss_percent": 100}, "down": {"loss_percent": 100}})
    target, other = packet(), packet(port=50001)
    driver.packets.put(target)
    driver.packets.put(other)
    wait_for(lambda: len(driver.sent) == 1)
    assert driver.sent[0][0] == other[0]
    assert backend.snapshot()["dropped"] == 1


def test_delay_and_bandwidth_are_independent_in_each_direction(running):
    backend, driver, _, clock = running
    raw, address = packet(payload=bytes(972))  # 1000 bytes including headers
    down, down_address = packet(False, payload=bytes(972))
    backend.apply({"up": {"delay_ms": 100, "rate_kbps": 8}, "down": {"delay_ms": 50}})
    driver.packets.put((raw, address))
    driver.packets.put((raw, address))
    driver.packets.put((down, down_address))
    wait_for(lambda: backend.snapshot()["queue_size"] == 3)
    advance(backend, clock, .06)
    wait_for(lambda: len(driver.sent) == 1)
    assert not driver.sent[0][1]
    advance(backend, clock, 1.05)
    wait_for(lambda: len(driver.sent) == 2)
    assert driver.sent[1][1]
    advance(backend, clock, 1.)
    wait_for(lambda: len(driver.sent) == 3)
    assert backend.snapshot()["queue_size"] == 0


def test_protocol_and_peer_filters_leave_nonmatching_packets_untouched(running):
    backend, driver, _, _ = running
    backend.apply({"protocol": "tcp", "up": {"loss_percent": 100}})
    driver.packets.put(packet())
    wait_for(lambda: len(driver.sent) == 1)
    backend.apply({"peers": ["203.0.113.0/24"], "up": {"loss_percent": 100}})
    driver.packets.put(packet())
    wait_for(lambda: len(driver.sent) == 2)
    assert backend.snapshot()["dropped"] == 0


def test_jitter_is_applied_to_delay_and_never_schedules_into_the_past(running):
    backend, driver, _, clock = running
    backend._rng = SimpleNamespace(random=lambda: .5, uniform=lambda low, high: high)
    backend.apply({"up": {"delay_ms": 100, "jitter_ms": 50}})
    driver.packets.put(packet())
    wait_for(lambda: backend.snapshot()["queue_size"] == 1)
    advance(backend, clock, .12)
    time.sleep(.015)
    assert not driver.sent
    advance(backend, clock, .04)
    wait_for(lambda: len(driver.sent) == 1)
    backend._rng = SimpleNamespace(random=lambda: .5, uniform=lambda low, high: low)
    backend.apply({"up": {"delay_ms": 10, "jitter_ms": 50}})
    driver.packets.put(packet())
    wait_for(lambda: len(driver.sent) == 2)
    assert backend.snapshot()["queue_size"] == 0


def test_queue_overflow_is_bounded_and_visible(running):
    backend, driver, _, _ = running
    backend.MAX_QUEUE_PACKETS = 1
    backend.apply({"up": {"delay_ms": 10000}})
    driver.packets.put(packet())
    driver.packets.put(packet())
    wait_for(lambda: backend.snapshot()["dropped"] == 1)
    assert backend.snapshot()["queue_dropped"] == 1
    assert backend.snapshot()["queue_size"] == 1
    backend.close()
    assert len(driver.sent) == 1
    assert driver.closed


def test_restore_releases_held_packets_without_waiting_for_old_delay(running):
    backend, driver, _, _ = running
    backend.apply({"up": {"delay_ms": 50000}})
    driver.packets.put(packet())
    wait_for(lambda: backend.snapshot()["queue_size"] == 1)
    backend.apply({})
    wait_for(lambda: len(driver.sent) == 1)
    assert backend.snapshot()["flushed"] == 1


def test_process_identity_change_restores_network(running):
    backend, driver, process, _ = running
    backend.apply({"up": {"delay_ms": 50000}})
    driver.packets.put(packet())
    wait_for(lambda: backend.snapshot()["queue_size"] == 1)
    process.created = 20.
    wait_for(lambda: driver.closed)
    assert len(driver.sent) == 1
    assert not backend.snapshot()["active"]
    assert "重启" in backend.snapshot()["last_error"]


def test_receive_failure_restores_handles_and_preserves_error(running):
    backend, driver, _, _ = running
    driver.packets.put(OSError("driver stopped"))
    wait_for(lambda: driver.closed)
    assert "driver stopped" in backend.snapshot()["last_error"]


def test_startup_failure_releases_flow_handle(monkeypatch):
    driver = Driver()
    backend = module.WindowsBackend({"pid": 42}, driver_factory=lambda _: driver,
                                    process_factory=lambda _: Process(),
                                    connections=lambda: (_ for _ in ()).throw(OSError("snapshot failed")))
    monkeypatch.setattr(backend, "probe", lambda: {})
    with pytest.raises(OSError, match="snapshot failed"):
        backend.open()
    assert driver.closed
    assert not driver.network_opened


@pytest.mark.parametrize("profile", [
    {"up": {"delay_ms": float("nan")}}, {"down": {"loss_percent": 101}},
    {"down": {"rate_kbps": -1}}, {"protocol": "icmp"}, {"peers": ["invalid-host"]},
])
def test_invalid_profile_is_rejected_before_affecting_current_configuration(running, profile):
    backend, _, _, _ = running
    before = backend._profile
    with pytest.raises(ValueError):
        backend.apply(profile)
    assert backend._profile == before


def test_native_structures_match_published_driver_abi():
    assert ctypes.sizeof(module._Address) == 80
    assert ctypes.sizeof(module._Flow) == 64
    assert module._Flow.pid.offset == 16
    assert module._Flow.local_port.offset == 52


def test_bundled_native_library_validates_filter_and_flow_address_abi():
    directory = module.RESOURCE_ROOT / "tools" / "windivert" / "x64"
    if module.sys.platform != "win32" or not (directory / "WinDivert.dll").is_file():
        pytest.skip("passive native ABI validation requires the bundled Windows library")
    driver = module._Driver(directory)
    compile_filter = driver.dll.WinDivertHelperCompileFilter
    compile_filter.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint,
                              ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_uint)]
    error, position = ctypes.c_char_p(), ctypes.c_uint()
    assert compile_filter(b"not loopback and (tcp or udp)", 0, None, 0,
                          ctypes.byref(error), ctypes.byref(position))
    assert compile_filter(b"true", 2, None, 0, ctypes.byref(error), ctypes.byref(position))
    parse_address = driver.dll.WinDivertHelperParseIPv6Address
    parse_address.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32)]
    words = (ctypes.c_uint32 * 4)()
    assert parse_address(b"::ffff:192.0.2.10", words)
    buffer = ctypes.create_string_buffer(64)
    assert driver.dll.WinDivertHelperFormatIPv6Address(words, buffer, len(buffer))
    assert module._canonical_ip(buffer.value.decode("ascii")) == LOCAL
