"""HERO12 video controls. Option IDs are wire values, including zero."""
import asyncio
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator


@dataclass(frozen=True)
class Control:
    id: int
    label: str
    options: dict[int, str]


ISO = {9: 'Auto', 8: '100', 7: '200', 2: '400', 4: '800', 1: '1600', 3: '3200', 0: '6400'}
CONTROLS = {
    'mode': Control(175, 'Controls', {0: 'Easy', 1: 'Pro'}),
    'resolution': Control(2, 'Resolution', {
        100: '5.3K', 107: '5.3K 8:7', 1: '4K', 18: '4K 4:3', 108: '4K 8:7',
        4: '2.7K', 6: '2.7K 4:3', 9: '1080p', 109: '4K 9:16', 110: '1080p 9:16',
    }),
    'fps': Control(3, 'Frame rate', {
        10: '24 fps', 9: '25 fps', 8: '30 fps', 6: '50 fps', 5: '60 fps',
        2: '100 fps', 1: '120 fps', 13: '200 fps', 0: '240 fps',
    }),
    'fov': Control(121, 'Field of view', {
        0: 'Wide', 4: 'Linear', 3: 'SuperView', 9: 'HyperView',
        8: 'Linear + Horizon Leveling', 10: 'Linear + Horizon Lock',
    }),
    'shutter': Control(145, 'Shutter', {0: 'Auto', **{
        key: f'1/{speed}' for key, speed in [(3, 24), (4, 25), (5, 30), (6, 48), (7, 50), (8, 60),
            (11, 96), (12, 100), (13, 120), (16, 192), (17, 200), (18, 240), (25, 384),
            (21, 400), (22, 480), (28, 800), (23, 960), (29, 1600), (24, 1920),
            (34, 3072), (30, 3200), (31, 3840)]
    }}),
    'ev': Control(118, 'Exposure compensation', {i: f'{(4-i)/2:+.1f} EV' for i in range(8, -1, -1)}),
    'iso_min': Control(102, 'ISO minimum', ISO),
    'iso_max': Control(13, 'ISO maximum', ISO),
}


def invalid_iso(values):
    low = ISO.get(values.get('iso_min'), 'Auto')
    high = ISO.get(values.get('iso_max'), 'Auto')
    return low.isdigit() and high.isdigit() and int(low) > int(high)


class VideoOptions(BaseModel):
    model_config = ConfigDict(extra='forbid')
    values: dict[str, StrictInt] = Field(min_length=1)

    @model_validator(mode='after')
    def validate_options(self):
        for key, value in self.values.items():
            if key not in CONTROLS or value not in CONTROLS[key].options:
                raise ValueError(f'Unsupported option for {key}')
        if 'mode' in self.values and len(self.values) > 1:
            raise ValueError('Change control mode separately')
        if invalid_iso(self.values):
            raise ValueError('ISO minimum exceeds maximum')
        return self


class SettingsBatch(VideoOptions):
    camera_ids: list[str] = Field(min_length=1, max_length=32)


def blocked(camera, *, allow_preview=False):
    if not camera.connected:
        return 'Offline'
    if camera.session_id:
        return 'Reserved by experiment'
    if camera.power_action:
        return 'Power operation in progress'
    state = camera.snapshot
    if state.recording:
        return 'Recording'
    if state.video_mode is not True:
        return 'Select Video mode'
    if state.busy is not False or state.overheated is not False:
        return 'Busy or thermal status unsafe'
    if allow_preview and camera.preview and camera.preview.state in ('starting', 'live'):
        return ''
    if state.preview_active or (camera.preview and (camera.preview.needs_stop or camera.preview.state in
                                                   ('starting', 'live', 'stopping'))):
        return 'Stop preview first'
    return ''


async def read_settings(camera):
    result = {'id': camera.config.id, 'values': {}, 'blocked': blocked(camera, allow_preview=True)}
    if not camera.connected or camera.power_action:
        return result
    async with camera.lock:
        try:
            result['values'] = await camera.driver.read_settings()
            result['blocked'] = blocked(camera, allow_preview=True)
            result['preview'] = bool(camera.preview and camera.preview.state in ('starting', 'live'))
        except Exception:
            result['blocked'] = 'Settings unavailable. Refresh to retry.'
    return result


async def apply_settings(camera, values):
    result = {'id': camera.config.id, 'ok': False, 'values': {}, 'changed': [], 'message': ''}
    from .preview import PreviewError
    preview = camera.preview
    if not preview:
        return await write_settings(camera, values, result)

    # Serialize preview requests across pause, write and resume. Preview shutdown
    # needs camera.lock, so acquire that lock only inside write_settings.
    async with preview.lock:
        if reason := blocked(camera, allow_preview=True):
            return dict(result, message=reason)
        resume = preview.state in ('starting', 'live')
        if resume:
            stopped = await preview._set_enabled(False)
            if stopped['needs_stop']:
                return dict(result, message='Preview stop unconfirmed. Retry Stop preview.')
        try:
            result = await write_settings(camera, values, result)
        finally:
            if resume:
                try:
                    await preview._set_enabled(True)
                except PreviewError as exc:
                    result['message'] += f' Preview restart failed: {exc}'
        return result


async def write_settings(camera, values, result):
    if not camera.connected or camera.power_action:
        return dict(result, message=blocked(camera))
    async with camera.lock:
        driver = camera.driver
        before = {}
        sent = False
        try:
            await camera._refresh()
            if reason := blocked(camera):
                return dict(result, message=reason)
            before = await driver.read_settings()
            result['values'] = before
            if not values.keys() <= before.keys():
                return dict(result, message='Setting unavailable on this camera')
            if 'mode' not in values and before.get('mode') != 1:
                return dict(result, message='Switch to Pro controls first')
            desired = before | values
            if 'ev' in values and desired.get('shutter') and values['ev'] != before.get('ev'):
                return dict(result, message='Choose Auto shutter before changing EV')
            if invalid_iso(desired):
                return dict(result, message='ISO minimum exceeds maximum')
            order = [key for key in CONTROLS if key in values]
            # Raise the ceiling before raising the floor past its previous value.
            if 'iso_min' in values and invalid_iso(before | {'iso_min': values['iso_min']}):
                order.remove('iso_min')
                order.append('iso_min')
            current = before
            for key in order:
                if current.get(key) == values[key]:
                    continue
                await camera._refresh()
                if reason := blocked(camera):
                    result['message'] = reason
                    break
                sent = True
                accepted, available = await driver.write_setting(key, values[key])
                for delay in (.2, .4, .8):
                    await asyncio.sleep(delay)
                    current = await driver.read_settings()
                    if not accepted or current.get(key) == values[key]:
                        break
                if not accepted or current.get(key) != values[key]:
                    control = CONTROLS[key]
                    options = [label for code, label in control.options.items() if code in available]
                    result['message'] = f'{control.label} rejected or unconfirmed. Check the preset.'
                    if options:
                        result['message'] += ' Available: ' + ', '.join(options)
                    break
            current = await driver.read_settings()
            result['values'] = current
            result['changed'] = [k for k in current if current[k] != before.get(k)]
            mismatch = [CONTROLS[k].label for k, value in values.items() if current.get(k) != value]
            result['ok'] = not mismatch
            if not mismatch:
                result['message'] = 'Confirmed' if result['changed'] else 'Already set'
            elif not result['message']:
                result['message'] = 'Readback differs for ' + ', '.join(mismatch)
        except Exception:
            result['values'] = {}
            result['message'] = ('Write unconfirmed. Refresh before retrying.' if sent
                                 else 'Could not read camera state. Refresh to retry.')
        return result
