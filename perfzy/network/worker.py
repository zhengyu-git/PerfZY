"""Own network resources in a child process and restore on control-pipe EOF."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import threading
import time

import psutil

from .plans import normalize_plan, validate_platform_plan
from .storage import read_json, write_json, write_report


class Controls:
    def __init__(self, stream):
        self.stop = threading.Event()
        self.skip = threading.Event()
        self.last_ping = time.monotonic()
        threading.Thread(target=self._read, args=(stream,), daemon=True).start()

    def _read(self, stream):
        try:
            for line in stream:
                self.last_ping = time.monotonic()
                try:
                    command = json.loads(line).get("command")
                except (ValueError, AttributeError):
                    continue
                if command == "stop":
                    self.stop.set()
                elif command == "skip":
                    self.skip.set()
        finally:
            self.stop.set()

    def cancelled(self):
        if time.monotonic() - self.last_ping > 15:
            self.stop.set()
        return self.stop.is_set()


class RunLock:
    def __init__(self, root):
        self.path = Path(root) / "worker.lock"
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("a+b")
        if not self.path.stat().st_size:
            self.file.write(b"0")
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            raise RuntimeError("已有 PerfZY 弱网任务正在运行，请先在原窗口恢复网络") from exc
        return self

    def __exit__(self, *_):
        self.file.close()


def backend_for(config):
    if config["platform"] == "ios":
        from .ios import IosBackend
        return IosBackend(config)
    from .windows import WindowsBackend
    return WindowsBackend(config)


def probe(config):
    if config["platform"] == "android":
        from .android import AndroidRelay
        from .windows import WindowsBackend
        result = AndroidRelay(config).probe()
        driver = WindowsBackend(dict(pid=os.getpid())).probe()
        result["driver"] = driver
        result["ready"] = result.get("ready", True) and driver.get("ready", False)
        if not driver.get("ready"):
            result["issues"] = list(result.get("issues", [])) + [driver.get("error") or driver.get("message") or "Windows 网络控制驱动不可用，请以管理员身份启动 PerfZY"]
        return result
    return backend_for(config).probe()


def recover_saved(root):
    path = root / "recovery.json"
    saved = read_json(path, {})
    if not saved:
        return
    try:
        process = psutil.Process(int(saved.get("worker_pid", 0)))
        if process.create_time() == saved.get("worker_create_time"):
            raise RuntimeError("原弱网进程仍在运行，请在原窗口点击恢复网络")
    except (psutil.NoSuchProcess, ValueError):
        pass
    if saved.get("android"):
        from .android import recover
        recover(saved["android"])
    elif saved.get("config", {}).get("platform") == "ios":
        result = probe(saved["config"])
        if result.get("active"):
            raise RuntimeError("设备仍有网络条件开启，请在设备开发者设置中检查后重新检测")
    path.unlink(missing_ok=True)


def execute(request, controls, send):
    root = Path(request["root"])
    config = request.get("config", {})
    action = request.get("action", "run")
    if action == "probe":
        send(dict(type="probe", result=probe(config)))
        return
    with RunLock(root):
        if action == "recover":
            recover_saved(root)
            send(dict(type="restored", title="网络恢复完成"))
            return
        if read_json(root / "recovery.json", {}):
            raise RuntimeError("发现上次未完成的网络恢复，请先点击恢复上次网络")
        plan = normalize_plan(request["plan"])
        validate_platform_plan(plan, config["platform"])
        if config["platform"] == "android":
            probe(config)
        run_dir = root / "runs" / request["run_id"]
        run_dir.mkdir(parents=True, exist_ok=True)
        events = []
        record = dict(config=config, plan=plan, events=events, result="正在启动", scope="")
        backend = relay = None
        failure = ""
        cleanup_errors = []
        journal_stop = threading.Event()
        journal_error = []
        ownership = dict(config=config, worker_pid=os.getpid(),
                         worker_create_time=psutil.Process().create_time())

        def event(kind, title, **fields):
            row = dict(type=kind, title=title, time=datetime.now().astimezone().isoformat(timespec="seconds"),
                       monotonic=time.monotonic(), **fields)
            events.append(row)
            try:
                write_json(run_dir / "run.json", record)
            except OSError as exc:
                journal_error.append(str(exc))
                controls.stop.set()
            send(row)

        journal_lock = threading.Lock()

        def save_android_recovery(value):
            with journal_lock:
                ownership["android"] = value
                write_json(root / "recovery.json", ownership)

        def journal():
            while not journal_stop.wait(.2):
                try:
                    with journal_lock:
                        write_json(root / "recovery.json", ownership)
                except Exception as exc:
                    journal_error.append(str(exc))
                    controls.stop.set()
                    return

        write_json(root / "recovery.json", ownership)
        journal_thread = threading.Thread(target=journal, daemon=True)
        journal_thread.start()
        try:
            event("starting", "正在建立弱网连接")
            if config["platform"] == "android":
                from .android import AndroidRelay
                relay = AndroidRelay(dict(config, recovery_callback=save_android_recovery), stop_event=controls.stop)
                pid = relay.open()
                backend = backend_for(dict(config, pid=pid))
                record["scope"] = relay.snapshot().get("scope", "所选 Android 手机")
            else:
                backend = backend_for(config)
            if controls.cancelled():
                return
            backend.open()
            record["scope"] = record["scope"] or backend.snapshot().get("scope", "所选 Windows 进程")
            for loop in range(plan["repeat"]):
                for index, stage in enumerate(plan["stages"]):
                    if controls.cancelled():
                        break
                    controls.skip.clear()
                    backend.apply(stage["profile"])
                    started = time.monotonic()
                    event("stage", stage["profile"]["name"], profile=stage["profile"],
                          stage=index + 1, loop=loop + 1, seconds=stage["seconds"], scope=record["scope"])
                    while not controls.cancelled() and not controls.skip.is_set():
                        remaining = stage["seconds"] - (time.monotonic() - started)
                        if remaining <= 0:
                            break
                        status = backend.snapshot()
                        if status.get("last_error"):
                            raise RuntimeError(status["last_error"])
                        if relay is not None:
                            phone = relay.poll()
                            if not phone.get("active"):
                                raise RuntimeError(phone.get("error") or "手机 USB VPN 已断开")
                        send(dict(type="status", remaining=remaining, stats=status,
                                  scope=record["scope"], stage=index + 1, loop=loop + 1))
                        controls.stop.wait(min(.5, remaining))
                    if controls.skip.is_set():
                        event("skip", "跳过当前阶段")
                if controls.cancelled():
                    break
            if journal_error:
                raise RuntimeError("恢复记录写入失败，已停止弱网。" + journal_error[0])
        except Exception as exc:
            failure = str(exc)
            event("error", "弱网任务中断", message=failure)
        finally:
            event("restoring", "正在恢复网络")
            if backend is not None:
                try:
                    record["stats"] = backend.snapshot()
                except Exception:
                    pass
            for resource in (backend, relay):
                if resource is not None:
                    try:
                        resource.close()
                    except Exception as exc:
                        cleanup_errors.append(str(exc))
            journal_stop.set()
            journal_thread.join(timeout=5)
            if relay is not None:
                ownership["android"] = relay.snapshot().get("recovery", {})
            if cleanup_errors:
                write_json(root / "recovery.json", ownership)
                record["result"] = "网络恢复需要处理。" + "；".join(cleanup_errors)
            else:
                (root / "recovery.json").unlink(missing_ok=True)
                record["result"] = "网络已恢复" + ("。任务中断原因为 " + failure if failure else "")
            event("finished", record["result"], restored=not cleanup_errors, error=failure,
                  report=str(run_dir / "report.html"))
            write_report(run_dir / "report.html", record)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True)
    arguments = parser.parse_args(argv)
    request = read_json(arguments.request)
    if not isinstance(request, dict):
        raise ValueError("弱网任务文件无效")
    controls = Controls(sys.stdin)

    def send(value):
        try:
            # Windows redirected stdout can use GBK while the GUI reads UTF-8.
            # ASCII JSON escapes survive either encoding and decode losslessly.
            print(json.dumps(value, ensure_ascii=True), flush=True)
        except (BrokenPipeError, OSError):
            controls.stop.set()

    try:
        execute(request, controls, send)
        return 0
    except Exception as exc:
        send(dict(type="error", title="弱网操作失败", message=str(exc)))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
