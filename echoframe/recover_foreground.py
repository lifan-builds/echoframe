# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
r"""Optional LAN display recovery through an existing Home Assistant script.

Run alongside serve_album, with HA_TOKEN in the environment. Example:

python -m echoframe.recover_foreground --frame http://127.0.0.1:8765 \
  --display 192.168.1.22 --hours 07:30-22:30 --ha http://homeassistant.local:8123 \
  --occupied binary_sensor.kitchen_occupied --timer timer.kitchen \
  --media media_player.kitchen --script script.reopen_kitchen_frame

Use entities that reflect the target device, including all Alexa timers and
media. The script should open the album and check idle conditions again at
execution. Unknown, paused or unavailable activity blocks recovery.
"""

import argparse
from datetime import datetime, time, timedelta, timezone
from ipaddress import ip_address
import json
import os
import sys
from time import sleep
from urllib.request import Request, urlopen


def hours(value: str) -> tuple[time, time]:
    start, end = value.split("-", 1)
    return time.fromisoformat(start), time.fromisoformat(end)


def read_json(url: str, token: str | None = None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with urlopen(Request(url, headers=headers), timeout=5) as response:
        return json.load(response)


def check(args, token: str, now: datetime, retry_after: datetime) -> datetime:
    start, end = args.hours
    local = now.time()
    inside = start <= local < end if start <= end else local >= start or local < end
    if not inside or now < retry_after:
        return retry_after

    def missed():
        status = read_json(args.frame + "/api/status")
        if status["paused"]:
            return False
        for client in status["clients"]:
            if client["ip"] == str(args.display) and client["role"] == "display":
                last = client.get("last_foreground")
                return bool(last) and now - datetime.fromisoformat(last) >= timedelta(seconds=65)
        return False  # Never launch a display that has not checked in.

    if not missed():
        return retry_after
    entities = {e["entity_id"]: e["state"] for e in read_json(args.ha + "/api/states", token)}
    if entities.get(args.occupied) != "on":
        return retry_after
    if any(entities.get(entity) not in ("idle", "off") for entity in args.timer + args.media):
        return retry_after
    if not missed():
        return retry_after

    request = Request(
        args.ha + "/api/services/script/turn_on",
        data=json.dumps({"entity_id": args.script}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=5):
        print(f"Requested foreground recovery on {args.display}.", flush=True)
    return now + timedelta(minutes=5)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--frame", default="http://127.0.0.1:8765")
    parser.add_argument("--display", required=True, type=ip_address)
    parser.add_argument("--hours", required=True, type=hours, metavar="HH:MM-HH:MM")
    parser.add_argument("--ha", required=True, help="Home Assistant base URL")
    parser.add_argument("--occupied", required=True)
    parser.add_argument("--timer", required=True, action="append", help="Repeat for each timer or activity sensor")
    parser.add_argument("--media", required=True, action="append", help="Repeat for each media player")
    parser.add_argument("--script", required=True, help="Home Assistant script entity that reopens the album")
    args = parser.parse_args()
    args.ha = args.ha.rstrip("/")
    args.frame = args.frame.rstrip("/")
    token = os.environ.get("HA_TOKEN")
    if not token:
        parser.error("Set HA_TOKEN for Home Assistant")
    retry_after = datetime.now(timezone.utc)
    while True:
        now = datetime.now().astimezone()
        try:
            retry_after = check(args, token, now, retry_after)
        except (OSError, json.JSONDecodeError) as exc:
            # A lost service response may already have launched the display.
            print(f"Recovery deferred: {exc}", file=sys.stderr)
            retry_after = now + timedelta(minutes=5)
        sleep(15)


if __name__ == "__main__":
    main()
