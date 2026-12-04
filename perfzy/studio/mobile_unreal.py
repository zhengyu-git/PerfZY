"""Receive a UE development build's own stream over USB reverse or a selected Wi-Fi interface."""
from __future__ import annotations

from ipaddress import IPv4Address
from contextlib import contextmanager, nullcontext
from pathlib import Path
import socket
import time
from threading import Event, Thread

from .unreal_trace import _drain, _read_header, _trace_control_port


def _listener(address, port):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((address, port))
        listener.listen(2)
        listener.settimeout(0.25)
        return listener
    except BaseException:
        listener.close()
        raise


def _receive(listener, expected_peer, destination, duration, stop, status, stop_game, while_recording=None):
    until = time.monotonic() + 60
    while not stop.is_set() and time.monotonic() < until:
        try:
            connection, peer = listener.accept()
        except TimeoutError:
            continue
        if peer[0] != expected_peer:
            connection.close()
            continue
        with connection:
            connection.settimeout(0.25)
            header = _read_header(connection, stop)
            with destination.open("xb") as output:
                output.write(header)
                started = time.monotonic()
                status("recording", "正在接收游戏发出的 UE 引擎跟踪。")
                closed = False
                note = ""
                try:
                    with (while_recording() if while_recording else nullcontext()):
                        closed = _drain(connection, output, started + duration, stop)
                finally:
                    elapsed = time.monotonic() - started
                    if not closed:
                        status("saving", "正在结束跟踪并保存剩余事件…")
                        try:
                            stop_game(header)
                        except (OSError, RuntimeError) as error:
                            note = f"游戏未确认停止，最后一段可能不完整。{error}"
                        if not _drain(connection, output, time.monotonic() + 4) and not note:
                            note = "游戏未在保存时关闭连接，最后一段可能不完整。"
                if output.tell() <= len(header):
                    raise RuntimeError("UE 已连接，但没有发送任何跟踪事件。")
            return {"duration": round(elapsed, 3), "note": note}
    raise RuntimeError("已取消等待。" if stop.is_set() else "60 秒内没有收到游戏的 UE Trace。请核对开发包、网络和 Trace 配置。")


def _channels(options):
    channels = ["cpu", "frame"] if options.get("cpu_events", True) else ["frame"]
    if options.get("system_tracks"):
        channels.extend(["ContextSwitch", "StackSampling"])
    if options.get("screenshots"):
        channels.append("Screenshot")
    return ",".join(channels)


def capture_android_unreal(adb, serial, package, destination, duration, stop, status, options, run):
    transport = [adb, "-s", serial]
    channels = _channels(options)

    def game(command):
        # adb shell joins its arguments on the device; quote the space-containing console command.
        run([*transport, "shell", "am", "broadcast", "-a", "android.intent.action.RUN", "-p", package,
             "-e", "cmd", "'" + command + "'"], timeout=8)

    shot_errors = []

    @contextmanager
    def screenshots():
        finish = Event()
        def request_shots():
            until = time.monotonic()
            while not finish.is_set():
                try:
                    game("Trace.Screenshot")
                except (OSError, RuntimeError) as error:
                    shot_errors.append(str(error))
                    return
                until = max(until + 2, time.monotonic())
                if finish.wait(max(0, until-time.monotonic())):
                    return
        worker = Thread(target=request_shots, name="PerfZY-EngineScreens", daemon=True)
        worker.start()
        try:
            yield
        finally:
            finish.set()
            worker.join()

    with _listener("127.0.0.1", 0) as listener:
        host_port = listener.getsockname()[1]
        # Never replace an ADB mapping belonging to another recorder.
        run([*transport, "reverse", "--no-rebind", "tcp:1981", f"tcp:{host_port}"], timeout=6)
        cleanup_note = ""
        try:
            status("waiting", "已准备 USB UE Trace，正在等待所选游戏响应。")
            game("Trace.Send 127.0.0.1 " + channels)
            result = _receive(listener, "127.0.0.1", destination, duration, stop, status, lambda _: game("Trace.Stop"),
                              screenshots if options.get("screenshots") else None)
            if shot_errors:
                result["note"] = (result["note"] + " 游戏截图请求失败：" + shot_errors[0]).strip()
        finally:
            try:
                mappings = run([*transport, "reverse", "--list"], timeout=6).splitlines()
                if any(line.split()[-2:] == [b"tcp:1981", f"tcp:{host_port}".encode()] for line in mappings):
                    run([*transport, "reverse", "--remove", "tcp:1981"], timeout=6)
            except (RuntimeError, OSError):
                cleanup_note = "USB 连接已中断，未确认本次端口映射已释放。"
        result["note"] = " ".join(filter(None, (result["note"], cleanup_note)))
        return result


def capture_ios_unreal(peer, destination: Path, duration, stop, status, options):
    try:
        address = IPv4Address(peer)
    except ValueError as error:
        raise ValueError("请输入这台 iPhone 或 iPad 的 Wi-Fi IPv4 地址。") from error
    if address.is_unspecified or address.is_loopback or address.is_multicast or address.is_reserved:
        raise ValueError("请选择测试设备在当前 Wi-Fi 上的单播 IPv4 地址。")
    peer = str(address)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect((peer, 1981))
        local = route.getsockname()[0]
    if local == peer:
        raise ValueError("这里应填写手机的 Wi-Fi 地址。")
    channels = _channels(options)

    def stop_game(header):
        # Only the known UE control port or a UE alternate announced by this stream.
        port = _trace_control_port(header) or 1985
        if port != 1985 and not 0x8000 <= port <= 0x9fff:
            raise RuntimeError("该 Trace 未声明可识别的控制端口。可在游戏内执行 Trace.Stop。")
        with socket.create_connection((peer, port), timeout=2) as control:
            control.sendall(b"Stop\n")

    with _listener(local, 1981) as listener:
        status("waiting", f"在所选游戏的控制台输入 Trace.Send {local} {channels}；也可启动已配置 tracehost 的测试包。等待 60 秒。")
        result = _receive(listener, peer, destination, duration, stop, status, stop_game)
    attribution = "按输入的设备 Wi-Fi 地址接收；应用由操作人从游戏内发起，未校验包标识。"
    result["note"] = " ".join(part for part in (result["note"], attribution) if part)
    return result

