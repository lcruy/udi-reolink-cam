import asyncio
import os
from reolink_aio.api import Host

async def test_connection():
    ip = os.environ.get("REOLINK_TEST_IP", "").strip()
    user = os.environ.get("REOLINK_TEST_USER", "").strip()
    pwd = os.environ.get("REOLINK_TEST_PASSWORD", "")

    if not ip or not user or not pwd:
        print("Set REOLINK_TEST_IP, REOLINK_TEST_USER, and REOLINK_TEST_PASSWORD before running this helper.")
        return
    
    print(f"Attempting API connection to Reolink Host at {ip}...")
    try:
        # Reolink ONVIF communication port defaults to 8000
        cam = Host(ip, user, pwd, port=8000)
        await cam.get_host_data()
        print("SUCCESS! Connected to Reolink Hardware.")
        print(f"Device Model: {cam.model}")
        print(f"Is an NVR Unit: {cam.is_nvr}")
        print(f"Discovered Device Channels: {cam.channels}")
        await cam.logout()
    except Exception as e:
        print("CRITICAL FAILURE: Could not establish a connection to the camera.")
        print(f"Error Details: {str(e)}")

asyncio.run(test_connection())
