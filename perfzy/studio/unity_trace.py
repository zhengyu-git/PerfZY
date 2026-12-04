"""Receive only a Unity Profiler session explicitly paired in the local editor."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import time

from .storage import read_json, write_json
from .ue_report import _preview_file


def capture_unity(device, target, destination, duration, stop, status, options):
    with tempfile.TemporaryDirectory(prefix="perfzy-unity-", ignore_cleanup_errors=True) as temp:
        folder = Path(temp)
        write_json(folder / "request.json", {"platform": device.platform.value.lower(), "device": device.name,
                   "target": target.name + " · " + target.id, "seconds": duration, "events": options.get("cpu_events", True)})
        status("waiting", "请在同一电脑的 Unity Profiler 选中手机 Player，再点 Tools → PerfZY → Record mobile Player，核对设备和应用。")
        deadline = time.monotonic() + 120
        active = stopping = False
        last_watch = stamp = None
        while not (folder / "result.json").is_file():
            now = time.monotonic()
            if not active and (folder / "started.json").is_file():
                player = read_json(folder / "started.json").get("player") or "Unity Player"
                status("recording", f"正在接收 {player} 的 Profiler 帧。")
                active = True
                deadline = now + duration + 30
            if stop.is_set() and not stopping:
                (folder / "stop").touch()
                if not active and not (folder / "claimed").exists():
                    raise RuntimeError("已取消等待 Unity Player。")
                status("saving", "正在等待 Unity Profiler 写完本次记录。")
                stopping = True
                deadline = min(deadline, now + 20)
            if now >= deadline:
                (folder / "stop").touch()
                raise RuntimeError("Unity 编辑器未完成本次录制。请核对两份编辑器脚本、手机 Player 连接和 Unity 控制台。")
            if active and options.get("_publish"):
                watched = tuple(options["_watch"]())
                if watched != last_watch:
                    pending = folder / "watch.new"
                    pending.write_text("\n".join(watched), encoding="utf-8-sig")
                    try:
                        pending.replace(folder / "watch.txt")
                        last_watch = watched
                    except PermissionError:
                        pass
                try:
                    preview = folder / "preview.tsv"
                    next_stamp = preview.stat().st_mtime_ns
                    if next_stamp != stamp:
                        payload = _preview_file(preview)
                        payload["source"] = "Unity CPU 帧"
                        options["_publish"](payload)
                        stamp = next_stamp
                except (FileNotFoundError, PermissionError):
                    pass
            time.sleep(.2)
        with (folder / "result.json").open(encoding="utf-8-sig") as stream:
            result = json.load(stream)
        raw = folder / "capture.pzyunity"
        frames = int(result.get("frames") or 0)
        if frames <= 0 or not raw.is_file():
            raise RuntimeError(result.get("note") or "已配对 Unity Player，但没有收到新的 CPU 帧。")
        with raw.open("rb") as stream:
            if stream.readline(100).strip() != b"PerfZY Unity Profiler 1":
                raise ValueError("Unity 编辑器返回的帧文件格式无效。")
        shutil.copyfile(raw, destination)
        missed = int(result.get("missed") or 0)
        notes = [result.get("note"), "设备和应用由操作人在 Unity 编辑器中与当前 Player 核对。"]
        if missed:
            notes.append(f"Unity Profiler 有 {missed} 帧不可读或已被历史缓冲区覆盖。")
        return {"duration": round(float(result["duration"]), 3), "frames": frames, "player": result.get("player", ""),
                "missed_frames": missed, "note": " ".join(filter(None, notes))}

