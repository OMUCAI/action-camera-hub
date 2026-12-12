import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from .media_sources import CohnMedia, SimulatedMedia
from .sdk import camera_client
from .settings import CONTROLS


@dataclass(frozen=True)
class Snapshot:
    recording: bool
    busy: bool | None = None
    battery: int | None = None
    battery_present: bool | None = None
    sd_remaining_kb: int | None = None
    storage_status: int | None = None
    overheated: bool | None = None
    elapsed_seconds: int | None = None
    video_mode: bool | None = None
    preview_active: bool | None = None
    preview_available: bool | None = None


class Driver(Protocol):
    async def read_settings(self) -> dict[str, int]: ...
    async def write_setting(self, key: str, value: int) -> tuple[bool, list[int]]: ...
    def media_source(self) -> CohnMedia | SimulatedMedia: ...
    async def open(self) -> None: ...
    async def close(self) -> None: ...
    async def status(self) -> Snapshot: ...
    async def shutter(self, enabled: bool) -> None: ...


class PreviewDriver(Driver, Protocol):
    @property
    def preview_address(self) -> str: ...
    async def set_preview(self, enabled: bool, port: int | None = None) -> bool: ...


class Simulator:
    def media_source(self):
        return self.media

    def __init__(self):
        self.media = SimulatedMedia()
        self.started: float | None = None
        self.connected = False
        self.available = True
        self.overheated = False
        self.settings = dict(mode=1, resolution=1, fps=8, fov=0, shutter=0, ev=4, iso_min=8, iso_max=1)

    async def read_settings(self):
        await self.status()
        return self.settings.copy()

    async def write_setting(self, key, value):
        await self.status()
        if key == 'fps' and self.settings['resolution'] == 100 and value in (0, 1, 2, 13):
            return False, [10, 9, 8, 6, 5]
        self.settings[key] = value
        return True, []

    async def open(self):
        if not self.available:
            raise ConnectionError("Simulated device unavailable")
        self.connected = True

    async def close(self):
        self.connected = False

    async def status(self):
        if not self.connected or not self.available:
            raise ConnectionError("Simulated device unavailable")
        return Snapshot(recording=self.started is not None, busy=False,
                        battery=85, battery_present=True, sd_remaining_kb=200_000_000,
                        storage_status=0, overheated=self.overheated, video_mode=True,
                        elapsed_seconds=int(time.monotonic()-self.started) if self.started is not None else 0)

    async def shutter(self, enabled):
        await self.status()
        await asyncio.sleep(0.08)
        if enabled and self.started is None:
            self.started = time.monotonic()
        elif not enabled and self.started is not None:
            self.media.finish_recording(time.monotonic() - self.started)
            self.started = None


class CohnDriver:
    """Use one SDK instance and one private credential database per camera.

    COHN must be provisioned first; no AP-mode fallback or automatic capture.
    The SDK integration requires a hardware acceptance test.
    """
    def __init__(self, target: str, db: Path):
        self.target, self.db = target, db
        self.client = None
        self._address = ""
        self._media = None
        self._executor: ThreadPoolExecutor | None = None
        self._runner: asyncio.Runner | None = None
        self._closing: asyncio.Future | None = None

    def media_source(self):
        if not self._media:
            raise ConnectionError('Camera offline')
        return self._media

    async def _invoke(self, operation, *args):
        # The pinned SDK uses synchronous requests inside its async HTTP calls.
        # Keep each SDK session on its own loop and serialize its calls off the app loop.
        runner, executor = self._runner, self._executor
        if runner is None or executor is None:
            raise ConnectionError("COHN client is closed")
        return await asyncio.get_running_loop().run_in_executor(executor, lambda: runner.run(operation(*args)))

    async def open(self):
        await self._wait_until_closed()
        if self._executor is None:
            self._runner = asyncio.Runner()
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"gopro-{self.target}")
        self._address = await self._invoke(self._open)

    async def _open(self):
        if not self.db.is_file():
            raise RuntimeError("COHN credentials missing; run provisioning first")
        self.client = camera_client(self.target, self.db)
        await self.client.open(timeout=8, retries=1)
        if not self.client.is_http_connected:
            raise ConnectionError("COHN connection not established")
        credentials = self.client.cohn.credentials
        self._media = CohnMedia(self.client.ip_address, credentials.certificate_as_path, credentials.auth_token)
        return self.client.ip_address

    async def close(self):
        self._address = ""
        self._media = None
        runner, executor = self._runner, self._executor
        if runner is not None and executor is not None:
            def close_session():
                try:
                    runner.run(self._close())
                finally:
                    runner.close()
            self._closing = asyncio.get_running_loop().run_in_executor(executor, close_session)
            self._executor = self._runner = None
            executor.shutdown(wait=False)
        await self._wait_until_closed()

    async def _wait_until_closed(self):
        closing = self._closing
        if closing is not None:
            try:
                await asyncio.shield(closing)
            finally:
                if closing.done():
                    self._closing = None

    async def _close(self):
        client, self.client = self.client, None
        if client is not None:
            await client.close()

    async def status(self):
        return await self._invoke(self._status)

    async def read_settings(self):
        return await self._invoke(self._read_settings)

    async def _read_settings(self):
        # The SDK's typed state parser drops Protune fields. Read raw settings on
        # the same serialized worker with the provisioned COHN certificate.
        source = self.media_source()
        with source.session() as session, source.get(session, 'gopro/camera/state') as response:
            values = response.json()['settings']
        return {key: int(values[str(control.id)]) for key, control in CONTROLS.items()
                if str(control.id) in values}

    async def write_setting(self, key, value):
        return await self._invoke(self._write_setting, key, value)

    async def _write_setting(self, key, value):
        source = self.media_source()
        with source.session() as session, session.get(
            f'https://{source.address}/gopro/camera/setting',
            params={'setting': CONTROLS[key].id, 'option': value},
            timeout=(5, 10), allow_redirects=False,
        ) as response:
            data = response.json() if response.content else {}
            available = [item['id'] if isinstance(item, dict) else item
                         for item in data.get('available_options', [])]
            return response.status_code == 200 and not data.get('error'), available

    async def _status(self):
        from open_gopro.models.constants import StatusId
        resp = await self.client.http_command.get_camera_state()
        if not resp.ok:
            raise RuntimeError("Camera rejected state query")
        data = resp.data
        def val(name):
            v = data.get(getattr(StatusId, name))
            return getattr(v, "value", v)
        def flag(name):
            v = val(name)
            return bool(v) if v in (0, 1) else None
        recording = flag("ENCODING")
        if recording is None:
            raise RuntimeError("Camera did not report encoding state")
        flatmode = val("FLATMODE")
        return Snapshot(recording=recording, busy=flag("BUSY"),
                        battery=val("INTERNAL_BATTERY_PERCENTAGE") if flag("BATTERY_PRESENT") is not False else None,
                        battery_present=flag("BATTERY_PRESENT"), sd_remaining_kb=val("SD_CARD_REMAINING"),
                        storage_status=val("PRIMARY_STORAGE"), overheated=flag("OVERHEATING"),
                        elapsed_seconds=val("VIDEO_ENCODING_DURATION"),
                        video_mode=None if flatmode is None else flatmode == 12,
                        preview_active=flag("PREVIEW_STREAM"),
                        preview_available=flag("PREVIEW_STREAM_AVAILABLE"))

    async def shutter(self, enabled):
        await self._invoke(self._shutter, enabled)

    async def _shutter(self, enabled):
        from open_gopro.models.constants import Toggle
        resp = await self.client.http_command.set_shutter(shutter=Toggle.ENABLE if enabled else Toggle.DISABLE)
        if not resp.ok:
            raise RuntimeError("Camera rejected shutter command")

    @property
    def preview_address(self):
        return self._address

    async def set_preview(self, enabled, port=None):
        return await self._invoke(self._set_preview, enabled, port)

    async def _set_preview(self, enabled, port):
        from open_gopro.models.constants import Toggle
        result = await self.client.http_command.set_preview_stream(
            mode=Toggle.ENABLE if enabled else Toggle.DISABLE, port=port,
        )
        return result.ok
