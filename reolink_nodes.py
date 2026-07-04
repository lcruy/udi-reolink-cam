import asyncio
import ftplib
import os
import shutil
import subprocess
import threading
import time
from aiohttp import web
from udi_interface import Node, LOGGER
from reolink_aio.api import Host

DEFAULT_POLL_INTERVAL = 5
DEFAULT_MOTION_HOLD_SECONDS = 120
DEFAULT_SNAPSHOT_COUNT = 5
DEFAULT_SNAPSHOT_INTERVAL_SECONDS = 2
DEFAULT_STREAM_SECONDS = 20
DEFAULT_EVENT_RENEWAL_SECONDS = 1800
DEFAULT_EVENT_DEBOUNCE_SECONDS = 1.0
CAPABILITY_REFRESH_SECONDS = 300
CAPTURE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'captures')
FFMPEG_SEARCH_PATHS = (
    '/usr/local/bin/ffmpeg',
    '/usr/bin/ffmpeg',
    '/bin/ffmpeg',
)

class ReolinkDeviceNode(Node):
    """Represents either a standalone camera OR an individual channel on an NVR."""
    id = 'reolink_cam'
    drivers = [
        {'driver': 'ST', 'value': 0, 'uom': 2},    # Device Online Status (0=Offline, 1=Online)
        {'driver': 'GV0', 'value': 0, 'uom': 2},   # General Motion (0=Clear, 1=Active)
        {'driver': 'GV1', 'value': 0, 'uom': 2},   # AI Person Detection (0=Clear, 1=Active)
        {'driver': 'GV2', 'value': 0, 'uom': 2},   # AI Vehicle Detection (0=Clear, 1=Active)
        {'driver': 'GV3', 'value': 0, 'uom': 2},   # AI Animal Detection (0=Clear, 1=Active)
        {'driver': 'GV4', 'value': 0, 'uom': 25},  # Last Detection Type (0=None, 1=Motion, 2=Person, 3=Vehicle, 4=Animal)
        {'driver': 'GV5', 'value': 0, 'uom': 56},  # Seconds since the current/recent detection started
        {'driver': 'GV6', 'value': 0, 'uom': 56},  # Duration of the current/last raw detection in seconds
        {'driver': 'GV7', 'value': 0, 'uom': 56},   # Current/last detection start time in HHMMSS
        {'driver': 'GV8', 'value': 0, 'uom': 56},   # Last detection finish time in HHMMSS
        {'driver': 'GV9', 'value': 0, 'uom': 56},   # Start hour
        {'driver': 'GV10', 'value': 0, 'uom': 56},  # Start minute
        {'driver': 'GV11', 'value': 0, 'uom': 56},  # Start second
        {'driver': 'GV12', 'value': 0, 'uom': 56},  # Finish hour
        {'driver': 'GV13', 'value': 0, 'uom': 56},  # Finish minute
        {'driver': 'GV14', 'value': 0, 'uom': 56},  # Finish second
        {'driver': 'GV15', 'value': 0, 'uom': 25},  # Motion detection config (0=Unknown, 1=Disabled, 2=Enabled)
        {'driver': 'GV16', 'value': 0, 'uom': 25},  # AI person supported (0=Unknown, 1=No, 2=Yes)
        {'driver': 'GV17', 'value': 0, 'uom': 25},  # AI vehicle supported (0=Unknown, 1=No, 2=Yes)
        {'driver': 'GV18', 'value': 0, 'uom': 25},  # AI animal supported (0=Unknown, 1=No, 2=Yes)
        {'driver': 'GV19', 'value': 0, 'uom': 25},  # Push enabled (0=Unknown, 1=Disabled, 2=Enabled)
        {'driver': 'GV20', 'value': 0, 'uom': 25},  # FTP or recording enabled (0=Unknown, 1=Disabled, 2=Enabled)
    ]
    commands = {
        'QUERY': 'query',
    }

    def __init__(self, polyglot, primary, address, name, channel_id, host_api):
        super(ReolinkDeviceNode, self).__init__(polyglot, primary, address, name)
        self.channel_id = channel_id
        self.host_api = host_api  # Shared or standalone reolink-aio Host instance
        self.motion_hold_seconds = DEFAULT_MOTION_HOLD_SECONDS
        self._last_seen = {
            'motion': 0,
            'person': 0,
            'vehicle': 0,
            'animal': 0,
        }
        self._active_event_started_at = 0
        self._raw_event_started_at = 0
        self._raw_event_finished_at = 0
        self._last_detection_duration = 0
        self._driver_values = {}
        self._capability_values = {}
        self._capability_read_at = 0
        self.capture_callback = None

    def update_states(self):
        """Extracts states from the parent API host based on its hardware type."""
        try:
            now = time.time()
            is_online = 1 if self.host_api.camera_online(self.channel_id) else 0
            raw_motion = 1 if self.host_api.motion_detected(self.channel_id) else 0
            capabilities = self._capabilities(now)
            motion_detection_enabled = capabilities['motion_detection_enabled']
            ai_person_supported = capabilities['ai_person_supported']
            ai_vehicle_supported = capabilities['ai_vehicle_supported']
            ai_animal_supported = capabilities['ai_animal_supported']
            push_enabled = capabilities['push_enabled']
            ftp_or_recording_enabled = capabilities['ftp_or_recording_enabled']
            raw_person = self._ai_detected_when_supported(ai_person_supported, 'person', 'people')
            raw_vehicle = self._ai_detected_when_supported(ai_vehicle_supported, 'vehicle', 'car')
            raw_animal = self._ai_detected_when_supported(ai_animal_supported, 'pet', 'animal', 'dog_cat')

            raw_any = raw_motion or raw_person or raw_vehicle or raw_animal
            event_started = False
            event_finished = False
            if raw_any and (not self._raw_event_started_at or self._raw_event_finished_at):
                self._raw_event_started_at = now
                self._raw_event_finished_at = 0
                self._last_detection_duration = 0
                self._active_event_started_at = now
                event_started = True
            elif raw_any and not self._active_event_started_at:
                self._active_event_started_at = now
            elif not raw_any and self._raw_event_started_at and not self._raw_event_finished_at:
                self._raw_event_finished_at = now
                self._last_detection_duration = max(1, int(self._raw_event_finished_at - self._raw_event_started_at))
                event_finished = True

            if raw_any and self.capture_callback:
                self.capture_callback(self, now, raw_motion, raw_person, raw_vehicle, raw_animal)

            motion = self._hold_state('motion', raw_motion, now)
            person = self._hold_state('person', raw_person, now)
            vehicle = self._hold_state('vehicle', raw_vehicle, now)
            animal = self._hold_state('animal', raw_animal, now)

            if person:
                detection_type = 2
            elif vehicle:
                detection_type = 3
            elif animal:
                detection_type = 4
            elif motion:
                detection_type = 1
            else:
                detection_type = 0

            if detection_type:
                detection_age = int(now - self._active_event_started_at) if self._active_event_started_at else 0
            else:
                detection_age = 0
                self._active_event_started_at = 0

            if self._raw_event_started_at and raw_any:
                detection_duration = max(1, int(now - self._raw_event_started_at))
            else:
                detection_duration = self._last_detection_duration

            detection_start_time = self._time_hhmmss(self._raw_event_started_at)
            detection_finish_time = self._time_hhmmss(self._raw_event_finished_at)
            start_parts = self._time_parts(self._raw_event_started_at)
            finish_parts = self._time_parts(self._raw_event_finished_at)

            self._set_driver_if_changed('ST', is_online)
            self._set_driver_if_changed('GV0', motion)
            self._set_driver_if_changed('GV1', person)
            self._set_driver_if_changed('GV2', vehicle)
            self._set_driver_if_changed('GV3', animal)
            self._set_driver_if_changed('GV4', detection_type)
            self._set_driver_if_changed('GV5', detection_age)
            self._set_driver_if_changed('GV6', detection_duration)
            self._set_driver_if_changed('GV7', detection_start_time)
            self._set_driver_if_changed('GV8', detection_finish_time)
            self._set_driver_if_changed('GV9', start_parts[0])
            self._set_driver_if_changed('GV10', start_parts[1])
            self._set_driver_if_changed('GV11', start_parts[2])
            self._set_driver_if_changed('GV12', finish_parts[0])
            self._set_driver_if_changed('GV13', finish_parts[1])
            self._set_driver_if_changed('GV14', finish_parts[2])
            self._set_driver_if_changed('GV15', motion_detection_enabled)
            self._set_driver_if_changed('GV16', ai_person_supported)
            self._set_driver_if_changed('GV17', ai_vehicle_supported)
            self._set_driver_if_changed('GV18', ai_animal_supported)
            self._set_driver_if_changed('GV19', push_enabled)
            self._set_driver_if_changed('GV20', ftp_or_recording_enabled)

            if event_started or event_finished:
                action = "started" if event_started else "finished"
                LOGGER.info(f"Motion event {action} for {self.name} (Ch:{self.channel_id}) -> "
                            f"Motion: {motion}, Person: {person}, Vehicle: {vehicle}, Animal: {animal}, "
                            f"Type: {detection_type}, Duration: {detection_duration}s, "
                            f"Start: {start_parts[0]:02d}:{start_parts[1]:02d}:{start_parts[2]:02d}, "
                            f"Finish: {finish_parts[0]:02d}:{finish_parts[1]:02d}:{finish_parts[2]:02d}")
            else:
                LOGGER.debug(f"Updated {self.name} (Ch:{self.channel_id}) -> "
                             f"Motion: {motion}, Person: {person}, Vehicle: {vehicle}, Animal: {animal}, "
                             f"Type: {detection_type}, Age: {detection_age}s, Duration: {detection_duration}s, "
                             f"raw=({raw_motion},{raw_person},{raw_vehicle},{raw_animal})")
        except Exception as e:
            LOGGER.error(f"Error parsing states for device {self.name}: {str(e)}")

    def _set_driver_if_changed(self, driver, value):
        if self._driver_values.get(driver) == value:
            return
        self._driver_values[driver] = value
        self.setDriver(driver, value)

    def _hold_state(self, key, raw_value, now):
        if raw_value:
            self._last_seen[key] = now
            return 1
        if now - self._last_seen.get(key, 0) <= self.motion_hold_seconds:
            return 1
        return 0

    def _time_hhmmss(self, timestamp):
        if not timestamp:
            return 0
        local_time = time.localtime(timestamp)
        return local_time.tm_hour * 10000 + local_time.tm_min * 100 + local_time.tm_sec

    def _time_parts(self, timestamp):
        if not timestamp:
            return 0, 0, 0
        local_time = time.localtime(timestamp)
        return local_time.tm_hour, local_time.tm_min, local_time.tm_sec

    def _ai_detected_any(self, *object_types):
        for object_type in object_types:
            try:
                if self.host_api.ai_detected(self.channel_id, object_type):
                    return True
            except TypeError:
                if self.host_api.ai_detected(object_type, self.channel_id):
                    return True
            except Exception as err:
                LOGGER.debug(f"AI detection read failed for {self.address} {object_type}: {err}")
        return False

    def _ai_detected_when_supported(self, support_status, *object_types):
        if support_status == 1:
            return 0
        return 1 if self._ai_detected_any(*object_types) else 0

    def _capabilities(self, now):
        if self._capability_values and now - self._capability_read_at < CAPABILITY_REFRESH_SECONDS:
            return self._capability_values

        self._capability_values = {
            'motion_detection_enabled': self._motion_detection_enabled_status(),
            'ai_person_supported': self._ai_supported_status('person', 'people'),
            'ai_vehicle_supported': self._ai_supported_status('vehicle', 'car'),
            'ai_animal_supported': self._ai_supported_status('pet', 'animal', 'dog_cat'),
            'push_enabled': self._feature_enabled_status('push_enabled'),
            'ftp_or_recording_enabled': self._ftp_or_recording_enabled_status(),
        }
        self._capability_read_at = now
        return self._capability_values

    def _motion_detection_enabled_status(self):
        settings = getattr(self.host_api, '_md_alarm_settings', {})
        channel_settings = settings.get(self.channel_id) if isinstance(settings, dict) else None
        if not isinstance(channel_settings, dict):
            return 0
        if 'enable' in channel_settings:
            return 2 if channel_settings.get('enable') == 1 else 1
        return 2 if self._safe_call('md_sensitivity', self.channel_id, default=0) else 1

    def _ai_supported_status(self, *object_types):
        supported = False
        checked = False
        for object_type in object_types:
            value = self._safe_call('ai_supported', self.channel_id, object_type, default=None)
            if value is None:
                continue
            checked = True
            supported = supported or bool(value)
        if not checked:
            return 0
        return 2 if supported else 1

    def _feature_enabled_status(self, method_name):
        value = self._safe_call(method_name, self.channel_id, default=None)
        if value is None:
            return 0
        return 2 if bool(value) else 1

    def _ftp_or_recording_enabled_status(self):
        ftp_enabled = self._safe_call('ftp_enabled', self.channel_id, default=None)
        recording_enabled = self._safe_call('recording_enabled', self.channel_id, default=None)
        if ftp_enabled is None and recording_enabled is None:
            return 0
        return 2 if bool(ftp_enabled) or bool(recording_enabled) else 1

    def _safe_call(self, method_name, *args, default=None):
        try:
            method = getattr(self.host_api, method_name)
            return method(*args)
        except Exception as err:
            LOGGER.debug(f"{method_name} read failed for {self.address}: {err}")
            return default

    def query(self, command=None):
        LOGGER.info(f"Query requested for Reolink node {self.address}.")
        self.update_states()


class ReolinkHostManager(object):
    """Manages connection, webhook listener, and fallback polling loop for a single Host (NVR or Cam)."""
    def __init__(self, polyglot, ip, username, password, eisy_ip, webhook_port, host_index):
        self.poly = polyglot
        self.ip = ip
        self.username = username
        self.password = password
        self.eisy_ip = eisy_ip
        self.webhook_port = webhook_port
        self.host_index = host_index
        self.host_api = None
        self.child_nodes = {}
        self.tasks = []
        self.loop = None
        self.thread = None
        self.runner = None
        self.poll_interval = DEFAULT_POLL_INTERVAL
        self.event_subscription_enabled = True
        self.event_renewal_seconds = DEFAULT_EVENT_RENEWAL_SECONDS
        self.event_debounce_seconds = DEFAULT_EVENT_DEBOUNCE_SECONDS
        self._event_subscription_active = False
        self._last_event_at = 0
        self._last_event_process_at = 0
        self._last_poll_log_at = 0
        self.motion_hold_seconds = DEFAULT_MOTION_HOLD_SECONDS
        self.capture_cooldown_seconds = DEFAULT_MOTION_HOLD_SECONDS
        self.ftp_host = ''
        self.ftp_port = 21
        self.ftp_user = ''
        self.ftp_password = ''
        self.ftp_directory = ''
        self.capture_snapshots = False
        self.capture_stream = False
        self.snapshot_count = DEFAULT_SNAPSHOT_COUNT
        self.snapshot_interval_seconds = DEFAULT_SNAPSHOT_INTERVAL_SECONDS
        self.stream_seconds = DEFAULT_STREAM_SECONDS
        self.stream_type = 'sub'
        self.rtsp_port = 554
        self.ffmpeg_path = 'ffmpeg'
        self.auto_install_ffmpeg = True
        self.capture_filter = 'all'
        self._ffmpeg_install_attempted = False
        self._ffmpeg_logged_available = False
        self._capture_cooldowns = {}
        self._capture_tasks = {}

    def start(self):
        if self.thread and self.thread.is_alive():
            LOGGER.warning("Host manager %s is already running.", self.host_index)
            return

        self.thread = threading.Thread(target=self._run_loop, name=f"reolink-{self.host_index}", daemon=True)
        self.thread.start()

    def _run_loop(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            task = self.loop.create_task(self.start_services())
            task.add_done_callback(lambda _task: self.loop.stop())
            self.loop.run_forever()
            if task.done() and not task.cancelled():
                task.result()
        except asyncio.CancelledError:
            pass
        except Exception as e:
            LOGGER.exception("Reolink background loop failed for host %s: %s", self.host_index, str(e))
        finally:
            pending = [task for task in asyncio.all_tasks(self.loop) if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                try:
                    self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                except RuntimeError as err:
                    LOGGER.debug("Reolink event loop stopped while cancelling tasks for host %s: %s", self.host_index, err)
            try:
                self.loop.run_until_complete(self._cleanup())
            except RuntimeError as err:
                LOGGER.debug("Reolink cleanup skipped after loop stop for host %s: %s", self.host_index, err)
            self.loop.close()

    async def start_services(self):
        try:
            self.host_api = Host(self.ip, self.username, self.password, port=8000)
            await self.host_api.get_host_data()
            LOGGER.info(
                "Connected to Reolink host %s: model=%s nvr=%s",
                self.host_index,
                self.host_api.model,
                self.host_api.is_nvr
            )
            self._log_ai_capabilities()
            if self.capture_stream:
                await asyncio.to_thread(self._ensure_ffmpeg_available)

            # Dynamically build child nodes based on device type
            if self.host_api.is_nvr:
                for channel_id in self.host_api.channels:
                    addr = f"h{self.host_index}ch{channel_id}"
                    cam_name = self.host_api.camera_name(channel_id) or f"NVR {self.host_api.model} Ch {channel_id}"

                    node = self.poly.getNode(addr)
                    if not node:
                        node = ReolinkDeviceNode(self.poly, 'controller', addr, cam_name, channel_id, self.host_api)
                        self.poly.addNode(node)
                    else:
                        node.host_api = self.host_api
                        node.channel_id = channel_id
                    node.motion_hold_seconds = self.motion_hold_seconds
                    node.capture_callback = self.start_capture_for_node
                    self.child_nodes[channel_id] = node
            else:
                addr = f"h{self.host_index}cam"
                cam_name = self.host_api.camera_name(0) or f"Cam {self.host_api.model}"

                node = self.poly.getNode(addr)
                if not node:
                    node = ReolinkDeviceNode(self.poly, 'controller', addr, cam_name, 0, self.host_api)
                    self.poly.addNode(node)
                else:
                    node.host_api = self.host_api
                    node.channel_id = 0
                node.motion_hold_seconds = self.motion_hold_seconds
                node.capture_callback = self.start_capture_for_node
                self.child_nodes[0] = node

            # Fire up concurrent monitoring engines
            self.tasks = [
                asyncio.create_task(self.start_webhook_listener()),
                asyncio.create_task(self.start_long_poll_fallback()),
                asyncio.create_task(self.maintain_event_subscription())
            ]
            await asyncio.gather(*self.tasks)

        except Exception as e:
            LOGGER.error("Failed to operationalize Reolink host %s: %s", self.host_index, str(e))

    async def start_webhook_listener(self):
        app = web.Application()
        app.router.add_post(f'/webhook/host_{self.host_index}', self.handle_webhook)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, '0.0.0.0', self.webhook_port)
        await site.start()
        LOGGER.info("Webhook listener for Reolink host %s started on port %s.", self.host_index, self.webhook_port)
        while True:
            await asyncio.sleep(3600)

    async def handle_webhook(self, request):
        try:
            event_body = await request.text()
            now = time.time()
            self._last_event_at = now
            if now - self._last_event_process_at < self.event_debounce_seconds:
                LOGGER.debug(
                    "ONVIF event debounced for host %s (%s bytes).",
                    self.host_index,
                    len(event_body or '')
                )
                return web.Response(text="OK", status=200)

            self._last_event_process_at = now
            LOGGER.debug(
                "ONVIF event received for host %s (%s bytes).",
                self.host_index,
                len(event_body or '')
            )
            await self.host_api.get_states()
            for node in self.child_nodes.values():
                node.update_states()
            return web.Response(text="OK", status=200)
        except Exception as e:
            LOGGER.error(f"Error handling webhook on Host {self.host_index}: {str(e)}")
            return web.Response(status=500)

    async def maintain_event_subscription(self):
        if not self.event_subscription_enabled:
            LOGGER.info("ONVIF event subscription disabled for host %s; fallback polling remains active.", self.host_index)
            while True:
                await asyncio.sleep(3600)

        webhook_url = f"http://{self.eisy_ip}:{self.webhook_port}/webhook/host_{self.host_index}"
        await asyncio.sleep(2)

        while True:
            try:
                result = await self.host_api.subscribe(webhook_url)
                self._event_subscription_active = True
                LOGGER.info(
                    "ONVIF event subscription active for host %s -> %s%s",
                    self.host_index,
                    self._redacted_webhook_url(),
                    f" ({result})" if result else ""
                )
                await asyncio.sleep(self.event_renewal_seconds)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._event_subscription_active = False
                LOGGER.warning(
                    "ONVIF event subscription failed for host %s -> %s: %s. "
                    "Fallback polling remains active.",
                    self.host_index,
                    self._redacted_webhook_url(),
                    str(e)
                )
                await asyncio.sleep(min(60, self.event_renewal_seconds))

    def _log_ai_capabilities(self):
        channels = getattr(self.host_api, 'channels', []) or [0]
        summary = {}
        for channel_id in channels:
            summary[channel_id] = {
                'person': self._safe_ai_supported(channel_id, 'person', 'people'),
                'vehicle': self._safe_ai_supported(channel_id, 'vehicle', 'car'),
                'animal': self._safe_ai_supported(channel_id, 'pet', 'animal', 'dog_cat'),
            }
        LOGGER.debug("Reolink AI support for host %s: %s", self.host_index, summary)

    def _safe_ai_supported(self, channel_id, *object_types):
        for object_type in object_types:
            try:
                if self.host_api.ai_supported(channel_id, object_type):
                    return True
            except Exception:
                continue
        return False

    async def start_long_poll_fallback(self):
        while True:
            try:
                await self.host_api.get_states()
                for node in self.child_nodes.values():
                    node.update_states()
                now = time.time()
                if now - self._last_poll_log_at >= 300:
                    LOGGER.info(
                        "Fallback poll healthy for host %s: %s node(s), ONVIF subscription active=%s.",
                        self.host_index,
                        len(self.child_nodes),
                        self._event_subscription_active
                    )
                    self._last_poll_log_at = now
                else:
                    LOGGER.debug(
                        "Fallback poll updated %s Reolink node(s) for host %s.",
                        len(self.child_nodes),
                        self.host_index
                    )
            except Exception as e:
                LOGGER.error("Fallback polling routine failed for host %s: %s", self.host_index, str(e))
            await asyncio.sleep(self.poll_interval)

    def start_capture_for_node(self, node, event_started_at, raw_motion=0, raw_person=0, raw_vehicle=0, raw_animal=0):
        if not self.capture_snapshots and not self.capture_stream:
            return
        if self.capture_filter == 'ai' and not (raw_person or raw_vehicle or raw_animal):
            return
        if not self.ftp_host:
            LOGGER.warning("Capture requested for %s, but ftp_url/host is not configured.", node.address)
            return
        existing_task = self._capture_tasks.get(node.address)
        if existing_task and not existing_task.done():
            LOGGER.debug("Capture already running for %s; not starting another.", node.address)
            return
        now = time.time()
        last_capture_at = self._capture_cooldowns.get(node.address, 0)
        if now - last_capture_at < self.capture_cooldown_seconds:
            LOGGER.debug(
                "Capture suppressed for %s; %.1f seconds remain in cooldown.",
                node.address,
                self.capture_cooldown_seconds - (now - last_capture_at)
            )
            return
        self._capture_cooldowns[node.address] = now
        task = self.loop.create_task(self._capture_event(node, event_started_at))
        self._capture_tasks[node.address] = task

    async def _capture_event(self, node, event_started_at):
        safe_name = self._safe_remote_name(node.name or node.address)
        event_id = time.strftime('%Y%m%d_%H%M%S', time.localtime(event_started_at))
        remote_dir = self._remote_capture_dir(safe_name, event_id)
        LOGGER.info("Starting capture for %s event %s in FTP folder %s.", node.address, event_id, remote_dir)
        uploaded_snapshots = 0
        stream_uploaded = False

        if self.capture_snapshots:
            for index in range(1, self.snapshot_count + 1):
                try:
                    image = await self._capture_snapshot(node.channel_id)
                    filename = f"{safe_name}_{event_id}_{index:02d}.jpg"
                    await asyncio.to_thread(self._ftp_upload_bytes, remote_dir, filename, image)
                    uploaded_snapshots += 1
                    LOGGER.debug("Uploaded snapshot %s/%s for %s to FTP as %s/%s.",
                                 index, self.snapshot_count, node.address, remote_dir, filename)
                except Exception as err:
                    LOGGER.error("Snapshot capture/upload failed for %s: %s", node.address, err)
                if index < self.snapshot_count:
                    await asyncio.sleep(self.snapshot_interval_seconds)

        if self.capture_stream:
            try:
                filename = f"{safe_name}_{event_id}.mp4"
                local_path = os.path.join(CAPTURE_DIR, filename)
                os.makedirs(CAPTURE_DIR, exist_ok=True)
                await self._record_stream(node.channel_id, local_path)
                await asyncio.to_thread(self._ftp_upload_file, remote_dir, filename, local_path)
                stream_uploaded = True
                LOGGER.debug("Uploaded stream clip for %s to FTP as %s/%s.", node.address, remote_dir, filename)
                try:
                    os.remove(local_path)
                except OSError:
                    pass
            except Exception as err:
                LOGGER.error("Stream capture/upload failed for %s: %s", node.address, err)

        LOGGER.info(
            "Capture complete for %s event %s: snapshots=%s stream=%s folder=%s.",
            node.address,
            event_id,
            uploaded_snapshots,
            stream_uploaded,
            remote_dir
        )

    async def _capture_snapshot(self, channel_id):
        try:
            image = await self.host_api.get_snapshot(channel_id, stream=self.stream_type)
            if image:
                return image
            LOGGER.debug("Built-in snapshot helper returned no image for channel %s; using raw Snap fallback.", channel_id)
        except Exception as err:
            LOGGER.debug("Built-in snapshot helper failed for channel %s: %s; using raw Snap fallback.", channel_id, err)

        body = [{}]
        param = {'cmd': 'Snap', 'channel': channel_id, 'snapType': self.stream_type}
        return await self.host_api.send(body, param=param, expected_response_type='image/jpeg')

    async def _record_stream(self, channel_id, local_path):
        ffmpeg = self._resolve_ffmpeg_path()
        if not ffmpeg:
            self._ensure_ffmpeg_available()
            ffmpeg = self._resolve_ffmpeg_path()
        if not ffmpeg:
            raise RuntimeError(
                f"ffmpeg not found: {self.ffmpeg_path or 'ffmpeg'}; "
                f"checked PATH and {', '.join(FFMPEG_SEARCH_PATHS)}"
            )
        rtsp_url = await self._stream_url(channel_id)
        cmd = [
            ffmpeg,
            '-y',
            '-rtsp_transport', 'tcp',
            '-i', rtsp_url,
            '-t', str(self.stream_seconds),
            '-an',
            '-c', 'copy',
            local_path,
        ]
        await asyncio.to_thread(self._run_ffmpeg, cmd)

    def _run_ffmpeg(self, cmd):
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=self.stream_seconds + 20)
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg failed: {result.stderr[-500:]}")

    async def _stream_url(self, channel_id):
        try:
            url = await self.host_api.get_rtsp_stream_source(channel_id, stream=self.stream_type, check=True)
            if url:
                return url
            LOGGER.debug("Built-in RTSP helper returned no URL for channel %s; using manual RTSP fallback.", channel_id)
        except Exception as err:
            LOGGER.debug("Built-in RTSP helper failed for channel %s: %s; using manual RTSP fallback.", channel_id, err)
        return self._rtsp_url(channel_id)

    def _ffmpeg_available(self):
        return self._resolve_ffmpeg_path() is not None

    def _resolve_ffmpeg_path(self):
        ffmpeg = self.ffmpeg_path or 'ffmpeg'
        if os.path.isabs(ffmpeg) and os.path.exists(ffmpeg):
            return ffmpeg

        found = shutil.which(ffmpeg)
        if found:
            return found

        if ffmpeg == 'ffmpeg':
            for candidate in FFMPEG_SEARCH_PATHS:
                if os.path.exists(candidate):
                    return candidate
        elif os.path.exists(ffmpeg):
            return ffmpeg

        return None

    def _ensure_ffmpeg_available(self):
        ffmpeg = self.ffmpeg_path or 'ffmpeg'
        resolved_ffmpeg = self._resolve_ffmpeg_path()
        if resolved_ffmpeg:
            if not self._ffmpeg_logged_available:
                LOGGER.info("ffmpeg is available for stream capture: %s", resolved_ffmpeg)
                self._ffmpeg_logged_available = True
            return True

        if ffmpeg != 'ffmpeg':
            LOGGER.warning("Stream capture is enabled, but configured ffmpeg_path was not found: %s", ffmpeg)
            return False

        if not self.auto_install_ffmpeg:
            LOGGER.warning("Stream capture is enabled, but ffmpeg is not installed.")
            return False
        if self._ffmpeg_install_attempted:
            LOGGER.warning("Stream capture is enabled, but ffmpeg is still missing after a previous install attempt.")
            return False

        pkg_cmd = shutil.which('pkg')
        if not pkg_cmd:
            LOGGER.warning("Stream capture is enabled, but ffmpeg is not installed and pkg was not found.")
            return False

        if hasattr(os, 'geteuid') and os.geteuid() != 0:
            LOGGER.warning(
                "Stream capture is enabled, but ffmpeg is not installed and this plugin is not running "
                "with permission to install system packages. Install ffmpeg manually or set ffmpeg_path."
            )
            self._ffmpeg_install_attempted = True
            return False

        LOGGER.warning("Stream capture is enabled and ffmpeg is missing. Attempting to install ffmpeg with pkg.")
        self._ffmpeg_install_attempted = True
        try:
            result = subprocess.run(
                [pkg_cmd, 'install', '-y', 'ffmpeg'],
                capture_output=True,
                text=True,
                timeout=600
            )
        except Exception as err:
            LOGGER.error("Unable to install ffmpeg automatically: %s", err)
            return False

        if result.returncode != 0:
            LOGGER.error("ffmpeg automatic install failed: %s", result.stderr[-1000:])
            return False

        if self._ffmpeg_available():
            LOGGER.info("ffmpeg installed successfully for stream capture.")
            return True

        LOGGER.error("ffmpeg install command completed, but ffmpeg is still not available.")
        return False

    def _rtsp_url(self, channel_id):
        channel_number = int(channel_id) + 1
        stream_name = 'main' if self.stream_type == 'main' else 'sub'
        return (
            f"rtsp://{self.username}:{self.password}@{self.ip}:{self.rtsp_port}/"
            f"h264Preview_{channel_number:02d}_{stream_name}"
        )

    def _redacted_webhook_url(self):
        return f"http://<eisy_ip>:{self.webhook_port}/webhook/host_{self.host_index}"

    def _remote_capture_dir(self, camera_name, event_id):
        base = self.ftp_directory.strip('/')
        parts = [part for part in (base, camera_name, event_id) if part]
        return '/'.join(parts)

    def _safe_remote_name(self, value):
        safe_value = ''.join(ch if ch.isalnum() or ch in ('-', '_') else '_' for ch in value.strip())
        safe_value = safe_value.strip('_')
        return safe_value or 'camera'

    def _ftp_connect(self):
        ftp = ftplib.FTP()
        ftp.connect(self.ftp_host, self.ftp_port, timeout=30)
        ftp.login(self.ftp_user, self.ftp_password)
        return ftp

    def _ftp_ensure_dir(self, ftp, remote_dir):
        if not remote_dir:
            return
        for part in remote_dir.strip('/').split('/'):
            if not part:
                continue
            try:
                ftp.mkd(part)
            except ftplib.error_perm:
                pass
            ftp.cwd(part)

    def _ftp_upload_bytes(self, remote_dir, filename, data):
        from io import BytesIO
        ftp = self._ftp_connect()
        try:
            self._ftp_ensure_dir(ftp, remote_dir)
            ftp.storbinary(f"STOR {filename}", BytesIO(data))
        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def _ftp_upload_file(self, remote_dir, filename, local_path):
        ftp = self._ftp_connect()
        try:
            self._ftp_ensure_dir(ftp, remote_dir)
            with open(local_path, 'rb') as handle:
                ftp.storbinary(f"STOR {filename}", handle)
        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def stop(self):
        if not self.loop or self.loop.is_closed():
            return

        for task in self.tasks:
            self.loop.call_soon_threadsafe(task.cancel)

        if self.thread and self.thread.is_alive():
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(timeout=10)

    def query(self):
        if not self.loop or self.loop.is_closed() or not self.host_api:
            LOGGER.warning("Query requested for host %s, but the host manager is not ready.", self.host_index)
            return
        asyncio.run_coroutine_threadsafe(self._query_states(), self.loop)

    async def _query_states(self):
        try:
            await self.host_api.get_states()
            for node in self.child_nodes.values():
                node.update_states()
            LOGGER.info("Manual query completed for Reolink host %s.", self.host_index)
        except Exception as e:
            LOGGER.error("Manual query failed for host %s: %s", self.host_index, str(e))

    async def _cleanup(self):
        if self.runner:
            await self.runner.cleanup()
            self.runner = None
        if self.host_api:
            try:
                await self.host_api.logout()
            except Exception as e:
                LOGGER.warning("Failed to log out from Reolink host %s: %s", self.host_index, str(e))
            self.host_api = None
