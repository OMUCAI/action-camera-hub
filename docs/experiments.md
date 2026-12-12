# Experiment sessions and external API

One session tracks one recording round across the selected cameras. Open **Experiments → New session**, enter a name, select cameras and choose **Create session**. Use **Start recording** when the experiment is ready. **Stop & archive** requests a stop, then discovers and imports the new MP4 files. Wait for **Archived** before relying on the local copies. **Play** opens a file. **Export JSON** saves the current manifest.

The hub compares each SD card with a list taken before recording and waits for two matching, nonempty lists of new MP4 entries. This captures chapter files. Keep the card in place and use the session controls exclusively until discovery finishes. A separate recording made with a remote or a physical button in that interval can enter the same archive. The manifest records host UTC command times, camera timestamps, individual results, settings, paths relative to `CAMERA_HUB_STATE`, file sizes and SHA-256 digests. Host times measure command processing. Use a shared optical or acoustic reference for frame alignment.

SQLite stores the manifests in `state/sessions.sqlite3`. The archive references verified originals in `state/media/` so manual imports and sessions share one copy. Back up both together. Simulation uses `demo-sessions.sqlite3` and `demo-media/`. Simulated captures use five-second sample footage regardless of the command interval. Its virtual SD contents last for the server process.

## HTTP interface

Use the same bearer token as the dashboard. The default server listens on `127.0.0.1:8000`. A program running on another computer needs a connection to the host, for example an SSH local port forward. The OpenAPI schema is at `/openapi.json`.

| Method and path | Behavior |
|---|---|
| `POST /api/sessions` | Create with `name`, `camera_ids`, optional `notes` and optional `external_id`. Replaying identical inputs with the same external ID returns the existing session. Conflicting reuse returns 409. |
| `GET /api/sessions` | List sessions newest first. |
| `GET /api/sessions/{id}` | Read live status and JSON manifest. Each archived file has an authenticated `url` that accepts HTTP Range. |
| `POST /api/sessions/{id}/start` | Reserve cameras, read settings and SD baselines, then start concurrently. A failed preflight returns 409. Repeating a completed start returns the existing session. |
| `POST /api/sessions/{id}/stop` | Stop active or uncertain cameras and begin background discovery and transfer. A repeated stop retries unconfirmed stops. |
| `POST /api/sessions/{id}/verify` | **Verify files** rereads archived local files and compares SHA-256 against the original import digests. Inspect `ok` and the per-file results. The manifest stores the last report under `verification`. |
| `POST /api/sessions/{id}/retry` | Retry failed discovery or transfers. Successfully imported files are reused. |
| `POST /api/sessions/{id}/release` | Abandon unresolved SD discovery and release the affected cameras. Recover clips manually through Media. |

Check `state` and `cameras[].error` after every action. A healthy round moves through `ready`, `starting`, `recording`, `archiving`, `archived`. `check_capture` means at least one recording needs attention. Inspect each camera and use stop to end the round. `incomplete` indicates skipped cameras or incomplete archives. The server preserves successful captures when another camera fails. During discovery a camera stays reserved until its files are identified or the operator releases it. After a restart, open the session to check capture status. The server resumes pending archive work and leaves shutter commands to the operator.

## Python integration

Set `CAMERA_HUB_TOKEN` in the calling process and use a unique `EXPERIMENT_RUN_ID` for each round. The example targets `cam-03`. Replace the five-second interval with the external experiment. If a request times out, read the session before deciding whether to retry.

```python
import json
import os
import time
from urllib.request import Request, urlopen

base = 'http://127.0.0.1:8000/api/sessions'
headers = {'Authorization': 'Bearer ' + os.environ['CAMERA_HUB_TOKEN'],
           'Content-Type': 'application/json'}

def call(path='', body=None):
    data = json.dumps(body).encode() if body is not None else None
    with urlopen(Request(base + path, data=data, headers=headers), timeout=180) as response:
        return json.load(response)

session = call(body={'name': 'Grasp trial', 'camera_ids': ['cam-03'],
                     'external_id': os.environ['EXPERIMENT_RUN_ID']})
path = '/' + session['id']
if session['state'] != 'ready':
    raise RuntimeError((path, session['state']))
try:
    session = call(path + '/start', {})
    if session['state'] != 'recording':
        raise RuntimeError(session['cameras'])
    time.sleep(5)
finally:
    session = call(path)
    if session['state'] in ('recording', 'check_capture'):
        session = call(path + '/stop', {})
while session['state'] == 'archiving':
    time.sleep(2)
    session = call(path)
if session['state'] != 'archived':
    raise RuntimeError(session['cameras'])
print(json.dumps(session, indent=2))
```
