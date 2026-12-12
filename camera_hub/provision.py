"""Interactive provisioning, run once per camera from a nearby BLE-capable host."""
import argparse
import asyncio
import getpass
import os
from pathlib import Path
from .config import load_config
from .sdk import camera_client


async def provision(config: Path, camera_id: str, state: Path):
    cfg = load_config(config)
    cam = next((c for c in cfg.cameras if c.id == camera_id), None)
    if cfg.mode != "cohn" or cam is None:
        raise SystemExit("Use a real COHN config and a registered camera ID")
    ssid = input("Lab Wi-Fi SSID: ")
    password = getpass.getpass("Lab Wi-Fi password: ")
    if not ssid:
        raise SystemExit("SSID cannot be empty")
    os.umask(0o077)
    directory = state / cam.id
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    db = directory / "cohn.json"
    print("Turn on the selected camera and enable wireless connections/pairing.")
    async with camera_client(cam.target, db, provision=True) as gopro:
        (await gopro.access_point.connect(ssid, password)).unwrap()
        (await gopro.cohn.configure()).unwrap()
    if not db.is_file() or not db.stat().st_size:
        raise RuntimeError("Provisioning did not produce a credential database")
    db.chmod(0o600)
    print(f"Provisioning finished for {cam.id}. Test COHN-only connection next.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("camera_id")
    parser.add_argument("--config", type=Path, default=Path("config/local.json"))
    parser.add_argument("--state", type=Path, default=Path("state"))
    args = parser.parse_args()
    asyncio.run(provision(args.config, args.camera_id, args.state))


if __name__ == "__main__":
    main()
