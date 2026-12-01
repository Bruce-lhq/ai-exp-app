import base64
import gzip
import io
import json
import subprocess

import pytest

from ai_exp_app.transport import ssh
from ai_exp_remote import rpc


def large_result():
    return {'runs': [{'id': str(index), 'name': '实验', 'schema': 'parameter ' * 300}
                     for index in range(30)]}


@pytest.mark.parametrize('encoding', [None, 'gzip'])
def test_agent_response_compression_is_opt_in(monkeypatch, capsys, encoding):
    request = {'version': 1, 'request_id': 'same-id', 'operation': 'status'}
    if encoding:
        request['accept_encoding'] = encoding
    result = large_result()
    monkeypatch.setattr(rpc.sys, 'stdin', io.StringIO(json.dumps(request)))
    monkeypatch.setattr(rpc, 'handle', lambda value: result)
    rpc.main()
    raw = capsys.readouterr().out
    response = json.loads(raw)
    assert response['request_id'] == request['request_id'] and response['ok']
    if encoding:
        assert response['result_encoding'] == 'gzip+base64'
        assert json.loads(gzip.decompress(base64.b64decode(response['result']))) == result
        assert len(raw.encode()) < len(json.dumps(result).encode()) / 5
    else:
        assert 'result_encoding' not in response
        assert response['result'] == result


@pytest.mark.parametrize('compressed', [False, True])
def test_ssh_client_accepts_new_and_legacy_agents(monkeypatch, compressed):
    request = {'version': 1, 'request_id': 'same-id', 'operation': 'status', 'payload': {}}
    result = large_result()
    observed = []
    monkeypatch.setattr(ssh, 'local_settings', lambda: {
        'connection_mode': 'ssh', 'remote_agent': '/srv/agent.pyz', 'remote_python': 'python3'})

    def run(argv, **kwargs):
        sent = json.loads(kwargs['input'])
        observed.append(sent)
        response = dict(version=1, request_id=sent['request_id'], ok=True, result=result)
        if compressed:
            response.update(result_encoding='gzip+base64',
                result=base64.b64encode(gzip.compress(json.dumps(result).encode())).decode())
        return subprocess.CompletedProcess(argv, 0, json.dumps(response), '')

    monkeypatch.setattr(ssh.subprocess, 'run', run)
    assert ssh.call_remote('gpu', request) == result
    assert observed[0]['accept_encoding'] == 'gzip'
    assert 'accept_encoding' not in request


@pytest.mark.parametrize('corrupt_deflate', [False, True])
def test_invalid_compressed_response_is_a_protocol_error(monkeypatch, corrupt_deflate):
    monkeypatch.setattr(ssh, 'local_settings', lambda: {
        'remote_agent': '/srv/agent.pyz', 'remote_python': 'python3'})
    invalid = 'not base64!'
    if corrupt_deflate:
        compressed = bytearray(gzip.compress(b'{"runs": []}'))
        compressed[10] = 255
        invalid = base64.b64encode(compressed).decode()
    response = dict(version=1, request_id='same-id', ok=True,
                    result_encoding='gzip+base64', result=invalid)
    monkeypatch.setattr(ssh.subprocess, 'run', lambda argv, **kwargs:
        subprocess.CompletedProcess(argv, 0, json.dumps(response), ''))
    with pytest.raises(ssh.RemoteError, match='协议'):
        ssh.call_remote('gpu', dict(version=1, request_id='same-id', operation='status'))


def test_foreground_timeout_returns_before_browser_deadline_without_retry(monkeypatch):
    monkeypatch.setattr(ssh, 'local_settings', lambda: {
        'remote_agent': '/srv/agent.pyz', 'remote_python': 'python3'})
    timeouts = []

    def timeout(argv, **kwargs):
        timeouts.append(kwargs['timeout'])
        raise subprocess.TimeoutExpired(argv, kwargs['timeout'])

    monkeypatch.setattr(ssh.subprocess, 'run', timeout)
    with pytest.raises(ssh.RemoteError, match='缓存'):
        ssh.call_remote('gpu', dict(version=1, request_id='read', operation='metric_series'), timeout_s=40)
    assert len(timeouts) == 1 and 0 < timeouts[0] <= 12


def test_mutation_keeps_long_timeout_and_reuses_request_id_on_retry(monkeypatch):
    monkeypatch.setattr(ssh, 'local_settings', lambda: {
        'remote_agent': '/srv/agent.pyz', 'remote_python': 'python3'})
    calls = []

    def run(argv, **kwargs):
        calls.append((kwargs['timeout'], json.loads(kwargs['input'])['request_id']))
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
        return subprocess.CompletedProcess(argv, 0, json.dumps(dict(
            version=1, request_id='submit-id', ok=True, result={'run_id': 'a'})), '')

    monkeypatch.setattr(ssh.subprocess, 'run', run)
    monkeypatch.setattr(ssh.time, 'sleep', lambda duration: None)
    assert ssh.call_remote('gpu', dict(version=1, request_id='submit-id', operation='submit'), timeout_s=150) == {'run_id': 'a'}
    assert calls == [(150, 'submit-id'), (150, 'submit-id')]
