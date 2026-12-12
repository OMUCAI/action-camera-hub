import time
from contextlib import contextmanager

from fastapi.testclient import TestClient

from camera_hub.app import create_app
from camera_hub.config import Config
from camera_hub.manager import Manager
from camera_hub.media_sources import SimulatedMedia


SPEC = dict(name='Grasp trial', external_id='robot-17', camera_ids=['left', 'right'])


def build(root):
    manager = Manager(Config(cameras=[dict(id=k, name=k) for k in SPEC['camera_ids']]), root)
    for camera in manager.cameras.values():
        camera.poll_seconds = 1
    client = TestClient(create_app(manager, 'test'))
    client.headers['Authorization'] = 'Bearer test'
    return manager, client


def settled(client, path):
    for _ in range(120):
        result = client.get(path).json()
        if result['state'] != 'archiving':
            return result
        time.sleep(.05)
    raise AssertionError(result)


def test_batch_archive_and_restart(tmp_path, monkeypatch):
    @contextmanager
    def stream(self, clip):
        yield 4, [b'clip']
    monkeypatch.setattr(SimulatedMedia, 'stream', stream)
    manager, client = build(tmp_path)
    with client:
        assert client.get('/api/sessions', headers={'Authorization': 'wrong'}).status_code == 401
        session = client.post('/api/sessions', json=SPEC).json()
        path = '/api/sessions/' + session['id']
        assert client.post('/api/sessions', json=SPEC).json()['id'] == session['id']
        assert client.post('/api/sessions', json=dict(SPEC, name='different')).status_code == 409
        assert client.post(path + '/start').json()['state'] == 'recording'
        assert client.post(path + '/start').json()['state'] == 'recording'
        manager.cameras['left'].driver.media.finish_recording(1)
        assert not client.post('/api/recording', json=dict(camera_ids=['left'], action='stop')).json()['ok']
        assert client.post(path + '/stop').json()['state'] == 'archiving'
        done = settled(client, path)
        assert done['state'] == 'archived'
        assert [len(row['files']) for row in done['cameras']] == [2, 1]
        for row in done['cameras']:
            for file in row['files']:
                assert (tmp_path / file['path']).read_bytes() == b'clip'
                assert client.get(file['url']).content == b'clip'
                assert len(file['sha256']) == 64
        assert client.post(path + '/stop').json() == done
    _, second = build(tmp_path)
    with second:
        assert second.get(path).json() == done
        assert second.get('/api/sessions').json() == [done]
        assert second.post(path + '/verify').json()['ok']
        file = done['cameras'][0]['files'][0]
        (tmp_path / file['path']).write_bytes(b'fail')
        report = second.post(path + '/verify').json()
        assert not report['ok']
        assert report['files'][0]['status'] == 'checksum mismatch'
        assert second.get(path).json()['verification'] == report


def test_preflight_and_retry(tmp_path, monkeypatch):
    manager, client = build(tmp_path)
    camera = manager.cameras['right']
    camera.driver.started = time.monotonic()
    @contextmanager
    def stream(self, clip):
        yield 2, [b'ok' if clip.camera == 'left' else b'x']
    monkeypatch.setattr(SimulatedMedia, 'stream', stream)
    with client:
        path = '/api/sessions/' + client.post('/api/sessions', json=SPEC).json()['id']
        assert client.post(path + '/start').status_code == 409
        assert manager.cameras['left'].driver.started is None
        camera.driver.started = None
        assert client.post(path + '/start').json()['state'] == 'recording'
        client.post(path + '/stop')
        result = settled(client, path)
        assert result['state'] == 'incomplete'
        assert [r['state'] for r in result['cameras']] == ['archived', 'failed']
        @contextmanager
        def recovered(self, clip):
            yield 2, [b'ok']
        monkeypatch.setattr(SimulatedMedia, 'stream', recovered)
        client.post(path + '/retry')
        assert settled(client, path)['state'] == 'archived'


def test_restart_during_discovery(tmp_path, monkeypatch):
    @contextmanager
    def stream(self, clip):
        yield 2, [b'ok']
    monkeypatch.setattr(SimulatedMedia, 'stream', stream)
    manager, client = build(tmp_path)
    with client:
        path = '/api/sessions/' + client.post('/api/sessions', json=SPEC).json()['id']
        client.post(path + '/start')
        assert client.post(path + '/stop').json()['state'] == 'archiving'
    # Reuse the simulated cameras to keep their SD cards across the hub restart.
    with TestClient(create_app(manager, 'test'), headers={'Authorization': 'Bearer test'}) as second:
        assert settled(second, path)['state'] == 'archived'
        assert all(camera.session_id is None for camera in manager.cameras.values())


def test_restart_mid_transfer(tmp_path, monkeypatch):
    from threading import Event
    started = Event()
    attempts = []

    @contextmanager
    def stream(self, clip):
        attempts.append(clip.id)
        if len(attempts) == 1:
            started.set()
            yield 8 * 1024**2, [b'x' * 1024**2] * 8
        else:
            yield 2, [b'ok']

    monkeypatch.setattr(SimulatedMedia, 'stream', stream)
    manager, client = build(tmp_path)
    with client:
        path = '/api/sessions/' + client.post('/api/sessions', json=SPEC).json()['id']
        client.post(path + '/start')
        client.post(path + '/stop')
        assert started.wait(5)
    with TestClient(create_app(manager, 'test'), headers={'Authorization': 'Bearer test'}) as second:
        assert settled(second, path)['state'] == 'archived'
        assert attempts.count(attempts[0]) == 2
        assert not list((tmp_path / 'demo-media').glob('.import-*'))
