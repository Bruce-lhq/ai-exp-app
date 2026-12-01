"""Read configured experiment storage usage without following directory links."""
from pathlib import Path
import os
import subprocess
import time
from .config import settings
from .state import AgentError


def usage(payload):
    configured = settings().get('remote_runs_root', '')
    root = Path(configured)
    if not configured or not root.is_absolute() or not root.is_dir():
        raise AgentError('STORAGE_PATH', '请配置有效的云端实验目录')
    result = subprocess.run(['du', '-sk', '--', str(root.resolve())], capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise AgentError('STORAGE_READ', '无法完整统计云端实验目录占用：' + result.stderr.strip()[:300])
    allocated = int(result.stdout.split()[0]) * 1024
    fs = os.statvfs(str(root))
    return {'path': str(root), 'used_bytes': allocated,
            'filesystem_available_bytes': fs.f_bavail * fs.f_frsize,
            'filesystem_total_bytes': fs.f_blocks * fs.f_frsize,
            'quota_available_bytes': None, 'updated_at': time.time()}
