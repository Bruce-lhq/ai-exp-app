import json
import re
import uuid
from pathlib import PurePosixPath
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from ai_exp_app.parameters.validation import validate_parameters
from ai_exp_app.config import local_settings


def remote(alias, operation, payload, request_id=None):
    from ai_exp_app.transport.ssh import call_remote
    try:
        timeout = (payload.get('timeout_s', 1800) + 15 if operation == 'reconfigure_wait' else
                   180 if operation in {'reconfigure_preview', 'run_reconfigure'} else
                   150 if operation in {'checkpoint_preview', 'submit', 'resume', 'queue_edit_save'} else 40)
        return call_remote(alias, {"version": 1, "request_id": request_id or str(uuid.uuid4()), "operation": operation, "payload": payload}, timeout_s=timeout)
    except Exception as exc:
        detail = str(exc)
        if getattr(exc, 'details', None):
            detail += '\n' + str(exc.details)
        code = getattr(exc, 'code', '')
        status = 409 if code in {'REVISION_CONFLICT','QUEUE_AHEAD','QUEUE_PAUSED','RESOURCE_UNAVAILABLE','REQUEST_CONFLICT','QUEUE_STATE','EDIT_LOCKED','EDIT_CONFLICT'} else 422 if code in {'RESULT_OPTIONS', 'RESULT_TASK', 'RESULT_PATH'} else 502
        raise HTTPException(status, detail) from exc


def project_or_404(store, id):
    item = store.get("projects", id)
    if not item:
        raise HTTPException(404, "项目不存在")
    return item


def project_payload(store, project):
    config = project.get("config", {})
    settings = local_settings(store)
    return {**config, "path": project.get("remote_path"),
            "python": config.get("python", settings["remote_python"]),
            "runs_root": config.get("runs_root", settings["remote_runs_root"]),
            "data_root": config.get("data_root", settings["remote_data_root"])}


def validate_schema(schema, parameters, *, is_resume=False):
    integration = schema.get("integration", {})
    workers_parameter = integration.get("runtime", {}).get("workers_parameter")
    return validate_parameters(schema["fields"], parameters,
                               controlled_keys=schema.get("controlled_keys", []),
                               workers_parameter=workers_parameter, is_resume=is_resume)


def resume_draft(store, project, ticket):
    if not ticket:
        return None
    draft = store.get("resume_drafts", ticket)
    if not draft or draft["ssh_alias"] != project["ssh_alias"]:
        raise HTTPException(422, "续跑来源无效，请从云端历史重新载入")
    return draft


def schema_environment(schema):
    from ai_exp_app.task_project import validate_environment
    try:
        environment = {**validate_environment(schema.get('integration', {}).get('environment'), task=False),
                       **validate_environment(schema.get('config', {}).get('environment'), task=False)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {**schema, 'environment': environment}


def schema_for(store, id, code=None, refresh=False):
    project = project_or_404(store, id)
    code = code or project.get("code", {"kind": "working_tree", "ref": None})
    cached = store.get("schemas", id)
    if not refresh and cached and cached.get("code") == code and cached.get("config", {}) == project.get("config", {}):
        return schema_environment(cached)
    result = remote(project["ssh_alias"], "read_schema", {**project_payload(store, project), "code": code})
    fields = result.get("fields", result.get("schema", []))
    if not isinstance(fields, list):
        raise HTTPException(502, "远端没有返回可用参数定义")
    result = schema_environment({**result, "fields": fields, "code": code, "config": project.get("config", {})})
    store.put("schemas", id, result)
    project["code"] = code
    store.put("projects", id, project)
    if not any(p["project_id"] == id for p in store.list("presets")) and not project.get("initialized"):
        defaults = validate_schema(result, {"training": {}, "runtime": {"gpu_count": 1}})["parameters"]
        preset_id = str(uuid.uuid4())
        store.put("presets", preset_id, {"id": preset_id, "project_id": id, "name": "源码默认值", "parameters": defaults})
        project["initialized"] = True
        store.put("projects", id, project)
    return result


def create_router(store):
    router = APIRouter(prefix="/api")

    @router.get("/projects")
    def projects():
        default = (store.get('preferences', 'workspace') or {}).get('default_project_id')
        return [{**p, 'is_default': p['id'] == default} for p in store.list("projects") if p.get("favorite", True)]

    @router.post("/projects", status_code=201)
    def create_project(body: dict):
        name = str(body.get("name", "")).strip()
        path = str(body.get("remote_path", body.get("path", "")))
        alias = str(body.get("ssh_alias", body.get("host", local_settings(store)["ssh_alias"])))
        if not isinstance(body.get("config", {}), dict):
            raise HTTPException(422, "项目配置必须为 JSON 对象")
        if not name or not path.startswith("/") or "\0" in path or not re.fullmatch(r"[A-Za-z0-9_.-]+", alias) or alias.startswith("-"):
            raise HTTPException(422, "填写项目名称、SSH 别名和远端绝对目录")
        existing = next((p for p in store.list("projects") if p["ssh_alias"] == alias and p["remote_path"] == path), None)
        id = existing["id"] if existing else str(uuid.uuid4())
        return store.put("projects", id, {**(existing or {}), "id": id, "name": name, "ssh_alias": alias, "remote_path": path, "favorite": True, "config": body.get("config", existing.get("config", {}) if existing else {})})

    @router.patch("/projects/{id}")
    def update_project(id: str, body: dict):
        item = project_or_404(store, id)
        for key in ("name", "config", "code"):
            if key in body:
                item[key] = body[key]
        if not isinstance(item.get("config", {}), dict):
            raise HTTPException(422, "项目配置必须为 JSON 对象")
        if not str(item["name"]).strip():
            raise HTTPException(422, "项目名不能为空")
        if body.get('is_default') is True:
            preferences = store.get('preferences', 'workspace') or {}
            store.put('preferences', 'workspace', {**preferences, 'default_project_id': id})
        return store.put("projects", id, item)

    @router.delete("/projects/{id}")
    def remove_project(id: str):
        item = project_or_404(store, id)
        item["favorite"] = False
        return store.put("projects", id, item)

    @router.post("/remote/browse")
    def browse(body: dict):
        return remote(body.get("ssh_alias", local_settings(store)["ssh_alias"]), "list_directory", {"path": body.get("path", local_settings(store)["remote_projects_root"])})

    @router.post("/projects/{id}/inspect")
    def inspect(id: str):
        p = project_or_404(store, id)
        return remote(p["ssh_alias"], "inspect_project", project_payload(store, p))

    @router.post("/projects/{id}/schema")
    def schema(id: str, body: dict = {}):
        return schema_for(store, id, body.get("code"), refresh=body.get('refresh', True))

    @router.get("/projects/{id}/presets")
    def presets(id: str):
        return [p for p in store.list("presets") if p["project_id"] == id]

    def save_preset(id, body, preset_id=None):
        name = str(body.get("name", "")).strip()
        if not name:
            raise HTTPException(422, "参数组名称不能为空")
        parameters = body.get("parameters", {})
        if "parameters" in parameters:
            parameters = parameters["parameters"]
        result = validate_schema(schema_for(store, id), parameters)
        if result["errors"]:
            raise HTTPException(422, result)
        with store.lock:
            same = next((p for p in store.list("presets") if p["project_id"] == id and p["name"] == name and p["id"] != preset_id), None)
            if same:
                raise HTTPException(409, "已有同名参数组，请改名或明确保存到该组")
            actual_id = preset_id or str(uuid.uuid4())
            p = store.put("presets", actual_id, {"id": actual_id, "project_id": id, "name": name, "parameters": result["parameters"]})
        return {**p, "warnings": result["warnings"]}

    @router.post("/projects/{id}/presets", status_code=201)
    def new_preset(id: str, body: dict):
        return save_preset(id, body)

    @router.post("/projects/{id}/presets/import", status_code=201)
    def import_preset(id: str, body: dict):
        doc = body.get("document", body.get("parameters", {}))
        if not isinstance(doc, dict):
            raise HTTPException(422, "JSON 内容必须为对象")
        return save_preset(id, {"name": body.get("name") or doc.get("name") or "导入参数组", "parameters": doc.get("parameters", doc)})

    def owned_preset(id, pid):
        preset = store.get("presets", pid)
        if not preset or preset["project_id"] != id:
            raise HTTPException(404, "参数组不存在")
        return preset

    @router.put("/projects/{id}/presets/{pid}")
    def update_preset(id: str, pid: str, body: dict):
        preset = owned_preset(id, pid)
        return save_preset(id, {**preset, **body}, pid)

    @router.patch("/projects/{id}/presets/{pid}")
    def rename_preset(id: str, pid: str, body: dict):
        name = str(body.get("name", "")).strip()
        if not name:
            raise HTTPException(422, "参数组名称不能为空")
        with store.lock:
            preset = owned_preset(id, pid)
            if any(p["project_id"] == id and p["name"] == name and p["id"] != pid
                   for p in store.list("presets")):
                raise HTTPException(409, "已有同名参数组")
            return store.put("presets", pid, {**preset, "name": name})

    @router.delete("/projects/{id}/presets/{pid}")
    def delete_preset(id: str, pid: str):
        owned_preset(id, pid)
        store.delete("presets", pid)
        return {"ok": True}

    @router.get("/projects/{id}/presets/{pid}/export")
    def export_preset(id: str, pid: str, format: str = "json"):
        p = owned_preset(id, pid)
        if format == "json":
            return {"version": 1, "name": p["name"], "parameters": p["parameters"]}
        fields = {f["key"]: f for f in schema_for(store, id)["fields"]}
        def escape(v):
            return str(v).replace("|", "\\|").replace("\n", "<br>")
        lines = [f"# {escape(p['name'])}", "", "| 类型 | 参数名称 | 默认值 |", "| --- | --- | --- |"]
        for key, value in p["parameters"]["training"].items():
            lines.append(f"| {escape(fields.get(key, {}).get('kind', ''))} | {escape(key)} | {escape(value)} |")
        lines.append(f"| integer | GPU 卡数 | {p['parameters']['runtime']['gpu_count']} |")
        return Response("\n".join(lines) + "\n", media_type="text/markdown")

    @router.post("/projects/{id}/parameters/validate")
    def validate(id: str, body: dict):
        project = project_or_404(store, id)
        draft = resume_draft(store, project, body.get("resume_ticket"))
        schema = schema_for(store, id, body.get("code"))
        return {**validate_schema(schema, body.get("parameters", body), is_resume=draft is not None),
                'schema': {'fields': schema['fields'], 'preview': schema.get('preview'),
                           'workers_parameter': schema.get('integration', {}).get('runtime', {}).get('workers_parameter')}}

    @router.get("/projects/{id}/editor-initial")
    def initial(id: str):
        schema = schema_for(store, id)
        last = store.get("last_runs", id)
        result = validate_schema(schema, last["parameters"] if last else {"training": {}, "runtime": {"gpu_count": 1}})
        return {**result["parameters"], "source": "last_run" if last else "defaults", "warnings": result["warnings"] if last else [], "errors": result["errors"]}

    @router.get("/projects/{id}/parameter-display")
    def get_display(id: str):
        return store.get("preferences", f"parameters:{id}") or {}

    @router.patch("/projects/{id}/parameter-display")
    @router.put("/projects/{id}/parameter-display")
    def set_display(id: str, body: dict):
        return store.put("preferences", f"parameters:{id}", body)

    return router
