import asyncio
import logging
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from .config import Config, CameraConfig
from .drivers import CohnDriver, Driver, Simulator, Snapshot
from .preview import Preview

log = logging.getLogger(__name__)


def now():
    return datetime.now(timezone.utc).isoformat()


class Camera:
    def __init__(self, config: CameraConfig, driver: Driver, poll_seconds: float, *, preview_enabled=False):
        self.config, self.driver, self.poll_seconds = config, driver, poll_seconds
        self.lock = asyncio.Lock()
        self.connected = False
        self.session_id = None
        self.power_action = None
        self.sleep_seen = None
        self.poll_now = asyncio.Event()
        self.snapshot: Snapshot | None = None
        self.last_seen: str | None = None
        self.error: str | None = None
        self.task: asyncio.Task | None = None
        self.preview = Preview(self, config.preview_port) if preview_enabled and config.preview_port else None

    def view(self):
        return {"id": self.config.id, "session_id": self.session_id, "name": self.config.name,
                "online": self.connected, "last_seen": self.last_seen, "error": self.error,
                "status": asdict(self.snapshot) if self.connected and self.snapshot else None,
                "preview": self.preview.view() if self.preview else None}

    async def _close(self):
        self.connected = False
        try:
            await asyncio.wait_for(self.driver.close(), 8)
        except Exception:
            log.warning("Close failed for %s", self.config.id)

    async def _refresh(self):
        if not self.connected:
            await asyncio.wait_for(self.driver.open(), 30)
        self.snapshot = await asyncio.wait_for(self.driver.status(), 10)
        self.connected = True
        self.last_seen = now()
        self.error = None
        return self.snapshot

    async def poll(self):
        delay = self.poll_seconds
        while True:
            async with self.lock:
                try:
                    if self.sleep_seen and time.monotonic() - self.sleep_seen < 25 and not self.connected:
                        self.error = None
                    else:
                        await self._refresh()
                    delay = self.poll_seconds
                except Exception as e:
                    self.error = f"{type(e).__name__}: connection or status failed"
                    await self._close()
                    delay = min(30, delay * 2)
            try:
                await asyncio.wait_for(self.poll_now.wait(), delay)
            except TimeoutError:
                pass
            self.poll_now.clear()

    async def command(self, enabled: bool, session_id=None):
        async with self.lock:
            if self.session_id != session_id:
                return self.result(False, 'Use Experiments to control this session')
            if self.power_action and enabled:
                return self.result(False, 'Power operation in progress')
            sent = False
            try:
                state = await self._refresh()
                if state.recording and enabled and session_id:
                    return self.result(False, 'Camera already recording outside this session')
                if state.recording == enabled:
                    return self.result(True, "already in requested state")
                if enabled:
                    if state.video_mode is not True:
                        return self.result(False, "Select normal Video mode on the camera first")
                    if state.busy is not False or state.overheated is not False or state.storage_status != 0:
                        return self.result(False, "Camera not ready: busy, thermal or SD status")
                sent = True
                await asyncio.wait_for(self.driver.shutter(enabled), 10)
                for _ in range(5):
                    await asyncio.sleep(max(1, self.poll_seconds))
                    state = await self._refresh()
                    if state.recording == enabled:
                        return self.result(True, "confirmed by camera")
                self.error = "Shutter accepted but target state not confirmed"
                return self.result(False, self.error, uncertain=True)
            except Exception as e:
                self.error = f"{type(e).__name__}: command or communication failed"
                await self._close()
                return self.result(False, self.error, uncertain=sent)

    def result(self, ok: bool, message: str, uncertain: bool = False):
        return {"id": self.config.id, "ok": ok, "uncertain": uncertain,
                "message": message, "at": now(), "camera": self.view()}

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.preview:
            await self.preview.set_enabled(False)
        async with self.lock:
            await self._close()


class Manager:
    def __init__(self, config: Config, state_dir: Path, factory: Callable | None = None):
        self.state_dir = state_dir
        self.mode = config.mode
        self.cameras = {}
        self.batch_lock = asyncio.Lock()
        for c in config.cameras:
            driver = factory(c) if factory else (Simulator() if config.mode == "simulation" else
                      CohnDriver(c.target, state_dir / c.id / "cohn.json"))
            self.cameras[c.id] = Camera(c, driver, config.poll_seconds, preview_enabled=config.mode == "cohn")

    def start(self):
        for c in self.cameras.values():
            c.task = asyncio.create_task(c.poll())

    async def close(self):
        await asyncio.gather(*(c.stop() for c in self.cameras.values()))

    def view(self):
        return {"mode": self.mode, "cameras": [c.view() for c in self.cameras.values()]}

    async def command(self, ids: list[str], enabled: bool):
        if not ids or len(ids) != len(set(ids)) or not set(ids) <= self.cameras.keys():
            raise ValueError("Select unique configured camera IDs")
        # Serialize competing operator commands; fan out within one request.
        async with self.batch_lock:
            results = await asyncio.gather(*(self.cameras[i].command(enabled) for i in ids))
        return {"ok": all(r["ok"] for r in results), "results": results}
