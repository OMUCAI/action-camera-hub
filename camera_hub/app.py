import asyncio
import hmac
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from .config import load_config
from .experiments import Experiments
from .manager import Manager
from .media import MediaLibrary
from .operations import Operations, Preset
from .power import PowerController
from .preview import PreviewError
from .settings import CONTROLS, SettingsBatch, apply_settings, read_settings

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"
logger = logging.getLogger("uvicorn.error")


class Command(BaseModel):
    camera_ids: list[str] = Field(min_length=1, max_length=32)
    action: Literal["start", "stop"]


class PowerCommand(BaseModel):
    camera_ids: list[str] = Field(min_length=1, max_length=32)
    action: Literal['wake', 'sleep']


class DownloadBatch(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)


class PreviewCommand(BaseModel):
    enabled: bool


def create_app(manager=None, token=None):
    if manager is None:
        configured_path = os.environ.get("CAMERA_HUB_CONFIG")
        local_path = ROOT / "config/local.json"
        if configured_path is not None:
            config_path = Path(configured_path)
        elif local_path.exists() or local_path.is_symlink():
            config_path = local_path
        else:
            config_path = ROOT / "config/demo.json"
        state_dir = Path(os.environ.get("CAMERA_HUB_STATE", ROOT / "state"))
        manager = Manager(load_config(config_path), state_dir)
        logger.info("Camera configuration: %s (%s)", config_path, manager.mode)

    if token is None:
        token = os.environ.get("CAMERA_HUB_TOKEN")
        if token is None and manager.mode == "cohn":
            try:
                token = (manager.state_dir / "dashboard.token").read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                pass
    token = token or ""
    if manager.mode == "cohn" and len(token) < 24:
        raise RuntimeError(
            f"Set CAMERA_HUB_TOKEN or store a random secret in {manager.state_dir / 'dashboard.token'} "
            "(at least 24 characters)"
        )

    library = MediaLibrary(manager)
    experiments = Experiments(manager, library)
    operations = Operations(manager)
    power = PowerController(manager, library, operations)
    signing_key = secrets.token_bytes(32)

    @asynccontextmanager
    async def lifespan(app):
        await library.start()
        operations.open()
        manager.start()
        power.start()
        experiments.open()
        try:
            yield
        finally:
            await experiments.close()
            await power.close()
            await library.close()
            await manager.close()
            operations.close()

    def authorize(authorization: str | None = Header(default=None)):
        if token and not hmac.compare_digest((authorization or "").encode(), f"Bearer {token}".encode()):
            raise HTTPException(401, "Valid access token required")

    app = FastAPI(title="Action Camera Hub", version="0.6.4", lifespan=lifespan)

    app.include_router(experiments.router(), dependencies=[Depends(authorize)])

    @app.get("/", include_in_schema=False)
    async def home():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/cameras", dependencies=[Depends(authorize)])
    async def cameras():
        data = manager.view()
        for camera in data['cameras']:
            if camera['id'] in power.cameras:
                camera['power'] = power.view(camera['id'])
        return data

    @app.get('/api/settings', dependencies=[Depends(authorize)])
    async def settings():
        rows = await asyncio.gather(*(read_settings(c) for c in manager.cameras.values()))
        return {'controls': CONTROLS, 'cameras': rows, 'presets': operations.presets()}

    @app.post('/api/presets', dependencies=[Depends(authorize)], status_code=201)
    async def save_preset(preset: Preset):
        return operations.save(preset)

    @app.delete('/api/presets', dependencies=[Depends(authorize)])
    async def remove_preset(name: str):
        return operations.remove(name)

    @app.get('/api/power/history', dependencies=[Depends(authorize)])
    async def power_history():
        return operations.history()

    @app.patch('/api/settings', dependencies=[Depends(authorize)])
    async def update_settings(batch: SettingsBatch):
        ids = batch.camera_ids
        if len(ids) != len(set(ids)) or not set(ids) <= manager.cameras.keys():
            raise HTTPException(400, 'Select unique configured camera IDs')
        results = await asyncio.gather(*(apply_settings(manager.cameras[key], batch.values) for key in ids))
        return {'ok': all(item['ok'] for item in results), 'results': results}

    @app.post('/api/power', dependencies=[Depends(authorize)])
    async def set_power(command: PowerCommand):
        try:
            return await power.command(command.camera_ids, command.action)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/recording", dependencies=[Depends(authorize)])
    async def recording(command: Command):
        try:
            return await manager.command(command.camera_ids, command.action == "start")
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    def preview_for(camera_id: str):
        camera = manager.cameras.get(camera_id)
        if camera is None or camera.preview is None:
            raise HTTPException(404, "No preview configured for this camera")
        return camera.preview

    @app.put("/api/cameras/{camera_id}/preview", dependencies=[Depends(authorize)])
    async def set_preview(camera_id: str, command: PreviewCommand):
        try:
            return await preview_for(camera_id).set_enabled(command.enabled)
        except PreviewError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/cameras/{camera_id}/preview/{session}/{filename}", dependencies=[Depends(authorize)])
    async def preview_media(camera_id: str, session: str, filename: str):
        result = await preview_for(camera_id).read(session, filename)
        if result is None:
            raise HTTPException(404, "Preview media unavailable")
        data, media_type = result
        return Response(data, media_type=media_type, headers={"Cache-Control": "private, no-store"})

    @app.get("/api/cameras/{camera_id}/media", dependencies=[Depends(authorize)])
    async def card(camera_id: str):
        if camera_id not in manager.cameras:
            raise HTTPException(404, "Unknown camera")
        if not manager.cameras[camera_id].connected:
            raise HTTPException(409, "Camera offline")
        try:
            return await library.scan(camera_id)
        except Exception as exc:
            raise HTTPException(502, "Cannot read SD card. Check the camera and refresh.") from exc

    @app.get("/api/media", dependencies=[Depends(authorize)])
    async def media():
        return library.view()

    @app.post("/api/downloads", dependencies=[Depends(authorize)], status_code=202)
    async def download(batch: DownloadBatch):
        try:
            library.enqueue(batch.ids)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return library.view()

    @app.delete("/api/downloads/{key}", dependencies=[Depends(authorize)])
    async def cancel(key: str):
        job = library.jobs.get(key)
        if not job:
            raise HTTPException(404, "Unknown transfer")
        job.cancel.set()
        if job.state == 'queued':
            job.state = 'cancelled'
        return job.view()

    def signature(key, expires):
        return hmac.digest(signing_key, f"{key}/{expires}".encode(), "sha256").hex()

    @app.post("/api/media/{key}/play", dependencies=[Depends(authorize)])
    async def play(key: str, response: Response):
        if not library.local_file(key):
            raise HTTPException(404, "Local file unavailable")
        path = f"/api/media/{key}/file"
        expires = int(time.time()) + 14400
        response.set_cookie("play", f"{expires}.{signature(key, expires)}", path=path,
                            max_age=14400, httponly=True, samesite="strict")
        return {"url": path}

    @app.get("/api/media/{key}/file")
    async def local_file(key: str, request: Request):
        expires, _, proof = request.cookies.get("play", "").partition(".")
        if not (expires.isdecimal() and len(expires) <= 12 and int(expires) > time.time()
                and hmac.compare_digest(proof.encode(), signature(key, expires).encode())):
            authorize(request.headers.get("authorization"))
        path = library.local_file(key)
        if not path:
            raise HTTPException(404, "Local file unavailable")
        mime = {'.mp4': 'video/mp4', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg'}
        return FileResponse(path, media_type=mime.get(path.suffix.lower(), 'application/octet-stream'),
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
