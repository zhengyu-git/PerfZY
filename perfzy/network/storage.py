from __future__ import annotations

import html
import json
import os
from pathlib import Path

from .plans import describe_profile


def read_json(path, default=None):
    try:
        path = Path(path)
        if path.stat().st_size > 2 * 1024 * 1024:
            return default
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def write_report(path, record):
    esc = lambda value: html.escape(str(value))
    rows = []
    for event in record.get("events", []):
        value = event.get("profile")
        detail = describe_profile(value) if value else event.get("message", "")
        rows.append(f"<tr><td>{esc(event.get('time', ''))}</td>"
                    f"<td>{esc(event.get('title', event.get('type', '')))}</td>"
                    f"<td>{esc(detail)}</td></tr>")
    config = record.get("config", {})
    doc = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>PerfZY 弱网测试</title>
<style>body{{font:15px/1.6 system-ui,sans-serif;max-width:1100px;margin:36px auto;padding:0 24px;color:#26314a;background:#f5f7fb}}
table{{width:100%;border-collapse:collapse;background:white}}td,th{{padding:12px;border-bottom:1px solid #dce3ee;text-align:left;vertical-align:top}}
h1{{font-size:24px}}p{{overflow-wrap:anywhere}}td:first-child{{white-space:nowrap}}</style>
<h1>PerfZY 弱网测试</h1><p>{esc(config.get('device_name', ''))} · {esc(config.get('target_name', ''))}</p>
<p>{esc(record.get('scope', ''))}</p><p>{esc(record.get('result', ''))}</p>
<table><thead><tr><th>时间</th><th>事件</th><th>参数与结果</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
<p>延迟为单向附加延迟，带宽单位为 Kbps（1000 bit/s）。参数是测试设置，实际游戏网络时延还包括原有网络耗时。</p></html>"""
    Path(path).write_text(doc, encoding="utf-8")
    return Path(path)
