import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from perfzy.reporting import generate_local_report


@pytest.mark.parametrize('platform', ['windows', 'android', 'ios'])
def test_report_ai_embedded_for_all_platforms(tmp_path, platform):
    source = tmp_path / 'session.json'
    source.write_text(json.dumps({'id': 'ai-test', 'name': 'AI report', 'duration': 3,
        'device': {'platform': platform, 'name': 'test'}, 'target': {'name': 'test-app'},
        'samples': {'fps': [{'x': 1, 'y': 60}, {'x': 2, 'y': 0}, {'x': 3, 'y': 30}]}}), 'utf-8')
    text = generate_local_report(source, tmp_path / 'exports').read_text('utf-8')
    assert '__PERFZY_REPORT_AI_' not in text
    assert 'id="report-ai-script"' in text and 'id="report-ai-style"' in text
    assert 'window.PerfZYReportAI?.cleanExport(copy)' in text
    ai_script = re.search(r'<script id="report-ai-script">(.*?)</script>', text, re.S).group(1)
    assert 'localStorage' not in ai_script and 'sessionStorage' not in ai_script
    assert 'credentials:\'omit\'' in ai_script and 'redirect:\'error\'' in ai_script
    assert 'onclick=()=>send(false)' in ai_script
    assert 'get(\'aiAnswer\').textContent=' in ai_script


def test_report_ai_javascript_contract():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    result = subprocess.run([node, str(Path(__file__).with_name('report_ai.cjs'))], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
