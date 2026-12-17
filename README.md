# Action Camera Hub

Action Camera Hub is a browser dashboard for GoPro HERO12 Black cameras. Run it on an Ubuntu host to watch live feeds, control recording across cameras, organize experiment sessions, and import clips from SD cards.

## Try it with simulated cameras

With `uv` installed, clone the repository and start the dashboard.

```sh
git clone https://github.com/OMUCAI/action-camera-hub.git
cd action-camera-hub
CAMERA_HUB_CONFIG=config/demo.json uv run --locked uvicorn camera_hub.app:create_app --factory --host 127.0.0.1 --port 8000
```

Open [the dashboard](http://127.0.0.1:8000/). Simulation provides sample cameras for trying recording controls and the media library. To generate sample clips, [install FFmpeg](docs/lab-bringup.md#install-ffmpeg) on the host.

## Connect real cameras

Follow the [hardware setup guide](docs/lab-bringup.md) to install FFmpeg, set up the camera registry and credentials, and create a dashboard token. Start the dashboard from the project directory.

```sh
uv run --locked --extra real uvicorn camera_hub.app:create_app --factory --host 127.0.0.1 --port 8000
```

Open the dashboard in Chrome or Edge. Enter the token under **Connection**, then select **Start previews** when the cameras are online. Use an SSH local port forward to access the loopback service from another computer.

| Workspace | Use |
| --- | --- |
| **Cameras** | Check status, start previews and recordings, and wake or sleep paired fixed cameras. |
| **Live View** | Click a preview to make it the main view, switch cameras from the thumbnails, and open the main view in full screen. |
| **Experiments** | Group a recording session across cameras and import its clips after capture. |
| **Settings** | Adjust camera settings and save named presets. |
| **Media** | Browse SD cards, download copies to the host, and play local files. The original recordings stay on the SD cards. |

## Configuration and API

- **Camera registry** · `CAMERA_HUB_CONFIG` overrides `config/local.json`. A fresh checkout defaults to `config/demo.json`.
- **State directory** · `CAMERA_HUB_STATE` defaults to `state/`. It holds camera credentials, experiment sessions, and imported media.
- **Dashboard token** · In hardware mode, `CAMERA_HUB_TOKEN` overrides `dashboard.token` in the state directory.

The running dashboard serves the [API reference](http://127.0.0.1:8000/docs). See the [experiment guide](docs/experiments.md) for session workflows and API integration.

## License

The project uses the [MIT License](LICENSE). The bundled [hls.js player](https://github.com/video-dev/hls.js) is distributed under the [Apache License 2.0](camera_hub/static/vendor/Apache-2.0.txt) with its [upstream notices](camera_hub/static/vendor/hls.js.LICENSE).
