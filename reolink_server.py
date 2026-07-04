#!/usr/bin/env python3

import os
import signal
import subprocess
import sys
import time
from urllib.parse import urlparse, unquote

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
VENV_PYTHON = os.path.join(SCRIPT_DIR, 'venv', 'bin', 'python3')
STARTUP_LOG = os.path.join(SCRIPT_DIR, 'logs', 'startup.log')
LOCK_FILE = os.path.join(SCRIPT_DIR, 'reolink_server.pid')
VERSION = '1.0.32'


def startup_log(message):
    os.makedirs(os.path.dirname(STARTUP_LOG), exist_ok=True)
    with open(STARTUP_LOG, 'a', encoding='utf-8') as log_file:
        log_file.write(message + '\n')


def process_running(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def terminate_duplicate_processes():
    if os.name == 'nt':
        return

    current_pid = os.getpid()
    try:
        result = subprocess.run(
            ['pgrep', '-f', 'reolink_server.py'],
            check=False,
            capture_output=True,
            text=True,
            timeout=5
        )
    except Exception as err:
        startup_log(f"Unable to scan for duplicate Reolink processes: {err!r}")
        return

    for raw_pid in result.stdout.split():
        try:
            pid = int(raw_pid)
        except ValueError:
            continue
        if pid == current_pid:
            continue
        try:
            startup_log(f"Stopping duplicate Reolink process PID {pid}.")
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass

    time.sleep(2)


def acquire_process_lock():
    try:
        with open(LOCK_FILE, 'r', encoding='utf-8') as lock_file:
            existing_pid = int(lock_file.read().strip())
    except (FileNotFoundError, ValueError):
        existing_pid = None

    if existing_pid and existing_pid != os.getpid() and process_running(existing_pid):
        startup_log(
            f"Existing Reolink lock file referenced PID {existing_pid}; "
            "continuing startup and refreshing the lock."
        )

    with open(LOCK_FILE, 'w', encoding='utf-8') as lock_file:
        lock_file.write(str(os.getpid()))


startup_log(f"Reolink startup bootstrap version {VERSION} using {sys.executable}.")

if os.path.exists(VENV_PYTHON) and os.path.abspath(sys.executable) != os.path.abspath(VENV_PYTHON):
    startup_log(f"Switching to virtual environment Python: {VENV_PYTHON}.")
    os.execv(VENV_PYTHON, [VENV_PYTHON, os.path.abspath(__file__)] + sys.argv[1:])

terminate_duplicate_processes()
acquire_process_lock()
startup_log("Startup lock acquired; importing node server dependencies.")

try:
    import udi_interface
    from udi_interface import LOGGER, Node

    from reolink_nodes import ReolinkHostManager
except Exception as err:
    startup_log(f"Startup import failed using {sys.executable}: {err!r}")
    raise

startup_log("Startup imports completed.")


class ReolinkController(Node):
    """The master Polyglot interface managing configuration and server initialization."""
    id = 'controller'
    drivers = [{'driver': 'ST', 'value': 0, 'uom': 2}]
    commands = {
        'DISCOVER': 'discover',
        'QUERY': 'query',
        'UPDATE_PROFILE': 'update_profile',
    }

    def __init__(self, polyglot, primary, address, name):
        super().__init__(polyglot, primary, address, name)
        self.poly = polyglot
        self.hosts = []
        self.started = False
        self.last_config = {}

        self.poly.subscribe(self.poly.CUSTOMPARAMS, self.parameter_handler)
        self.poly.subscribe(self.poly.START, self.start)
        self.poly.subscribe(self.poly.STOP, self.shutdown)

    def start(self):
        if self.started:
            LOGGER.debug("Reolink controller start requested after it was already ready.")
            return

        LOGGER.info("Starting Reolink Unified Multi-Host Node Server...")
        if not self.poly.getNode(self.address):
            self.poly.addNode(self)
        self.poly.updateProfile()
        self.setDriver('ST', 1)
        self.poly.ready()
        self.started = True

    def parameter_handler(self, config):
        self.last_config = dict(config or {})
        eisy_ip = str(self._config_value(config, 'eisy_ip', '') or '').strip()
        if not eisy_ip:
            LOGGER.error("Configuration Missing: 'eisy_ip' must be specified in Custom Parameters.")
            return

        # Dynamically loop and parse multiple camera definitions (camera01_ip, camera02_ip, etc.)
        camera_index = 1
        base_port = 8089  
        
        # Stop existing managers if updating parameters live
        self.stop_hosts()
        self.hosts.clear()

        # Format index as a zero-padded string (e.g., 1 -> "01", 10 -> "10")
        while True:
            cam_prefix = f'camera{camera_index:02d}'
            legacy_prefix = f'cam{camera_index}'

            if self._config_value(config, f'{cam_prefix}_ip') is not None:
                ip_key = f'{cam_prefix}_ip'
                user_key = f'{cam_prefix}_user'
                password_key = f'{cam_prefix}_password'
                missing_label = cam_prefix
            elif self._config_value(config, f'{legacy_prefix}_ip') is not None:
                ip_key = f'{legacy_prefix}_ip'
                user_key = f'{legacy_prefix}_user'
                password_key = f'{legacy_prefix}_password'
                missing_label = legacy_prefix
            else:
                break
            
            ip = str(self._config_value(config, ip_key, '') or '').strip()
            user = str(self._config_value(config, user_key, '') or '').strip()
            pwd = str(self._config_value(config, password_key, '') or '')
            if not ip or not user or not pwd:
                LOGGER.error(
                    "Configuration Missing: %s_ip, %s_user, and %s_password must all be set in Custom Parameters.",
                    missing_label,
                    missing_label,
                    missing_label
                )
                camera_index += 1
                base_port += 1
                continue
            poll_interval = self._int_param(config, 'poll_interval', 5, 1, 300)
            motion_hold_seconds = self._int_param(config, 'motion_hold_seconds', 120, 0, 3600)
            event_debounce_seconds = self._int_param(config, 'event_debounce_seconds', 1, 0, 60)
            capture_cooldown_seconds = self._int_param(
                config,
                'capture_cooldown_seconds',
                motion_hold_seconds,
                0,
                3600
            )
            ftp_settings = self._ftp_settings(config)
            capture_snapshots = self._bool_param(config, 'capture_snapshots', False)
            capture_stream = self._bool_param(config, 'capture_stream', False)

            LOGGER.info("Spawning host manager for camera entry #%02d.", camera_index)
            
            # Pass camera_index directly so node sub-addresses match (e.g. h1ch0, h2cam)
            manager = ReolinkHostManager(self.poly, ip, user, pwd, eisy_ip, base_port, camera_index)
            manager.poll_interval = poll_interval
            manager.event_subscription_enabled = self._bool_param(config, 'event_subscription_enabled', True)
            manager.event_renewal_seconds = self._int_param(config, 'event_renewal_seconds', 1800, 60, 86400)
            manager.event_debounce_seconds = event_debounce_seconds
            manager.motion_hold_seconds = motion_hold_seconds
            manager.capture_cooldown_seconds = capture_cooldown_seconds
            manager.ftp_host = ftp_settings['host']
            manager.ftp_port = ftp_settings['port']
            manager.ftp_user = ftp_settings['user']
            manager.ftp_password = ftp_settings['password']
            manager.ftp_directory = ftp_settings['directory']
            manager.capture_snapshots = capture_snapshots
            manager.capture_stream = capture_stream
            manager.snapshot_count = self._int_param(config, 'snapshot_count', 5, 1, 60)
            manager.snapshot_interval_seconds = self._int_param(config, 'snapshot_interval_seconds', 2, 1, 60)
            manager.stream_seconds = self._int_param(config, 'stream_seconds', 20, 5, 600)
            manager.stream_type = self._stream_type(config)
            manager.rtsp_port = self._int_param(config, 'rtsp_port', 554, 1, 65535)
            manager.ffmpeg_path = str(self._config_value(config, 'ffmpeg_path', 'ffmpeg') or 'ffmpeg').strip()
            manager.auto_install_ffmpeg = self._bool_param(config, 'auto_install_ffmpeg', True)
            manager.capture_filter = self._capture_filter(config)

            if capture_snapshots or capture_stream:
                if manager.ftp_host:
                    LOGGER.info(
                        "Capture enabled for camera entry #%02d: snapshots=%s stream=%s filter=%s ffmpeg=%s ftp_configured=%s directory_configured=%s",
                        camera_index, capture_snapshots, capture_stream, manager.capture_filter,
                        manager.ffmpeg_path, bool(manager.ftp_host),
                        bool(manager.ftp_directory)
                    )
                else:
                    LOGGER.warning(
                        "Capture is enabled for camera entry #%02d, but ftp_url or ftp_host is not configured.",
                        camera_index
                    )
            
            manager.start()
            self.hosts.append(manager)
            
            camera_index += 1
            base_port += 1

        if not self.hosts:
            LOGGER.warning("No cameras configured. Add camera01_ip/camera01_user/camera01_password custom parameters.")

    def _int_param(self, config, key, default, minimum, maximum):
        try:
            value = int(self._config_value(config, key, default))
        except (TypeError, ValueError):
            LOGGER.warning("Invalid %s custom parameter; using %s.", key, default)
            return default
        return max(minimum, min(maximum, value))

    def _bool_param(self, config, key, default=False):
        value = self._config_value(config, key, default)
        if isinstance(value, bool):
            return value
        if value is None:
            return default
        return str(value).strip().lower() in ('1', 'true', 'yes', 'on', 'y')

    def _stream_type(self, config):
        value = str(self._config_value(config, 'stream_type', 'sub') or 'sub').strip().lower()
        return 'main' if value == 'main' else 'sub'

    def _capture_filter(self, config):
        value = str(self._config_value(config, 'capture_filter', 'all') or 'all').strip().lower()
        if value in ('ai', 'smart', 'object', 'objects'):
            return 'ai'
        return 'all'

    def _config_value(self, config, key, default=None):
        if key in config:
            return config.get(key)
        dashed_key = key.replace('_', '-')
        if dashed_key in config:
            return config.get(dashed_key)
        return default

    def _ftp_settings(self, config):
        raw_url = str(self._config_value(config, 'ftp_url') or self._config_value(config, 'ftp_host') or '').strip()
        user = str(self._config_value(config, 'ftp_user') or '').strip()
        password = str(self._config_value(config, 'ftp_password') or '')
        directory = str(self._config_value(config, 'ftp_directory') or '').strip().strip('/')
        port = self._int_param(config, 'ftp_port', 21, 1, 65535)
        host = raw_url

        if raw_url.startswith('ftp://'):
            parsed = urlparse(raw_url)
            host = parsed.hostname or ''
            if parsed.port:
                port = parsed.port
            if not user and parsed.username:
                user = unquote(parsed.username)
            if not password and parsed.password:
                password = unquote(parsed.password)
            if parsed.path and not directory:
                directory = parsed.path.strip('/')

        return {
            'host': host.strip(),
            'port': port,
            'user': user,
            'password': password,
            'directory': directory,
        }

    def discover(self, command=None):
        LOGGER.info("Discover command requested from Admin Console.")
        if not self.last_config:
            LOGGER.warning("Discover requested before custom parameters were received.")
            return
        self.parameter_handler(self.last_config)

    def query(self, command=None):
        LOGGER.info("Controller query requested from Admin Console.")
        self.setDriver('ST', 1)
        for manager in self.hosts:
            manager.query()

    def update_profile(self, command=None):
        LOGGER.info("Update Profile command requested from Admin Console.")
        self.poly.updateProfile()

    def stop_hosts(self):
        LOGGER.info("Stopping Reolink background monitoring engines...")
        for manager in self.hosts:
            manager.stop()
        self.hosts.clear()

    def shutdown(self):
        LOGGER.info("Received PG3 stop. Reolink node server is exiting.")
        self.stop_hosts()
        try:
            if os.path.exists(LOCK_FILE):
                os.remove(LOCK_FILE)
        except OSError:
            pass
        os._exit(0)


if __name__ == "__main__":
    try:
        polyglot = udi_interface.Interface([])
        controller = ReolinkController(polyglot, 'controller', 'controller', 'Reolink Controller')
        LOGGER.info("Reolink node server version %s starting with PID %s.", VERSION, os.getpid())
        polyglot.start(VERSION)
        controller.start()
        polyglot.runForever()
    except (KeyboardInterrupt, SystemExit):
        pass
    except Exception as err:
        LOGGER.exception("Reolink node server failed to start: %s", err)
