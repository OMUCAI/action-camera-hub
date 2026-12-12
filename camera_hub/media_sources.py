"""Read-only camera media sources. Each transfer owns its HTTPS session."""
import re
import subprocess
import time
from uuid import uuid4
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import sha256
from pathlib import Path


@dataclass(frozen=True)
class Clip:
    camera: str
    folder: str
    name: str
    created: int
    modified: int

    def __post_init__(self):
        if not (re.fullmatch(r'[a-z0-9-]{1,48}', self.camera)
                and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', self.folder)
                and re.fullmatch(r'[A-Za-z0-9_-]{1,96}\.[A-Za-z0-9]{1,8}', self.name)
                and self.name.lower() != 'manifest.json'
                and 0 <= self.created <= 253402300799 and self.modified >= 0):
            raise ValueError('Invalid media entry')

    @property
    def path(self):
        return f'{self.folder}/{self.name}'

    @property
    def id(self):
        identity = f'{self.camera}/{self.path}/{self.created}/{self.modified}'
        return sha256(identity.encode()).hexdigest()


@dataclass(frozen=True)
class CohnMedia:
    address: str
    certificate: Path
    authorization: str = field(repr=False)

    def session(self):
        from open_gopro.network.wifi.requests_session import create_less_strict_requests_session
        session = create_less_strict_requests_session(self.certificate)
        session.trust_env = False
        session.verify = str(self.certificate)
        session.headers.update({'Authorization': self.authorization, 'Accept-Encoding': 'identity'})
        return session

    def get(self, session, path, **options):
        response = session.get(f'https://{self.address}/{path}', timeout=(5, 15),
                               allow_redirects=False, **options)
        if response.status_code != 200:
            response.close()
            raise ConnectionError('Camera rejected media request')
        return response

    def list(self, camera):
        with self.session() as session, self.get(session, 'gopro/media/list') as response:
            folders = response.json()['media']
        clips = []
        for folder in folders:
            for item in folder['fs']:
                try:
                    created = int(item['cre'])
                    clips.append(Clip(camera, folder['d'], item['n'], created, int(item.get('mod', created))))
                except (ValueError, TypeError, KeyError):
                    continue
        return clips

    @contextmanager
    def stream(self, clip):
        with self.session() as session:
            # On grouped entries the list's s field is a count, not a byte length.
            with self.get(session, f'gopro/media/info?path={clip.path}') as response:
                info = response.json()
                size = int(info['s'])
                if int(info['cre']) != clip.created:
                    raise ValueError('Media changed')
            with self.get(session, f'videos/DCIM/{clip.path}', stream=True) as response:
                if int(response.headers.get('Content-Length', size)) != size:
                    raise ValueError('Unexpected media size')
                yield size, response.iter_content(128 * 1024)


@lru_cache(maxsize=2)
def sample_video(pattern):
    return subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'{pattern}=size=640x360:rate=24',
        '-t', '5', '-c:v', 'libx264', '-threads', '2', '-pix_fmt', 'yuv420p',
        '-movflags', 'frag_keyframe+empty_moov', '-f', 'mp4', 'pipe:1',
    ], check=True, capture_output=True, timeout=20).stdout


class SimulatedMedia:
    def __init__(self):
        self.recordings = []

    def finish_recording(self, duration):
        end = int(time.time())
        self.recordings.append((f'GX{uuid4().hex[:12]}.MP4', end - int(duration), end))

    def list(self, camera):
        return [Clip(camera, '100GOPRO', f'GX01000{i}.MP4', timestamp, timestamp + 5)
                for i, timestamp in enumerate((1735819200, 1735819260), 1)] + [
                    Clip(camera, '100GOPRO', *record) for record in self.recordings]

    @contextmanager
    def stream(self, clip):
        data = sample_video('testsrc2' if clip.name.endswith('1.MP4') else 'smptebars')
        yield len(data), (data,)
