import time
import logging
import sqlite3
import uuid
import base64
import threading
from fastapi import APIRouter, HTTPException
from ai_exp_app.config import local_settings
from ai_exp_app.projects.api import project_or_404, project_payload, remote, schema_for, validate_schema, resume_draft
from .monitor import empty_snapshot, summarize, with_age, training_summary, with_history_eta


def apply_started_event(store, event: dict) -> bool:
    if event.get("kind") != "started":
        return False
    run = store.get("runs", event["run_id"]) or {}
    project_id = event.get("project_id") or run.get("project_id")
    if not project_id:
        return False
    with store.lock:
        old = store.get("last_runs", project_id)
        seq = event.get("seq", 0)
        if old and old.get("started_seq", 0) >= seq:
            return False
        store.put("last_runs", project_id, {"started_seq": seq, "run_id": event["run_id"], "parameters": event.get("payload", {}).get("parameters") or run.get("parameters", {}), "code": run.get("code", {})})
    return True


class RunService:
    def __init__(self, store):
        self.store = store
        self.connection = {"connected": False, "error": "尚未连接", "last_checked": None}
        self.snapshot = {"runs": [], "queue": [], "paused": False, "revision": 0, "gpus": [], "events": []}
        self._refresh_lock = threading.Lock()
        self._inventory_source = None

    def alias(self):
        projects = self.store.list("projects")
        return projects[0].get("ssh_alias", "gpu") if projects else local_settings(self.store)['ssh_alias']

    def refresh(self, force=False):
        if not self._refresh_lock.acquire(blocking=force):
            with self._refresh_lock:
                return
        try:
            self._refresh()
        finally:
            self._refresh_lock.release()

    def _record_scheduler_check(self, source, states=None):
        try:
            self.store.record_scheduler_check(source, self.connection['last_checked'], states)
        except sqlite3.Error as exc:
            logging.getLogger(__name__).warning("Cannot cache scheduler status: %s", exc)

    def _refresh(self, full=False):
        if not full and not self.store.list("projects") and not self.store.list("runs"):
            return
        source = None
        try:
            source = self.monitor_source()
            payload = {'include_gpus': True, 'fresh': True, 'monitor_summary': True} if full else {'include_gpus': False}
            result = remote(source['ssh_alias'], "status", payload)
            self.snapshot = result
            self._inventory_source = source
            self.connection = {"connected": True, "error": None, "last_checked": time.time()}
            runs = result.get("runs", [])
            if isinstance(runs, dict):
                runs = list(runs.values())
            states = {run.get('run_id') or run['id']: {
                'status':run.get('status'), 'attempt_id':run.get('attempt_id'),
                'started_at':run.get('attempt_started_at')} for run in runs}
            self._record_scheduler_check(source, states)
            for run in runs:
                id = run.get("run_id", run.get("id"))
                old = self.store.get("runs", id) or {}
                project = self.store.get("projects", run.get("project_id", old.get("project_id", ""))) or {}
                combined = {**old, **run, "id": id, "run_id": id, "ssh_alias": project.get("ssh_alias", self.alias())}
                if 'remaining' not in run:
                    combined.pop('remaining', None)
                if 'progress' not in run:
                    combined.pop('progress', None)
                if 'progress_timing' not in run:
                    combined.pop('progress_timing', None)
                if 'training' not in run:
                    combined.pop('training', None)
                if 'edit' not in run:
                    combined.pop('edit', None)
                combined["run_dir"] = run.get("run_dir") or run.get("remote_path") or old.get("run_dir")
                combined["remote_path"] = combined["run_dir"]
                self.store.put("runs", id, combined)
                if (not old or old.get("parameters") != combined.get("parameters") or
                        (old.get("snapshot") or {}).get("id") != (combined.get("snapshot") or {}).get("id")):
                    from ..analysis.matrix_trials import observe_run
                    observe_run(self.store, combined)
            # Terminal-launched experiments are visible for monitoring, but remain
            # outside the platform queue and cannot be stopped from this UI.
            external = result.get("external_runs", [])
            for run in external:
                existing = self.store.get("runs", run["id"]) or {}
                combined = {**existing, **run}
                if 'progress_timing' not in run:
                    combined.pop('progress_timing', None)
                if 'training' not in run:
                    combined.pop('training', None)
                self.store.put("runs", run["id"], combined)
            # Drop locally cached terminal runs the remote no longer reports; only
            # trust the absence when the external inventory itself was readable.
            if "external_error" not in result:
                seen = {run["id"] for run in external}
                for row in self.store.list("runs"):
                    if row.get("external") and row["id"] not in seen:
                        self.store.delete("runs", row["id"])
            for event in result.get("events", []):
                apply_started_event(self.store, event)
                if event.get("kind") == "failed":
                    event_id = event.get("event_id", str(event.get("seq")))
                    if not self.store.get("notifications", event_id):
                        run = self.store.get("runs", event.get("run_id", "")) or {}
                        self.store.put("notifications", event_id, {"id": event_id, "run_id": event.get("run_id"), "title": f"实验失败：{run.get('display_name', '未命名实验')}", "body": str(event.get("payload", {}).get("error", "请查看实验日志"))[:400] + "；后续队列已暂停", "read": False, "delivered": False, "created_at": time.time()})
        except Exception as exc:
            message = str(getattr(exc, "detail", exc))
            self.connection = {"connected": False, "error": message, "last_checked": time.time()}
            self._record_scheduler_check(source)

    def monitor_source(self):
        settings = local_settings(self.store)
        return {**{key: settings[key] for key in ('connection_mode', 'remote_root', 'remote_state_dir')},
                'ssh_alias': self.alias()}

    def cached_monitor_snapshot(self, source):
        previous = self.store.get('system', 'monitor_snapshot')
        if previous and previous.get('source') == source:
            return previous
        unavailable = empty_snapshot()
        if previous:
            message = 'Cached monitor snapshot belongs to a different cloud source; collect a fresh snapshot'
            unavailable['connection']['error'] = message
            unavailable['errors'] = [{'source': 'snapshot', 'message': message}]
        return {**unavailable, 'source': source}

    def monitor_snapshot(self, cached=False):
        requested_at = time.time()
        if cached:
            return with_age(self.cached_monitor_snapshot(self.monitor_source()), requested_at)
        with self._refresh_lock:
            source = self.monitor_source()
            previous = self.cached_monitor_snapshot(source)
            # Concurrent full-snapshot requests can share the completed collection.
            if previous and (previous.get('checked_at') or 0) >= requested_at:
                return with_age(previous, time.time())
            self._refresh(full=True)
            history = self.store.list('history')
            reported = self.snapshot.get('runs', [])
            reported = list(reported.values()) if isinstance(reported, dict) else reported
            reported_ids = {run.get('run_id') or run.get('id')
                            for run in reported + self.snapshot.get('external_runs', [])}
            all_runs = self.store.list('runs')
            runs = [self.display_run(run, history, all_runs=all_runs) for run in all_runs
                    if (run.get('run_id') or run.get('id')) in reported_ids
                    and (not run.get('monitor_hidden') or run.get('status') not in {'paused', 'stopped', 'failed', 'completed'})]
            result = {**summarize(self.snapshot, runs, self.connection, previous, time.time()), 'source': source}
            self.store.put('system', 'monitor_snapshot', result)
            return with_age(result, time.time())

    def run(self, id):
        run = self.store.get("runs", id)
        if not run:
            raise HTTPException(404, "实验不存在")
        return run

    def _peer_completed_runs(self):
        try:
            from ..config import Config
            from ..fleet import load_fleet_completed_runs
            from ..machines import fleet_root
            cfg = Config.load()
            root = fleet_root(cfg).resolve()
            store_path = getattr(self.store, 'path', None)
            if store_path is None:
                return [], ''
            resolved = store_path.resolve()
            if root != resolved.parent and root not in resolved.parents:
                return [], ''
            mname = resolved.parent.name if resolved.parent.parent.name == 'machines' else self.alias()
            return load_fleet_completed_runs(cfg), mname
        except Exception:
            return [], ''

    def display_run(self, run, history, all_runs=None):
        if all_runs is None:
            all_runs = self.store.list('runs')
        peer_runs, mname = self._peer_completed_runs()
        run = with_history_eta(run, all_runs, history=history, peer_runs=peer_runs, machine_name=mname or self.alias())
        identity = run.get('id') or run.get('run_id')
        run = {**run, 'run_id': identity, 'training': training_summary(run)}
        candidates = [h for h in history if h.get('visibility') != 'removed']
        saved = next((h for h in candidates if h['id'] == identity or h.get('run_id') == identity), None)
        if saved is None:
            path = (run.get('remote_path') or run.get('run_dir') or '').rstrip('/')
            saved = next((h for h in candidates if path
                          and h.get('source', {}).get('kind') == 'remote'
                          and h['source'].get('path', '').rstrip('/') == path
                          and h['source'].get('ssh_alias', 'gpu') == run.get('ssh_alias', 'gpu')), None)
        name = (saved or {}).get('display_name') or (saved or {}).get('name')
        return {**run, 'display_name': name} if name else run

    def create_router(self):
        router = APIRouter(prefix="/api")
        from .reconfigure import register_routes
        register_routes(router, self, remote)

        @router.get("/connection")
        def connection():
            return self.connection

        @router.post("/connection/probe")
        def probe():
            # A diagnostic is not an inventory refresh. Do not replace the
            # App's connection state, nor open another channel during a refresh.
            if not self._refresh_lock.acquire(blocking=False):
                return {"connected": False, "error": "正在刷新监控，本次未发起连接探测",
                        "last_checked": None}
            try:
                remote(self.alias(), "status", {"include_gpus": False})
            except HTTPException as exc:
                return {"connected": False, "error": str(exc.detail), "last_checked": time.time()}
            finally:
                self._refresh_lock.release()
            return {"connected": True, "error": None, "last_checked": time.time()}

        @router.post("/connection/refresh")
        def refresh():
            self.refresh()
            return self.connection

        @router.get("/monitor/snapshot")
        def cached_snapshot():
            return self.monitor_snapshot(cached=True)

        @router.post("/monitor/snapshot")
        def monitor_snapshot():
            return self.monitor_snapshot()

        @router.get("/runs")
        def runs():
            history = self.store.list('history')
            result = []
            # Old workspace records remain cached, but must not drive live reads
            # after the current agent has reported a different inventory.
            source = self.monitor_source()
            inventory = self.snapshot if self._inventory_source == source else self.cached_monitor_snapshot(source)
            reported_ids = None
            if self._inventory_source == source or inventory.get('snapshot_at') is not None:
                reported = inventory.get('runs', [])
                reported = list(reported.values()) if isinstance(reported, dict) else reported
                reported_ids = {r.get('run_id') or r.get('id') for r in reported}
            all_runs = self.store.list("runs")
            for run in all_runs:
                if (reported_ids is not None and not run.get('external')
                        and run.get('status') in {'running', 'starting', 'stopping', 'queued'}
                        and (run.get('run_id') or run.get('id')) not in reported_ids):
                    continue
                if run.get('monitor_hidden') and run.get('status') in {'paused', 'stopped', 'failed', 'completed'}:
                    continue
                item = {key: value for key, value in self.display_run(run, history, all_runs=all_runs).items()
                        if key not in {'schema', 'resolved_parameters'}}
                if isinstance(item.get('snapshot'), dict):
                    item['snapshot'] = {key: value for key, value in item['snapshot'].items() if key != 'manifest'}
                result.append(item)
            return result

        @router.get("/runs/{id}")
        def run(id: str):
            return self.display_run(self.run(id), self.store.list('history'))

        @router.get("/runs/{id}/results")
        def results(id: str, task: str | None = None, raw: bool = False):
            from .results import validate_options, unavailable
            run = self.run(id)
            validate_options(task, raw)
            path = run.get('remote_path') or run.get('run_dir')
            if not path:
                return unavailable(id, task)
            result = remote(run.get('ssh_alias') or self.alias(), 'run_results',
                            {'path': path, 'task': task, 'raw': raw})
            return {'run_id': id, **result}

        @router.post("/runs/matrix-files")
        def registered_matrix_files(body: dict):
            from .results import matrix_files
            return matrix_files(self.store, self.alias, remote, body)

        @router.post("/runs/results")
        def results_batch(body: dict):
            from .results import read_many
            return read_many(self.store, self.alias, remote, body)

        def submit_run(body, batch_schema=None):
            project = project_or_404(self.store, body.get("project_id", ""))
            code = body.get("code") or project.get("code", {"kind": "working_tree", "ref": None})
            schema = (schema_for(self.store, project["id"], code, refresh=True)
                      if batch_schema is None else batch_schema)
            draft = resume_draft(self.store, project, body.get("resume_ticket"))
            result = validate_schema(schema, body.get("parameters", {}), is_resume=draft is not None)
            if result["errors"]:
                raise HTTPException(422, result)
            id = body.get("run_id") or body.get("request_id") or str(uuid.uuid4())
            mode = body.get("mode", "start")
            if mode == "immediate":
                mode = "start"
            if mode not in {"start", "queue"}:
                raise HTTPException(422, "请选择启动或加入队列")
            payload = {"run_id": id, "project_id": project["id"], "display_name": body.get("display_name") or body.get("name") or project["name"], "parameters": result["parameters"], "code": code, "mode": mode, "project": {**project_payload(self.store, project), **({"integration": schema["integration"]} if "integration" in schema else {})}}
            request_id = body.get("request_id") or id
            if draft:
                payload['resume'] = {'path': draft['path'], 'identity': draft['identity'], 'history_id': draft['history_id']}
            pending = self.store.get("submissions", request_id)
            if pending and pending["payload"] != payload:
                raise HTTPException(409, "此请求标识已用于不同参数")
            self.store.put("submissions", request_id, {"id": request_id, "payload": payload, "alias": project["ssh_alias"]})
            response = remote(project["ssh_alias"], "submit", payload, request_id=request_id)
            initial = {**payload, "id": id, "status": "queued" if mode == "queue" else "starting", "ssh_alias": project["ssh_alias"]}
            if batch_schema is not None:
                initial.update(response, ssh_alias=project["ssh_alias"])
            self.store.put("runs", id, initial)
            from ..analysis.matrix_trials import observe_run
            observe_run(self.store, initial)
            if batch_schema is None:
                self.refresh(force=True)
            return {**(self.store.get("runs", id) or initial), "warnings": result["warnings"], "submission": response}

        @router.post("/runs", status_code=201)
        def submit(body: dict):
            return submit_run(body)

        @router.post("/runs/batch")
        def submit_batch(body: dict):
            from ai_exp_app.cli_batch_runs import assert_same_run, batch_result, canonical, checked_plan, parameters
            from ai_exp_app.transport.ssh import rpc_stream
            try:
                plan = checked_plan(body)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            project = project_or_404(self.store, plan['project_id'])
            alias = project['ssh_alias']
            rows = [{**{k: item[k] for k in ('request_id', 'display_name')}, 'state': 'not_attempted'}
                    for item in plan['items']]

            def report(code=0, **extra):
                return {**batch_result(plan, rows, code, **extra), 'exit_code': code}

            with rpc_stream(alias):
                try:
                    schema = schema_for(self.store, project['id'], plan['code'], refresh=True)
                except HTTPException as exc:
                    return report(4, preflight_error=exc.detail)
                errors, warnings = [], []
                for item, row in zip(plan['items'], rows):
                    result = validate_schema(schema, item['parameters'])
                    if result['errors'] or canonical(parameters(result['parameters'])) != canonical(item['parameters']):
                        errors.append({**row, 'error': result['errors'] or 'Validation would change saved parameters'})
                    if result['warnings']:
                        warnings.append({**row, 'warnings': result['warnings']})
                if errors:
                    return report(4, validation_errors=errors, validation_warnings=warnings)
                inventory = None
                for item, row in zip(plan['items'], rows):
                    ident = item['request_id']
                    try:
                        receipt = remote(alias, 'request_status', {'request_id': ident})
                        if receipt is not None:
                            run = assert_same_run(receipt.get('result'), plan, item)
                        else:
                            if inventory is None:
                                snapshot = remote(alias, 'status', {'include_gpus': False})
                                runs = snapshot['runs']
                                inventory = runs if isinstance(runs, dict) else {run['id']: run for run in runs}
                            run = inventory.get(ident)
                            if run is not None:
                                assert_same_run(run, plan, item)
                        recovered = run is not None
                        if not recovered:
                            run = submit_run({'project_id': project['id'], 'mode': plan['mode'], 'code': plan['code'],
                                              **item, 'run_id': ident}, batch_schema=schema)
                            assert_same_run(run, plan, item)
                        row.update(state='submitted', run_status=run.get('status'), recovered=recovered)
                    except (HTTPException, ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
                        row.update(state='unknown', error=getattr(exc, 'detail', str(exc)))
                        return report(4, validation_warnings=warnings)
                return report(validation_warnings=warnings)

        @router.get("/requests/{id}")
        def request(id: str):
            pending = self.store.get("submissions", id)
            return remote(pending.get("alias", self.alias()) if pending else self.alias(), "request_status", {"request_id": id})

        @router.post("/runs/{id}/stop")
        def stop(id: str, body: dict):
            item = self.run(id)
            if body.get("confirmed") is not True:
                raise HTTPException(409, "停止实验需要确认")
            result = remote(item.get("ssh_alias", self.alias()), "stop", {"run_id": id, "confirmed": True, "pause_queue": bool(body.get("pause_queue"))}, body.get("request_id"))
            self.refresh(force=True)
            return result

        @router.post("/runs/{id}/pause")
        def pause_run(id: str, body: dict):
            item = self.run(id)
            if body.get("confirmed") is not True:
                raise HTTPException(409, "暂停实验需要确认")
            if item.get("external"):
                result = remote(item.get("ssh_alias", self.alias()), "pause_external", {
                    "run_id": id, "confirmed": True
                }, body.get("request_id"))
                self.refresh(force=True)
                return result
            result = remote(item.get("ssh_alias", self.alias()), "pause", {
                "run_id": id, "confirmed": True, "pause_queue": bool(body.get("pause_queue"))
            }, body.get("request_id"))
            self.refresh(force=True)
            return result

        @router.post("/runs/{id}/adopt")
        def adopt_run(id: str, body: dict = {}):
            item = self.run(id)
            if not item.get('external'):
                raise HTTPException(409, '此实验已由工作台管理')
            result = remote(item.get('ssh_alias', self.alias()), 'adopt_external', {'run_id': id})
            self.refresh(force=True)
            return result

        @router.post("/runs/{id}/resume")
        def resume(id: str, body: dict = {}):
            item = self.run(id)
            result = remote(item.get("ssh_alias", self.alias()), "resume", {"run_id": id, "mode": body.get("mode", "queue")}, body.get("request_id"))
            self.refresh(force=True)
            return result

        @router.post("/runs/remove-finished")
        def remove_finished(body: dict):
            if body.get("confirmed") is not True:
                raise HTTPException(409, "移除记录需要确认")
            allowed = {'paused', 'stopped', 'failed', 'completed'}
            requested = set(body.get("statuses") or allowed)
            if not requested <= allowed:
                raise HTTPException(422, "仅允许删除已结束或已暂停实验的监控记录")
            removed = []
            with self.store.lock:
                for item in self.store.list("runs"):
                    if item.get("monitor_hidden") or item.get("external"):
                        continue
                    if item.get("status") in requested:
                        self.store.put("runs", item["id"], {**item, "monitor_hidden": True})
                        removed.append(item["id"])
            return {"removed_ids": removed, "count": len(removed)}

        @router.post("/runs/{id}/remove")
        def remove(id: str, body: dict):
            item = self.run(id)
            if body.get("confirmed") is not True:
                raise HTTPException(409, "移除记录需要确认")
            if not item.get('external'):
                if item.get('status') not in {'paused', 'stopped', 'failed', 'completed'}:
                    raise HTTPException(409, '仅允许删除已结束或已暂停实验的监控记录')
                self.store.put('runs', id, {**item, 'monitor_hidden': True})
                return {'id': id, 'removed': True}
            result = remote(item.get("ssh_alias", self.alias()), "remove_external", {"run_id": id, "confirmed": True}, body.get("request_id"))
            self.store.delete("runs", id)
            self.refresh(force=True)
            return result

        @router.get("/runs/{id}/log")
        def log(id: str, offset: int = 0, limit: int = 65536, tail: bool = False):
            item = self.run(id)
            payload = {"run_id": id, "offset": max(0, offset), "limit": min(max(limit, 1), 262144)}
            if tail:payload['tail'] = True
            if item.get("external"):
                payload["path"] = item.get("remote_path")
            result = remote(item.get("ssh_alias", self.alias()), "read_log", payload)
            if 'text' not in result:
                result['text'] = result['content'] if 'content' in result else base64.b64decode(result.get('data', '')).decode('utf-8', errors='replace')
            return result

        @router.get("/queue")
        def queue():
            items = self.snapshot.get("queue", [])
            values = [self.store.get("runs", x) if isinstance(x, str) else x for x in items]
            history = self.store.list('history')
            return {"runs": [self.display_run(v, history) for v in values if v], "paused": self.snapshot.get("paused", False), "revision": self.snapshot.get("revision", 0)}

        def queue_edit(id, operation, body):
            item = self.run(id)
            payload = {**body, "run_id": id}
            if operation == "queue_edit_save":
                draft = body.get("draft", {})
                result = validate_schema(item["schema"], draft.get("parameters", {}))
                if result["errors"]:
                    raise HTTPException(422, result)
                payload["draft"] = {**draft, "parameters": result["parameters"]}
            result = remote(item.get("ssh_alias", self.alias()), operation, payload)
            if operation != "queue_edit_draft":
                self.store.put("runs", id, {**result, "ssh_alias": item.get("ssh_alias", self.alias())})
            if operation == "queue_edit_save":
                from ..analysis.matrix_trials import observe_run
                observe_run(self.store, result)
                self.refresh(force=True)
            if operation == "queue_edit_begin":
                path = result.get("project", {}).get("path")
                project = next((p for p in self.store.list("projects") if p.get("remote_path") == path), None)
                return {**result, "project_id": (project or {}).get("id", result.get("project_id")),
                        "project_name": (project or {}).get("name", path or "原项目")}
            return result

        @router.post("/queue/{id}/edit")
        def begin_edit(id: str, body: dict):
            return queue_edit(id, "queue_edit_begin", body)

        @router.patch("/queue/{id}/edit")
        def draft_edit(id: str, body: dict):
            return queue_edit(id, "queue_edit_draft", body)

        @router.post("/queue/{id}/edit/save")
        def save_edit(id: str, body: dict):
            return queue_edit(id, "queue_edit_save", body)

        @router.delete("/queue/{id}/edit")
        def cancel_edit(id: str, body: dict):
            return queue_edit(id, "queue_edit_cancel", body)

        @router.put("/queue/order")
        def reorder(body: dict):
            result = remote(self.alias(), "queue_order", body)
            self.refresh(force=True)
            return result

        @router.post("/queue/pause")
        def pause(body: dict = {}):
            result = remote(self.alias(), "queue_pause", {})
            self.refresh(force=True)
            return result

        @router.post("/queue/resume")
        def unpause(body: dict = {}):
            result = remote(self.alias(), "queue_resume", {})
            self.refresh(force=True)
            return result

        @router.delete("/queue/{id}")
        def dequeue(id: str):
            result = remote(self.alias(), "queue_remove", {"run_id": id})
            self.refresh(force=True)
            return result

        @router.post("/queue/{id}/start")
        def force_start_queued(id: str, body: dict):
            item = self.run(id)
            gpu_ids = body.get("gpu_ids")
            if gpu_ids is None and body.get("gpu_id") is not None:
                gpu_ids = [body["gpu_id"]]
            if (not isinstance(gpu_ids, list) or not gpu_ids
                    or any(isinstance(g, bool) or not isinstance(g, int) or g < 0 for g in gpu_ids)):
                raise HTTPException(422, "请指定要运行的 GPU 编号列表 gpu_ids")
            result = remote(
                item.get("ssh_alias", self.alias()),
                "queue_force_start",
                {"run_id": id, "gpu_ids": gpu_ids},
                body.get("request_id"),
            )
            self.refresh(force=True)
            return result

        @router.get("/gpus")
        def gpus():
            return self.snapshot.get("gpus", [])

        return router
