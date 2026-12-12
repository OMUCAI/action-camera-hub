import asyncio
from pathlib import Path
import pytest
from pydantic import ValidationError
from camera_hub.config import Config, load_config
from camera_hub.sdk import ExternalNetwork


def test_example_registry():
    cfg = load_config(Path(__file__).resolve().parents[1] / 'config/real.example.json')
    assert [(c.id, c.target, c.preview_port) for c in cfg.cameras] == [
        ('cam-01','1234',8554), ('cam-02','5678',8555), ('cam-03','9012',8556)]


def test_duplicate_preview_ports():
    with pytest.raises(ValidationError):
        Config.model_validate({'mode':'cohn','cameras':[
            {'id':'a','name':'A','target':'1234','preview_port':8554},
            {'id':'b','name':'B','target':'5678','preview_port':8554}]})


def test_network_adapter_refuses_ap_changes():
    adapter = ExternalNetwork()
    with pytest.raises(RuntimeError):
        asyncio.run(adapter.connect('ssid','password'))
    with pytest.raises(RuntimeError):
        adapter.power(True)
    assert asyncio.run(adapter.disconnect()) is True
