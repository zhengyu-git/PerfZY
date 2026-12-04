"""Local deep recordings and portable reports for test runners in any language."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import signal
import sys
from threading import Event

from ..collectors.discovery import discover_all
from ..collectors.targets import discover_targets
from ..runtime_paths import WORK_ROOT
from .deep_report import export_report
from .deep_trace import (TRACE_MODES, capture_trace, import_atrace, import_ios_frames, import_perfetto,
                         import_unity, import_unreal, list_traces, trace_path)


def parser():
    cli = argparse.ArgumentParser(description="PerfZY 本地深度采集，结果以 JSON 输出。")
    cli.add_argument("--root", type=Path, default=WORK_ROOT / "data" / "deep-analysis",
                     help="保存跟踪记录的目录")
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("devices", help="列出设备的精确标识")
    targets = commands.add_parser("targets", help="列出指定设备的应用")
    targets.add_argument("--device", required=True)
    run = commands.add_parser("record", help="录制当前运行的目标应用")
    run.add_argument("--device", required=True)
    run.add_argument("--target", required=True, help="targets 返回的应用标识")
    run.add_argument("--mode", choices=[key for key, mode in TRACE_MODES.items() if mode.platform], required=True)
    run.add_argument("--seconds", type=int, default=10)
    run.add_argument("--device-ip", help="iOS Unreal 使用的手机 Wi-Fi IPv4")
    run.add_argument("--frame-only", action="store_true", help="移动 Unreal 仅请求帧通道")
    run.add_argument("--screenshots", action="store_true")
    run.add_argument("--system-tracks", action="store_true")
    run.add_argument("--frequency", type=int, default=1000)
    run.add_argument("--unwind", choices=["fp", "dwarf"], default="fp")
    run.add_argument("--symbols", help="Android Simpleperf 主机调试符号目录")
    commands.add_parser("list", help="列出本地记录")
    imported = commands.add_parser("import", help="导入 Unreal、Unity、Android 系统跟踪或 iOS frames.json")
    imported.add_argument("file", type=Path)
    report = commands.add_parser("report", help="导出可分享的离线 HTML")
    report.add_argument("id", help="录制或导入后返回的记录 id")
    report.add_argument("--output", type=Path)
    report.add_argument("--insights", type=Path, help="UnrealInsights.exe 的路径，仅解析 Unreal 需要")
    return cli


def dispatch(args):
    root = args.root
    if args.command == "list":
        return list_traces(root)
    if args.command == "import":
        if args.file.suffix.casefold() == ".json":
            return import_ios_frames(root, args.file)
        if args.file.suffix.casefold() in {".perfetto-trace", ".pftrace"}:
            return import_perfetto(root, args.file)
        if args.file.suffix.casefold() in {".atrace", ".systrace"}:
            return import_atrace(root, args.file)
        if args.file.suffix.casefold() == ".utrace":
            return import_unreal(root, args.file)
        return import_unity(root, args.file)
    if args.command == "report":
        record = next((row for row in list_traces(root) if row["id"] == args.id), None)
        if not record:
            raise ValueError("该目录中没有选中的记录。")
        raw = trace_path(root, args.id, record["mode"])
        output = args.output or raw.with_name("analysis.html")
        if output.suffix.casefold() not in {".htm", ".html"}:
            raise ValueError("请指定 .html 报告文件。")
        return {"report": str(export_report(root, record, output, args.insights).resolve())}

    devices = discover_all()
    if args.command == "devices":
        return [{"id": d.id, "platform": d.platform.value, "name": d.name} for d in devices if d.connected]
    device = next((d for d in devices if d.connected and d.id == args.device), None)
    if not device:
        raise ValueError("设备未连接，请从 devices 选择设备标识。")
    targets = discover_targets(device, strict=True)
    if args.command == "targets":
        return [{"id": t.id, "name": t.name, "pid": t.process_id} for t in targets]
    target = next((t for t in targets if t.id == args.target), None)
    if not target:
        raise ValueError("应用未找到，请从 targets 选择应用标识。")
    stop = Event()
    options = {"device_ip": args.device_ip or "", "cpu_events": not args.frame_only, "screenshots": args.screenshots,
               "system_tracks": args.system_tracks, "frequency": args.frequency, "unwind": args.unwind, "symbols": args.symbols}
    interruptible = args.mode.endswith(("_unreal", "_unity")) or args.mode in {"ios_frames", "android_systrace"}
    previous = signal.signal(signal.SIGINT, lambda *_: stop.set()) if interruptible else None
    try:
        return capture_trace(root, args.mode, device, target, args.seconds, stop,
                             lambda phase, message: print(message, file=sys.stderr, flush=True), options)
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)


def main():
    try:
        result = dispatch(parser().parse_args())
    except (ValueError, RuntimeError, OSError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

