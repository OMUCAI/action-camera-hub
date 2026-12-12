import asyncio
import logging
import re
import shutil
import socket
import tempfile
from dataclasses import replace
from ipaddress import IPv4Address
from pathlib import Path
from typing import TYPE_CHECKING, cast
from uuid import uuid4
from .drivers import PreviewDriver

if TYPE_CHECKING:
    from .manager import Camera

log = logging.getLogger(__name__)
PLAYLIST = "index.m3u8"
MEDIA_TYPES = {".m3u8": "application/vnd.apple.mpegurl", ".mp4": "video/mp4", ".m4s": "video/iso.segment"}
MEDIA_NAME = re.compile(r"(?:index\.m3u8|init\.mp4|segment-\d+\.m4s)")


class PreviewError(Exception):
    pass


async def forward_video(receiver, writer, source_ip):
    loop = asyncio.get_running_loop()
    while True:
        packet, (address, _) = await loop.sock_recvfrom(receiver, 65535)
        if address == source_ip:
            writer.write(packet)
            await writer.drain()


async def start_muxer(ffmpeg, directory):
    return await asyncio.create_subprocess_exec(
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-fflags", "+discardcorrupt+genpts", "-analyzeduration", "1000000", "-probesize", "131072",
        "-f", "mpegts", "-i", "pipe:0", "-map", "0:v:0", "-c:v", "copy", "-an",
        "-f", "hls", "-hls_segment_type", "fmp4", "-hls_time", "1", "-hls_list_size", "6",
        "-hls_delete_threshold", "4", "-hls_flags", "delete_segments+temp_file+omit_endlist",
        "-hls_segment_filename", "segment-%06d.m4s", PLAYLIST,
        cwd=directory, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )


class Preview:
    def __init__(self, camera: "Camera", port: int):
        self.camera = camera
        self.driver = cast(PreviewDriver, camera.driver)
        self.port = port
        self.lock = asyncio.Lock()
        self.task: asyncio.Task | None = None
        self.stop_requested = asyncio.Event()
        self.needs_stop = False
        self.state = "idle"
        self.error: str | None = None
        self.session: str | None = None
        self.directory: Path | None = None

    def view(self):
        return {
            "state": self.state,
            "error": self.error,
            "session": self.session if self.state == "live" else None,
            "needs_stop": self.needs_stop,
        }

    async def set_enabled(self, enabled: bool):
        async with self.lock:
            return await self._set_enabled(enabled)

    async def _set_enabled(self, enabled: bool):
        if enabled:
            if self.camera.power_action:
                raise PreviewError('Power operation in progress')
            if self.task and not self.task.done():
                return self.view()
            if self.needs_stop:
                raise PreviewError("Stop the previous camera preview before starting another.")
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                raise PreviewError("Install FFmpeg on the Camera Hub host to enable preview.")
            self.stop_requested.clear()
            self.session = uuid4().hex
            self.state, self.error = "starting", None
            self.task = asyncio.create_task(self.run(ffmpeg))
        else:
            if self.task and not self.task.done():
                self.state = "stopping"
                self.stop_requested.set()
                await asyncio.shield(self.task)
            elif self.needs_stop:
                self.state = "stopping"
                if await self.stop_camera():
                    self.state, self.error = "idle", None
                else:
                    self.state = "error"
            else:
                self.state, self.error = "idle", None
        return self.view()

    async def stop_camera(self):
        try:
            async with self.camera.lock:
                if not self.camera.connected:
                    await self.camera._refresh()
                if not await asyncio.wait_for(self.driver.set_preview(False), 8):
                    state = await asyncio.wait_for(self.driver.status(), 5)
                    if state.preview_active is not False:
                        raise PreviewError("Camera rejected preview stop.")
                if self.camera.snapshot is not None:
                    self.camera.snapshot = replace(self.camera.snapshot, preview_active=False)
        except Exception:
            log.warning("Preview stop could not be confirmed for %s", self.camera.config.id)
            return False
        self.needs_stop = False
        return True

    async def run(self, ffmpeg):
        process = None
        forwarder = None
        error = None
        receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            with tempfile.TemporaryDirectory(prefix="camera-hub-preview-") as directory:
                self.directory = Path(directory)
                try:
                    receiver.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
                    try:
                        receiver.bind(("0.0.0.0", self.port))
                    except OSError as exc:
                        raise PreviewError(f"Could not bind preview UDP port {self.port}.") from exc
                    receiver.setblocking(False)
                    process = await start_muxer(ffmpeg, directory)
                    async with self.camera.lock:
                        if self.stop_requested.is_set():
                            return
                        # Status polling already provides the camera's preview capabilities.
                        # Avoid a second status request when an online camera has a snapshot.
                        state = self.camera.snapshot if self.camera.connected else None
                        if state is None:
                            state = await self.camera._refresh()
                        if state.preview_active is True:
                            raise PreviewError("A preview is already running on this camera.")
                        if state.preview_active is None or state.preview_available is not True:
                            raise PreviewError("Preview is unavailable in the current camera mode.")
                        source_ip = str(IPv4Address(self.driver.preview_address))
                        forwarder = asyncio.create_task(forward_video(receiver, process.stdin, source_ip))
                        if self.stop_requested.is_set():
                            return
                        self.needs_stop = True
                        if not await asyncio.wait_for(self.driver.set_preview(True, self.port), 15):
                            self.needs_stop = False
                            raise PreviewError("Camera rejected preview start.")
                        self.camera.snapshot = replace(state, preview_active=True)
                    await self.monitor(process, forwarder)
                finally:
                    self.directory = None
                    receiver.close()
                    if forwarder:
                        forwarder.cancel()
                        await asyncio.gather(forwarder, return_exceptions=True)
                    if process and process.returncode is None:
                        try:
                            process.kill()
                        except ProcessLookupError:
                            pass
                        await process.wait()
        except PreviewError as exc:
            error = str(exc)
        except (ConnectionError, TimeoutError):
            log.warning("Camera did not respond to preview start for %s", self.camera.config.id)
            error = "Camera did not respond to the preview request."
        except Exception:
            log.exception("Preview failed for %s", self.camera.config.id)
            error = "Camera or video receiver did not respond."
        finally:
            receiver.close()
            if self.needs_stop and not await self.stop_camera():
                error = f"{error + ' ' if error else ''}Camera preview stop was not confirmed. Retry Stop."
            self.session = None
            self.state, self.error = ("error" if error else "idle"), error

    async def monitor(self, process, forwarder):
        loop = asyncio.get_running_loop()
        playlist = self.directory / PLAYLIST
        last_update = loop.time()
        last_revision = None
        while not self.stop_requested.is_set():
            if process.returncode is not None or forwarder.done():
                raise PreviewError("FFmpeg exited while receiving camera video.")
            try:
                revision = playlist.stat().st_mtime_ns
            except FileNotFoundError:
                revision = None
            if revision is not None and revision != last_revision:
                self.state = "live"
                last_revision, last_update = revision, loop.time()
            if loop.time() - last_update > (12 if last_revision is None else 8):
                raise PreviewError("No playable video arrived. Check the camera and UDP connection.")
            try:
                await asyncio.wait_for(self.stop_requested.wait(), 0.25)
            except TimeoutError:
                pass

    async def read(self, session: str, filename: str):
        if self.state != "live" or session != self.session or not MEDIA_NAME.fullmatch(filename):
            return None
        directory = self.directory
        if directory is None:
            return None
        path = directory / filename
        try:
            content = await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            return None
        return content, MEDIA_TYPES[path.suffix]
