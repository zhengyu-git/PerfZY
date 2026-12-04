"""Temporary process-scoped TCP/UDP shaping with the WinDivert 2.2 ABI.

FLOW events identify new connections. A connection-table snapshot covers
existing sockets. Unattributed packets pass through. The owned handles and
bounded in-memory queues are the only network state this module creates.
"""
from __future__ import annotations

from collections import OrderedDict
import ctypes
from dataclasses import dataclass
import heapq
import ipaddress
import math
from pathlib import Path
import random
import socket
import struct
import sys
import threading
import time

import psutil

from ..runtime_paths import RESOURCE_ROOT


class _Address(ctypes.Structure):
    _fields_ = [("timestamp", ctypes.c_int64), ("flags", ctypes.c_uint32),
                ("reserved", ctypes.c_uint32), ("data", ctypes.c_ubyte * 64)]

    @property
    def outbound(self):
        return bool(self.flags & (1 << 17))

    @property
    def event(self):
        return (self.flags >> 8) & 255


class _Flow(ctypes.Structure):
    _fields_ = [("endpoint", ctypes.c_uint64), ("parent", ctypes.c_uint64),
                ("pid", ctypes.c_uint32), ("local", ctypes.c_uint32 * 4),
                ("remote", ctypes.c_uint32 * 4), ("local_port", ctypes.c_uint16),
                ("remote_port", ctypes.c_uint16), ("protocol", ctypes.c_ubyte)]


def _canonical_ip(value):
    address = ipaddress.ip_address(str(value).split("%", 1)[0])
    return str(getattr(address, "ipv4_mapped", None) or address)


@dataclass(frozen=True)
class PacketKey:
    protocol: int
    local_ip: str
    local_port: int
    remote_ip: str
    remote_port: int


def packet_key(raw: bytes, outbound: bool) -> PacketKey | None:
    """Read ports without interpreting application data or partial fragments."""
    if not raw:
        return None
    version = raw[0] >> 4
    if version == 4:
        if len(raw) < 20:
            return None
        offset = (raw[0] & 15) * 4
        length = int.from_bytes(raw[2:4], "big")
        if offset < 20 or length > len(raw) or length < offset:
            return None
        if int.from_bytes(raw[6:8], "big") & 0x3FFF:
            return None
        protocol = raw[9]
        source = str(ipaddress.ip_address(raw[12:16]))
        destination = str(ipaddress.ip_address(raw[16:20]))
    elif version == 6:
        if len(raw) < 40:
            return None
        length = 40 + int.from_bytes(raw[4:6], "big")
        if length > len(raw):
            return None
        protocol, offset = raw[6], 40
        source = _canonical_ip(ipaddress.ip_address(raw[8:24]))
        destination = _canonical_ip(ipaddress.ip_address(raw[24:40]))
        for _ in range(8):
            if protocol not in {0, 43, 60, 51}:
                break
            if offset + 2 > length:
                return None
            size = (raw[offset + 1] + 1) * 8
            if protocol == 51:
                size = (raw[offset + 1] + 2) * 4
            protocol, offset = raw[offset], offset + size
    else:
        return None
    minimum = {6: 20, 17: 8}.get(protocol)
    if minimum is None or offset + minimum > length:
        return None
    source_port, destination_port = struct.unpack_from("!HH", raw, offset)
    if outbound:
        return PacketKey(protocol, source, source_port, destination, destination_port)
    return PacketKey(protocol, destination, destination_port, source, source_port)


class _Driver:
    """Minimal binding of the public WinDivert 2.2 interface."""

    def __init__(self, directory: Path):
        self.dll = ctypes.WinDLL(str(directory / "WinDivert.dll"), use_last_error=True)
        handle, pointer, uint = ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint
        self.dll.WinDivertOpen.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int16, ctypes.c_uint64]
        self.dll.WinDivertOpen.restype = handle
        self.dll.WinDivertRecv.argtypes = [handle, pointer, uint, ctypes.POINTER(uint), ctypes.POINTER(_Address)]
        self.dll.WinDivertSend.argtypes = [handle, pointer, uint, ctypes.POINTER(uint), ctypes.POINTER(_Address)]
        self.dll.WinDivertShutdown.argtypes = [handle, ctypes.c_int]
        self.dll.WinDivertClose.argtypes = [handle]
        self.dll.WinDivertHelperFormatIPv6Address.argtypes = [ctypes.POINTER(ctypes.c_uint32), pointer, uint]
        self.dll.WinDivertHelperCalcChecksums.argtypes = [pointer, uint, ctypes.POINTER(_Address), ctypes.c_uint64]
        self.network = None
        self.flow = None

    def open_flow(self):
        self.flow = self._open(b"true", 2, 1 | 4)

    def open_network(self):
        self.network = self._open(b"not loopback and (tcp or udp)", 0, 0)

    def _open(self, expression, layer, flags):
        handle = self.dll.WinDivertOpen(expression, layer, 0, flags)
        if handle == ctypes.c_void_p(-1).value or handle is None:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def receive(self):
        buffer = ctypes.create_string_buffer(65575)
        size, address = ctypes.c_uint(), _Address()
        if not self.dll.WinDivertRecv(self.network, buffer, len(buffer), ctypes.byref(size), ctypes.byref(address)):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.raw[:size.value], address

    def receive_flow(self):
        size, address = ctypes.c_uint(), _Address()
        if not self.dll.WinDivertRecv(self.flow, None, 0, ctypes.byref(size), ctypes.byref(address)):
            raise ctypes.WinError(ctypes.get_last_error())
        value = _Flow.from_buffer_copy(address.data)
        local, remote = ctypes.create_string_buffer(64), ctypes.create_string_buffer(64)
        if not self.dll.WinDivertHelperFormatIPv6Address(value.local, local, len(local)):
            raise ValueError("无法解析连接的本地地址")
        if not self.dll.WinDivertHelperFormatIPv6Address(value.remote, remote, len(remote)):
            raise ValueError("无法解析连接的远端地址")
        key = PacketKey(value.protocol, _canonical_ip(local.value.decode("ascii")), value.local_port,
                        _canonical_ip(remote.value.decode("ascii")), value.remote_port)
        return address.event, value.pid, value.endpoint, key

    def send(self, raw, address):
        buffer = ctypes.create_string_buffer(raw, len(raw))
        self.dll.WinDivertHelperCalcChecksums(buffer, len(raw), ctypes.byref(address), 0)
        sent = ctypes.c_uint()
        if not self.dll.WinDivertSend(self.network, buffer, len(raw), ctypes.byref(sent), ctypes.byref(address)):
            raise ctypes.WinError(ctypes.get_last_error())
        if sent.value != len(raw):
            raise OSError("WinDivert 未完整发送数据包")

    def shutdown_receive(self):
        for handle in (self.network, self.flow):
            if handle is not None:
                self.dll.WinDivertShutdown(handle, 1)

    def close(self):
        for name in ("network", "flow"):
            handle = getattr(self, name)
            if handle is not None:
                self.dll.WinDivertClose(handle)
                setattr(self, name, None)


class _Ownership:
    """Prefer live FLOW ownership; accept unambiguous pre-existing sockets."""

    def __init__(self, pid):
        self.pid = pid
        self.lock = threading.Lock()
        self.exact = set()
        self.udp_bindings = set()
        self.flows = OrderedDict()

    def refresh(self, connections):
        exact_owners, udp_owners = {}, {}
        for item in connections:
            if not item.laddr:
                continue
            protocol = 6 if item.type == socket.SOCK_STREAM else 17
            local = (_canonical_ip(item.laddr.ip), int(item.laddr.port))
            if item.raddr:
                key = PacketKey(protocol, *local, _canonical_ip(item.raddr.ip), int(item.raddr.port))
                exact_owners.setdefault(key, set()).add(item.pid)
            if protocol == 17:
                version = ipaddress.ip_address(local[0]).version
                udp_owners.setdefault((version, local[1]), []).append((local[0], item.pid))
        exact = {key for key, owners in exact_owners.items() if owners == {self.pid}}
        bindings = set()
        for (version, port), entries in udp_owners.items():
            if {pid for _, pid in entries} == {self.pid}:
                bindings.update((version, ip, port) for ip, _ in entries)
        with self.lock:
            self.exact, self.udp_bindings = exact, bindings

    def observe(self, event, pid, endpoint, key):
        with self.lock:
            if event == 1:
                self.flows[key] = (pid, endpoint)
            elif event == 2:
                previous = self.flows.get(key)
                if previous is not None and previous != (pid, endpoint):
                    return
                # The tombstone prevents an older table snapshot retaining
                # ownership after a connection closes.
                self.flows[key] = (None, endpoint)
            else:
                return
            self.flows.move_to_end(key)
            if len(self.flows) > 32768:
                self.flows.popitem(last=False)

    def matches(self, key):
        with self.lock:
            observed = self.flows.get(key)
            if observed is not None:
                return observed[0] == self.pid
            if key in self.exact:
                return True
            if key.protocol == 17:
                version = ipaddress.ip_address(key.local_ip).version
                wildcard = "0.0.0.0" if version == 4 else "::"
                return ((version, key.local_ip, key.local_port) in self.udp_bindings or
                        (version, wildcard, key.local_port) in self.udp_bindings)
            return False


def _validated_profile(profile):
    if not isinstance(profile, dict):
        raise ValueError("弱网参数需要是一个配置对象")
    result = {"protocol": profile.get("protocol", "all")}
    if result["protocol"] not in {"all", "tcp", "udp"}:
        raise ValueError("协议需要选择 TCP、UDP 或 TCP + UDP")
    for direction in ("up", "down"):
        values = profile.get(direction, {})
        if not isinstance(values, dict):
            raise ValueError(f"{direction} 需要有效的上下行配置")
        result[direction] = {}
        for key, limit in (("delay_ms", 60000), ("jitter_ms", 60000),
                           ("loss_percent", 100), ("rate_kbps", 10_000_000)):
            try:
                number = float(values.get(key, 0))
            except (TypeError, ValueError) as error:
                raise ValueError(f"{direction}.{key} 需要有效数字") from error
            if not math.isfinite(number) or not 0 <= number <= limit:
                raise ValueError(f"{direction}.{key} 需要在 0 到 {limit} 之间")
            result[direction][key] = number
    peers = profile.get("peers") or []
    if not isinstance(peers, list) or len(peers) > 64:
        raise ValueError("目标 IP 最多填写 64 个 IP 或网段")
    result["peers"] = tuple(ipaddress.ip_network(str(value), strict=False) for value in peers)
    return result


class WindowsBackend:
    """One owned session. close() releases queued packets before the handle."""

    MAX_QUEUE_BYTES = 16 * 1024 * 1024
    MAX_QUEUE_PACKETS = 8192
    MAX_QUEUE_SECONDS = 60

    def __init__(self, config, *, driver_factory=_Driver, process_factory=psutil.Process,
                 connections=None, clock=time.monotonic, rng=None):
        try:
            self.pid = int(config.get("pid") or 0)
        except (ValueError, TypeError) as error:
            raise ValueError("请选择有效的 Windows 进程") from error
        if self.pid <= 0 or self.pid > 0xFFFFFFFF or isinstance(config.get("pid"), bool):
            raise ValueError("请选择有效的 Windows 进程")
        self.directory = RESOURCE_ROOT / "tools" / "windivert" / "x64"
        self._driver_factory, self._process_factory = driver_factory, process_factory
        self._connections = connections or (lambda: psutil.net_connections(kind="inet"))
        self._clock, self._rng = clock, rng or random.Random()
        self._driver = self._process = self._created = None
        self._ownership = _Ownership(self.pid)
        self._profile = _validated_profile({})
        self._condition = threading.Condition()
        self._close_lock = threading.Lock()
        self._stop = threading.Event()
        self._threads = []
        self._queue = []
        self._queued_bytes = self._sequence = 0
        self._next_send = {"up": 0., "down": 0.}
        self._active = False
        self._last_error = ""
        self._counters = {key: 0 for key in ("matched", "delayed", "dropped", "queue_dropped",
                          "sent", "passed", "bytes_up", "bytes_down", "send_errors", "flushed")}

    def probe(self):
        if sys.platform != "win32":
            raise RuntimeError("Windows 弱网控制需要 Windows 64 位系统")
        missing = [name for name in ("WinDivert.dll", "WinDivert64.sys")
                   if not (self.directory / name).is_file()]
        if missing:
            raise RuntimeError("缺少弱网组件 " + "、".join(missing))
        if ctypes.sizeof(ctypes.c_void_p) != 8:
            raise RuntimeError("弱网组件需要使用 64 位 Python")
        if not ctypes.windll.shell32.IsUserAnAdmin():
            raise RuntimeError("请以管理员身份启动 PerfZY 后使用 Windows / Android 弱网")
        process = self._process_factory(self.pid)
        return {"pid": self.pid, "name": process.name(), "created": process.create_time(),
                "scope": "所选 Windows 进程的 IPv4 / IPv6 TCP、UDP", "ready": True,
                "note": "未能确认归属的数据包会放行；作用范围不包含子进程和本机回环。"}

    def open(self):
        if self._active or self._driver is not None:
            raise RuntimeError("弱网控制已经运行")
        self.probe()
        self._process = self._process_factory(self.pid)
        self._created = self._process.create_time()
        self._stop.clear()
        self._last_error = ""
        self._driver = self._driver_factory(self.directory)
        try:
            self._driver.open_flow()
            self._ownership.refresh(self._connections())
            self._assert_process()
            self._driver.open_network()
            self._active = True
            methods = (("receive", self._receive), ("send", self._send_queued),
                       ("flows", self._receive_flows), ("identity", self._watch_process))
            self._threads = [threading.Thread(target=method, name=f"PerfZY-Net-{name}", daemon=True)
                             for name, method in methods]
            # An immediate driver failure can request recovery from the first
            # receive thread. Finish starting the owned thread set first.
            with self._close_lock:
                for thread in self._threads:
                    thread.start()
        except Exception:
            self.close()
            raise

    def _assert_process(self):
        if not self._process.is_running() or self._process.create_time() != self._created:
            raise RuntimeError("目标进程已退出或发生重启，弱网控制已结束")

    def apply(self, profile):
        value = _validated_profile(profile)
        with self._condition:
            if not self._active or self._stop.is_set():
                raise RuntimeError(self._last_error or "弱网控制尚未启动")
            self._profile = value
            self._next_send = {"up": 0., "down": 0.}
            self._queue = [(0., sequence, raw, address) for _, sequence, raw, address in self._queue]
            heapq.heapify(self._queue)
            self._condition.notify_all()

    def _receive(self):
        held = None
        try:
            while True:
                held = self._driver.receive()
                raw, address = held
                if self._stop.is_set():
                    self._send_packet(raw, address)
                else:
                    self._handle_packet(raw, address)
                held = None
        except Exception as error:
            if held is not None:
                try:
                    self._send_packet(*held)
                except Exception:
                    pass
            if not self._stop.is_set():
                self._fail(error)

    def _handle_packet(self, raw, address):
        key = packet_key(raw, address.outbound)
        if key is None or not self._ownership.matches(key):
            self._send_packet(raw, address, passed=True)
            return
        immediate = False
        with self._condition:
            profile = self._profile
            protocol = {6: "tcp", 17: "udp"}[key.protocol]
            peer_matches = (not profile["peers"] or any(
                ipaddress.ip_address(key.remote_ip) in network for network in profile["peers"]))
            if profile["protocol"] not in {"all", protocol} or not peer_matches:
                immediate = True
            else:
                direction = "up" if address.outbound else "down"
                settings = profile[direction]
                self._counters["matched"] += 1
                self._counters[f"bytes_{direction}"] += len(raw)
                if self._rng.random() * 100 < settings["loss_percent"]:
                    self._counters["dropped"] += 1
                    return
                now = self._clock()
                delay = max(0., settings["delay_ms"] + self._rng.uniform(
                    -settings["jitter_ms"], settings["jitter_ms"])) / 1000
                rate = settings["rate_kbps"]
                depart = now
                if rate:
                    depart = max(now, self._next_send[direction]) + len(raw) * 8 / (rate * 1000)
                due = depart + delay
                if due <= now:
                    immediate = True
                elif (len(self._queue) >= self.MAX_QUEUE_PACKETS or
                      self._queued_bytes + len(raw) > self.MAX_QUEUE_BYTES or
                      due - now > self.MAX_QUEUE_SECONDS):
                    self._counters["queue_dropped"] += 1
                    self._counters["dropped"] += 1
                    return
                else:
                    self._next_send[direction] = depart
                    self._sequence += 1
                    heapq.heappush(self._queue, (due, self._sequence, raw, address))
                    self._queued_bytes += len(raw)
                    self._counters["delayed"] += 1
                    self._condition.notify_all()
        if immediate:
            self._send_packet(raw, address)

    def _send_packet(self, raw, address, *, passed=False):
        try:
            self._driver.send(raw, address)
        except Exception:
            with self._condition:
                self._counters["send_errors"] += 1
            raise
        with self._condition:
            self._counters["passed" if passed else "sent"] += 1

    def _send_queued(self):
        try:
            while True:
                with self._condition:
                    if not self._queue:
                        if self._stop.is_set():
                            return
                        self._condition.wait(.2)
                        continue
                    due, _, raw, address = self._queue[0]
                    wait = due - self._clock()
                    if wait > 0 and not self._stop.is_set():
                        self._condition.wait(min(wait, .2))
                        continue
                    heapq.heappop(self._queue)
                    self._queued_bytes -= len(raw)
                    if self._stop.is_set() or due == 0:
                        self._counters["flushed"] += 1
                self._send_packet(raw, address)
        except Exception as error:
            self._fail(error)

    def _receive_flows(self):
        try:
            while not self._stop.is_set():
                event, pid, endpoint, key = self._driver.receive_flow()
                self._ownership.observe(event, pid, endpoint, key)
        except Exception as error:
            if not self._stop.is_set():
                self._fail(error)

    def _watch_process(self):
        try:
            while not self._stop.wait(.5):
                self._assert_process()
                self._ownership.refresh(self._connections())
        except Exception as error:
            self._fail(error)

    def _fail(self, error):
        with self._condition:
            first = not self._last_error
            if first:
                self._last_error = f"弱网控制已停止：{error}"
            self._stop.set()
            self._condition.notify_all()
        if first:
            threading.Thread(target=self.close, name="PerfZY-Net-Restore", daemon=True).start()

    def snapshot(self):
        with self._condition:
            return {**self._counters, "pid": self.pid, "active": self._active and not self._stop.is_set(),
                    "queue_size": len(self._queue), "queue_bytes": self._queued_bytes,
                    "last_error": self._last_error, "scope": "所选进程 TCP / UDP",
                    "effective": bool(self._counters["matched"]),
                    "status": "已匹配目标流量" if self._counters["matched"] else "等待目标网络流量"}

    def close(self):
        with self._close_lock:
            self._stop.set()
            driver = self._driver
            if driver is None:
                return
            driver.shutdown_receive()
            with self._condition:
                self._condition.notify_all()
            for thread in self._threads:
                if thread is not threading.current_thread() and thread.ident is not None:
                    thread.join(timeout=3)
            with self._condition:
                remaining, self._queue = self._queue, []
                self._queued_bytes = 0
            for _, _, raw, address in sorted(remaining):
                try:
                    self._send_packet(raw, address)
                    self._counters["flushed"] += 1
                except Exception as error:
                    self._last_error = self._last_error or f"恢复发送失败：{error}"
            driver.close()
            self._driver = None
            self._threads = []
            self._active = False
