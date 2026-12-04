"""Short local profiler captures with their original data and scope."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import locale
from pathlib import Path
import re
import shutil
import subprocess
import time
from uuid import uuid4

from ..domain.models import Device, Platform, Target
from ..domain.validation import MAX_FRAME_TIME_MS
from ..runtime_paths import find_tool
from .storage import number, read_json, write_json
from .unreal_trace import capture_windows_unreal
from .mobile_unreal import capture_android_unreal, capture_ios_unreal
from .systrace import capture_atrace


@dataclass(frozen=True, slots=True)
class TraceMode:
    platform: Platform | None
    title: str
    filename: str
    detail: str


TRACE_MODES = {
    "windows_unreal": TraceMode(Platform.WINDOWS, "Unreal 引擎分析", "engine.utrace",
                                "先运行启用了 UE Trace 的 Development/Test 包，再选择游戏进程。启动参数决定可录制的引擎通道。"),
    "android_unreal": TraceMode(Platform.ANDROID, "Unreal 引擎分析", "engine.utrace",
                                "运行 UE Development/Test 包，通过 ADB 连接所选应用的 UE Trace。命名事件取决于游戏设置。"),
    "android_unity": TraceMode(Platform.ANDROID, "Unity 引擎分析 · Player", "engine.pzyunity",
                               "Unity Profiler 先连接 Android Development Player。安装 tools/unity 内两份编辑器脚本后可配对录制。"),
    "android_systrace": TraceMode(Platform.ANDROID, "Systrace · 系统与线程", "system.atrace",
                                  "Android 5.0 起，USB 连接。记录线程调度、各核频率及应用提供的标记，可导出离线分析报告。"),
    "android_system": TraceMode(Platform.ANDROID, "系统时间线 · Perfetto", "system.perfetto-trace",
                                "记录整机线程调度、频率和图形事件，并请求目标应用的可用标记。到时自动保存。"),
    "android_cpu": TraceMode(Platform.ANDROID, "CPU 函数与调用栈 · Simpleperf", "perf.data",
                             "需要手机提供 Simpleperf，且目标应用允许调试或 shell 性能分析。到时自动保存。"),
    "ios_frames": TraceMode(Platform.IOS, "逐帧与进程资源 · Instruments", "frames.json",
                            "查看真实帧间隔、附近的应用 CPU 和 Footprint。帧事件来自设备，按目标应用活动状态筛选。"),
    "ios_unreal": TraceMode(Platform.IOS, "Unreal 引擎分析 · Wi-Fi", "engine.utrace",
                            "电脑和手机连接同一 Wi-Fi。填写手机 IPv4，开始后在目标开发包中发起 UE Trace。"),
    "ios_unity": TraceMode(Platform.IOS, "Unity 引擎分析 · Player", "engine.pzyunity",
                           "Unity Profiler 先连接 iOS Development Player。安装 tools/unity 内两份编辑器脚本后可配对录制。"),
    "unity": TraceMode(None, "Unity 引擎分析 · Profiler 记录", "engine.pzyunity",
                       "读取 Unity Profiler 实际录制的 CPU 帧、线程和嵌套事件。"),
    "unreal": TraceMode(None, "UE 引擎跟踪 · Unreal Insights", "engine.utrace",
                        "导入游戏实际生成的 .utrace。能看到哪些线程、计时器和计数器取决于该文件记录的通道。"),
    # Keep the original output paths for sessions saved by earlier versions.
    "windows_cpu": TraceMode(None, "CPU 采样与调度 · WPR", "system.etl", ""),
    "windows_gpu": TraceMode(None, "GPU 活动与 CPU · WPR", "system.etl", ""),
}

_IDENTIFIER = re.compile(r"[0-9a-f]{32}")
_ANDROID_SERIAL = re.compile(r"[A-Za-z0-9_.:%\[\]-]+")
_ANDROID_PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
_IOS_METRICS = frozenset({"fps", "app_cpu", "ios_physical_footprint", "display_frame_time",
                          "display_jank", "display_big_jank", "ios_context_switches", "ios_interrupt_wakeups"})
_ANDROID_PERMISSION_HINT = "Simpleperf 需要 debuggable 或允许 shell 性能分析的应用。"


def _run(command: list[str], *, timeout: float, stdout=None) -> bytes:
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE,
            stdout=subprocess.PIPE if stdout is None else stdout, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"{Path(command[0]).stem} 超时，请检查设备和采集工具状态。") from error
    if result.returncode:
        output = result.stderr or result.stdout or b""
        encoding = "utf-16" if output.startswith((b"\xff\xfe", b"\xfe\xff")) else locale.getpreferredencoding(False)
        message = output.decode(encoding, errors="replace").strip()[-600:]
        raise RuntimeError(f"{Path(command[0]).stem} 退出码 {result.returncode}。{message}")
    return result.stdout or b""


def _require_output(path: Path) -> int:
    if not path.is_file() or not path.stat().st_size:
        raise RuntimeError("采集工具没有生成有效文件。")
    return path.stat().st_size


def _capture_android(mode: str, device: Device, target: Target, destination: Path,
                     duration: int, stop, status, options) -> dict:
    adb = find_tool("adb")
    if not adb:
        raise RuntimeError("找不到 ADB，请安装 Android SDK Platform-Tools。")
    serial = device.id.partition(":")[2]
    package = target.id.rsplit(":", 1)[-1]
    if not _ANDROID_SERIAL.fullmatch(serial) or not _ANDROID_PACKAGE.fullmatch(package):
        raise ValueError("设备或包名无效，请重新选择。")
    transport = [adb, "-s", serial]
    shell = [*transport, "shell", "-T"]
    try:
        pids = _run([*shell, "pidof", package], timeout=8)
    except RuntimeError as error:
        if mode != "android_systrace":
            raise RuntimeError(f"无法确认目标应用正在运行。请打开应用并检查 ADB 连接。\n{error}") from error
        # Android 5 predates the standard toybox pidof applet.
        rows = _run([*shell, "ps"], timeout=8).splitlines()
        columns = rows[0].split() if rows else []
        if b"PID" not in columns:
            raise RuntimeError("无法从 Android 进程列表确认应用。") from error
        column = columns.index(b"PID")
        pids = b" ".join(parts[column] for line in rows[1:] if len(parts := line.split()) > column
                         and parts[-1].decode(errors="replace") == package and parts[column].isdigit())
    if not pids.strip():
        raise RuntimeError("目标应用尚未运行，请先在手机上打开。")
    if mode == "android_unreal":
        return capture_android_unreal(adb, serial, package, destination, duration, stop, status,
                                      options, _run)
    if mode == "android_systrace":
        import hashlib
        import tempfile
        from ..storage.record_overwrite import _lock

        # atrace shares one device buffer. Serialize PerfZY's GUI and CLI recorders for this phone.
        slot = Path(tempfile.gettempdir()) / "perfzy-atrace" / hashlib.sha256(serial.encode()).hexdigest()
        try:
            with _lock(slot):
                result = capture_atrace(adb, serial, package, destination, duration, _run, stop, status)
        except BlockingIOError as error:
            raise RuntimeError("这台设备正在由另一个 PerfZY 实例录制 Systrace。") from error
        result["pids"] = [pid.decode("ascii") for pid in pids.split() if pid.isdigit()]
        return result
    status("recording", f"正在录制 {duration} 秒，到时自动保存。")
    if mode == "android_system":
        with destination.open("wb") as stream:
            _run([*shell, "perfetto", "--time", f"{duration}s", "--buffer", "32mb", "--out", "-",
                  "--app", package, "sched", "freq", "idle", "gfx", "view", "am", "wm"],
                 stdout=stream, timeout=duration + 15)
        with destination.open("rb") as stream:
            # Trace.packet is field 1, length delimited. Reject shell text or an empty stream.
            if stream.read(1) != b"\x0a":
                raise RuntimeError("Perfetto 没有返回二进制跟踪。请检查设备上的 Perfetto 和 ADB 连接。")
        return {"planned_seconds": duration}

    remote = "/data/local/tmp/perfzy-" + destination.parent.name + ".data"
    report = destination.with_name("hotspots.txt")
    note = ""
    frequency = options.get("frequency", 1000)
    unwind = options.get("unwind", "fp")
    if not isinstance(frequency, int) or not 1 <= frequency <= 10000 or unwind not in {"fp", "dwarf"}:
        raise ValueError("请选择有效的采样频率及 FP 或 DWARF 回溯。")
    symbols = options.get("symbols")
    host_simpleperf = find_tool("simpleperf") if symbols else None
    if symbols and (not Path(symbols).is_dir() or not host_simpleperf):
        raise ValueError("使用本地调试符号需要有效的符号目录和主机版 Android NDK simpleperf（PATH）。")
    try:
        try:
            _run([*shell, "simpleperf", "record", "--app", package, "-e", "task-clock:u",
                  "-f", str(frequency), "--call-graph", unwind, "--duration", str(duration), "-o", remote],
                 timeout=duration + 20)
        except RuntimeError as error:
            raise RuntimeError(f"{_ANDROID_PERMISSION_HINT}\n{error}") from error
        status("saving", "正在拉取采样文件并生成调用栈摘要…")
        _run([*transport, "pull", remote, str(destination)], timeout=30)
        _require_output(destination)
        try:
            with report.open("wb") as stream:
                command = ([host_simpleperf, "report", "-i", str(destination), "--symfs", symbols]
                           if symbols else [*shell, "simpleperf", "report", "-i", remote])
                _run([*command, "-g", "--sort", "comm,tid,dso,symbol"], stdout=stream, timeout=25)
            _require_output(report)
        except (OSError, RuntimeError) as error:
            report.unlink(missing_ok=True)
            note = f"采样文件已保存，设备未生成文本报告。{error}"
    finally:
        try:
            _run([*shell, "rm", "-f", remote], timeout=8)
        except (OSError, RuntimeError):
            pass
    return {"planned_seconds": duration, "frequency_hz": frequency, "unwind": unwind, "note": note}


def _capture_ios(device: Device, target: Target, destination: Path, duration: int, stop, status, screenshots=False,
                 publish=None) -> dict:
    from ..collectors.ios import IOSCollector

    collector = IOSCollector()
    samples, frames = [], []
    sampler = None
    recent_frame = None
    try:
        collector.start(device, target, _IOS_METRICS)
        started = time.monotonic()
        if screenshots:
            from ..capture.ios import capture_ios
            from .trace_screenshots import ScreenshotSampler

            sampler = ScreenshotSampler(lambda image: capture_ios(device.id.partition(":")[2], image), started,
                                        lambda: recent_frame is not None and time.monotonic() - recent_frame <= 2)
            sampler.start()
        status("recording", "正在采集 Instruments 逐帧数据与进程资源。")
        while not stop.wait(min(1.0, max(0.0, duration - (time.monotonic() - started)))):
            seconds = time.monotonic() - started
            sample = collector.sample(seconds)
            values = {key: value for key, raw in sample.values.items()
                      if key in _IOS_METRICS and key not in sample.held_keys and (value := number(raw)) is not None}
            if values:
                samples.append({"elapsed": round(seconds, 4), "values": values,
                                "observed": {key: sample.observed_elapsed[key] for key in values
                                             if key in sample.observed_elapsed}})
            for raw in sample.frames:
                cost, timestamp = number(raw.get("frame_ms")), number(raw.get("x"))
                if cost is not None and 0 < cost <= MAX_FRAME_TIME_MS and timestamp is not None and timestamp >= 0:
                    frames.append({"elapsed": round(timestamp, 4), "frame_ms": round(cost, 4)})
                    recent_frame = time.monotonic()
            if publish and frames:
                publish({"frames": [[row["elapsed"]*1000-row["frame_ms"], row["frame_ms"]] for row in frames[-120:]],
                         "source": "iOS 显示帧间隔", "names": [], "watched": []})
            if seconds >= duration:
                break
        elapsed = time.monotonic() - started
        source = collector.diagnostics()
    finally:
        if sampler:
            sampler.request_stop()
        try:
            collector.stop()
        finally:
            if sampler:
                sampler.join()
    if not (samples or frames):
        raise RuntimeError("这次没有收到数据。请保持 iPhone 解锁和目标应用在前台。")
    hotspots = []
    for frame in sorted((row for row in frames if row["frame_ms"] >= 50),
                        key=lambda row: row["frame_ms"], reverse=True)[:20]:
        nearest = min(samples, key=lambda row: abs(frame["elapsed"] - row["elapsed"]), default=None)
        nearby = nearest["values"] if nearest and abs(nearest["elapsed"] - frame["elapsed"]) <= 1.5 else {}
        hotspots.append({**frame, "cpu": nearby.get("app_cpu"), "footprint": nearby.get("ios_physical_footprint")})
    note = ""
    if not frames:
        note = str(source.get("frame_trace_error") or "本次未收到有效逐帧事件，已保存实测的进程资源。")
    if sampler and sampler.error:
        note = " ".join(filter(None, (note, sampler.error)))
    write_json(destination, {"samples": samples, "frames": frames, "long_frames": hotspots,
                             "screenshots": sampler.shots if sampler else [],
                             "sources": source.get("metric_sources", {}), "note": note})
    return {"duration": round(elapsed, 2), "frames": len(frames), "samples": len(samples),
            "hotspots": hotspots, "note": note}


def _create_record(root: Path, mode: str, device: Device | None, target: Target | None, produce) -> dict:
    profile = TRACE_MODES[mode]
    identity = uuid4().hex
    directory = root / identity
    directory.mkdir(parents=True, exist_ok=False)
    destination = directory / profile.filename
    started = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        details = produce(destination)
        metadata = {
            "id": identity, "mode": mode, "title": profile.title, "started": started,
            "device": device.name if device else "", "target": target.name if target else "",
            "platform": device.platform.value if device else "", "bytes": _require_output(destination),
            **details,
        }
        write_json(directory / "profile.json", metadata)
        return metadata
    except BaseException:
        for path in (destination, destination.with_suffix(destination.suffix + ".tmp"),
                     directory / "hotspots.txt", directory / "profile.json.tmp"):
            path.unlink(missing_ok=True)
        try:
            directory.rmdir()
        except OSError:
            pass
        raise


def capture_trace(root: Path, mode: str, device: Device, target: Target, duration: int, stop, status, options=None) -> dict:
    if mode not in TRACE_MODES or TRACE_MODES[mode].platform is not device.platform or target.device_id != device.id:
        raise ValueError("此采集方式与当前设备或应用不匹配。")
    if type(duration) is not int or duration < 1:
        raise ValueError("请填写大于零的整秒录制时长。")
    options = dict(options or {})

    def capture(destination):
        if mode.endswith("_unity"):
            from .unity_trace import capture_unity

            return capture_unity(device, target, destination, duration, stop, status, options)
        if mode == "windows_unreal":
            return capture_windows_unreal(target, destination, duration, stop, status)
        if device.platform is Platform.ANDROID:
            return _capture_android(mode, device, target, destination, duration, stop, status, options)
        if mode == "ios_unreal":
            return capture_ios_unreal(options.get("device_ip", ""), destination, duration, stop, status, options)
        return _capture_ios(device, target, destination, duration, stop, status,
                            options.get("screenshots", False), options.get("_publish"))

    def produce(destination):
        if mode.endswith("_unreal") and options.get("_publish"):
            from .ue_report import preview_while_recording

            with preview_while_recording(destination, options):
                result = capture(destination)
        else:
            result = capture(destination)
        if options.get("_overview_range"):
            selected = options["_overview_range"]()
            if selected:
                result["overview_range_ms"] = list(selected)
        return result

    return _create_record(root, mode, device, target, produce)


def import_unreal(root: Path, source: Path) -> dict:
    if source.suffix.casefold() != ".utrace" or not source.is_file():
        raise ValueError("请选择 .utrace 文件。")
    return _import_file(root, source, "unreal")


def import_unity(root: Path, source: Path) -> dict:
    if source.suffix.casefold() != ".pzyunity" or not source.is_file():
        raise ValueError("请选择 Unity Profiler 导出的 .pzyunity 文件。")
    with source.open("rb") as stream:
        if stream.readline(100).strip() != b"PerfZY Unity Profiler 1":
            raise ValueError("该文件不是 PerfZY Unity Profiler 记录。")
    return _import_file(root, source, "unity")


def import_ios_frames(root: Path, source: Path) -> dict:
    from .deep_report import Timeline, _read_ios

    if source.suffix.casefold() != ".json" or not source.is_file():
        raise ValueError("请选择 iOS 录制目录内的 frames.json。")
    timeline = Timeline()
    try:
        details = _read_ios(source, timeline)
    except (TypeError, AttributeError, ValueError) as error:
        raise ValueError("无法识别这份 iOS 帧记录，请选择录制目录内的 frames.json。") from error
    if not (timeline.frames or any(timeline.metrics.values())):
        raise ValueError("这份 iOS 文件没有可查看的帧或资源采样。")
    return _import_file(root, source, "ios_frames", details)


def import_perfetto(root: Path, source: Path) -> dict:
    if source.suffix.casefold() not in {".perfetto-trace", ".pftrace"} or not source.is_file():
        raise ValueError("请选择 .perfetto-trace 或 .pftrace 文件。")
    with source.open("rb") as stream:
        if stream.read(1) != b"\x0a":
            raise ValueError("无法识别这份 Perfetto 二进制跟踪文件。")
    return _import_file(root, source, "android_system")


def import_atrace(root: Path, source: Path) -> dict:
    if source.suffix.casefold() not in {".atrace", ".systrace"} or not source.is_file():
        raise ValueError("请选择 Android 的 .atrace 或 .systrace 文本记录。")
    with source.open("rb") as stream:
        if not any(b"sched_switch:" in line for line in stream):
            raise ValueError("此文件缺少可识别的 Android 线程调度事件。")
    return _import_file(root, source, "android_systrace")


def _import_file(root, source, mode, details=None):

    def produce(destination):
        before = source.stat()
        shutil.copyfile(source, destination)
        after = source.stat()
        if (before.st_size != destination.stat().st_size or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns):
            raise RuntimeError("跟踪文件仍在写入，请结束录制后重新导入。")
        return {"original_name": source.name, **(details or {})}

    return _create_record(root, mode, None, None, produce)


def trace_path(root: Path, identity: str, mode: str) -> Path:
    if not _IDENTIFIER.fullmatch(identity) or not isinstance(mode, str) or mode not in TRACE_MODES:
        raise ValueError("无效的跟踪记录。")
    folder = root / identity
    path = folder / TRACE_MODES[mode].filename
    if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError("找不到该跟踪文件。")
    return path


def list_traces(root: Path) -> list[dict]:
    if not root.is_dir():
        return []
    result = []
    for manifest in root.glob("*/profile.json"):
        try:
            if not manifest.resolve().is_relative_to(root.resolve()):
                continue
            record = read_json(manifest)
            if record.get("id") == manifest.parent.name and isinstance(record.get("started"), str):
                trace_path(root, record["id"], record.get("mode", ""))
                result.append(record)
        except (OSError, ValueError):
            continue
    return sorted(result, key=lambda row: row["started"], reverse=True)
