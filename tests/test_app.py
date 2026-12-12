import json

import pytest
from fastapi.testclient import TestClient
from camera_hub import app as app_module
from camera_hub.app import create_app
from camera_hub.config import Config
from camera_hub.manager import Manager
from camera_hub.drivers import Simulator


def build(tmp_path, token=""):
    cfg=Config.model_validate({"mode":"simulation","poll_seconds":2,"cameras":[{"id":"a","name":"A"},{"id":"b","name":"B"}]})
    m=Manager(cfg,tmp_path)
    return m, TestClient(create_app(m,token))


def test_batch_and_idempotency(tmp_path):
    m, client=build(tmp_path)
    with client:
        assert client.get('/').status_code==200
        assert client.get('/api/cameras').json()['mode']=='simulation'
        for action in ('start','start','stop','stop'):
            r=client.post('/api/recording',json={'camera_ids':['a','b'],'action':action}).json()
            assert r['ok']
            assert all(x['camera']['status']['recording']==(action=='start') for x in r['results'])


def test_partial_failure(tmp_path):
    m, client=build(tmp_path)
    m.cameras['b'].driver.available=False
    with client:
        r=client.post('/api/recording',json={'camera_ids':['a','b'],'action':'start'}).json()
        assert not r['ok']
        assert r['results'][0]['ok'] and not r['results'][1]['ok']
        assert r['results'][1]['camera']['status'] is None


def test_validation_and_auth(tmp_path):
    _,client=build(tmp_path,'test-secret')
    with client:
        assert client.get('/api/cameras').status_code==401
        h={'Authorization':'Bearer test-secret'}
        assert client.get('/api/cameras',headers=h).status_code==200
        for ids in (['x'],['a','a']):
            assert client.post('/api/recording',json={'camera_ids':ids,'action':'start'},headers=h).status_code==400


def test_thermal_gate(tmp_path):
    m,client=build(tmp_path)
    m.cameras['a'].driver.overheated=True
    with client:
        r=client.post('/api/recording',json={'camera_ids':['a'],'action':'start'}).json()
        assert not r['ok'] and not r['results'][0]['camera']['status']['recording']


@pytest.fixture
def startup_config(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "ROOT", tmp_path)
    for name in ("CAMERA_HUB_CONFIG", "CAMERA_HUB_STATE", "CAMERA_HUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "demo.json").write_text(
        json.dumps({"cameras": [{"id": "demo", "name": "Demo"}]}), encoding="utf-8"
    )
    return config_dir


def test_startup_config_precedence(startup_config, monkeypatch):
    assert TestClient(create_app()).get("/api/cameras").json()["cameras"][0]["id"] == "demo"

    local_path = startup_config / "local.json"
    local_path.write_text(
        json.dumps({"cameras": [{"id": "local", "name": "Local"}]}), encoding="utf-8"
    )
    assert TestClient(create_app()).get("/api/cameras").json()["cameras"][0]["id"] == "local"

    monkeypatch.setenv("CAMERA_HUB_CONFIG", str(startup_config / "demo.json"))
    assert TestClient(create_app()).get("/api/cameras").json()["cameras"][0]["id"] == "demo"

    missing_path = startup_config / "missing.json"
    monkeypatch.setenv("CAMERA_HUB_CONFIG", str(missing_path))
    with pytest.raises(FileNotFoundError, match="missing.json"):
        create_app()

    monkeypatch.delenv("CAMERA_HUB_CONFIG")
    local_path.unlink()
    local_path.symlink_to(missing_path)
    with pytest.raises(FileNotFoundError, match="local.json"):
        create_app()


def test_startup_cohn_token_from_state(startup_config, tmp_path, monkeypatch):
    config = {"mode": "cohn", "cameras": [{"id": "local", "name": "Local", "target": "1234"}]}
    (startup_config / "local.json").write_text(json.dumps(config), encoding="utf-8")
    state_dir = tmp_path / "custom-state"
    state_dir.mkdir()
    monkeypatch.setenv("CAMERA_HUB_STATE", str(state_dir))

    with pytest.raises(RuntimeError, match="dashboard.token"):
        create_app()

    file_token = "test-dashboard-token-from-file"
    (state_dir / "dashboard.token").write_text(f"{file_token}\n", encoding="utf-8")
    # Leave the lifespan idle so the COHN driver never contacts cameras.
    client = TestClient(create_app())
    assert client.get("/api/cameras").status_code == 401
    headers = {"Authorization": f"Bearer {file_token}"}
    assert client.get("/api/cameras", headers=headers).json()["mode"] == "cohn"

    env_token = "test-dashboard-token-from-env"
    monkeypatch.setenv("CAMERA_HUB_TOKEN", env_token)
    client = TestClient(create_app())
    assert client.get("/api/cameras", headers=headers).status_code == 401
    assert client.get("/api/cameras", headers={"Authorization": f"Bearer {env_token}"}).status_code == 200

    monkeypatch.delenv("CAMERA_HUB_TOKEN")
    monkeypatch.setenv("CAMERA_HUB_CONFIG", str(startup_config / "demo.json"))
    assert TestClient(create_app()).get("/api/cameras").status_code == 200
