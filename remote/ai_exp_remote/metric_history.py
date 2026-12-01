"""Immutable metric prefixes for explicitly verified cross-run continuations."""
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import time

from .state import AgentError, atomic_json

MANIFEST = 'metrics_history.json'
PREFIX = 'metrics_history.jsonl'
TERMINAL = {'completed', 'failed', 'stopped', 'paused'}


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def has_metric_history(root):
    path = Path(root) / MANIFEST
    return path.exists() or path.is_symlink()


def metric_elapsed_reliable(target_attempts):
    """Each raw process restarts its clock; frozen prefixes were checked at attach."""
    return all(a.get('elapsed_clock') == 'attempt' and
               finite(a.get('elapsed_offset')) and a['elapsed_offset'] >= 0 and
               type(a.get('source_index')) is int
               for a in (target_attempts or [])[1:])


def _history(root):
    root = Path(root)
    manifest, prefix = root / MANIFEST, root / PREFIX
    if not manifest.exists() and not manifest.is_symlink():
        return None
    if manifest.is_symlink() or prefix.is_symlink() or not prefix.is_file():
        raise AgentError('METRIC_HISTORY_INVALID', '指标历史文件缺失或包含符号链接')
    try:
        value = json.loads(manifest.read_text())
        assert value['version'] == 1
        assert type(value['prefix_line_count']) is int and value['prefix_line_count'] >= 0
        assert finite(value['elapsed_offset']) and value['elapsed_offset'] >= 0
        assert isinstance(value['prefix_attempts'], list)
    except (OSError, ValueError, KeyError, TypeError, AssertionError) as exc:
        raise AgentError('METRIC_HISTORY_INVALID', '指标历史清单损坏') from exc
    return value


def iter_metric_lines(root, attempts=None, filename="metrics.jsonl"):
    """Read the frozen prefix and live suffix; only the returned elapsed view changes."""
    root = Path(root)
    history = _history(root)
    if history:
        with (root / PREFIX).open(encoding='utf-8', errors='replace') as stream:
            yield from stream
    current = root / filename
    if current.is_symlink():
        raise AgentError('FILE_NOT_ALLOWED', '拒绝读取符号链接')
    offsets = {a['source_index']: a['elapsed_offset'] for a in (attempts or [])
               if type(a.get('source_index')) is int and a.get('elapsed_clock') == 'attempt'
               and finite(a.get('elapsed_offset')) and a['elapsed_offset'] >= 0}
    offset = 0
    with current.open(encoding='utf-8', errors='replace') as stream:
        for index, line in enumerate(stream):
            offset = offsets.get(index, offset)
            if history or offset:
                try:
                    item = json.loads(line)
                except ValueError:
                    yield line
                    continue
                if isinstance(item, dict):
                    changed = False
                    for key in ('elapsed_s', 'elapsed_seconds'):
                        if finite(item.get(key)):
                            item[key] += (history['elapsed_offset'] if history else 0) + offset
                            changed = True
                    if changed:
                        line = json.dumps(item, ensure_ascii=False) + '\n'
            yield line


def migration_elapsed_offset(root, attempts):
    """Return the raw-run accumulated clock only when every segment is reliable."""
    if not metric_elapsed_reliable(attempts):
        return None
    path = Path(root) / 'metrics.jsonl'
    if not path.is_file() or path.is_symlink():
        return None
    offsets = {a['source_index']: a.get('elapsed_offset', 0) for a in attempts or []
               if type(a.get('source_index')) is int}
    offset, last = 0, None
    with path.open(encoding='utf-8', errors='replace') as stream:
        for index, line in enumerate(stream):
            offset = offsets.get(index, offset)
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            elapsed = row.get('elapsed_s', row.get('elapsed_seconds'))
            if not finite(elapsed) or elapsed < 0:
                continue
            value = elapsed + offset
            if last is not None and value < last:
                return None
            last = value
    return last


def combined_attempts(root, target_attempts):
    history = _history(root)
    if not history:
        return target_attempts or []
    shifted = []
    for attempt in target_attempts or []:
        value = dict(attempt)
        if type(value.get('source_index')) is int:
            value['source_index'] += history['prefix_line_count']
        shifted.append(value)
    if shifted and shifted[0].get('resume_tokens') is None:
        shifted[0]['resume_tokens'] = history.get('boundary', {}).get('tokens')
    return [*history['prefix_attempts'], *shifted]


def _signature(path):
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise AgentError('METRIC_HISTORY_SOURCE', '来源文件不存在或不是普通绝对路径', str(path))
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def _sha256(path):
    before = _signature(path)
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(8 * 1024 * 1024):
            digest.update(chunk)
    if _signature(path) != before:
        raise AgentError('METRIC_HISTORY_CHANGED', '来源文件在校验中变化，请重试')
    return digest.hexdigest()


def _item(line):
    try:
        value = json.loads(line)
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def _position(item):
    cursor = item.get('optimizer_step', item.get('step', item.get('global_step')))
    tokens = item.get('tokens_seen', item.get('tokens'))
    return (cursor, tokens) if type(cursor) is int and cursor >= 0 and finite(tokens) and tokens >= 0 else None


def _prefix(source_root, attempts, boundary):
    """Flatten prior prefixes and discard rolled-back tails without external references."""
    rows = list(iter_metric_lines(source_root))
    attempts = [dict(a) for a in combined_attempts(source_root, attempts)]
    if not attempts or attempts[0].get('source_index') != 0:
        attempts.insert(0, {'id': 'history-prefix', 'source_index': 0})
    limits = [(a['source_index'], a['resume_tokens']) for a in attempts
              if type(a.get('source_index')) is int and finite(a.get('resume_tokens'))]
    kept, offsets, elapsed = [], {}, None
    for index, line in enumerate(rows):
        offsets[index] = len(kept)
        item = _item(line)
        tokens = item.get('tokens_seen', item.get('tokens'))
        cursor = item.get('optimizer_step', item.get('step', item.get('global_step')))
        ceiling = min([boundary[1], *(value for start, value in limits if start > index)])
        if (finite(tokens) and tokens > ceiling) or (finite(cursor) and cursor > boundary[0]):
            continue
        kept.append(line if line.endswith('\n') else line + '\n')
        value = item.get('elapsed_s', item.get('elapsed_seconds'))
        if finite(value) and value >= 0:
            elapsed = value
    offsets[len(rows)] = len(kept)
    for attempt in attempts:
        if type(attempt.get('source_index')) is not int or attempt['source_index'] not in offsets:
            raise AgentError('METRIC_HISTORY_INVALID', '来源 attempt 指标边界无效')
        attempt['source_index'] = offsets[attempt['source_index']]
    if elapsed is None:
        raise AgentError('METRIC_HISTORY_BOUNDARY', '来源没有可核验的运行耗时')
    return ''.join(kept).encode('utf-8'), attempts, len(kept), elapsed


def attach_metric_history(state, payload):
    source_id, target_id = payload.get('source_run_id'), payload.get('target_run_id')
    if not isinstance(source_id, str) or not isinstance(target_id, str):
        raise AgentError('METRIC_HISTORY_RUN', '来源和目标必须是实验 ID')
    source, target = state['runs'].get(source_id), state['runs'].get(target_id)
    if not source or not target or source_id == target_id:
        raise AgentError('METRIC_HISTORY_RUN', '请选择不同的已有来源和目标实验')
    if any(run.get('id', identity) != identity or run.get('run_id', identity) != identity
           for run, identity in ((source, source_id), (target, target_id))):
        raise AgentError('METRIC_HISTORY_RUN', '实验身份不一致')
    if not source.get('project_id') or source['project_id'] != target.get('project_id'):
        raise AgentError('METRIC_HISTORY_PROJECT', '来源与目标不属于同一项目')
    source_root, target_root = Path(source['remote_path']), Path(target['remote_path'])
    if (not source_root.is_absolute() or not target_root.is_absolute() or
            source_root.is_symlink() or target_root.is_symlink() or
            source_root.resolve().is_relative_to(target_root.resolve()) or
            target_root.resolve().is_relative_to(source_root.resolve())):
        raise AgentError('METRIC_HISTORY_RUN', '实验目录无效或重叠')
    existing = _history(target_root)
    if existing:
        if (existing.get('source_run_id'), existing.get('target_run_id')) != (source_id, target_id):
            raise AgentError('METRIC_HISTORY_CONFLICT', '目标已连接其他指标来源')
        if _sha256(target_root / PREFIX) != existing.get('prefix_sha256'):
            raise AgentError('METRIC_HISTORY_INVALID', '已保存的指标历史校验失败')
        return {'attached': True, 'reused': True, 'history': existing}
    if source.get('status') not in TERMINAL:
        raise AgentError('METRIC_HISTORY_ACTIVE', '来源实验必须已经结束或暂停')
    if any(len(run.get('attempts', [])) > 1 for run in (source, target)):
        raise AgentError('METRIC_HISTORY_ELAPSED', '同一实验已有多次启动，缺少可靠累计耗时映射，不能连接指标')
    source_metrics = source_root / 'metrics.jsonl'
    before = _signature(source_metrics)
    source_history = _history(source_root)
    if source_history and _sha256(source_root / PREFIX) != source_history.get('prefix_sha256'):
        raise AgentError('METRIC_HISTORY_INVALID', '来源指标历史校验失败')
    ended = None
    for line in iter_metric_lines(source_root):
        row = _item(line)
        if row.get('event') in ('train', 'validation', 'eval', 'stopped', 'completed'):
            ended = _position(row) or ended
    target_metrics = target_root / 'metrics.jsonl'
    _signature(target_metrics)
    with target_metrics.open(encoding='utf-8', errors='replace') as stream:
        continuations = [row for line in stream if (row := _item(line)).get('event') == 'continuation']
    if len(continuations) != 1:
        raise AgentError('METRIC_HISTORY_BOUNDARY', '目标必须有唯一可核验的 continuation 记录')
    continuation = continuations[0]
    boundary = continuation.get('source_cursor'), continuation.get('source_tokens')
    if (type(boundary[0]) is not int or not finite(boundary[1]) or ended is None or
            boundary != ended or _position(continuation) != boundary):
        raise AgentError('METRIC_HISTORY_BOUNDARY', '续接位置与来源实际结束位置不一致')
    if (continuation.get('source_world_size') != source.get('gpu_count') or
            continuation.get('target_world_size') != target.get('gpu_count')):
        raise AgentError('METRIC_HISTORY_BOUNDARY', '续接记录中的 GPU 数量不匹配')
    configured = target.get('parameters', {}).get('training', {}).get('continue_from')
    if not isinstance(configured, str) or not configured:
        raise AgentError('METRIC_HISTORY_CHECKPOINT', '目标未记录完整状态继续训练来源')
    checkpoint = Path(configured)
    if continuation.get('source_checkpoint') != str(checkpoint.resolve()):
        raise AgentError('METRIC_HISTORY_CHECKPOINT', '目标 checkpoint 路径与续接记录不一致')
    source_checkpoint = source_root / source.get('schema', {}).get('integration', {}).get('resume', {}).get('checkpoint', 'latest.pt')
    digest = _sha256(source_checkpoint)
    if _sha256(checkpoint) != digest:
        raise AgentError('METRIC_HISTORY_CHECKPOINT', '目标固定 checkpoint 与来源 latest checkpoint 不一致')
    data, attempts, count, elapsed = _prefix(source_root, source.get('attempts', []), boundary)
    if _signature(source_metrics) != before:
        raise AgentError('METRIC_HISTORY_CHANGED', '来源指标在读取时变化，请重试')
    history = dict(version=1, source_run_id=source_id, target_run_id=target_id,
        source={'path': str(source_root), 'project_id': source['project_id'],
                'parameters': source.get('parameters', {}), 'attempts': source.get('attempts', []),
                'history': _history(source_root)},
        boundary={'cursor': boundary[0], 'tokens': boundary[1]}, prefix_line_count=count,
        prefix_sha256=hashlib.sha256(data).hexdigest(), elapsed_offset=elapsed,
        checkpoint_sha256=digest, source_checkpoint_path=str(source_checkpoint),
        target_checkpoint_path=str(checkpoint), prefix_attempts=attempts, created_at=time.time())
    prefix = target_root / PREFIX
    if prefix.exists() or prefix.is_symlink():
        if _sha256(prefix) != history['prefix_sha256']:
            raise AgentError('METRIC_HISTORY_CONFLICT', '目标已有不同的指标前缀文件')
    else:
        fd, temporary = tempfile.mkstemp(prefix='.metrics-history-', dir=target_root)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, prefix)
        finally:
            os.unlink(temporary)
    atomic_json(target_root / MANIFEST, history)
    return {'attached': True, 'reused': False, 'history': history}
