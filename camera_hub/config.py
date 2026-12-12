from pathlib import Path
from typing import Literal
from pydantic import BaseModel, Field, model_validator


class CameraConfig(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,47}$")
    name: str = Field(min_length=1, max_length=80)
    ble_address: str | None = Field(default=None, pattern=r"^(?:[A-F0-9]{2}:){5}[A-F0-9]{2}$")
    preview_port: int | None = Field(default=None, ge=1024, le=65535)
    target: str | None = Field(default=None, pattern=r"^[0-9]{4}$")


class Config(BaseModel):
    mode: Literal["simulation", "cohn"] = "simulation"
    poll_seconds: float = Field(default=5, ge=2, le=60)
    cameras: list[CameraConfig] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def validate_cameras(self):
        ids = [c.id for c in self.cameras]
        if len(set(ids)) != len(ids):
            raise ValueError("Camera IDs must be unique")
        addresses = [c.ble_address for c in self.cameras if c.ble_address]
        if addresses and (self.mode != 'cohn' or len(set(addresses)) != len(addresses)):
            raise ValueError('BLE power requires unique addresses in COHN mode')
        ports = [c.preview_port for c in self.cameras if c.preview_port is not None]
        if len(ports) != len(set(ports)):
            raise ValueError("Preview ports must be unique")
        if self.mode == "cohn":
            targets = [c.target for c in self.cameras]
            if None in targets or len(set(targets)) != len(targets):
                raise ValueError("COHN mode requires unique 4-digit serial suffixes")
        return self


def load_config(path: Path) -> Config:
    return Config.model_validate_json(path.read_text(encoding="utf-8"))
