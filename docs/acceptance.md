# Hardware acceptance checklist

## Environment checklist

Record host distribution/kernel, Python version, BLE availability, host interface and LAN subnet, Wi-Fi band/security type, camera count, serial suffixes and firmware versions. Do not share Wi-Fi passwords, tokens, certificates or credential databases. Test local client-to-client traffic; client isolation, VLANs and blocked mDNS may interfere. A dedicated SSID alone does not guarantee peer connectivity.

## Acceptance matrix

| ID | Test | Pass criterion |
|---|---|---|
| H01 | Single camera provision | BLE association and COHN certificate/credential DB created without changing host's network. |
| H02 | COHN-only status | Dashboard shows real recording state, battery presence, SD space, thermal status and video mode. Compare with camera. |
| H03 | Single recording | Start, wait 10 seconds, stop; API confirms actual encoding state; verify playable MP4 on SD card. |
| H04 | Duplicate commands | Duplicate start/stop does not create or terminate another clip unintentionally. |
| H05 | Network interruption | UI marks state unknown; after reconnection it reflects physical state. No automatic start or stop. |
| H06 | Camera restart | COHN config persists and reconnection works; record any manual wake requirement. |
| H07 | Two, then three cameras | All online concurrently, each records a playable clip and returns confirmed results. |
| H08 | Partial failure | Disconnect one camera; remaining cameras respond independently; outcome indicates failure/unknown for the disconnected one. |
| H09 | Long operation | At target frame rate/resolution/power supply, run a 30–60 min supervised test; record heat, file segmentation, SD and power behavior. |
| H10 | Security | Invalid token rejected; only approved users can reach the service. |

Do not interpret API completion timestamps as frame capture times. For experiment synchronization, measure an optical or acoustic reference visible/audible to all cameras, and align video frames after capture. HERO12 has no onboard GPS.

## Preview acceptance

| ID | Test | Pass criterion |
|---|---|---|
| P01 | Three simultaneous previews | Each card shows a moving live image from its own camera in Chrome. Select a thumbnail in Live View and verify full-screen playback. |
| P02 | Individual and group stop | Stopping one feed leaves the other feeds playing. Group stop releases all three receivers and the cameras report that preview has stopped. |
| P03 | Isolated interruption | Disconnect one camera. Its preview reports the interruption and the other cards continue to play. |
| P04 | Recording-mode compatibility | In each preset used by the lab, start preview, start recording, and confirm the SD clip is playable. Stop preview and verify that an existing recording continues. |
| P05 | Authenticated media | Requests for both playlists and media segments without the dashboard token receive HTTP 401. |
| P06 | Sustained use | Maintain three previews for 30–60 minutes. Record the approximate delay, interruptions, host resource use, and camera temperature. |

## Media acceptance

| ID | Test | Pass criterion |
|---|---|---|
| M01 | Refresh all three SD cards after capture | Compare filenames and camera IDs with the cards. Disconnect one camera and refresh. The other two lists remain available. |
| M02 | Import a mixed batch twice | Confirm one copy per camera and entry. Compare `sha256sum` on the card and host against the saved manifest. |
| M03 | Cancel and retry a large transfer | Partial files stay out of Local files. Retry completes and the queue continues after a failed transfer. |
| M04 | Restart the hub with cameras offline | Local files remain available. Test seeking to the middle and end, audio and original download for each recording preset. |
| M05 | Check authorization | A fresh client without credentials receives 401 for lists, transfers and file ranges. A viewer cookie grants access only to its file. |

## On-site smoke test

1. Check USB power on all three cameras. Confirm all three camera cards report online.
2. Select **Start previews**. In **Settings**, note the original parameters, select the three idle cameras and choose Pro. Save a named preset for 1080p, 60 fps and Linear. Reset edits, load it and apply. Confirm all three readbacks and verify that the previews resume.
3. In **Experiments**, record 10 seconds with all three cameras. Choose **Stop & archive** and wait for **Archived**. Play each angle, select **Verify files** and require all files verified. Export the JSON and compare it with the SD cards. Restore the original settings.
4. Use the fixed-camera sleep and wake controls. Check **Power history** for the result, duration and signal per camera. Record any failed cycle with its timestamp.

## Power acceptance

- [ ] Repeat sleep and wake cycles on paired cameras. Record connection timeouts, BLE signal, Wi-Fi recovery and failures per camera.
- [ ] Test remote wake after 12 hours, 24 hours and a weekend with USB power connected. Evaluate recovery after power loss and USB-triggered startup.

## Settings acceptance

- [ ] Compare each camera’s Easy and Pro readbacks with its display. Restore both profiles after testing.
- [ ] Apply a common resolution, frame rate, lens and exposure to all three idle cameras. Check the returned values and a recorded clip on each.
- [ ] Verify that an offline camera and a recording camera report independent failures. Test an incompatible frame rate and inspect any partial changes.

## Experiment acceptance

- [ ] Record a three-camera run with an external ID. Compare the SD card MP4 files, including chapter splits, against the exported JSON and local SHA-256 digests.
- [ ] Repeat create, start and stop with the same run ID. Confirm one session and one recording per camera.
- [ ] Interrupt a transfer, restart the hub and verify recovery. Confirm that a failed camera does not prevent successful files from appearing.
