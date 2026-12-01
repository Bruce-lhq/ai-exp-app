"""Cache slow remote disk scans independently of history listing."""
import threading
import time
from ai_exp_app.config import local_settings
from .sync import rpc


class StorageMonitor:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.key = None
        self.value = {}
        self.loading = False
        self.error = ''
        self.attempted_at = 0

    def read(self, refresh=False):
        settings = local_settings(self.store)
        key = (settings['ssh_alias'], settings['remote_runs_root'])
        with self.lock:
            if self.key != key:
                self.key, self.value, self.error, self.attempted_at = key, {}, '', 0
                self.loading = False
            if not key[1]:
                return {'path': '', 'loading': False, 'error': '尚未配置云端实验目录'}
            if not self.loading and (refresh or time.time() - self.attempted_at >= 60):
                self.loading, self.attempted_at = True, time.time()
                threading.Thread(target=self.update, args=(key,), daemon=True).start()
            return {'path': key[1], **self.value, 'loading': self.loading, 'error': self.error}

    def update(self, key):
        try:
            value, error = rpc(key[0], 'storage_usage', {}), ''
        except Exception as exc:
            value, error = None, str(exc)
        with self.lock:
            if self.key == key:
                if value is not None:
                    self.value = value
                self.error, self.loading = error, False
