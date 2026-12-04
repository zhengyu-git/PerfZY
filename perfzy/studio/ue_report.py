"""Read Unreal's frame, timing and scheduling providers using a matching local editor."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from threading import Event, Thread

from ..runtime_paths import RESOURCE_ROOT


def compatible_project(insights):
    engine = Path(insights).parent
    editor = engine / "UnrealEditor-Cmd.exe"
    tool = RESOURCE_ROOT / "tools" / "ue_analysis"
    modules = tool / "Binaries" / "Win64" / "UnrealEditor.modules"
    try:
        expected = json.loads(modules.read_text(encoding="utf-8-sig"))["BuildId"]
        installed = json.loads((engine / modules.name).read_text(encoding="utf-8-sig"))["BuildId"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not editor.is_file() or expected != installed:
        return None
    if not (modules.parent / "UnrealEditor-PerfZYAnalysis.dll").is_file():
        return None
    return editor, tool


def read_native_export(path, timeline):
    timers = {}
    system_threads = {}
    complete = False
    timeline.source = "Unreal · TraceServices"
    timeline.frame_label = "UE 游戏帧"
    with path.open(encoding="utf-8") as stream:
        if stream.readline().strip() != "PerfZY UE TraceServices 1":
            raise ValueError("UE 原生解析结果的格式不受支持。")
        for line in stream:
            kind, *v = line.rstrip("\r\n").split("\t")
            if kind == "P":
                timeline.source += " · " + v[0]
            elif kind == "F":
                start, end = round(float(v[0])*1000, 6), round(float(v[1])*1000, 6)
                track = timeline.frames if v[3] == "0" else timeline.render_frames
                track.append([start, end, int(v[2])])
            elif kind == "T":
                index = timeline.thread(v[0], v[2] or "Thread " + v[0])
                if v[1] != "0":
                    system_threads[v[1]] = index
            elif kind == "N":
                timers[v[0]] = v[1] or "Timer " + v[0]
            elif kind == "E":
                start, end = round(float(v[0])*1000, 6), round(float(v[1])*1000, 6)
                timeline.scope(start, end, timeline.thread(v[2], v[2]), timers[v[3]], int(v[4]))
            elif kind == "K":
                timeline.stacks.append([float(v[0])*1000, timeline.thread(v[1], v[1]), v[2:]])
            elif kind == "C":
                core = int(v[2])
                index = system_threads.get(v[3])
                if index is None:
                    index = (timeline.thread("idle:" + v[2], "Idle · CPU " + v[2]) if v[3] == "0"
                             else timeline.thread("sys:" + v[3], "系统 TID " + v[3]))
                timeline.states.append([float(v[0])*1000, float(v[1])*1000, index, "Running", core])
            elif kind == "I":
                mime = "image/png" if v[1].startswith("iVBORw0KGgo") else "image/jpeg" if v[1].startswith("/9j/") else None
                if mime:
                    timeline.shots.append([float(v[0])*1000, f"data:{mime};base64," + v[1], 0])
            elif kind == "Done":
                complete = True
    if not complete:
        raise ValueError("原生引擎分析结果未写完。")
    timeline.render_frames.sort(key=lambda row: row[0])
    timeline.shots.sort(key=lambda row: row[0])
    if timeline.stacks:
        timeline.note("CPU 采样栈保留原始地址。符号解析需要与该构建匹配的调试符号。")


def _command(path, folder, project, option):
    editor, tool = project
    # Unreal Editor may create Saved/ and Intermediate/. Keep them out of the source tree.
    isolated = folder / "ue"
    isolated.mkdir()
    descriptor = isolated / "PerfZYAnalysis.uproject"
    shutil.copyfile(tool / descriptor.name, descriptor)
    module_folder = isolated / "Binaries" / "Win64"
    module_folder.mkdir(parents=True)
    for name in ("UnrealEditor.modules", "UnrealEditor-PerfZYAnalysis.dll"):
        shutil.copyfile(tool / "Binaries" / "Win64" / name, module_folder / name)
    return (f'{subprocess.list2cmdline([str(editor)])} "{descriptor}" -run=PerfZYExport -nullrhi '
               f'-unattended -nop4 -NoSplash -NoSound -NoAnalytics -NoLiveCoding -NoAssetRegistryCacheWrite '
               f'-Input="{path}" {option} -ABSLOG="{folder / "editor.log"}"')


def analyze_native(path, timeline, folder, project):
    output = folder / "trace.tsv"
    command = _command(path, folder, project, f'-Output="{output}"')
    result = subprocess.run(command, executable=str(project[0]), cwd=folder, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode or not output.is_file():
        raise RuntimeError("本机 UE 原生帧解析失败。可用 Unreal Insights 查看原始跟踪。")
    read_native_export(output, timeline)


def _preview_file(path):
    names, watch, frames = [], [], []
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            tag, *values = line.rstrip("\r\n").split("\t")
            if tag == "N":
                names.append(values[0])
            elif tag == "W":
                watch.append(values[0])
            elif tag == "F":
                frames.append([float(value) for value in values])
    return {"names": names, "watched": watch, "frames": frames, "source": "UE 游戏帧"}


@contextmanager
def preview_while_recording(path, options):
    publish = options.get("_publish")
    insights = options.get("_insights")
    project = compatible_project(insights) if insights else None
    if not publish or not project:
        if publish:
            publish({"message": "本机缺少匹配的实时解析模块，原始 Trace 仍可录制。"})
        yield
        return
    done = Event()

    def monitor():
        with tempfile.TemporaryDirectory(prefix="perfzy-live-") as temp:
            folder = Path(temp)
            preview = folder / "preview.tsv"
            watch_file = folder / "preview.tsv.watch"
            command = _command(path, folder, project, f'-Preview="{preview}"')
            last_watch, last_stamp = None, None
            with subprocess.Popen(command, executable=str(project[0]), cwd=folder, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
                try:
                    while not done.is_set() and process.poll() is None:
                        watched = tuple(options["_watch"]())
                        if watched != last_watch:
                            pending = watch_file.with_suffix(".new")
                            pending.write_text("\n".join(watched), encoding="utf-8-sig")
                            pending.replace(watch_file)
                            last_watch = watched
                        try:
                            stamp = preview.stat().st_mtime_ns
                            if stamp != last_stamp:
                                publish(_preview_file(preview))
                                last_stamp = stamp
                        except (FileNotFoundError, PermissionError):
                            pass
                        done.wait(.25)
                finally:
                    (folder / "preview.tsv.done").touch()
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        process.wait()
                    if preview.is_file():
                        publish(_preview_file(preview))

    def worker():
        try:
            monitor()
        except (OSError, RuntimeError, ValueError) as error:
            publish({"message": f"实时预览未能启动，原始 Trace 继续录制。{error}"})

    thread = Thread(target=worker, name="PerfZY-LiveOverview", daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()

