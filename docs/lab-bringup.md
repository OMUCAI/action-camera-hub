# Hardware setup

Use an Ubuntu host with `uv`, FFmpeg, and network access to the GoPro HERO12 Black cameras. Provisioning requires a Bluetooth Low Energy (BLE) adapter near the cameras. The host can use Ethernet if it can reach the camera network and the network permits connections between clients.

## Register and provision the cameras

Run these commands from the project directory.

```sh
cp config/real.example.json config/local.json
uv sync --locked --extra real
```

Edit `config/local.json`. Give each camera a unique ID, set `target` to the last four digits of its serial number, and assign a distinct `preview_port` to each camera that needs live video. For dashboard sleep and wake controls, pair the fixed camera with the host and add its uppercase `ble_address`. A host firewall must allow preview traffic from the cameras to their assigned UDP ports.

With the dashboard stopped, power on the first camera, enable wireless connections and pairing, and run the following commands. Provisioning prompts locally for the camera network credentials and creates a private credential database in `state/<camera-id>/cohn.json`.

```sh
uv run --locked --extra real python -m camera_hub.provision cam-01
uv run --locked --extra real python -m camera_hub.probe cam-01
```

Repeat for each camera ID in the registry. To test live video transport while the dashboard is stopped, run the preview probe.

```sh
uv run --locked --extra real python -m camera_hub.probe all --preview
```

## Create a dashboard token

Create a private token once, or provide an existing secret of at least 24 characters through `CAMERA_HUB_TOKEN`.

```sh
(
  umask 077
  mkdir -p state || exit
  set -C
  uv run --locked python -c 'import secrets; print(secrets.token_urlsafe(32))' > state/dashboard.token
)
```

Keep the registry, dashboard token, camera credentials, and imported media private. Run one dashboard process for the camera set. [Dashboard start command](../README.md#connect-real-cameras)

## Verify the dashboard

Connect using the dashboard token and select **Start previews** after the cameras report online. Confirm that each live image updates before checking recording and media import. [Hardware acceptance checklist](acceptance.md)

For access from another computer, run `ssh -N -L 8000:127.0.0.1:8000 user@camera-host` there and open [the dashboard](http://127.0.0.1:8000/).
