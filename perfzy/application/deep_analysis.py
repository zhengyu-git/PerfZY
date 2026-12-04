from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
from threading import Event

from PySide6.QtCore import QObject, Property, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from ..runtime_paths import find_tool
from ..studio.deep_trace import (TRACE_MODES, capture_trace, import_atrace, import_ios_frames,
                                 import_perfetto, import_unreal, import_unity, list_traces, trace_path)
from ..studio.deep_report import report_for_viewing
from ..studio.storage import read_json, write_json


class DeepAnalysisController(QObject):
    changed = Signal()
    recordsChanged = Signal()
    modesChanged = Signal()
    progress = Signal(str, str)
    completed = Signal(object)
    liveReceived = Signal(object)
    liveChanged = Signal()

    def __init__(self, owner, root: Path):
        super().__init__(owner)
        self._owner = owner
        self._root = root / "data" / "deep-analysis"
        self._records = []
        self._phase = "idle"
        self._message = ""
        self._mode = ""
        self._selected = ""
        self._closed = False
        self._live = {}
        self._watch = ()
        self._overview_range = None
        self.liveReceived.connect(self._accept_live)
        self._stop = Event()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="PerfZY-Trace")
        self.progress.connect(self._update_progress)
        self.completed.connect(self._complete)
        owner.devicesChanged.connect(self.modesChanged.emit)
        owner.targetsChanged.connect(self.modesChanged.emit)

    def _selection(self):
        owner = self._owner
        device = (owner._device_models[owner.selectedDeviceIndex]
                  if 0 <= owner.selectedDeviceIndex < len(owner._device_models) else None)
        target = (owner._target_models[owner.selectedTargetIndex]
                  if 0 <= owner.selectedTargetIndex < len(owner._target_models) else None)
        return device, target

    @Property("QVariantList", notify=modesChanged)
    def modes(self):
        device, _ = self._selection()
        return [{"key": key, "title": mode.title, "detail": mode.detail}
                for key, mode in TRACE_MODES.items() if device and mode.platform is device.platform]

    @Property("QVariantMap", notify=liveChanged)
    def liveOverview(self):
        return self._live

    @Slot(object)
    def _accept_live(self, payload):
        if not self._closed:
            self._live = payload
            self.liveChanged.emit()

    @Slot(str)
    def watchEvents(self, names):
        self._watch = tuple(dict.fromkeys(v.strip() for v in names.split("\n") if v.strip()))

    @Slot(float, float)
    def setOverviewRange(self, start, end):
        self._overview_range = (start, end) if start < end else None

    @Property(str, notify=modesChanged)
    def platformGuide(self):
        device, _ = self._selection()
        docs = {"android": 10214, "ios": 10213, "windows": 10276}
        article = docs.get(device.platform.value, 10206) if device else 10206
        return f"https://perfdog.qq.com/article_detail?id={article}&issue_id=0&plat_id=1"

    @Property("QVariantList", notify=recordsChanged)
    def records(self):
        return self._records

    @Property("QVariantMap", notify=changed)
    def record(self):
        return next((row for row in self._records if row["id"] == self._selected), {})

    @Property(bool, notify=changed)
    def busy(self):
        return self._phase in {"starting", "waiting", "recording", "saving", "importing", "exporting"}

    @Property(bool, notify=changed)
    def canStop(self):
        return self._phase in {"waiting", "recording"} and self._mode in {
            "windows_unreal", "ios_frames", "ios_unreal", "android_unreal", "android_unity", "ios_unity",
            "android_systrace"}

    @property
    def using_ios(self):
        return self.busy and self._mode == "ios_frames"

    @Property(str, notify=changed)
    def message(self):
        return self._message

    @Property(bool, notify=changed)
    def failed(self):
        return self._phase == "error"

    @Slot()
    def refresh(self):
        records = list_traces(self._root)
        if records != self._records:
            self._records = records
            self.recordsChanged.emit()
        if self._records and not any(row["id"] == self._selected for row in self._records):
            self._selected = self._records[0]["id"]
        self.changed.emit()

    @Slot(str)
    def select(self, identity):
        if identity != self._selected:
            self._selected = identity
            self.changed.emit()

    def _launch(self, phase, message, action, *args):
        self._phase = phase
        self._message = message
        self.changed.emit()
        future = self._pool.submit(action, *args)

        def finish(work):
            try:
                payload = {"report" if phase == "exporting" else "record": work.result()}
            except Exception as error:
                payload = {"error": str(error) or type(error).__name__}
            self.completed.emit(payload)

        future.add_done_callback(finish)

    @Slot(str, int)
    def start(self, mode, duration):
        self.startConfigured(mode, duration, {})

    @Slot(str, int, "QVariantMap")
    def startConfigured(self, mode, duration, options):
        if self.busy or self._closed:
            return
        device, target = self._selection()
        if not (device and device.connected and target and target.device_id == device.id):
            self._show_error("请先选择已连接设备和目标应用。")
            return
        if mode == "ios_frames" and self._owner.collecting:
            self._show_error("请先结束当前采集，让出 iOS Instruments 通道。")
            return
        self._mode = mode
        self._overview_range = None
        self._accept_live({})
        options = dict(options)
        if mode.endswith(("_unreal", "_unity")) or mode == "ios_frames":
            options["_publish"] = self.liveReceived.emit
            options["_watch"] = lambda: self._watch
            options["_overview_range"] = lambda: self._overview_range
            if mode.endswith("_unreal"):
                options["_insights"] = self._insights()
        self._stop.clear()
        self._launch("starting", "正在连接深度采集工具…",
                     capture_trace, self._root, mode, device, target, duration, self._stop, self.progress.emit, options)

    @Slot()
    def stop(self):
        if self.canStop:
            self._stop.set()
            self._update_progress("saving", "正在停止并保存跟踪…")

    @Slot(QUrl)
    def importUnreal(self, url):
        if self.busy or self._closed or not url.isLocalFile():
            return
        self._mode = "unreal"
        self._launch("importing", "正在复制引擎跟踪文件…",
                     import_unreal, self._root, Path(url.toLocalFile()))

    @Slot(QUrl)
    def importUnity(self, url):
        if self.busy or self._closed or not url.isLocalFile():
            return
        self._launch("importing", "正在导入 Unity Profiler 帧与事件…",
                     import_unity, self._root, Path(url.toLocalFile()))

    @Slot()
    def makeReport(self):
        row = self.record
        if self.busy or self._closed or not row:
            return
        try:
            source = trace_path(self._root, row["id"], row["mode"])
            output = source.with_name("analysis.html")
            if output.is_symlink():
                raise ValueError("记录目录中的报告路径是符号链接，请更换报告文件后重试。")
            insights = self._insights() if row["mode"] in {"unreal", "windows_unreal", "android_unreal", "ios_unreal"} else None
            self._launch("exporting", "正在打开本地时间线，首次查看需要解析跟踪…",
                         report_for_viewing, self._root, dict(row), output, insights)
        except (OSError, ValueError, RuntimeError) as error:
            self._show_error(str(error))

    @Slot(QUrl)
    def importIOSFrames(self, url):
        if not self.busy and not self._closed and url.isLocalFile():
            self._launch("importing", "正在读取 iOS 帧和资源采样…", import_ios_frames, self._root, Path(url.toLocalFile()))

    @Slot(QUrl)
    def importPerfetto(self, url):
        if not self.busy and not self._closed and url.isLocalFile():
            self._launch("importing", "正在读取 Android 系统跟踪…", import_perfetto, self._root, Path(url.toLocalFile()))

    @Slot(QUrl)
    def importSystrace(self, url):
        if not self.busy and not self._closed and url.isLocalFile():
            self._launch("importing", "正在导入 Android Systrace…", import_atrace, self._root, Path(url.toLocalFile()))

    @Slot(str, str)
    def _update_progress(self, phase, message):
        if not self._closed:
            self._phase, self._message = phase, message
            self.changed.emit()

    @Slot(object)
    def _complete(self, payload):
        if self._closed:
            return
        self._mode = ""
        if payload.get("error"):
            self._show_error(payload["error"])
            return
        imported = self._phase == "importing"
        self._phase = "idle"
        if "report" in payload:
            path = Path(payload["report"])
            opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
            self._message = ("已打开离线报告。" if opened else "报告已保存。") + f" 分享这个 HTML 文件即可：{path}"
            self.changed.emit()
            return
        self._selected = payload["record"]["id"]
        self._message = "跟踪已保存。"
        self.refresh()
        if imported:
            self.makeReport()

    def _show_error(self, message):
        self._phase, self._message = "error", message
        self.changed.emit()

    @Slot()
    def showFolder(self):
        if self.busy:
            return
        try:
            path = self._root
            if self.record:
                path = trace_path(self._root, self.record["id"], self.record["mode"]).parent
            path.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except (OSError, ValueError) as error:
            self._show_error(str(error))

    def _insights(self):
        catalog = read_json(self._root / "viewers.json")
        configured = catalog.get("unreal")
        if isinstance(configured, str) and Path(configured).is_file():
            return configured
        located = find_tool("UnrealInsights")
        if located:
            return located
        base = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
        launcher = read_json(base / "Epic" / "UnrealEngineLauncher" / "LauncherInstalled.dat")
        installs = launcher.get("InstallationList", [])
        candidates = []
        for entry in installs if isinstance(installs, list) else []:
            if not isinstance(entry, dict) or not isinstance(entry.get("InstallLocation"), str):
                continue
            version = re.fullmatch(r"UE_(\d+)\.(\d+)(?:\.(\d+))?", str(entry.get("AppName")))
            path = Path(entry["InstallLocation"]) / "Engine" / "Binaries" / "Win64" / "UnrealInsights.exe"
            if version and path.is_file():
                candidates.append((tuple(int(part or 0) for part in version.groups()), str(path)))
        return max(candidates, default=((), None))[1]

    @Slot(QUrl)
    def setInsights(self, url):
        if self.busy or not url.isLocalFile():
            return
        path = Path(url.toLocalFile())
        if path.name.casefold() != "unrealinsights.exe" or not path.is_file():
            self._show_error("请选择 UE 安装目录中的 UnrealInsights.exe。")
            return
        try:
            write_json(self._root / "viewers.json", {"unreal": str(path)})
        except OSError as error:
            self._show_error(str(error))
            return
        self._phase, self._message = "idle", "已设置 Unreal Insights。"
        self.changed.emit()

    @Slot()
    def openSelected(self):
        row = self.record
        if not row or self.busy:
            return
        mode = row["mode"]
        try:
            path = trace_path(self._root, row["id"], mode)
            command = None
            if mode in {"windows_cpu", "windows_gpu"}:
                wpt = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
                default = wpt / "Windows Kits" / "10" / "Windows Performance Toolkit" / "wpa.exe"
                wpa = find_tool("wpa") or (str(default) if default.is_file() else "")
                if not wpa:
                    raise RuntimeError("找不到 WPA。请安装 Windows Performance Toolkit 后打开 .etl。")
                command = [wpa, str(path)]
            elif mode in {"unreal", "windows_unreal", "android_unreal", "ios_unreal"}:
                insights = self._insights()
                if not insights:
                    raise RuntimeError("找不到 Unreal Insights，请点「选择 Insights」指定 UnrealInsights.exe。")
                # Unreal parses this option from the Windows command line, with quotes around its value.
                command = f'{subprocess.list2cmdline([insights])} -OpenTraceFile="{path}"'
            elif mode == "android_system":
                if not QDesktopServices.openUrl(QUrl("https://ui.perfetto.dev/")):
                    raise RuntimeError("无法打开 Perfetto 查看器。")
                self._message = "在 Perfetto 选择 Open trace file，再打开记录目录中的 system.perfetto-trace。"
                self._phase = "idle"
                self.changed.emit()
                return
            elif mode == "android_cpu":
                path = path.with_name("hotspots.txt")
                if not path.is_file() or not path.resolve().is_relative_to(self._root.resolve()):
                    raise RuntimeError("本次只有 perf.data，可用 Android NDK 的 Simpleperf 报告工具查看。")
            elif mode in {"unity", "android_systrace"} or mode.endswith("_unity"):
                self.makeReport()
                return
            if command:
                subprocess.Popen(command, cwd=path.parent)
            elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                raise RuntimeError("系统无法打开该文件，请从记录目录查看。")
            self._phase, self._message = "idle", "正在打开跟踪结果。"
            self.changed.emit()
        except (OSError, ValueError, RuntimeError) as error:
            self._show_error(str(error))

    def shutdown(self):
        self._closed = True
        self._stop.set()
        self._pool.shutdown(wait=False, cancel_futures=True)
