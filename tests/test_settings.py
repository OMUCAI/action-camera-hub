from fastapi.testclient import TestClient

from camera_hub.app import create_app
from camera_hub.config import Config
from camera_hub.manager import Manager


def build(tmp_path):
    cfg = Config(cameras=[{'id': key, 'name': key} for key in ('a', 'b')])
    manager = Manager(cfg, tmp_path)
    return manager, TestClient(create_app(manager, 'test'))


AUTH = {'Authorization': 'Bearer test'}


def patch(client, values, ids=('a', 'b')):
    return client.patch('/api/settings', headers=AUTH, json={'camera_ids': ids, 'values': values})


def test_settings_batch_and_validation(tmp_path):
    manager, client = build(tmp_path)
    with client:
        assert client.get('/api/settings').status_code == 401
        assert client.patch('/api/settings', json={'camera_ids': ['a'], 'values': {'ev': 4}}).status_code == 401
        assert client.get('/api/settings', headers=AUTH).json()['controls']['ev']['options']['5'] == '-0.5 EV'
        for values in [{}, {'ev': False}, {'fps': 99}, {'fov': -1}, {'mode': 0, 'fps': 5},
                       {'iso_min': 0, 'iso_max': 1}, {'unknown': 1}]:
            assert patch(client, values).status_code == 422
        for ids in [('a', 'a'), ('a', 'missing')]:
            assert patch(client, {'ev': 2}, ids).status_code == 400
        assert patch(client, {'ev': 5, 'fps': 5, 'resolution': 9, 'fov': 4}).json()['ok']
        assert patch(client, {'ev': 0}, ['a']).json()['ok']
        assert manager.cameras['a'].driver.settings['ev'] == 0
        assert manager.cameras['b'].driver.settings['ev'] == 5
        assert patch(client, {'mode': 0}, ['a']).json()['ok']
        assert [r['ok'] for r in patch(client, {'fps': 8}).json()['results']] == [False, True]


def test_guards_partial_writes_and_readback(tmp_path):
    manager, client = build(tmp_path)
    a, b = manager.cameras.values()
    a.driver.started = 1
    with client:
        data = patch(client, {'resolution': 100, 'fps': 0}).json()
        assert not data['ok'] and data['results'][0]['message'] == 'Recording'
        assert data['results'][1]['changed'] == ['resolution']
        assert b.driver.settings['fps'] == 8
        assert not patch(client, {'shutter': 13, 'ev': 5}, ['b']).json()['ok']
        assert b.driver.settings['shutter'] == 0
        async def ignored(key, value):
            return True, []
        b.driver.write_setting = ignored
        assert not patch(client, {'fov': 4}, ['b']).json()['ok']


def test_named_presets_survive_restart(tmp_path):
    _, client = build(tmp_path)
    preset = {'name': 'Lab 60', 'values': {'fps': 5, 'fov': 0}}
    with client:
        assert client.post('/api/presets', json=preset).status_code == 401
        for values in ({'mode': 1}, {'fps': 99}, {'ev': 5, 'shutter': 13}):
            assert client.post('/api/presets', headers=AUTH, json=dict(preset, values=values)).status_code == 422
        assert client.post('/api/presets', headers=AUTH, json=preset).json() == [preset]
        assert client.post('/api/presets', headers=AUTH, json=preset).status_code == 409
    _, second = build(tmp_path)
    with second:
        assert second.get('/api/settings', headers=AUTH).json()['presets'] == [preset]
        assert second.delete('/api/presets', headers=AUTH, params={'name': preset['name']}).json() == []
