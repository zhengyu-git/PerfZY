"""Qt bridge: preview before sending, protected profiles, local analysis history."""
import html
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QObject, Property, Signal, Slot, QUrl
from PySide6.QtGui import QDesktopServices

from ..integrations.ai_analysis import (protect, validate_config, build_evidence,
                                        initial_messages, request_ai)
from ..storage.sessions import load_session, _session_directory


class AIAnalysisBridge(QObject):
    changed = Signal()
    recordsChanged = Signal()
    profilesChanged = Signal()
    historyChanged = Signal()
    finished = Signal(object)
    focusRequested = Signal()

    def __init__(self, owner, root):
        super().__init__(owner)
        self.owner, self.root = owner, Path(root)
        self.directory = self.root / 'data' / 'ai-analysis'
        self.profile_path = self.root / 'data' / 'ai-profiles.json'
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='PerfZY-AI')
        self._busy = self._closed = self._cancelled = False
        self._status = '选择记录并生成发送预览。不会自动发送数据。'
        self._preview, self._attachments, self._evidence, self._messages = {}, [], [], []
        self._answer, self._history_id = '', ''
        self._profiles = {}
        self._active = ''
        self._provider = {}
        try:
            self._profiles = json.loads(self.profile_path.read_text('utf-8'))
            self._active = next(iter(self._profiles), '')
        except (OSError, ValueError):
            pass
        self.finished.connect(self._accept)
        owner.sessionRecordsChanged.connect(self.recordsChanged)

    @Property(bool, notify=changed)
    def busy(self): return self._busy

    @Property(str, notify=changed)
    def status(self): return self._status

    @Property(str, notify=changed)
    def previewText(self): return json.dumps(self._preview, ensure_ascii=False, indent=2) if self._preview else ''

    @Property(str, notify=changed)
    def answer(self): return self._answer

    @Property('QVariantList', notify=recordsChanged)
    def records(self): return self.owner.sessionRecords

    @Property('QVariantList', notify=profilesChanged)
    def profiles(self): return list(self._profiles)

    @Property(str, notify=changed)
    def activeProfile(self): return self._active

    @Property('QVariantMap', notify=changed)
    def config(self):
        return {k: v for k, v in self._profiles.get(self._active, {}).items() if k != 'protected'}

    @Property('QVariantList', notify=changed)
    def evidence(self): return self._evidence

    @Property('QVariantList', notify=changed)
    def attachments(self):
        return [{'seconds': s['seconds'], 'image': 'data:image/jpeg;base64,' + s['jpeg_base64']}
                for s in self._attachments]

    @Property('QVariantList', notify=historyChanged)
    def history(self):
        return [{'id': p.stem, 'name': p.stem} for p in sorted(self.directory.glob('*.json'), reverse=True)[:100]]

    @Property(bool, notify=changed)
    def ready(self): return bool(self._preview and self._active and not self._busy)

    def _notice(self, text):
        self._status = text
        self.changed.emit()

    def _config(self):
        value = dict(self._profiles.get(self._active, {}))
        if not value:
            raise ValueError('请先保存 API 配置。')
        secret = json.loads(protect(value.pop('protected'), decrypt=True))
        value.update(secret)
        return value

    @Slot(str)
    def chooseProfile(self, name):
        if not self._busy and name in self._profiles:
            self._active = name
            self.changed.emit()

    @Slot(str, str, str, str, str, int, int)
    def saveProfile(self, name, url, key, model, headers, timeout, max_tokens):
        if self._busy:
            return
        try:
            name = name.strip()
            if not name or len(name) > 80:
                raise ValueError('请输入 1–80 字的配置名称。')
            previous = self._profiles.get(name)
            secret = json.loads(protect(previous['protected'], True)) if previous else {}
            # Empty inputs preserve stored secrets; deleting a profile removes them.
            secret = {'key': key or secret.get('key', ''),
                      'headers': json.loads(headers) if headers.strip() else secret.get('headers', {})}
            value = {'url': url.strip(), 'model': model.strip(), 'timeout': timeout, 'max_tokens': max_tokens}
            validate_config({**value, **secret})
            value['protected'] = protect(json.dumps(secret))
            profiles = {**self._profiles, name: value}
            self.profile_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.profile_path.with_suffix('.tmp')
            temp.write_text(json.dumps(profiles, ensure_ascii=False, indent=2), 'utf-8')
            temp.replace(self.profile_path)
            self._profiles, self._active = profiles, name
            self.profilesChanged.emit()
            self._notice('配置已保存；密钥和自定义请求头由当前 Windows 账号加密。')
        except Exception:
            self._notice('配置保存失败。请检查地址、模型、请求头 JSON 和参数范围；密钥不会写入错误日志。')

    @Slot()
    def deleteProfile(self):
        if self._busy or not self._active:
            return
        try:
            profiles = {k: v for k, v in self._profiles.items() if k != self._active}
            temp = self.profile_path.with_suffix('.tmp')
            temp.write_text(json.dumps(profiles, ensure_ascii=False, indent=2), 'utf-8')
            temp.replace(self.profile_path)
            self._profiles, self._active = profiles, next(iter(profiles), '')
            self.profilesChanged.emit()
            self._notice('配置已删除。')
        except OSError:
            self._notice('配置删除失败，请检查文件权限。')

    def _submit(self, kind, work):
        if self._busy or self._closed:
            return
        self._busy, self._cancelled = True, False
        self._notice('正在准备数据…' if kind == 'prepare' else '正在请求所选 API…')
        def run():
            try:
                result = {'kind': kind, 'value': work()}
            except ValueError as error:
                result = {'error': str(error)[:500]}
            except Exception:
                result = {'error': '操作失败，请检查本地记录、接口配置或网络。'}
            if not self._closed:
                self.finished.emit(result)
        self.pool.submit(run)

    def _load(self, identifier):
        path = _session_directory(self.root, identifier) / 'session.json'
        if path.stat().st_size > 128 * 1024 * 1024:
            raise ValueError('记录超过 128 MB，请拆分后分析。')
        value = load_session(self.root, identifier)
        if not value or str(value.get('id')) != identifier:
            raise ValueError('记录不存在或编号不一致。')
        return value

    @Slot(str, str, str, float, float, bool, str)
    def prepare(self, identifier, mode, baseline, start, end, images, log):
        if self._busy:
            return
        if not identifier:
            self._notice('请先选择已保存记录。')
            return
        self._preview, self._attachments, self._evidence, self._messages = {}, [], [], []
        self._answer, self._history_id = '', ''
        def work():
            if mode == 'compare' and (not baseline or baseline == identifier):
                raise ValueError('请选择另一条记录作为基准版本。')
            return build_evidence(self._load(identifier), start=start if mode == 'interval' else 0,
                                  end=end if mode == 'interval' else None,
                                  baseline=self._load(baseline) if mode == 'compare' else None,
                                  images=images, log=log)
        self._submit('prepare', work)

    @Slot()
    def invalidate(self):
        if not self._busy:
            self._preview, self._attachments, self._evidence, self._messages = {}, [], [], []
            self._answer, self._history_id = '', ''
            self.changed.emit()

    @Slot()
    def testConnection(self):
        if self._busy:
            return
        try:
            config = self._config()
        except Exception:
            self._notice('请先保存有效 API 配置。')
            return
        self._submit('test', lambda: request_ai(config, [{'role': 'user', 'content': '请仅回复 OK。'}]))

    @Slot(str)
    def send(self, question):
        if not self.ready:
            return
        if len(question) > 8000 or len(self._messages) > 42:
            self._notice('追问内容或轮次过多，请重新生成分析预览。')
            return
        try:
            config = self._config()
        except Exception:
            self._notice('无法读取 API 配置，请重新保存。')
            return
        messages = list(self._messages) if self._messages else initial_messages(self._preview, self._attachments)
        messages.append({'role': 'user', 'content': question.strip() or '请分析这份性能数据，给出证据和复测建议。'})
        self._provider = {'profile': self._active, 'url': config['url'], 'model': config['model']}
        def work():
            answer = request_ai(config, messages)
            return messages + [{'role': 'assistant', 'content': answer}]
        self._submit('answer', work)

    @Slot()
    def cancel(self):
        if self._busy:
            self._cancelled = True
            self._notice('已取消接收结果，正在等待请求结束。已发送的数据无法撤回。')

    @Slot(object)
    def _accept(self, result):
        if self._closed:
            return
        self._busy = False
        if self._cancelled:
            self._notice('已取消；本次结果未保存。')
            return
        if result.get('error'):
            self._notice(result['error'])
            return
        kind, value = result['kind'], result['value']
        if kind == 'prepare':
            self._preview, self._attachments, self._evidence = value
            self._notice('预览已生成。确认数据和 API 地址后点击发送；截图最多包含当前记录的前 3 张。')
        elif kind == 'test':
            self._notice('连接成功，模型已返回文字。测试只发送了简短问候。')
        else:
            self._messages = value
            self._answer = '\n\n'.join(('你：' if m['role'] == 'user' else 'AI：') + m['content']
                                       for m in value[2:] if isinstance(m['content'], str))
            try:
                self._save()
                self._notice('分析完成，已保存到本地。AI 结论需结合证据复核。')
            except OSError:
                self._notice('分析已完成，但本地保存失败。请检查磁盘空间或导出报告。')

    def _save(self):
        from datetime import datetime
        self.directory.mkdir(parents=True, exist_ok=True)
        if not self._history_id:
            self._history_id = datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8]
        payload = {'preview': self._preview, 'evidence': self._evidence, 'answer': self._answer,
                   'provider': self._provider,
                   'conversation': [m for m in self._messages[2:] if isinstance(m['content'], str)]}
        path = self.directory / (self._history_id + '.json')
        temp = path.with_suffix('.tmp')
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), 'utf-8')
        temp.replace(path)
        self.historyChanged.emit()

    @Slot(str)
    def openHistory(self, identifier):
        if self._busy:
            return
        try:
            if not identifier or Path(identifier).name != identifier or '/' in identifier or '\\' in identifier:
                raise ValueError()
            payload = json.loads((self.directory / (identifier + '.json')).read_text('utf-8'))
            self._preview, self._evidence, self._answer = payload['preview'], payload['evidence'], payload['answer']
            # Old images are deliberately not persisted or resent without a new preview.
            self._attachments = []
            self._preview['attachments'] = []
            self._messages = initial_messages(self._preview, []) + payload.get('conversation', [])
            self._history_id, self._provider = identifier, payload.get('provider', {})
            self._notice('已打开本地分析；追问会发送文字上下文，旧截图不会再次发送。')
        except (OSError, ValueError, KeyError):
            self._notice('本地分析记录无法读取。')

    @Slot(str)
    def focus(self, evidence_id):
        if self.owner.collecting or getattr(self.owner, '_saving_session', False):
            self._notice('请先结束采集并等待保存，再跳转到历史证据。')
            return
        item = next((e for e in self._evidence if e['id'] == evidence_id), None)
        if item:
            try:
                self._load(item['session_id'])
                viewer = getattr(self.owner, '_record_viewer', None) or self.owner
                if getattr(viewer, 'editing', False):
                    self._notice('记录正在编辑，请等待完成后跳转。')
                    return
                viewer.openSession(item['session_id'])
                if viewer._session_id == item['session_id']:
                    viewer.focusChartInterval(item['start'], item['end'])
                    self.focusRequested.emit()
            except Exception:
                self._notice('无法跳转：原始采集记录可能已移动或删除。')

    @Slot()
    def exportReport(self):
        if not self._answer:
            return
        try:
            folder = self.root / 'exports' / 'ai-analysis'
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / ((self._history_id or uuid.uuid4().hex) + '.html')
            text = '<!doctype html><meta charset="utf-8"><title>PerfZY AI 分析</title>'
            text += '<style>body{max-width:1000px;margin:40px auto;padding:24px;font:16px/1.7 sans-serif}pre{white-space:pre-wrap;overflow-wrap:anywhere}details{margin:24px 0}</style>'
            text += '<h1>PerfZY AI 性能分析</h1><p>AI 辅助结论，需结合原始记录复核。此报告包含性能摘要和手动提供的日志片段，不包含截图或 API 密钥。</p>'
            text += '<pre>' + html.escape(self._answer) + '</pre><details><summary>本地计算依据</summary><pre>'
            text += html.escape(self.previewText) + '</pre></details>'
            path.write_text(text, 'utf-8')
            self._notice('报告已导出：' + str(path))
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except OSError:
            self._notice('报告导出失败，请检查输出目录权限。')

    @Slot()
    def shutdown(self):
        self._closed = True
        self.pool.shutdown(wait=False, cancel_futures=True)
