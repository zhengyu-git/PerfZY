"""Approved visual workbench ships offline, never from the demo export."""
import json
import re

from perfzy.reporting import generate_local_report


def test_generated_workbench_has_no_demo_assets(tmp_path):
    session = tmp_path / 'session.json'
    session.write_text(json.dumps({
        'id': 'workbench-delivery', 'name': '离线工作台验证', 'duration': 2,
        'device': {'platform': 'windows', 'id': 'test-pc', 'name': 'Test PC'},
        'target': {'name': 'Test App'},
        'samples': {'fps': [{'x': 0, 'y': 30}, {'x': 1, 'y': 0}, {'x': 2, 'y': 60}]},
        'screenshots': [], 'scenes': [],
    }, ensure_ascii=False), encoding='utf8')
    report = generate_local_report(session, tmp_path / 'exports')
    text = report.read_text(encoding='utf8')
    assert 'id="report-workbench-theme"' in text
    assert 'id="report-workbench-layout"' in text
    assert 'data-report-loading>' in text
    assert text.index('id="report-loading"') < text.index('id="reportData"')
    shell = text.split('<script id="reportData"', 1)[0]
    assert '<body class="report-workbench">' in shell
    assert 'id="studioSidebar"' in shell and 'id="section-scenes"' in shell
    assert 'id="globalRange"' in shell and 'id="reportHealth"' in shell
    assert 'copy.setAttribute("data-report-loading","")' in text
    assert "document.documentElement.removeAttribute('data-report-loading')" in text
    assert 'decimateMetricSegment' in text
    assert 'studioSidebar' in text
    assert '__PERFZY_' not in text
    assert '改版预览' not in text
    assert 'previewScreenshotData' not in text
    assert '演示配图' not in text
    assert 'initializePreviewScreenshots' not in text
    # Network calls are confined to the explicit opt-in AI panel.
    without_ai = re.sub(r'<script id="report-ai-script">.*?</script>', '', text, flags=re.S)
    assert 'fetch(' not in without_ai
    assert 'id="report-ai-script"' in text
    assert '<script src=' not in text
    match = re.search(r'<script id="reportData" type="application/json">(.*?)</script>', text, re.S)
    payload = json.loads(match.group(1))
    assert payload['screenshots'] == []
    assert payload['screenshot_total'] == 0
    assert payload['samples'][1]['fps'] == 0
