"""Read-only COHN status check; optional explicit UDP preview transport test."""
import argparse
import asyncio
import json
import socket
from dataclasses import asdict
from pathlib import Path
from .config import load_config
from .drivers import CohnDriver


async def preview_probe(driver, port, seconds):
    state = await driver.status()
    if state.preview_active is not False or state.preview_available is not True:
        raise RuntimeError("Preview must be idle and available in the current mode")
    peer = driver.preview_address
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    attempted = False
    try:
        sock.bind(("0.0.0.0", port))
        sock.setblocking(False)
        attempted = True
        if not await driver.set_preview(True, port):
            raise RuntimeError("Camera rejected preview start")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        packets = octets = 0
        while loop.time() < deadline:
            try:
                data, addr = await asyncio.wait_for(loop.sock_recvfrom(sock, 65536), max(0.001, deadline-loop.time()))
            except TimeoutError:
                break
            if addr[0] == peer:
                packets += 1
                octets += len(data)
        return {"port": port, "packets": packets, "bytes": octets, "ok": packets > 0}
    finally:
        sock.close()
        if attempted:
            if not await driver.set_preview(False):
                raise RuntimeError("Preview stop not confirmed; stop preview manually")


async def check(camera, state, preview, seconds):
    driver = CohnDriver(camera.target, state / camera.id / "cohn.json")
    result = {"id": camera.id, "ok": False}
    try:
        await asyncio.wait_for(driver.open(), 45)
        result["ip"] = driver.preview_address
        result["status"] = asdict(await asyncio.wait_for(driver.status(), 15))
        if preview:
            if camera.preview_port is None:
                raise RuntimeError("Configure a unique preview_port first")
            result["preview"] = await asyncio.wait_for(preview_probe(driver, camera.preview_port, seconds), seconds+30)
            result["ok"] = result["preview"]["ok"]
        else:
            result["ok"] = True
    except Exception as exc:
        # Do not dump SDK messages or credentials; diagnostics remain local.
        result["error_type"] = type(exc).__name__
        if not (state / camera.id / "cohn.json").is_file():
            result["hint"] = "Missing COHN credential database; provision first."
        else:
            result["hint"] = "Check camera power, local network, COHN provisioning and SDK compatibility."
    finally:
        try:
            await asyncio.wait_for(driver.close(), 10)
        except Exception as exc:
            result["close_error_type"] = type(exc).__name__
            result["ok"] = False
    return result


async def run(args):
    cfg = load_config(args.config)
    if cfg.mode != "cohn":
        raise SystemExit("Use a COHN configuration")
    cameras = [c for c in cfg.cameras if args.camera == "all" or c.id == args.camera]
    if not cameras:
        raise SystemExit("Unknown camera ID")
    results = await asyncio.gather(*(check(c, args.state, args.preview, args.seconds) for c in cameras))
    print(json.dumps(results, indent=2))
    return 0 if all(r["ok"] for r in results) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("camera", help="Registered camera ID or all")
    parser.add_argument("--config", type=Path, default=Path("config/local.json"))
    parser.add_argument("--state", type=Path, default=Path("state"))
    parser.add_argument("--preview", action="store_true", help="Temporarily start/stop preview, not recording")
    parser.add_argument("--seconds", type=int, choices=range(3,31), default=8)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
