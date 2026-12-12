"""BLE power control for explicitly registered fixed cameras."""
import asyncio
import time
import logging
import sqlite3
from datetime import datetime, timezone
from dataclasses import dataclass


class CameraBusy(Exception):
    pass


@dataclass
class Beacon:
    device: object
    awake: bool
    rssi: int
    seen: float


class PowerController:
    def __init__(self, manager, library, operations=None):
        self.operations = operations
        self.library = library
        self.cameras = {key: camera for key, camera in manager.cameras.items() if camera.config.ble_address}
        self.addresses = {c.config.ble_address: key for key, c in self.cameras.items()}
        self.beacons = {}
        self.updates = {key: asyncio.Event() for key in self.cameras}
        self.timings = {}
        self.scan_started = asyncio.Event()
        self.last_connect = None
        self.connect_lock = asyncio.Lock()
        self.task = None
        self.scanning = False
        self.radio = asyncio.Lock()
        self.pause = asyncio.Event()

    def start(self):
        if self.cameras:
            self.task = asyncio.create_task(self.monitor())

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def monitor(self):
        from bleak import BleakScanner
        while True:
            try:
                async with self.radio, BleakScanner(self.detect):
                    self.scanning = True
                    self.scan_started.set()
                    await self.pause.wait()
                    self.scanning = False
                    self.scan_started.clear()
                await asyncio.sleep(.1)
            except Exception:
                self.scanning = False
                await asyncio.sleep(5)

    def detect(self, device, advertisement):
        key = self.addresses.get(device.address.upper())
        data = advertisement.manufacturer_data.get(0x02F2, b'')
        if key and len(data) >= 2 and data[0] == 2:
            awake = bool(data[1] & 1)
            self.beacons[key] = Beacon(device, awake, advertisement.rssi, time.monotonic())
            self.updates[key].set()
            camera = self.cameras[key]
            if awake and camera.sleep_seen:
                camera.poll_now.set()
            camera.sleep_seen = None if awake else time.monotonic()

    def recent(self, key):
        beacon = self.beacons.get(key)
        if beacon and time.monotonic() - beacon.seen < 25:
            return beacon
        return None

    def view(self, key):
        camera = self.cameras[key]
        beacon = self.recent(key)
        state = camera.power_action
        if not state:
            if camera.connected:
                state = 'online'
            elif beacon:
                state = 'awake' if beacon.awake else 'sleeping'
            else:
                state = 'unknown'
        return {'state': state, 'rssi': beacon.rssi if beacon else None, 'scanning': self.scanning,
                'target': camera.config.target}

    async def wait_beacon(self, key, after=0, awake=None):
        update = self.updates[key]
        async with asyncio.timeout(20):
            while True:
                beacon = self.recent(key)
                if beacon and beacon.seen > after and (awake is None or beacon.awake == awake):
                    return beacon
                update.clear()
                await update.wait()

    async def connect(self, device):
        from bleak import BleakClient
        from bleak.exc import BleakError

        key = self.addresses[device.address.upper()]
        metrics = self.timings[key]
        for attempt, timeout in enumerate((6, 6, 8)):
            if attempt:
                # Refresh the BlueZ device after a failed connection and leave
                # the scanner available for other cameras while backing off.
                retry_at = time.monotonic()
                try:
                    async with asyncio.timeout(5):
                        fresh = await self.wait_beacon(key, after=retry_at)
                        device = fresh.device
                except TimeoutError:
                    pass
            queued = time.monotonic()
            async with self.connect_lock:
                # Give already sleeping cameras a chance to advertise before
                # BlueZ pauses scanning for the next connection.
                if self.task and self.last_connect is not None:
                    try:
                        await asyncio.wait_for(self.scan_started.wait(), 1)
                    except TimeoutError:
                        pass
                    waiting_for_sleep = any(c.power_action == 'suspending' for c in self.cameras.values())
                    gap = (2 if waiting_for_sleep else .8) - (time.monotonic() - self.last_connect)
                    if gap > 0:
                        await asyncio.sleep(gap)
                self.pause.set()
                try:
                    async with self.radio:
                        started = time.monotonic()
                        metrics['queue'] += started - queued
                        metrics['attempts'] += 1
                        client = BleakClient(device, timeout=timeout)
                        try:
                            await client.connect()
                            return client
                        finally:
                            self.last_connect = time.monotonic()
                            metrics['connect'] += self.last_connect - started
                except (TimeoutError, OSError, BleakError):
                    if attempt == 2:
                        raise
                finally:
                    self.pause.clear()

    async def send(self, device, action, camera=None):
        client = await self.connect(device)
        async with asyncio.timeout(30):
            try:
                if action == 'wake':
                    # Connecting to a sleeping HERO12 triggers boot.
                    await asyncio.sleep(1)
                elif action == 'reconnect':
                    # Reassert COHN auto-connect using the existing provisioned network.
                    from open_gopro.models import proto
                    setting = proto.RequestSetCOHNSetting(cohn_active=1)
                    payload = bytes([0xF1, 0x65]) + setting.SerializeToString()
                    await client.write_gatt_char('b5f90072-aa8d-11e3-9046-0002a5d5c51b',
                                                 bytes([len(payload)]) + payload, response=True)
                    await asyncio.sleep(.5)
                else:
                    # An external remote can start capture while BLE connects.
                    status = await camera._refresh()
                    if status.recording or status.busy is not False:
                        raise CameraBusy
                    # Open GoPro command characteristic, single-byte Sleep command.
                    await client.write_gatt_char('b5f90072-aa8d-11e3-9046-0002a5d5c51b',
                                                 bytes([1, 5]), response=True)
            finally:
                await client.disconnect()

    async def sleep(self, key, camera, beacon):
        if camera.session_id:
            return False, 'Reserved by experiment'
        if not beacon.awake and not camera.connected:
            return True, 'Already sleeping'
        if not camera.connected:
            return False, 'Recording status unavailable. Wait for Wi-Fi.'
        if any(job.clip.camera == key and job.state in ('queued', 'downloading')
               for job in self.library.jobs.values()):
            return False, 'Finish or cancel downloads first'
        async with camera.lock:
            status = await camera._refresh()
            if status.recording or status.busy is not False:
                return False, 'Recording or busy. Sleep blocked.'
        if camera.preview:
            result = await camera.preview.set_enabled(False)
            if result['needs_stop']:
                return False, 'Preview stop unconfirmed'
        async with camera.lock:
            sent = time.monotonic()
            interruption = ''
            try:
                await self.send(beacon.device, 'sleep', camera)
            except EOFError:
                interruption = ' after EOFError'
            checking = time.monotonic()
            try:
                await self.wait_beacon(key, sent, awake=False)
            except TimeoutError:
                return False, 'No fresh low-power advertisement' + interruption
            finally:
                self.timings[key]['confirm'] += time.monotonic() - checking
            await camera._close()
            camera.error = None
            return True, 'Low power confirmed by BLE' + interruption

    async def wake(self, key, camera, beacon):
        interruption = ''
        try:
            await self.send(beacon.device, 'reconnect' if beacon.awake else 'wake')
        except EOFError:
            interruption = ' after EOFError'
        camera.power_action = 'reconnecting'
        camera.poll_now.set()
        for tick in range(360):
            if camera.connected:
                return True, 'Wi-Fi control confirmed' + interruption
            if tick == 160 and not beacon.awake:
                current = self.recent(key)
                if current and current.awake:
                    try:
                        await self.send(current.device, 'reconnect')
                    except EOFError:
                        interruption = ' after EOFError'
                    camera.poll_now.set()
            checking = time.monotonic()
            await asyncio.sleep(.25)
            self.timings[key]['confirm'] += time.monotonic() - checking
        return False, 'Wi-Fi control not confirmed' + interruption

    async def operate(self, key, action):
        camera = self.cameras[key]
        if action == 'wake' and camera.connected:
            return True, 'Already online'
        camera.power_action = 'waking' if action == 'wake' else 'suspending'
        try:
            try:
                beacon = await self.wait_beacon(key)
            except TimeoutError:
                return False, 'No recent BLE signal. Check camera power and range.'
            if action == 'wake':
                return await self.wake(key, camera, beacon)
            return await self.sleep(key, camera, beacon)
        except TimeoutError:
            return False, 'Connection or command timed out. Check camera status and retry.'
        except CameraBusy:
            return False, 'Recording or busy. Sleep blocked.'
        except Exception as exc:
            logging.exception('Power %s failed for %s', action, key)
            return False, f'{type(exc).__name__}: power change unconfirmed. Check Bluetooth and camera status.'
        finally:
            camera.power_action = None

    async def run_one(self, key, action):
        if self.cameras[key].power_action:
            return dict(id=key, ok=False, message='Power operation already in progress')
        started = time.monotonic()
        before = self.view(key)
        self.timings[key] = dict(queue=0., connect=0., confirm=0., attempts=0)
        try:
            ok, message = await self.operate(key, action)
        finally:
            metrics = self.timings.pop(key)
        after = self.view(key)
        event = dict(id=key, camera=self.cameras[key].config.name, action=action, ok=ok, message=message,
                     at=datetime.now(timezone.utc).isoformat(),
                     seconds=round(time.monotonic() - started, 2),
                     timing={name: round(value, 2) for name, value in metrics.items()},
                     before=before, after=after)
        if self.operations:
            try:
                self.operations.record(event)
            except sqlite3.Error:
                logging.exception('Could not persist power result for %s', key)
                event['message'] += ' History unavailable.'
        return event

    async def command(self, ids, action):
        if len(set(ids)) != len(ids) or not set(ids) <= self.cameras.keys():
            raise ValueError('Choose unique fixed cameras with BLE power enabled')
        results = await asyncio.gather(*(self.run_one(key, action) for key in ids))
        return {'ok': all(item['ok'] for item in results), 'results': results}
