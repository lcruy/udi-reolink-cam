# Reolink Multi-Host Plugin for eisy (PG3/PG3x)

This custom Polyglot v3 Node Server integrates Reolink standalone cameras and Network Video Recorders (NVR) natively with the Universal Devices eisy platform.

It implements a hybrid architecture: using **ONVIF Webhooks** for fast motion alerts, combined with a configurable fallback polling loop to keep states synchronized when a device misses an event.

## Getting Started

1. In the Reolink app, desktop client, or web UI, enable **ONVIF** and **HTTP** for the NVR/camera.
2. Give the eisy and each Reolink host a stable IP address on your network.
3. Install this plugin package in PG3x using **NodeServer Store > Custom (Upload)**.
4. Open the plugin **Configuration** tab and add the required custom parameters:
   * `eisy_ip`
   * `camera01_ip`
   * `camera01_user`
   * `camera01_password`
5. Restart the plugin. The controller node should come online, then camera/channel nodes should appear.
6. Open the Admin Console and verify each camera node shows connection status, motion state, and supported AI detection types.
7. Optional: add FTP capture settings if you want motion snapshots or clips copied to external storage.

All camera, FTP, and network-identifying values must be configured through PG3x custom parameters. Do not place real IP addresses, usernames, passwords, or FTP URLs in source files.

## Features
* **Multi-Host Mapping**: Mix and match standalone cameras and NVR units under a single plugin slot.
* **Dynamic Channel Discovery**: Automatically reads your NVR and registers every connected camera channel as an independent device on your eisy.
* **Rich AI Telemetry**: Captures General Motion, Human Detection, Vehicle Detection, and Animal Detection.
* **Detection Type Summary**: Reports a Last Detection Type value for each camera/channel: Clear, Motion, Person, Vehicle, or Animal.
* **Event Timing**: Reports detection start and finish time as HHMMSS plus separate hour, minute, and second fields for clearer Admin Console display.
* **Read-Only Camera Capability Status**: Reports motion detection configuration, AI support, push status, and FTP/recording status when the camera exposes those values. AI detection reads are gated by the camera's reported support so older cameras are not treated as if they support person, vehicle, or animal detection.

---

## Critical Prerequisites

Before installing this plugin, you **must** configure your Reolink hardware via the official Reolink Desktop Client or Web UI:

1. **Enable Local Ports**: Go to `Device Settings > Network > Advanced > Port Settings`. You must explicitly turn ON **ONVIF** (Port 8000) and **HTTP** (Port 80).
2. **Static IPs**: Your eisy, standalone cameras, and NVR must be assigned static IP addresses on your router.
3. **Hardware Types**: This plugin supports PoE, plug-in Wi-Fi, and hardwired Reolink hardware. **Battery-powered or solar-only models (Argus series) are not supported** because they sleep to save power and disable their local APIs.

---

## Installation & Deployment

1. Log into your eisy Polyglot Dashboard.
2. Navigate to **NodeServer Store > Custom (Upload)**.
3. Upload the packaged plugin zip file and assign it to an open slot.
4. Wait for `install.sh` to complete downloading the required dependencies (`reolink-aio`, `aiohttp`, `udi_interface`).

---

## Configuration Settings

Once the plugin is installed, navigate to its **Configuration** tab in the Polyglot UI and enter your parameters:

Custom parameters may use either underscores or dashes. For example, `capture_stream` and `capture-stream` are treated the same.

* `eisy_ip`: The static network IP address of your eisy hardware.
* `camera01_ip`: The IP address of your primary NVR or first standalone camera.
* `camera01_user`: Your camera/NVR login username.
* `camera01_password`: Your camera/NVR login password.
* `poll_interval`: Optional fallback polling interval in seconds. Default is `5`.
* `event_subscription_enabled`: Set to `true` to subscribe to ONVIF event callbacks for faster motion updates. Default is `true`.
* `event_renewal_seconds`: How often the plugin renews the ONVIF event subscription. Default is `1800`.
* `event_debounce_seconds`: Minimum seconds between processed ONVIF callbacks from the same host. Default is `1`.
* `motion_hold_seconds`: Optional time to keep a motion notification active after motion clears. Default is `120`.

### Event Model
The plugin uses a hybrid motion model. ONVIF event callbacks are used as the fast path when the Reolink device accepts the subscription and sends webhook events. The fallback polling loop remains active so state updates continue if a camera/NVR rejects events, misses a callback, or a subscription expires.

### Privacy and Custom Parameters
The plugin expects identifying values to live only in PG3x custom parameters. This includes:

* `eisy_ip`
* `camera##_ip`
* `camera##_user`
* `camera##_password`
* `ftp_url` or `ftp_host`
* `ftp_user`
* `ftp_password`

Normal logs avoid printing camera passwords, FTP passwords, and full FTP URLs. Startup and status logs identify cameras by entry number where possible.

### FTP Motion Capture
The plugin can save new motion-event media directly to an FTP server. This does not read stored files back out of the NVR; it captures from the camera/NVR live when the plugin detects motion.

* `ftp_url`: FTP host or URL, such as `ftp://<nas-or-ftp-host>/reolink`.
* `ftp_port`: FTP port. Default is `21`.
* `ftp_user`: FTP username.
* `ftp_password`: FTP password.
* `ftp_directory`: Optional remote folder. If `ftp_url` includes a path, that path is used unless this is set.
* `capture_snapshots`: Set to `true` to upload motion snapshots.
* `capture_filter`: `all` captures any motion event. `ai` captures only person, vehicle, or animal events. Default is `all`.
* `capture_cooldown_seconds`: Minimum seconds before another capture can start for the same camera. Default is `120`.
* `snapshot_count`: Number of snapshots to take per motion event. Default is `5`.
* `snapshot_interval_seconds`: Delay between snapshots. Default is `2`.
* `capture_stream`: Set to `true` to upload an MP4 clip for each motion event.
* `stream_seconds`: Clip length in seconds. Default is `20`.
* `stream_type`: `sub` or `main`. Default is `sub`.
* `rtsp_port`: RTSP port. Default is `554`.
* `ffmpeg_path`: Path to ffmpeg. Default is `ffmpeg`.
* `auto_install_ffmpeg`: Set to `true` to let the plugin attempt `pkg install -y ffmpeg` when `capture_stream` is enabled and ffmpeg is missing. Default is `true`.

Snapshot capture uses the `reolink-aio` media helper first, then falls back to the raw Reolink Snap API if needed. Stream capture uses the `reolink-aio` RTSP stream helper first, then falls back to the standard Reolink RTSP URL format. Stream capture requires `ffmpeg` to be available on the eisy system. The plugin only checks or installs ffmpeg when `capture_stream` is enabled.
If the plugin account does not have permission to install system packages, video capture logs a warning and the plugin continues running. Install ffmpeg manually or set `ffmpeg_path` to an existing ffmpeg binary.
If `ffmpeg_path` is left as `ffmpeg`, the plugin checks the service PATH plus common EISY locations such as `/usr/local/bin/ffmpeg`.

Uploaded files are grouped by camera name. For example, if `ftp_url` points to a base folder named `reolink`, a camera named `Front Door` writes files under `reolink/Front_Door/<event timestamp>/`.

Normal INFO logging records startup, subscription status, motion start/finish, and one capture summary per event. Per-webhook, per-poll, and per-file upload detail is available when PG3 logging is set to DEBUG.

### Adding More Hardware
To add a second standalone camera or a second NVR, simply click **Add** in the Custom Parameters UI and add the next index:
* `camera02_ip`, `camera02_user`, `camera02_password`

The engine will automatically spin up a dedicated worker thread and web server port for the new hardware upon restarting.
