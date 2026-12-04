"""Ordered-frame Jank statistics, kept separate from legacy slow-frame buckets."""
from collections import deque
import math
from statistics import fmean

from .validation import MAX_FRAME_TIME_MS

JANK_METRICS = frozenset({'frame_jank', 'frame_big_jank'})
JANK_CONTRACT = 'perfzy-ordered-frames-v1'
DISPLAY_JANK_METRICS = frozenset({'display_jank', 'display_big_jank'})
DISPLAY_FRAME_METRICS = DISPLAY_JANK_METRICS | {'display_frame_time'}
DISPLAY_JANK_CONTRACT = 'perfdog-public-2020-display-v1'
DISPLAY_JANK_DESCRIPTION = ('WeTest 公开规则。Jank 要求帧间隔超过前三帧均值的 2 倍且超过 83.33 ms。'
                            'BigJank 使用相同的 2 倍条件和 125 ms 阈值。')
WINDOWS_PRESENTMON_FRAME_SOURCE = 'PresentMon'
WINDOWS_DXGI_FRAME_SOURCE = 'DXGI ETW (compatibility)'
JANK_SOURCES = {WINDOWS_PRESENTMON_FRAME_SOURCE: 'windows', WINDOWS_DXGI_FRAME_SOURCE: 'windows',
                'Android SurfaceFlinger --latency': 'android',
                'iOS CoreProfileSessionTap': 'ios'}
JANK_DESCRIPTION = ('按最近三帧均值判定：Jank 同时超过均值 2 倍和 83.33 ms；'
                    'Big Jank 同时超过均值 3 倍和 125 ms，属于 Jank 子集。'
                    '前三帧用于建立基线，三端采用相同阈值。')


class FrameJankTracker:
    def __init__(self, *, display_rule=False):
        self.history = deque(maxlen=3)
        self.stream = None
        self.display_rule = display_rule

    def reset(self):
        self.history.clear()
        self.stream = None

    def annotate(self, frames):
        annotated, evaluated, jank, big = [], 0, 0, 0
        for original in frames:
            row = dict(original)
            if row.get('source') not in JANK_SOURCES:
                self.reset()
                annotated.append(row)
                continue
            stream = tuple(row.get(key) for key in ('source', 'pid', 'target_pid', 'swapchain', 'layer', 'stream_epoch', 'source_session_id'))
            if stream != self.stream:
                self.reset()
                self.stream = stream
            value = row.get('frame_ms')
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or not 0 < value <= MAX_FRAME_TIME_MS:
                self.reset()
                annotated.append(row)
                continue
            # Compare frame durations rounded to two decimal places.
            cost = value if self.display_rule else float(f'{value:.2f}')
            if cost <= 0:
                self.reset()
                annotated.append(row)
                continue
            valid = len(self.history) == 3
            mean = sum(self.history) / 3 if valid else 0
            is_jank = valid and cost > 2 * mean and cost > 1000 / 24 * 2
            is_big = valid and cost > (2 if self.display_rule else 3) * mean and cost > 125
            contract = DISPLAY_JANK_CONTRACT if self.display_rule else JANK_CONTRACT
            row.update(jank_contract=contract, jank_valid=valid,
                       jank=bool(is_jank) if valid else None,
                       big_jank=bool(is_big) if valid else None)
            self.history.append(cost)
            if valid:
                evaluated += 1
                jank += int(is_jank)
                big += int(is_big)
            annotated.append(row)
        return annotated, {'frame_jank': float(jank) if evaluated else None,
                           'frame_big_jank': float(big) if evaluated else None}


class DisplayFrameMetrics:
    """Calculate the public PerfDog statistics over the display timing stream."""

    def __init__(self):
        self._jank = FrameJankTracker(display_rule=True)

    def reset(self):
        self._jank.reset()

    def sample(self, rows, enabled, *, duration_key='frame_ms'):
        requested = enabled & DISPLAY_FRAME_METRICS
        if not requested & DISPLAY_JANK_METRICS:
            self.reset()
        if not requested:
            return {}
        frames = rows if duration_key == 'frame_ms' else [
            dict(row, frame_ms=row[duration_key]) for row in rows if duration_key in row]
        if not frames:
            return {}
        result = {}
        if 'display_frame_time' in requested:
            result['display_frame_time'] = fmean(row['frame_ms'] for row in frames)
        if requested & DISPLAY_JANK_METRICS:
            _, counts = self._jank.annotate(frames)
            if 'display_jank' in requested:
                result['display_jank'] = counts['frame_jank']
            if 'display_big_jank' in requested:
                result['display_big_jank'] = counts['frame_big_jank']
        return result
