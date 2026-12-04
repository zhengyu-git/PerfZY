"""Receive Unreal's native Trace stream from a selected local process."""
from __future__ import annotations

from pathlib import Path
import socket
from threading import Event
import time

import psutil

from ..domain.models import Target


_HOST = "127.0.0.1"
_TRACE_PORT = 1981
_CONTROL_PORT = 1985
_POLL_SECONDS = 0.2


def _target_control(target: Target) -> tuple[psutil.Process, int]:
    if not target.process_id:
        raise RuntimeError("请先选择正在运行的 UE 游戏进程。")
    process = psutil.Process(target.process_id)
    listeners = {row.laddr.port for row in process.net_connections(kind="tcp4")
                 if row.status == psutil.CONN_LISTEN and row.laddr.ip in {_HOST, "0.0.0.0"}}
    if _CONTROL_PORT in listeners:
        return process, _CONTROL_PORT

    # UE 5 selects a port in this range when the standard control port is taken.
    alternate = [port for port in listeners if 0x8000 <= port <= 0x9FFF]
    if len(alternate) == 1 and any(
        row.status == psutil.CONN_LISTEN and row.laddr.port == _CONTROL_PORT
        and row.laddr.ip in {_HOST, "0.0.0.0"}
        for row in psutil.net_connections(kind="tcp4")
    ):
        return process, alternate[0]
    raise RuntimeError("找不到所选进程的 UE Trace 控制端口。请选择启用了 UE Trace 的 UE5 游戏进程。")


def _accept_trace(listener: socket.socket, process: psutil.Process, stop: Event) -> socket.socket:
    deadline = time.monotonic() + 7
    while not stop.is_set() and time.monotonic() < deadline:
        try:
            connection, peer = listener.accept()
        except TimeoutError:
            if not process.is_running():
                raise RuntimeError("目标游戏进程已退出。")
            continue
        try:
            local = connection.getsockname()
            if any(row.laddr == peer and row.raddr == local and row.status == psutil.CONN_ESTABLISHED
                   for row in process.net_connections(kind="tcp4")):
                return connection
        except BaseException:
            connection.close()
            raise
        connection.close()
    raise RuntimeError("没有收到所选进程的 UE Trace。请结束游戏中已有的 Trace 后重试。")


def _read_header(connection: socket.socket, stop: Event) -> bytes:
    # The recorder stores the stream as sent, including its magic and transport header.
    deadline = time.monotonic() + 4

    def read(size: int) -> bytes:
        data = bytearray()
        while len(data) < size and not stop.is_set() and time.monotonic() < deadline:
            try:
                chunk = connection.recv(size - len(data))
            except TimeoutError:
                continue
            if not chunk:
                break
            data.extend(chunk)
        if len(data) != size:
            raise RuntimeError("游戏没有发出完整的 UE Trace 文件头。请确认游戏未在录制其他 Trace。")
        return bytes(data)

    magic = read(4)
    if magic == b"2CRT":
        metadata_size = read(2)
        return magic + metadata_size + read(int.from_bytes(metadata_size, "little") + 2)
    if magic == b"ECRT":
        return magic + read(2)
    raise RuntimeError("所选进程返回了无法识别的 UE Trace 文件头。")


def _trace_control_port(header: bytes) -> int | None:
    if not header.startswith(b"2CRT"):
        return None
    metadata = memoryview(header)[6:-2]
    while len(metadata) >= 2:
        size, field = metadata[:2]
        if field == 0 and size == 2 and len(metadata) >= 4:
            return int.from_bytes(metadata[2:4], "little")
        metadata = metadata[2 + size:]
    return None


def _drain(connection: socket.socket, stream, deadline: float, stop: Event | None = None) -> bool:
    # Make incremental data visible to the local TraceServices reader, including frame-only captures.
    next_flush = time.monotonic()
    while (stop is None or not stop.is_set()) and time.monotonic() < deadline:
        try:
            chunk = connection.recv(256 * 1024)
        except TimeoutError:
            continue
        if not chunk:
            return True
        stream.write(chunk)
        now = time.monotonic()
        if now >= next_flush:
            stream.flush()
            next_flush = now + .25
    return False


def _record(connection: socket.socket, control: socket.socket, destination: Path,
            duration: int, stop: Event, status) -> dict:
    connection.settimeout(_POLL_SECONDS)
    header = _read_header(connection, stop)
    port = control.getpeername()[1]
    announced_port = _trace_control_port(header)
    if announced_port != port and (announced_port is not None or port != _CONTROL_PORT):
        raise RuntimeError("游戏发回的 Trace 控制端口与当前连接不一致。")
    started = time.monotonic()
    closed = stop_sent = False
    note = ""
    try:
        with destination.open("xb") as stream:
            stream.write(header)
            status("recording", "正在接收所选进程的 UE Trace。")
            closed = _drain(connection, stream, started + duration, stop)
            elapsed = time.monotonic() - started
            status("saving", "正在保存 Unreal 跟踪…")
            if closed:
                note = "游戏提前结束了 Trace 连接，已保存收到的数据。"
            else:
                control.sendall(b"Stop\n")
                stop_sent = True
                if not _drain(connection, stream, time.monotonic() + 4):
                    note = "游戏未在保存时确认停止，已保留收到的数据，末尾可能不完整。"
            if stream.tell() == len(header):
                raise RuntimeError("游戏建立了 Trace 连接，但没有发送跟踪事件。")
    finally:
        if not (closed or stop_sent):
            try:
                control.sendall(b"Stop\n")
            except OSError:
                pass
    return {"duration": round(elapsed, 2), "note": note}


def capture_windows_unreal(target: Target, destination: Path, duration: int, stop: Event, status) -> dict:
    try:
        process, port = _target_control(target)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                listener.bind((_HOST, _TRACE_PORT))
            except OSError as error:
                raise RuntimeError(
                    "无法监听本机 UE Trace 端口 1981。若 Unreal Trace Server 正在使用该端口，"
                    "请在结束现有录制后退出它，或用 Insights 录制后导入 .utrace。"
                ) from error
            listener.listen(4)
            listener.settimeout(_POLL_SECONDS)
            with socket.create_connection((_HOST, port), timeout=2) as control:
                # Recheck the accepted control connection before sending commands.
                peer = control.getsockname()
                if not any(row.laddr == (_HOST, port) and row.raddr == peer
                           and row.status == psutil.CONN_ESTABLISHED
                           for row in process.net_connections(kind="tcp4")):
                    raise RuntimeError("UE Trace 控制端口与所选游戏进程不匹配，请刷新进程列表。")
                status("starting", "正在等待所选游戏进程连接 UE Trace…")
                control.sendall(b"SendTo 127.0.0.1\n")
                with _accept_trace(listener, process, stop) as connection:
                    details = _record(connection, control, destination, duration, stop, status)
                return {"pid": process.pid, **details}
    except psutil.NoSuchProcess as error:
        raise RuntimeError("目标游戏进程已退出，请刷新应用列表。") from error
    except psutil.AccessDenied as error:
        raise RuntimeError("无法读取目标进程的连接。请让 PerfZY 和游戏用相同的用户权限运行。") from error
    except OSError as error:
        raise RuntimeError(f"UE Trace 连接或保存失败。{error}") from error
