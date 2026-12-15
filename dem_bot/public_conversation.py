"""Persistent public-only dialogue; never reads local business conversations."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
class PublicConversation:
    def __init__(self):
        self._lock = threading.Lock()
        self._busy = threading.Lock()
        self._revision = 0
        self._history = []
        self._path = None
        self._scope = None

    def clear(self, *, forget=True):
        with self._lock:
            self._revision += 1
            if forget and self._path:
                self._path.unlink(missing_ok=True)
            self._path = None
            self._history = []
            self._scope = None

    def ask(self, data_dir, scope, text, consent, complete=None):
        from .gemini_public import ask
        if consent is not True:
            return {'ok': False, 'message': 'Chưa chọn chế độ AI trực tuyến.'}
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 512:
            return {'ok': False, 'message': 'Nhập từ 1 đến 512 ký tự.'}
        if not self._busy.acquire(blocking=False):
            return {'ok': False, 'message': 'Đang trả lời câu trước. Vui lòng chờ.'}
        try:
            with self._lock:
                self._select(data_dir, scope)
                revision = self._revision
                history = list(self._history)
            effective = text.strip()
            result = (complete or ask)(data_dir, effective, True, history=history)
            context = result.pop('_context', history)
            with self._lock:
                if revision != self._revision:
                    return {'ok': False, 'message': 'Hội thoại đã thay đổi. Vui lòng gửi lại câu hỏi.'}
                if result.get('ok'):
                    updated = context + [
                        {'role': 'user', 'parts': [{'text': effective}]},
                        {'role': 'model', 'parts': [{'text': result.get('message', '')[:6000]}]},
                    ]
                    self._save(updated)
                    self._history = updated
            return result
        except (ValueError, OSError, TypeError):
            return {'ok': False, 'message': 'Chưa đọc/lưu được bộ nhớ hội thoại. Kiểm tra thư mục dữ liệu hoặc xóa hội thoại.'}
        finally:
            self._busy.release()

    def _select(self, data_dir, scope):
        identity = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
        path = Path(data_dir) / 'public-dialogue' / (identity + '.json')
        if path != self._path:
            self._history = []
            if path.exists():
                if path.stat().st_size > 512000:
                    raise ValueError('Dialogue too large')
                history = json.loads(path.read_text(encoding='utf-8'))
                if not isinstance(history, list) or len(history) > 200 or len(history) % 2:
                    raise ValueError('Invalid dialogue')
                for i, item in enumerate(history):
                    if (not isinstance(item, dict) or item.get('role') != ('user' if i % 2 == 0 else 'model')
                            or len(item.get('parts', [])) != 1
                            or not isinstance(item['parts'][0].get('text'), str)):
                        raise ValueError('Invalid dialogue')
                self._history = history
            self._path, self._scope = path, scope

    def clear_scope(self, data_dir, scope):
        """Delete current account memory even if its stored JSON is unreadable."""
        identity = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
        with self._lock:
            self._revision += 1
            (Path(data_dir) / 'public-dialogue' / (identity + '.json')).unlink(missing_ok=True)
            self._history = []
            self._path = self._scope = None

    def messages(self, data_dir, scope):
        with self._lock:
            self._select(data_dir, scope)
            return {'ok': True, 'messages': [
                {'role': 'user' if row['role'] == 'user' else 'bot',
                 'text': row['parts'][0]['text']} for row in self._history
            ]}

    def _save(self, history):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=self._path.parent, prefix='.dialogue-')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(history, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self._path)
        finally:
            Path(name).unlink(missing_ok=True)
