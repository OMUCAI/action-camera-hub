import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from camera_hub.app import create_app
from camera_hub.config import Config
from camera_hub.drivers import Simulator
from camera_hub.manager import Manager
from camera_hub.media import MediaLibrary, ImportJob
from camera_hub.media_sources import Clip
from camera_hub.power import PowerController


def build(tmp_path):
    cfg = Config(mode='cohn', cameras=[
        dict(id='mobile', name='Mobile', target='0001'),
        dict(id='a', name='A', target='0002', ble_address='AA:BB:CC:DD:EE:02'),
        dict(id='b', name='B', target='0003', ble_address='AA:BB:CC:DD:EE:03'),
    ])
    return Manager(cfg, tmp_path, lambda c: Simulator())


def test_power_scope_and_auth(tmp_path, monkeypatch):
    monkeypatch.setattr(PowerController, 'start', lambda self: None)
    token = 'x' * 32
    with TestClient(create_app(build(tmp_path), token)) as client:
        headers = {'Authorization': f'Bearer {token}'}
        cameras = client.get('/api/cameras', headers=headers).json()['cameras']
        assert [c['id'] for c in cameras if 'power' in c] == ['a', 'b']
        for ids in [['mobile'], ['a', 'a'], ['a', 'unknown']]:
            body = {'camera_ids': ids, 'action': 'wake'}
            assert client.post('/api/power', json=body).status_code == 401
            assert client.post('/api/power', json=body, headers=headers).status_code == 400


def test_sleep_guards_and_independent_results(tmp_path):
    async def run():
        manager = build(tmp_path)
        library = MediaLibrary(manager)
        power = PowerController(manager, library)
        devices = {k: SimpleNamespace(address=c.config.ble_address) for k, c in power.cameras.items()}

        def advertise(key, awake):
            power.detect(devices[key], SimpleNamespace(manufacturer_data={0x02f2: bytes([2, awake])}, rssi=-77))

        for key, camera in power.cameras.items():
            await camera._refresh()
            advertise(key, True)
        a = power.cameras['a']
        a.driver.started = 1
        power.send = AsyncMock(side_effect=lambda device, action, camera: advertise('b', False))
        result = await power.command(['a', 'b'], 'sleep')
        assert [x['ok'] for x in result['results']] == [False, True]
        power.send.assert_awaited_once_with(devices['b'], 'sleep', power.cameras['b'])
        assert power.view('b')['state'] == 'sleeping'
        a.driver.started = None
        clip = Clip('a', '100GOPRO', 'GX0001.MP4', 1, 2)
        library.jobs[clip.id] = ImportJob(clip)
        assert not (await power.command(['a'], 'sleep'))['ok']
        power.send.assert_awaited_once()
        a.power_action = 'suspending'
        assert not (await a.command(True))['ok']
        a.power_action = None
        power.send = AsyncMock(side_effect=TimeoutError)
        result = await power.command(['b', 'a'], 'wake')
        assert [x['ok'] for x in result['results']] == [False, True]
        assert power.cameras['b'].power_action is None
        await manager.close()

    asyncio.run(run())


def test_power_history(tmp_path, monkeypatch):
    monkeypatch.setattr(PowerController, 'start', lambda self: None)
    token = 'x' * 32
    headers = {'Authorization': f'Bearer {token}'}
    with TestClient(create_app(build(tmp_path), token)) as client:
        assert client.get('/api/power/history').status_code == 401
        result = client.post('/api/power', headers=headers, json={'camera_ids': ['a'], 'action': 'wake'})
        assert result.json()['ok']
    with TestClient(create_app(build(tmp_path), token)) as client:
        event, = client.get('/api/power/history', headers=headers).json()
        assert event['after']['target'] == '0002' and event['seconds'] >= 0


def test_independent_power_requests_and_eof_confirmation(tmp_path):
    async def run():
        manager = build(tmp_path)
        power = PowerController(manager, MediaLibrary(manager))
        entered = asyncio.Event()
        release = asyncio.Event()
        devices = {key: SimpleNamespace(address=cam.config.ble_address) for key, cam in power.cameras.items()}

        def advertise(key, awake):
            power.detect(devices[key], SimpleNamespace(manufacturer_data={0x02f2: bytes([2, awake])}, rssi=-75))

        for key, cam in power.cameras.items():
            await cam._refresh()
            advertise(key, True)

        async def send(device, action, camera=None):
            key = power.addresses[device.address]
            if action == 'sleep':
                if key == 'a':
                    entered.set()
                    await release.wait()
                advertise(key, False)
            else:
                advertise(key, True)
                await power.cameras[key]._refresh()
            raise EOFError

        power.send = send
        first = asyncio.create_task(power.command(['a'], 'sleep'))
        await asyncio.wait_for(entered.wait(), 1)
        second = await asyncio.wait_for(power.command(['a', 'b'], 'sleep'), 1)
        assert [item['ok'] for item in second['results']] == [False, True]
        assert not first.done()
        release.set()
        assert (await first)['ok']
        wake = await power.command(['a', 'b'], 'wake')
        assert wake['ok']
        assert all('EOFError' in item['message'] for item in wake['results'])
        assert all(item['after']['state'] == 'online' for item in wake['results'])
        await manager.close()

    asyncio.run(run())
