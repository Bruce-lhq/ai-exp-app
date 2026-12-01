"""Two-stage tiered Auto-Heal runner for failed experiments across the GPU fleet.

Stage 1 (Triage): Read-only root-cause classification using a pre-packaged local Incident Bundle
(zero extra SSH calls). Routes to:
  - 'ops': Conservative operational recovery (OOM micro-batch/grad-accum rebalance, cache/path fix,
           requeue on free GPU/machine) without changing scientific hyperparameters.
  - 'code_fix': Autonomous code/script bug fix (when enabled), still forbidding scientific/metric edits.
  - 'escalate': Escalate to the user via desktop notification with the AI diagnosis.
"""
import asyncio
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import threading
import time
import uuid

from fastapi import APIRouter, HTTPException

from .analysis.matrix_naming import matrix_labels_by_run
from .client import Client
from .config import Config
from .db import Store, read_documents
from .machines import _write_json_atomic, fleet_root, profiles
from .platform_runtime import service_status

DEFAULT_CONFIG = {
    'enabled': False,
    'command': 'claude -p --output-format text',
    'triage_command': '',
    'max_retries': 2,
    'allow_code_fix': True,
    'suppress_failure_notifications': True,
    'timeout_seconds': 300,
    'enabled_at': 0.0,
}

TRANSIENT_MARKERS = (
    '连接退避中',
    'Session open refused',
    'Connection timed out',
    'Connection reset',
    'Could not resolve hostname',
)


def load_config(config: Config) -> dict:
    path = fleet_root(config) / 'auto-heal.json'
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(saved, dict):
                return {**DEFAULT_CONFIG, **{k: saved[k] for k in DEFAULT_CONFIG if k in saved}}
        except (OSError, ValueError):
            pass
    return dict(DEFAULT_CONFIG)


def save_config(config: Config, body: dict) -> dict:
    if not isinstance(body, dict):
        raise ValueError('配置必须为 JSON 对象')
    current = load_config(config)
    updated = dict(current)
    if 'enabled' in body:
        enabled = bool(body['enabled'])
        if enabled and not current['enabled']:
            updated['enabled_at'] = time.time()
        updated['enabled'] = enabled
    if 'command' in body:
        cmd = str(body['command'] or '').strip()
        if not cmd:
            raise ValueError('AI 执行命令不能为空')
        updated['command'] = cmd
    if 'triage_command' in body:
        updated['triage_command'] = str(body['triage_command'] or '').strip()
    if 'max_retries' in body:
        retries = int(body['max_retries'])
        if not 0 <= retries <= 10:
            raise ValueError('max_retries 须在 0–10 之间')
        updated['max_retries'] = retries
    if 'allow_code_fix' in body:
        updated['allow_code_fix'] = bool(body['allow_code_fix'])
    if 'suppress_failure_notifications' in body:
        updated['suppress_failure_notifications'] = bool(body['suppress_failure_notifications'])
    if 'timeout_seconds' in body:
        timeout = int(body['timeout_seconds'])
        if not 30 <= timeout <= 1800:
            raise ValueError('timeout_seconds 须在 30–1800 之间')
        updated['timeout_seconds'] = timeout
    _write_json_atomic(fleet_root(config) / 'auto-heal.json', updated)
    return updated


def extract_json_object(text: str) -> dict | None:
    if not text:
        return None
    fenced = re.findall(r'```(?:json)?\s*(\{.*?\})\s*```', text, flags=re.S)
    for block in reversed(fenced):
        try:
            obj = json.loads(block)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    for match in re.finditer(r'\{[^{}]*\}', text, flags=re.S):
        try:
            obj = json.loads(match.group(0))
            if isinstance(obj, dict) and 'tier' in obj:
                return obj
        except ValueError:
            pass
    try:
        obj = json.loads(text.strip())
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    return None


def _skill_context_paths() -> list[str]:
    root = Path(__file__).resolve().parents[2]
    candidates = [
        root / 'skills' / 'ai-exp-app' / 'SKILL.md',
        root / 'skills' / 'ai-exp-app' / 'references' / 'local-fleet.md',
        root / 'skills' / 'ai-exp-app' / 'references' / 'local-install.md',
    ]
    return [str(p) for p in candidates if p.is_file()]


def _compact_log_tail(log_tail: str, *, max_bytes: int = 6144, max_lines: int = 100) -> str:
    """Strip progress-bar noise and cap log tail so Stage-1 triage stays cheap."""
    if not log_tail:
        return ''
    from .cli_overview import PROGRESS_NOISE_RE
    cleaned = log_tail.replace('\r\n', '\n').replace('\r', '\n')
    lines = [line for line in cleaned.splitlines() if line.strip() and not PROGRESS_NOISE_RE.match(line)]
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    text = '\n'.join(lines)
    if len(text.encode('utf-8', errors='replace')) > max_bytes:
        text = text[-max_bytes:]
        if '\n' in text:
            text = text.split('\n', 1)[1]
    return text


def build_triage_prompt(bundle_path: Path, bundle: dict) -> str:
    from .cli_overview import extract_log_error
    compact_tail = _compact_log_tail(str(bundle.get('log_tail') or ''))
    error_hint = extract_log_error(str(bundle.get('log_tail') or ''))
    triage_view = {
        'incident_id': bundle.get('incident_id'),
        'machine': bundle.get('machine'),
        'run_id': bundle.get('run_id'),
        'display_name': bundle.get('display_name'),
        'matrix_label': bundle.get('matrix_label'),
        'project_id': bundle.get('project_id'),
        'exit_code': bundle.get('exit_code'),
        'error_hint': error_hint,
        'log_error': bundle.get('log_error'),
        'retry_history': bundle.get('retry_history'),
        'parameters': bundle.get('parameters'),
        'log_tail': compact_tail,
    }
    return (
        'You are the Stage-1 Read-Only Triage Agent for AI Experiment.\n'
        'DO NOT run commands or edit files in this stage. Analyze the failure strictly from the compact incident summary below.\n'
        f'Full incident file (for Stage-2 if needed): {bundle_path}\n\n'
        'Classify this failure into exactly one tier:\n'
        '- "ops": Operational/transient failure (CUDA OOM fixable by lowering micro-batch and proportionally increasing grad_accum '
        'to preserve effective batch size, transient NCCL/network glitch, cache/path issue, GPU contention/requeue on free GPU/machine).\n'
        '- "code_fix": Concrete script/import/path/formatting bug in the project code that can be fixed without altering scientific '
        'hyperparameters (learning rate, seed, eval metric/protocol).\n'
        '- "escalate": Requires human decision (method divergence/NaN, missing large dataset/model download, scientific ambiguity, '
        'or repeated failures).\n\n'
        'Reply ONLY with a JSON object:\n'
        '{"tier": "ops" | "code_fix" | "escalate", "root_cause": "concise summary", "plan": "concrete next step"}\n\n'
        'Compact Incident JSON:\n'
        + json.dumps(triage_view, ensure_ascii=False, separators=(',', ':'))
    )


def build_execution_prompt(tier: str, triage: dict, bundle_path: Path, bundle: dict) -> str:
    machine = bundle.get('machine') or '<MACHINE>'
    run_id = bundle.get('run_id') or '<RUN_ID>'
    guardrails = (
        'STRICT GUARDRAILS & FAST CLI COMMANDS:\n'
        '1. Use AI-native CLI commands to minimize tool calls (never bypass with raw SQL or deleting history):\n'
        '   - Check free GPUs across machines: `ai-experiment fleet --cached`\n'
        f'   - Retry/tweak/move the failed run in ONE command (pass only changed fields): '
        f'`ai-experiment run retry {run_id} --machine {machine} [--set k=v ...] [--to-machine M2]`\n'
        f'   - Quick cloud check/fix script if needed: `ai-experiment task run --machine {machine} -c "..."`\n'
        '2. Respect all writable-directory rules in local-fleet.md (never write to remote home directories).\n'
        '3. NEVER modify scientific hyperparameters (learning rate, seed, benchmark order, evaluation metric/protocol) or delete existing results.\n'
        '4. Preserve or use the Matrix-aligned display name format.\n'
    )
    if tier == 'ops':
        scope = (
            'TIER: CONSERVATIVE OPS RECOVERY (NO CODE EDITS).\n'
            'Allowed: adjust micro-batch + grad_accum while keeping effective batch size identical, clear temp caches, '
            f'and requeue on a free GPU/eligible server via `ai-experiment run retry {run_id} --machine {machine} ...`.\n'
            'Forbidden: editing project source files.\n'
        )
    else:
        scope = (
            'TIER: AUTONOMOUS CODE FIX.\n'
            'Allowed: fix the specific code/script/path bug identified in triage, run a quick syntax/validation check, '
            f'and requeue via `ai-experiment run retry {run_id} --machine {machine} ...`.\n'
            'Forbidden: changing learning rates, seeds, evaluation formulas, or touching unrelated running experiments.\n'
        )
    return (
        f'You are the Stage-2 Auto-Heal Agent for AI Experiment.\n{scope}\n{guardrails}\n'
        f'Triage Diagnosis: {json.dumps(triage, ensure_ascii=False)}\n'
        f'Full Incident Bundle (with complete 64KB log_tail): {bundle_path}\n'
        f'Skill Docs: {", ".join(bundle.get("skill_docs") or [])}\n\n'
        'When finished, end your reply with a JSON object:\n'
        '{"outcome": "requeued" | "escalate", "new_run_id": "optional", "new_machine": "optional", "summary": "what was done"}\n'
    )


def invoke_agent_command(command_template: str, prompt: str, timeout_seconds: int) -> tuple[int, str, str]:
    argv = shlex.split(command_template)
    if not argv:
        raise ValueError('AI 执行命令为空')
    if '{prompt}' in argv:
        argv = [prompt if token == '{prompt}' else token for token in argv]
        stdin_text = None
    else:
        stdin_text = prompt
    env = dict(os.environ)
    result = subprocess.run(
        argv,
        input=stdin_text,
        capture_output=True,
        text=True,
        errors='replace',
        timeout=timeout_seconds,
        env=env,
    )
    return result.returncode, result.stdout, result.stderr


class AutoHealManager:
    def __init__(self, store: Store, config: Config, runner=invoke_agent_command):
        self.store = store
        self.config = config
        self.runner = runner
        self.lock = threading.RLock()
        self._active = False

    def config_state(self) -> dict:
        return load_config(self.config)

    def update_config(self, body: dict) -> dict:
        return save_config(self.config, body)

    def incidents(self, limit: int = 30) -> list[dict]:
        rows = self.store.list('auto_heal_incidents')
        rows.sort(key=lambda r: r.get('updated_at') or r.get('created_at') or 0, reverse=True)
        return rows[:limit]

    def _retry_count_for(self, machine: str, run: dict, matrix_cell: dict | None) -> list[dict]:
        prior = []
        run_id = run.get('id')
        for row in self.store.list('auto_heal_incidents'):
            same_run = row.get('machine') == machine and row.get('run_id') == run_id
            same_cell = bool(matrix_cell) and row.get('matrix_cell') == matrix_cell
            if (same_run or same_cell) and row.get('status') in {'requeued', 'escalated', 'failed'}:
                prior.append({
                    'incident_id': row.get('id'),
                    'run_id': row.get('run_id'),
                    'tier': row.get('tier'),
                    'root_cause': row.get('root_cause'),
                    'outcome': row.get('status'),
                    'summary': row.get('summary'),
                })
        return prior

    def _fetch_log_tail(self, profile: Config, run_id: str) -> tuple[str, str | None]:
        try:
            status = service_status(profile)
        except Exception as exc:
            return '', str(exc)
        if not status:
            return '', '机器本地服务未运行，暂未拉取日志'
        try:
            client = Client(status['url'], timeout=30)
            reply = client.get(f'/api/runs/{run_id}/log?tail=true&limit=65536')
            text = reply.get('text') or reply.get('content') or '' if isinstance(reply, dict) else str(reply)
            return text[-65536:], None
        except Exception as exc:
            return '', str(exc)

    def _escalate_notification(self, incident: dict, reason: str) -> None:
        notice_id = f"heal-{incident['id']}"
        label = incident.get('matrix_label') or incident.get('display_name') or incident.get('run_id')
        self.store.put('notifications', notice_id, {
            'id': notice_id,
            'run_id': incident['run_id'],
            'machine': incident['machine'],
            'title': f"[{incident['machine']}] AI 自愈需人工介入",
            'body': f"{label}：{reason[:220]}",
            'read': False,
            'created_at': time.time(),
            'source': 'auto_heal',
        })

    def enqueue_incident(self, machine: str, run: dict, *, manual: bool = False) -> dict | None:
        run_id = run.get('id')
        attempt_id = run.get('attempt_id') or str(run.get('ended_at') or '0')
        dedupe_key = f'{machine}:{run_id}:{attempt_id}'
        with self.lock:
            existing = self.store.get('auto_heal_incidents', dedupe_key)
            if existing and not manual:
                return None
            incident_id = dedupe_key if not existing else f'{dedupe_key}:{uuid.uuid4().hex[:6]}'
            labels = matrix_labels_by_run(self.config)
            meta = labels.get((machine, run_id)) or {}
            record = {
                'id': incident_id,
                'machine': machine,
                'run_id': run_id,
                'attempt_id': attempt_id,
                'display_name': run.get('display_name') or run_id,
                'matrix_label': meta.get('label') or '',
                'matrix_cell': meta.get('cell'),
                'project_id': run.get('project_id'),
                'remote_path': run.get('remote_path'),
                'exit_code': (run.get('exit') or {}).get('exit_code'),
                'status': 'queued',
                'tier': None,
                'root_cause': '',
                'plan': '',
                'summary': '',
                'manual': manual,
                'created_at': time.time(),
                'updated_at': time.time(),
            }
            self.store.put('auto_heal_incidents', incident_id, record)
            return record

    def trigger_manual(self, machine: str, run_id: str) -> dict:
        machines = profiles(self.config) or {self.config.local_settings.get('ssh_alias') or 'primary': self.config}
        profile = machines.get(machine)
        if profile is None:
            raise ValueError(f'未知机器：{machine}')
        db_path = profile.data_dir / 'app.sqlite3'
        runs = read_documents(db_path, ('runs',), timeout=0.1).get('runs', {}) if db_path.is_file() else {}
        run = runs.get(run_id)
        if not run:
            raise KeyError(f'在 {machine} 上未找到实验：{run_id}')
        record = self.enqueue_incident(machine, run, manual=True)
        return self.process_incident(record['id'], profile, run)

    def process_incident(self, incident_id: str, profile: Config, run: dict) -> dict:
        cfg = self.config_state()
        record = self.store.get('auto_heal_incidents', incident_id)
        if not record:
            raise KeyError(incident_id)
        prior = self._retry_count_for(record['machine'], run, record.get('matrix_cell'))
        if not record.get('manual') and len(prior) >= cfg['max_retries']:
            reason = f"同一实验已自动尝试修复 {len(prior)} 次（上限 {cfg['max_retries']}），升级人工处理"
            updated = {**record, 'status': 'escalated', 'tier': 'escalate', 'summary': reason, 'updated_at': time.time()}
            self.store.put('auto_heal_incidents', incident_id, updated)
            self._escalate_notification(updated, reason)
            return updated

        record = {**record, 'status': 'triaging', 'updated_at': time.time()}
        self.store.put('auto_heal_incidents', incident_id, record)

        log_tail, log_error = self._fetch_log_tail(profile, record['run_id'])
        if log_error and any(marker in log_error for marker in TRANSIENT_MARKERS):
            # Transient SSH backoff: defer without consuming a retry attempt.
            deferred = {**record, 'status': 'deferred', 'summary': f'SSH 暂不可用，稍后重试：{log_error[:160]}', 'updated_at': time.time()}
            self.store.put('auto_heal_incidents', incident_id, deferred)
            return deferred

        bundle_dir = fleet_root(self.config) / 'auto-heal' / re.sub(r'[^A-Za-z0-9_.-]+', '_', incident_id)
        bundle_dir.mkdir(parents=True, exist_ok=True)
        bundle = {
            'incident_id': incident_id,
            'machine': record['machine'],
            'run_id': record['run_id'],
            'attempt_id': record['attempt_id'],
            'display_name': record['display_name'],
            'matrix_label': record['matrix_label'],
            'matrix_cell': record['matrix_cell'],
            'project_id': record['project_id'],
            'remote_path': record['remote_path'],
            'exit_code': record['exit_code'],
            'parameters': run.get('parameters'),
            'log_tail': log_tail,
            'log_error': log_error,
            'retry_history': prior,
            'skill_docs': _skill_context_paths(),
        }
        bundle_path = bundle_dir / 'incident.json'
        _write_json_atomic(bundle_path, bundle)

        triage_cmd = cfg.get('triage_command') or cfg['command']
        try:
            code, stdout, stderr = self.runner(triage_cmd, build_triage_prompt(bundle_path, bundle), cfg['timeout_seconds'])
            triage = extract_json_object(stdout) or {}
            tier = triage.get('tier') if triage.get('tier') in {'ops', 'code_fix', 'escalate'} else 'escalate'
            root_cause = str(triage.get('root_cause') or stderr.strip()[:240] or f'Triage exit {code}').strip()
            plan = str(triage.get('plan') or '').strip()
        except Exception as exc:
            updated = {**record, 'status': 'escalated', 'tier': 'escalate', 'root_cause': str(exc)[:240],
                       'summary': f'Triage 执行异常：{str(exc)[:200]}', 'updated_at': time.time()}
            self.store.put('auto_heal_incidents', incident_id, updated)
            self._escalate_notification(updated, updated['summary'])
            return updated

        if tier == 'code_fix' and not cfg.get('allow_code_fix', True):
            tier = 'escalate'
            plan = '已关闭高自治代码修复权限，升级人工确认：' + plan

        if tier == 'escalate':
            updated = {**record, 'status': 'escalated', 'tier': 'escalate', 'root_cause': root_cause,
                       'plan': plan, 'summary': root_cause, 'bundle_path': str(bundle_path), 'updated_at': time.time()}
            self.store.put('auto_heal_incidents', incident_id, updated)
            self._escalate_notification(updated, root_cause)
            return updated

        # Stage 2: Execute conservative ops or autonomous code_fix.
        executing = {**record, 'status': f'executing_{tier}', 'tier': tier, 'root_cause': root_cause,
                     'plan': plan, 'bundle_path': str(bundle_path), 'updated_at': time.time()}
        self.store.put('auto_heal_incidents', incident_id, executing)
        try:
            code, stdout, stderr = self.runner(
                cfg['command'],
                build_execution_prompt(tier, {'tier': tier, 'root_cause': root_cause, 'plan': plan}, bundle_path, bundle),
                cfg['timeout_seconds'],
            )
            reply = extract_json_object(stdout) or {}
            outcome = reply.get('outcome')
            summary = str(reply.get('summary') or stdout.strip()[-300:] or stderr.strip()[-300:] or f'exit {code}').strip()
            if code == 0 and outcome == 'requeued':
                final = {
                    **executing,
                    'status': 'requeued',
                    'new_run_id': reply.get('new_run_id'),
                    'new_machine': reply.get('new_machine') or record['machine'],
                    'summary': summary,
                    'updated_at': time.time(),
                }
                self.store.put('auto_heal_incidents', incident_id, final)
                return final
            final = {**executing, 'status': 'escalated', 'summary': summary, 'updated_at': time.time()}
            self.store.put('auto_heal_incidents', incident_id, final)
            self._escalate_notification(final, summary)
            return final
        except Exception as exc:
            final = {**executing, 'status': 'escalated', 'summary': f'自愈执行异常：{str(exc)[:200]}', 'updated_at': time.time()}
            self.store.put('auto_heal_incidents', incident_id, final)
            self._escalate_notification(final, final['summary'])
            return final

    def scan_once(self) -> int:
        cfg = self.config_state()
        if not cfg.get('enabled'):
            return 0
        enabled_at = float(cfg.get('enabled_at') or 0.0)
        machines = profiles(self.config) or {self.config.local_settings.get('ssh_alias') or 'primary': self.config}
        handled = 0
        for name, profile in machines.items():
            db_path = profile.data_dir / 'app.sqlite3'
            if not db_path.is_file():
                continue
            try:
                runs = read_documents(db_path, ('runs',), timeout=0.05).get('runs', {})
            except (OSError, ValueError):
                continue
            for run in runs.values():
                if not isinstance(run, dict) or run.get('status') != 'failed' or run.get('external'):
                    continue
                ended_at = float(run.get('ended_at') or (run.get('exit') or {}).get('at') or 0.0)
                if ended_at and enabled_at and ended_at < enabled_at:
                    continue
                incident = self.enqueue_incident(name, run, manual=False)
                if incident:
                    self.process_incident(incident['id'], profile, run)
                    handled += 1
        return handled

    async def worker(self):
        while True:
            try:
                await asyncio.to_thread(self.scan_once)
            except Exception:
                pass
            await asyncio.sleep(20)

    def router(self) -> APIRouter:
        routes = APIRouter(prefix='/api/auto-heal')

        @routes.get('/config')
        def read_cfg():
            return self.config_state()

        @routes.put('/config')
        def write_cfg(body: dict):
            try:
                return self.update_config(body)
            except (ValueError, TypeError) as exc:
                raise HTTPException(422, str(exc)) from exc

        @routes.get('/incidents')
        def list_incidents(limit: int = 30):
            return {'config': self.config_state(), 'incidents': self.incidents(limit=max(1, min(limit, 100)))}

        @routes.post('/trigger')
        def trigger(body: dict):
            machine = str(body.get('machine') or '').strip()
            run_id = str(body.get('run_id') or '').strip()
            if not machine or not run_id:
                raise HTTPException(422, '需要指定 machine 与 run_id')
            try:
                return self.trigger_manual(machine, run_id)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            except KeyError as exc:
                raise HTTPException(404, str(exc)) from exc

        return routes
