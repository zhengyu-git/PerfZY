"""Capture a USB atrace recording and decode the scheduler's actual transitions."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
import time


_HEADER = re.compile(
    r"^\s*(?P<comm>.+)-(?P<tid>\d+)\s+(?:\(\s*(?P<tgid>[\d-]+)\s*\)\s+)?"
    r"\[(?P<cpu>\d+)\]\s+(?:\S+\s+)?(?P<time>\d+\.\d+):\s+"
    r"(?P<event>[\w/]+):\s*(?P<data>.*)$"
)
_SWITCH = re.compile(r"prev_comm=(.*?) prev_pid=(\d+) .*?prev_state=(\S+)\s+==>\s+next_comm=(.*?) next_pid=(\d+)")
_WAKE = re.compile(r"comm=(.*?) pid=(\d+)")
_FREQ = re.compile(r"state=(\d+) cpu_id=(\d+)")


def capture_atrace(adb, serial, package, destination, duration, run, stop=None, status=None):
    base = [adb, "-s", serial]
    try:
        path = run([*base, "get-devpath"], timeout=6).decode(errors="replace").strip()
    except RuntimeError:
        path = ""
    # Windows ADB can omit the USB bus path. The -d selector positively identifies
    # a single USB transport even when no topology string is available.
    if not path.startswith("usb:"):
        try:
            usb = run([adb, "-d", "get-serialno"], timeout=6).decode(errors="replace").strip()
        except RuntimeError:
            usb = ""
        if usb != serial:
            raise RuntimeError("Systrace 需要 USB 设备。请选中 USB 连接的 Android 设备。")
    shell = [*base, "shell", "-T"]
    api = run([*shell, "getprop", "ro.build.version.sdk"], timeout=6).strip()
    if not api.isdigit() or int(api) < 21:
        raise RuntimeError("Systrace 需要 Android 5.0 或更高版本。")
    categories = run([*shell, "atrace", "--list_categories"], timeout=8).decode(errors="replace")
    offered = {key for key, description in re.findall(r"^\s*(\w+)\s+-\s+([^\r\n]+)", categories, re.M)
               if "requires root" not in description.lower() and "not supported" not in description.lower()}
    if "sched" not in offered:
        raise RuntimeError("设备没有向 ADB 开放 sched 调度事件。")
    wanted = [key for key in ("sched", "freq", "idle", "gfx", "view", "am", "wm") if key in offered]
    with destination.open("wb") as stream:
        run([*shell, "atrace", "--async_start", "-b", "8192", "-a", package, *wanted], timeout=15)
        started = time.monotonic()
        try:
            if status:
                status("recording", f"Systrace 正在录制，可提前停止，计划 {duration} 秒。")
            if stop is None:
                time.sleep(duration)
            else:
                stop.wait(duration)
        finally:
            elapsed = time.monotonic() - started
            if status:
                status("saving", "正在取回设备的 Systrace 调度记录。")
            run([*shell, "atrace", "--async_stop"], stdout=stream, timeout=60)
    with destination.open("rb") as stream:
        if not any(b"sched_switch:" in line for line in stream):
            raise RuntimeError("设备没有返回线程调度事件。请检查系统跟踪权限。")
    return {"planned_seconds": duration, "duration": round(elapsed, 3), "categories": wanted}


def read_atrace(path: Path, timeline, target_pids=()):
    running = {}
    waiting = {}
    stacks = defaultdict(list)
    owners = {}
    target_pids = set(target_pids)
    first = last = None

    def thread(tid, name):
        return timeline.thread(str(tid), name or f"TID {tid}")

    def finish_wait(tid, now, *, waking=False):
        previous = waiting.pop(tid, None)
        if previous:
            start, state, idx = previous
            if now > start:
                # If the runnable transition was not captured, its timestamp is unknown.
                label = "Off CPU（唤醒点缺失）" if not waking and state in {"Sleep", "Uninterruptible"} else state
                timeline.states.append([start, now, idx, label, -1])

    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if "entries-in-buffer/entries-written" in line:
                counts = re.search(r":\s*(\d+)\s*/\s*(\d+)", line)
                if counts and int(counts[1]) < int(counts[2]):
                    timeline.note("内核环形缓冲区发生覆盖，时间线显示实际保留的部分。")
            if "LOST " in line and "EVENTS" in line:
                # A missing switch/exit breaks continuity on the affected tracks.
                running.clear()
                waiting.clear()
                stacks.clear()
                timeline.note("跟踪标记了事件丢失；跨缺口的状态和作用域已跳过。")
                continue
            event = _HEADER.match(line)
            if not event:
                continue
            absolute = float(event["time"])
            if first is None:
                first = absolute
            now = round((absolute - first) * 1000, 5)
            last = max(last or 0, now)
            name, data = event["event"], event["data"].strip()
            cpu, tid = int(event["cpu"]), int(event["tid"])
            tgid = event["tgid"]
            if tid and tgid and tgid.isdigit():
                owners[str(tid)] = tgid
            if name == "sched_switch" and (m := _SWITCH.search(data)):
                prev, nxt = int(m[2]), int(m[5])
                started = running.get(cpu)
                if started and started[0] == prev and now > started[1]:
                    timeline.states.append([started[1], now, started[2], "Running", cpu])
                if prev:
                    state = m[3].rstrip("+")
                    label = {"R": "Runnable", "S": "Sleep", "D": "Uninterruptible"}.get(state, state)
                    waiting[prev] = (now, label, thread(prev, m[1]))
                finish_wait(nxt, now)
                idx = thread(nxt, m[4]) if nxt else timeline.thread(f"idle:{cpu}", f"Idle · CPU {cpu}")
                running[cpu] = (nxt, now, idx)
            elif name in {"sched_wakeup", "sched_wakeup_new"} and (m := _WAKE.search(data)):
                if "success=0" in data.split():
                    continue
                awakened = int(m[2])
                if awakened not in waiting or waiting[awakened][1] != "Runnable":
                    if any(active[0] == awakened for active in running.values()):
                        continue
                    finish_wait(awakened, now, waking=True)
                    waiting[awakened] = (now, "Runnable", thread(awakened, m[1]))
            elif name in {"cpu_frequency", "power_frequency"} and (m := _FREQ.search(data)):
                timeline.frequencies.append([now, int(m[2]), int(m[1])])
            elif name in {"tracing_mark_write", "print", "0"}:
                parts = data.split("|", 2)
                if parts[0] == "B" and len(parts) == 3:
                    if parts[1].isdigit():
                        owners[str(tid)] = parts[1]
                    stack = stacks[tid]
                    scope = parts[2] if not target_pids or parts[1] in target_pids else None
                    stack.append((now, scope, len(stack)))
                elif parts[0] == "E" and stacks[tid]:
                    start, scope, depth = stacks[tid].pop()
                    if scope and start < now:
                        timeline.scope(start, now, thread(tid, event["comm"].strip()), scope, depth)
    if not timeline.states and not timeline.events and not timeline.frequencies:
        raise ValueError("未解析到可查看的 Systrace 事件。")
    labels = {identity: label for identity, label in timeline.threads}
    for row in timeline.threads:
        owner = owners.get(row[0])
        if owner:
            row.extend([owner, labels.get(owner, "")])
    timeline.source = "Android · Systrace / atrace"

