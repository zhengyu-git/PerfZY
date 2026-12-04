import json
import threading
import time

import pytest
from PySide6.QtCore import QCoreApplication, QObject, Signal

from perfzy.integrations import ai_analysis as ai
from perfzy.application.ai_analysis import AIAnalysisBridge


def recording(identifier='current', fps=(60, 30, 45)):
    return {'id': identifier, 'name': identifier, 'duration': 3,
            'device': {'platform': 'ios', 'name': 'device', 'udid': 'never-send-this'},
            'samples': {'fps': [{'x': i + 1, 'y': v} for i, v in enumerate(fps)],
                        'total_cpu': [{'x': 2, 'y': None}, {'x': 3, 'y': float('nan')}]}}


def test_interval_statistics_missing_data_and_evidence():
    summary, images, evidence = ai.build_evidence(recording(), start=1.5, end=3)
    metrics = summary['current']['metrics']
    assert metrics['fps']['mean'] == 37.5
    assert metrics['fps']['p95'] == 45
    assert 'total_cpu' not in metrics
    assert 'udid' not in summary['current']['device']
    assert not images
    assert evidence[0]['id'] == 'E1' and evidence[0]['time'] == 2


def test_compare_uses_actual_means_and_separate_evidence():
    result, _, evidence = ai.build_evidence(recording(), baseline=recording('baseline', (60, 60, 60)))
    assert result['comparison']['fps']['delta'] == -15
    assert result['comparison']['fps']['percent'] == -25
    assert len(result['current']['evidence']) == 1
    assert len(evidence) == 2 and evidence[1]['id'] == 'E2'
    assert evidence[1]['session_id'] == 'baseline'


def test_cross_platform_does_not_claim_version_delta():
    baseline = recording('baseline')
    baseline['device']['platform'] = 'android'
    result, _, _ = ai.build_evidence(recording(), baseline=baseline)
    assert result['comparison'] == {}
    assert not result['comparison_validation']['compatible']


@pytest.mark.parametrize('platform', ['windows', 'android', 'ios'])
def test_saved_provenance_and_test_conditions_are_kept(platform):
    session = recording()
    session['device']['platform'] = platform
    session['capture_settings'] = {'build_label': 'v2', 'conditions': '高画质', 'sample_interval_ms': 1000}
    session['telemetry'] = {'provenance': {'fps': {'source': 'saved-source', 'scope': 'device', 'unit': 'FPS'}}}
    result, _, _ = ai.build_evidence(session)
    assert result['current']['metric_provenance']['fps']['source'] == 'saved-source'
    assert result['current']['metric_provenance']['fps']['recorded']
    assert result['current']['capture_settings']['build_label'] == 'v2'


def test_invalid_key_error_does_not_echo_secret():
    with pytest.raises(ValueError) as error:
        ai.validate_config({'url': 'https://example.com', 'model': 'test', 'key': 'secret-value\n'})
    assert 'secret-value' not in str(error.value)


def test_images_off_never_reads_screenshots(monkeypatch):
    from perfzy.integrations import report_images
    monkeypatch.setattr(report_images, 'session_images', lambda *a, **k: pytest.fail('image read'))
    result, attachments, _ = ai.build_evidence(recording())
    messages = ai.initial_messages(result, attachments)
    assert 'image_url' not in json.dumps(messages)
    assert messages[0]['role'] == 'system'


@pytest.mark.parametrize('url', ['http://example.com/v1', 'https://user:key@example.com',
                                  'https://example.com?token=secret', 'file:///tmp/a'])
def test_reject_unsafe_endpoints(url):
    with pytest.raises(ValueError):
        ai.endpoint(url)


def test_endpoint_and_redirect_guard():
    assert ai.endpoint('http://localhost:1234/v1/') == 'http://localhost:1234/v1/chat/completions'
    assert ai.endpoint('https://example.com/v1/chat/completions').endswith('/v1/chat/completions')
    with pytest.raises(ValueError, match='重定向'):
        ai.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://elsewhere.invalid')


def test_real_http_protocol_with_local_server():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    received = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({'choices': [{'message': {'content': '观察到 E1 掉帧'}}]}).encode())
        def log_message(self, *args): pass
    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.handle_request)
    thread.start()
    try:
        answer = ai.request_ai({'url': f'http://127.0.0.1:{server.server_port}/v1', 'model': 'test'},
                               [{'role': 'user', 'content': 'test'}])
        assert answer == '观察到 E1 掉帧'
        assert received[0][0] == '/v1/chat/completions'
        assert received[0][1]['model'] == 'test'
    finally:
        server.server_close()
        thread.join(3)


class Owner(QObject):
    sessionRecordsChanged = Signal()
    sessionRecords = []


@pytest.fixture
def bridge(tmp_path):
    app = QCoreApplication.instance() or QCoreApplication([])
    owner = Owner()
    bridge = AIAnalysisBridge(owner, tmp_path)
    yield bridge
    bridge.shutdown()
    bridge.pool.shutdown(wait=True)
    app.processEvents()


def pump(predicate):
    deadline = time.monotonic() + 4
    while not predicate() and time.monotonic() < deadline:
        QCoreApplication.instance().processEvents()
        time.sleep(.005)
    assert predicate()


def test_secure_profile_roundtrip_no_plaintext_key(bridge):
    bridge.saveProfile('test', 'https://example.com/v1', 'secret-key', 'model', '{"X-Private":"header-secret"}', 30, 2000)
    saved = bridge.profile_path.read_text('utf-8')
    assert 'secret-key' not in saved and 'header-secret' not in saved
    assert bridge._config()['key'] == 'secret-key'
    assert 'protected' not in bridge.config and 'key' not in bridge.config
    bridge.saveProfile('test', 'https://example.com/v1', '', 'model2', '', 30, 2000)
    assert bridge._config()['key'] == 'secret-key'
    bridge.deleteProfile()
    assert not bridge.profiles


def test_cancel_discards_result_and_does_not_save(bridge):
    release = threading.Event()
    bridge._submit('answer', lambda: (release.wait(2), [{'role': 'assistant', 'content': 'discard'}])[1])
    bridge.cancel()
    release.set()
    pump(lambda: not bridge.busy)
    assert not bridge.answer and not list(bridge.directory.glob('*.json'))


def test_saved_history_can_follow_up_without_resending_images(bridge):
    bridge._preview, bridge._attachments, bridge._evidence = ai.build_evidence(recording())
    bridge._messages = ai.initial_messages(bridge._preview, []) + [
        {'role': 'user', 'content': '分析'}, {'role': 'assistant', 'content': '结论 E1'}]
    bridge._answer = '结论 E1'
    bridge._save()
    bridge.openHistory(bridge._history_id)
    assert bridge.answer == '结论 E1'
    assert bridge._messages[-1]['content'] == '结论 E1'
    assert not bridge.attachments
    assert 'key' not in json.loads(next(bridge.directory.glob('*.json')).read_text('utf-8'))


def test_share_report_escapes_model_html(bridge, monkeypatch):
    from perfzy.application import ai_analysis as module
    monkeypatch.setattr(module.QDesktopServices, 'openUrl', lambda url: True)
    bridge._answer = '<script>alert(1)</script>'
    bridge.exportReport()
    path = next((bridge.root / 'exports' / 'ai-analysis').glob('*.html'))
    contents = path.read_text('utf-8')
    assert '<script>' not in contents and '&lt;script&gt;' in contents


def test_evidence_opens_independent_record_viewer(bridge, monkeypatch):
    class Viewer:
        editing = False
        _session_id = ''
        def openSession(self, identifier): self._session_id = identifier
        def focusChartInterval(self, start, end): self.focused = (start, end)
    viewer = Viewer()
    bridge.owner.collecting = False
    bridge.owner._record_viewer = viewer
    monkeypatch.setattr(bridge, '_load', lambda identifier: recording(identifier))
    bridge._evidence = [{'id': 'E1', 'session_id': 'saved', 'start': 1, 'end': 3}]
    emitted = []
    bridge.focusRequested.connect(lambda: emitted.append(True))
    bridge.focus('E1')
    assert viewer._session_id == 'saved' and viewer.focused == (1, 3)
    assert emitted == [True]
