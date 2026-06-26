import asyncio
from aiohttp import web
from udi_interface import Node, LOGGER
from reolink_aio.api import Host

class ReolinkDeviceNode(Node):
    """Represents either a standalone camera OR an individual channel on an NVR."""
    id = 'reolink_cam'
    drivers = [
        {'driver': 'ST', 'value': 0, 'uom': 2},    # Device Online Status (0=Offline, 1=Online)
        {'driver': 'GV0', 'value': 0, 'uom': 2},   # General Motion (0=Clear, 1=Active)
        {'driver': 'GV1', 'value': 0, 'uom': 2},   # AI Person Detection (0=Clear, 1=Active)
        {'driver': 'GV2', 'value': 0, 'uom': 2},   # AI Vehicle Detection (0=Clear, 1=Active)
        {'driver': 'GV3', 'value': 0, 'uom': 2}    # AI Pet Detection (0=Clear, 1=Active)
    ]

    def __init__(self, polyglot, primary, address, name, channel_id, host_api):
        super(ReolinkDeviceNode, self).__init__(polyglot, primary, address, name)
        self.channel_id = channel_id
        self.host_api = host_api  # Shared or standalone reolink-aio Host instance

    def update_states(self):
        """Extracts states from the parent API host based on its hardware type."""
        try:
            if self.host_api.is_nvr:
                # NVR Mode: Extract states using the specific channel index
                is_online = 1 if self.host_api.camera_online(self.channel_id) else 0
                motion = 1 if self.host_api.motion_detected(self.channel_id) else 0
                person = 1 if self.host_api.ai_detected('person', self.channel_id) else 0
                vehicle = 1 if self.host_api.ai_detected('vehicle', self.channel_id) else 0
                pet = 1 if self.host_api.ai_detected('pet', self.channel_id) else 0
            else:
                # Standalone Camera Mode: Query master properties directly
                is_online = 1 if self.host_api.on_line else 0
                motion = 1 if self.host_api.motion_detected else 0
                person = 1 if self.host_api.ai_detected('person') else 0
                vehicle = 1 if self.host_api.ai_detected('vehicle') else 0
                pet = 1 if self.host_api.ai_detected('pet') else 0

            self.setDriver('ST', is_online)
            self.setDriver('GV0', motion)
            self.setDriver('GV1', person)
            self.setDriver('GV2', vehicle)
            self.setDriver('GV3', pet)
            LOGGER.debug(f"Updated {self.name} (Ch:{self.channel_id}) -> "
                         f"Motion: {motion}, Person: {person}, Vehicle: {vehicle}, Pet: {pet}")
        except Exception as e:
            LOGGER.error(f"Error parsing states for device {self.name}: {str(e)}")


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

    async def start_services(self):
        try:
            self.host_api = Host(self.ip, self.username, self.password, port=8000)
            await self.host_api.get_host_data()
            LOGGER.info(f"Connected to Reolink Host: {self.host_api.model} (Is NVR: {self.host_api.is_nvr})")

            # Dynamically build child nodes based on device type
            if self.host_api.is_nvr:
                for channel_id in self.host_api.channels:
                    addr = f"h{self.host_index}ch{channel_id}"
                    cam_name = self.host_api.camera_name(channel_id) or f"NVR {self.host_api.model} Ch {channel_id}"
                    
                    if not self.poly.getNode(addr):
                        node = ReolinkDeviceNode(self.poly, 'controller', addr, cam_name, channel_id, self.host_api)
                        self.poly.addNode(node)
                        self.child_nodes[channel_id] = node
            else:
                addr = f"h{self.host_index}cam"
                cam_name = self.host_api.camera_name(0) or f"Cam {self.host_api.model}"
                
                if not self.poly.getNode(addr):
                    node = ReolinkDeviceNode(self.poly, 'controller', addr, cam_name, 0, self.host_api)
                    self.poly.addNode(node)
                    self.child_nodes[0] = node

            # Fire up concurrent monitoring engines
            self.tasks = [
                asyncio.create_task(self.start_webhook_listener()),
                asyncio.create_task(self.start_long_poll_fallback()),
                asyncio.create_task(self.register_webhook_target())
            ]
            await asyncio.gather(*self.tasks)

        except Exception as e:
            LOGGER.error(f"Failed to operationalize Reolink Host {self.ip}: {str(e)}")

    async def start_webhook_listener(self):
        app = web.Application()
        app.router.add_post(f'/webhook/host_{self.host_index}', self.handle_webhook)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, '0.0.0.0', self.webhook_port)
        await site.start()

    async def handle_webhook(self, request):
        try:
            await self.host_api.get_states()
            for node in self.child_nodes.values():
                node.update_states()
            return web.Response(text="OK", status=200)
        except Exception as e:
            LOGGER.error(f"Error handling webhook on Host {self.host_index}: {str(e)}")
            return web.Response(status=500)

    async def register_webhook_target(self):
        try:
            webhook_url = f"http://{self.eisy_ip}:{self.webhook_port}/webhook/host_{self.host_index}"
            await self.host_api.subscribe(webhook_url)
        except Exception as e:
            LOGGER.warning(f"ONVIF webhook subscription rejected by host {self.ip}: {str(e)}")

    async def start_long_poll_fallback(self):
        while True:
            try:
                await self.host_api.get_states()
                for node in self.child_nodes.values():
                    node.update_states()
            except Exception as e:
                LOGGER.error(f"Fallback polling routine failed for host {self.ip}: {str(e)}")
            await asyncio.sleep(30)

    def stop(self):
        for task in self.tasks:
            task.cancel()
        if self.host_api:
            asyncio.run(self.host_api.logout())
