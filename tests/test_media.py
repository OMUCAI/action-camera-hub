import hashlib
import time
from contextlib import contextmanager
from threading import Event

from fastapi.testclient import TestClient

from camera_hub.app import create_app
from camera_hub.config import Config
from camera_hub.manager import Manager
from camera_hub.media_sources import SimulatedMedia, CohnMedia


AUTH = {'Authorization': 'Bearer test'}


def client_for(root):
    cfg = Config(cameras=[{'id': key, 'name': key} for key in ('a', 'b')])
    return TestClient(create_app(Manager(cfg, root), 'test'))


def wait_for_jobs(client, states):
    for _ in range(200):
        data = client.get('/api/media', headers=AUTH).json()
        if [job['state'] for job in data['jobs']] == states:
            return data
        time.sleep(.01)
    raise AssertionError(data)


def test_batch_recovery_and_scoped_playback(tmp_path, monkeypatch):
    @contextmanager
    def stream(self, clip):
        yield 6, [b'abc', b'def']

    monkeypatch.setattr(SimulatedMedia, 'stream', stream)
    with client_for(tmp_path) as client:
        assert client.get('/api/cameras/a/media').status_code == 401
        ids = [client.get(f'/api/cameras/{key}/media', headers=AUTH).json()[0]['id'] for key in 'ab']
        assert ids[0] != ids[1]
        assert client.post('/api/downloads', headers=AUTH, json={'ids': [ids[0], '../x']}).status_code == 409
        assert not client.get('/api/media', headers=AUTH).json()['jobs']
        for _ in range(2):
            assert client.post('/api/downloads', headers=AUTH, json={'ids': ids * 2}).status_code == 202
        data = wait_for_jobs(client, ['saved', 'saved'])
        assert len(data['files']) == 2
        assert data['files'][0]['sha256'] == hashlib.sha256(b'abcdef').hexdigest()
    with client_for(tmp_path) as client:
        assert len(client.get('/api/media', headers=AUTH).json()['files']) == 2
        path = f'/api/media/{ids[0]}'
        assert client.get(path + '/file').status_code == 401
        assert client.post(path + '/play').status_code == 401
        url = client.post(path + '/play', headers=AUTH).json()['url']
        response = client.get(url, headers={'Range': 'bytes=2-4'})
        assert response.status_code == 206 and response.content == b'cde'
        assert client.get(f'/api/media/{ids[1]}/file').status_code == 401


def test_cancel_truncation_and_retry(tmp_path, monkeypatch):
    release = Event()
    attempts = []

    @contextmanager
    def stream(self, clip):
        attempts.append(clip.id)
        release.wait(3)
        yield 3, [b'x' if len(attempts) == 2 else b'abc']

    monkeypatch.setattr(SimulatedMedia, 'stream', stream)
    with client_for(tmp_path) as client:
        ids = [x['id'] for x in client.get('/api/cameras/a/media', headers=AUTH).json()]
        client.post('/api/downloads', headers=AUTH, json={'ids': ids})
        wait_for_jobs(client, ['downloading', 'queued'])
        client.delete(f'/api/downloads/{ids[0]}', headers=AUTH)
        release.set()
        assert not wait_for_jobs(client, ['cancelled', 'failed'])['files']
        assert not list((tmp_path / 'demo-media').glob('.import-*'))
        client.post('/api/downloads', headers=AUTH, json={'ids': ids})
        wait_for_jobs(client, ['saved', 'saved'])


def test_cohn_list_and_stream(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    def response(body):
        result = MagicMock(status_code=200, headers={})
        result.__enter__.return_value = result
        result.json.return_value = body
        return result

    listing = response({'media': [{'d': '100GOPRO', 'fs': [
        {'n': 'GX01.MP4', 'cre': '1', 'mod': '2', 's': '55'},
        {'n': '../config.json', 'cre': '1'},
    ]}]})
    video = response(None)
    video.iter_content.return_value = [b'abc']
    session = MagicMock()
    session.__enter__.return_value = session
    session.get.side_effect = [listing, response({'s': '3', 'cre': '1'}), video]
    monkeypatch.setattr(CohnMedia, 'session', lambda self: session)
    source = CohnMedia('localhost', tmp_path, 'test')
    clip, = source.list('a')
    with source.stream(clip) as (size, chunks):
        assert size == 3 and b''.join(chunks) == b'abc'
    assert session.get.call_args_list[1].args[0] == 'https://localhost/gopro/media/info?path=100GOPRO/GX01.MP4'
    assert session.get.call_args.args[0] == 'https://localhost/videos/DCIM/100GOPRO/GX01.MP4'
