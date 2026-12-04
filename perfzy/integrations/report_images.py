"""Explicit opt-in image export from a recording's own screenshots directory."""
import base64
import io
import math
from pathlib import Path
from urllib.parse import unquote, urlparse


def session_images(session, *, limit=None, start=0, end=float('inf')):
    from PIL import Image
    source = session.get('session_path') or session.get('path')
    shots = session.get('screenshots') or []
    if not shots:
        return []
    if not source:
        raise ValueError('无法确认截图所属记录，请重新打开已保存记录。')
    folder = (Path(source).resolve().parent / 'screenshots').resolve()
    result, total = [], 0
    for shot in shots:
        seconds = float(shot.get('seconds', -1))
        if not math.isfinite(seconds) or not start <= seconds <= end:
            continue
        raw = str(shot.get('image') or '')
        parsed = urlparse(raw)
        if parsed.scheme and parsed.scheme not in ('file',) and len(parsed.scheme) != 1:
            raise ValueError('截图必须是本地文件。')
        name = Path(unquote(parsed.path if parsed.scheme == 'file' else raw)).name
        path = (folder / name).resolve()
        if not path.is_relative_to(folder) or not path.is_file():
            raise ValueError('截图缺失或不属于该记录：' + name)
        if path.stat().st_size > 20 * 1024 * 1024:
            raise ValueError('单张截图超过 20 MB，请先缩小图片。')
        with Image.open(path) as image:
            if image.width * image.height > 40000000:
                raise ValueError('截图尺寸过大。')
            image.thumbnail((1280, 1280))
            buffer = io.BytesIO()
            image.convert('RGB').save(buffer, format='JPEG', quality=80)
        encoded = base64.b64encode(buffer.getvalue()).decode('ascii')
        total += len(encoded)
        if total > 96 * 1024 * 1024:
            raise ValueError('截图总量超过 96 MB，请关闭截图上传或拆分记录。')
        result.append({'seconds': seconds, 'jpeg_base64': encoded})
        if limit and len(result) >= limit:
            break
    return result
