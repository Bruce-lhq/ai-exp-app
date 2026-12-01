import asyncio
import contextlib
import os
import secrets
import uuid
import time
from pathlib import Path
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from ai_exp_app import __version__
from ai_exp_app.config import Config
from ai_exp_app.db import Store
from ai_exp_app.security import LocalSessionMiddleware
from ai_exp_app.projects.api import create_router as project_router
from ai_exp_app.runs.service import RunService
from ai_exp_app.history.api import create_router as history_router
from ai_exp_app.history.worker import sync_once
from ai_exp_app.workspace_api import WorkspaceSync


def create_app(data_dir: Path | None = None) -> FastAPI:
    config = Config.load(data_dir)
    store = Store(config.data_dir / "app.sqlite3")
    store.config = config
    from .analysis.matrix_trials import TrialQueue, router as matrix_trials_router
    from .auto_heal import AutoHealManager
    matrix_trials = TrialQueue(store, config)
    auto_heal = AutoHealManager(store, config)
    runs = RunService(store)
    workspace_sync = WorkspaceSync(store, config)
    token_file = config.data_dir / "desktop-token"
    if not token_file.exists():
        fd = os.open(token_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(secrets.token_urlsafe(32))
    native_token = token_file.read_text().strip()

    async def worker():
        while True:
            await asyncio.to_thread(runs.refresh)
            await asyncio.sleep(3)

    async def history_worker():
        while True:
            await asyncio.sleep(15)
            try:
                await asyncio.to_thread(sync_once, store, config.cache_root)
            except Exception as exc:
                store.put("system", "sync_error", {"error": str(exc)})

    async def fleet_warm_worker():
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        from .machines import warm_secondary_services
        await asyncio.sleep(2)
        while True:
            try:
                await asyncio.to_thread(warm_secondary_services, config)
            except Exception:
                pass
            await asyncio.sleep(30)

    @asynccontextmanager
    async def lifespan(app):
        matrix_trials.recover()
        task = asyncio.create_task(worker())
        history_task = asyncio.create_task(history_worker())
        from .analysis.matrix_legacy import worker as matrix_result_worker
        matrix_result_task = asyncio.create_task(matrix_result_worker(store, config))
        workspace_task = asyncio.create_task(workspace_sync.worker())
        heal_task = asyncio.create_task(auto_heal.worker())
        warm_task = asyncio.create_task(fleet_warm_worker())
        yield
        task.cancel()
        history_task.cancel()
        matrix_result_task.cancel()
        workspace_task.cancel()
        heal_task.cancel()
        warm_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        with contextlib.suppress(asyncio.CancelledError):
            await history_task
        with contextlib.suppress(asyncio.CancelledError):
            await matrix_result_task
        with contextlib.suppress(asyncio.CancelledError):
            await workspace_task
        with contextlib.suppress(asyncio.CancelledError):
            await heal_task
        with contextlib.suppress(asyncio.CancelledError):
            await warm_task

    app = FastAPI(title="AI 实验工作台", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.store, app.state.config, app.state.runs = store, config, runs
    app.state.workspace_sync = workspace_sync
    app.state.instance_id = str(uuid.uuid4())
    app.state.desktop_seen = 0.0
    picker_requests = {}
    app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
    app.add_middleware(LocalSessionMiddleware, token=secrets.token_urlsafe(32), native_token=native_token)
    from .machines import router as machine_router
    from .colab import router as colab_router
    from .analysis.matrix import router as matrix_router
    from .layers_api import create_router as layers_router
    app.include_router(machine_router(config))
    app.include_router(colab_router(config))
    app.include_router(auto_heal.router())
    app.include_router(matrix_router(store, config))
    app.include_router(matrix_trials_router(matrix_trials))
    app.include_router(layers_router(store, config))
    app.include_router(project_router(store))
    app.include_router(runs.create_router())
    app.include_router(history_router(store, config.cache_root))
    app.include_router(workspace_sync.router())

    @app.get("/api/settings/local")
    def local_settings():
        return {"local_settings": config.local_settings, "configured": config.configured}

    @app.put("/api/settings/local")
    def save_local_settings(body: dict):
        try:
            config.save_local_settings(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return local_settings()

    @app.get("/api/health")
    def health():
        return {"app": "ai-exp-app", "version": __version__, "instance_id": app.state.instance_id}

    @app.post("/api/local/browse")
    def local_browse(body: dict):
        path = Path(body.get("path") or Path.home()).expanduser().resolve()
        if not path.is_dir():
            raise HTTPException(404, "目录不存在")
        try:
            entries = [{"name": child.name, "path": str(child), "is_dir": True} for child in sorted(path.iterdir()) if child.is_dir() and not child.name.startswith(".")]
        except PermissionError as exc:
            raise HTTPException(403, "无权访问此目录") from exc
        return {"path": str(path), "parent": str(path.parent), "entries": entries}

    @app.get("/api/notifications")
    def notifications():
        return [item for item in store.list("notifications") if not item.get("dismissed")]

    @app.post("/api/notifications/{id}/read")
    def read_notification(id: str, body: dict = {}):
        notice = store.get("notifications", id)
        if not notice:
            raise HTTPException(404, "提醒不存在")
        notice["read"] = True
        return store.put("notifications", id, notice)

    @app.post("/api/notifications/{id}/delete")
    def delete_notification(id: str, body: dict = {}):
        notice = store.get("notifications", id)
        if notice:
            notice["dismissed"] = True
            notice["read"] = True
            notice["delivered"] = True
            store.put("notifications", id, notice)
        return {"deleted": True, "id": id}

    @app.post("/api/notifications/clear")
    def clear_notifications(body: dict = {}):
        removed = 0
        for item in store.list("notifications"):
            nid = item.get("id")
            if nid and not item.get("dismissed"):
                item["dismissed"] = True
                item["read"] = True
                item["delivered"] = True
                store.put("notifications", nid, item)
                removed += 1
        return {"cleared": removed}

    def native_only(request):
        if not secrets.compare_digest(request.headers.get("X-Desktop-Token", ""), native_token):
            raise HTTPException(403, "仅供本机应用使用")

    @app.get("/api/native-picker/availability")
    def picker_available():
        return {"available": time.time() - app.state.desktop_seen < 25}

    @app.post("/api/native-picker")
    def picker_create(body: dict):
        if not picker_available()["available"]:
            raise HTTPException(409, "请先打开实验工作台桌面应用")
        with store.lock:
            now = time.time()
            for old in picker_requests.values():
                if now - old["created_at"] > 120 and old["status"] in {"pending", "presenting"}:
                    old["status"] = "cancelled"
            if any(item["status"] in {"pending", "presenting"} for item in picker_requests.values()):
                raise HTTPException(409, "已有目录选择窗口，请先完成或取消")
            id = str(uuid.uuid4())
            picker_requests[id] = {"id": id, "status": "pending", "created_at": now}
            return picker_requests[id].copy()

    @app.get("/api/native-picker/{id}")
    def picker_status(id: str):
        with store.lock:
            item = picker_requests.get(id)
            if not item:
                raise HTTPException(404, "目录选择请求不存在")
            if time.time() - item["created_at"] > 120:
                item["status"] = "cancelled"
            return {**item, "status": "pending" if item["status"] == "presenting" else item["status"]}

    @app.get("/api/desktop/picker")
    def desktop_picker(request: Request):
        native_only(request)
        with store.lock:
            for item in picker_requests.values():
                if item["status"] == "pending" and time.time() - item["created_at"] < 120:
                    item["status"] = "presenting"
                    return item.copy()
        return None

    @app.post("/api/desktop/picker/{id}")
    def picker_complete(id: str, body: dict, request: Request):
        native_only(request)
        with store.lock:
            item = picker_requests.get(id)
            if not item or item["status"] != "presenting":
                raise HTTPException(409, "目录选择请求已结束")
            path = body.get("path")
            if path and not Path(path).is_dir():
                raise HTTPException(422, "请选择存在的目录")
            item.update(status="selected" if path else "cancelled", path=path)
        return {"ok": True}

    @app.get("/api/desktop/notifications")
    def native_notifications(request: Request):
        native_only(request)
        app.state.desktop_seen = time.time()
        return [item for item in store.list("notifications") if not item.get("delivered") and not item.get("dismissed")]

    @app.post("/api/desktop/notifications/{id}/delivered")
    def delivered(id: str, request: Request):
        native_only(request)
        notice = store.get("notifications", id)
        if notice:
            notice["delivered"] = True
            store.put("notifications", id, notice)
        return {"ok": True}

    @app.post("/api/desktop/shutdown")
    def shutdown(request: Request):
        native_only(request)
        callback = getattr(app.state, "shutdown", None)
        if callback:
            callback()
        return {"ok": callback is not None}

    if (config.web_root / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=config.web_root / "assets"), name="assets")

    @app.get("/{path:path}")
    def index(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "接口不存在")
        file = (config.web_root / path).resolve()
        if file.is_relative_to(config.web_root.resolve()) and file.is_file():
            return FileResponse(file)
        index_file = config.web_root / "index.html"
        if index_file.exists():
            return FileResponse(index_file)
        return HTMLResponse('<!doctype html><html lang="zh"><meta charset="utf-8"><title>AI 实验工作台</title><body><h1>AI 实验工作台</h1><p>本地服务已就绪，网页正在构建。</p></body></html>')

    return app
