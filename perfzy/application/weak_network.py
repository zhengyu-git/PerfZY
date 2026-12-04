from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from uuid import uuid4

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from ..network.plans import (PRESETS, default_plan, describe_profile, normalize_plan,
                             normalize_profile, profile, validate_platform_plan)
from ..network.storage import read_json, write_json
from ..runtime_paths import RESOURCE_ROOT


class WeakNetworkController(QObject):
    changed = Signal()
    planChanged = Signal()
    selectionChanged = Signal()
    received = Signal(object)
    exited = Signal(int)

    def __init__(self, owner, root):
        super().__init__(owner)
        self.owner = owner
        self.root = Path(root) / "data" / "weak-network"
        stored = read_json(self.root / "settings.json", {})
        self._settings = stored if isinstance(stored, dict) else {}
        self._custom = []
        for value in self._settings.get("presets", [])[:100]:
            try:
                self._custom.append(dict(normalize_profile(value), id=str(value["id"])))
            except (KeyError, ValueError, TypeError):
                continue
        self._plan = default_plan()
        self._native = []
        self._identity = ""
        self._platform = ""
        self._busy = self._running = False
        self._message = "选择设备后检测连接，确认预设和作用范围。"
        self._stats = {}
        self._events = []
        self._capture_events = []
        self._latest_stage = None
        self._scope = ""
        self._process = None
        self._action = ""
        self._report = ""
        self._remaining = 0.0
        self._stage = self._loop = 0
        self._stop_capture = False
        self._closed = False
        self.received.connect(self._receive)
        self.exited.connect(self._exit)
        self._heartbeat = QTimer(self)
        self._heartbeat.setInterval(1000)
        self._heartbeat.timeout.connect(lambda: self._send("ping"))
        owner.devicesChanged.connect(self._selection_changed)
        owner.targetsChanged.connect(self._selection_changed)
        owner.stateChanged.connect(self._selection_changed)

    def _config(self):
        device_index, target_index = self.owner.selectedDeviceIndex, self.owner.selectedTargetIndex
        if not 0 <= device_index < len(self.owner._device_models):
            raise ValueError("请先选择设备")
        device = self.owner._device_models[device_index]
        target = (self.owner._target_models[target_index]
                  if 0 <= target_index < len(self.owner._target_models) else None)
        if device.platform.value == "windows" and target is None:
            raise ValueError("请先选择要测试的 Windows 进程")
        return dict(platform=device.platform.value, device_id=device.id, device_name=device.name,
                    target_id=target.id if target else "", target_name=target.name if target else "",
                    pid=target.process_id if target else None, dns=self.dns)

    @Slot()
    def _selection_changed(self):
        if self._busy:
            return
        try:
            config = self._config()
            platform, identity = config["platform"], config["device_id"]
        except ValueError:
            platform, identity = "", ""
        if identity == self._identity:
            return
        self._identity, self._platform = identity, platform
        self._native = []
        self._latest_stage = None
        self._stats = {}
        self._message = "点击检测连接，读取当前设备支持的弱网能力。"
        candidate = self._settings.get("plans", {}).get(platform)
        try:
            self._plan = normalize_plan(candidate)
            validate_platform_plan(self._plan, platform)
        except (ValueError, TypeError):
            self._plan = (dict(stages=[dict(profile=profile("正常网络"), seconds=30)], repeat=1)
                          if platform == "ios" else default_plan())
        self.selectionChanged.emit()
        self.planChanged.emit()
        self.changed.emit()

    @Property(bool, notify=changed)
    def busy(self): return self._busy

    @Property(bool, notify=changed)
    def running(self): return self._running

    @Property(str, notify=changed)
    def message(self): return self._message

    @Property(str, notify=selectionChanged)
    def platform(self): return self._platform

    @Property(str, notify=selectionChanged)
    def guide(self):
        return {
            "windows": "控制所选进程的 TCP/UDP 流量。请以管理员身份启动 PerfZY。子进程需要单独选中。",
            "android": "通过 USB VPN 控制所选手机的 IPv4 TCP/UDP 流量。手机首次使用需要允许 VPN；已有 VPN 请先自行断开。",
            "ios": "通过开发者连接使用设备返回的网络预设，对整台设备生效。请解锁并信任电脑，开启开发者模式。自定义数值在此模式不可用。",
        }.get(self._platform, "在左侧选择设备和应用。")

    @Property("QVariantList", notify=selectionChanged)
    def presets(self):
        if self._platform == "ios":
            return [PRESETS[0]] + [dict(profile(row["name"]), native_id=row["id"], id=row["id"])
                                  for row in self._native]
        return deepcopy(PRESETS + self._custom)

    @Property("QVariantList", notify=planChanged)
    def stages(self):
        return [dict(row, summary=describe_profile(row["profile"])) for row in self._plan["stages"]]

    @Property(int, notify=planChanged)
    def repeat(self): return self._plan["repeat"]

    @Property(str, notify=planChanged)
    def planDuration(self):
        seconds = sum(stage["seconds"] for stage in self._plan["stages"]) * self._plan["repeat"]
        return f"总计 {seconds:g} 秒"

    @Property("QVariantMap", notify=changed)
    def stats(self): return self._stats

    @Property("QVariantList", notify=changed)
    def events(self): return self._events[-100:]

    @Property(str, notify=changed)
    def progressText(self):
        return (f"第 {self._loop} 轮 · 第 {self._stage} 阶段 · 剩余 {self._remaining:.0f} 秒"
                if self._running else "")

    @Property(bool, notify=changed)
    def hasRecovery(self): return (self.root / "recovery.json").is_file()

    @Property(bool, notify=changed)
    def hasReport(self): return bool(self._report and Path(self._report).is_file())

    @Property(str, notify=selectionChanged)
    def dns(self): return str(self._settings.get("dns") or "223.5.5.5")

    @Slot(str)
    def setDns(self, value):
        if not self._busy:
            self._settings["dns"] = value.strip()
            self._save()

    def _save(self):
        self._settings["presets"] = self._custom
        self._settings.setdefault("plans", {})[self._platform] = self._plan
        try:
            write_json(self.root / "settings.json", self._settings)
        except OSError as exc:
            self._message = "设置保存失败。" + str(exc)
            self.changed.emit()

    @Slot("QVariantMap", float)
    def addStage(self, value, seconds):
        if self._busy:
            return
        try:
            plan = dict(self._plan, stages=self._plan["stages"] + [dict(profile=value, seconds=seconds)])
            normalized = normalize_plan(plan)
            validate_platform_plan(normalized, self._platform)
            self._plan = normalized
            self._save()
            self.planChanged.emit()
        except ValueError as exc:
            self._message = str(exc)
            self.changed.emit()

    @Slot(int)
    def removeStage(self, index):
        if not self._busy and 0 <= index < len(self._plan["stages"]):
            self._plan["stages"].pop(index)
            self._save()
            self.planChanged.emit()

    @Slot(int, "QVariantMap", float)
    def updateStage(self, index, value, seconds):
        if self._busy or not 0 <= index < len(self._plan["stages"]):
            return
        try:
            candidate = deepcopy(self._plan)
            candidate["stages"][index] = dict(profile=value, seconds=seconds)
            normalized = normalize_plan(candidate)
            validate_platform_plan(normalized, self._platform)
            self._plan = normalized
            self._save()
            self.planChanged.emit()
        except ValueError as exc:
            self._message = str(exc)
            self.changed.emit()

    @Slot(int, int)
    def moveStage(self, index, delta):
        rows = self._plan["stages"]
        other = index + delta
        if not self._busy and 0 <= index < len(rows) and 0 <= other < len(rows):
            rows[index], rows[other] = rows[other], rows[index]
            self._save()
            self.planChanged.emit()

    @Slot(int)
    def setRepeat(self, value):
        if not self._busy and 1 <= value <= 100:
            self._plan["repeat"] = value
            self._save()
            self.planChanged.emit()

    @Slot("QVariantMap")
    def savePreset(self, value):
        if self._busy or self._platform == "ios":
            return
        try:
            normalized = normalize_profile(value)
            previous = next((row for row in self._custom if row["name"] == normalized["name"]), None)
            if previous:
                previous.update(normalized)
            elif len(self._custom) < 100:
                self._custom.append(dict(normalized, id=uuid4().hex))
            else:
                raise ValueError("自定义预设最多保存 100 个")
            self._save()
            self.selectionChanged.emit()
            self._message = "预设已保存"
        except ValueError as exc:
            self._message = str(exc)
        self.changed.emit()

    @Slot(str)
    def deletePreset(self, identity):
        if not self._busy:
            self._custom = [row for row in self._custom if row["id"] != identity]
            self._save()
            self.selectionChanged.emit()

    @Slot(QUrl)
    def importPlan(self, url):
        if self._busy:
            return
        try:
            data = read_json(url.toLocalFile())
            plan = normalize_plan(data)
            validate_platform_plan(plan, self._platform)
            self._plan = plan
            self._save()
            self.planChanged.emit()
            self._message = "方案已导入"
        except (ValueError, OSError) as exc:
            self._message = str(exc)
        self.changed.emit()

    @Slot(QUrl)
    def exportPlan(self, url):
        try:
            write_json(url.toLocalFile(), normalize_plan(self._plan))
            self._message = "方案已导出"
        except (ValueError, OSError) as exc:
            self._message = str(exc)
        self.changed.emit()

    def _launch(self, action):
        if self._busy or self._closed:
            return
        try:
            config = self._config() if action != "recover" else {}
            if action == "run":
                plan = normalize_plan(self._plan)
                validate_platform_plan(plan, config["platform"])
                if self.owner.viewingSession:
                    raise ValueError("请先关闭正在查看的历史记录，再开始弱网测试")
            run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:8]
            request = dict(action=action, config=config, plan=self._plan, root=str(self.root), run_id=run_id)
            folder = self.root / "runs" / run_id
            request_path = folder / "request.json"
            write_json(request_path, request)
            command = ([sys.executable, "--weak-network-worker"] if getattr(sys, "frozen", False)
                       else [sys.executable, "-m", "perfzy.network.worker"])
            error_file = (folder / "worker.log").open("w", encoding="utf-8")
            try:
                process = subprocess.Popen(command + ["--request", str(request_path)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=error_file,
                    text=True, encoding="utf-8", errors="replace", cwd=str(RESOURCE_ROOT),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            finally:
                error_file.close()
            self._process = process
            self._action = action
            self._busy = True
            self._message = "正在检测连接…" if action == "probe" else "正在处理网络连接…"
            if action == "run":
                self._events = []
                self._report = ""
            self._heartbeat.start()
            self._send("ping")

            def read_output():
                for line in process.stdout:
                    try:
                        event = json.loads(line)
                        if isinstance(event, dict):
                            self.received.emit(event)
                    except ValueError:
                        continue
                code = process.wait()
                process.stdout.close()
                self.exited.emit(code)

            threading.Thread(target=read_output, daemon=True, name="PerfZY-WeakNetwork").start()
        except (ValueError, OSError) as exc:
            self._message = str(exc)
        self.changed.emit()

    @Slot()
    def probe(self): self._launch("probe")

    @Slot()
    def start(self): self._launch("run")

    @Slot()
    def recover(self): self._launch("recover")

    def _send(self, command):
        if self._process is not None and self._process.poll() is None:
            try:
                self._process.stdin.write(json.dumps(dict(command=command)) + "\n")
                self._process.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass

    @Slot()
    def stop(self):
        self._send("stop")
        self._message = "正在停止并恢复网络…"
        self.changed.emit()

    @Slot()
    def skip(self): self._send("skip")

    @Slot()
    def openReport(self):
        if self.hasReport:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._report))

    @Slot()
    def openFolder(self):
        self.root.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.root)))

    def stop_for_capture(self):
        if self._busy:
            self._stop_capture = True
            self.stop()
            return True
        return False

    def begin_capture(self):
        self._capture_events = []
        if self._running and self._latest_stage:
            self._capture_events.append(dict(self._latest_stage, elapsed=0,
                                             title="采集开始时的网络条件"))

    def capture_snapshot(self):
        return deepcopy(dict(events=self._capture_events, scope=self._scope,
                             running=self._running, stats=self._stats))

    @Slot(object)
    def _receive(self, event):
        if self._closed:
            return
        kind = event.get("type")
        if kind == "probe":
            result = event.get("result", {})
            self._native = result.get("profiles", [])
            reasons = result.get("issues", [])
            reason = result.get("blocked_reason") or result.get("error") or result.get("message") or "；".join(reasons)
            self._message = ("连接可用。" + result.get("scope", self.guide)
                             if result.get("ready") else "连接暂不可用。" + (reason or "请查看依赖和管理员权限"))
            self.selectionChanged.emit()
        elif kind == "status":
            self._stats = event.get("stats", {})
            self._remaining = float(event.get("remaining", 0))
        else:
            self._message = event.get("message") or event.get("title") or self._message
            self._events.append(event)
            if self.owner.collecting:
                self._capture_events.append(dict(event, elapsed=self.owner.duration))
            if kind == "stage":
                self._running = True
                self._latest_stage = event
                self._stage, self._loop = event["stage"], event["loop"]
                self._remaining = event["seconds"]
                self._scope = event.get("scope", "")
            if kind in {"restoring", "finished", "error"}:
                self._running = False
            if kind == "finished":
                self._report = event.get("report", "")
        self.changed.emit()

    @Slot(int)
    def _exit(self, code):
        self._heartbeat.stop()
        self._busy = self._running = False
        if self._process:
            self._process.stdin.close()
        self._process = None
        if code and not self._events:
            self._message = "弱网进程未能启动，请打开记录目录查看 worker.log"
        self.changed.emit()
        if self._stop_capture and not self._closed:
            self._stop_capture = False
            self.owner.toggleCollection()

    def shutdown(self):
        self._closed = True
        self._heartbeat.stop()
        process = self._process
        if process and process.poll() is None:
            self._send("stop")
            process.stdin.close()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=5)
