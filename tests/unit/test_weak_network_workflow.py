import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from perfzy.network import worker
from perfzy.network.plans import default_plan, normalize_plan, validate_platform_plan
from perfzy.network.storage import read_json


@pytest.mark.parametrize("encoding", ["gbk", "cp1252", "utf-8"])
def test_worker_events_preserve_unicode_across_real_process_pipe(tmp_path, encoding):
    request = tmp_path / "request.json"
    request.write_text("{}", encoding="utf-8")
    expected = {
        "type": "stage", "title": "高延迟 · 双向各 150 ms",
        "message": "网络已恢复", "profile": {"name": "自定义场景 🎮"},
    }
    # Exercise main's real event sender without connecting any network backend.
    script = (
        "from perfzy.network import worker; import json, sys; "
        "worker.execute = lambda request, controls, send: send(json.loads(sys.argv[2])); "
        "raise SystemExit(worker.main(['--request', sys.argv[1]]))"
    )
    env = dict(os.environ, PYTHONIOENCODING=encoding, PYTHONUTF8="0")
    result = subprocess.run(
        [sys.executable, "-c", script, str(request), json.dumps(expected, ensure_ascii=True)],
        input="", capture_output=True, text=True, encoding="utf-8", errors="strict",
        env=env, cwd=Path(__file__).resolve().parents[2], timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected


def test_ios_rejects_arbitrary_custom_numbers():
    with pytest.raises(ValueError, match="iOS"):
        validate_platform_plan(normalize_plan(default_plan()), "ios")


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, 10001, True])
def test_bad_network_parameter_is_rejected(value):
    plan = default_plan()
    plan["stages"][0]["profile"]["up"]["delay_ms"] = value
    with pytest.raises(ValueError):
        normalize_plan(plan)


def test_control_pipe_eof_requests_restore():
    control = worker.Controls(io.StringIO(""))
    assert control.stop.wait(1)


@pytest.mark.parametrize("fail", [False, True])
def test_worker_restores_and_writes_local_report(tmp_path, monkeypatch, fail):
    calls = []

    class Backend:
        def open(self): calls.append("open")
        def apply(self, value):
            calls.append("apply")
            if fail:
                raise RuntimeError("模拟切换失败")
        def snapshot(self): return dict(scope="模拟目标", matched=1)
        def close(self): calls.append("close")

    monkeypatch.setattr(worker, "backend_for", lambda config: Backend())
    controls = SimpleNamespace(stop=threading.Event(), skip=threading.Event(), cancelled=lambda: False)
    plan = default_plan()
    plan["stages"] = [dict(profile=plan["stages"][0]["profile"], seconds=.1)]
    events = []
    worker.execute(dict(root=str(tmp_path), config=dict(platform="windows"),
                        plan=plan, run_id="test"), controls, events.append)
    assert calls[-1] == "close"
    assert not (tmp_path / "recovery.json").exists()
    assert events[-1]["restored"]
    assert bool(events[-1]["error"]) == fail
    assert (tmp_path / "runs/test/report.html").is_file()
    assert read_json(tmp_path / "runs/test/run.json")["events"][-1]["type"] == "finished"


def test_bad_plan_has_no_side_effects(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "backend_for", lambda config: pytest.fail("opened backend"))
    with pytest.raises(ValueError):
        worker.execute(dict(root=str(tmp_path), config=dict(platform="windows"),
                            plan=dict(stages=[], repeat=1), run_id="invalid"), None, lambda value: None)
    assert not (tmp_path / "recovery.json").exists()
