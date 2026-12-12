"""Single-worker media imports and a restart-safe local library."""
import asyncio
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .media_sources import Clip


@dataclass
class ImportJob:
    clip: Clip
    state: str = 'queued'
    received: int = 0
    size: int | None = None
    error: str = ''
    cancel: threading.Event = field(default_factory=threading.Event)

    def view(self):
        return dict(id=self.clip.id, camera=self.clip.camera, name=self.clip.name,
                    state=self.state, received=self.received, size=self.size, error=self.error)


class MediaLibrary:
    def __init__(self, manager):
        self.cameras = manager.cameras
        self.root = manager.state_dir.resolve() / ('media' if manager.mode == 'cohn' else 'demo-media')
        self.catalog = {}
        self.local = {}
        self.jobs = {}
        self.queue = asyncio.Queue()
        self.scan_locks = {key: asyncio.Lock() for key in self.cameras}

    async def start(self):
        self.local = await asyncio.to_thread(self.load)
        self.worker = asyncio.create_task(self.run())

    async def close(self):
        for job in self.jobs.values():
            job.cancel.set()
        self.queue.put_nowait(None)
        await self.worker

    def load(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        entries = {}
        for manifest in self.root.glob('*/*/manifest.json'):
            try:
                item = json.loads(manifest.read_text())
                clip = Clip(**item['clip'])
                path = self.path(clip)
                if (re.fullmatch('[0-9a-f]{64}', item['sha256'])
                        and manifest.parent == path.parent and not manifest.is_symlink()
                        and self.valid_file(path, item['size'])):
                    entries[clip.id] = item
            except (OSError, TypeError, ValueError, KeyError):
                continue
        return entries

    def path(self, clip):
        return self.root / clip.camera / clip.id / clip.name

    def valid_file(self, path, size):
        return (path.resolve() == path.absolute() and path.is_file()
                and path.stat().st_size == size and size > 0)

    def local_file(self, key):
        item = self.local.get(key)
        if item:
            path = self.path(Clip(**item['clip']))
            if self.valid_file(path, item['size']):
                return path
            self.local.pop(key, None)
        return None

    def view(self):
        files = [dict(id=key, **item['clip'], size=item['size'], sha256=item['sha256'])
                 for key, item in self.local.items()]
        return {'files': files, 'jobs': [job.view() for job in self.jobs.values()],
                'free': shutil.disk_usage(self.root).free}

    def source(self, camera_id):
        camera = self.cameras[camera_id]
        if not camera.connected:
            raise ConnectionError('Camera offline')
        return camera.driver.media_source()

    async def scan(self, camera_id):
        async with self.scan_locks[camera_id]:
            source = self.source(camera_id)
            clips = await asyncio.to_thread(source.list, camera_id)
            self.catalog = {key: clip for key, clip in self.catalog.items() if clip.camera != camera_id}
            self.catalog.update({clip.id: clip for clip in clips})
            return [dict(id=clip.id, **asdict(clip)) for clip in clips]

    def enqueue(self, ids):
        if not set(ids) <= self.catalog.keys():
            raise ValueError('SD list changed. Refresh the cards and select files again.')
        if any(self.cameras[self.catalog[key].camera].power_action for key in ids):
            raise ValueError('Power operation in progress')
        for key in dict.fromkeys(ids):
            job = self.jobs.get(key)
            if self.local_file(key) or (job and job.state in ('queued', 'downloading')):
                continue
            job = ImportJob(self.catalog[key])
            self.jobs[key] = job
            self.queue.put_nowait(job)

    async def run(self):
        while (job := await self.queue.get()) is not None:
            if job.cancel.is_set():
                job.state = 'cancelled'
                continue
            job.state = 'downloading'
            try:
                source = self.source(job.clip.camera)
                entry = await asyncio.to_thread(self.download, source, job)
                if entry:
                    self.local[job.clip.id] = entry
                    job.state = 'saved'
                else:
                    job.state = 'cancelled'
            except Exception as exc:
                job.state = 'cancelled' if job.cancel.is_set() else 'failed'
                job.error = {
                    ValueError: 'File changed or incomplete. Refresh the card.',
                    FileExistsError: 'Destination already exists. Check local storage.',
                    OSError: 'Check available disk space and write permissions.',
                    FileNotFoundError: 'Check FFmpeg and the storage path.',
                }.get(type(exc), 'Transfer interrupted. Check the camera and retry.')

    def download(self, source, job):
        clip = job.clip
        target = self.path(clip)
        target.parent.parent.mkdir(mode=0o700, exist_ok=True)
        if target.resolve() != target.absolute() or target.parent.exists():
            raise FileExistsError
        with source.stream(clip) as (size, chunks):
            if size <= 0:
                raise ValueError('Empty file')
            if shutil.disk_usage(self.root).free < size:
                raise OSError('Insufficient space')
            job.size = size
            with tempfile.TemporaryDirectory(dir=self.root, prefix='.import-') as staging:
                digest = hashlib.sha256()
                started = time.monotonic()
                with (Path(staging) / clip.name).open('xb') as output:
                    for chunk in chunks:
                        if job.received + len(chunk) > size:
                            raise ValueError('Excess data')
                        output.write(chunk)
                        digest.update(chunk)
                        job.received += len(chunk)
                        # Cap aggregate throughput at 8 MiB/s for the shared lab WLAN.
                        delay = job.received / (8 * 1024**2) - (time.monotonic() - started)
                        if job.cancel.wait(max(0, delay)):
                            return None
                    if job.received != size:
                        raise ValueError('Truncated media')
                    output.flush()
                    os.fsync(output.fileno())
                entry = dict(clip=asdict(clip), size=size, sha256=digest.hexdigest())
                (Path(staging) / 'manifest.json').write_text(json.dumps(entry))
                if job.cancel.is_set():
                    return None
                # Publish both files together on the same filesystem.
                Path(staging).rename(target.parent)
                return entry
