from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import socket
from threading import Event

import pytest

from perfzy.collectors import ios
from perfzy.domain.models import Device, Platform, Sample, Target
from perfzy.studio import deep_trace as trace
from perfzy.studio import unreal_trace
from perfzy.studio import deep_report
from perfzy.studio.systrace import read_atrace
from perfzy.studio.ue_report import read_native_export


def record(*_):
    pass


def test_windows_unreal_receives_and_flushes_selected_process_trace(tmp_path, monkeypatch):
    device = Device("windows:local", Platform.WINDOWS, "PC")
    pid = os.getpid()
    target = Target(f"windows:{pid}", device.id, "Game", pid)
    stop = Event()
    phases = []

    def progress(phase, _):
        phases.append(phase)
        assert trace.list_traces(tmp_path) == []
        if phase == "recording":
            stop.set()

    host = "127.0.0.1"
    with socket.socket() as spare:
        spare.bind((host, 0))
        trace_address = spare.getsockname()
    monkeypatch.setattr(unreal_trace, "_TRACE_PORT", trace_address[1])
    with socket.socket() as listener:
        listener.bind((host, 0))
        listener.listen()
        listener.settimeout(4)
        control_port = listener.getsockname()[1]
        monkeypatch.setattr(unreal_trace, "_CONTROL_PORT", control_port)
        header = b"2CRT\x04\x00\x02\x00" + control_port.to_bytes(2, "little") + b"\x04\x06"

        def game():
            control, _ = listener.accept()
            with control, control.makefile("rb") as commands:
                control.settimeout(4)
                assert commands.readline() == b"SendTo 127.0.0.1\n"
                with socket.create_connection(trace_address, timeout=4) as stream:
                    stream.sendall(header + b"trace data")
                    assert commands.readline() == b"Stop\n"
                    stream.sendall(b"final events")

        with ThreadPoolExecutor(max_workers=1) as pool:
            completion = pool.submit(game)
            row = trace.capture_trace(tmp_path, "windows_unreal", device, target, 10, stop, progress)
            completion.result()

    assert phases == ["starting", "recording", "saving"]
    assert row["pid"] == pid and row["note"] == ""
    output = trace.trace_path(tmp_path, row["id"], row["mode"])
    assert output.name == "engine.utrace"
    assert output.read_bytes() == header + b"trace datafinal events"
    assert trace.list_traces(tmp_path) == [row]


def test_android_perfetto_streams_binary_for_only_the_selected_device(tmp_path, monkeypatch):
    device = Device("android:192.168.0.10:5555", Platform.ANDROID, "Phone")
    target = Target(device.id + ":com.example.game", device.id, "Game")
    calls = []
    monkeypatch.setattr(trace, "find_tool", lambda _: "adb.exe")

    def run(command, *, timeout, stdout=None):
        calls.append(command)
        if "pidof" in command:
            return b"1234"
        stdout.write(b"\x0a\x01\x00")

    monkeypatch.setattr(trace, "_run", run)
    row = trace.capture_trace(tmp_path, "android_system", device, target, 5, Event(), record)
    capture = calls[-1]
    assert capture[:6] == ["adb.exe", "-s", "192.168.0.10:5555", "shell", "-T", "perfetto"]
    assert capture[capture.index("--app") + 1] == "com.example.game" and "sched" in capture
    assert trace.trace_path(tmp_path, row["id"], row["mode"]).read_bytes() == b"\x0a\x01\x00"


def test_android_simpleperf_retains_data_and_cleans_the_exact_temporary_file(tmp_path, monkeypatch):
    device = Device("android:phone", Platform.ANDROID, "Phone")
    target = Target(device.id + ":com.example.game", device.id, "Game")
    calls = []
    monkeypatch.setattr(trace, "find_tool", lambda _: "adb.exe")

    def run(command, *, timeout, stdout=None):
        calls.append(command)
        if "pidof" in command:
            return b"1234"
        if "pull" in command:
            Path(command[-1]).write_bytes(b"PERFILE2")
        if "report" in command:
            raise RuntimeError("symbols unavailable")

    monkeypatch.setattr(trace, "_run", run)
    row = trace.capture_trace(tmp_path, "android_cpu", device, target, 5, Event(), record)
    assert "symbols unavailable" in row["note"]
    assert calls[1][-1] == calls[2][-2] == calls[-1][-1]
    assert calls[-1][-3:-1] == ["rm", "-f"]
    assert trace.trace_path(tmp_path, row["id"], row["mode"]).read_bytes() == b"PERFILE2"
    assert not (tmp_path / row["id"] / "hotspots.txt").exists()


def test_ios_deep_capture_keeps_only_observations_and_real_long_frames(tmp_path, monkeypatch):
    device = Device("ios:device", Platform.IOS, "Phone")
    target = Target(device.id + ":com.example.game", device.id, "Game")
    completed = []

    class Collector:
        def start(self, _, __, enabled):
            assert "display_frame_time" in enabled

        def sample(self, elapsed):
            return Sample(elapsed, {"app_cpu": 22, "ios_physical_footprint": 300, "fps": 60},
                          held_keys=frozenset({"fps"}), frames=(
                              {"x": elapsed, "frame_ms": 60},
                              {"x": elapsed, "frame_ms": 15},
                              {"x": elapsed, "frame_ms": -1},
                          ))

        def diagnostics(self):
            return {"metric_sources": {"app_cpu": "Sysmontap"}}

        def stop(self):
            completed.append("stopped")

    class StopAfterOne:
        calls = 0

        def wait(self, _):
            self.calls += 1
            return self.calls > 1

    monkeypatch.setattr(ios, "IOSCollector", Collector)
    row = trace.capture_trace(tmp_path, "ios_frames", device, target, 5, StopAfterOne(), record)
    payload = trace.read_json(trace.trace_path(tmp_path, row["id"], row["mode"]))
    assert completed == ["stopped"]
    assert row["frames"] == 2 and len(row["hotspots"]) == 1
    assert payload["long_frames"][0]["cpu"] == 22
    assert payload["samples"][0]["values"] == {"app_cpu": 22, "ios_physical_footprint": 300}


def test_unreal_import_does_not_publish_missing_or_empty_trace(tmp_path):
    source = tmp_path / "test.utrace"
    records = tmp_path / "records"
    source.touch()
    with pytest.raises(RuntimeError, match="有效文件"):
        trace.import_unreal(records, source)
    assert trace.list_traces(records) == [] and not list(records.iterdir())
    source.write_bytes(b"TRCE example")
    row = trace.import_unreal(records, source)
    assert trace.trace_path(records, row["id"], "unreal").read_bytes() == source.read_bytes()
    assert trace.list_traces(records) == [row]


def test_systrace_clock_thread_states_and_scoped_markers(tmp_path):
    path = tmp_path / "system.atrace"
    path.write_text("\n".join([
        "idle-0 [001] d..2 21.000: sched_switch: prev_comm=idle prev_pid=0 prev_prio=120 prev_state=R ==> next_comm=Game next_pid=7 next_prio=120",
        "Game-7 [001] ...1 21.001: tracing_mark_write: B|7|WorldTick",
        "Game-7 [001] ...1 21.003: tracing_mark_write: E",
        "Game-7 [001] d..2 21.004: sched_switch: prev_comm=Game prev_pid=7 prev_prio=120 prev_state=S ==> next_comm=idle next_pid=0 next_prio=120",
        "idle-0 [001] d..2 21.008: sched_wakeup: comm=Game pid=7 prio=120 target_cpu=1",
        "idle-0 [001] d..2 21.011: sched_switch: prev_comm=idle prev_pid=0 prev_prio=120 prev_state=R ==> next_comm=Game next_pid=7 next_prio=120",
        "Game-7 [001] ...1 21.011: cpu_frequency: state=1000000 cpu_id=1",
        "Other-9 [002] ...1 21.012: tracing_mark_write: B|9|OtherApp",
        "Other-9 [002] ...1 21.013: tracing_mark_write: E",
    ]), encoding="utf-8")
    timeline = deep_report.Timeline()
    read_atrace(path, timeline, ["7"])
    tid = timeline.thread("7", "Game")
    assert timeline.names == ["WorldTick"] and timeline.events[0][:3] == [1, 3, tid]
    assert [r for r in timeline.states if r[2] == tid] == [
        [0, 4, tid, "Running", 1], [4, 8, tid, "Sleep", -1], [8, 11, tid, "Runnable", -1]]
    assert timeline.frequencies == [[11, 1, 1000000]]


def test_native_frame_boundaries_and_cpu_stacks_use_one_trace_clock(tmp_path):
    output = tmp_path / "timing.txt"
    output.write_text("PerfZY UE TraceServices 1\nP\tWin64\nF\t1.001\t1.025\t9\t0\n"
                      "F\t1.007\t1.024\t4\t1\nT\t2\t88\tGameThread\nN\t22\tFEngineLoop::Tick\n"
                      "E\t1.000\t1.026\t2\t22\t0\nK\t1.01\t2\t0x1000\n"
                      "C\t1.002\t1.015\t3\t88\nDone\n", encoding="utf-8")
    timeline = deep_report.Timeline()
    read_native_export(output, timeline)
    assert timeline.frames == [[1001, 1025, 9]] and timeline.render_frames == [[1007, 1024, 4]]
    assert timeline.events[0][:2] == [1000, 1026]
    assert timeline.stacks == [[1010, 0, ["0x1000"]]]
    assert timeline.states[0][2:] == [0, "Running", 3]


def test_unity_import_and_share_report_escapes_engine_strings(tmp_path):
    path = tmp_path / "player.pzyunity"
    path.write_text('PerfZY Unity Profiler 1\n{"kind":"frame","frame":27,"start":811,"duration":19}\n'
                    '{"kind":"event","thread":"5","threadName":"Main","name":"</script><marker>",'
                    '"start":813,"duration":4,"depth":1}\n', encoding="utf-8")
    root = tmp_path / "recordings"
    record = trace.import_unity(root, path)
    html = deep_report.export_report(root, record, tmp_path / "report.html").read_text(encoding="utf-8")
    assert '"frames":[[0.0,19.0,27]]' in html
    assert r'\u003c/script>\u003cmarker>' in html and "</script><marker>" not in html
    assert "/*__DATA__*/" not in html and "/*__VIEWER__*/" not in html


def test_android_systrace_refuses_network_only_device_before_recording(tmp_path):
    from perfzy.studio.systrace import capture_atrace

    def network(command, **kwargs):
        if "get-devpath" in command:
            return b"unknown"
        assert command[1:] == ["-d", "get-serialno"]
        raise RuntimeError("no USB device")

    with pytest.raises(RuntimeError, match="USB"):
        capture_atrace("adb", "192.0.2.1:5555", "com.example.app", tmp_path/"trace", 5, network)
    assert not (tmp_path/"trace").exists()


def test_android_unreal_usb_receives_its_stream_and_releases_only_its_mapping(tmp_path):
    from perfzy.studio.mobile_unreal import capture_android_unreal

    stop = Event()
    host = None
    client = None
    calls = []

    def adb(args, **kwargs):
        nonlocal host, client
        calls.append(args)
        if "--no-rebind" in args:
            host = int(args[-1].split(":")[1])
        elif "Trace.Send" in args[-1]:
            assert "frame" in args[-1] and "cpu" not in args[-1]
            assert args[args.index("-p") + 1] == "com.example.game"
            client = socket.create_connection(("127.0.0.1", host))
            client.sendall(b"ECRT\x03\x02events")
        elif "Trace.Stop" in args[-1]:
            client.sendall(b"tail")
            client.close()
        elif "--list" in args:
            return f"UsbFfs tcp:1999 tcp:4321\nUsbFfs tcp:1981 tcp:{host}\n".encode()
        return b""

    def progress(phase, _):
        if phase == "recording":
            stop.set()

    raw = tmp_path / "engine.utrace"
    capture_android_unreal("adb", "serial", "com.example.game", raw, 90, stop, progress, {"cpu_events": False}, adb)
    assert raw.read_bytes() == b"ECRT\x03\x02eventstail"
    assert [row[-1] for row in calls if "--remove" in row] == ["tcp:1981"]


@pytest.mark.parametrize("platform", [Platform.ANDROID, Platform.IOS])
def test_paired_unity_player_saves_session_and_offline_report(tmp_path, monkeypatch, platform):
    import json
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    device = Device(platform.value + ":test", platform, "Phone")
    target = Target(device.id + ":com.example.game", device.id, "Game")
    root = tmp_path / "records"

    def editor(phase, _):
        if phase != "waiting":
            return
        folder = next(tmp_path.glob("perfzy-unity-*"))
        settings = json.loads((folder / "request.json").read_text(encoding="utf-8"))
        assert settings["platform"] == platform.value and settings["seconds"] == 90
        assert target.id in settings["target"]
        (folder / "capture.pzyunity").write_text(
            'PerfZY Unity Profiler 1\n{"kind":"frame","start":5,"duration":12,"frame":4}\n', encoding="utf-8")
        (folder / "result.json").write_text(json.dumps({"frames": 1, "missed": 2, "player": "Player",
                                                       "duration": 2.5, "note": ""}), encoding="utf-8")

    row = trace.capture_trace(root, platform.value + "_unity", device, target, 90, Event(), editor)
    assert row["frames"] == 1 and row["missed_frames"] == 2 and not list(tmp_path.glob("perfzy-unity-*"))
    html = deep_report.export_report(root, row, tmp_path / "shared.html").read_text(encoding="utf-8")
    assert '"frames":[[0.0,12.0,4]]' in html and '缓冲区覆盖' in html


def test_ios_full_record_remains_readable_above_settings_size_limit(tmp_path):
    import json
    path = tmp_path / "frames.json"
    path.write_text(json.dumps({"frames": [{"elapsed": 2, "frame_ms": 17.5}], "padding": "x" * (4 * 1024 * 1024)}))
    timeline = deep_report.Timeline()
    deep_report._read_ios(path, timeline)
    assert timeline.frames == [[1982.5, 2000, 1]]


def test_open_existing_report_upgrades_the_reader_and_keeps_saved_view(tmp_path, monkeypatch):
    import json

    source = tmp_path / "record.pzyunity"
    source.write_text('PerfZY Unity Profiler 1\n{"kind":"frame","frame":1,"start":0,"duration":15}\n')
    root = tmp_path / "records"
    row = trace.import_unity(root, source)
    output = trace.trace_path(root, row["id"], row["mode"]).with_name("analysis.html")
    timeline = deep_report.Timeline()
    timeline.frames = [[0, 15, 1]]
    payload = dict(timeline.payload("历史报告"), scenes=[["复查", 3, 9]], view={"range": [3, 9]})
    output.write_text('<script type="application/json" id="record">' + json.dumps(payload) + '</script>')
    monkeypatch.setattr(deep_report, "export_report", lambda *_: pytest.fail("旧记录无需再次解析"))
    assert deep_report.report_for_viewing(root, row, output) == output
    html = output.read_text(encoding="utf-8")
    saved = json.loads(html.partition('<script type="application/json" id="record">')[2].partition("</script>")[0])
    assert saved == payload and 'id="rankList"' in html
    monkeypatch.setattr(deep_report, "render_report", lambda *_: pytest.fail("同一版查看器可直接打开"))
    assert deep_report.report_for_viewing(root, row, output) == output


def test_open_truncated_or_stale_report_rebuilds_from_recording(tmp_path):
    source = tmp_path / "trace.pzyunity"
    source.write_text('PerfZY Unity Profiler 1\n{"kind":"frame","frame":9,"start":0,"duration":24}\n')
    root = tmp_path / "records"
    row = trace.import_unity(root, source)
    raw = trace.trace_path(root, row["id"], row["mode"])
    output = raw.with_name("analysis.html")
    marker, _, _ = deep_report._viewer_parts()
    output.write_text(marker)
    deep_report.report_for_viewing(root, row, output)
    assert '"frames":[[0.0,24.0,9]]' in output.read_text(encoding="utf-8")
    raw.write_text('PerfZY Unity Profiler 1\n{"kind":"frame","frame":10,"start":0,"duration":16}\n')
    os.utime(output, (1, 1))
    deep_report.report_for_viewing(root, row, output)
    assert '"frames":[[0.0,16.0,10]]' in output.read_text(encoding="utf-8")


def test_import_perfetto_rejects_text_and_preserves_binary_source(tmp_path):
    source = tmp_path / "sample.pftrace"
    source.write_bytes(b"invalid trace")
    with pytest.raises(ValueError, match="二进制"):
        trace.import_perfetto(tmp_path / "records", source)
    source.write_bytes(b"\x0a\x02\x40\x01")
    row = trace.import_perfetto(tmp_path / "records", source)
    assert row["mode"] == "android_system"
    assert trace.trace_path(tmp_path / "records", row["id"], row["mode"]).read_bytes() == source.read_bytes()


def test_open_ios_resource_only_json_from_disk(tmp_path):
    source = tmp_path / "frames.json"
    source.write_text('{"frames":[],"samples":[{"elapsed":2,"values":{"app_cpu":21.5}}]}', encoding="utf-8-sig")
    root = tmp_path / "records"
    row = trace.import_ios_frames(root, source)
    html = deep_report.export_report(root, row, tmp_path / "ios.html").read_text("utf-8")
    assert row["mode"] == "ios_frames" and '"frames":[]' in html and '"应用 CPU (%)":[[2000.0,21.5]]' in html
    source.write_text('{"samples":[]}', encoding="utf-8")
    with pytest.raises(ValueError, match="没有可查看"):
        trace.import_ios_frames(root, source)


def test_systrace_early_stop_retrieves_record_and_omits_root_only_categories(tmp_path):
    from perfzy.studio.systrace import capture_atrace
    stop = Event()
    calls = []

    def adb(command, **kwargs):
        calls.append(command)
        if "get-devpath" in command:
            raise RuntimeError("transport topology not reported")
        if "get-serialno" in command:
            return b"phone"
        if "getprop" in command:
            return b"21"
        if "--list_categories" in command:
            return b"sched - CPU Scheduling\nfreq - CPU Frequency [requires root]\n"
        if "--async_stop" in command:
            kwargs["stdout"].write(b"game-7 [001] 5.001: sched_switch: prev_comm=Game prev_pid=7 prev_prio=120 prev_state=S ==> next_comm=idle next_pid=0\n")
        return b""

    path = tmp_path / "phone.atrace"
    details = capture_atrace("adb", "phone", "com.example.game", path, 90, adb, stop,
                             lambda phase, _: stop.set() if phase == "recording" else None)
    assert details["duration"] < 2 and details["categories"] == ["sched"]
    assert calls[-1][-1] == "--async_stop"
    imported = trace.import_atrace(tmp_path / "imports", path)
    assert imported["original_name"] == "phone.atrace" and imported["mode"] == "android_systrace"
