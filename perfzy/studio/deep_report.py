"""Build a portable, offline analysis of the events actually present in a recording."""
from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path
import subprocess
import tempfile

from ..runtime_paths import RESOURCE_ROOT, find_tool
from .storage import number
from .systrace import read_atrace


class Timeline:
    def __init__(self):
        self.source = ""
        self.frame_label = "FrameTime"
        self.frames = []
        self.render_frames = []
        self.stacks = []
        self.events = []
        self.threads = []
        self.names = []
        self.states = []
        self.frequencies = []
        self.metrics = {}
        self.notes = []
        self.shots = []
        self._thread_ids = {}
        self._name_ids = {}

    def thread(self, identity, label):
        if identity not in self._thread_ids:
            self._thread_ids[identity] = len(self.threads)
            self.threads.append([identity, label])
        return self._thread_ids[identity]

    def scope(self, start, end, thread, name, depth):
        if name not in self._name_ids:
            self._name_ids[name] = len(self.names)
            self.names.append(name)
        self.events.append([start, end, thread, self._name_ids[name], depth])

    def note(self, message):
        if message not in self.notes:
            self.notes.append(message)

    def payload(self, title):
        if not any((self.frames, self.render_frames, self.events, self.stacks, self.states, self.metrics, self.frequencies)):
            raise ValueError("这份记录没有可生成时间轴的事件。")
        self.frames.sort(key=lambda row: row[0])
        return {"version": 1, "title": title, "source": self.source, "frameLabel": self.frame_label,
                "frames": self.frames, "events": self.events, "threads": self.threads, "names": self.names,
                "states": self.states, "frequencies": self.frequencies, "metrics": self.metrics,
                "notes": self.notes, "shots": self.shots, "renderFrames": self.render_frames, "stacks": self.stacks}


def _read_ios(path, timeline):
    # Frame recordings with embedded screenshots routinely exceed the settings-file size limit.
    with path.open(encoding="utf-8-sig") as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError("iOS 记录缺少帧数据。")
    timeline.source = "iOS · Instruments / CoreProfile"
    timeline.frame_label = "显示帧间隔"
    for index, frame in enumerate(data.get("frames", [])):
        end, cost = number(frame.get("elapsed")), number(frame.get("frame_ms"))
        if end is not None and cost is not None and cost > 0:
            timeline.frames.append([round(end * 1000 - cost, 5), round(end * 1000, 5), index + 1])
    labels = {"app_cpu": "应用 CPU (%)", "ios_physical_footprint": "Footprint (MB)"}
    for sample in data.get("samples", []):
        when = number(sample.get("elapsed"))
        if when is None:
            continue
        for key, label in labels.items():
            value = number(sample.get("values", {}).get(key))
            if value is not None:
                observed = number(sample.get("observed", {}).get(key))
                timeline.metrics.setdefault(label, []).append([(when if observed is None else observed) * 1000, value])
    for shot in data.get("screenshots", []):
        moment = number(shot.get("elapsed"))
        if moment is not None and isinstance(shot.get("jpeg"), str):
            timeline.shots.append([moment * 1000, "data:image/jpeg;base64," + shot["jpeg"],
                                   (number(shot.get("uncertainty_s")) or 0) * 1000])
    if timeline.shots:
        timeline.note("截图按请求与返回时间的中点近似定位，图上标出时间不确定度。")
    if data.get("note"):
        timeline.note(str(data["note"]))
    return {"frames": len(timeline.frames), "samples": len(data.get("samples", [])),
            "hotspots": [row for row in data.get("long_frames", []) if isinstance(row, dict)][:20],
            "note": str(data.get("note") or "")}


def read_unreal_events(path, timeline):
    timeline.source = "Unreal · Timing Insights"
    timeline.frame_label = "游戏线程 Tick"
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, delimiter="\t")
        required = {"ThreadId", "ThreadName", "TimerName", "StartTime", "EndTime", "Depth"}
        if not required.issubset(rows.fieldnames or ()):
            raise ValueError("Insights 导出缺少计时事件字段。")
        for row in rows:
            begin, end = number(row["StartTime"]), number(row["EndTime"])
            depth = row["Depth"] or ""
            if begin is None or end is None or end <= begin or not depth.isdecimal():
                continue
            start, finish = round(begin * 1000, 5), round(end * 1000, 5)
            name = row["TimerName"] or ("Timer " + str(row.get("TimerId") or "<?>"))
            tid = timeline.thread(row["ThreadId"], row["ThreadName"] or row["ThreadId"])
            timeline.scope(start, finish, tid, name, int(depth))
            if row["ThreadName"] == "GameThread" and name == "FEngineLoop::Tick":
                timeline.frames.append([start, finish, len(timeline.frames) + 1])
    if timeline.frames:
        timeline.note("游戏线程区间取自 FEngineLoop::Tick。引擎帧通道及显示帧边界请在原始 Trace 中查看。")
    elif not timeline.events:
        raise ValueError("没有引擎计时事件。帧通道单独录制的 .utrace 可用 Unreal Insights 查看。")


def _read_utrace(path, timeline, insights):
    from .ue_report import analyze_native, compatible_project

    if not insights or not Path(insights).is_file():
        raise ValueError("需要 Unreal Insights 解析 .utrace。请先在深度分析页选择 UnrealInsights.exe。")
    with tempfile.TemporaryDirectory(prefix="perfzy-timing-") as temp:
        folder = Path(temp)
        native = compatible_project(insights)
        if native:
            analyze_native(path, timeline, folder, native)
            return
        timeline.note("本机编辑器与随附的原生帧解析模块版本未匹配，使用 Insights 计时事件导出。")
        output = folder / "events.tsv"
        response = folder / "export.rsp"
        response.write_text(
            f'TimingInsights.ExportTimingEvents "{output.as_posix()}" '
            '-columns=ThreadId,ThreadName,TimerId,TimerName,StartTime,EndTime,Depth\n',
            encoding="utf-8-sig")
        # Unreal's option parser expects quotes around values. No shell is involved.
        command = (f'{subprocess.list2cmdline([str(insights)])} -OpenTraceFile="{path}" -NoUI -AutoQuit '
                   f'-Unattended -ABSLOG="{folder / "export.log"}" -ExecOnAnalysisCompleteCmd="@={response}"')
        result = subprocess.run(command, executable=str(insights), cwd=folder, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode or not output.is_file():
            raise RuntimeError("Unreal Insights 未能导出事件。请核对引擎版本和跟踪文件是否完整。")
        read_unreal_events(output, timeline)


def read_unity(path, timeline):
    timeline.source = "Unity Profiler · RawFrameDataView"
    timeline.frame_label = "Unity CPU FrameTime"
    origin = None
    with path.open(encoding="utf-8-sig") as stream:
        if stream.readline().strip() != "PerfZY Unity Profiler 1":
            raise ValueError("请选择 Unity 编辑器中由 PerfZY 导出的 .pzyunity 文件。")
        for line_number, line in enumerate(stream, start=2):
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("kind") not in {"frame", "event"}:
                raise ValueError(f"Unity 记录第 {line_number} 行的类型无效。")
            start, duration = number(row.get("start")), number(row.get("duration"))
            if start is None or duration is None or duration <= 0:
                continue
            if origin is None:
                origin = start
            start = round(start - origin, 5)
            finish = round(start + duration, 5)
            if not math.isfinite(finish):
                raise ValueError("Unity 事件时长无效。")
            if row["kind"] == "frame":
                timeline.frames.append([start, finish, int(row["frame"])])
            elif row["kind"] == "event":
                depth = row.get("depth")
                if type(depth) is not int or depth < 0:
                    raise ValueError(f"Unity 记录第 {line_number} 行的事件层级无效。")
                tid = timeline.thread(str(row["thread"]), str(row["threadName"]))
                timeline.scope(start, finish, tid, str(row["name"]), depth)


def _viewer_parts():
    assets = RESOURCE_ROOT / "assets"
    template = (assets / "deep_report.html").read_text(encoding="utf-8")
    script = (assets / "deep_report.js").read_text(encoding="utf-8")
    stamp = hashlib.sha256((template + script).encode("utf-8")).hexdigest()[:20]
    marker = f'<meta name="perfzy-viewer" content="{stamp}">'
    before, after = template.split("/*__DATA__*/")
    return marker, before.replace("<title>", marker + "\n<title>", 1), after.replace("/*__VIEWER__*/", script)


def render_report(payload, destination):
    _, before, after = _viewer_parts()
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                     prefix=".deep-", suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(before)
            # Escape all '<', including those in labels and engine marker names.
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.write(data.replace("<", r"\u003c"))
            stream.write(after)
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def report_for_viewing(root, record, destination, insights=None):
    """Open current reports immediately and reuse decoded trace data across viewer updates."""
    from .deep_trace import trace_path

    source = trace_path(root, record["id"], record["mode"])
    destination = Path(destination)
    if destination.is_symlink():
        raise ValueError("报告路径是符号链接，无法写入。")
    if destination.is_file() and destination.stat().st_mtime_ns >= source.stat().st_mtime_ns:
        marker, _, _ = _viewer_parts()
        with destination.open("rb") as stream:
            if marker.encode("ascii") in stream.read(2048):
                stream.seek(max(0, destination.stat().st_size - 96))
                if stream.read().rstrip().endswith(b"</script></body></html>"):
                    return destination
        with destination.open("r", encoding="utf-8-sig", errors="replace") as stream:
            html = stream.read()
        tag = '<script type="application/json" id="record">'
        start = html.find(tag)
        if start >= 0:
            start += len(tag)
            end = html.find("</script>", start)
            if end > start:
                try:
                    payload = json.loads(html[start:end])
                except ValueError:
                    payload = None
                if (isinstance(payload, dict) and payload.get("version") == 1
                        and all(isinstance(payload.get(key), list)
                                for key in ("frames", "events", "threads", "names", "states", "frequencies", "notes", "shots"))
                        and isinstance(payload.get("metrics"), dict)):
                    del html
                    return render_report(payload, destination)
    return export_report(root, record, destination, insights)


def _read_perfetto(path, timeline, target_pids):
    tool = find_tool("trace_processor_shell")
    if not tool:
        raise ValueError("找不到 Perfetto 解析器，请检查 tools/trace_processor_shell.exe。")
    with tempfile.TemporaryDirectory(prefix="perfzy-perfetto-") as temp:
        text = Path(temp) / "system.atrace"
        try:
            converted = subprocess.run(
                [tool, "convert", "systrace", str(path.resolve()), str(text)],
                cwd=temp, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=300,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("转换 Android 系统跟踪超时，原始文件仍保存在记录目录。") from error
        if converted.returncode or not text.is_file():
            detail = converted.stderr.decode("utf-8", "replace").strip().splitlines()
            raise ValueError("Perfetto 无法转换这份跟踪。" + (" " + detail[-1][:250] if detail else ""))
        try:
            read_atrace(text, timeline, target_pids)
        except ValueError as error:
            raise ValueError("这份 Perfetto 文件没有可生成本地时间线的调度、CPU 频率或应用标记，可用 Perfetto 查看原始轨道。") from error
    timeline.source = "Android · Perfetto 系统跟踪"


def export_report(root, record, destination, insights=None):
    from .deep_trace import trace_path

    mode = record["mode"]
    path = trace_path(root, record["id"], mode)
    timeline = Timeline()
    if mode == "ios_frames":
        _read_ios(path, timeline)
    elif mode in {"windows_unreal", "unreal", "android_unreal", "ios_unreal"}:
        _read_utrace(path, timeline, insights)
    elif mode == "android_systrace":
        read_atrace(path, timeline, record.get("pids", []))
    elif mode == "android_system":
        _read_perfetto(path, timeline, record.get("pids", []))
    elif mode == "unity" or mode.endswith("_unity"):
        read_unity(path, timeline)
    else:
        raise ValueError("该原始记录请使用其对应的分析工具打开。")
    if record.get("note"):
        timeline.note(str(record["note"]))
    title = record.get("original_name") or record.get("target") or record["title"]
    payload = timeline.payload(title)
    selection = record.get("overview_range_ms")
    if isinstance(selection, list) and len(selection) == 2 and all(number(value) is not None for value in selection):
        start, end = map(float, selection)
        if start < end:
            payload["view"] = {"range": [start, end]}
    return render_report(payload, destination)

