"""Repeatable live capture for a user-selected target; no app launches or settings changes."""
from pathlib import Path
import argparse
import json
import os
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['PATH'] = str(ROOT / 'tools') + os.pathsep + os.environ.get('PATH', '')


def main():
    from perfzy.automation import PerfZY
    from perfzy.diagnostics import connection_check
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--platform', choices=['windows','android','ios'], default='')
    parser.add_argument('--device', default=None)
    parser.add_argument('--app', default=None, help='Exact package, process name, or application name already running')
    parser.add_argument('--duration', type=float, default=60)
    parser.add_argument('--interval', type=float, default=1)
    parser.add_argument('--screenshots', action='store_true')
    parser.add_argument('--metrics', default='fps,frame_time,app_cpu,memory')
    parser.add_argument('--build-label', default='')
    parser.add_argument('--conditions', default='')
    args = parser.parse_args()
    if not 1 <= args.duration <= 604800:
        parser.error('--duration must be between 1 and 604800 seconds')
    if not args.app:
        print(json.dumps(connection_check(ROOT,args.platform),ensure_ascii=False,indent=2))
        return 0
    if not args.platform:
        parser.error('--platform is required with --app')
    client=PerfZY(root=ROOT)
    try:
        client.connect_device(args.device,platform=args.platform)
        client.select_game(args.app)
        client.start(metrics=[key.strip() for key in args.metrics.split(',') if key.strip()],
                     sample_interval=args.interval,screenshots=args.screenshots,
                     build_label=args.build_label,conditions=args.conditions)
        started=time.monotonic()
        try:
            while time.monotonic()-started < args.duration and client.collecting:
                time.sleep(min(.2,max(.01,args.duration-(time.monotonic()-started))))
        except KeyboardInterrupt:
            pass
        result=client.stop()
        report=client.generate_html(result)
        print(json.dumps(dict(session=str(result.session_path),report=str(report),
             elapsed_seconds=time.monotonic()-started,
             evidence='真实设备采集流程验证，不是独立仪器校准，也不能单凭本轮证明采集无开销。'),
             ensure_ascii=False,indent=2))
    finally:
        client.close()
    return 0


if __name__=='__main__':
    raise SystemExit(main())
