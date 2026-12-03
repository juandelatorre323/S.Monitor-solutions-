"""Forward tag reads from a serial RFID reader (or stdin) to the time clock.

Use this only if your reader is NOT a USB "keyboard" reader. Keyboard readers
work directly with the kiosk page in a browser.

    # serial reader (needs: pip install pyserial)
    python reader_bridge.py --serial /dev/ttyUSB0 --baud 9600

    # anything that prints one tag ID per line, e.g. a Raspberry Pi RC522 script
    my_rc522_script.py | python reader_bridge.py

    # with several sites, say which site this reader is at (its kiosk code)
    python reader_bridge.py --serial /dev/ttyUSB0 --site downtown
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def send(server, uid, key, site=""):
    req = urllib.request.Request(
        server.rstrip("/") + "/api/scan",
        data=json.dumps({"uid": uid, **({"site": site} if site else {})}).encode(),
        headers={"Content-Type": "application/json", **({"X-Scan-Key": key} if key else {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return json.load(e)


def lines_from_serial(port, baud):
    import serial  # pyserial

    with serial.Serial(port, baud, timeout=1) as s:
        while True:
            raw = s.readline()
            if raw:
                yield raw.decode(errors="ignore")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--server", default=os.environ.get("TIMECLOCK_URL", "http://127.0.0.1:5000"))
    p.add_argument("--key", default=os.environ.get("SCAN_API_KEY", ""), help="matches SCAN_API_KEY on the server")
    p.add_argument("--site", default=os.environ.get("TIMECLOCK_SITE", ""),
                   help="kiosk code of the site this reader is at (Admin → Sites)")
    p.add_argument("--serial", help="serial port, e.g. /dev/ttyUSB0 or COM3")
    p.add_argument("--baud", type=int, default=9600)
    a = p.parse_args()

    source = lines_from_serial(a.serial, a.baud) if a.serial else sys.stdin
    for line in source:
        # Many serial readers wrap the ID in STX/ETX control bytes; drop them.
        uid = "".join(ch for ch in line if ch.isprintable()).strip()
        if not uid:
            continue
        try:
            r = send(a.server, uid, a.key, a.site)
        except OSError as e:
            print(f"{uid}: server unreachable ({e})", file=sys.stderr)
            continue
        who = r.get("name", "")
        print(f"{uid}: {r.get('status', '?').upper()} {who} {r.get('time', '')} {r.get('message', '')}".strip())


if __name__ == "__main__":
    main()
