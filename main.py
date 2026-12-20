import asyncio
import json
import os
import sys

import requests
import websockets
from websockets.exceptions import ConnectionClosed

try:
    from config import token as TOKEN
except ImportError:
    TOKEN = os.getenv("DISCORD_TOKEN", "Add your token here")

STATUS = "online"       # online / idle / dnd
CUSTOM_STATUS = "Hey!"  # set to "" to disable the custom status
USE_EMOJI = False

API_URL = "https://discord.com/api/v10"
GATEWAY_URL = "wss://gateway.discord.gg/?v=10&encoding=json"
# Discord's READY payload can be larger than the websockets default of 1 MiB.
# Without this, the gateway closes with code 1009 (message too big).
# See: https://github.com/SealedSaucer/Online-Forever/issues/74
MAX_MESSAGE_SIZE = 8 * 1024 * 1024

state = {
    "session_id": None,
    "resume_url": None,
    "sequence": None,
}


def custom_activity():
    activity = {
        "name": "Custom Status",
        "type": 4,
        "state": CUSTOM_STATUS,
        "id": "custom",
    }
    if USE_EMOJI:
        activity["emoji"] = {
            "name": "🔥",  # Unicode emoji or emoji name
            "id": None,    # Required only for custom emojis
            "animated": False,
        }
    return activity


def identify_payload():
    presence = {
        "status": STATUS,
        "afk": False,
        "since": None,
        "activities": [custom_activity()] if CUSTOM_STATUS else [],
    }
    return {
        "op": 2,
        "d": {
            "token": TOKEN,
            "properties": {
                "$os": "windows",
                "$browser": "chrome",
                "$device": "pc",
            },
            "presence": presence,
        },
    }


def check_token():
    try:
        response = requests.get(
            f"{API_URL}/users/@me",
            headers={"Authorization": TOKEN},
            timeout=15,
        )
    except requests.RequestException as exc:
        print(f"Could not reach Discord: {exc}")
        sys.exit(1)

    if response.status_code != 200:
        print(f"Invalid token! (HTTP {response.status_code})")
        sys.exit(1)

    user = response.json()
    print(f"Logged in as {user['username']} ({user['id']})!")


def current_gateway_url():
    url = state["resume_url"] or GATEWAY_URL
    if "?" not in url:
        url += "?v=10&encoding=json"
    return url


async def gateway_once():
    async with websockets.connect(
        current_gateway_url(),
        max_size=MAX_MESSAGE_SIZE,
        ping_interval=None,
        close_timeout=10,
    ) as ws:
        hello = json.loads(await ws.recv())
        heartbeat_interval = hello["d"]["heartbeat_interval"] / 1000
        acknowledged = True

        async def heartbeat():
            nonlocal acknowledged
            while True:
                await asyncio.sleep(heartbeat_interval)
                if not acknowledged:
                    print("Heartbeat was not acknowledged; reconnecting...")
                    await ws.close(code=4000)
                    return
                acknowledged = False
                await ws.send(json.dumps({"op": 1, "d": state["sequence"]}))

        heartbeat_task = asyncio.create_task(heartbeat())

        try:
            if state["session_id"]:
                await ws.send(json.dumps({
                    "op": 6,
                    "d": {
                        "token": TOKEN,
                        "session_id": state["session_id"],
                        "seq": state["sequence"],
                    },
                }))
            else:
                await ws.send(json.dumps(identify_payload()))

            async for raw_message in ws:
                message = json.loads(raw_message)
                if message.get("s") is not None:
                    state["sequence"] = message["s"]

                op = message.get("op")
                event = message.get("t")

                if op == 11:  # heartbeat ACK
                    acknowledged = True
                elif op == 1:  # server requested a heartbeat
                    await ws.send(json.dumps({"op": 1, "d": state["sequence"]}))
                elif op == 7:  # reconnect
                    print("Discord requested a reconnect.")
                    break
                elif op == 9:  # invalid session
                    print("Invalid session; identifying again...")
                    state["session_id"] = None
                    state["resume_url"] = None
                    await asyncio.sleep(1)
                    break
                elif op == 0 and event == "READY":
                    state["session_id"] = message["d"]["session_id"]
                    state["resume_url"] = message["d"].get("resume_gateway_url")
                    print("Connected to Discord gateway.")
                elif op == 0 and event == "RESUMED":
                    print("Resumed the Discord session.")
        finally:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except (asyncio.CancelledError, ConnectionClosed):
                pass


async def main():
    check_token()
    backoff = 1

    while True:
        try:
            await gateway_once()
            backoff = 1
        except asyncio.CancelledError:
            raise
        except ConnectionClosed as exc:
            if exc.code == 4004:
                print("Discord rejected the token (4004).")
                return
            print(f"Connection closed: {exc}")
        except Exception as exc:
            print(f"Connection error: {exc!r}")

        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 60)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Stopped.")
