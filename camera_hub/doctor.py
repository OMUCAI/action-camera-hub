"""Local host diagnostics. Does not change system networking or pair devices."""
import argparse
import asyncio
import importlib.metadata
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from .config import load_config


def show_command(args):
    print(f"\n$ {' '.join(args)}", flush=True)
    if not shutil.which(args[0]):
        print("Command not installed")
        return
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=8)
        print(result.stdout.strip() or "(no output)")
        if result.returncode:
            print(f"Exit status: {result.returncode}; {result.stderr.strip()}")
    except subprocess.TimeoutExpired:
        print("Command timed out")


async def scan(config):
    from bleak import BleakScanner
    targets = {c.target: c.id for c in config.cameras if c.target}
    found = set()
    for device, adv in (await BleakScanner.discover(timeout=12, return_adv=True)).values():
        names = (device.name or "", adv.local_name or "")
        for suffix, camera_id in targets.items():
            if any(suffix in name and "gopro" in name.lower() for name in names):
                found.add(camera_id)
    for camera_id in targets.values():
        print(f"{camera_id}: {'advertisement matched' if camera_id in found else 'not found by name'}")
    print("A missing name match is not proof that a camera is absent or unsupported.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scan-ble", action="store_true")
    parser.add_argument("--config", type=Path, default=Path("config/local.json"))
    args = parser.parse_args()
    print(f"OS: {platform.platform()}\nPython: {sys.version.split()[0]}")
    try:
        print(f"Open GoPro: {importlib.metadata.version('open-gopro')}")
    except importlib.metadata.PackageNotFoundError:
        print("Open GoPro: not installed")
    for command in (["ip", "-br", "addr"], ["ip", "route"], ["nmcli", "device", "status"],
                    ["bluetoothctl", "list"], ["rfkill", "list"], ["systemctl", "is-active", "bluetooth"]):
        show_command(command)
    print(f"Bluetooth HCI devices: {', '.join(p.name for p in Path('/sys/class/bluetooth').glob('hci*')) or 'none visible'}")
    if args.scan_ble:
        asyncio.run(scan(load_config(args.config)))


if __name__ == "__main__":
    main()
