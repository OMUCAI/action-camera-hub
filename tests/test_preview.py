import asyncio
import shutil
import socket
import subprocess
import time
from dataclasses import replace
from threading import Event

import pytest
from fastapi.testclient import TestClient

from camera_hub.app import create_app
from camera_hub.config import Config
from camera_hub.drivers import CohnDriver, Simulator
from camera_hub.manager import Manager
from camera_hub.sdk import camera_client


class LocalPreviewCamera(Simulator):
    preview_address = "127.0.0.1"

    def __init__(self, video, available=True):
        super().__init__()
        self.video = video
        self.preview_available = available
        self.sender = None
        self.starts = 0

    async def status(self):
        return replace(await super().status(), preview_active=self.sender is not None,
                       preview_available=self.preview_available)

    async def send(self, port):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            while True:
                for offset in range(0, len(self.video), 1316):
                    sock.sendto(self.video[offset:offset + 1316], (self.preview_address, port))
                    await asyncio.sleep(0.02)

    async def set_preview(self, enabled, port=None):
        if enabled:
            self.starts += 1
            self.sender = asyncio.create_task(self.send(port))
        elif self.sender:
            self.sender.cancel()
            await asyncio.gather(self.sender, return_exceptions=True)
            self.sender = None
        return True


def udp_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_blocked_camera_sdk_does_not_hold_up_other_camera(tmp_path):
    entered = Event()
    release = Event()

    class LocalCohn(CohnDriver):
        async def _open(self):
            return "127.0.0.1"

        async def _status(self):
            if self.target == "1234":
                entered.set()
                if not release.wait(2):
                    raise TimeoutError("Simulated camera transport stalled")
            return self.target

    async def check():
        slow = LocalCohn("1234", tmp_path / "slow.json")
        fast = LocalCohn("5678", tmp_path / "fast.json")
        await asyncio.gather(slow.open(), fast.open())
        pending = asyncio.create_task(slow.status())
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            assert await fast.status() == "5678"
            assert not pending.done()
        finally:
            release.set()
            await asyncio.gather(pending, slow.close(), fast.close(), return_exceptions=True)

    asyncio.run(check())


def test_each_cohn_request_has_its_own_authentication(tmp_path, monkeypatch):
    sdk = pytest.importorskip("open_gopro")
    from open_gopro.domain.communicator_interface import HttpMessage

    def attach_credentials(camera, message):
        message._headers["Authorization"] = camera.identifier
        message._certificate = tmp_path / camera.identifier
        return message

    monkeypatch.setattr(sdk.WirelessGoPro, "_handle_cohn", attach_credentials)
    first = camera_client("1234", tmp_path / "first.json")
    second = camera_client("5678", tmp_path / "second.json")
    template = HttpMessage("gopro/camera/state", identifier=None, headers={"Accept": "application/json"})
    first_message = first._handle_cohn(template)
    second_message = second._handle_cohn(template)
    assert template._headers == {"Accept": "application/json"}
    assert template._certificate is None
    assert first_message._headers["Authorization"] == "1234"
    assert first_message._certificate == tmp_path / "1234"
    assert second_message._headers["Authorization"] == "5678"
    assert second_message._certificate == tmp_path / "5678"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg is required for the preview bridge")
def test_preview_media_auth_stop_and_independent_failure(tmp_path):
    sample = subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=12",
        "-t", "4", "-c:v", "libx264", "-g", "12", "-sc_threshold", "0", "-f", "mpegts", "pipe:1",
    ], capture_output=True, check=True).stdout
    test_cam = LocalPreviewCamera(sample)
    unavailable = LocalPreviewCamera(sample, available=False)
    first_port = udp_port()
    second_port = udp_port()
    while second_port == first_port:
        second_port = udp_port()
    config = Config.model_validate({
        "mode": "cohn",
        "cameras": [
            {"id": "a", "name": "A", "target": "1234", "preview_port": first_port},
            {"id": "b", "name": "B", "target": "5678", "preview_port": second_port},
        ],
    })
    manager = Manager(config, tmp_path, factory=lambda camera: test_cam if camera.id == "a" else unavailable)
    token = "test-token-for-preview-apis"
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(manager, token)) as client:
        path = "/api/cameras/a/preview"
        assert client.put(path, json={"enabled": True}).status_code == 401
        assert client.put("/api/cameras/missing/preview", json={"enabled": True}, headers=headers).status_code == 404
        for url in (path, path, "/api/cameras/b/preview"):
            assert client.put(url, json={"enabled": True}, headers=headers).status_code == 200
        deadline = time.monotonic() + 12
        while True:
            previews = [camera["preview"] for camera in client.get("/api/cameras", headers=headers).json()["cameras"]]
            if [preview["state"] for preview in previews] == ["live", "error"]:
                break
            assert time.monotonic() < deadline, previews
            time.sleep(0.1)
        assert test_cam.starts == 1
        assert unavailable.starts == 0
        session = path + "/" + previews[0]["session"]
        playlist_path = session + "/index.m3u8"
        assert client.get(playlist_path).status_code == 401
        playlist = client.get(playlist_path, headers=headers)
        assert playlist.status_code == 200 and playlist.text.startswith("#EXTM3U")
        assert playlist.headers["cache-control"] == "private, no-store"
        segment = next(line for line in playlist.text.splitlines() if line.startswith("segment-"))
        assert client.get(session + "/init.mp4", headers=headers).status_code == 200
        assert client.get(session + "/" + segment, headers=headers).status_code == 200
        assert client.get(session + "/other.mp4", headers=headers).status_code == 404
        row = client.get('/api/settings', headers=headers).json()['cameras'][0]
        assert row['preview'] and not row['blocked']
        update = client.patch('/api/settings', headers=headers, json={'camera_ids': ['a'], 'values': {'fps': 5}})
        assert update.json()['ok'] and test_cam.settings['fps'] == 5
        deadline = time.monotonic() + 12
        while client.get('/api/cameras', headers=headers).json()['cameras'][0]['preview']['state'] != 'live':
            assert time.monotonic() < deadline
            time.sleep(.1)
        assert test_cam.starts == 2
        assert client.put(path, json={"enabled": False}, headers=headers).json()["state"] == "idle"
        assert client.get(playlist_path, headers=headers).status_code == 404
        assert test_cam.sender is None
        assert test_cam.started is None
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", first_port))
