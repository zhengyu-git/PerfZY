"""Timestamp external screenshots without delaying frame collection."""
from __future__ import annotations

from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time


class ScreenshotSampler:
    def __init__(self, capture, started, eligible):
        self._capture = capture
        self._started = started
        self._eligible = eligible
        self._stop = Event()
        self._worker = Thread(target=self._run, name="PerfZY-TraceScreenshots", daemon=True)
        self.shots = []
        self.error = ""

    def start(self):
        self._worker.start()

    def _run(self):
        try:
            with TemporaryDirectory(prefix="perfzy-shots-") as tmp:
                image = Path(tmp) / "screen.jpg"
                due = self._started
                while not self._stop.wait(max(0, due - time.monotonic())):
                    begin = time.monotonic()
                    if not self._eligible():
                        due = begin + 2
                        continue
                    result = self._capture(image)
                    end = time.monotonic()
                    if self._stop.is_set():
                        break
                    if result and image.is_file() and self._eligible():
                        encoded = b64encode(image.read_bytes()).decode("ascii")
                        self.shots.append({"elapsed": (begin + end) / 2 - self._started,
                                           "uncertainty_s": (end-begin)/2, "jpeg": encoded})
                        image.unlink()
                    else:
                        self.error = "部分截图未采到。"
                    # Slow screenshots skip missed periods instead of building up a queue.
                    due += 2
                    while due <= end:
                        due += 2
        except Exception as error:
            self.error = f"截图采集结束：{error}"

    def request_stop(self):
        self._stop.set()

    def join(self):
        self._worker.join()

