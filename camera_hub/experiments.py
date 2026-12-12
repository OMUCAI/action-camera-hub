"""Durable experiment sessions and SD-to-library reconciliation."""
import asyncio
import hashlib
import json
import sqlite3
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from .settings import CONTROLS
from pydantic import BaseModel, ConfigDict, Field

from .manager import now


class SessionSpec(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    camera_ids: list[str] = Field(min_length=1, max_length=32)
    notes: str = Field(default='', max_length=2000)
    external_id: str | None = Field(default=None, min_length=1, max_length=128)


class Experiments:
    def __init__(self, manager, library):
        self.manager = manager
        self.library = library
        self.sessions = {}
        self.tasks = {}
        self.verify_lock = asyncio.Lock()
        self.lock = asyncio.Lock()

    def open(self):
        filename = 'sessions.sqlite3' if self.manager.mode == 'cohn' else 'demo-sessions.sqlite3'
        self.db = sqlite3.connect(self.manager.state_dir / filename)
        self.db.execute('CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
        for key, data in self.db.execute('SELECT id, data FROM sessions ORDER BY rowid').fetchall():
            session = json.loads(data)
            self.sessions[key] = session
            for row in session['cameras']:
                camera = self.manager.cameras.get(row['id'])
                reserved = row['state'] in ('starting', 'recording', 'uncertain', 'discovering', 'missing')
                if reserved and camera and camera.config.target == row['target']:
                    camera.session_id = key
                if row['state'] in ('starting', 'recording'):
                    row.update(state='uncertain', error='Service restarted. Verify capture and stop explicitly.')
            if any(row['state'] in ('discovering', 'importing') for row in session['cameras']):
                self.schedule(session, resume=True)

    async def close(self):
        for task in self.tasks.values():
            task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        self.db.close()

    def save(self, session):
        with self.db:
            self.db.execute('INSERT INTO sessions VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET data=excluded.data',
                            (session['id'], json.dumps(session)))

    def get(self, key):
        if key not in self.sessions:
            raise HTTPException(404, 'Session not found')
        return self.sessions[key]

    def create(self, spec: SessionSpec):
        ids = spec.camera_ids
        if len(set(ids)) != len(ids) or not set(ids) <= self.manager.cameras.keys():
            raise HTTPException(400, 'Select unique configured cameras')
        fields = spec.model_dump()
        if spec.external_id:
            for previous in self.sessions.values():
                if previous['external_id'] == spec.external_id:
                    if any(previous[k] != v for k, v in fields.items()):
                        raise HTTPException(409, 'External ID belongs to another session')
                    return self.view(previous)
        rows = []
        for key in ids:
            config = self.manager.cameras[key].config
            rows.append(dict(id=key, name=config.name, target=config.target, state='ready', files=[], error=''))
        session = dict(**fields, id=uuid4().hex, created_at=now(), started_at=None, stopped_at=None,
                       mode=self.manager.mode, cameras=rows)
        self.save(session)
        self.sessions[session['id']] = session
        return self.view(session)

    def view(self, session):
        rows = []
        for row in session['cameras']:
            public = {k: v for k, v in row.items() if k != 'baseline'}
            public['settings_display'] = {
                key: CONTROLS[key].options.get(value, str(value))
                for key, value in row.get('settings', {}).items() if key in CONTROLS
            }
            public['files'] = []
            for item in row['files']:
                key = item['id']
                job = self.library.jobs.get(key)
                state = job.state if job else 'pending'
                if key in self.library.local:
                    state = 'saved'
                elif row['state'] == 'archived':
                    state = 'unavailable'
                    public['state'] = 'failed'
                    public['error'] = 'Local file unavailable'
                public['files'].append(dict(item, state=state, received=job.received if job else item.get('size', 0)))
            rows.append(public)
        states = {r['state'] for r in rows}
        if 'starting' in states:
            state = 'starting'
        elif states & {'recording', 'uncertain'}:
            state = 'recording' if states == {'recording'} else 'check_capture'
        elif states & {'discovering', 'importing'}:
            state = 'archiving'
        elif states == {'ready'}:
            state = 'ready'
        else:
            state = 'archived' if states == {'archived'} else 'incomplete'
        return dict(session, state=state, cameras=rows)

    async def prepare(self, row):
        camera = self.manager.cameras.get(row['id'])
        if not camera or camera.config.target != row['target']:
            raise HTTPException(409, 'Camera registry changed. Create a new session.')
        if not camera.connected or camera.power_action:
            raise HTTPException(409, f"{row['name']} is offline or reserved")
        try:
            async with camera.lock:
                state = await camera._refresh()
                if (state.recording or state.busy is not False or state.video_mode is not True
                        or state.overheated is not False or state.storage_status != 0):
                    raise HTTPException(409, f"{row['name']} must be idle in Video mode")
                settings = await camera.driver.read_settings()
                files = await self.library.scan(row['id'])
                return dict(settings=settings, baseline=[f['id'] for f in files], baseline_at=now())
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(409, f"Cannot read settings or SD card on {row['name']}") from exc

    async def start(self, key):
        async with self.lock:
            session = self.get(key)
            if session['started_at']:
                return self.view(session)
            rows = session['cameras']
            selected = [self.manager.cameras.get(row['id']) for row in rows]
            if any(not camera or camera.session_id for camera in selected):
                raise HTTPException(409, 'Camera unavailable or reserved by another session')
            for camera in selected:
                camera.session_id = key
            try:
                checks = await asyncio.gather(*(self.prepare(row) for row in rows), return_exceptions=True)
                for check in checks:
                    if isinstance(check, Exception):
                        raise check
                prepared = [dict(row, **check, state='starting') for row, check in zip(rows, checks)]
                session = dict(session, cameras=prepared, started_at=now())
                self.save(session)
                self.sessions[key] = session
                rows = prepared
            finally:
                if not self.sessions[key]['started_at']:
                    for camera in selected:
                        camera.session_id = None
            await asyncio.gather(*(self.capture(session, row, True) for row in rows))
            return self.view(session)

    async def capture(self, session, row, enabled):
        camera = self.manager.cameras.get(row['id'])
        if not camera or camera.config.target != row['target']:
            row.update(state='uncertain', error='Camera registry changed')
        else:
            try:
                result = await camera.command(enabled, session['id'])
            except asyncio.CancelledError:
                row.update(state='uncertain', error='Interrupted command. Verify camera status.')
                self.save(session)
                raise
            row['start' if enabled else 'stop'] = {k: result[k] for k in ('ok', 'message', 'uncertain', 'at')}
            if result['ok']:
                row.update(state='recording' if enabled else 'discovering', error='')
            elif enabled and not result['uncertain']:
                row.pop('baseline', None)
                row.update(state='skipped', error=result['message'])
                camera.session_id = None
            else:
                row.update(state='uncertain', error=result['message'])
        self.save(session)

    async def stop(self, key):
        async with self.lock:
            session = self.get(key)
            if not session['started_at']:
                raise HTTPException(409, 'Start the session first')
            active = [r for r in session['cameras'] if r['state'] in ('recording', 'uncertain')]
            if active:
                await asyncio.gather(*(self.capture(session, row, False) for row in active))
                if not any(r['state'] == 'uncertain' for r in session['cameras']):
                    session['stopped_at'] = now()
                self.save(session)
                self.schedule(session)
            return self.view(session)

    def schedule(self, session, resume=False):
        for row in session['cameras']:
            task_id = (session['id'], row['id'])
            if row['state'] not in ('discovering', 'importing'):
                continue
            if task_id not in self.tasks or self.tasks[task_id].done():
                self.tasks[task_id] = asyncio.create_task(self.archive(session, row, resume))

    async def discover(self, session, row):
        baseline = set(row['baseline'])
        previous = set()
        for delay in (0, 1, 2, 3, 5):
            await asyncio.sleep(delay)
            files = await self.library.scan(row['id'])
            clips = [f for f in files if f['id'] not in baseline and f['name'].lower().endswith('.mp4')]
            ids = {f['id'] for f in clips}
            if ids and ids == previous:
                row.update(files=clips, state='importing', error='')
                row.pop('baseline')
                self.save(session)
                self.manager.cameras[row['id']].session_id = None
                return
            previous = ids
        raise ValueError('No stable new MP4 list. Check the SD card and retry.')

    async def archive(self, session, row, resume):
        try:
            camera = self.manager.cameras.get(row['id'])
            if resume and camera:
                for _ in range(30):
                    if camera.connected:
                        break
                    await asyncio.sleep(1)
            if not camera or camera.config.target != row['target']:
                raise ValueError('Camera registry changed')
            if row['state'] == 'discovering':
                await self.discover(session, row)
            pending = {f['id'] for f in row['files'] if not self.library.local_file(f['id'])}
            if pending:
                if resume or row.get('retry_at') or not pending <= self.library.catalog.keys():
                    await self.library.scan(row['id'])
                self.library.enqueue(pending)
            while pending:
                pending = {k for k in pending if self.library.jobs[k].state in ('queued', 'downloading')}
                if pending:
                    await asyncio.sleep(.5)
            for item in row['files']:
                key = item['id']
                path = self.library.local_file(key)
                if path:
                    entry = self.library.local[key]
                    item.update(size=entry['size'], sha256=entry['sha256'],
                                path=str(path.relative_to(self.library.root.parent)), url=f'/api/media/{key}/file')
            if not all(self.library.local_file(f['id']) for f in row['files']):
                raise ValueError('Transfer failed or cancelled. Check Media and retry.')
            row.update(state='archived', archived_at=now(), error='')
        except Exception as exc:
            message = str(exc) if type(exc) is ValueError else 'SD card unavailable. Reconnect and retry.'
            row.update(state='failed' if row['files'] else 'missing', error=message)
        self.save(session)

    async def retry(self, key):
        async with self.lock:
            session = self.get(key)
            for row in session['cameras']:
                if row['state'] == 'missing':
                    row.update(state='discovering', error='')
                elif row['state'] == 'failed' or (row['state'] == 'archived' and
                        any(not self.library.local_file(f['id']) for f in row['files'])):
                    row.update(state='importing', error='', retry_at=now())
            self.save(session)
            self.schedule(session)
            return self.view(session)

    async def release(self, key):
        async with self.lock:
            session = self.get(key)
            for row in session['cameras']:
                if row['state'] == 'missing':
                    row.pop('baseline', None)
                    row.update(state='skipped', error='SD discovery abandoned by operator')
                    camera = self.manager.cameras.get(row['id'])
                    if camera and camera.session_id == key:
                        camera.session_id = None
            self.save(session)
            return self.view(session)

    @staticmethod
    def check_file(path, expected):
        try:
            if path is None:
                return 'missing or wrong size'
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            return 'verified' if digest == expected else 'checksum mismatch'
        except OSError:
            return 'unreadable'

    async def verify(self, key: str):
        session = self.get(key)
        if self.verify_lock.locked():
            raise HTTPException(409, 'Another archive check is in progress')
        if any(row['state'] != 'archived' for row in session['cameras']):
            raise HTTPException(409, 'Wait for all cameras to finish archiving')
        results = []
        async with self.verify_lock:
            for row in session['cameras']:
                for item in row['files']:
                    path = self.library.local_file(item['id'])
                    status = await asyncio.to_thread(self.check_file, path, item['sha256'])
                    results.append(dict(camera=row['id'], name=item['name'], status=status))
            report = dict(at=now(), ok=all(item['status'] == 'verified' for item in results), files=results)
            session['verification'] = report
            self.save(session)
            return report

    def router(self):
        router = APIRouter(prefix='/api/sessions', tags=['Experiments'])

        @router.get('')
        async def history():
            return [self.view(s) for s in reversed(self.sessions.values())]

        @router.post('', status_code=201)
        async def create(spec: SessionSpec):
            return self.create(spec)

        @router.get('/{key}')
        async def manifest(key: str):
            return self.view(self.get(key))

        router.post('/{key}/start')(self.start)
        router.post('/{key}/stop')(self.stop)
        router.post('/{key}/verify')(self.verify)
        router.post('/{key}/retry')(self.retry)
        router.post('/{key}/release')(self.release)
        return router
