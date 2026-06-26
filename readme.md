# Reolink Multi-Host Plugin for eisy (PG3/PG3x)

This custom Polyglot v3 Node Server integrates Reolink standalone cameras and Network Video Recorders (NVR) natively with the Universal Devices eisy platform. 

It implements a hybrid architecture: using instant **ONVIF Webhooks** for sub-second motion alerts, combined with a **30-second Long-Polling loop** as a fail-safe backup to keep states perfectly synchronized.

## Features
* **Multi-Host Mapping**: Mix and match standalone cameras and NVR units under a single plugin slot.
* **Dynamic Channel Discovery**: Automatically reads your NVR and registers every connected camera channel as an independent device on your eisy.
* **Rich AI Telemetry**: Captures General Motion, AI Person Detection, AI Vehicle Detection, and AI Pet Detection.

---

## Critical Prerequisites

Before installing this plugin, you **must** configure your Reolink hardware via the official Reolink Desktop Client or Web UI:

1. **Enable Local Ports**: Go to `Device Settings > Network > Advanced > Port Settings`. You must explicitly turn ON **ONVIF** (Port 8000) and **HTTP** (Port 80).
2. **Static IPs**: Your eisy, standalone cameras, and NVR must be assigned static IP addresses on your router.
3. **Hardware Types**: This plugin supports PoE, plug-in Wi-Fi, and hardwired Reolink hardware. **Battery-powered or solar-only models (Argus series) are not supported** because they sleep to save power and disable their local APIs.

---

## Installation & Deployment

1. Compress the following files/folders into a standard zip archive (e.g., `ReolinkPlugin.zip`):
   * `server.json`
   * `install.sh`
   * `reolink_server.py`
   * `README.md`
   * `LICENSE`
   * `profile/` (including all sub-folders)
2. Log into your eisy Polyglot Dashboard (`https://<your-eisy-ip>:3000`).
3. Navigate to **NodeServer Store** > **Custom (Upload)**, choose your zip file, and assign it to an open slot.
4. Wait for `install.sh` to complete downloading the required dependencies (`reolink-aio`, `aiohttp`, `udi_interface`).

---

## Configuration Settings

Once the plugin is installed, navigate to its **Configuration** tab in the Polyglot UI and enter your parameters:

* `eisy_ip`: The static network IP address of your eisy hardware.
* `host1_ip`: The IP address of your primary NVR or first standalone camera.
* `host1_user`: Your camera/NVR login username (typically `admin`).
* `host1_password`: Your camera/NVR login password.

### Adding More Hardware
To add a second standalone camera or a second NVR, simply click **Add** in the Custom Parameters UI and add the next index:
* `host2_ip`, `host2_user`, `host2_password`

The engine will automatically spin up a dedicated worker thread and web server port for the new hardware upon restarting.
