from types import SimpleNamespace

import pytest

from perfzy.application.charts import DEFAULT_CHART_ORDER, build_chart_catalog
from perfzy.collectors import windows_system
from perfzy.collectors.ios_frames import FRAME_SOURCE
from perfzy.collectors.ios_sampling import sampling_plan
from perfzy.domain.jank import DISPLAY_FRAME_METRICS
from perfzy.domain.models import Platform
from perfzy.reporting import _report_payload
from test_android_collector import DISPLAY, PID, make_collector as android_collector
from test_ios_collector import make_collector as ios_collector
from test_windows_collector import make_collector as windows_collector, v2_frame_row


@pytest.mark.parametrize("platform", tuple(Platform))
def test_metric_names_match_catalog_and_report(platform):
    catalog = build_chart_catalog(platform, DEFAULT_CHART_ORDER, set(), DISPLAY_FRAME_METRICS, 4)
    labels = {metric['key']: metric['title'] for group in catalog for metric in group['metrics']}
    record = {
        "id": "metric-labels",
        "device": {"id": f"{platform}:example", "platform": platform},
        "target": {"name": "Game"},
        "samples": {key: [{"x": 1, "y": 1}] for key in DISPLAY_FRAME_METRICS},
    }
    report = _report_payload(record, screenshot_mode="none")
    expected = {"display_frame_time": "FTime", "display_jank": "Jank", "display_big_jank": "BigJank"}
    assert {key: labels[key] for key in expected} == expected
    assert {key: report["metrics"][key]["title"] for key in expected} == expected


def test_android_additions_follow_selected_pid_and_only_use_observed_values():
    responses = {
        "dumpsys meminfo": f"** MEMINFO in pid 888 [other] **\nTOTAL 61440 51200 1024\n"
                          f"** MEMINFO in pid {PID} [game] **\nTOTAL 9216 2048 0\n",
        f"/proc/{PID}/status": "VmSize:\t204800 kB\n",
        "/proc/meminfo": "MemFree: 4096 kB\nMemAvailable: 307200 kB\n",
        "settings get system screen_brightness": "0\n",
        "dumpsys display": DISPLAY,
        "dumpsys thermalservice": "Thermal Status: 2\n",
        "/sys/class/thermal": "npu0:50000\n",
    }
    keys = {"memory", "android_private_dirty", "android_private_clean", "android_virtual_memory",
            "available_memory", "screen_brightness", "screen_refresh_rate", "thermal_status", "npu_temperature"}
    collector = android_collector(responses, keys)
    sample = collector.sample(1)
    assert dict(sample.values) == pytest.approx({
        "memory": 9, "android_private_dirty": 2, "android_private_clean": 0, "android_virtual_memory": 200,
        "available_memory": 300, "screen_brightness": 0, "screen_refresh_rate": 120, "thermal_status": 2,
        "npu_temperature": 50,
    })
    for query in ("dumpsys meminfo", "dumpsys display"):
        assert sum(query in call for call in collector.calls) == 1
    collector.calls.clear()
    responses["dumpsys display"] = "renderFrameRate 60\n"
    responses["dumpsys meminfo"] = "** MEMINFO in pid 888 [other] **\nTOTAL 61440 51200 1024\n"
    sample = collector.sample(2)
    for key in ("memory", "android_private_dirty", "screen_refresh_rate"):
        assert sample.values.get(key) is None


def test_android_display_jank_uses_actual_surface_timestamps():
    frames = {
        "--list": "SurfaceView[com.example.game/com.example.MainActivity]#0\n",
        "--latency": "16666667\n1000000000 1000000000 1000000000\n",
    }
    collector = android_collector(frames, DISPLAY_FRAME_METRICS)
    collector._frame_tracking = True
    assert collector.sample(1).values.get("display_frame_time") is None
    frames["--latency"] += "".join(f"{ts} {ts} {ts}\n" for ts in (1050000000, 1100000000, 1150000000, 1280000000))
    sample = collector.sample(2)
    assert sample.values["display_frame_time"] == pytest.approx(70)
    assert sample.values["display_jank"] == sample.values["display_big_jank"] == 1
    assert sample.sources["display_jank"] == "Android SurfaceFlinger --latency"
    assert collector.sample(3).values.get("display_frame_time") is None


def test_ios_frame_metrics_subscribe_and_show_only_new_display_events():
    assert sampling_plan(DISPLAY_FRAME_METRICS)["frames"]
    collector = ios_collector(DISPLAY_FRAME_METRICS | {"frame_time", "frame_big_jank"},
                              process={"pid": 42, "foregroundRunning": True},
                              graphics={"framesPerSecond": 60})
    assert collector.sample(1).values.get("display_frame_time") is None
    collector._accept_stream_event({"type": "frames", "frames": [
        {"frame_ms": cost, "source_time_s": stamp, "source": FRAME_SOURCE, "stream_epoch": 1}
        for cost, stamp in ((50, 10), (50, 10.05), (50, 10.1), (130, 10.23))
    ]})
    sample = collector.sample(2)
    assert sample.values["display_frame_time"] == pytest.approx(70)
    assert sample.values["display_jank"] == sample.values["display_big_jank"] == 1
    assert sample.values["frame_big_jank"] == 0
    assert sample.sources["display_frame_time"] == "iOS CoreProfile frame intervals"
    assert collector.sample(3).values.get("display_frame_time") is None


def test_windows_display_metrics_require_displayed_rows():
    rows = [v2_frame_row(10, str(value)) for value in [50, 50, 50, 130]]
    rows.append(v2_frame_row(20, "NA"))
    collector = windows_collector(rows, enabled=DISPLAY_FRAME_METRICS | {"frame_time"})
    sample = collector.sample(1)
    assert sample.values["display_frame_time"] == pytest.approx(70)
    assert sample.values["frame_time"] == pytest.approx(12)
    assert sample.values["display_jank"] == sample.values["display_big_jank"] == 1
    assert sum("display_frame_ms" in row for row in sample.frames) == 4
    collector._presentmon_tracks_display = False
    collector._present_rows.put(v2_frame_row(10, "15"))
    assert collector.sample(2).values.get("display_frame_time") is None


def test_windows_pdh_memory_matches_pids_and_scalars_preserve_units(monkeypatch):
    paths = windows_system._PDH_PATHS
    counters = windows_system.WindowsSystemCounters()
    pdh = SimpleNamespace(
        error=OSError, PDH_FMT_DOUBLE=512, PDH_FMT_LARGE=1024, PDH_FMT_NOCAP100=32768,
        OpenQuery=lambda: "query", AddEnglishCounter=lambda query, path: path,
        CollectQueryData=lambda query: None, CloseQuery=lambda query: None,
        GetFormattedCounterValue=lambda handle, fmt: (0, 106.5 if handle == paths["system_cpu_utility"] else 0.0),
    )
    monkeypatch.setattr(windows_system, "win32pdh", pdh)
    readings = {
        paths["_process_id"]: {"game": 12, "game#1": 34, "other": 50},
        paths["windows_virtual_bytes"]: {"game": 16 * 1024 ** 2, "game#1": 32 * 1024 ** 2, "other": 1024 ** 3},
        paths["windows_private_working_set"]: {"game": 2 * 1024 ** 2},
    }
    monkeypatch.setattr(windows_system, "_read_array", lambda handle, fmt: readings[handle])
    keys = frozenset({"windows_virtual_bytes", "windows_private_working_set", "system_cpu_utility", "disk_queue_length"})
    assert counters.sample(keys, 0, {12, 34}) == {
        "windows_virtual_bytes": 48, "system_cpu_utility": 106.5, "disk_queue_length": 0,
    }
    assert counters.sample(keys, 1, {12})["windows_private_working_set"] == 2
    assert "windows_virtual_bytes" not in counters.sample(keys, 2, {99})


def test_windows_cpu_clock_uses_current_frequency(monkeypatch):
    def query(level, buffer, size, rows, length):
        assert level == 11
        for index, clock in enumerate((1400, 2800)):
            rows[index].number = index
            rows[index].current_mhz = clock
            rows[index].max_mhz = 3600
        return 0

    monkeypatch.setattr(windows_system, "_processor_power_api", lambda: (lambda _: 2, query))
    assert windows_system.read_cpu_clocks(frozenset({"cpu_frequency", "cpu_core_1_clock"})) == {
        "cpu_frequency": 2100, "cpu_core_1_clock": 2800,
    }
