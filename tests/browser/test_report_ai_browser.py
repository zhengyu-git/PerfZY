"""Optional real-browser checks; all AI traffic is intercepted locally."""
import json
from pathlib import Path

import pytest
from PIL import Image

from perfzy.reporting import generate_local_report

playwright = pytest.importorskip('playwright.sync_api')


@pytest.mark.parametrize('platform', ['windows', 'android', 'ios'])
def test_ai_report_flow(tmp_path, platform):
    shot = tmp_path / 'shot.png'
    Image.new('RGB', (32, 24), '#335599').save(shot)
    source = tmp_path / 'session.json'
    source.write_text(json.dumps({'id': 'browser-test', 'name': 'AI 网页验证', 'duration': 3,
        'device': {'platform': platform, 'name': 'Test device'}, 'target': {'name': 'Test app'},
        'samples': {'fps': [{'x': 1, 'y': 60}, {'x': 2, 'y': 0}, {'x': 3, 'y': 30}]},
        'screenshots': [{'seconds': 2, 'image': str(shot)}]}), 'utf-8')
    report = generate_local_report(source, tmp_path / 'exports')
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(channel='msedge', headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 1000}, accept_downloads=True)
        requests, errors = [], []
        page.on('pageerror', lambda error: errors.append(str(error)))
        answer = '验证结论 E1 <img src=x onerror=alert(1)>'
        def respond(route):
            requests.append(route.request.post_data_json)
            route.fulfill(status=200, content_type='application/json',
                          body=json.dumps({'choices': [{'message': {'content': answer}}]}))
        page.route('http://127.0.0.1:23456/**', respond)
        try:
            page.goto(report.as_uri())
            page.locator('.report-ai-entry').click()
            assert page.locator('#reportAiPanel').bounding_box()['width'] >= 750
            assert not requests
            page.locator('#aiUrl').fill('http://127.0.0.1:23456/v1')
            page.locator('#aiModel').fill('local-test')
            page.locator('#aiKey').fill('secret-browser-test-DO-NOT-EXPORT')
            page.locator('#aiPrepare').click()
            assert json.loads(page.locator('#aiPreview').inner_text())['metrics']['fps']['mean'] == 30
            page.locator('#aiSend').click()
            page.wait_for_function("document.querySelector('#aiStatus').textContent.includes('分析完成')")
            assert len(requests) == 1
            assert 'image_url' not in json.dumps(requests)
            assert page.locator('#aiAnswer img').count() == 0
            page.locator('#aiQuestion').fill('还缺什么证据？')
            page.locator('#aiAsk').click()
            page.wait_for_function("!document.querySelector('#aiAsk').disabled")
            assert requests[-1]['messages'][-1]['content'] == '还缺什么证据？'
            assert any(m['role'] == 'assistant' for m in requests[-1]['messages'])
            with page.expect_download() as downloaded:
                page.locator('#aiDownload').click()
            artifact = Path(downloaded.value.path()).read_text('utf-8')
            assert 'secret-browser-test' not in artifact
            assert '&lt;img' in artifact and '<img src=x' not in artifact
            with page.expect_download() as edited:
                page.evaluate('exportEditedReport()')
            saved = Path(edited.value.path()).read_text('utf-8')
            assert 'secret-browser-test' not in saved
            assert answer not in saved and '<dialog class="report-ai"' not in saved
            assert 'id="report-ai-script"' in saved
            page.locator('#aiEvidence button').first.click()
            assert not page.locator('#reportAiPanel').is_visible()
            assert page.evaluate('statStart !== null && statEnd !== null')
            page.evaluate('setStatistics(1.5,3)')
            page.locator('.report-ai-entry').click()
            page.locator('#aiScope').select_option('current')
            page.locator('#aiImages').check()
            page.locator('#aiPrepare').click()
            preview = json.loads(page.locator('#aiPreview').inner_text())
            assert preview['metrics']['fps']['mean'] == 15
            assert len(preview['attachments']) == 1
            assert not page.locator('#aiPreviewDetails').evaluate('(el)=>!el.open')
            page.screenshot(path=str(tmp_path / ('ai-' + platform + '.png')))
            page.locator('#aiSend').click()
            page.wait_for_function("!document.querySelector('#aiAsk').disabled")
            assert 'image_url' in json.dumps(requests[-1])
            if platform == 'windows':
                previous = page.locator('#aiAnswer').inner_text()
                page.unroute('http://127.0.0.1:23456/**')
                page.route('http://127.0.0.1:23456/**', lambda route: route.fulfill(status=401, body='secret-browser-test-server-error'))
                page.locator('#aiQuestion').fill('测试错误')
                page.locator('#aiAsk').click()
                page.wait_for_function("document.querySelector('#aiStatus').textContent.includes('HTTP 401')")
                assert 'secret-browser-test' not in page.locator('#aiStatus').inner_text()
                assert page.locator('#aiAnswer').inner_text() == previous
                page.unroute('http://127.0.0.1:23456/**')
                pending = []
                page.route('http://127.0.0.1:23456/**', lambda route: pending.append(route))
                page.locator('#aiAsk').click()
                page.locator('#aiCancel').click()
                page.wait_for_function("document.querySelector('#aiStatus').textContent.includes('已取消')")
                assert page.locator('#aiAnswer').inner_text() == previous
            assert not errors, errors
        finally:
            browser.close()
