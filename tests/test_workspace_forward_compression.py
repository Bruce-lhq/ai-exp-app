import base64
import json
import random
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from ai_exp_app import workspace_api
from ai_exp_app.db import Store


@pytest.mark.parametrize('variant', ['small', 'large', 'incompressible'])
def test_workspace_forward_preserves_exchange_over_a_compressed_or_plain_ssh_response(tmp_path, monkeypatch, variant):
    if variant == 'large':
        value = {'records': [{'id': str(i), 'notes': '实验备注' * 100} for i in range(100)], 'conflicts': []}
    elif variant == 'incompressible':
        value = {'records': [], 'conflicts': [], 'opaque': base64.b64encode(random.Random(137).randbytes(24000)).decode()}
    else:
        value = {'records': [{'notes': '实验备注'}], 'conflicts': []}
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == '/'
            self.send_response(200)
            self.send_header('Set-Cookie', 'ai_exp_session=test; Path=/')
            self.end_headers()

        def do_POST(self):
            assert self.path == '/api/workspace-sync/exchange'
            assert self.headers['Cookie'] == 'ai_exp_session=test'
            assert self.headers['Origin'] == f'http://127.0.0.1:{self.server.server_port}'
            received.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            self.send_response(200)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    wire = []
    real_run = subprocess.run

    def local_process(alias, settings, python_args):
        return [sys.executable, *python_args]

    def capture(argv, **options):
        result = real_run(argv, **options)
        wire.append(result.stdout)
        return result

    monkeypatch.setattr(workspace_api, 'build_agent_argv', local_process)
    monkeypatch.setattr(workspace_api.subprocess, 'run', capture)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    request = {'changes': [{'id': 'a', 'data': {'notes': '离线修改'}}]}
    try:
        config = SimpleNamespace(local_settings={'ssh_alias': 'unused', 'workspace_sync_port': str(server.server_port)})
        sync = workspace_api.WorkspaceSync(Store(tmp_path / 'db'), config)
        assert sync.forward(request) == value
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    assert received == [request]
    response = json.loads(wire[0])
    if variant == 'large':
        assert response['result_encoding'] == 'gzip+base64'
        assert len(wire[0].encode()) < len(raw) / 4
    else:
        assert response == value
        assert len(wire[0].encode()) == len(raw)
